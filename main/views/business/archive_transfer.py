"""
档案转递
this: main/views/business/archive_transfer.py
html: templates/business/archive_transfer.html, templates/business/archive_transfer_print.html
mssql: YW_DAZD
route: /business/transfer/, /business/api/transfer/list/, /business/api/transfer/save/,
       /business/api/transfer/persons/
permission: @login_required + @archive_perm_required
note: 档案转递登记。1 次只能转递 1 人，人员 rsid 存 RSID（int），单个值。
"""
# ============================================================================
# 【表结构说明 · YW_DAZD（档案转递）】
# 业务：1 次只能转递 1 人。
# 人员 rsid 存 RSID（int NOT NULL），单个值（如 18929）。
# ID 为记录主键，RSID 为人员 rsid，两者不同（实测 ID=324, RSID=18929）。
# 前端 archive_transfer.html 限制「转递单只能转递1人」。
# RSID 直接指向 RS_INFO.RSID，正确。
# 前端字段映射：transferUnit=ZWDW(转往单位), transferReason=ZDYY(转递原因),
#              personName=FB(被转递人), receiptPerson=HZR(回执人), personCount=num。
# ============================================================================

import json
import logging
from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from main.utils import _get_conn
from main.utils.decorators import archive_perm_required

logger = logging.getLogger(__name__)


@login_required
@archive_perm_required
def page(request):
    return render(request, "business/archive_transfer.html")


@login_required
@archive_perm_required
def list_api(request):
    page = int(request.GET.get("page", 1))
    page_size = int(request.GET.get("pageSize", 20))

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()

        where = "WHERE 1=1"
        params = []

        zwdw = request.GET.get("zwdw", "").strip()  # 转往单位
        zd_reason = request.GET.get("zdReason", "").strip()  # 转递原因
        wjh = request.GET.get("wjh", "").strip()  # 文件号
        fb = request.GET.get("fb", "").strip()  # 被转递人
        jbr = request.GET.get("jbr", "").strip()  # 经办人

        if zwdw:
            where += " AND ZWDW LIKE ?"
            params.append(f"%{zwdw}%")
        if zd_reason:
            where += " AND ZDYY LIKE ?"
            params.append(f"%{zd_reason}%")
        if wjh:
            where += " AND WJH LIKE ?"
            params.append(f"%{wjh}%")
        if fb:
            where += " AND FB LIKE ?"
            params.append(f"%{fb}%")
        if jbr:
            where += " AND JBR LIKE ?"
            params.append(f"%{jbr}%")

        cursor.execute(f"SELECT COUNT(*) FROM YW_DAZD {where}", params)
        total = cursor.fetchone()[0]

        offset = (page - 1) * page_size
        cursor.execute(
            f"""
            SELECT ID, RSID, ZDSJ, WJH, ZWDW, ZDYY, JBR, ZB, FB, HZR, HZSJ, BZ, num
            FROM YW_DAZD {where}
            ORDER BY ZDSJ DESC, ID DESC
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
                    "personRsid": d["RSID"],
                    "transferDate": d["ZDSJ"],
                    "fileNo": d["WJH"],
                    "transferUnit": d["ZWDW"],
                    "transferReason": d["ZDYY"],
                    "handler": d["JBR"],
                    "original": d["ZB"],
                    "personName": d["FB"],
                    "receiptPerson": d["HZR"],
                    "receiptDate": d["HZSJ"],
                    "remark": d["BZ"],
                    "personCount": d["num"],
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
            cursor.execute("DELETE FROM YW_DAZD WHERE ID=?", (int(rid),))
            conn.commit()
            cursor.close()
            return JsonResponse({"code": 0, "msg": "删除成功"})

        rid = data.get("id")
        personRsid = data.get("personRsid", "")
        transferDate = data.get("transferDate", "")
        fileNo = data.get("fileNo", "")
        transferUnit = data.get("transferUnit", "")
        transferReason = data.get("transferReason", "")
        handler = data.get("handler", "")
        original = data.get("original", "")
        personName = data.get("personName", "")
        receiptPerson = data.get("receiptPerson", "")
        receiptDate = data.get("receiptDate", "")
        remark = data.get("remark", "")
        personCount = data.get("personCount", 0)

        if rid:
            cursor.execute(
                """
                UPDATE YW_DAZD SET RSID=?, ZDSJ=?, WJH=?, ZWDW=?, ZDYY=?,
                JBR=?, ZB=?, FB=?, HZR=?, HZSJ=?, BZ=?, num=?
                WHERE ID=?
            """,
                (
                    personRsid,
                    transferDate,
                    fileNo,
                    transferUnit,
                    transferReason,
                    handler,
                    original,
                    personName,
                    receiptPerson,
                    receiptDate,
                    remark,
                    personCount,
                    int(rid),
                ),
            )
        else:
            cursor.execute("SELECT ISNULL(MAX(ID),0)+1 FROM YW_DAZD")
            new_id = cursor.fetchone()[0]
            cursor.execute(
                """
                INSERT INTO YW_DAZD (ID, RSID, ZDSJ, WJH, ZWDW, ZDYY, JBR, ZB, FB, HZR, HZSJ, BZ, num)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    new_id,
                    personRsid,
                    transferDate,
                    fileNo,
                    transferUnit,
                    transferReason,
                    handler,
                    original,
                    personName,
                    receiptPerson,
                    receiptDate,
                    remark,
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
