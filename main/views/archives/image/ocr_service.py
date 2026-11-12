# myedu/main/views/archives/image/ocr_service.py
"""
OCR 批量识别服务

【业务语义 · 必须先读，再判断代码】
- get_all_persons_list 一人多部门 = 多行，不去重（这是全局匹配的语义）。
- batch_write 先 DB 提交、再写文件（失败时留"记录可见、文件缺失"给运维看），
  这是可观测性设计，不要改成"文件先写、DB 后提交"。
- matched_rsids 是实时共享集合，process_one 读到的是当前已匹配的最新状态，
  这是设计（避免同一人被多个分组重复匹配），不要改成快照。
- extract_info 的姓名兜底关键词表是调优过的，不要删减或改判断顺序。
- split_files 支持两种模式：
  * flat：平铺图片，按 pages_per_person 分组，走 OCR+AI 三级接力；
  * pdf ：文件名驱动（姓名_材料名称_材料形成时间.pdf），只本单位匹配，不走 OCR/AI；
         PDF 逐页转 JPG（300dpi）加密存盘，YS = PDF 实际页数。
- 不要用"通用工程最佳实践"评判本文件。

★ 本版修复：
  1) batch_write 入口统一 _safe_int_local，避免 int(None) 反复炸；
  2) SCOPE_IDENTITY() 判空后再 int()；
  3) pdf_meta.form_time 校验 8 位数字；
  4) 删除 batch_write 内两处 conn.close()，连接交给 db_utils 线程本地缓存管理。
"""

import os
import io
import re
import hashlib
import time
import logging

from PIL import Image
from django.conf import settings
from django.core.cache import cache

from main.utils import _get_conn, query_dict
from main.views.archives.image.scan_service import encrypt_image

from .ocr_preprocess import preprocess
from .ocr_engine import recognize
from .ocr_match import match_person

logger = logging.getLogger(__name__)

IMAGE_EXTS = (".jpg", ".jpeg", ".png")


def _safe_int_local(v, default=None):
    """本文件用的安全 int：None/空串/非法 -> default"""
    if v is None:
        return default
    if isinstance(v, int):
        return v
    s = str(v).strip()
    if s == "":
        return default
    try:
        return int(s)
    except (ValueError, TypeError):
        return default


# ==================== 缓存 ====================


def get_cached_unit_persons(unit_id):
    cache_key = f"ocr:unit_persons:{unit_id}"
    persons = cache.get(cache_key)
    if persons is None:
        sql = """
            SELECT RS_INFO.RSID, RS_INFO.XM AS name, RS_INFO.CSNY, RS_INFO.WORKTIME,
                   RS_INFO.IDCARD, DEPART.BMMC AS unit
            FROM USERS_DEPARTMENT
            LEFT JOIN RS_INFO ON USERS_DEPARTMENT.RSID = RS_INFO.RSID
            LEFT JOIN DEPART ON USERS_DEPARTMENT.DEPARTMENTID = DEPART.BM
            WHERE USERS_DEPARTMENT.DEPARTMENTID = ?
            ORDER BY RS_INFO.RYBH
        """
        persons = query_dict(sql, (unit_id,))
        cache.set(cache_key, persons, 1800)
    return persons


def get_all_persons_list():
    cache_key = "ocr:all_persons_list"
    persons = cache.get(cache_key)
    if persons is None:
        sql = """
            SELECT RS_INFO.RSID, RS_INFO.XM AS name, RS_INFO.CSNY, RS_INFO.WORKTIME,
                   RS_INFO.IDCARD, DEPART.BMMC AS unit
            FROM RS_INFO
            LEFT JOIN USERS_DEPARTMENT ON RS_INFO.RSID = USERS_DEPARTMENT.RSID
            LEFT JOIN DEPART ON USERS_DEPARTMENT.DEPARTMENTID = DEPART.BM
        """
        persons = query_dict(sql)
        cache.set(cache_key, persons, 7200)
    return persons


