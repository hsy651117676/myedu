"""
档案借阅
this: main/views/business/archive_borrow.py
html: templates/business/archive_borrow.html
mssql: YW_DAJY
route: /business/borrow/, /business/api/borrow/list/, /business/api/borrow/save/,
       /business/api/borrow/persons/, /business/api/borrow/suggest/
permission: @login_required + @archive_perm_required
note: 档案借阅登记。1 次可借阅多人，人员 rsid 存 DHHM（varchar），多个逗号分隔。
"""
# ============================================================================
# 【表结构说明 · YW_DAJY（档案借阅）】
# 业务：1 次可借阅多人。
# 人员 rsid 存 DHHM（varchar(40)），多个 rsid 用逗号分隔（如 "123,456,789"）。
# 无 RSID 列。ID 为记录主键。
# 前端 archive_borrow.html 允许多人（personList 无上限）。
# 不要以为 YW_DAJY 有 RSID 列——它没有，人员信息全在 DHHM。
# ============================================================================

import json
import logging
from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from main.cache import redis_cache as cache
from main.utils import _get_conn
from main.utils.decorators import archive_perm_required

logger = logging.getLogger(__name__)


@login_required
@archive_perm_required
def page(request):
    return render(request, "business/archive_borrow.html")


@login_required
@archive_perm_required
def list_api(request):
    """历史借阅列表"""
    page = int(request.GET.get("page", 1))
    page_size = int(request.GET.get("pageSize", 20))

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()

        where = "WHERE 1=1"
        params = []

        jydw = request.GET.get("jydw", "").strip()
        jyly = request.GET.get("jyly", "").strip()
        jyr = request.GET.get("jyr", "").strip()
        bjyrxm = request.GET.get("bjyrxm", "").strip()

        if jydw:
            where += " AND JYDW LIKE ?"
            params.append(f"%{jydw}%")
        if jyly:
            where += " AND JYLY LIKE ?"
            params.append(f"%{jyly}%")
        if jyr:
            where += " AND JYR LIKE ?"
            params.append(f"%{jyr}%")
        if bjyrxm:
            where += " AND BJYRXM LIKE ?"
            params.append(f"%{bjyrxm}%")

        cursor.execute(f"SELECT COUNT(*) FROM YW_DAJY {where}", params)
        total = cursor.fetchone()[0]

        offset = (page - 1) * page_size
        cursor.execute(
            f"""
            SELECT ID, JYRQ, JYR, JYDW, DHHM, JYLY, JYJBR, PZR,
                   GHRQ, GHJBR, BZ, BJYRXM, XH
            FROM YW_DAJY {where}
            ORDER BY JYRQ DESC, ID DESC
            OFFSET {offset} ROWS FETCH NEXT {page_size} ROWS ONLY
        """,
            params,
        )

        cols = [col[0] for col in cursor.description]
        rows = []
        for r in cursor.fetchall():
            d = dict(zip(cols, r))
            rows.append(
                {
                    "id": d["ID"],
                    "borrowDate": d["JYRQ"],
                    "borrower": d["JYR"],
                    "borrowUnit": d["JYDW"],
                    "personRsids": d["DHHM"],
                    "borrowReason": d["JYLY"],
                    "borrowHandler": d["JYJBR"],
                    "approver": d["PZR"],
                    "returnDate": d["GHRQ"],
                    "returnHandler": d["GHJBR"],
                    "remark": d["BZ"],
                    "personNames": d["BJYRXM"],
                    "personCount": d["XH"],
                }
            )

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
    """新增、修改、删除"""
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
    except:
        return JsonResponse({"code": 400, "msg": "参数格式错误"})

    action = data.get("action", "save")
    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()

        if action == "delete":
            rid = data.get("id")
            if not rid:
                return JsonResponse({"code": 400, "msg": "缺少ID"})
            cursor.execute("DELETE FROM YW_DAJY WHERE ID=?", (int(rid),))
            conn.commit()
            cursor.close()
            return JsonResponse({"code": 0, "msg": "删除成功"})

        # save（新增或修改）
        rid = data.get("id")
        borrowDate = data.get("borrowDate", "")
        borrower = data.get("borrower", "")
        borrowUnit = data.get("borrowUnit", "")
        personRsids = data.get("personRsids", "")
        borrowReason = data.get("borrowReason", "")
        borrowHandler = data.get("borrowHandler", "")
        approver = data.get("approver", "")
        returnDate = data.get("returnDate", "")
        returnHandler = data.get("returnHandler", "")
        remark = data.get("remark", "")
        personNames = data.get("personNames", "")
        personCount = data.get("personCount", 0)

        if rid:
            cursor.execute(
                """
                UPDATE YW_DAJY SET JYRQ=?, JYR=?, JYDW=?, DHHM=?, JYLY=?,
                JYJBR=?, PZR=?, GHRQ=?, GHJBR=?, BZ=?, BJYRXM=?, XH=?
                WHERE ID=?
            """,
                (
                    borrowDate,
                    borrower,
                    borrowUnit,
                    personRsids,
                    borrowReason,
                    borrowHandler,
                    approver,
                    returnDate,
                    returnHandler,
                    remark,
                    personNames,
                    personCount,
                    int(rid),
                ),
            )
        else:
            cursor.execute("SELECT ISNULL(MAX(ID),0)+1 FROM YW_DAJY")
            new_id = cursor.fetchone()[0]
            cursor.execute(
                """
                INSERT INTO YW_DAJY (ID, JYRQ, JYR, JYDW, DHHM, JYLY, JYJBR, PZR,
                GHRQ, GHJBR, BZ, BJYRXM, XH)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    new_id,
                    borrowDate,
                    borrower,
                    borrowUnit,
                    personRsids,
                    borrowReason,
                    borrowHandler,
                    approver,
                    returnDate,
                    returnHandler,
                    remark,
                    personNames,
                    personCount,
                ),
            )

        conn.commit()
        cursor.close()
        return JsonResponse({"code": 0, "msg": "操作成功"})
    except Exception as e:
        if conn:
            conn.rollback()
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
@archive_perm_required
def persons_api(request):
    """获取被借阅人详细信息"""
    rsids = request.GET.get("rsids", "")
    if not rsids:
        return JsonResponse({"code": 0, "data": []})
    ids = [x.strip() for x in rsids.split(",") if x.strip()]
    if not ids:
        return JsonResponse({"code": 0, "data": []})

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        placeholders = ",".join(["?"] * len(ids))
        cursor.execute(
            f"""
            SELECT RSID, XM AS 姓名, XB AS 性别, CSNY AS 出生年月,
                   WORKTIME AS 参加工作时间, MZ AS 民族, RYBH AS 档案编号,
                   ZZMM AS 政治面貌, JOINTIME AS 入党时间,
                   JOBUNIT AS 单位及职务, APPOINTTIME AS 任现职时间,
                   IDCARD AS 身份证号, QUANRIZIXUELI AS 全日制学历,
                   QUANRIZIXUEWEI AS 全日制学位, QUANRIZIYUANXIAO AS 全日制院校,
                   QUANRIZIZHUANYE AS 全日制专业, ZAIZHIXUELI AS 在职学历,
                   ZAIZHIXUEWEI AS 在职学位, ZAIZHIYUANXIAO AS 在职院校,
                   ZAIZHIZHUANYE AS 在职专业
            FROM RS_INFO WHERE RSID IN ({placeholders})
        """,
            ids,
        )
        cols = [col[0] for col in cursor.description]
        rows = [dict(zip(cols, r)) for r in cursor.fetchall()]
        cursor.close()
        return JsonResponse({"code": 0, "data": rows})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
@archive_perm_required
def suggest_api(request):
    """自动补全建议"""
    field = request.GET.get("field", "")
    if field not in ("JYDW", "PZR", "JYLY", "JYJBR"):
        return JsonResponse({"code": 0, "data": []})

    cache_key = f"borrow_suggest:{field}"
    data = cache.get(cache_key)
    if data:
        return JsonResponse({"code": 0, "data": data})

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            f"SELECT DISTINCT {field} FROM YW_DAJY WHERE {field} IS NOT NULL AND {field} != '' ORDER BY {field}"
        )
        data = [r[0] for r in cursor.fetchall()]
        cursor.close()
        cache.set(cache_key, data, 1800)
        return JsonResponse({"code": 0, "data": data})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()
