# dict_render.py
# 字典的服务端渲染：多书体字形图 + 单字释义 PDF
#
# 为什么在服务端渲染：
#   客户端装不装字库无法控制（宋体、金文大篆、甲骨文、篆体这些更不可能让访客装），
#   由服务器按字体文件把字画成 PNG / PDF，浏览器只显示成品。
#
# 依赖：
#   Pillow              pip install pillow
#   reportlab（仅 PDF）  pip install reportlab
#   fonttools（可选）   用于判断某字体里有没有这个字，没装则一律尝试渲染
#
# 字体目录：KX_FONT_DIR 环境变量指定，默认为 /mnt/work/ftp/fonts
#   目录内按文件名匹配（大小写不敏感）：
#     simsunb.ttf -> 宋体      jwdz.ttf -> 金文大篆
#     fzjgw.ttf   -> 甲骨文    jdfyz.TTF -> 篆体

import hashlib
import io
import os
import re
from functools import lru_cache
from urllib.parse import quote
from xml.sax.saxutils import escape

from django.conf import settings
from django.db import connection
from django.http import HttpResponse, JsonResponse

CACHE_DIR = os.environ.get("KX_GLYPH_CACHE", "/tmp/kx_glyphs")
os.makedirs(CACHE_DIR, exist_ok=True)

# ---------------------------------------------------------------- 字体配置

FONT_DIRS = [
    os.environ.get("KX_FONT_DIR", ""),
    "/mnt/work/ftp/fonts",
    "/mnt/work/ftp",
    "/home/hsy/myedu/static/fonts",
    "/home/hsy/fonts",
    "/usr/share/fonts",
    "/usr/local/share/fonts",
]

# 顺序即页面上的展示顺序
STYLES = [
    {
        "key": "song",
        "label": "宋体",
        "files": ["simsunb.ttf", "simsun.ttc", "simsun.ttf", "SimSun.ttf"],
    },
    {"key": "jinwen", "label": "金文", "files": ["jwdz.ttf", "jwdz.TTF"]},
    {"key": "zhuanshu", "label": "篆体", "files": ["jdfyz.ttf", "jdfyz.TTF"]},
    {"key": "jiaguwen", "label": "甲骨文", "files": ["fzjgw.ttf", "fzjgw.TTF"]},
]

# PDF 字体分两层（reportlab 只能读 TTF/TrueType 轮廓，OTF 的 CFF 不行）：
#   主体字：BMP + 扩展A —— 宋体够用，不够用花园明朝 A
#   补充字：扩展B 及以后 —— 只有花园明朝 B 有，宋体/明朝A 都没有
PDF_MAIN_CANDIDATES = [
    os.environ.get("KX_FONT_PATH", ""),
    "/home/hsy/myedu/static/fonts/simsunb.ttf",
    "/home/hsy/myedu/static/fonts/HanaMinA.ttf",
    "/mnt/work/ftp/fonts/simsunb.ttf",
    "/mnt/work/ftp/fonts/HanaMinA.ttf",
    "/usr/share/fonts/truetype/hanazono/HanaMinA.ttf",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
]

PDF_SUPP_CANDIDATES = [
    os.environ.get("KX_FONT_SUPP", ""),
    "/home/hsy/myedu/static/fonts/HanaMinB.ttf",
    "/mnt/work/ftp/fonts/HanaMinB.ttf",
    "/usr/share/fonts/truetype/hanazono/HanaMinB.ttf",
]

SUPP_LIMIT = 0xFFFF

# 主体字体必须能写常用汉字和拼音声调，否则 PDF 会整页方框
# （simsunb.ttf 若只是「宋体扩展字库」，常用字反而不在里面，要排除掉）
PDF_SANITY = "淌勝字典國學āáǎàēéěè"


@lru_cache(maxsize=1)
def _font_index():
    """扫描字体目录，建立 文件名小写 -> 绝对路径 的索引"""
    index = {}
    for root in FONT_DIRS:
        if not root or not os.path.isdir(root):
            continue
        base_depth = root.rstrip("/").count("/")
        for dirpath, dirnames, filenames in os.walk(root):
            if dirpath.count("/") - base_depth > 3:
                dirnames[:] = []
                continue
            for name in filenames:
                lower = name.lower()
                if lower.endswith((".ttf", ".ttc", ".otf")):
                    index.setdefault(lower, os.path.join(dirpath, name))
    return index


SONG_FALLBACK_FILES = ["HanaMinA.ttf", "hanamina.ttf", "simsun.ttc"]


def style_path(key):
    index = _font_index()
    for style in STYLES:
        if style["key"] != key:
            continue
        for name in style["files"]:
            path = index.get(name.lower())
            if path and os.path.exists(path):
                return path
    return None


