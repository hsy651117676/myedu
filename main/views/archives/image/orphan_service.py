# -*- coding: utf-8 -*-
"""
档案扫描：孤立扫描件隔离 / 删除 / 回源（服务层）
this: myedu/main/views/archives/image/orphan_service.py
mssql: RS_ARCHINFO, RS_DESCRIPT_{rsid}, RS_INFO, USERS_DEPARTMENT, DEPART, IMAGE_ORPHAN_SCAN
note:
    1. 孤立件定义：RS_DESCRIPT_{rsid} 里存在某 Archid，而 RS_ARCHINFO 里该 RSID 名下没有这个
       ARCHID（有扫描记录、无目录条目），这些页在材料树里无处安放。
    2. 隔离（清理动作的第一段，单位维度整体做）：
       搬到 {ORPHAN}/{ys|gq}/{ID}/ 统一存放 → 登记 IMAGE_ORPHAN_SCAN →
       按 Archid 精确删掉 RS_DESCRIPT 里的原记录 → 重算 YW_INFO.ZB + 清缓存。
       目录名就是表主键 ID；表里的 RSID/FL/ARCHID + PAGES_JSON 就是回源依据。
    3. 删除（第二段，只给管理员）：删两个目录的文件 + 状态置已删除，记录留作审计。
    4. 文件一律按原始密文字节搬（rename，必要时 copy2），不解密、不重编码，md5 原样保留。
    5. 幂等键 = (RSID, ARCHID)：重跑不会重复建目录、不会重复登记。
"""

import json
import logging
import os
import shutil
import threading
import uuid
from datetime import datetime

from django.conf import settings

from main.cache import redis_cache as cache
from main.utils import _get_conn

logger = logging.getLogger(__name__)

# ==================== 常量 ====================

TABLE = "IMAGE_ORPHAN_SCAN"

STATUS_PENDING = 0  # 已隔离，待管理员审核删除
STATUS_DELETED = 1  # 管理员已删除（记录留审计）
STATUS_FAILED = 2  # 迁移失败，可重跑
STATUS_MOVING = 3  # 搬迁中（占位，进程中断可续）
STATUS_RESTORED = 4  # 已回源（管理命令把文件搬回原位并重建了扫描记录）

IMAGE_TYPES = ("YS", "GQ")
IMG_EXT = (".jpg", ".jpeg")

JOB_KEY = "orphan:audit:job:{}"
UNIT_LOCK_KEY = "orphan:audit:unit:{}"
JOB_TTL = 6 * 3600

TABLE_DDL = """
CREATE TABLE [{table}] (
    ID              int IDENTITY(1,1) NOT NULL CONSTRAINT PK_{table} PRIMARY KEY,
    RSID            int NOT NULL,
    ARCHID          int NOT NULL,
    FL              int NULL,
    PAGE_COUNT      int NULL,
    TOTAL_BYTES     bigint NULL,
    FIRST_UPTIME    datetime NULL,
    LAST_UPTIME     datetime NULL,
    PAGES_JSON      nvarchar(max) NULL,
    STATUS          tinyint NOT NULL CONSTRAINT DF_{table}_STATUS DEFAULT 0,
    OP_USER         nvarchar(50) NULL,
    OP_TIME         datetime NULL CONSTRAINT DF_{table}_OP_TIME DEFAULT GETDATE(),
    CLEAN_USER      nvarchar(50) NULL,
    CLEAN_TIME      datetime NULL,
    MEMO            nvarchar(200) NULL
)
"""

_ensured = False


# ==================== 目录 ====================


def orphan_root():
    """隔离区根目录。默认 {SCAN_IMAGE_BASE_DIR}/ORPHAN，可用 settings.ORPHAN_IMAGE_BASE_DIR 覆盖。"""
    root = getattr(settings, "ORPHAN_IMAGE_BASE_DIR", "") or ""
    if root:
        return root
    return os.path.join(settings.SCAN_IMAGE_BASE_DIR, "ORPHAN")