def get_cached_arch_info(rsid, fl, fyear, fmonth, fday, ys, cltm=""):
    cache_key = f"ocr:archinfo:{rsid}:{fl}:{fyear}:{fmonth}:{fday}:{ys}:{cltm}"
    info = cache.get(cache_key)
    if info is None:
        sql = """SELECT ARCHID, XH, YS, CLTM, FYEAR, FMONTH, FDAY 
                 FROM RS_ARCHINFO 
                 WHERE RSID=? AND FL=? AND FYEAR=? AND YS=?"""
        params = [int(rsid), int(fl), int(fyear), int(ys)]
        if fmonth:
            sql += " AND FMONTH=?"
            params.append(int(fmonth))
        if fday:
            sql += " AND FDAY=?"
            params.append(int(fday))
        if cltm:
            sql += " AND CLTM=?"
            params.append(cltm)
        rows = query_dict(sql, params)
        if rows:
            records = []
            for r in rows:
                table_name = f"RS_DESCRIPT_{rsid}"
                uploaded = query_dict(
                    f"SELECT COUNT(*) AS cnt FROM {table_name} WHERE Archid=?",
                    (r["ARCHID"],),
                )
                r["uploaded"] = uploaded[0]["cnt"] if uploaded else 0
                records.append(r)
            info = {"exists": True, "records": records}
        else:
            info = {"exists": False, "records": []}
        cache.set(cache_key, info, 1800)
    return info


# ==================== 正则提取 ====================


def extract_info(text):
    if not text:
        return {"name": None, "csny": None, "worktime": None, "idcard": None}

    info = {"name": None, "csny": None, "worktime": None, "idcard": None}

    field_chars = {
        "性",
        "别",
        "出",
        "政",
        "职",
        "文",
        "岗",
        "身",
        "民",
        "年",
        "学",
        "专",
        "技",
        "务",
        "位",
        "类",
        "度",
        "号",
        "科",
        "级",
    }
    field_words = {
        "政治",
        "出生",
        "身份",
        "民族",
        "文化",
        "职务",
        "岗位",
        "专业",
        "年度",
        "学历",
        "面貌",
        "类别",
        "等级",
    }

    name = None
    m = re.search(r"姓名\s*[：:]\s*([\u4e00-\u9fa5]{2,4})", text)
    if m:
        name = m.group(1)

    if not name:
        m = re.search(
            r"姓[^\u4e00-\u9fa5]*名[^\u4e00-\u9fa5]*([\u4e00-\u9fa5]{2,4})", text
        )
        if m:
            candidate = m.group(1)
            if len(candidate) == 3:
                if candidate[-1] in field_chars:
                    candidate = candidate[:2]
            elif len(candidate) == 4:
                if candidate[-2:] in field_words:
                    candidate = candidate[:2]
                elif candidate[-1] in field_chars:
                    candidate = candidate[:3]
            name = candidate

    if not name:
        m = re.search(r"([\u4e00-\u9fa5]{2,4})同志", text)
        if m:
            name = m.group(1)

    if not name:
        exclude = {
            "关于",
            "根据",
            "按照",
            "现将",
            "同意",
            "批准",
            "以上",
            "以下",
            "第一",
            "第二",
            "第三",
            "本表",
            "材料",
            "档案",
            "干部",
            "人事",
            "单位",
            "部门",
            "职务",
            "职称",
            "学历",
            "学位",
            "毕业",
            "工作",
            "年度",
            "考核",
            "登记",
            "志愿",
            "申请",
            "审批",
            "报告",
            "通知",
            "团结",
            "政治",
            "党员",
            "团员",
            "群众",
            "中共",
            "民族",
            "汉族",
            "文化",
            "程度",
            "大学",
            "本科",
            "大专",
            "中专",
            "高中",
            "初中",
            "小学",
            "出生",
            "年月",
            "参加",
            "身份",
            "号码",
            "性别",
            "男女",
            "贵州",
            "贵州省",
            "贵州省事",
            "盘州",
            "盘州市",
            "柏果",
            "洒基",
            "事业单位",
            "工作人员",
            "特岗教师",
            "二级教师",
            "教师",
            "班主任",
            "数学",
            "语文",
            "英语",
            "教育教学",
        }
        words = re.findall(r"[\u4e00-\u9fa5]{2,4}", text)
        for w in words:
            if w not in exclude:
                name = w
                break

    info["name"] = name

    m = re.search(
        r"(?:出生年月|出生日期|出生时间)\s*[：:，,\s]*\s*(\d{4})\s*[.年、,\s]*\s*(\d{1,2})",
        text,
    )
    if m:
        info["csny"] = m.group(1) + m.group(2).zfill(2)

    m = re.search(
        r"(?:参加工作|参工时间|参加工作时间|参加革命工作|入伍时间|工龄起算)\s*[：:，,\s]*\s*(\d{4})\s*[.年、,\s]*\s*(\d{1,2})",
        text,
    )
    if m:
        info["worktime"] = m.group(1) + m.group(2).zfill(2)

    m = re.search(
        r"(?:身份证号|身份证号码|身份证编号|公民身份号码|证件号码)\s*[：:，,\s]*\s*(\d{17}[\dXx])",
        text,
    )
    if not m:
        m = re.search(r"(\d{17}[\dXx])", text)
    if m:
        info["idcard"] = m.group(1)

    return info