def resolve_style_path(key, text=None):
    """该格子实际用哪个字体画：首选字体没有这个字时，宋体格子回落到花园明朝 A"""
    path = style_path(key)
    if path and (not text or supports(path, text)):
        return path
    if key == "song":
        index = _font_index()
        for name in SONG_FALLBACK_FILES:
            alt = index.get(name.lower())
            if alt and os.path.exists(alt) and supports(alt, text or ""):
                return alt
    return path


def available_styles():
    out = []
    for style in STYLES:
        path = style_path(style["key"])
        if path:
            out.append(
                {
                    "key": style["key"],
                    "label": style["label"],
                    "path": path,
                    "size_mb": round(os.path.getsize(path) / 1048576.0, 1),
                }
            )
    return out


def primary_font():
    """默认字体：宋体，其次 PDF 候选列表里的第一个"""
    song = style_path("song")
    if song:
        return song
    for name in PDF_MAIN_CANDIDATES:
        if name and os.path.exists(name):
            return name
    index = _font_index()
    for name in ("simsun.ttc", "hanamina.ttf", "wqy-zenhei.ttc"):
        path = index.get(name)
        if path:
            return path
    return None


def _usable_fonts(paths):
    """去重、去掉不存在的、去掉 reportlab 读不了的（CFF 轮廓的 OTF/TTC）"""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    out = []
    for path in paths:
        if not path or not os.path.exists(path) or path in out:
            continue
        try:
            if path.lower().endswith((".ttc", ".otc")):
                TTFont("_probe", path, subfontIndex=0)
            else:
                TTFont("_probe", path)
            out.append(path)
        except Exception:  # noqa: BLE001
            continue
    return out


def pdf_fonts():
    """返回 (主体字体, 补充字体)；补充字体可能为 None"""
    index = _font_index()

    mains = []
    song = style_path("song")
    if song:
        mains.append(song)
    mains += [name for name in PDF_MAIN_CANDIDATES if name and os.path.exists(name)]
    for name in ("simsun.ttc", "hanamina.ttf", "wqy-zenhei.ttc"):
        path = index.get(name)
        if path:
            mains.append(path)
    main_list = _usable_fonts(mains)
    # 能正常写常用字的排前面，只有扩展区字形的（如 SimSun-ExtB 类）沉到最后
    sane = [p for p in main_list if supports(p, PDF_SANITY)]
    main_list = sane + [p for p in main_list if p not in sane]

    supps = [name for name in PDF_SUPP_CANDIDATES if name and os.path.exists(name)]
    path = index.get("hanaminb.ttf")
    if path:
        supps.append(path)
    supp_list = _usable_fonts(supps)

    return (main_list[0] if main_list else None, supp_list[0] if supp_list else None)


def pdf_text(text, has_supp, supp_name="KXDICTB"):
    """扩展B 及以上的字符包进补充字体，其余走主体字体"""
    text = (text or "").strip()
    if not text:
        return ""
    if not has_supp:
        return escape(text)

    out, buf, in_supp = [], [], False
    for ch in text:
        need = ord(ch) > SUPP_LIMIT
        if need != in_supp:
            if buf:
                chunk = escape("".join(buf))
                out.append(
                    '<font name="%s">%s</font>' % (supp_name, chunk)
                    if in_supp
                    else chunk
                )
                del buf[:]
            in_supp = need
        buf.append(ch)
    if buf:
        chunk = escape("".join(buf))
        out.append(
            '<font name="%s">%s</font>' % (supp_name, chunk) if in_supp else chunk
        )
    return "".join(out)


@lru_cache(maxsize=32)
def _covered_codepoints(path):
    """返回该字体 cmap 覆盖的码位集合；没装 fonttools 时返回 None（不做判断）"""
    try:
        from fontTools.ttLib import TTFont
    except ImportError:
        return None
    try:
        font = TTFont(path, fontNumber=0, lazy=True)
        return set(font.getBestCmap().keys())
    except Exception:  # noqa: BLE001
        return None


def supports(path, text):
    covered = _covered_codepoints(path)
    if covered is None:
        return True
    return all(ord(ch) in covered for ch in text if ch.strip())


def _pil():
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None
    return Image, ImageDraw, ImageFont


def _color(value):
    value = (value or "").strip()
    return value if re.fullmatch(r"#[0-9a-fA-F]{6}", value) else "#ffffff"


def _canvas(text, size):
    n = max(1, len(text))
    return int(size * (n * 1.15 + 0.3)), int(size * 1.45)


# ---------------------------------------------------------------- 字形图