def build_orphan_dir(orphan_id, image_type):
    """{ORPHAN}/{ys|gq}/{ID}/ —— 一级、平铺，文件名保持原样"""
    t = (image_type or "").upper()
    if t not in IMAGE_TYPES:
        raise ValueError("image_type 只能是 YS / GQ: %r" % (image_type,))
    try:
        oid = int(orphan_id)
    except (ValueError, TypeError):
        raise ValueError("orphan_id 非法: %r" % (orphan_id,))
    return os.path.join(orphan_root(), t.lower(), str(oid))


def page_files(orphan_id, image_type):
    """隔离目录里的页文件（按文件名排序，即扫描流水号）"""
    d = build_orphan_dir(orphan_id, image_type)
    if not os.path.isdir(d):
        return []
    return sorted(fn for fn in os.listdir(d) if fn.lower().endswith(IMG_EXT))


def _dir_bytes(path):
    total = 0
    if not os.path.isdir(path):
        return 0
    for name in os.listdir(path):
        p = os.path.join(path, name)
        try:
            if os.path.isfile(p):
                total += os.path.getsize(p)
            elif os.path.isdir(p):
                total += _dir_bytes(p)
        except OSError:
            continue
    return total


def _move_dir(src, dst):
    """把 src 目录整体挪到 dst；目标已存在（重跑）或跨设备时退化为逐文件合并。

    目录树是扁平的（只有 JPG），逐文件合并足够；同盘时 os.rename 是一次 inode 改名，
    不解密、不重编码，字节与 md5 原样。
    """
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if not os.path.exists(dst):
        try:
            os.rename(src, dst)
            return True
        except OSError:
            # 跨设备（EXDEV）或权限意外，走合并
            pass
    os.makedirs(dst, exist_ok=True)
    for fn in os.listdir(src):
        s = os.path.join(src, fn)
        d = os.path.join(dst, fn)
        if not os.path.isfile(s):
            continue
        try:
            os.replace(s, d)
        except OSError:
            shutil.copy2(s, d)
            try:
                os.remove(s)
            except OSError:
                pass
    try:
        os.rmdir(src)
    except OSError:
        pass
    return True


def _rm_tree(path):
    if os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)
    return not os.path.exists(path)


# ==================== 建表 ====================


def ensure_table(cursor, force=False):
    """幂等建表 + 建索引；进程内只检查一次"""
    global _ensured
    if _ensured and not force:
        return
    ddl = TABLE_DDL.format(table=TABLE)
    # 索引单独建，避免 DDL 里多条语句挤在一起（pyodbc 对多语句容忍度差）
    cursor.execute("IF OBJECT_ID(N'%s', N'U') IS NULL BEGIN %s END" % (TABLE, ddl))
    for idx, cols in (
        ("IX_%s_STATUS" % TABLE, "STATUS"),
        ("IX_%s_RSID_ARCHID" % TABLE, "RSID, ARCHID"),
    ):
        cursor.execute(
            "IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name=N'%s' "
            "AND object_id=OBJECT_ID(N'%s')) "
            "CREATE INDEX %s ON [%s] (%s)" % (idx, TABLE, idx, TABLE, cols)
        )
    _ensured = True


# ==================== 单位 / 人员 ====================


def list_units():
    """单位下拉：沿用扫描统计/OCR 的存储过程，返回 [{序号, 单位}, ...]"""
    conn = _get_conn()
    cursor = conn.cursor()
    try:
        cursor.execute("{CALL z_selectname(0, '')}")
        cols = [c[0] for c in cursor.description]
        return [dict(zip(cols, r)) for r in cursor.fetchall()]
    finally:
        cursor.close()


def unit_name_of(unit_id):
    for u in list_units():
        try:
            if int(u.get("序号")) == int(unit_id):
                return u.get("单位") or ""
        except (TypeError, ValueError):
            continue
    return ""


