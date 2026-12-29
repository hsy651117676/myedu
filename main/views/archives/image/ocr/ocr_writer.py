"""
this:myedu/main/views/archives/image/ocr/ocr_writer.py
html: -
mssql: RS_ARCHINFO, RS_DESCRIPT_{rsid}
route: -

【职责说明】
1. Redis 缓存读写（包含两个缓存：单位人员表和全局人员表）。
2. 数据库落库逻辑（防死锁、OUTPUT INSERTED 校验、物理删文件并清 MD5）。
3. PDF 生成。
"""

import os
import io
import hashlib
import logging
from PIL import Image
from django.conf import settings
from main.cache import redis_cache as cache
from main.utils import _get_conn, query_dict
from main.views.archives.image.scan_service import (
    encrypt_image,
    build_image_dir,
    decrypt_image,
)

logger = logging.getLogger(__name__)
IMAGE_EXTS = (".jpg", ".jpeg", ".png")

# 所有 RS_DESCRIPT_* 结构一致（取自存量表 RS_DESCRIPT_1）：
# 10 列，全部可空，无主键、无索引、无默认值。
# 注意：不要按 _upsert_descript 用到的列裁剪，GaoQingLength / GAOQINGPDFKEY 也要建。
RS_DESCRIPT_DDL = """
CREATE TABLE [{table}] (
    Archid          int NULL,
    Length          int NULL,
    Path            varchar(50) NULL,
    Pdfkey          varchar(64) NULL,
    Sxh             int NULL,
    Oldfilename     varchar(60) NULL,
    Newfilename     varchar(60) NULL,
    uptime          datetime NULL,
    GaoQingLength   int NULL,
    GAOQINGPDFKEY   varchar(100) NULL
)
"""


def ensure_descript_table(cursor, rsid):
    """确保 RS_DESCRIPT_{rsid} 存在；不存在则建，已存在则跳过（幂等）。

    rsid 必须为正整数：表名无法用参数占位符，只能拼字符串，必须先校验防注入。
    """
    if not isinstance(rsid, int) or rsid <= 0:
        raise ValueError(f"invalid rsid: {rsid!r}")
    table = f"RS_DESCRIPT_{rsid}"
    sql = f"""
        IF OBJECT_ID(N'{table}', N'U') IS NULL
        BEGIN
            {RS_DESCRIPT_DDL.format(table=table)}
        END
    """
    cursor.execute(sql)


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


def get_cached_ocr_text(filepath):
    try:
        with open(filepath, "rb") as f:
            file_md5 = hashlib.md5(f.read()).hexdigest()
        cache_key = f"ocr:text:{file_md5}"
        return cache.get(cache_key), cache_key
    except OSError:
        return None, None


def set_cached_ocr_text(cache_key, text):
    if cache_key and text:
        cache.set(cache_key, text, 1800)


def get_cached_arch_info(rsid, fl, fyear, fmonth, fday, ys, cltm=""):
    cache_key = f"ocr:archinfo:{rsid}:{fl}:{fyear}:{fmonth}:{fday}:{ys}:{cltm}"
    info = cache.get(cache_key)
    if info is None:
        sql = """SELECT ARCHID, XH, YS, CLTM, FYEAR, FMONTH, FDAY FROM RS_ARCHINFO WHERE RSID=? AND FL=? AND FYEAR=? AND YS=?"""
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
                uploaded = query_dict(
                    f"SELECT COUNT(*) AS cnt FROM RS_DESCRIPT_{rsid} WHERE Archid=?",
                    (r["ARCHID"],),
                )
                r["uploaded"] = uploaded[0]["cnt"] if uploaded else 0
                records.append(r)
            info = {"exists": True, "records": records}
        else:
            info = {"exists": False, "records": []}
        cache.set(cache_key, info, 1800)
    return info


ALLOWED_MATCH_BY_EXACT = {
    "本单位身份证匹配",
    "本单位姓名精确",
    "本单位精确+时间",
    "本单位模糊匹配",
    "本单位模糊+时间",
    "本单位姓名+出生年月",
    "全局跨单位匹配",
    "全局跨单位+时间",
    "人工修正",
    "AI挑人",
}
ALLOWED_MATCH_BY_PREFIX = ("AI纠错", "本单位近似AI", "全局近似AI")


