"""
档案人员维护：档案目录
this: main/views/archives/directory.py
html: templates/archives/person_directory.html, templates/archives/person_directory_js.html
mssql: CATETREE, RS_ARCHINFO, RS_DESCRIPT_{rsid}
route: /archives/person-directory/, /archives/api/directory-tree/, /archives/api/directory-list/,
       /archives/api/directory-save/, /archives/api/directory-all/, /archives/person-directory-all/
permission: @archive_perm_required + _rsid_token（防篡改 rsid）
note: 档案目录增删改查。写接口用 token 解 rsid，读接口用 _parse_rsid_or_403 校验 session 权限。
      ★ 本版：batch 逐条 commit + 单条死锁重试；新增入口/403/单条失败/成功日志。
      ★ 本版修复：
        1) 删除视图 finally 中直接 conn.close()；
        2) _new_row 改用 OUTPUT INSERTED.ARCHID 取 ID；
        3) batch 死锁重试与 db_utils 常量对齐；
        4) 引入 ROWVERSION 乐观锁防并发覆盖，返回新版本号。
"""

from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from main.utils import _get_conn
import json
import logging
import time  # ★ 死锁重试 sleep
from main.utils.decorators import archive_perm_required, _is_admin, _rsid_in_perm
from main.utils import query_dict
from main.utils.token_utils import make_token, parse_token
from main.utils import db_utils  # ★ 引入以复用死锁重试常量
from main.cache import redis_cache as cache
from main.middleware import _client_ip  # ★ 复用中间件 IP
import re

logger = logging.getLogger(__name__)

# 本模块的 salt（用于令牌签名）
SALT = "directory-edit"


class ConflictError(Exception):
    """版本冲突：记录已被他人修改"""


def _get_yhbh(request):
    try:
        return request.user.profile.yhbh or 0
    except Exception:
        return 0


def _parse_rsid_or_403(request, raw_rsid):
    """读接口专用：明文 rsid + session 权限校验"""
    try:
        rsid = int(raw_rsid)
    except (ValueError, TypeError):
        return None, JsonResponse({"code": 400, "msg": "rsid 格式错误"})

    if not _is_admin(request):
        archive_user = request.session.get("archive_user", {})
        if not _rsid_in_perm(rsid, archive_user):
            return None, JsonResponse({"code": 403, "msg": "无权限"})

    return rsid, None


# ★ FIX: 统一的整数安全转换。空串/None -> None；纯数字 -> int；非法 -> None
def _v_int(val):
    if val is None:
        return None
    if isinstance(val, int):
        return val
    s = str(val).strip()
    if s == "":
        return None
    try:
        return int(s)
    except (ValueError, TypeError):
        return None


# ★ FIX: 字符串列统一空串 -> None（CLTM / BZ）。YS 必须走 _v_int
def _v_str(val):
    if val is None:
        return None
    s = re.sub(r"\s+", "", str(val))
    return s if s != "" else None


# ★ FIX: 安全 int（FL / XH / ARCHID）。None/空/非法 -> None
def _safe_int(val):
    if val is None:
        return None
    if isinstance(val, int):
        return val
    s = str(val).strip()
    if s == "":
        return None
    try:
        return int(s)
    except (ValueError, TypeError):
        return None


@login_required
@archive_perm_required
def person_directory_view(request):
    return render(request, "archives/person_directory.html")


@login_required
@archive_perm_required(json_response=True)
def directory_tree_api(request):
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return err

    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT FL, JBBH + '、' + FLSM AS name, PID FROM CATETREE WHERE PID=-1 ORDER BY FL"
        )
        rows = [{"fl": r[0], "name": r[1], "pid": r[2]} for r in cursor.fetchall()]

        cursor.execute(
            "SELECT FL, JBBH + '、' + FLSM AS name, PID FROM CATETREE WHERE PID=4 ORDER BY FL"
        )
        sub4 = [{"fl": r[0], "name": r[1]} for r in cursor.fetchall()]

        cursor.execute(
            "SELECT FL, JBBH + '、' + FLSM AS name, PID FROM CATETREE WHERE PID=9 ORDER BY FL"
        )
        sub9 = [{"fl": r[0], "name": r[1]} for r in cursor.fetchall()]

        cursor.close()
        return JsonResponse(
            {
                "code": 0,
                "tree": rows,
                "sub4": sub4,
                "sub9": sub9,
                "_rsid_token": make_token(rsid, salt=SALT),
            }
        )
    except Exception as e:
        logger.error("directory_tree_api error rsid=%s err=%s", rsid, e)
        return JsonResponse({"code": 500, "msg": str(e)}, status=500)