def unit_persons(unit_id):
    """本单位全部人员（含姓名/工号/单位名）"""
    conn = _get_conn()
    cursor = conn.cursor()
    try:
        cursor.execute(
            """SELECT RS_INFO.RSID AS RSID, RS_INFO.XM AS NAME, RS_INFO.RYBH AS RYBH,
                      DEPART.BMMC AS UNIT_NAME
               FROM USERS_DEPARTMENT
               LEFT JOIN RS_INFO ON USERS_DEPARTMENT.RSID = RS_INFO.RSID
               LEFT JOIN DEPART ON USERS_DEPARTMENT.DEPARTMENTID = DEPART.BM
               WHERE USERS_DEPARTMENT.DEPARTMENTID = ?
               ORDER BY RS_INFO.RYBH""",
            (int(unit_id),),
        )
        cols = [c[0] for c in cursor.description]
        rows = [dict(zip(cols, r)) for r in cursor.fetchall()]
    finally:
        cursor.close()
    # 同一人可能在本单位挂了多条，去重
    seen, out = set(), []
    for r in rows:
        rsid = r.get("RSID")
        if rsid is None or int(rsid) in seen:
            continue
        seen.add(int(rsid))
        out.append(r)
    return out


def known_archids(rsids):
    """(rsid, archid) 集合：目录里存在的材料。分批查，避开 SQL Server 参数上限。"""
    known = set()
    rsids = [int(r) for r in rsids if r is not None]
    for i in range(0, len(rsids), 500):
        chunk = rsids[i : i + 500]
        placeholders = ",".join(["?"] * len(chunk))
        conn = _get_conn()
        cursor = conn.cursor()
        try:
            cursor.execute(
                "SELECT RSID, ARCHID FROM RS_ARCHINFO WHERE RSID IN (%s)"
                % placeholders,
                chunk,
            )
            for r in cursor.fetchall():
                if r[0] is None or r[1] is None:
                    continue
                known.add((int(r[0]), int(r[1])))
        finally:
            cursor.close()
    return known


# ==================== 发现 ====================


def _descript_table(rsid):
    return "RS_DESCRIPT_%d" % int(rsid)


def table_exists(cursor, table):
    cursor.execute("SELECT OBJECT_ID(?, 'U')", (table,))
    row = cursor.fetchone()
    return bool(row and row[0])


def _fl_from_path(path):
    """RS_DESCRIPT.Path 形如 {rsid8}\\{fl}\\{archid}\\，只取中间那段当 fl"""
    if not path:
        return None
    parts = str(path).replace("/", "\\").strip("\\").split("\\")
    if len(parts) >= 3:
        try:
            return int(parts[1])
        except (ValueError, TypeError):
            return None
    return None


def _fmt_dt(v):
    """uptime 可能是 datetime，也可能是回填进去的字符串（如 orphan_restore 重建行）"""
    if not v:
        return ""
    if hasattr(v, "strftime"):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    return str(v)


def scan_person_orphans(rsid, known):
    """找某个人的孤立件，返回 [{archid, fl, pages: [...]}, ...]

    known 是 (rsid, archid) 集合，避免逐人重复查 RS_ARCHINFO。
    """
    rsid = int(rsid)
    table = _descript_table(rsid)
    conn = _get_conn()
    cursor = conn.cursor()
    try:
        if not table_exists(cursor, table):
            return []
        cursor.execute(
            "SELECT Archid, Sxh, Oldfilename, Newfilename, Length, Pdfkey, Path, "
            "uptime, GaoQingLength, GAOQINGPDFKEY FROM %s ORDER BY Archid, Sxh" % table
        )
        rows = cursor.fetchall()
    finally:
        cursor.close()

    groups = {}
    for r in rows:
        if r[0] is None:
            continue
        archid = int(r[0])
        if (rsid, archid) in known:
            continue
        page = {
            "sxh": r[1],
            "oldfile": r[2],
            "file": r[3],
            "len": r[4],
            "md5": r[5],
            "path": r[6],
            "uptime": _fmt_dt(r[7]),
            "gq_len": r[8],
            "gq_md5": r[9],
        }
        groups.setdefault(archid, {"archid": archid, "fl": None, "pages": []})
        groups[archid]["pages"].append(page)
        if groups[archid]["fl"] is None:
            groups[archid]["fl"] = _fl_from_path(r[6])

    return list(groups.values())


