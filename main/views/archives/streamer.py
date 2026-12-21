"""
档案标签打印（条幅、姓名标签、柜号标签）
this: myedu/main/views/archives/streamer.py
html: myedu/templates/archives/streamer.html
"""

import json
import logging
from io import BytesIO
from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from main.utils import _get_conn
from main.utils.decorators import archive_perm_required
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from reportlab.lib.utils import ImageReader
from PIL import Image, ImageDraw, ImageFont

logger = logging.getLogger(__name__)

FONT_PATH = "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"
LINE_SPACING = 1.5
STREAMER_COLS = 5
LABEL_COLS = 3
LABEL_ROWS = 6


@login_required
@archive_perm_required
def page(request):
    return render(request, "archives/streamer.html")


@login_required
@archive_perm_required
def unit_list_api(request):
    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute("SELECT BM, BMMC FROM DEPART WHERE PID > 0 ORDER BY BM")
        rows = [
            dict(zip([c[0] for c in cursor.description], r)) for r in cursor.fetchall()
        ]
        cursor.close()
        return JsonResponse({"code": 0, "data": rows})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
@archive_perm_required
def table_api(request):
    unit_id = request.GET.get("unitId", "")
    if not unit_id:
        return JsonResponse({"code": 400})

    # unitId 必须是整数（防 SQL 注入，后端独立校验，不依赖前端）
    try:
        unit_id_int = int(unit_id)
    except (ValueError, TypeError):
        return JsonResponse({"code": 400, "msg": "unitId 格式错误"})

    try:
        page = int(request.GET.get("page", 1))
    except (ValueError, TypeError):
        page = 1
    try:
        page_size = int(request.GET.get("pageSize", 30))
    except (ValueError, TypeError):
        page_size = 30
    page_size = min(max(page_size, 1), 1000)

    offset = (page - 1) * page_size

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()

        cursor.execute(
            """
            SELECT COUNT(*)
            FROM USERS_DEPARTMENT
            LEFT JOIN RS_INFO ON USERS_DEPARTMENT.RSID = RS_INFO.RSID
            WHERE USERS_DEPARTMENT.DEPARTMENTID = ?
        """,
            (unit_id_int,),
        )
        total = cursor.fetchone()[0]

        cursor.execute(
            """
            SELECT RS_INFO.RSID, DEPART.BMMC, XM, RYBH, JG, GH, CH,
                   RYBH + ISNULL(JG,'') + ISNULL(GH,'') + ISNULL(CH,'') AS oldValue
            FROM USERS_DEPARTMENT
            LEFT JOIN RS_INFO ON USERS_DEPARTMENT.RSID = RS_INFO.RSID
            LEFT JOIN DEPART ON USERS_DEPARTMENT.DEPARTMENTID = DEPART.BM
            LEFT JOIN YW_INFO ON USERS_DEPARTMENT.RSID = YW_INFO.RSID
            WHERE USERS_DEPARTMENT.DEPARTMENTID = ?
            ORDER BY RYBH
            OFFSET ? ROWS FETCH NEXT ? ROWS ONLY
        """,
            (unit_id_int, offset, page_size),
        )
        rows = [
            dict(zip([c[0] for c in cursor.description], r)) for r in cursor.fetchall()
        ]
        cursor.close()
        return JsonResponse({"code": 0, "data": rows, "total": total})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
@archive_perm_required
@csrf_exempt
def save_api(request):
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
    except:
        return JsonResponse({"code": 400})

    rows = data.get("rows", [])
    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        for r in rows:
            # RSID 必须是整数（防注入/类型错误）
            try:
                rsid_int = int(r.get("RSID", 0))
            except (ValueError, TypeError):
                continue
            cursor.execute(
                "UPDATE YW_INFO SET CH=?, GH=? WHERE RSID=?",
                (r.get("CH", ""), r.get("GH", ""), rsid_int),
            )
            cursor.execute(
                "UPDATE RS_INFO SET RYBH=?, JG=? WHERE RSID=?",
                (r.get("RYBH", ""), r.get("JG", ""), rsid_int),
            )
        conn.commit()
        cursor.close()
        return JsonResponse({"code": 0, "msg": "保存成功"})
    except Exception as e:
        if conn:
            conn.rollback()
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


