"""
档案查阅
this: main/views/business/archive_read.py
html: templates/business/archive_read.html
mssql: YW_CYDA
route: /business/look/, /business/api/look/list/, /business/api/look/save/,
       /business/api/look/persons/, /business/api/look/suggest/
permission: @login_required + @archive_perm_required
note: 档案查阅登记。1 次可查阅多人，人员 rsid 存 BCYRRSID（varchar），多个逗号分隔。
"""
# ============================================================================
# 【表结构说明 · YW_CYDA（档案查阅）】
# 业务：1 次可查阅多人。
# RSID（int NOT NULL）为记录 ID，等于 ID（如 ID=699, RSID=699），不是人员 rsid。
# 人员 rsid 存 BCYRRSID（varchar(160)），多个 rsid 用逗号分隔（如 "6307,6395,6416"）。
# 人员姓名存 BCYRXM（varchar），多个姓名逗号分隔，和 BCYRRSID 一一对应。
# persons_api 用前端传的 rsids 参数（来自 BCYRRSID）查 RS_INFO，正确。
# RSID 当前无人查询使用（只在 INSERT/UPDATE 写入），不要误以为 RSID 是人员 rsid。
# 前端 archive_read.html 允许多人，xh（被查阅人数）可手动改，可只录代表性人员。
# 前端字段映射：cyr=CYR(查阅人), cydw=CYDW(查阅单位), pzr=PZR(批准人),
#              cyly=CYLY(查阅理由), jbr=JBR(经办人), zcfw=ZCFW(摘抄范围),
#              zcr=ZCR(摘抄人), lcrq=LCRQ(查阅时间), xh=XH(被查阅人数),
#              bcyrrsid=BCYRRSID(被查阅人rsid), bcyrxm=BCYRXM(被查阅人姓名)。
# ============================================================================

import json
import logging
from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from main.utils import _get_conn
from main.utils.decorators import archive_perm_required
from main.cache import redis_cache as cache

logger = logging.getLogger(__name__)


@login_required
@archive_perm_required
def page(request):
    return render(request, "business/archive_read.html")


@login_required
@archive_perm_required
def list_api(request):
    """历史查阅记录"""
    page = int(request.GET.get("page", 1))
    page_size = int(request.GET.get("pageSize", 20))

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()

        where = "WHERE 1=1"
        params = []

        cydw = request.GET.get("cydw", "").strip()
        cyly = request.GET.get("cyly", "").strip()
        cyr = request.GET.get("cyr", "").strip()
        bcyrxm = request.GET.get("bcyrxm", "").strip()

        if cydw:
            where += " AND CYDW LIKE ?"
            params.append(f"%{cydw}%")
        if cyly:
            where += " AND CYLY LIKE ?"
            params.append(f"%{cyly}%")
        if cyr:
            where += " AND CYR LIKE ?"
            params.append(f"%{cyr}%")
        if bcyrxm:
            where += " AND BCYRXM LIKE ?"
            params.append(f"%{bcyrxm}%")

        cursor.execute(f"SELECT COUNT(*) FROM YW_CYDA {where}", params)
        total = cursor.fetchone()[0]

        offset = (page - 1) * page_size
        cursor.execute(
            f"""
            SELECT ID, XH, BCYRXM, CYLY, LCRQ, CYDW, CYR, PZR,
                   ZCFW, ZCR, JBR, BZ, BCYRRSID
            FROM YW_CYDA {where}
            ORDER BY LCRQ DESC, ID DESC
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
                    "xh": d["XH"],
                    "bcyrxm": d["BCYRXM"],
                    "cyly": d["CYLY"],
                    "lcrq": d["LCRQ"],
                    "cydw": d["CYDW"],
                    "cyr": d["CYR"],
                    "pzr": d["PZR"],
                    "zcfw": d["ZCFW"],
                    "zcr": d["ZCR"],
                    "jbr": d["JBR"],
                    "bz": d["BZ"],
                    "bcyrrsid": d["BCYRRSID"],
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
            cursor.execute("DELETE FROM YW_CYDA WHERE ID=?", (int(rid),))
            conn.commit()
            cursor.close()
            return JsonResponse({"code": 0, "msg": "删除成功"})

        # save
        rid = data.get("id")
        xh = data.get("xh", 0)
        pzr = data.get("pzr", "")
        cydw = data.get("cydw", "")
        cyly = data.get("cyly", "")
        bcyrrsid = data.get("bcyrrsid", "")
        lcrq = data.get("lcrq", "")
        cyr = data.get("cyr", "")
        zcfw = data.get("zcfw", "")
        zcr = data.get("zcr", "")
        jbr = data.get("jbr", "")
        bz = data.get("bz", "")
        bcyrxm = data.get("bcyrxm", "")

        if rid:
            cursor.execute(
                """
                UPDATE YW_CYDA SET XH=?, PZR=?, CYDW=?, CYLY=?, BCYRRSID=?,
                LCRQ=?, CYR=?, ZCFW=?, ZCR=?, JBR=?, BZ=?, BCYRXM=?
                WHERE ID=?
            """,
                (
                    xh,
                    pzr,
                    cydw,
                    cyly,
                    bcyrrsid,
                    lcrq,
                    cyr,
                    zcfw,
                    zcr,
                    jbr,
                    bz,
                    bcyrxm,
                    int(rid),
                ),
            )
        else:
            cursor.execute("SELECT ISNULL(MAX(ID),0)+1 FROM YW_CYDA")
            new_id = cursor.fetchone()[0]
            cursor.execute(
                """
                INSERT INTO YW_CYDA (ID, RSID, XH, PZR, CYDW, CYLY, BCYRRSID,
                LCRQ, CYR, ZCFW, ZCR, JBR, BZ, BCYRXM)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    new_id,
                    new_id,
                    xh,
                    pzr,
                    cydw,
                    cyly,
                    bcyrrsid,
                    lcrq,
                    cyr,
                    zcfw,
                    zcr,
                    jbr,
                    bz,
                    bcyrxm,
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
    """被查阅人详细信息"""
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
    """下拉提示"""
    field = request.GET.get("field", "")
    if field not in ("CYDW", "PZR", "CYLY", "JBR"):
        return JsonResponse({"code": 0, "data": []})

    cache_key = f"look_suggest:{field}"
    data = cache.get(cache_key)
    if data:
        return JsonResponse({"code": 0, "data": data})

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            f"SELECT DISTINCT {field} FROM YW_CYDA WHERE {field} IS NOT NULL AND {field} != '' ORDER BY {field}"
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