# ==================== 文件处理 ====================


def _parse_pdf_name(filename):
    """解析 PDF 文件名：
      姓名_材料名称_材料形成时间.pdf          → 3 段
      姓名_出生年月_材料名称_材料形成时间.pdf  → 4 段
    返回 dict 或 None（格式不符）
    """
    base = os.path.splitext(filename)[0]
    parts = base.split("_")

    if len(parts) == 3:
        name, material, form_time = parts
        csny = None
    elif len(parts) == 4:
        name, csny, material, form_time = parts
        if not (csny.isdigit() and len(csny) == 6):
            return None
    else:
        return None

    if not name or not material:
        return None
    if not (form_time.isdigit() and len(form_time) == 8):
        return None
    if csny and not (csny.isdigit() and len(csny) == 6):
        return None

    return {
        "name": name,
        "csny": csny,
        "material": material,
        "form_time": form_time,
    }


def split_files(auto_scan_dir, pages_per_person, mode="flat"):
    if mode == "pdf":
        groups = []
        for f in sorted(os.listdir(auto_scan_dir)):
            if not f.lower().endswith(".pdf"):
                continue
            parsed = _parse_pdf_name(f)
            if not parsed:
                logger.warning(f"[pdf] 文件名格式不符，跳过: {f}")
                continue
            groups.append(
                {
                    "name": parsed["name"],
                    "csny": parsed["csny"],
                    "material": parsed["material"],
                    "form_time": parsed["form_time"],
                    "files": [f],
                }
            )
        return groups

    # flat
    files = sorted(
        f for f in os.listdir(auto_scan_dir) if f.lower().endswith(IMAGE_EXTS)
    )
    groups = []
    for i in range(0, len(files), pages_per_person):
        group = files[i : i + pages_per_person]
        if len(group) == pages_per_person:
            groups.append(group)
    return groups