def _parse_int_list(raw):
    """把逗号分隔字符串转成 int 列表，非法值跳过"""
    result = []
    for x in str(raw or "").split(","):
        x = x.strip()
        if not x:
            continue
        try:
            result.append(int(x))
        except (ValueError, TypeError):
            continue
    return result


def _load_data(unit_id, rsids):
    conn = _get_conn()
    cursor = conn.cursor()
    if rsids:
        id_list = _parse_int_list(rsids)
        if not id_list:
            cursor.close()
            conn.close()
            return []
        placeholders = ",".join(["?"] * len(id_list))
        sql = f"""
            SELECT RS_INFO.RSID, DEPART.BMMC, XM, RYBH, JG, GH, CH
            FROM USERS_DEPARTMENT
            LEFT JOIN RS_INFO ON USERS_DEPARTMENT.RSID = RS_INFO.RSID
            LEFT JOIN DEPART ON USERS_DEPARTMENT.DEPARTMENTID = DEPART.BM
            LEFT JOIN YW_INFO ON USERS_DEPARTMENT.RSID = YW_INFO.RSID
            WHERE RS_INFO.RSID IN ({placeholders}) ORDER BY RYBH
        """
        cursor.execute(sql, id_list)
    else:
        try:
            unit_id_int = int(unit_id)
        except (ValueError, TypeError):
            cursor.close()
            conn.close()
            return []
        cursor.execute(
            """
            SELECT RS_INFO.RSID, DEPART.BMMC, XM, RYBH, JG, GH, CH
            FROM USERS_DEPARTMENT
            LEFT JOIN RS_INFO ON USERS_DEPARTMENT.RSID = RS_INFO.RSID
            LEFT JOIN DEPART ON USERS_DEPARTMENT.DEPARTMENTID = DEPART.BM
            LEFT JOIN YW_INFO ON USERS_DEPARTMENT.RSID = YW_INFO.RSID
            WHERE USERS_DEPARTMENT.DEPARTMENTID = ? ORDER BY RYBH
        """,
            (unit_id_int,),
        )
    rows = [dict(zip([c[0] for c in cursor.description], r)) for r in cursor.fetchall()]
    cursor.close()
    conn.close()
    return rows


def _load_gh_ch(unit_id):
    conn = _get_conn()
    cursor = conn.cursor()
    try:
        unit_id_int = int(unit_id)
    except (ValueError, TypeError):
        cursor.close()
        conn.close()
        return []
    cursor.execute(
        "SELECT DISTINCT GH, CH FROM BMGL WHERE TID=? AND GH IS NOT NULL AND GH<>''",
        (unit_id_int,),
    )
    rows = [dict(zip([c[0] for c in cursor.description], r)) for r in cursor.fetchall()]
    cursor.close()
    conn.close()
    return rows


def _load_names_by_ghch(unit_id, gh, ch):
    conn = _get_conn()
    cursor = conn.cursor()
    try:
        unit_id_int = int(unit_id)
    except (ValueError, TypeError):
        cursor.close()
        conn.close()
        return []
    cursor.execute(
        """
        SELECT CASE LEN(TNAME) WHEN 2 THEN SUBSTRING(TNAME,1,1)+'  '+SUBSTRING(TNAME,2,10) ELSE TNAME END AS TNAME
        FROM BMGL WHERE TID=? AND GH=? AND CH=? ORDER BY DABH
    """,
        (unit_id_int, gh, ch),
    )
    rows = [r[0] for r in cursor.fetchall()]
    cursor.close()
    conn.close()
    return rows


# ==================== 条幅打印 ====================