# ==================== 定位原目录 ====================


def _rsid8(rsid):
    return str(int(rsid)).zfill(8)


def _fl_dirs(rsid, image_type):
    """该人员在某类型下已存在的 fl 目录名集合（用于 fl 缺失时反查，一次 readdir）"""
    root = os.path.join(settings.SCAN_IMAGE_BASE_DIR, image_type, _rsid8(rsid))
    if not os.path.isdir(root):
        return []
    return [d for d in os.listdir(root) if d.isdigit()]


def locate_source_dirs(rsid, archid, fl_hint=None):
    """返回 (fl, ys_dir|None, gq_dir|None)

    fl 优先用 RS_DESCRIPT.Path 里的值；Path 为空或与实际不符时，遍历该人员的 fl 目录反查。
    """
    base = settings.SCAN_IMAGE_BASE_DIR
    rsid8 = _rsid8(rsid)
    archid_s = str(int(archid))

    def _dirs(fl):
        ys = os.path.join(base, "YS", rsid8, str(fl), archid_s)
        gq = os.path.join(base, "GQ", rsid8, str(fl), archid_s)
        return (
            fl,
            ys if os.path.isdir(ys) else None,
            gq if os.path.isdir(gq) else None,
        )

    if fl_hint is not None:
        hit = _dirs(fl_hint)
        if hit[1] or hit[2]:
            # 只有库记录、盘上没文件时，也认 Path 里的 fl
            return hit
        if not os.path.isdir(
            os.path.join(base, "YS", rsid8, str(fl_hint))
        ) and not os.path.isdir(os.path.join(base, "GQ", rsid8, str(fl_hint))):
            return hit

    for fl in _fl_dirs(rsid, "YS") + _fl_dirs(rsid, "GQ"):
        try:
            fl_i = int(fl)
        except ValueError:
            continue
        if fl_i == fl_hint:
            continue
        hit = _dirs(fl_i)
        if hit[1] or hit[2]:
            return hit

    return (fl_hint, None, None)


# ==================== 隔离 ====================


def _invalidate(rsid, archid=None):
    """清掉与这个人/这份材料相关的缓存（与上传、清理同一套 key）"""
    try:
        if archid is not None:
            cache.delete("scan:pages:%d:%d" % (int(rsid), int(archid)))
        cache.delete_pattern("ocr:archinfo:%d:*" % int(rsid))
        cache.delete_pattern("scan_stats:*")
    except Exception as ce:
        logger.warning("孤立件缓存失效失败 rsid=%s: %s", rsid, ce)


