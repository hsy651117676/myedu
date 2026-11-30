"""
机构与人员维护
this:myedu/main/views/archivesSystem/organization.py
note:
本次修复（不改动任何数据库结构）：
1. 取回新增人员 RSID 改为 OUTPUT INSERTED.RSID（与 INSERT 同批次），
   并保留 SCOPE_IDENTITY() / 按 IDCARD 反查两级兜底；
   三级都失败时回滚并报错，绝不让 None 拼进 CREATE TABLE（RS_DESCRIPT_None 的成因）。
2. 建表改为幂等：IF OBJECT_ID(...) IS NULL CREATE TABLE ...，重试不再撞 2714。
3. 表名拼接前做纯数字白名单校验，杜绝注入。
4. 新增人员不再写 CSNY（出生年月由业务侧维护，原代码写入的 YYYY-MM-DD
   与存量 YYYYMM 格式不一致，属于脏数据）；保留 XB。
5. 批量新增：查重合并成一条 IN 查询；逐条容错，单条失败不影响整批；
   errors 在成功和失败分支都返回给前端。
6. 所有裸 except 改为 except Exception 并补 exc_info=True，日志带 traceback。
7. 人员列表 / 机构树查询逻辑保持不变。
"""

import json
import logging
import re

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt

from main.utils import _get_conn
from main.utils.decorators import admin_required

logger = logging.getLogger(__name__)

# RS_DESCRIPT 表名后缀只允许纯数字
_RSID_SAFE = re.compile(r"^\d{1,10}$")

# RS_DESCRIPT_{rsid} 的表结构，与老库现有表完全一致
RS_DESCRIPT_COLS = """
    Archid int NULL,
    Length int NULL,
    Path varchar(50) NULL,
    Pdfkey varchar(64) NULL,
    Sxh int NULL,
    Oldfilename varchar(60) NULL,
    Newfilename varchar(60) NULL,
    uptime datetime NULL,
    GaoQingLength int NULL,
    GAOQINGPDFKEY varchar(100) NULL
"""


# ==================== 公共工具 ====================


def _validate_idcard(idcard):
    """
    校验 18 位身份证：长度、前 17 位数字、末位数字或 X、GB 11643 校验位。
    返回 (是否合法, 错误信息)。
    """
    if not idcard or len(idcard) != 18:
        return False, "身份证号必须为18位"
    body, check = idcard[:17], idcard[17].upper()
    if not body.isdigit():
        return False, "身份证号前17位必须为数字"
    if check not in "0123456789X":
        return False, "身份证号末位必须为数字或X"

    weights = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
    codes = "10X98765432"
    total = sum(int(body[i]) * weights[i] for i in range(17))
    if codes[total % 11] != check:
        return False, "身份证号校验位不正确，请核对"

    # 出生日期合法性
    y, m, d = int(body[6:10]), int(body[10:12]), int(body[12:14])
    if not (1 <= m <= 12 and 1 <= d <= 31) or not (1900 <= y <= 2100):
        return False, "身份证号中的出生日期不合法"
    return True, ""


def _gender_from_idcard(idcard):
    """第 17 位奇数为男、偶数为女。"""
    return "男" if int(idcard[16]) % 2 == 1 else "女"


def _get_new_rsid(cursor, idcard):
    """
    三级兜底取回刚插入的 RSID。全部失败返回 None，由调用方回滚。

    1) cursor 上已有的 OUTPUT INSERTED.RSID 结果集；
    2) 同会话 SCOPE_IDENTITY()；
    3) 按 IDCARD 反查（插入前已校验过唯一性，必然命中）。
    """
    # 1) OUTPUT 结果集
    try:
        row = cursor.fetchone()
        if row and row[0] is not None:
            return int(row[0])
    except Exception as e:  # noqa: BLE001
        logger.debug("读取 OUTPUT 结果集失败: %s", e)

    # 2) SCOPE_IDENTITY()
    try:
        cursor.execute("SELECT SCOPE_IDENTITY()")
        row = cursor.fetchone()
        if row and row[0] is not None:
            return int(row[0])
    except Exception as e:  # noqa: BLE001
        logger.debug("SCOPE_IDENTITY() 失败: %s", e)

    # 3) 按身份证号反查
    try:
        cursor.execute("SELECT RSID FROM RS_INFO WHERE IDCARD = ?", (idcard,))
        row = cursor.fetchone()
        if row and row[0] is not None:
            logger.warning("RSID 通过 IDCARD 反查获得: %s (%s)", row[0], idcard)
            return int(row[0])
    except Exception as e:  # noqa: BLE001
        logger.debug("按 IDCARD 反查 RSID 失败: %s", e)

    return None