def _is_allowed_match_by(match_by):
    if not match_by:
        return False
    if match_by in ALLOWED_MATCH_BY_EXACT:
        return True
    return any(match_by.startswith(p) for p in ALLOWED_MATCH_BY_PREFIX)


def _safe_int_local(v, default=None):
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


def _upsert_descript(
    cursor, table_name, archid, sxh, dst_filename, file_size, pdfkey, path
):
    cursor.execute(
        f"SELECT COUNT(*) FROM {table_name} WHERE Archid=? AND Sxh=?", (archid, sxh)
    )
    if cursor.fetchone()[0]:
        cursor.execute(
            f"UPDATE {table_name} SET Oldfilename=?, Newfilename=?, Length=?, Pdfkey=?, Path=?, uptime=GETDATE() WHERE Archid=? AND Sxh=?",
            (dst_filename, dst_filename, file_size, pdfkey, path, archid, sxh),
        )
    else:
        cursor.execute(
            f"INSERT INTO {table_name} (Archid, Sxh, Oldfilename, Newfilename, Length, Pdfkey, Path, uptime) VALUES (?,?,?,?,?,?,?,GETDATE())",
            (archid, sxh, dst_filename, dst_filename, file_size, pdfkey, path),
        )


def batch_write(
    verified_items, fl, cltm, fyear, fmonth, fday, ys, bz="", image_type="YS"
):
    fl_i = _safe_int_local(fl)
    fyear_i = _safe_int_local(fyear)
    fmonth_i = _safe_int_local(fmonth) or 0
    fday_i = _safe_int_local(fday) or 0
    ys_i = _safe_int_local(ys)

    if fl_i is None or fl_i <= 0:
        return [{"status": "error", "msg": "fl 非法"} for _ in verified_items]
    if fyear_i is None:
        return [{"status": "error", "msg": "fyear 非法"} for _ in verified_items]
    if ys_i is None or (
        ys_i <= 0 and not any(i.get("pdf_meta") for i in verified_items)
    ):
        return [{"status": "error", "msg": "ys 非法"} for _ in verified_items]

    results = []
    for item in verified_items:
        rsid = _safe_int_local(item.get("rsid"))
        if rsid is None:
            results.append(
                {"rsid": item.get("rsid"), "status": "error", "msg": "rsid 非法"}
            )
            continue
        files = item["files"]
        ocr_text = item.get("ocr_text", "")
        match_by = item.get("match_by", "")
        auto_scan_dir = item["auto_scan_dir"]
        pdf_meta = item.get("pdf_meta")
        item_cltm = cltm
        item_fyear, item_fmonth, item_fday = fyear_i, fmonth_i, fday_i
        if pdf_meta:
            item_cltm = pdf_meta["material"]
            ft = str(pdf_meta.get("form_time") or "")
            if len(ft) != 8 or not ft.isdigit():
                results.append(
                    {"rsid": rsid, "status": "error", "msg": "pdf form_time 非法"}
                )
                continue
            item_fyear, item_fmonth, item_fday = (
                int(ft[0:4]),
                int(ft[4:6]),
                int(ft[6:8]),
            )
            # ★ 页数以 PDF 实际页数为准，覆盖调用方传入的 ys（PDF 模式前端不填页数）
            try:
                import fitz

                _doc = fitz.open(os.path.join(auto_scan_dir, files[0]))
                _pages = len(_doc)
                _doc.close()
                if _pages > 0:
                    ys_i = _pages
            except Exception as e:
                logger.warning(f"读取 PDF 页数失败，沿用传入页数: {e}")
        if not _is_allowed_match_by(match_by):
            results.append(
                {
                    "rsid": rsid,
                    "status": "error",
                    "msg": f"匹配方式 '{match_by}' 不在白名单",
                }
            )
            continue
        try:
            rsid_padded = str(rsid).zfill(8)
            conn = _get_conn()
            cursor = conn.cursor()
            cursor.execute(
                "SELECT ARCHID, XH FROM RS_ARCHINFO WITH (UPDLOCK, HOLDLOCK) WHERE RSID=? AND FL=? AND FYEAR=? AND ISNULL(FMONTH,0)=? AND ISNULL(FDAY,0)=? AND CLTM=? AND YS=?",
                (rsid, fl_i, item_fyear, item_fmonth, item_fday, item_cltm, ys_i),
            )
            existing = cursor.fetchone()
            if existing:
                archid, xh = existing
                cursor.execute(
                    "UPDATE RS_ARCHINFO SET BZ=? WHERE ARCHID=?", (bz or "", archid)
                )
            else:
                cursor.execute(
                    """SELECT ISNULL(MIN(XH), 0) FROM RS_ARCHINFO WITH (UPDLOCK, HOLDLOCK) WHERE RSID=? AND FL=? AND (FYEAR > ? OR (FYEAR = ? AND ISNULL(FMONTH,0) > ?) OR (FYEAR = ? AND ISNULL(FMONTH,0) = ? AND ISNULL(FDAY,0) >= ?))""",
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
                cursor.execute(
                    "INSERT INTO RS_ARCHINFO (RSID, XH, FL, CLTM, FYEAR, FMONTH, FDAY, YS, BZ, ADDTIME) OUTPUT INSERTED.ARCHID VALUES (?,?,?,?,?,?,?,?,?,GETDATE())",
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
                if not inserted or inserted[0] is None:
                    raise Exception("INSERT 未返回 ARCHID")
                archid = int(inserted[0])
                cursor.execute("SELECT RSID FROM RS_ARCHINFO WHERE ARCHID=?", (archid,))
                check_rsid = cursor.fetchone()
                if not check_rsid or int(check_rsid[0]) != rsid:
                    raise Exception("数据库归属校验失败")
            conn.commit()
            cursor.close()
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
            # 表不存在则建；已存在则跳过（幂等）。DDL 与写入在同一连接/事务上下文内。
            ensure_descript_table(cursor, rsid)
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
                        _upsert_descript(
                            cursor,
                            table_name,
                            archid,
                            total_pages,
                            dst_filename,
                            len(jpg_bytes),
                            hashlib.md5(jpg_bytes).hexdigest(),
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
                    _upsert_descript(
                        cursor,
                        table_name,
                        archid,
                        total_pages,
                        dst_filename,
                        len(raw_data),
                        hashlib.md5(raw_data).hexdigest(),
                        path,
                    )
            if pdf_meta and total_pages > 0:
                cursor.execute(
                    "UPDATE RS_ARCHINFO SET YS=? WHERE ARCHID=?", (total_pages, archid)
                )
            conn.commit()
            cursor.close()
            for src_filename in files:
                src_path = os.path.join(auto_scan_dir, src_filename)
                try:
                    with open(src_path, "rb") as f:
                        file_md5 = hashlib.md5(f.read()).hexdigest()
                    cache.delete(f"ocr:text:{file_md5}")
                except Exception:
                    pass
                try:
                    if os.path.exists(src_path):
                        os.remove(src_path)
                except OSError:
                    pass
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
                    img = Image.open(buf)
                    img_w, img_h = img.size
                    scale = min(page_w / img_w, page_h / img_h) * 0.9
                    new_w, new_h = img_w * scale, img_h * scale
                    x, y = (page_w - new_w) / 2, (page_h - new_h) / 2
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
                new_w, new_h = img_w * scale, img_h * scale
                x, y = (page_w - new_w) / 2, (page_h - new_h) / 2
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=85)
                buf.seek(0)
                c.drawImage(ImageReader(buf), x, y, width=new_w, height=new_h)
                c.showPage()
        except Exception as e:
            logger.error(f"PDF error: {filepath}, {e}")
    c.save()
    buffer.seek(0)
    return buffer.getvalue()


def generate_existing_pdf(rsid, fl, archid, image_type="YS"):
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    from reportlab.lib.utils import ImageReader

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
                new_w, new_h = img_w * scale, img_h * scale
                x, y = (page_w - new_w) / 2, (page_h - new_h) / 2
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