@login_required
@archive_perm_required(json_response=True)
def directory_list_api(request):
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return err

    fl = request.GET.get("fl", "1")
    try:
        fl_int = int(fl)
    except (ValueError, TypeError):
        return JsonResponse({"code": 400, "msg": "fl 格式错误"}, status=400)

    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT a.ARCHID, a.RSID, a.XH, a.CLTM, a.FYEAR, a.FMONTH, a.FDAY, a.YS, a.BZ, a.FL,
                a.VER_ROW,
                b.JBBH + '-' + CAST(a.XH AS VARCHAR(5)) AS 编号
            FROM RS_ARCHINFO a
            LEFT JOIN CATETREE b ON a.FL = b.FL
            WHERE a.RSID=? AND a.FL=? ORDER BY a.XH
            """,
            (int(rsid), fl_int),
        )
        cols = [col[0] for col in cursor.description]
        rows = [dict(zip(cols, r)) for r in cursor.fetchall()]
        cursor.close()

        # ★ 新增：将 pyodbc 读出的 bytes 转换为 hex 字符串，供前端原样带回
        for row in rows:
            if row.get("VER_ROW"):
                row["VER_ROW"] = row["VER_ROW"].hex()
            else:
                row["VER_ROW"] = ""

        # 批量查扫描页数，避免 N+1
        scan_map = _get_scan_pages_batch(rsid, [r["ARCHID"] for r in rows])
        for row in rows:
            row["扫描页数"] = scan_map.get(row["ARCHID"], 0)

        return JsonResponse({"code": 0, "data": rows})
    except Exception as e:
        logger.error("directory_list_api error rsid=%s fl=%s err=%s", rsid, fl, e)
        return JsonResponse({"code": 500, "msg": str(e)}, status=500)


def _get_scan_pages_batch(rsid, archids):
    """批量查扫描页数，缓存 30 分钟。返回 {archid: pages}"""
    if not archids:
        return {}
    result = {}
    missing = []
    for aid in archids:
        key = f"scan:pages:{rsid}:{aid}"
        v = cache.get(key)
        if v is not None:
            result[aid] = v
        else:
            missing.append(aid)

    if not missing:
        return result

    try:
        table_name = f"RS_DESCRIPT_{int(rsid)}"
        placeholders = ",".join(["?"] * len(missing))
        rows = query_dict(
            f"SELECT Archid, COUNT(*) AS cnt FROM {table_name} "
            f"WHERE Archid IN ({placeholders}) GROUP BY Archid",
            tuple(missing),
        )
        found = {r["Archid"]: r["cnt"] for r in (rows or [])}
        for aid in missing:
            cnt = found.get(aid, 0)
            result[aid] = cnt
            cache.set(f"scan:pages:{rsid}:{aid}", cnt, 1800)
    except Exception:
        for aid in missing:
            result.setdefault(aid, 0)
    return result


def _get_scan_pages(rsid, archid):
    """单条版（保留兼容）"""
    m = _get_scan_pages_batch(rsid, [archid])
    return m.get(archid, 0)


def _invalidate_scan_cache(rsid, archid):
    """删除/新增后清缓存"""
    try:
        cache.delete(f"scan:pages:{rsid}:{archid}")
    except Exception:
        pass


# 删除行时级联删扫描描述表（RS_DESCRIPT_{rsid}）中的记录
def _cascade_delete_scan(cursor, rsid, archid):
    try:
        table_name = f"RS_DESCRIPT_{int(rsid)}"
        cursor.execute("SELECT OBJECT_ID(?)", (table_name,))
        if cursor.fetchone()[0] is None:
            return
        cursor.execute(f"SELECT COUNT(*) FROM {table_name} WHERE Archid=?", (archid,))
        if cursor.fetchone()[0] == 0:
            return
        cursor.execute(f"DELETE FROM {table_name} WHERE Archid=?", (archid,))
    except Exception as e:
        logger.warning(f"_cascade_delete_scan 失败 rsid={rsid} archid={archid}: {e}")


@login_required
@csrf_exempt
def directory_save_api(request):
    if request.method != "POST":
        return JsonResponse({"code": 405, "msg": "方法不允许"}, status=405)
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"code": 400, "msg": "请求体格式错误"}, status=400)

    client_ip = _client_ip(request)

    logger.debug(
        "directory_save 收到请求 user=%s ip=%s batch_len=%s action=%s",
        getattr(request.user, "username", "?"),
        client_ip,
        len(data.get("batch", []) or []),
        data.get("action", ""),
    )

    # ===== 从 token 解出 rsid =====
    rsid_str = parse_token(data.get("_rsid_token"), salt=SALT)
    if rsid_str is None:
        logger.warning(
            "directory_save token 无效 user=%s ip=%s token_prefix=%r",
            getattr(request.user, "username", "?"),
            client_ip,
            str(data.get("_rsid_token"))[:20],
        )
        return JsonResponse(
            {"code": 403, "msg": "令牌无效或已过期，请刷新页面"},
            status=403,
        )
    try:
        rsid = int(rsid_str)
    except (ValueError, TypeError):
        logger.warning(
            "directory_save rsid 非法 user=%s rsid_str=%r",
            getattr(request.user, "username", "?"),
            rsid_str,
        )
        return JsonResponse({"code": 403, "msg": "令牌无效"}, status=403)

    # ===== 权限校验 =====
    if not _is_admin(request):
        archive_user = request.session.get("archive_user", {})
        if not _rsid_in_perm(rsid, archive_user):
            logger.warning(
                "directory_save 无权限 user=%s rsid=%s",
                getattr(request.user, "username", "?"),
                rsid,
            )
            return JsonResponse({"code": 403, "msg": "无权限"}, status=403)

    batch = data.get("batch", [])
    single_action = data.get("action", "")
    single_row = data.get("row", {})

    try:
        conn = _get_conn()
        cursor = conn.cursor()

        # ========== 内部工具 ==========
        def _update_row(row):
            ver_hex = row.get("VER_ROW")
            if not ver_hex:
                raise ConflictError("保存冲突：该记录已被他人修改，请刷新页面后重试")

            cursor.execute(
                "UPDATE RS_ARCHINFO SET CLTM=?, FYEAR=?, FMONTH=?, FDAY=?, YS=?, BZ=? "
                "OUTPUT INSERTED.VER_ROW "
                "WHERE ARCHID=? AND VER_ROW=?",
                (
                    _v_str(row.get("CLTM")),
                    _v_int(row.get("FYEAR")),
                    _v_int(row.get("FMONTH")),
                    _v_int(row.get("FDAY")),
                    _v_int(row.get("YS")),
                    _v_str(row.get("BZ")),
                    row.get("ARCHID"),
                    bytes.fromhex(ver_hex),
                ),
            )
            r = cursor.fetchone()
            if not r:
                raise ConflictError("保存冲突：该记录已被他人修改，请刷新页面后重试")
            return r[0].hex()

        def _delete_row(row):
            cursor.execute(
                "SELECT FL, XH FROM RS_ARCHINFO WHERE ARCHID=?",
                (row.get("ARCHID"),),
            )
            del_info = cursor.fetchone()
            if not del_info:
                return
            fl, xh = del_info
            cursor.execute(
                "DELETE FROM RS_ARCHINFO WHERE ARCHID=?",
                (row.get("ARCHID"),),
            )
            cursor.execute(
                "UPDATE RS_ARCHINFO SET XH=XH-1 WHERE RSID=? AND FL=? AND XH>?",
                (int(rsid), fl, xh),
            )
            _cascade_delete_scan(cursor, rsid, row.get("ARCHID"))
            _invalidate_scan_cache(rsid, row.get("ARCHID"))

        def _new_row(row, return_data=False):
            fl = _safe_int(row.get("FL"))
            if fl is None or fl <= 0:
                raise ValueError(f"NEWROW FL 非法: {row.get('FL')!r}")
            cursor.execute(
                "SELECT ISNULL(MAX(XH),0) FROM RS_ARCHINFO WITH (UPDLOCK, HOLDLOCK) WHERE RSID=? AND FL=?",
                (int(rsid), fl),
            )
            xh = cursor.fetchone()[0] + 1

            cursor.execute(
                "INSERT INTO RS_ARCHINFO (RSID, XH, FL, CLTM, FYEAR, FMONTH, FDAY, YS, BZ, ADDTIME) "
                "OUTPUT INSERTED.ARCHID "
                "VALUES (?,?,?,?,?,?,?,?,?,GETDATE())",
                (
                    int(rsid),
                    xh,
                    fl,
                    _v_str(row.get("CLTM")),
                    _v_int(row.get("FYEAR")),
                    _v_int(row.get("FMONTH")),
                    _v_int(row.get("FDAY")),
                    _v_int(row.get("YS")),
                    _v_str(row.get("BZ")),
                ),
            )
            inserted = cursor.fetchone()
            logger.info(
                "NEWROW OUTPUT inserted=%r rowcount=%s", inserted, cursor.rowcount
            )

            if not return_data:
                return None

            if not inserted or inserted[0] is None:
                raise ValueError("NEWROW INSERT 未返回 ARCHID（OUTPUT INSERTED 为空）")

            archid = int(inserted[0])
            cursor.execute(
                """SELECT a.ARCHID, a.RSID, a.XH, a.CLTM, a.FYEAR, a.FMONTH, a.FDAY, a.YS, a.BZ, a.FL,
                          a.VER_ROW,
                          b.JBBH + '-' + CAST(a.XH AS VARCHAR(5)) AS 编号
                   FROM RS_ARCHINFO a LEFT JOIN CATETREE b ON a.FL = b.FL
                   WHERE a.ARCHID=? AND a.RSID=?""",
                (archid, int(rsid)),
            )
            cols = [c[0] for c in cursor.description]
            res_dict = dict(zip(cols, cursor.fetchone()))
            if res_dict.get("VER_ROW"):
                res_dict["VER_ROW"] = res_dict["VER_ROW"].hex()
            return res_dict

        def _change_num(row):
            xh = _safe_int(row.get("XH"))
            if xh is None:
                raise ValueError(f"CHANGENUM XH 非法: {row.get('XH')!r}")
            cursor.execute(
                "UPDATE RS_ARCHINFO SET XH=? WHERE ARCHID=?",
                (xh, row.get("ARCHID")),
            )

        # ========== batch：逐条 commit + 单条死锁重试 ==========
        if batch:
            MAX_RETRY = db_utils.MAX_RETRIES - 1
            RETRY_DELAY = db_utils.RETRY_DELAY
            succeeded = 0
            failed = []
            updated_versions = {}
            for idx, item in enumerate(batch):
                action = item.get("action", "UPDATE")
                row = item.get("row", {})
                archid = row.get("ARCHID")
                last_err = None
                for attempt in range(MAX_RETRY + 1):
                    try:
                        if action == "UPDATE":
                            new_ver = _update_row(row)
                            if archid:
                                updated_versions[str(archid)] = new_ver
                        elif action == "DELETE":
                            _delete_row(row)
                        elif action == "NEWROW":
                            _new_row(row, return_data=False)
                        elif action == "CHANGENUM":
                            _change_num(row)
                        else:
                            raise ValueError(f"未知 action: {action}")

                        conn.commit()
                        succeeded += 1
                        last_err = None
                        break
                    except Exception as e:
                        conn.rollback()
                        last_err = e
                        err_str = str(e)
                        is_deadlock = (
                            "40001" in err_str
                            or "1205" in err_str
                            or "1222" in err_str
                            or "deadlocked" in err_str.lower()
                        )
                        if is_deadlock and attempt < MAX_RETRY:
                            logger.warning(
                                "batch 死锁重试 rsid=%s idx=%s attempt=%s err=%s",
                                rsid,
                                idx,
                                attempt + 1,
                                err_str[:200],
                            )
                            time.sleep(RETRY_DELAY * (attempt + 1))
                            continue
                        break

                if last_err is not None:
                    failed.append(
                        {
                            "idx": idx,
                            "action": action,
                            "ARCHID": archid,
                            "err": str(last_err)[:200],
                            "conflict": isinstance(last_err, ConflictError),
                        }
                    )
                    logger.error(
                        "batch 单条失败 rsid=%s idx=%s action=%s ARCHID=%s err=%s",
                        rsid,
                        idx,
                        action,
                        archid,
                        str(last_err)[:500],
                    )

            cursor.close()
            logger.info(
                "batch 完成 rsid=%s total=%s ok=%s fail=%s",
                rsid,
                len(batch),
                succeeded,
                len(failed),
            )
            if failed:
                status = 409 if any(f.get("conflict") for f in failed) else 500
                return JsonResponse(
                    {
                        "code": status,
                        "msg": f"成功 {succeeded} 条，失败 {len(failed)} 条",
                        "failed": failed,
                        "updated_versions": updated_versions,
                    },
                    status=status,
                )
            return JsonResponse(
                {"code": 0, "msg": "操作成功", "updated_versions": updated_versions}
            )

        # ========== 单条 ==========
        elif single_action:
            updated_versions = {}
            if single_action == "UPDATE":
                new_ver = _update_row(single_row)
                if single_row.get("ARCHID"):
                    updated_versions[str(single_row.get("ARCHID"))] = new_ver
            elif single_action == "DELETE":
                _delete_row(single_row)
            elif single_action == "InsertUp":
                xh = _safe_int(single_row.get("XH"))
                fl = _safe_int(single_row.get("FL"))
                if xh is None or fl is None or fl <= 0:
                    raise ValueError(f"InsertUp XH/FL 非法: {single_row!r}")
                cursor.execute(
                    "UPDATE RS_ARCHINFO WITH (UPDLOCK, HOLDLOCK) SET XH=XH+1 "
                    "WHERE RSID=? AND FL=? AND XH>=?",
                    (int(rsid), fl, xh),
                )
                cursor.execute(
                    "INSERT INTO RS_ARCHINFO (RSID, XH, FL, ADDTIME) VALUES (?,?,?,GETDATE())",
                    (int(rsid), xh, fl),
                )
            elif single_action == "InsertDown":
                xh = _safe_int(single_row.get("XH"))
                fl = _safe_int(single_row.get("FL"))
                if xh is None or fl is None or fl <= 0:
                    raise ValueError(f"InsertDown XH/FL 非法: {single_row!r}")
                cursor.execute(
                    "UPDATE RS_ARCHINFO WITH (UPDLOCK, HOLDLOCK) SET XH=XH+1 "
                    "WHERE RSID=? AND FL=? AND XH>?",
                    (int(rsid), fl, xh),
                )
                cursor.execute(
                    "INSERT INTO RS_ARCHINFO (RSID, XH, FL, ADDTIME) VALUES (?,?,?,GETDATE())",
                    (int(rsid), xh + 1, fl),
                )
            elif single_action == "NEWROW":
                new_data = _new_row(single_row, return_data=True)
                conn.commit()
                cursor.close()
                return JsonResponse({"code": 0, "msg": "操作成功", "data": new_data})
            elif single_action == "CHANGENUM":
                _change_num(single_row)
            else:
                logger.warning(
                    "directory_save 未知 action rsid=%s action=%s", rsid, single_action
                )
                return JsonResponse(
                    {"code": 400, "msg": f"未知 action: {single_action}"}, status=400
                )

            conn.commit()
            cursor.close()
            logger.info(
                "directory_save 单条完成 rsid=%s action=%s", rsid, single_action
            )
            return JsonResponse(
                {"code": 0, "msg": "操作成功", "updated_versions": updated_versions}
            )

        logger.warning("directory_save 空请求 rsid=%s", rsid)
        return JsonResponse({"code": 400, "msg": "空请求"}, status=400)
    except ConflictError as e:
        logger.error(
            "directory_save 版本冲突 rsid=%s action=%s err=%s",
            locals().get("rsid", "?"),
            locals().get("single_action", ""),
            e,
        )
        try:
            conn = locals().get("conn")
            if conn:
                conn.rollback()
        except Exception:
            pass
        return JsonResponse({"code": 409, "msg": str(e)}, status=409)
    except Exception as e:
        logger.error(
            "directory_save 外层异常 rsid=%s batch_len=%s action=%s err=%s",
            locals().get("rsid", "?"),
            len(locals().get("batch", []) or []),
            locals().get("single_action", ""),
            e,
        )
        try:
            conn = locals().get("conn")
            if conn:
                conn.rollback()
        except Exception:
            pass
        return JsonResponse({"code": 500, "msg": str(e)}, status=500)


@login_required
@archive_perm_required(json_response=True)
def all_directory_api(request):
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return err

    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT c.JBBH + '、' + c.FLSM + '-' + CAST(a.FL AS VARCHAR) + '-' + CAST(a.XH AS VARCHAR) AS 类别序号,
                   a.CLTM AS 材料名称,
                   a.FYEAR AS 年, a.FMONTH AS 月, a.FDAY AS 日, a.YS AS 页数, a.BZ AS 备注
            FROM RS_ARCHINFO a
            LEFT JOIN CATETREE c ON a.FL = c.FL
            WHERE a.RSID = ?
              AND a.FL > 0
              AND a.CLTM IS NOT NULL AND a.CLTM != ''
            ORDER BY a.FL, a.XH
            """,
            (int(rsid),),
        )
        cols = [c[0] for c in cursor.description]
        rows = [dict(zip(cols, r)) for r in cursor.fetchall()]
        cursor.close()
        return JsonResponse({"code": 0, "data": rows})
    except Exception as e:
        logger.error("all_directory_api error rsid=%s err=%s", rsid, e)
        return JsonResponse({"code": 500, "msg": str(e)}, status=500)


@login_required
def all_directory_page(request):
    return render(request, "archives/person_directory_all.html")