@login_required
@archive_perm_required
def print_streamer_api(request):
    unit_id = request.GET.get("unitId", "")
    rsids = request.GET.get("rsids", "")

    rows = _load_data(unit_id, rsids)
    if not rows:
        return HttpResponse("无数据", content_type="text/plain")

    page_w, page_h = A4
    scale = 2
    pw, ph = int(page_w * scale), int(page_h * scale)
    col_w = pw / STREAMER_COLS

    ft = ImageFont.truetype(FONT_PATH, int(18 * scale))
    fr = ImageFont.truetype(FONT_PATH, int(50 * scale))
    fv = ImageFont.truetype(FONT_PATH, int(25 * scale))
    fj = ImageFont.truetype(FONT_PATH, int(35 * scale))

    ch_w = fr.getbbox("测")[2] - fr.getbbox("测")[0]
    lg = 3
    th = 50
    rh = int(50 * lg)
    jh = int(35 * lg)

    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    pages = (len(rows) + STREAMER_COLS - 1) // STREAMER_COLS

    for pg in range(pages):
        img = Image.new("RGB", (pw, ph), "white")
        d = ImageDraw.Draw(img)

        for i in range(STREAMER_COLS):
            idx = pg * STREAMER_COLS + i
            if idx >= len(rows):
                break
            r = rows[idx]
            x0 = i * col_w
            xc = x0 + col_w / 2
            xl = xc - ch_w / 2

            if i < STREAMER_COLS - 1:
                d.line([(x0 + col_w, 0), (x0 + col_w, ph)], fill="black", width=2)

            bmmc = r.get("BMMC", "")
            for ln, line in enumerate(
                [bmmc[i : i + 4] for i in range(0, len(bmmc), 4)]
            ):
                w = ft.getbbox(line)[2] - ft.getbbox(line)[0]
                d.text((xc - w / 2, 40 + ln * th), line, fill="black", font=ft)

            d.text((xl, 130), "编", fill="red", font=fr)
            d.text((xl, 250), "号", fill="red", font=fr)
            rybh = str(r.get("RYBH", ""))
            w = fv.getbbox(rybh)[2] - fv.getbbox(rybh)[0]
            d.text((xc - w / 2, 400), rybh, fill="black", font=fv)

            d.text((xl, 490), "姓", fill="red", font=fr)
            d.text((xl, 610), "名", fill="red", font=fr)
            xm = r.get("XM", "")
            if len(xm) == 2:
                xm = xm[0] + " " + xm[1]
            for ci, ch in enumerate(xm):
                w = fr.getbbox(ch)[2] - fr.getbbox(ch)[0]
                d.text((xc - w / 2, 760 + ci * rh), ch, fill="black", font=fr)

            d.text((xl, 1200), "籍", fill="red", font=fr)
            d.text((xl, 1340), "贯", fill="red", font=fr)
            for ln, line in enumerate(
                [
                    str(r.get("JG", ""))[i : i + 2]
                    for i in range(0, len(str(r.get("JG", ""))), 2)
                ]
            ):
                w = fj.getbbox(line)[2] - fj.getbbox(line)[0]
                d.text((xc - w / 2, 1450 + ln * jh), line, fill="black", font=fj)

        buf_img = BytesIO()
        img.save(buf_img, format="PNG")
        buf_img.seek(0)
        c.drawImage(ImageReader(buf_img), 0, 0, width=page_w, height=page_h)
        c.showPage()

    c.save()
    buf.seek(0)
    return HttpResponse(buf, content_type="application/pdf")


# ==================== 姓名标签打印 ====================


