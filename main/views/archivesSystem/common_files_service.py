"""
this:myedu/main/views/archivesSystem/common_files_service.py
功能：常用文件模块的公共服务层，封装数据库连接、缓存、文件 CRUD、MD5 查重、
      路径搬迁、人员增删等所有 SQL 与磁盘操作。
说明：BASE_DIR 为磁盘根目录（settings.COMMON_FILES_BASE_DIR）；Year 列为 int；
      文号可能重复，故对外操作一律以文件 ID 为准。

职责边界：
  - save_file_info / update_file_info：只写 CommonFiles（归档信息 + 磁盘搬迁）
  - update_persons_only：只写 CommonFilePersons（人员）
  - 两者绝不互相越界。
"""

import os
import time
import logging
import hashlib
import json

from django.conf import settings
from main.cache import redis_cache as cache

logger = logging.getLogger(__name__)
BASE_DIR = getattr(settings, "COMMON_FILES_BASE_DIR", "/mnt/raid10/ReadFiles")

# 「新增类别」时写入的占位记录标识，不能出现在文件列表中。
PLACEHOLDER_FILE_NO = "CATEGORY_PLACEHOLDER"

# 过滤唯一索引要求写入会话满足以下 SET 选项；pyodbc 默认 ARITHABORT=OFF，不设会报 1934。
_SETUP_SQL = (
    "SET ARITHABORT ON; SET ANSI_PADDING ON; SET ANSI_NULLS ON; "
    "SET QUOTED_IDENTIFIER ON; SET ANSI_WARNINGS ON; "
    "SET CONCAT_NULL_YIELDS_NULL ON; SET NUMERIC_ROUNDABORT OFF;"
)


def _conn():
    """取数据库连接，并补齐会话 SET 选项（SET 游标用完即关）。"""
    from main.utils import _get_conn

    conn = _get_conn()
    cur = None
    try:
        cur = conn.cursor()
        cur.execute(_SETUP_SQL)
    except Exception as e:  # 设不上也不能把正常查询带崩
        logger.warning(f"设置会话 SET 选项失败: {e}")
    finally:
        if cur is not None:
            try:
                cur.close()
            except Exception:
                pass
    return conn


def is_unique_violation(err):
    """唯一索引/唯一约束冲突（2601 / 2627）：属于"数据已存在"，不是系统故障。"""
    msg = str(err)
    return "2601" in msg or "2627" in msg


_NO_TRANSLATE = str.maketrans(
    {
        "【": "[",
        "】": "]",
        "〔": "[",
        "〕": "]",
        "（": "(",
        "）": ")",
        "［": "[",
        "］": "]",
        "　": "",
        " ": "",
        "\t": "",
    }
)


def normalize_file_no(value):
    """抹平文号里的全角/半角括号与空格，供检索比对。"""
    return str(value or "").translate(_NO_TRANSLATE)


# 与 normalize_file_no 等价的 SQL 表达式，两侧同时归一化后 LIKE
_FILE_NO_NORMALIZED_SQL = (
    "REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE("
    "ISNULL(f.FileNo,''),N'【',N'['),N'】',N']'),N'〔',N'['),N'〕',N']'),"
    "N'（',N'('),N'）',N')'),N'［',N'['),N'］',N']'),N' ',N''),N'　',N'')"
)


def _clear_cache():
    """清理本模块缓存；后端不支持 delete_pattern 时降级为 debug，不抛错。"""
    try:
        cache.delete_pattern("common_files:*")
    except (AttributeError, NotImplementedError):
        logger.debug("当前缓存后端不支持 delete_pattern，跳过缓存清理")
    except Exception as e:
        logger.warning(f"清理缓存失败: {e}")


def safe_filename(name):
    """把用户提供的文件名净化成安全的单段文件名（保留中文、空格和原扩展名）。"""
    import re

    name = os.path.basename(str(name or "").replace("\\", "/")).strip()
    name = re.sub(r'[\x00-\x1f<>:"/\\|?*]', "", name)
    name = name.strip(" .")
    if not name:
        raise ValueError("文件名不合法")
    return name


def _int_param(value, default, minimum=1):
    try:
        value = int(value)
    except (TypeError, ValueError):
        return default
    return value if value >= minimum else default