def _match_unit_only_by_name(ocr_info, unit_persons, matched_rsids):
    """pdf 模式专用：只在本单位按姓名匹配，绝不跨单位、不走 AI。
    规则：
      - 姓名在本单位唯一 → matched/rule
      - 同名 + 带出生年月（_YYYYMM）→ 用出生年月过滤，过滤后唯一 → matched/rule
      - 同名 + 无出生年月 / 过滤后仍多人 → not_found（不处理，文件保留，用户改名后重扫）
      - 本单位无此人 → not_found
    """
    name = ocr_info.get("name")
    csny = ocr_info.get("csny")

    if not name:
        return {
            "status": "not_found",
            "person": None,
            "candidates": [],
            "match_by": "姓名为空",
            "source": "system",
        }

    available = [p for p in unit_persons if p["RSID"] not in matched_rsids]
    exact = [p for p in available if p["name"] == name]

    if not exact:
        return {
            "status": "not_found",
            "person": None,
            "candidates": [],
            "match_by": "本单位无此人",
            "source": "system",
        }

    if len(exact) == 1:
        return {
            "status": "matched",
            "person": exact[0],
            "candidates": [],
            "match_by": "本单位姓名精确",
            "source": "rule",
        }

    if csny:
        filtered = [
            p for p in exact if p.get("CSNY") and str(p["CSNY"]).startswith(csny)
        ]
        if len(filtered) == 1:
            return {
                "status": "matched",
                "person": filtered[0],
                "candidates": [],
                "match_by": "本单位姓名+出生年月",
                "source": "rule",
            }
        exact = filtered

    # 同名且无法区分 → not_found（不处理，文件保留，用户改名后重扫）
    return {
        "status": "not_found",
        "person": None,
        "candidates": [],
        "match_by": f"本单位同名{len(exact)}人,无法区分",
        "source": "system",
    }


def process_one(idx, group, scan_dir, unit_persons, all_persons, matched_rsids):
    if isinstance(group, dict) and group.get("material") is not None:
        # ===== pdf 模式：文件名驱动，只本单位，不走 OCR/AI =====
        ocr_info = {
            "name": group["name"],
            "csny": group["csny"],
            "worktime": None,
            "idcard": None,
        }
        full_text = ""
        result_files = group["files"]
        match_result = _match_unit_only_by_name(ocr_info, unit_persons, matched_rsids)
        pdf_meta = {
            "material": group["material"],
            "form_time": group["form_time"],
        }
    else:
        # ===== flat 原样 =====
        files = group
        first_file = files[0]
        filepath = os.path.join(scan_dir, first_file)
        full_text, ocr_info = ocr_first_page(filepath)
        match_result = match_person(
            ocr_info, unit_persons, all_persons, matched_rsids, full_text
        )
        result_files = group
        pdf_meta = None

    matched_p = match_result["person"]
    if matched_p:
        matched_p = {
            "RSID": matched_p.get("RSID"),
            "name": matched_p.get("name") or matched_p.get("XM") or "",
            "CSNY": matched_p.get("CSNY") or "",
            "WORKTIME": matched_p.get("WORKTIME") or "",
            "unit": matched_p.get("unit") or "",
        }

    item = {
        "index": idx + 1,
        "files": result_files,
        "first_file": result_files[0],
        "last_file": result_files[-1],
        "ocr_text": full_text[:500],
        "ocr_name": ocr_info.get("name") or "",
        "ocr_csny": ocr_info.get("csny") or "",
        "ocr_worktime": ocr_info.get("worktime") or "",
        "ocr_idcard": ocr_info.get("idcard") or "",
        "match_status": match_result["status"],
        "matched_person": matched_p,
        "candidates": match_result["candidates"],
        "match_by": match_result["match_by"],
        "source": match_result.get("source", "rule"),
        "qwen_reason": match_result.get("qwen_reason", ""),
    }
    if pdf_meta:
        item["pdf_meta"] = pdf_meta
    return idx, item


# ==================== OCR 单张图片 ====================


def ocr_first_page(image_path):
    try:
        with open(image_path, "rb") as f:
            file_md5 = hashlib.md5(f.read()).hexdigest()
        cache_key = f"ocr:text:{file_md5}"
    except OSError:
        cache_key = None

    if cache_key:
        cached_text = cache.get(cache_key)
        if cached_text:
            logger.debug(f"OCR 缓存命中: {image_path}")
            info = extract_info(cached_text)
            return cached_text, info

    start_time = time.time()
    processed = preprocess(image_path)
    if processed is None:
        return "", {"name": None, "csny": None, "worktime": None, "idcard": None}

    preprocess_time = time.time() - start_time
    full_text = recognize(processed)
    ocr_time = time.time() - start_time - preprocess_time
    logger.info(
        f"OCR 完成: {image_path} "
        f"(预处理 {preprocess_time:.2f}s, 引擎识别 {ocr_time:.2f}s)"
    )

    info = extract_info(full_text)
    if cache_key and full_text:
        cache.set(cache_key, full_text, 1800)
    return full_text, info