def _create_descript_table(cursor, rsid):
    """幂等创建 RS_DESCRIPT_{rsid}。表已存在则跳过，重跑不报 2714。"""
    if not _RSID_SAFE.match(str(rsid)):
        raise ValueError(f"非法 RSID，拒绝拼接表名: {rsid!r}")
    cursor.execute(
        f"IF OBJECT_ID('dbo.RS_DESCRIPT_{rsid}', 'U') IS NULL "
        f"CREATE TABLE dbo.RS_DESCRIPT_{rsid} ({RS_DESCRIPT_COLS})"
    )


def _rows_to_dicts(cursor):
    cols = [c[0] for c in cursor.description]
    return [dict(zip(cols, r)) for r in cursor.fetchall()]


# ==================== 页面 ====================


@login_required
@admin_required
def page(request):
    return render(request, "archivesSystem/organization.html")


# ==================== 机构树 ====================


@login_required
@admin_required
def tree_api(request):
    """第一层：PID = -1，带子节点数和人员数"""
    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT d.BM, d.BMMC, d.BMDM, d.SXH, d.PID,
                   (SELECT COUNT(*) FROM DEPART WHERE PID = d.BM) AS childCount,
                   (SELECT COUNT(*) FROM USERS_DEPARTMENT WHERE DEPARTMENTID = d.BM) AS personCount
            FROM DEPART d
            WHERE d.PID = -1
            ORDER BY d.SXH, d.BM
        """)
        rows = _rows_to_dicts(cursor)
        cursor.close()
        return JsonResponse({"code": 0, "data": rows})
    except Exception as e:  # noqa: BLE001
        logger.error("获取机构树失败: %s", e, exc_info=True)
        return JsonResponse({"code": 500, "msg": "获取机构树失败"})
    finally:
        if conn:
            conn.close()


@login_required
@admin_required
def tree_children_api(request):
    """子节点，带子节点数和人员数（支持无限层级懒加载）"""
    pid = request.GET.get("pid")
    if pid is None:
        return JsonResponse({"code": 400, "msg": "缺少pid"})
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return JsonResponse({"code": 400, "msg": "pid 格式错误"})

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT d.BM, d.BMMC, d.BMDM, d.SXH, d.PID,
                   (SELECT COUNT(*) FROM DEPART WHERE PID = d.BM) AS childCount,
                   (SELECT COUNT(*) FROM USERS_DEPARTMENT WHERE DEPARTMENTID = d.BM) AS personCount
            FROM DEPART d
            WHERE d.PID = ?
            ORDER BY d.SXH, d.BM
            """,
            (pid,),
        )
        rows = _rows_to_dicts(cursor)
        cursor.close()
        return JsonResponse({"code": 0, "data": rows})
    except Exception as e:  # noqa: BLE001
        logger.error("获取子节点失败: %s", e, exc_info=True)
        return JsonResponse({"code": 500, "msg": "获取子节点失败"})
    finally:
        if conn:
            conn.close()


# ==================== 机构操作 ====================