def _year_value(year):
    """年度统一转 int；非数字返回 None（当作"不按年度过滤"）。"""
    if year is None:
        return None
    try:
        return int(str(year).strip())
    except (TypeError, ValueError):
        return None


def _to_int_year(year, field_name="年度"):
    """把 year 统一成 int；非法值抛 ValueError（供写库前校验）。

    Year 列是 int NOT NULL，所有写入入口都必须先过这里。
    """
    if year is None or (isinstance(year, str) and not year.strip()):
        raise ValueError(f"{field_name}不能为空")
    try:
        return int(str(year).strip())
    except (TypeError, ValueError):
        raise ValueError(f"{field_name}必须是数字，如 2025")


DEADLOCK_CODES = ("1205", "1222")  # SQL Server：死锁牺牲者 / 锁请求超时


def _is_deadlock(err):
    """SQL Server 死锁/锁超时属于可重试错误。"""
    msg = str(err)
    return any(code in msg for code in DEADLOCK_CODES)


def get_categories():
    cache_key = "common_files:categories"
    data = cache.get(cache_key)
    if data is not None:
        return data

    conn = None
    try:
        conn = _conn()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT DISTINCT Category FROM CommonFiles "
            "WHERE IsActive=1 AND ISNULL(Category,'')<>'' ORDER BY Category"
        )
        data = [r[0] for r in cursor.fetchall()]
        cache.set(cache_key, data, 600)
        return data
    finally:
        if conn:
            conn.close()


def query_files_grouped(category="", year="", page=1, page_size=20):
    page = _int_param(page, 1)
    page_size = _int_param(page_size, 20, 1)

    conn = None
    try:
        conn = _conn()
        cursor = conn.cursor()
        where = "WHERE f.IsActive=1 AND COALESCE(f.FileNo,'')<>? AND ISNULL(f.FileName,'')<>''"
        params = [PLACEHOLDER_FILE_NO]
        if category:
            where += " AND f.Category=?"
            params.append(category)
        year_value = _year_value(year)
        if year_value is not None:
            where += " AND f.Year=?"
            params.append(year_value)

        cursor.execute(f"SELECT COUNT(*) FROM CommonFiles f {where}", params)
        total = cursor.fetchone()[0]

        offset = (page - 1) * page_size
        cursor.execute(
            f"""
            SELECT f.ID AS FileID, f.FileNo, COUNT(p.ID) AS PersonCount, f.Year, f.FileName, f.FilePath
            FROM CommonFiles f
            LEFT JOIN CommonFilePersons p ON f.ID = p.FileID AND p.IsActive=1
            {where}
            GROUP BY f.ID, f.FileNo, f.Year, f.FileName, f.FilePath
            ORDER BY f.Year DESC, f.FileNo, f.ID
            OFFSET {offset} ROWS FETCH NEXT {page_size} ROWS ONLY
        """,
            params,
        )
        rows = [
            dict(zip([c[0] for c in cursor.description], r)) for r in cursor.fetchall()
        ]
        return rows, total
    finally:
        if conn:
            conn.close()