# ==================== PDF ====================


def generate_preview_pdf(auto_scan_dir, files):
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    from reportlab.lib.utils import ImageReader

    buffer = io.BytesIO()
    page_w, page_h = A4
    c = canvas.Canvas(buffer, pagesize=A4)

    for f in files:
        filepath = os.path.join(auto_scan_dir, f)
        try:
            if f.lower().endswith(".pdf"):
                import fitz

                doc = fitz.open(filepath)
                for page in doc:
                    pix = page.get_pixmap(dpi=150)
                    img_bytes = pix.tobytes("jpeg")
                    buf = io.BytesIO(img_bytes)
                    buf.seek(0)
                    # 按页宽高比缩放
                    img = Image.open(buf)
                    img_w, img_h = img.size
                    scale = min(page_w / img_w, page_h / img_h) * 0.9
                    new_w, new_h = img_w * scale, img_h * scale
                    x = (page_w - new_w) / 2
                    y = (page_h - new_h) / 2
                    buf.seek(0)
                    c.drawImage(ImageReader(buf), x, y, width=new_w, height=new_h)
                    c.showPage()
                doc.close()
            else:
                img = Image.open(filepath)
                if img.mode in ("RGBA", "LA", "P"):
                    img = img.convert("RGB")
                img_w, img_h = img.size
                scale = min(page_w / img_w, page_h / img_h) * 0.9
                new_w = img_w * scale
                new_h = img_h * scale
                x = (page_w - new_w) / 2
                y = (page_h - new_h) / 2
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=85)
                buf.seek(0)
                c.drawImage(ImageReader(buf), x, y, width=new_w, height=new_h)
                c.showPage()
        except Exception as e:
            logger.error(f"PDF preview error: {filepath}, {e}")
    c.save()
    buffer.seek(0)
    return buffer.getvalue()


def generate_existing_pdf(rsid, fl, archid, image_type="YS"):
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    from reportlab.lib.utils import ImageReader
    from main.views.archives.image.scan_service import build_image_dir, decrypt_image

    image_dir = build_image_dir(image_type, rsid, fl, archid)
    buffer = io.BytesIO()
    page_w, page_h = A4
    c = canvas.Canvas(buffer, pagesize=A4)

    if os.path.exists(image_dir):
        image_files = sorted(
            f for f in os.listdir(image_dir) if f.lower().endswith(IMAGE_EXTS)
        )
        for img_file in image_files:
            try:
                img = decrypt_image(os.path.join(image_dir, img_file))
                if img.mode in ("RGBA", "LA", "P"):
                    img = img.convert("RGB")
                img_w, img_h = img.size
                scale = min(page_w / img_w, page_h / img_h) * 0.9
                new_w = img_w * scale
                new_h = img_h * scale
                x = (page_w - new_w) / 2
                y = (page_h - new_h) / 2
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=85)
                buf.seek(0)
                c.drawImage(ImageReader(buf), x, y, width=new_w, height=new_h)
                c.showPage()
            except Exception as e:
                logger.error(f"PDF error: {img_file}, {e}")

    c.save()
    buffer.seek(0)
    return buffer.getvalue()


# ==================== 写入 ====================

# ==================== 写入白名单 ====================
# 精确匹配：只放行这些固定的 match_by 文案
ALLOWED_MATCH_BY_EXACT = {
    "本单位身份证匹配",
    "本单位姓名精确",
    "本单位精确+时间",
    "本单位模糊匹配",
    "本单位模糊+时间",
    "本单位姓名+出生年月",  # pdf 模式同名匹配
    "全局跨单位匹配",
    "全局跨单位+时间",
    "人工修正",
}