@login_required
@admin_required
@csrf_exempt
def save_api(request):
    """新增机构"""
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"code": 400, "msg": "参数格式错误"})

    bmmc = str(data.get("bmmc", "")).strip()
    bmdm = str(data.get("bmdm", "")).strip()
    pid = data.get("pid")
    sxh = data.get("sxh", 0)

    if not bmmc:
        return JsonResponse({"code": 400, "msg": "机构名称不能为空"})
    try:
        pid = int(pid) if pid is not None else -1
        sxh = int(sxh) if sxh not in (None, "") else 0
    except (TypeError, ValueError):
        return JsonResponse({"code": 400, "msg": "上级机构或排序号格式错误"})

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()

        # 上级机构必须存在（-1 表示挂在根下）
        if pid != -1:
            cursor.execute("SELECT COUNT(*) FROM DEPART WHERE BM = ?", (pid,))
            if cursor.fetchone()[0] == 0:
                cursor.close()
                return JsonResponse({"code": 400, "msg": "上级机构不存在"})

        # 同一上级下机构名不重复
        cursor.execute(
            "SELECT COUNT(*) FROM DEPART WHERE PID = ? AND BMMC = ?", (pid, bmmc)
        )
        if cursor.fetchone()[0] > 0:
            cursor.close()
            return JsonResponse({"code": 400, "msg": "该上级下已存在同名机构"})

        cursor.execute(
            "SET NOCOUNT ON; INSERT INTO DEPART (BMMC, BMDM, SXH, PID) OUTPUT INSERTED.BM VALUES (?, ?, ?, ?)",
            (bmmc, bmdm if bmdm else None, sxh, pid),
        )
        row = cursor.fetchone()
        new_bm = int(row[0]) if row and row[0] is not None else None

        conn.commit()
        cursor.close()
        return JsonResponse({"code": 0, "msg": "新增成功", "bm": new_bm})
    except Exception as e:  # noqa: BLE001
        if conn:
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
        logger.error("新增机构失败: %s", e, exc_info=True)
        return JsonResponse({"code": 500, "msg": f"新增机构失败: {e}"})
    finally:
        if conn:
            conn.close()


@login_required
@admin_required
@csrf_exempt
def delete_api(request):
    """删除机构（有子机构或其子树内有人员时拒绝）"""
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"code": 400, "msg": "参数格式错误"})

    bm = data.get("bm")
    if bm is None:
        return JsonResponse({"code": 400, "msg": "缺少机构ID"})
    try:
        bm = int(bm)
    except (TypeError, ValueError):
        return JsonResponse({"code": 400, "msg": "机构ID格式错误"})

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()

        cursor.execute("SELECT COUNT(*) FROM DEPART WHERE BM = ?", (bm,))
        if cursor.fetchone()[0] == 0:
            cursor.close()
            return JsonResponse({"code": 400, "msg": "机构不存在"})

        # 检查是否有子机构
        cursor.execute("SELECT COUNT(*) FROM DEPART WHERE PID = ?", (bm,))
        if cursor.fetchone()[0] > 0:
            cursor.close()
            return JsonResponse(
                {"code": 400, "msg": "该机构下有子机构，请先删除子机构"}
            )

        # 检查子树内是否有人
        all_dept_ids = set()
        _collect_sub_depts(conn, bm, all_dept_ids, depth=0)
        if all_dept_ids:
            placeholders = ",".join("?" * len(all_dept_ids))
            cursor.execute(
                f"SELECT COUNT(*) FROM USERS_DEPARTMENT WHERE DEPARTMENTID IN ({placeholders})",
                tuple(all_dept_ids),
            )
            if cursor.fetchone()[0] > 0:
                cursor.close()
                return JsonResponse(
                    {"code": 400, "msg": "该机构或其子机构下有人员，无法删除"}
                )

        cursor.execute("DELETE FROM DEPART WHERE BM = ?", (bm,))
        conn.commit()
        cursor.close()
        return JsonResponse({"code": 0, "msg": "删除成功"})
    except Exception as e:  # noqa: BLE001
        if conn:
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
        logger.error("删除机构失败: %s", e, exc_info=True)
        return JsonResponse({"code": 500, "msg": f"删除机构失败: {e}"})
    finally:
        if conn:
            conn.close()


def _collect_sub_depts(conn, bm, result_set, depth=0):
    """递归收集所有子孙机构 BM（带深度保护，防止脏数据造成的死循环）"""
    if depth > 32 or bm in result_set:
        return
    result_set.add(bm)
    cursor = conn.cursor()
    cursor.execute("SELECT BM FROM DEPART WHERE PID = ?", (bm,))
    children = [row[0] for row in cursor.fetchall()]
    cursor.close()
    for child_bm in children:
        _collect_sub_depts(conn, child_bm, result_set, depth + 1)


# ==================== 人员操作 ====================