def query_files_flat(
    category="",
    year="",
    keyword="",
    page=1,
    page_size=20,
    file_no="",
    person_name="",
    summary="",
):
    """按人为单位分页查询（文号 / 姓名 / 概要分开过滤）。"""
    page = _int_param(page, 1)
    page_size = _int_param(page_size, 20, 1)

    cache_key = (
        "common_files:list:"
        + hashlib.md5(
            json.dumps(
                [
                    category,
                    year,
                    keyword,
                    file_no,
                    person_name,
                    summary,
                    page,
                    page_size,
                ]
            ).encode()
        ).hexdigest()
    )
    cached = cache.get(cache_key)
    if cached is not None:
        return cached.get("rows", []), cached.get("total", 0)

    conn = None
    try:
        conn = _conn()
        cursor = conn.cursor()
        where = "WHERE f.IsActive=1 AND COALESCE(f.FileNo,'')<>? AND ISNULL(f.FileName,'')<>''"
        params = [PLACEHOLDER_FILE_NO]
        if category:
            where += " AND f.Category=?"
            params.append(category)
        year_value = _year_value(year)
        if year_value is not None:
            where += " AND f.Year=?"
            params.append(year_value)
        if file_no:
            where += " AND " + _FILE_NO_NORMALIZED_SQL + " LIKE ?"
            params.append(f"%{normalize_file_no(file_no)}%")
        if person_name:
            where += " AND p.PersonName LIKE ?"
            params.append(f"%{person_name}%")
        if summary:
            where += " AND p.Summary LIKE ?"
            params.append(f"%{summary}%")
        if keyword and not (file_no or person_name or summary):
            kw = f"%{normalize_file_no(keyword)}%"
            where += (
                " AND (" + _FILE_NO_NORMALIZED_SQL + " LIKE ?"
                " OR p.PersonName LIKE ? OR p.Summary LIKE ?)"
            )
            params.extend([kw, f"%{keyword}%", f"%{keyword}%"])

        cursor.execute(
            f"""
            SELECT COUNT(*) FROM CommonFiles f
            LEFT JOIN CommonFilePersons p ON f.ID = p.FileID AND p.IsActive=1
            {where}
        """,
            params,
        )
        total = cursor.fetchone()[0]

        offset = (page - 1) * page_size
        cursor.execute(
            f"""
            SELECT f.ID, f.Category, f.Year, f.FileNo, p.PersonName, p.Summary,
                   f.FileName, f.FileSize, f.FileType, p.ID AS PersonID
            FROM CommonFiles f
            LEFT JOIN CommonFilePersons p ON f.ID = p.FileID AND p.IsActive=1
            {where}
            ORDER BY f.Year DESC, f.FileNo, f.ID, p.ID
            OFFSET {offset} ROWS FETCH NEXT {page_size} ROWS ONLY
        """,
            params,
        )
        rows = [
            dict(zip([c[0] for c in cursor.description], r)) for r in cursor.fetchall()
        ]

        cached = {"rows": rows, "total": total}
        cache.set(cache_key, cached, 60)
        return rows, total
    finally:
        if conn:
            conn.close()


def get_file_info(file_id):
    conn = None
    try:
        conn = _conn()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT FilePath, FileName FROM CommonFiles WHERE ID=? AND IsActive=1",
            (file_id,),
        )
        row = cursor.fetchone()
        return (row[0], row[1]) if row else (None, None)
    finally:
        if conn:
            conn.close()


def build_full_path(relative_path):
    return os.path.join(BASE_DIR, relative_path) if relative_path else None