# 前缀匹配：AI 纠错/近似候选 的所有子类型都放行
# 例如 "AI纠错(姓名)"、"AI纠错(姓名+时间)"、"AI纠错(身份证)"、
#      "本单位近似AI"、"全局近似AI"
ALLOWED_MATCH_BY_PREFIX = (
    "AI纠错",
    "本单位近似AI",
    "全局近似AI",
)


def _is_allowed_match_by(match_by):
    """写入白名单校验：精确集合 + 前缀集合。"""
    if not match_by:
        return False
    if match_by in ALLOWED_MATCH_BY_EXACT:
        return True
    return any(match_by.startswith(p) for p in ALLOWED_MATCH_BY_PREFIX)


def _upsert_descript(
    cursor, table_name, archid, sxh, dst_filename, file_size, pdfkey, path
):
    cursor.execute(
        f"SELECT COUNT(*) FROM {table_name} WHERE Archid=? AND Sxh=?",
        (archid, sxh),
    )
    if cursor.fetchone()[0]:
        cursor.execute(
            f"UPDATE {table_name} SET Oldfilename=?, Newfilename=?, Length=?, "
            f"Pdfkey=?, Path=?, uptime=GETDATE() WHERE Archid=? AND Sxh=?",
            (dst_filename, dst_filename, file_size, pdfkey, path, archid, sxh),
        )
    else:
        cursor.execute(
            f"INSERT INTO {table_name} (Archid, Sxh, Oldfilename, Newfilename, "
            f"Length, Pdfkey, Path, uptime) VALUES (?,?,?,?,?,?,?,GETDATE())",
            (archid, sxh, dst_filename, dst_filename, file_size, pdfkey, path),
        )