def isolate_orphan(rsid, archid, pages, fl_hint=None, op_user=""):
    """把一份孤立件搬进隔离区并登记（幂等）。

    返回 (ok, orphan_id, err)：ok=False 时 orphan_id 可能有值（失败已登记，可重跑）。
    """
    rsid = int(rsid)
    archid = int(archid)
    conn = _get_conn()
    cursor = conn.cursor()
    oid = None
    try:
        ensure_table(cursor)

        # ---------- 1. 先占位拿 ID（目录名 = ID） ----------
        cursor.execute(
            "SELECT ID, STATUS FROM %s WHERE RSID=? AND ARCHID=?" % TABLE,
            (rsid, archid),
        )
        row = cursor.fetchone()
        if row:
            oid, status = int(row[0]), int(row[1] or 0)
            if status == STATUS_PENDING:
                # 上一轮已隔离成功，直接跳过（幂等）
                cursor.close()
                return True, oid, None
            if status == STATUS_DELETED:
                cursor.close()
                return True, oid, None
            cursor.execute(
                "UPDATE %s SET STATUS=?, OP_USER=?, OP_TIME=GETDATE(), MEMO=NULL "
                "WHERE ID=?" % TABLE,
                (STATUS_MOVING, op_user, oid),
            )
        else:
            cursor.execute(
                "INSERT INTO %s (RSID, ARCHID, FL, PAGE_COUNT, STATUS, OP_USER, OP_TIME) "
                "OUTPUT INSERTED.ID VALUES (?,?,?,?,?,?,GETDATE())" % TABLE,
                (rsid, archid, fl_hint or 0, len(pages), STATUS_MOVING, op_user),
            )
            got = cursor.fetchone()
            if not got or got[0] is None:
                raise RuntimeError("INSERT 未返回 ID")
            oid = int(got[0])
        conn.commit()

        # ---------- 2. 搬文件（先盘后库，搬失败不动记录） ----------
        fl, src_ys, src_gq = locate_source_dirs(rsid, archid, fl_hint)
        moved_any = False
        for itype, src in (("YS", src_ys), ("GQ", src_gq)):
            if src:
                _move_dir(src, build_orphan_dir(oid, itype))
                moved_any = True

        # ---------- 3. 写回统计信息 ----------
        page_count = len(pages)
        total_bytes = _dir_bytes(build_orphan_dir(oid, "YS")) + _dir_bytes(
            build_orphan_dir(oid, "GQ")
        )
        uptimes = [p["uptime"] for p in pages if p.get("uptime")]
        first_up = min(uptimes) if uptimes else None
        last_up = max(uptimes) if uptimes else None
        memo = None if moved_any else "盘上无文件（只有库记录）"

        cursor.execute(
            "UPDATE %s SET FL=?, PAGE_COUNT=?, TOTAL_BYTES=?, FIRST_UPTIME=?, "
            "LAST_UPTIME=?, PAGES_JSON=?, MEMO=? WHERE ID=?" % TABLE,
            (
                fl or 0,
                page_count,
                total_bytes,
                first_up,
                last_up,
                json.dumps(pages, ensure_ascii=False),
                memo,
                oid,
            ),
        )

        # ---------- 4. 删原扫描记录（按 Archid 精确删，不整表清空） ----------
        table = _descript_table(rsid)
        if table_exists(cursor, table):
            cursor.execute("DELETE FROM %s WHERE Archid=?" % table, (archid,))
            deleted = cursor.rowcount

            # 顺带把自己重算 ZB（只碰 ZB 一列，与上传口同一口径）
            from main.views.archives.image.scan_upload import _refresh_zb

            _refresh_zb(cursor, rsid, conn)
        else:
            deleted = 0

        cursor.execute(
            "UPDATE %s SET STATUS=? WHERE ID=?" % TABLE, (STATUS_PENDING, oid)
        )
        conn.commit()
        cursor.close()

        _invalidate(rsid, archid)
        logger.info(
            "孤立件隔离 ID=%s rsid=%s archid=%s fl=%s 页=%s 删除记录=%s 字节=%s",
            oid,
            rsid,
            archid,
            fl,
            page_count,
            deleted,
            total_bytes,
        )
        return True, oid, None

    except Exception as e:
        logger.exception("孤立件隔离失败 rsid=%s archid=%s", rsid, archid)
        try:
            conn.rollback()
            if oid is not None:
                cur2 = conn.cursor()
                cur2.execute(
                    "UPDATE %s SET STATUS=?, MEMO=? WHERE ID=?" % TABLE,
                    (STATUS_FAILED, str(e)[:190], oid),
                )
                conn.commit()
                cur2.close()
        except Exception:
            logger.exception("孤立件失败状态回写失败 ID=%s", oid)
        return False, oid, str(e)