@login_required
@archive_perm_required
def print_label_api(request):
    unit_id = request.GET.get("unitId", "")
    rsids = request.GET.get("rsids", "")
    per_page = LABEL_COLS * LABEL_ROWS

    rows = _load_data(unit_id, rsids)
    if not rows:
        return HttpResponse("无数据", content_type="text/plain")

    page_w, page_h = A4
    cell_w = page_w / LABEL_COLS
    cell_h = page_h / LABEL_ROWS

    font1 = ImageFont.truetype(FONT_PATH, 20)
    font2 = ImageFont.truetype(FONT_PATH, 30)

    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    pages = (len(rows) + per_page - 1) // per_page

    def text_width(draw, text, font_obj):
        bbox = draw.textbbox((0, 0), str(text), font=font_obj)
        return bbox[2] - bbox[0]

    for pg in range(pages):
        img = Image.new("RGB", (int(page_w), int(page_h)), "white")
        d = ImageDraw.Draw(img)

        for i in range(per_page):
            idx = pg * per_page + i
            if idx >= len(rows):
                break

            r = rows[idx]
            x = (i % LABEL_COLS) * cell_w + 15
            y = (i // LABEL_COLS) * cell_h

            # 第一行：柜号、层号分开画
            cur_x = x
            red_text = "柜号:"
            d.text((cur_x, y), red_text, fill="red", font=font1)
            cur_x += text_width(d, red_text, font1)

            gh_text = str(r.get("GH", ""))
            d.text((cur_x, y), gh_text, fill="black", font=font1)
            cur_x += text_width(d, gh_text, font1) + 12

            red_text2 = "层号:"
            d.text((cur_x, y), red_text2, fill="red", font=font1)
            cur_x += text_width(d, red_text2, font1)

            ch_text = str(r.get("CH", ""))
            d.text((cur_x, y), ch_text, fill="black", font=font1)

            # 第二行：姓名分开画，黑字略向下对齐
            xm = r.get("XM", "")
            if len(xm) == 2:
                xm = xm[0] + "  " + xm[1]

            label_y = y + cell_h / 3
            d.text((x, label_y), "姓名:", fill="red", font=font2)
            name_x = x + text_width(d, "姓名:", font2)
            d.text((name_x, label_y + 2), str(xm), fill="black", font=font2)

        buf_img = BytesIO()
        img.save(buf_img, format="PNG")
        buf_img.seek(0)
        c.drawImage(ImageReader(buf_img), 0, 0, width=page_w, height=page_h)
        c.showPage()

    c.save()
    buf.seek(0)
    return HttpResponse(buf, content_type="application/pdf")


# ==================== 柜号标签打印 ====================

CABINET_SETTINGS = {
    3: dict(size=40, spacing_h=75, spacing_w=100),
    4: dict(size=35, spacing_h=70, spacing_w=90),
    5: dict(size=28, spacing_h=65, spacing_w=80),
    6: dict(size=24, spacing_h=50, spacing_w=60),
    7: dict(size=22, spacing_h=45, spacing_w=50),
    8: dict(size=20, spacing_h=45, spacing_w=50),
}


@login_required
@archive_perm_required
def print_cabinet_api(request):
    unit_id = request.GET.get("unitId", "")
    direction = request.GET.get("direction", "h")
    try:
        page_qty = int(request.GET.get("pageQty", 5))
    except (ValueError, TypeError):
        page_qty = 5
    page_qty = min(max(page_qty, 1), 8)

    gh_ch_rows = _load_gh_ch(unit_id)
    if not gh_ch_rows:
        return HttpResponse("无数据", content_type="text/plain")

    page_w, page_h = A4
    scale = 2
    pw, ph = int(page_w * scale), int(page_h * scale)

    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    pages = (len(gh_ch_rows) + page_qty - 1) // page_qty

    def measure(draw, text, font_obj):
        bbox = draw.textbbox((0, 0), str(text), font=font_obj)
        return bbox[2] - bbox[0], bbox[3] - bbox[1]

    def char_bbox(draw, ch_char, font_obj):
        bbox = draw.textbbox((0, 0), ch_char, font=font_obj)
        return bbox[2] - bbox[0], bbox[3] - bbox[1]

    def clean_name(name):
        s = str(name).strip()
        s = s.replace("  ", "").replace(" ", "")
        return s

    def fit_font_to_fill(
        draw,
        names,
        area_w,
        area_h,
        vertical_name,
        max_font_size,
        char_gap_ratio=0.08,
        name_gap_ratio=0.45,
    ):
        names = [clean_name(n) for n in names if clean_name(n)]
        if not names:
            return ImageFont.truetype(FONT_PATH, max_font_size)

        max_len = max(len(n) for n in names)
        min_size = 6
        size = max_font_size
        best_font = ImageFont.truetype(FONT_PATH, min_size)

        while size >= min_size:
            font = ImageFont.truetype(FONT_PATH, size)
            glyph_w, glyph_h = measure(draw, "测", font)
            char_gap = max(int(glyph_h * char_gap_ratio), 1)
            name_gap = max(int(glyph_w * name_gap_ratio), 2)

            if vertical_name:
                char_step = glyph_h + char_gap
                col_step = glyph_w + name_gap
                block_h = max_len * char_step - char_gap
                total_w = len(names) * col_step - name_gap
                if block_h <= area_h and total_w <= area_w:
                    best_font = font
                    break
            else:
                char_step_x = glyph_w + char_gap
                name_step_y = glyph_h + name_gap
                block_w = max_len * char_step_x - char_gap
                total_h = len(names) * name_step_y - name_gap
                if block_w <= area_w and total_h <= area_h:
                    best_font = font
                    break
            size -= 1
        return best_font

    for pg in range(pages):
        if direction == "v":
            img = Image.new("RGB", (ph, pw), "white")
            d = ImageDraw.Draw(img)
            cell_w = ph / page_qty
            cell_h = pw
        else:
            img = Image.new("RGB", (pw, ph), "white")
            d = ImageDraw.Draw(img)
            cell_w = pw
            cell_h = ph / page_qty

        cell_min = min(cell_w, cell_h)
        base_font_size = max(int(cell_min * 0.35), 12)

        for i in range(page_qty):
            idx = pg * page_qty + i
            if idx >= len(gh_ch_rows):
                break

            r = gh_ch_rows[idx]
            gh, ch = r["GH"], r["CH"]
            names = _load_names_by_ghch(unit_id, gh, ch) or []
            names = [clean_name(n) for n in names if clean_name(n)]

            label_font_size = max(int(base_font_size * 0.45), 10)
            label_font = ImageFont.truetype(FONT_PATH, label_font_size)
            pad = max(int(cell_min * 0.03), 6)

            if direction == "v":
                x0 = i * cell_w
                if i > 0:
                    d.line([(x0, 0), (x0, cell_h)], fill="black", width=1)

                label_text1 = f"柜号{gh}"
                label_text2 = f"层号{ch}"
                lw1, lh1 = measure(d, label_text1, label_font)
                lw2, lh2 = measure(d, label_text2, label_font)
                label_block_w = max(lw1, lw2)
                label_block_h = lh1 + lh2 + pad // 2

                # 旋转前：标签放到底部，旋转后在格子左侧
                label_x = x0 + pad
                label_y = cell_h - label_block_h - pad
                d.text((label_x, label_y), label_text1, fill="red", font=label_font)
                d.text(
                    (label_x, label_y + lh1 + pad // 2),
                    label_text2,
                    fill="red",
                    font=label_font,
                )

                # 旋转前姓名区在标签上方
                name_x0 = x0 + pad
                name_x1 = x0 + cell_w - pad
                name_y0 = pad
                name_y1 = label_y - pad
                area_w = max(name_x1 - name_x0, 1)
                area_h = max(name_y1 - name_y0, 1)

                if names:
                    cur_font = fit_font_to_fill(
                        d,
                        names,
                        area_w,
                        area_h,
                        vertical_name=False,
                        max_font_size=base_font_size,
                    )
                    glyph_w, glyph_h = measure(d, "测", cur_font)
                    char_gap = max(int(glyph_h * 0.08), 1)
                    name_gap = max(int(glyph_w * 0.45), 2)

                    char_step_x = glyph_w + char_gap
                    name_step_y = glyph_h + name_gap
                    max_len = max(len(n) for n in names)

                    block_w = max_len * char_step_x - char_gap
                    total_h = len(names) * name_step_y - name_gap

                    offset_x = max((area_w - block_w) / 2, 0)
                    offset_y = max((area_h - total_h) / 2, 0)

                    for ni, name in enumerate(names):
                        color = "blue" if ni % 5 == 0 else "black"
                        by = name_y0 + offset_y + ni * name_step_y

                        if len(name) == 1:
                            w, _ = char_bbox(d, name[0], cur_font)
                            cx = name_x0 + offset_x + (block_w - w) / 2
                            d.text((cx, by), name[0], fill=color, font=cur_font)
                        else:
                            total_chars_w = sum(
                                char_bbox(d, ch0, cur_font)[0] for ch0 in name
                            )
                            free_space = max(block_w - total_chars_w, 0)
                            step = free_space / (len(name) - 1)

                            cur_x = name_x0 + offset_x
                            for ch_char in name:
                                d.text((cur_x, by), ch_char, fill=color, font=cur_font)
                                w, _ = char_bbox(d, ch_char, cur_font)
                                cur_x += w + step

            else:
                y0 = i * cell_h
                if i > 0:
                    d.line([(0, y0), (pw, y0)], fill="black", width=1)

                label_text1 = f"柜号{gh}"
                label_text2 = f"层号{ch}"
                lw1, lh1 = measure(d, label_text1, label_font)
                lw2, lh2 = measure(d, label_text2, label_font)
                label_block_w = max(lw1, lw2)
                label_block_h = lh1 + lh2 + pad // 2

                label_x = pad
                label_y = y0 + (cell_h - label_block_h) / 2
                d.text((label_x, label_y), label_text1, fill="red", font=label_font)
                d.text(
                    (label_x, label_y + lh1 + pad // 2),
                    label_text2,
                    fill="red",
                    font=label_font,
                )

                name_x0 = label_x + label_block_w + pad * 2
                name_x1 = pw - pad
                name_y0 = y0 + pad
                name_y1 = y0 + cell_h - pad
                area_w = max(name_x1 - name_x0, 1)
                area_h = max(name_y1 - name_y0, 1)

                if names:
                    cur_font = fit_font_to_fill(
                        d,
                        names,
                        area_w,
                        area_h,
                        vertical_name=True,
                        max_font_size=base_font_size,
                    )
                    glyph_w, glyph_h = measure(d, "测", cur_font)
                    char_gap = max(int(glyph_h * 0.08), 1)
                    name_gap = max(int(glyph_w * 0.45), 2)

                    char_step_y = glyph_h + char_gap
                    col_step = glyph_w + name_gap
                    max_len = max(len(n) for n in names)

                    block_h = max_len * char_step_y - char_gap
                    total_w = len(names) * col_step - name_gap

                    offset_x = max((area_w - total_w) / 2, 0)
                    offset_y = max((area_h - block_h) / 2, 0)

                    for ni, name in enumerate(names):
                        color = "blue" if ni % 5 == 0 else "black"
                        bx = name_x0 + offset_x + ni * col_step

                        if len(name) == 1:
                            _, h = char_bbox(d, name[0], cur_font)
                            cy = name_y0 + offset_y + (block_h - h) / 2
                            d.text((bx, cy), name[0], fill=color, font=cur_font)
                        else:
                            total_chars_h = sum(
                                char_bbox(d, ch0, cur_font)[1] for ch0 in name
                            )
                            free_space = max(block_h - total_chars_h, 0)
                            step = free_space / (len(name) - 1)

                            cur_y = name_y0 + offset_y
                            for ch_char in name:
                                d.text((bx, cur_y), ch_char, fill=color, font=cur_font)
                                _, h = char_bbox(d, ch_char, cur_font)
                                cur_y += h + step

        if direction == "v":
            img = img.rotate(90, expand=True)
            img = img.resize((pw, ph))

        buf_img = BytesIO()
        img.save(buf_img, format="PNG")
        buf_img.seek(0)
        c.drawImage(ImageReader(buf_img), 0, 0, width=page_w, height=page_h)
        c.showPage()

    c.save()
    buf.seek(0)
    return HttpResponse(buf, content_type="application/pdf")