def batch_write(
    verified_items, fl, cltm, fyear, fmonth, fday, ys, bz="", image_type="YS"
):
    """事务顺序保持原样：先 DB 提交，再写文件（失败时留"记录可见、文件缺失"给运维看）。"""
    # ★ 入口统一做安全 int，避免 int(None) 在循环里反复炸
    fl_i = _safe_int_local(fl)
    fyear_i = _safe_int_local(fyear)
    fmonth_i = _safe_int_local(fmonth) or 0
    fday_i = _safe_int_local(fday) or 0
    ys_i = _safe_int_local(ys)

    if fl_i is None or fl_i <= 0:
        return [{"status": "error", "msg": f"fl 非法: {fl!r}"} for _ in verified_items]
    if fyear_i is None:
        return [
            {"status": "error", "msg": f"fyear 非法: {fyear!r}"} for _ in verified_items
        ]
    if ys_i is None or ys_i <= 0:
        return [{"status": "error", "msg": f"ys 非法: {ys!r}"} for _ in verified_items]

    results = []
    for item in verified_items:
        rsid = _safe_int_local(item.get("rsid"))
        if rsid is None:
            results.append(
                {"rsid": item.get("rsid"), "status": "error", "msg": "rsid 非法"}
            )
            continue

        files = item["files"]
        ocr_name = item.get("ocr_name", "")
        ocr_csny = item.get("ocr_csny", "")
        ocr_text = item.get("ocr_text", "")
        match_by = item.get("match_by", "")
        auto_scan_dir = item["auto_scan_dir"]

        # pdf 模式：从 pdf_meta 覆盖材料名/年月日
        pdf_meta = item.get("pdf_meta")
        item_cltm = cltm
        item_fyear = fyear_i
        item_fmonth = fmonth_i
        item_fday = fday_i
        if pdf_meta:
            item_cltm = pdf_meta["material"]
            ft = str(pdf_meta.get("form_time") or "")
            if len(ft) != 8 or not ft.isdigit():
                results.append(
                    {
                        "rsid": rsid,
                        "status": "error",
                        "msg": f"pdf form_time 非法: {ft!r}",
                    }
                )
                continue
            item_fyear = int(ft[0:4])
            item_fmonth = int(ft[4:6])
            item_fday = int(ft[6:8])
        if not _is_allowed_match_by(match_by):
            results.append(
                {
                    "rsid": rsid,
                    "status": "error",
                    "msg": f"匹配方式 '{match_by}' 不在白名单，请确认后再写入",
                }
            )
            continue

        person_info = query_dict("SELECT XM FROM RS_INFO WHERE RSID=?", (rsid,))
        pname = person_info[0]["XM"] if person_info else ""

        try:
            rsid_padded = str(rsid).zfill(8)

            conn = _get_conn()
            cursor = conn.cursor()

            # ★ 1. 加上更新锁防并发
            cursor.execute(
                "SELECT ARCHID, XH FROM RS_ARCHINFO WITH (UPDLOCK, HOLDLOCK) "
                "WHERE RSID=? AND FL=? AND FYEAR=? AND ISNULL(FMONTH,0)=? "
                "AND ISNULL(FDAY,0)=? AND CLTM=? AND YS=?",
                (
                    rsid,
                    fl_i,
                    item_fyear,
                    item_fmonth,
                    item_fday,
                    item_cltm,
                    ys_i,
                ),
            )
            existing = cursor.fetchone()

            if existing:
                archid, xh = existing
                cursor.execute(
                    "UPDATE RS_ARCHINFO SET BZ=? WHERE ARCHID=?", (bz or "", archid)
                )
            else:
                # ★ 2. 找插入点也加锁
                cursor.execute(
                    """SELECT ISNULL(MIN(XH), 0) FROM RS_ARCHINFO WITH (UPDLOCK, HOLDLOCK)
                       WHERE RSID=? AND FL=? 
                         AND (FYEAR > ? OR (FYEAR = ? AND ISNULL(FMONTH,0) > ?) OR (FYEAR = ? AND ISNULL(FMONTH,0) = ? AND ISNULL(FDAY,0) >= ?))""",
                    (
                        rsid,
                        fl_i,
                        item_fyear,
                        item_fyear,
                        item_fmonth,
                        item_fyear,
                        item_fmonth,
                        item_fday,
                    ),
                )
                row = cursor.fetchone()

                if row and row[0] > 0:
                    xh = row[0]
                    cursor.execute(
                        "UPDATE RS_ARCHINFO SET XH = XH + 1 WHERE RSID=? AND FL=? AND XH >= ?",
                        (rsid, fl_i, xh),
                    )
                else:
                    cursor.execute(
                        "SELECT ISNULL(MAX(XH), 0) + 1 FROM RS_ARCHINFO WITH (UPDLOCK, HOLDLOCK) WHERE RSID=? AND FL=?",
                        (rsid, fl_i),
                    )
                    xh = cursor.fetchone()[0]

                # ★ FIX: OUTPUT INSERTED.ARCHID 取 ID，不再依赖 SCOPE_IDENTITY
                cursor.execute(
                    "INSERT INTO RS_ARCHINFO (RSID, XH, FL, CLTM, FYEAR, FMONTH, FDAY, YS, BZ, ADDTIME) "
                    "OUTPUT INSERTED.ARCHID "
                    "VALUES (?,?,?,?,?,?,?,?,?,GETDATE())",
                    (
                        rsid,
                        xh,
                        fl_i,
                        item_cltm,
                        item_fyear,
                        item_fmonth,
                        item_fday,
                        ys_i,
                        bz or "",
                    ),
                )
                inserted = cursor.fetchone()
                logger.info(
                    "OCR batch_write NEWROW OUTPUT inserted=%r rowcount=%s rsid=%s",
                    inserted,
                    cursor.rowcount,
                    rsid,
                )
                if not inserted or inserted[0] is None:
                    raise Exception("INSERT 未返回 ARCHID（OUTPUT INSERTED 为空）")
                archid = int(inserted[0])

                # ★ 4. 终极校验：生成后查一次，确保它属于当前人员
                cursor.execute("SELECT RSID FROM RS_ARCHINFO WHERE ARCHID=?", (archid,))
                check_rsid = cursor.fetchone()
                if not check_rsid or int(check_rsid[0]) != rsid:
                    logger.error(
                        f"OCR写入拦截: 发现串号！试图写入 RSID={rsid}，"
                        f"但生成的 ARCHID={archid} 属于 "
                        f"{check_rsid[0] if check_rsid else '未知'}"
                    )
                    raise Exception(
                        f"数据库归属校验失败：生成的材料编号 {archid} 不属于当前人员，已拦截。"
                    )

            conn.commit()
            cursor.close()
            # ★ 不再 conn.close()，连接交给 db_utils 线程本地缓存

            image_dir = os.path.join(
                settings.SCAN_IMAGE_BASE_DIR,
                image_type,
                rsid_padded,
                str(fl_i),
                str(archid),
            )
            os.makedirs(image_dir, exist_ok=True)

            conn = _get_conn()
            cursor = conn.cursor()
            table_name = f"RS_DESCRIPT_{rsid}"
            path = f"{rsid_padded}\\{fl_i}\\{archid}\\"

            total_pages = 0
            for src_filename in files:
                src_path = os.path.join(auto_scan_dir, src_filename)

                if src_filename.lower().endswith(".pdf"):
                    import fitz

                    doc = fitz.open(src_path)
                    for page_num in range(len(doc)):
                        page = doc[page_num]
                        pix = page.get_pixmap(dpi=300)
                        jpg_bytes = pix.tobytes("jpeg")
                        total_pages += 1
                        dst_filename = f"{total_pages:03d}.JPG"
                        dst_path = os.path.join(image_dir, dst_filename)
                        with open(dst_path, "wb") as f:
                            f.write(encrypt_image(jpg_bytes))
                        pdfkey = hashlib.md5(jpg_bytes).hexdigest()
                        file_size = len(jpg_bytes)
                        _upsert_descript(
                            cursor,
                            table_name,
                            archid,
                            total_pages,
                            dst_filename,
                            file_size,
                            pdfkey,
                            path,
                        )
                    doc.close()
                else:
                    with open(src_path, "rb") as f:
                        raw_data = f.read()
                    total_pages += 1
                    dst_filename = f"{total_pages:03d}.JPG"
                    dst_path = os.path.join(image_dir, dst_filename)
                    with open(dst_path, "wb") as f:
                        f.write(encrypt_image(raw_data))
                    pdfkey = hashlib.md5(raw_data).hexdigest()
                    file_size = len(raw_data)
                    _upsert_descript(
                        cursor,
                        table_name,
                        archid,
                        total_pages,
                        dst_filename,
                        file_size,
                        pdfkey,
                        path,
                    )

            # pdf 模式：YS 更新为实际页数
            if pdf_meta and total_pages > 0:
                cursor.execute(
                    "UPDATE RS_ARCHINFO SET YS=? WHERE ARCHID=?",
                    (total_pages, archid),
                )

            conn.commit()
            cursor.close()
            # ★ 不再 conn.close()

            for src_filename in files:
                src_path = os.path.join(auto_scan_dir, src_filename)
                try:
                    os.remove(src_path)
                except OSError as e:
                    logger.warning(f"删除源文件失败: {src_path}, {e}")

            try:
                from django.db import connection as mysql_conn

                with mysql_conn.cursor() as mc:
                    mc.execute(
                        "INSERT INTO ocr_train_data (ocr_text, correct_name, correct_csny, correct_rsid) VALUES (%s, %s, %s, %s)",
                        (ocr_text[:1000], pname, ocr_csny, rsid),
                    )
            except Exception as e:
                logger.warning(f"训练数据写入失败: {e}")

            cache.delete_pattern(f"ocr:archinfo:{rsid}:*")

            results.append(
                {
                    "rsid": rsid,
                    "archid": archid,
                    "status": "success",
                    "pages": total_pages,
                }
            )

        except Exception as e:
            logger.error(f"写入失败: rsid={rsid}, {e}")
            results.append({"rsid": rsid, "status": "error", "msg": str(e)})

    return results