def isolate_person(rsid, op_user="", known=None):
    """隔离某个人的全部孤立件，返回 (件数, 页数, 失败列表)"""
    rsid = int(rsid)
    if known is None:
        known = known_archids([rsid])
    picked = pages = 0
    failed = []
    for item in scan_person_orphans(rsid, known):
        ok, oid, err = isolate_orphan(
            rsid, item["archid"], item["pages"], item.get("fl"), op_user
        )
        if ok:
            picked += 1
            pages += len(item["pages"])
        else:
            failed.append({"rsid": rsid, "archid": item["archid"], "error": err})
    return picked, pages, failed


# ==================== 删除（管理员） ====================


def delete_orphan(orphan_id, user=""):
    """删除隔离区文件并置已删除；返回 (ok, msg)。删文件在前，改状态在后，可重试。"""
    orphan_id = int(orphan_id)
    conn = _get_conn()
    cursor = conn.cursor()
    try:
        ensure_table(cursor)
        cursor.execute(
            "SELECT ID, RSID, ARCHID, STATUS, PAGE_COUNT FROM %s WHERE ID=?" % TABLE,
            (orphan_id,),
        )
        row = cursor.fetchone()
        if not row:
            cursor.close()
            return False, "记录不存在"
        status = int(row[3] or 0)
        if status == STATUS_DELETED:
            cursor.close()
            return True, "已删除"
        if status == STATUS_MOVING:
            cursor.close()
            return False, "该件正在搬迁，稍后再试"

        for itype in IMAGE_TYPES:
            if not _rm_tree(build_orphan_dir(orphan_id, itype)):
                cursor.close()
                return False, "目录删除失败：%s" % build_orphan_dir(orphan_id, itype)

        cursor.execute(
            "UPDATE %s SET STATUS=?, CLEAN_USER=?, CLEAN_TIME=GETDATE() WHERE ID=?"
            % TABLE,
            (STATUS_DELETED, user, orphan_id),
        )
        conn.commit()
        cursor.close()
        logger.info("孤立件已删除 ID=%s 操作人=%s", orphan_id, user)
        return True, "已删除"
    except Exception as e:
        logger.exception("删除孤立件失败 ID=%s", orphan_id)
        try:
            conn.rollback()
        except Exception:
            pass
        return False, str(e)


# ==================== 回源 ====================