@login_required
@admin_required
def person_list_api(request):
    """获取机构下的人员列表"""
    bm = request.GET.get("bm")
    keyword = (request.GET.get("keyword") or "").strip()

    if bm is None:
        return JsonResponse({"code": 400, "msg": "缺少机构ID"})
    try:
        bm = int(bm)
    except (TypeError, ValueError):
        return JsonResponse({"code": 400, "msg": "机构ID格式错误"})

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()

        sql = """
            SELECT r.RSID, r.XM, r.IDCARD, r.XB, r.CSNY
            FROM RS_INFO r
            INNER JOIN USERS_DEPARTMENT ud ON r.RSID = ud.RSID
            WHERE ud.DEPARTMENTID = ?
        """
        params = [bm]

        if keyword:
            sql += " AND (r.XM LIKE ? OR r.IDCARD LIKE ? OR r.STRXMPY LIKE ?)"
            like = f"%{keyword}%"
            params.extend([like, like, like])

        sql += " ORDER BY ud.DEPARTMENTORDER, r.RSID"

        cursor.execute(sql, params)
        rows = _rows_to_dicts(cursor)
        cursor.close()
        return JsonResponse({"code": 0, "data": rows})
    except Exception as e:  # noqa: BLE001
        logger.error("获取人员列表失败: %s", e, exc_info=True)
        return JsonResponse({"code": 500, "msg": "获取人员列表失败"})
    finally:
        if conn:
            conn.close()


@login_required
@admin_required
@csrf_exempt
def person_create_api(request):
    """
    新增人员：
      ① RS_INFO 插 1 条（XM / IDCARD / XB，不写 CSNY）
      ② USERS_DEPARTMENT 插 1 条
      ③ 建 RS_DESCRIPT_{rsid}
    三步同一事务，任一步失败整体回滚。
    """
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"code": 400, "msg": "参数格式错误"})

    xm = str(data.get("xm", "")).strip()
    idcard = str(data.get("idcard", "")).strip().upper()
    bm = data.get("bm")

    if not xm:
        return JsonResponse({"code": 400, "msg": "姓名不能为空"})

    ok, err = _validate_idcard(idcard)
    if not ok:
        return JsonResponse({"code": 400, "msg": err})

    if bm is None:
        return JsonResponse({"code": 400, "msg": "缺少所属机构"})
    try:
        bm = int(bm)
    except (TypeError, ValueError):
        return JsonResponse({"code": 400, "msg": "所属机构格式错误"})

    xb = _gender_from_idcard(idcard)

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()

        # 所属机构必须存在
        cursor.execute("SELECT COUNT(*) FROM DEPART WHERE BM = ?", (bm,))
        if cursor.fetchone()[0] == 0:
            cursor.close()
            return JsonResponse({"code": 400, "msg": "所属机构不存在"})

        # 身份证号唯一性
        cursor.execute("SELECT RSID FROM RS_INFO WHERE IDCARD = ?", (idcard,))
        dup = cursor.fetchone()
        if dup:
            cursor.close()
            return JsonResponse(
                {"code": 400, "msg": f"该身份证号已存在（RSID={dup[0]}）"}
            )

        # ① 插入人员，OUTPUT 直接带回 RSID（不依赖 SCOPE_IDENTITY 的作用域）
        cursor.execute(
            "SET NOCOUNT ON; "
            "INSERT INTO RS_INFO (XM, IDCARD, XB) OUTPUT INSERTED.RSID VALUES (?, ?, ?)",
            (xm, idcard, xb),
        )
        rsid = _get_new_rsid(cursor, idcard)

        if rsid is None:
            conn.rollback()
            cursor.close()
            logger.error("新增人员 %s(%s) 未能取回 RSID，已回滚", xm, idcard)
            return JsonResponse(
                {"code": 500, "msg": "新增失败：未能获取人员ID，请重试"}
            )

        # ② 部门关联
        cursor.execute(
            "INSERT INTO USERS_DEPARTMENT (RSID, DEPARTMENTID, DEPARTMENTORDER) VALUES (?, ?, ?)",
            (rsid, bm, 0),
        )

        # ③ 档案描述表（幂等）
        _create_descript_table(cursor, rsid)

        conn.commit()
        cursor.close()
        return JsonResponse({"code": 0, "msg": "新增成功", "rsid": rsid})
    except Exception as e:  # noqa: BLE001
        if conn:
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
        logger.error("新增人员失败: %s", e, exc_info=True)
        return JsonResponse({"code": 500, "msg": f"新增人员失败: {e}"})
    finally:
        if conn:
            conn.close()


