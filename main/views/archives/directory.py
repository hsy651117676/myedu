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


# ============================================================================
# 业务列比较：乐观锁不再只靠 rowversion
# 背景：VER_ROW 是 ROWVERSION，本表任何 UPDATE 都会换号——包括后台 OCR 回写
#       YS/BZ、自身删行(XH-1)、插行(XH+1)。用户页面上只是慢了半拍，就被报
#       “该记录已被他人修改”，全是假冲突。
# 方案：用“业务值基线（OLD，前端提交时带的旧值）”判断期间是否真有人改了业务列，
#       版本号只作最后一道 CAS 兜底；重复提交（值已等于目标值）按幂等成功处理。
# ============================================================================
BIZ_COLS = ("CLTM", "FYEAR", "FMONTH", "FDAY", "YS", "BZ")
BIZ_NAMES = {
    "CLTM": "题名",
    "FYEAR": "年",
    "FMONTH": "月",
    "FDAY": "日",
    "YS": "页数",
    "BZ": "备注",
}


def _biz_of_submitted(d):
    """前端提交/缓冲的 dict（CLTM/FYEAR/...）-> 归一化业务值元组"""
    d = d or {}
    return (
        _v_str(d.get("CLTM")),
        _v_int(d.get("FYEAR")),
        _v_int(d.get("FMONTH")),
        _v_int(d.get("FDAY")),
        _v_int(d.get("YS")),
        _v_str(d.get("BZ")),
    )


def _biz_of_db(db_row):
    """DB 行 (CLTM, FYEAR, FMONTH, FDAY, YS, BZ, VER_ROW) -> 归一化业务值元组"""
    return (
        _v_str(db_row[0]),
        _v_int(db_row[1]),
        _v_int(db_row[2]),
        _v_int(db_row[3]),
        _v_int(db_row[4]),
        _v_str(db_row[5]),
    )


def _biz_same(a, b, idx):
    """比较单个业务列：字符串列去空白后比；整数列把 None 与 0 视为同一“未填写”"""
    if idx in (1, 2, 3, 4):
        return (a[idx] or 0) == (b[idx] or 0)
    return (a[idx] or "").strip() == (b[idx] or "").strip()


def _biz_diff(a, b):
    """返回两套业务值里不一致的列名列表"""
    return [BIZ_COLS[i] for i in range(len(BIZ_COLS)) if not _biz_same(a, b, i)]


def _biz_equal(a, b):
    return not _biz_diff(a, b)


def _conflict_msg(old_biz, cur_biz):
    """给出“到底哪几列变了”的准确提示，替代一刀切的“已被他人修改”"""
    changed = _biz_diff(old_biz, cur_biz)
    if not changed:
        return "该记录已被其他操作更新，请刷新后重试"
    names = "、".join(BIZ_NAMES.get(c, c) for c in changed)
    return f"该记录已被他人修改（{names} 与页面不一致），请刷新后重试"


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