def restore_orphan(orphan_id, dry_run=False):
    """把隔离件搬回原位，并按 PAGES_JSON 重建 RS_DESCRIPT 行。

    返回 dict：{ok, msg, files, rows}
    """
    from main.utils.db_utils import _get_conn as _conn
    from main.views.archives.image.scan_service import build_image_dir

    orphan_id = int(orphan_id)
    conn = _conn()
    cursor = conn.cursor()
    try:
        ensure_table(cursor)
        cursor.execute(
            "SELECT ID, RSID, ARCHID, FL, STATUS, PAGES_JSON FROM %s WHERE ID=?"
            % TABLE,
            (orphan_id,),
        )
        row = cursor.fetchone()
        if not row:
            return {"ok": False, "msg": "记录不存在"}
        rsid, archid, fl, status = (
            int(row[1]),
            int(row[2]),
            int(row[3] or 0),
            int(row[4] or 0),
        )
        pages = json.loads(row[5] or "[]")
        if status == STATUS_DELETED:
            return {"ok": False, "msg": "该件已被管理员删除，文件不在了"}
        if status == STATUS_RESTORED:
            return {"ok": False, "msg": "该件已回源过"}

        if dry_run:
            return {
                "ok": True,
                "msg": "dry-run",
                "files": {
                    "YS": len(page_files(orphan_id, "YS")),
                    "GQ": len(page_files(orphan_id, "GQ")),
                },
                "rows": len(pages),
            }

        # 1. 搬回原位（同盘 rename）
        moved = 0
        for itype in IMAGE_TYPES:
            src = build_orphan_dir(orphan_id, itype)
            if os.path.isdir(src):
                dst = build_image_dir(itype, rsid, fl, archid)
                _move_dir(src, dst)
                moved += 1

        # 2. 重建扫描记录（缺表就建；已存在的 (Archid, Newfilename) 跳过）
        from main.views.archives.image.scan_upload import _refresh_zb
        from main.views.archives.image.ocr.ocr_writer import ensure_descript_table

        ensure_descript_table(cursor, rsid)
        table = _descript_table(rsid)
        inserted = 0
        for p in pages:
            fn = p.get("file")
            if not fn:
                continue
            cursor.execute(
                "SELECT COUNT(*) FROM %s WHERE Archid=? AND Newfilename=?" % table,
                (archid, fn),
            )
            if cursor.fetchone()[0]:
                continue
            cursor.execute(
                "INSERT INTO %s (Archid, Sxh, Oldfilename, Newfilename, Length, Pdfkey, "
                "Path, uptime, GaoQingLength, GAOQINGPDFKEY) VALUES (?,?,?,?,?,?,?,?,?,?)"
                % table,
                (
                    archid,
                    p.get("sxh"),
                    p.get("oldfile") or fn,
                    fn,
                    p.get("len"),
                    p.get("md5"),
                    p.get("path"),
                    p.get("uptime") or None,
                    p.get("gq_len"),
                    p.get("gq_md5"),
                ),
            )
            inserted += 1

        _refresh_zb(cursor, rsid, conn)
        cursor.execute(
            "UPDATE %s SET STATUS=?, MEMO=? WHERE ID=?" % TABLE,
            (STATUS_RESTORED, "已回源", orphan_id),
        )
        conn.commit()
        cursor.close()
        _invalidate(rsid, archid)
        return {
            "ok": True,
            "msg": "已回源",
            "files": moved,
            "rows": inserted,
        }
    except Exception as e:
        logger.exception("回源失败 ID=%s", orphan_id)
        try:
            conn.rollback()
        except Exception:
            pass
        return {"ok": False, "msg": str(e)}
    finally:
        try:
            cursor.close()
        except Exception:
            pass


# ==================== 查询（清理页用） ====================


def fetch_orphans(ids):
    rows = []
    ids = [int(i) for i in ids]
    for i in range(0, len(ids), 500):
        chunk = ids[i : i + 500]
        placeholders = ",".join(["?"] * len(chunk))
        conn = _get_conn()
        cursor = conn.cursor()
        try:
            ensure_table(cursor)
            cursor.execute(
                "SELECT ID, RSID, ARCHID, FL, PAGE_COUNT, TOTAL_BYTES, FIRST_UPTIME, "
                "LAST_UPTIME, STATUS, OP_USER, OP_TIME, CLEAN_USER, CLEAN_TIME, MEMO "
                "FROM %s WHERE ID IN (%s) ORDER BY ID DESC" % (TABLE, placeholders),
                chunk,
            )
            cols = [c[0] for c in cursor.description]
            rows.extend(dict(zip(cols, r)) for r in cursor.fetchall())
        finally:
            cursor.close()
    return rows


def orphan_id_by_key(rsid, archid):
    """按幂等键查 ID（没登记过返回 None）"""
    conn = _get_conn()
    cursor = conn.cursor()
    try:
        ensure_table(cursor)
        cursor.execute(
            "SELECT ID FROM %s WHERE RSID=? AND ARCHID=?" % TABLE,
            (int(rsid), int(archid)),
        )
        row = cursor.fetchone()
        return int(row[0]) if row else None
    finally:
        cursor.close()


# ==================== 单位整体任务（线程 + Redis 进度） ====================


def _job_get(job_id):
    raw = cache.get(JOB_KEY.format(job_id))
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return None