@login_required
@admin_required
@csrf_exempt
def person_batch_create_api(request):
    """批量新增人员：逐条容错，单条失败不影响其余"""
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"code": 400, "msg": "参数格式错误"})

    bm = data.get("bm")
    rows = data.get("rows") or []

    if bm is None:
        return JsonResponse({"code": 400, "msg": "缺少所属机构"})
    try:
        bm = int(bm)
    except (TypeError, ValueError):
        return JsonResponse({"code": 400, "msg": "所属机构格式错误"})
    if not isinstance(rows, list) or not rows:
        return JsonResponse({"code": 400, "msg": "没有人员数据"})
    if len(rows) > 2000:
        return JsonResponse({"code": 400, "msg": "单次批量最多 2000 人，请分批导入"})

    # ---------- 解析与校验 ----------
    persons = []
    seen_ids = set()
    errors = []

    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            errors.append(f"第{i + 1}行：数据格式错误")
            continue
        xm = str(row.get("xm", "")).strip()
        idcard = str(row.get("idcard", "")).strip().upper()

        if not xm and not idcard:
            continue  # 空行跳过

        if not xm:
            errors.append(f"第{i + 1}行：姓名不能为空")
            continue

        ok, err = _validate_idcard(idcard)
        if not ok:
            errors.append(f"第{i + 1}行（{xm}）：{err}")
            continue

        if idcard in seen_ids:
            errors.append(f"第{i + 1}行（{xm}）：身份证号在本次批量数据中重复")
            continue

        seen_ids.add(idcard)
        persons.append({"xm": xm, "idcard": idcard, "xb": _gender_from_idcard(idcard)})

    if not persons:
        return JsonResponse(
            {"code": 400, "msg": "没有有效的人员数据", "errors": errors}
        )

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()

        cursor.execute("SELECT COUNT(*) FROM DEPART WHERE BM = ?", (bm,))
        if cursor.fetchone()[0] == 0:
            cursor.close()
            return JsonResponse({"code": 400, "msg": "所属机构不存在"})

        # ---------- 查重：一条 IN 查询搞定，不再逐条 SELECT ----------
        idcards = [p["idcard"] for p in persons]
        existing = set()
        CHUNK = 500
        for s in range(0, len(idcards), CHUNK):
            part = idcards[s : s + CHUNK]
            ph = ",".join("?" * len(part))
            cursor.execute(
                f"SELECT IDCARD FROM RS_INFO WHERE IDCARD IN ({ph})", tuple(part)
            )
            existing.update(r[0] for r in cursor.fetchall())

        todo = []
        for idx, p in enumerate(persons):
            if p["idcard"] in existing:
                errors.append(f"{p['xm']}({p['idcard']})：身份证号已存在，已跳过")
            else:
                todo.append(p)

        if not todo:
            cursor.close()
            return JsonResponse(
                {"code": 400, "msg": "所有人员身份证号均已存在", "errors": errors}
            )

        # ---------- 逐条插入（单条失败只记 error，不中断整批）----------
        success = 0
        for p in todo:
            try:
                cursor.execute(
                    "SET NOCOUNT ON; "
                    "INSERT INTO RS_INFO (XM, IDCARD, XB) OUTPUT INSERTED.RSID VALUES (?, ?, ?)",
                    (p["xm"], p["idcard"], p["xb"]),
                )
                rsid = _get_new_rsid(cursor, p["idcard"])
                if rsid is None:
                    errors.append(f"{p['xm']}({p['idcard']})：未能获取人员ID，已跳过")
                    continue

                cursor.execute(
                    "INSERT INTO USERS_DEPARTMENT (RSID, DEPARTMENTID, DEPARTMENTORDER) VALUES (?, ?, ?)",
                    (rsid, bm, 0),
                )
                _create_descript_table(cursor, rsid)
                success += 1
            except Exception as e:  # noqa: BLE001
                logger.error(
                    "批量新增单条失败 %s(%s): %s",
                    p["xm"],
                    p["idcard"],
                    e,
                    exc_info=True,
                )
                errors.append(f"{p['xm']}({p['idcard']})：{e}")

        conn.commit()
        cursor.close()

        msg = f"成功添加 {success} 人"
        if errors:
            msg += f"，{len(errors)} 条未成功"
        return JsonResponse({"code": 0, "msg": msg, "count": success, "errors": errors})
    except Exception as e:  # noqa: BLE001
        if conn:
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
        logger.error("批量新增人员失败: %s", e, exc_info=True)
        return JsonResponse(
            {"code": 500, "msg": f"批量新增人员失败: {e}", "errors": errors}
        )
    finally:
        if conn:
            conn.close()