def _refresh_should(cursor, rsid):
    """
    按材料目录重算应扫页数，只写 YW_INFO.IsDigital 这一列。

    只碰 IsDigital，不碰 ZB / FB —— 那两列由扫描链路各自维护，
    分列更新才不会互相覆盖。

    用子查询一次 UPDATE 完成，不做「读旧值 + 加减」：
    加减漏一次就永久偏，重算永远等于当前事实，重复执行也不会错。
    YW_INFO 无此人时静默跳过（档案尚未入库，等归档流程建行）；
    同步失败只记日志，不阻断材料保存。
    """
    try:
        cursor.execute(
            "UPDATE YW_INFO SET IsDigital = "
            "(SELECT ISNULL(SUM(YS),0) FROM RS_ARCHINFO WHERE RSID=?) "
            "WHERE RSID=?",
            (int(rsid), int(rsid)),
        )
        return cursor.rowcount
    except Exception as e:
        logger.error(f"同步应扫页数失败 rsid={rsid}: {e}", exc_info=True)
        return 0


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
        def _select_row_full(archid):
            cursor.execute(
                "SELECT CLTM, FYEAR, FMONTH, FDAY, YS, BZ, VER_ROW "
                "FROM RS_ARCHINFO WHERE ARCHID=?",
                (archid,),
            )
            return cursor.fetchone()

        def _update_row(row):
            """业务值基线 + 版本 CAS；返回 (新版本hex, 提示语或 None)"""
            archid = row.get("ARCHID")
            if not archid:
                raise ValueError("UPDATE 缺少 ARCHID")

            new_biz = _biz_of_submitted(row)
            cur = _select_row_full(archid)
            if cur is None:
                raise ConflictError("该记录已被删除，请刷新页面")

            cur_biz, cur_ver = _biz_of_db(cur), cur[6]
            notice = None

            # ① 幂等：库里已经是目标值（重复提交 / 上一次其实已经成功）
            if _biz_equal(cur_biz, new_biz):
                logger.info("directory_save 幂等跳过 ARCHID=%s（值已是目标值）", archid)
                return cur_ver.hex(), None

            ver_hex = (row.get("VER_ROW") or "").strip()
            if not ver_hex or ver_hex.lower() != cur_ver.hex().lower():
                old = row.get("OLD")
                if not old:
                    raise ConflictError("页面版本已过期，请刷新后重试")
                old_biz = _biz_of_submitted(old)

                if _biz_equal(old_biz, cur_biz):
                    # ② 基线 == 库里现值：版本变化来自后台回写（页数/编号），业务列没人动
                    logger.info(
                        "directory_save 版本已过期但业务值未变，按提交值覆盖 ARCHID=%s",
                        archid,
                    )
                elif (new_biz[4] or 0) == (old_biz[4] or 0) and _biz_equal(
                    old_biz[:4] + (cur_biz[4],) + old_biz[5:], cur_biz
                ):
                    # ③ 只有页数被系统回写，且用户没动页数 → 保留系统页数，其余照存
                    notice = (
                        f"页数已由系统更新为 {cur_biz[4] if cur_biz[4] is not None else 0}，"
                        "其余内容已保存"
                    )
                    new_biz = new_biz[:4] + (cur_biz[4],) + new_biz[5:]
                    logger.info(
                        "directory_save 仅页数被系统回写 ARCHID=%s: %s -> %s（保留系统值）",
                        archid,
                        old_biz[4],
                        cur_biz[4],
                    )
                else:
                    raise ConflictError(_conflict_msg(old_biz, cur_biz))

            # ④ CAS 落到刚读到的版本上，防 SELECT 与 UPDATE 之间的毫秒级并发
            cursor.execute(
                "UPDATE RS_ARCHINFO SET CLTM=?, FYEAR=?, FMONTH=?, FDAY=?, YS=?, BZ=? "
                "OUTPUT INSERTED.VER_ROW "
                "WHERE ARCHID=? AND VER_ROW=?",
                (*new_biz, archid, cur_ver),
            )
            r = cursor.fetchone()
            if not r:
                raise ConflictError("该记录正在被其他操作更新，请稍后重试")
            return r[0].hex(), notice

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
            notices = {}
            new_rows = []
            for idx, item in enumerate(batch):
                action = item.get("action", "UPDATE")
                row = item.get("row", {})
                archid = row.get("ARCHID")
                last_err = None
                for attempt in range(MAX_RETRY + 1):
                    try:
                        if action == "UPDATE":
                            new_ver, notice = _update_row(row)
                            if archid:
                                updated_versions[str(archid)] = new_ver
                            if notice:
                                notices[str(archid)] = notice
                        elif action == "DELETE":
                            _delete_row(row)
                        elif action == "NEWROW":
                            # ★ 回传新行（ARCHID/VER_ROW），否则前端拿不到版本，后续编辑必报假冲突
                            new_data = _new_row(row, return_data=True)
                            if new_data:
                                new_rows.append(new_data)
                        elif action == "CHANGENUM":
                            _change_num(row)
                        else:
                            raise ValueError(f"未知 action: {action}")

                        _refresh_should(cursor, rsid)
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
                        "notices": notices,
                        "new_rows": new_rows,
                    },
                    status=status,
                )
            return JsonResponse(
                {
                    "code": 0,
                    "msg": "操作成功",
                    "updated_versions": updated_versions,
                    "notices": notices,
                    "new_rows": new_rows,
                }
            )

        # ========== 单条 ==========
        elif single_action:
            updated_versions = {}
            notices = {}
            if single_action == "UPDATE":
                new_ver, notice = _update_row(single_row)
                if single_row.get("ARCHID"):
                    updated_versions[str(single_row.get("ARCHID"))] = new_ver
                    if notice:
                        notices[str(single_row.get("ARCHID"))] = notice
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
                _refresh_should(cursor, rsid)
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

            _refresh_should(cursor, rsid)
            conn.commit()
            cursor.close()
            logger.info(
                "directory_save 单条完成 rsid=%s action=%s", rsid, single_action
            )
            return JsonResponse(
                {
                    "code": 0,
                    "msg": "操作成功",
                    "updated_versions": updated_versions,
                    "notices": notices,
                }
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