def _job_set(job_id, data):
    try:
        cache.set(JOB_KEY.format(job_id), json.dumps(data, ensure_ascii=False), JOB_TTL)
    except Exception as e:
        logger.warning("写清查进度失败 job=%s: %s", job_id, e)


def job_progress(job_id):
    return _job_get(job_id)


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def start_unit_job(unit_id, op_user=""):
    """起一个单位的整体清查任务；已有任务在跑就复用。

    返回 (job_id, reused)
    """
    unit_id = int(unit_id)
    lock = UNIT_LOCK_KEY.format(unit_id)
    job_id = uuid.uuid4().hex[:12]
    if not cache.add(lock, job_id, 2 * 3600):
        running = cache.get(lock)
        prev = _job_get(str(running)) if running else None
        # 只有“真的还在跑”才复用；上一轮已经结束（或进度丢了）就接过锁重新起
        if running and prev and prev.get("status") == "running":
            return str(running), True
        cache.set(lock, job_id, 2 * 3600)

    data = {
        "job_id": job_id,
        "status": "running",
        "unit_id": unit_id,
        "unit_name": unit_name_of(unit_id),
        "total": 0,
        "done": 0,
        "picked": 0,
        "pages": 0,
        "bytes": 0,
        "failed": [],
        "ids": [],
        "started": _now(),
        "finished": "",
        "error": "",
    }
    _job_set(job_id, data)
    t = threading.Thread(
        target=_job_main,
        args=(job_id, unit_id, op_user),
        name="orphan-audit-%s" % job_id,
    )
    t.daemon = True
    t.start()
    return job_id, False


def _job_main(job_id, unit_id, op_user):
    data = _job_get(job_id) or {}
    # 进度键中途被驱逐时也不能炸：把所有计数补回默认值
    data.setdefault("job_id", job_id)
    data.setdefault("failed", [])
    data.setdefault("ids", [])
    for k in ("total", "done", "picked", "pages", "bytes"):
        data.setdefault(k, 0)
    try:
        persons = unit_persons(unit_id)
        data["total"] = len(persons)
        data["unit_name"] = data.get("unit_name") or unit_name_of(unit_id)
        _job_set(job_id, data)

        known = known_archids([p.get("RSID") for p in persons])

        for p in persons:
            rsid = p.get("RSID")
            if rsid is None:
                data["done"] += 1
                continue
            rsid = int(rsid)
            name = p.get("NAME") or ""
            try:
                items = scan_person_orphans(rsid, known)
            except Exception as e:
                logger.exception("扫描孤立件失败 rsid=%s", rsid)
                items = []
                data["failed"].append(
                    {
                        "rsid": rsid,
                        "name": name,
                        "archid": None,
                        "error": "扫描失败：%s" % e,
                    }
                )

            for it in items:
                ok, oid, err = isolate_orphan(
                    rsid, it["archid"], it["pages"], it.get("fl"), op_user
                )
                if ok:
                    data["picked"] += 1
                    data["pages"] += len(it["pages"])
                    data["ids"].append(oid)
                    try:
                        data["bytes"] += _dir_bytes(build_orphan_dir(oid, "YS"))
                        data["bytes"] += _dir_bytes(build_orphan_dir(oid, "GQ"))
                    except OSError:
                        pass
                else:
                    data["failed"].append(
                        {
                            "rsid": rsid,
                            "name": name,
                            "archid": it["archid"],
                            "error": err,
                        }
                    )
            data["done"] += 1
            _job_set(job_id, data)

        data["status"] = "done"
    except Exception as e:
        logger.exception("单位清查任务失败 job=%s unit=%s", job_id, unit_id)
        data["status"] = "error"
        data["error"] = str(e)
    finally:
        data["finished"] = _now()
        _job_set(job_id, data)
        try:
            cache.delete(UNIT_LOCK_KEY.format(int(unit_id)))
        except Exception:
            pass