def glyph_api(request):
    pil = _pil()
    if not pil:
        return JsonResponse(
            {"code": 500, "msg": "服务器未安装 Pillow：pip install pillow"}
        )
    Image, ImageDraw, ImageFont = pil

    text = (request.GET.get("c") or "").strip()
    if not text:
        return JsonResponse({"code": 400, "msg": "缺少字符"})
    text = text[:8]

    style_key = (request.GET.get("style") or "song").strip()
    path = resolve_style_path(style_key, text) or primary_font()
    if not path:
        return JsonResponse(
            {"code": 500, "msg": "未找到字体，请设置 KX_FONT_DIR 或 KX_FONT_PATH"}
        )

    if not supports(path, text):
        return JsonResponse({"code": 404, "msg": "该字体无此字形", "style": style_key})

    try:
        size = int(request.GET.get("size") or 220)
    except ValueError:
        size = 220
    size = max(12, min(size, 400))

    color = _color(request.GET.get("color"))
    transparent = (request.GET.get("bg") or "").strip().lower() != "white"

    key = hashlib.md5(
        (
            "%s|%d|%s|%s|%s|%s" % (text, size, color, transparent, path, style_key)
        ).encode("utf-8")
    ).hexdigest()
    cache_file = os.path.join(CACHE_DIR, key + ".png")
    if os.path.exists(cache_file):
        with open(cache_file, "rb") as f:
            return HttpResponse(f.read(), content_type="image/png")

    font = ImageFont.truetype(path, size)
    box = font.getbbox(text, anchor="la")
    ink_w, ink_h = box[2] - box[0], box[3] - box[1]
    pad = max(4, int(size * 0.08))

    if len(text) == 1:
        side = max(ink_w, ink_h) + 2 * pad
        width = height = side
    else:
        width, height = ink_w + 2 * pad, ink_h + 2 * pad

    img = Image.new(
        "RGBA" if transparent else "RGB",
        (width, height),
        (0, 0, 0, 0) if transparent else (255, 255, 255),
    )
    draw = ImageDraw.Draw(img)
    # 把墨迹外框的中心对准画布中心，而不是让字身外框居中
    dx = width / 2 - (box[0] + box[2]) / 2
    dy = height / 2 - (box[1] + box[3]) / 2
    draw.text((dx, dy), text, font=font, fill=color, anchor="la")

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    data = buf.getvalue()
    try:
        with open(cache_file, "wb") as f:
            f.write(data)
    except OSError:
        pass
    return HttpResponse(data, content_type="image/png")


# ---------------------------------------------------------------- PDF


def _split_paras(text):
    text = (text or "").strip()
    if not text:
        return []
    parts = [p for p in re.split(r"(?=【)", text) if p.strip()]
    if len(parts) == 1 and len(parts[0]) > 120:
        parts = [s + "。" for s in re.split(r"。", parts[0]) if s.strip()]
    return parts


def _clean(text):
    return escape((text or "").strip())