def query_persons_by_file_id(file_id):
    """按文件 ID 取人员列表（连同文件信息）。"""
    conn = None
    try:
        conn = _conn()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT p.ID, p.PersonName, p.Summary, f.FileName, f.FilePath,
                   f.Category, f.Year, f.FileNo, f.ID AS FileID, f.FileType
            FROM CommonFiles f
            LEFT JOIN CommonFilePersons p ON f.ID = p.FileID AND p.IsActive=1
            WHERE f.ID=? AND f.IsActive=1
            ORDER BY p.ID
        """,
            (file_id,),
        )
        return [
            dict(zip([c[0] for c in cursor.description], r)) for r in cursor.fetchall()
        ]
    finally:
        if conn:
            conn.close()


def query_persons_by_fileno(file_no):
    """按文号取人员列表（兼容旧调用）。文号可能重复，只返回其中一份。"""
    conn = None
    try:
        conn = _conn()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT TOP 1 ID FROM CommonFiles WHERE FileNo=? AND IsActive=1",
            (file_no,),
        )
        row = cursor.fetchone()
    finally:
        if conn:
            conn.close()

    return query_persons_by_file_id(row[0]) if row else []


def delete_file(file_id):
    """按文件 ID 删除：数据库记录与磁盘物理文件一并真删除。

    顺序：先 DELETE 数据库记录并 commit，提交成功后再删物理文件。
    死锁 / 锁请求超时（1205 / 1222）自动重试一次。
    """
    file_path = None
    deleted = False

    for attempt in range(2):
        conn = None
        try:
            conn = _conn()
            cursor = conn.cursor()
            cursor.execute(
                "SELECT FilePath FROM CommonFiles WHERE ID=? AND IsActive=1",
                (file_id,),
            )
            row = cursor.fetchone()
            if row:
                file_path = row[0]
                # 同一物理路径是否还被别的有效记录引用（历史重复数据遗留）
                cursor.execute(
                    "SELECT COUNT(*) FROM CommonFiles WHERE FilePath=? AND ID<>? AND IsActive=1",
                    (file_path, file_id),
                )
                if cursor.fetchone()[0] > 0:
                    logger.warning(
                        f"路径 {file_path} 还被其它记录引用，本次只删记录、保留磁盘文件"
                    )
                    file_path = None
                cursor.execute(
                    "DELETE FROM CommonFilePersons WHERE FileID=?", (file_id,)
                )
                cursor.execute("DELETE FROM CommonFiles WHERE ID=?", (file_id,))
                deleted = True
            conn.commit()
            break
        except Exception as e:
            try:
                if conn:
                    conn.rollback()
            except Exception:
                pass
            if attempt == 0 and _is_deadlock(e):
                logger.warning(f"删除遇到死锁/锁超时，重试一次: {e}")
                time.sleep(0.5)
                continue
            raise
        finally:
            if conn:
                conn.close()

    # 数据库已提交成功，再删磁盘物理文件
    if file_path:
        full_path = build_full_path(file_path)
        base_abs = os.path.abspath(BASE_DIR)
        target_abs = os.path.abspath(full_path)
        if not target_abs.startswith(base_abs + os.sep):
            logger.warning(f"跳过越界路径，不删除物理文件: {target_abs}")
        elif os.path.isfile(target_abs):
            try:
                os.remove(target_abs)
                logger.info(f"已删除物理文件: {target_abs}")
            except OSError as e:
                logger.warning(f"删除物理文件失败 {target_abs}: {e}")

    _clear_cache()
    return deleted


def find_by_path(file_path, exclude_file_id=None):
    """按相对路径查"有效记录"列表。"""
    if not file_path:
        return []
    conn = None
    try:
        conn = _conn()
        cursor = conn.cursor()
        if exclude_file_id is not None:
            cursor.execute(
                "SELECT ID, Category, Year, FileNo, FileName, MD5Hash, UploadBy, CreateTime "
                "FROM CommonFiles WHERE FilePath=? AND IsActive=1 AND ID<>? ORDER BY ID",
                (file_path, exclude_file_id),
            )
        else:
            cursor.execute(
                "SELECT ID, Category, Year, FileNo, FileName, MD5Hash, UploadBy, CreateTime "
                "FROM CommonFiles WHERE FilePath=? AND IsActive=1 ORDER BY ID",
                (file_path,),
            )
        return [
            dict(zip([c[0] for c in cursor.description], r)) for r in cursor.fetchall()
        ]
    finally:
        if conn:
            conn.close()


def file_ids_by_no(file_no):
    """按文号反查文件 ID 列表（仅用于兼容旧页面，唯一命中才可安全操作）。"""
    if not file_no:
        return []
    conn = None
    try:
        conn = _conn()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT ID FROM CommonFiles WHERE FileNo=? AND IsActive=1 ORDER BY ID",
            (file_no,),
        )
        return [r[0] for r in cursor.fetchall()]
    finally:
        if conn:
            conn.close()


def find_by_md5(md5_hash, exclude_file_id=None):
    """按内容指纹整库查已存在的档案（同一份文件只能归一处）。"""
    if not md5_hash:
        return []
    conn = None
    try:
        conn = _conn()
        cursor = conn.cursor()
        sql = (
            "SELECT ID, Category, Year, FileNo, FileName, FilePath, UploadBy, CreateTime "
            "FROM CommonFiles WHERE MD5Hash=? AND IsActive=1"
        )
        params = [md5_hash]
        if exclude_file_id is not None:
            sql += " AND ID<>?"
            params.append(exclude_file_id)
        sql += " ORDER BY ID"
        cursor.execute(sql, params)
        return [
            dict(zip([c[0] for c in cursor.description], r)) for r in cursor.fetchall()
        ]
    finally:
        if conn:
            conn.close()


# ---------------------------------------------------------------------------
# 归档信息：只写 CommonFiles（含磁盘搬迁），不碰人员
# ---------------------------------------------------------------------------
def save_file_info(file_id, category, year, file_no=None, file_name=None):
    """按 ID 修改档案信息；类别/年度/文件名变化时，连磁盘文件一起搬。

    只操作 CommonFiles；人员请走 update_persons_only。
    返回 (ok, msg)。
    """
    new_category = None if category is None else (str(category) or "").strip()
    # Year 列是 int：这里统一转 int，非法值直接拒绝
    if year is None:
        new_year = None
    else:
        try:
            new_year = _to_int_year(year)
        except ValueError as e:
            return False, str(e)
    new_file_no = None if file_no is None else (str(file_no) or "").strip()
    new_file_name = None if file_name is None else (str(file_name) or "").strip()

    if new_file_no == PLACEHOLDER_FILE_NO:
        return False, "该文号为系统保留值"

    conn = None
    moved = None  # (旧绝对路径, 新绝对路径)
    try:
        conn = _conn()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT Category, Year, FileNo, FileName, FilePath "
            "FROM CommonFiles WHERE ID=? AND IsActive=1",
            (file_id,),
        )
        row = cursor.fetchone()
        if not row:
            return False, "文件不存在或已被删除"

        old_category, old_year, old_file_no, old_name, old_rel = (
            row[0] or "",
            row[1] or "",
            row[2] or "",
            row[3] or "",
            row[4] or "",
        )
        cur_category = new_category if new_category is not None else old_category
        cur_year = new_year if new_year is not None else old_year
        cur_file_no = new_file_no if new_file_no is not None else old_file_no
        cur_name = (
            safe_filename(new_file_name)
            if new_file_name
            else (old_name or "未命名.pdf")
        )

        if not cur_category or not cur_year:
            return False, "类别和年度不能为空"
        try:
            cur_year = _to_int_year(cur_year)
        except ValueError as e:
            return False, str(e)

        new_rel = os.path.join(
            safe_filename(cur_category), safe_filename(cur_year), cur_name
        )

        if new_rel != old_rel:
            cursor.execute(
                "SELECT COUNT(*) FROM CommonFiles WHERE FilePath=? AND ID<>? AND IsActive=1",
                (new_rel, file_id),
            )
            if cursor.fetchone()[0] > 0:
                return (
                    False,
                    f"目标位置已有档案：{new_rel}，请修改类别/年度/文件名后再试",
                )

            old_full = build_full_path(old_rel) if old_rel else None
            new_full = build_full_path(new_rel)
            base_abs = os.path.abspath(BASE_DIR)
            if not os.path.abspath(new_full).startswith(base_abs + os.sep):
                return False, "非法文件路径"
            os.makedirs(os.path.dirname(new_full), exist_ok=True)

            if old_full and os.path.isfile(old_full):
                if os.path.abspath(old_full) != os.path.abspath(new_full):
                    if os.path.exists(new_full):
                        return False, f"目标位置磁盘上已有同名文件：{cur_name}"
                    os.rename(old_full, new_full)
                    moved = (old_full, new_full)
            else:
                logger.warning(
                    f"档案 ID {file_id} 的磁盘文件不存在，仅更新库中路径：{old_rel} -> {new_rel}"
                )

        cursor.execute(
            "UPDATE CommonFiles SET Category=?, Year=?, FileNo=?, FileName=?, FilePath=?, "
            "UpdateTime=GETDATE() WHERE ID=? AND IsActive=1",
            (cur_category, cur_year, cur_file_no, cur_name, new_rel, file_id),
        )
        conn.commit()
    except Exception as e:
        if conn:
            try:
                conn.rollback()
            except Exception:
                pass
        if moved:
            try:
                os.rename(moved[1], moved[0])
            except OSError as err:
                logger.warning(f"回滚物理文件失败 {moved[1]} -> {moved[0]}: {err}")
        if is_unique_violation(e):
            return False, "目标位置已有档案记录，未做修改"
        logger.exception("保存文件信息失败")
        return False, str(e)
    finally:
        if conn:
            conn.close()

    _clear_cache()
    return True, "修改成功"


def update_file_info(old_file_id, new_file_no, category, year, file_name):
    """兼容旧调用：修改文号/类别/年度/文件名（含搬到新位置），只动 CommonFiles。"""
    return save_file_info(
        old_file_id, category, year, file_no=new_file_no, file_name=file_name
    )


# ---------------------------------------------------------------------------
# 人员：只写 CommonFilePersons，绝不触碰 CommonFiles / 磁盘
# ---------------------------------------------------------------------------
def update_persons_only(file_id, persons):
    """整体替换某文件的关联人员（先 DELETE 再 INSERT）。

    - 只操作 CommonFilePersons；不修改 CommonFiles 的归档字段，不搬磁盘文件。
    - persons 为 None 表示不动人员；[] 表示清空人员。
    - 返回 (ok, msg)：文件不存在 -> (False, "文件不存在或已被删除")；其它异常抛出。
    """
    conn = None
    try:
        conn = _conn()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT 1 FROM CommonFiles WHERE ID=? AND IsActive=1", (file_id,)
        )
        if not cursor.fetchone():
            return False, "文件不存在或已被删除"

        if persons is not None:
            cursor.execute("DELETE FROM CommonFilePersons WHERE FileID=?", (file_id,))
            seen = set()
            for p in persons:
                name = (p.get("personName") or "").strip()
                if not name or name in seen:
                    continue
                seen.add(name)
                cursor.execute(
                    "INSERT INTO CommonFilePersons (FileID, PersonName, Summary, IsActive) "
                    "VALUES (?, ?, ?, 1)",
                    (file_id, name, (p.get("summary") or "").strip()),
                )
        conn.commit()
    except Exception:
        if conn:
            try:
                conn.rollback()
            except Exception:
                pass
        raise
    finally:
        if conn:
            conn.close()

    _clear_cache()
    return True, "人员更新成功"


def update_persons(file_id, persons):
    """兼容旧调用：只更新人员。归档字段请走 update_file_info。"""
    ok, msg = update_persons_only(file_id, persons)
    if not ok:
        raise ValueError(msg)
    return True


def insert_file(
    category,
    year,
    file_no,
    file_name,
    relative_path,
    file_size,
    file_type,
    md5_hash,
    upload_by,
    persons,
):
    conn = None
    try:
        conn = _conn()
        cursor = conn.cursor()

        # Year 列是 int，入库前统一校验
        year = _to_int_year(year)

        # 判据 MD5：同一份文件只能归一处，整库查重
        if md5_hash:
            cursor.execute(
                "SELECT COUNT(*) FROM CommonFiles WHERE MD5Hash=? AND IsActive=1",
                (md5_hash,),
            )
            if cursor.fetchone()[0] > 0:
                raise ValueError("同一文件（MD5 相同）已存在，未重复保存")

        # 兜底：同一路径已存在有效记录时不允许再插一条
        cursor.execute(
            "SELECT COUNT(*) FROM CommonFiles WHERE FilePath=? AND IsActive=1",
            (relative_path,),
        )
        if cursor.fetchone()[0] > 0:
            raise ValueError(f"同一路径已存在档案记录：{relative_path}")

        cursor.execute(
            """
            INSERT INTO CommonFiles
                (Category, Year, FileNo, FileName, FilePath, FileSize, FileType, MD5Hash, UploadBy)
            OUTPUT INSERTED.ID
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
            (
                category,
                year,
                file_no,
                file_name,
                relative_path,
                file_size,
                file_type,
                md5_hash,
                upload_by,
            ),
        )
        file_id = cursor.fetchone()[0]

        seen = set()
        for p in persons:
            name = (p.get("personName") or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            cursor.execute(
                "INSERT INTO CommonFilePersons (FileID, PersonName, Summary, IsActive) "
                "VALUES (?, ?, ?, 1)",
                (file_id, name, (p.get("summary") or "").strip()),
            )

        conn.commit()
        _clear_cache()
    except Exception:
        if conn:
            conn.rollback()
        raise
    finally:
        if conn:
            conn.close()


def update_pdf_file(file_id, uploaded_file):
    """替换已有文件的正文，保持原路径和文件名（只能 PDF）。

    实现要点：先写临时文件再原子替换，避免"wb"直接清空原文件后
    写入中途失败，导致原文件丢失、库里记录指向空文件。
    """
    conn = None
    try:
        conn = _conn()
        cursor = conn.cursor()

        cursor.execute(
            "SELECT FileNo, FilePath, FileName FROM CommonFiles WHERE ID=? AND IsActive=1",
            (file_id,),
        )
        row = cursor.fetchone()
        if not row:
            return False, "文件不存在"

        file_no, file_path, file_name = row
        if not file_path:
            return False, "该记录没有对应文件"

        # 按库里保存的文件名判断，避免把 .docx 覆盖到 .pdf 名字上
        stored_ext = os.path.splitext(file_name or file_path)[1].lower()
        if stored_ext != ".pdf":
            return (
                False,
                f"该文件是 {stored_ext or '未知'} 格式，不支持在此替换，"
                "请用“修改信息”处理",
            )
        if os.path.splitext(uploaded_file.name)[1].lower() != ".pdf":
            return False, "只能上传PDF文件"

        full_path = build_full_path(file_path)
        base_abs = os.path.abspath(BASE_DIR)
        if not os.path.abspath(full_path).startswith(base_abs + os.sep):
            return False, "非法文件路径"
        os.makedirs(os.path.dirname(full_path), exist_ok=True)

        # 读入上传内容并算 MD5
        chunks = []
        md5 = hashlib.md5()
        for chunk in uploaded_file.chunks():
            chunks.append(chunk)
            md5.update(chunk)
        content = b"".join(chunks)
        md5_hash = md5.hexdigest()

        # 替换后的内容若与另一条有效档案完全相同，说明是同一份文件，不允许再存一份
        cursor.execute(
            "SELECT ID, Category, Year, FileName FROM CommonFiles "
            "WHERE MD5Hash=? AND IsActive=1 AND ID<>?",
            (md5_hash, file_id),
        )
        dup = cursor.fetchone()
        if dup:
            where = f"{dup[1] or '未分类'}/{dup[2] or '无年度'}"
            return (
                False,
                f"上传内容与另一份已归档文件完全相同（{where}，{dup[3] or ''}），"
                "不能重复保存",
            )

        # 先写临时文件再原子替换
        tmp_path = full_path + ".tmp"
        try:
            with open(tmp_path, "wb") as f:
                f.write(content)
            os.replace(tmp_path, full_path)
        except Exception as e:
            try:
                if os.path.isfile(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                logger.warning(f"清理临时文件失败: {tmp_path}")
            logger.exception("替换 PDF 物理文件失败")
            return False, f"写入文件失败：{e}"

        try:
            cursor.execute(
                "UPDATE CommonFiles SET FileSize=?, MD5Hash=?, UpdateTime=GETDATE() "
                "WHERE ID=? AND IsActive=1",
                (len(content), md5_hash, file_id),
            )
            conn.commit()
        except Exception as e:
            # 库更新失败：物理文件已被覆盖，无法回滚；只记日志并报错
            if conn:
                try:
                    conn.rollback()
                except Exception:
                    pass
            logger.exception("更新 PDF 数据库记录失败（物理文件已替换）")
            if is_unique_violation(e):
                return False, "更新后与另一份档案内容相同，未保存"
            return False, str(e)

        _clear_cache()
        return True, "更新成功"
    finally:
        if conn:
            conn.close()


def add_category(category_name):
    """新增类别：往 CommonFiles 插一条占位记录，供 SELECT DISTINCT Category 展示。

    占位记录 FileNo=PLACEHOLDER_FILE_NO，列表查询会过滤掉，不会出现在文件列表里。
    返回 (ok, msg)。
    """
    category_name = (category_name or "").strip()
    if not category_name:
        return False, "类别名称不能为空"

    conn = None
    try:
        conn = _conn()
        cursor = conn.cursor()

        # 已存在（含占位记录）就不重复插
        cursor.execute(
            "SELECT COUNT(*) FROM CommonFiles WHERE Category=? AND IsActive=1",
            (category_name,),
        )
        if cursor.fetchone()[0] > 0:
            return False, "该类别已存在"

        # Year 是 int NOT NULL，占位给 0；FilePath NOT NULL 给空串
        cursor.execute(
            """
            INSERT INTO CommonFiles
                (Category, Year, FileNo, FileName, FilePath, FileSize, FileType, MD5Hash, UploadBy, IsActive)
            VALUES (?, ?, ?, ?, ?, 0, '', NULL, ?, 1)
            """,
            (
                category_name,
                0,  # 占位年度（int，不能 NULL）
                PLACEHOLDER_FILE_NO,
                "",
                "",
                "system",
            ),
        )
        conn.commit()
    except Exception:
        if conn:
            try:
                conn.rollback()
            except Exception:
                pass
        raise
    finally:
        if conn:
            conn.close()

    _clear_cache()
    return True, "新增成功"