def detail_pdf_api(request):
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.platypus import Paragraph, SimpleDocTemplate
    except ImportError:
        return JsonResponse(
            {"code": 500, "msg": "服务器未安装 reportlab：pip install reportlab"}
        )

    word = (request.GET.get("word") or "").strip()
    if not word:
        return JsonResponse({"code": 400, "msg": "缺少字"})

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT word, word1, kangxi, xinhua, zhonghua, kxindex FROM kx_dicts "
            "WHERE word = %s LIMIT 1",
            [word],
        )
        row = cursor.fetchone()
        if not row:
            cursor.execute(
                "SELECT word, word1, kangxi, xinhua, zhonghua, kxindex FROM kx_dicts "
                "WHERE word1 LIKE %s LIMIT 1",
                ["%" + word + "%"],
            )
            row = cursor.fetchone()

        cursor.execute(
            "SELECT h.hanzi, h.pinyin, h.jt_zongbihua, h.kx_bihua, h.kx_hanzi, "
            "       h.shurufa_wubi86, w.name, jt.name, ft.name "
            "FROM kx_hanzi h "
            "LEFT JOIN kx_wuxing w ON w.id = h.wuxing_id "
            "LEFT JOIN kx_jt_bushuo jt ON jt.id = h.jt_bushou_id "
            "LEFT JOIN kx_ft_bushou ft ON ft.id = h.ft_bushou_id "
            "WHERE h.hanzi = %s LIMIT 1",
            [word],
        )
        hz = cursor.fetchone()

    if not row and not hz:
        return JsonResponse({"code": 0, "msg": "字典里没有这个字"})

    main_path, supp_path = pdf_fonts()
    if not main_path:
        return JsonResponse(
            {
                "code": 500,
                "msg": "没有 reportlab 可用的 TTF 字体，请把字体放进 static/fonts",
            }
        )

    if main_path.lower().endswith((".ttc", ".otc")):
        pdfmetrics.registerFont(TTFont("KXDICT", main_path, subfontIndex=0))
    else:
        pdfmetrics.registerFont(TTFont("KXDICT", main_path))

    has_supp = False
    if supp_path:
        try:
            pdfmetrics.registerFont(TTFont("KXDICTB", supp_path))
            has_supp = True
        except Exception:  # noqa: BLE001
            has_supp = False

    base = dict(
        zip(
            ["word", "word1", "kangxi", "xinhua", "zhonghua", "kxindex"],
            row if row else (word, "", "", "", "", None),
        )
    )
    hinfo = (
        dict(
            zip(
                [
                    "hanzi",
                    "pinyin",
                    "jt_zongbihua",
                    "kx_bihua",
                    "kx_hanzi",
                    "wubi",
                    "wuxing",
                    "jt_bushou",
                    "ft_bushou",
                ],
                hz,
            )
        )
        if hz
        else {}
    )

    style_char = ParagraphStyle(
        "char", fontName="KXDICT", fontSize=40, leading=52, spaceAfter=2
    )
    style_py = ParagraphStyle(
        "py", fontName="KXDICT", fontSize=12, leading=18, textColor="#555555"
    )
    style_meta = ParagraphStyle(
        "meta", fontName="KXDICT", fontSize=10.5, leading=17, textColor="#333333"
    )
    style_h = ParagraphStyle(
        "h", fontName="KXDICT", fontSize=12, leading=18, spaceBefore=10, spaceAfter=4
    )
    style_body = ParagraphStyle(
        "body",
        fontName="KXDICT",
        fontSize=10.5,
        leading=19,
        wordWrap="CJK",
        spaceAfter=5,
    )

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title="字典：%s" % word,
    )
    story = []

    heads = [base.get("word") or word]
    if hinfo.get("kx_hanzi") and hinfo["kx_hanzi"] not in heads:
        heads.append(hinfo["kx_hanzi"])
    for extra in re.split(
        r"[、，,;；\s/]+", (base.get("word1") or "").replace("简繁异补充", "")
    ):
        if extra and extra not in heads:
            heads.append(extra)
    story.append(Paragraph(pdf_text("　".join(heads[:6]), has_supp), style_char))

    if hinfo.get("pinyin"):
        story.append(Paragraph(pdf_text(hinfo["pinyin"], has_supp), style_py))

    bits = []
    for label, key in [
        ("简体笔画", "jt_zongbihua"),
        ("康熙笔画", "kx_bihua"),
        ("五行", "wuxing"),
        ("五笔86", "wubi"),
        ("简体部首", "jt_bushou"),
        ("繁体部首", "ft_bushou"),
    ]:
        value = hinfo.get(key)
        if value not in (None, ""):
            bits.append("%s：%s" % (label, value))
    if bits:
        story.append(Paragraph(pdf_text("　·　".join(bits), has_supp), style_meta))

    for title, body in [
        ("康熙字典", base.get("kangxi")),
        ("新华字典", base.get("xinhua")),
        ("中华字典", base.get("zhonghua")),
    ]:
        story.append(Paragraph(pdf_text(title, has_supp), style_h))
        paras = _split_paras(body)
        if paras:
            for p in paras:
                story.append(Paragraph(pdf_text(p, has_supp), style_body))
        else:
            story.append(Paragraph("（此字无%s释义）" % title, style_meta))

    if base.get("word1"):
        story.append(Paragraph(pdf_text("简繁异补充", has_supp), style_h))
        story.append(Paragraph(pdf_text(base["word1"], has_supp), style_body))

    doc.build(story)

    resp = HttpResponse(buf.getvalue(), content_type="application/pdf")
    resp["Content-Disposition"] = "inline; filename*=UTF-8''%s" % quote("%s.pdf" % word)
    return resp


# ---------------------------------------------------------------- 自检


def font_status_api(request):
    """前端用它决定：每个书体能不能画这个字、要不要走图片"""
    char = (request.GET.get("c") or "").strip()
    styles = available_styles()

    payload = []
    for style in styles:
        item = {
            "key": style["key"],
            "label": style["label"],
            "size_mb": style["size_mb"],
        }
        if char:
            used = resolve_style_path(style["key"], char)
            item["covered"] = bool(used) and supports(used, char)
            item["file"] = os.path.basename(used) if used else ""
        payload.append(item)

    try:
        import PIL  # noqa: F401

        has_pillow = True
    except ImportError:
        has_pillow = False
    try:
        import reportlab  # noqa: F401

        has_reportlab = True
    except ImportError:
        has_reportlab = False

    data = {
        "styles": payload,
        "pillow": has_pillow,
        "reportlab": has_reportlab,
        "glyph": bool(payload) and has_pillow,
        "pdf": bool(primary_font()) and has_reportlab,
        "font_dirs": [d for d in FONT_DIRS if d and os.path.isdir(d)],
    }
    msg = "" if payload else "未在字体目录里找到字体文件，请设置 KX_FONT_DIR"
    return JsonResponse({"code": 0, "data": data, "msg": msg})
