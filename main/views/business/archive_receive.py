"""
档案接收
this: main/views/business/archive_receive.py
html: templates/business/archive_receive.html
mssql: YW_JSDA
route: /business/receive/, /business/api/receive/list/, /business/api/receive/save/,
       /business/api/receive/persons/
permission: @login_required + @archive_perm_required
note: 档案接收登记。前端允许多人，但表结构只有 RSID（int）单值，实际全是 1 人接收。
"""
# ============================================================================
# 【表结构说明 · YW_JSDA（档案接收）】
# 业务：前端允许 1 次接收多人，但表结构只有 RSID（int NOT NULL）单值。
# 人员 rsid 存 RSID（int NOT NULL），只能存主被接收人 1 个。
# 多人接收时，其他人员的 rsid 会丢失（只有 TXM varchar(100) 存姓名，num 存人数）。
# 实测：num > 1 的记录为 0，实际全是 1 人接收，RSID 单个够用。
# 如果将来出现多人接收（num > 1），需加 BCYRRSID varchar 列存多个 rsid，
# 否则其他人员的 rsid 会丢失。
# 前端 archive_receive.html 允许多人（personList 无上限），保存时 personRsid 只传第一个。
# 前端字段映射：receiveDate=SJSJ(接收时间), documentNo=SJWH(收件文号),
#              receiver=JSR(接收人), fromUnit=LJBM(来件部门), archiveNo=DABH(档案编号),
#              original=ZB(正本), copy=FB(副本), sender=SHR(送交人),
#              senderDate=SHRQ(送交日期), returnDate=HZRQ(回执日期),
#              storageDate=RKRQ(入库日期), storageApprover=RKSPR(入库审批人),
#              personName=TXM(被接收人), archiveType=AJZL(案卷种类), personCount=num。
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
    return render(request, "business/archive_receive.html")


@login_required
@archive_perm_required
def list_api(request):
    """历史接收记录"""
    page = int(request.GET.get("page", 1))
    page_size = int(request.GET.get("pageSize", 20))

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()

        where = "WHERE 1=1"
        params = []

        document_no = request.GET.get("documentNo", "").strip()  # 收件文号
        from_unit = request.GET.get("fromUnit", "").strip()  # 来件部门
        receiver = request.GET.get("receiver", "").strip()  # 接收人
        person_name = request.GET.get("personName", "").strip()  # 被接收人
        sender = request.GET.get("sender", "").strip()  # 送交人
        archive_no = request.GET.get("archiveNo", "").strip()  # 档案编号

        if document_no:
            where += " AND SJWH LIKE ?"
            params.append(f"%{document_no}%")
        if from_unit:
            where += " AND LJBM LIKE ?"
            params.append(f"%{from_unit}%")
        if receiver:
            where += " AND JSR LIKE ?"
            params.append(f"%{receiver}%")
        if person_name:
            where += " AND TXM LIKE ?"
            params.append(f"%{person_name}%")
        if sender:
            where += " AND SHR LIKE ?"
            params.append(f"%{sender}%")
        if archive_no:
            where += " AND DABH LIKE ?"
            params.append(f"%{archive_no}%")

        cursor.execute(f"SELECT COUNT(*) FROM YW_JSDA {where}", params)
        total = cursor.fetchone()[0]

        offset = (page - 1) * page_size
        cursor.execute(
            f"""
            SELECT ID, RSID, SJSJ, SJWH, JSR, LJBM, DABH, ZB, FB, GH, CH, XH,
                   SHR, SHRQ, HZRQ, RKRQ, RKSPR, TXM, AJZL, BZ, num
            FROM YW_JSDA {where}
            ORDER BY SJSJ DESC, ID DESC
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
                    "receiveDate": d["SJSJ"],
                    "documentNo": d["SJWH"],
                    "receiver": d["JSR"],
                    "fromUnit": d["LJBM"],
                    "archiveNo": d["DABH"],
                    "original": d["ZB"],
                    "copy": d["FB"],
                    "cabinetNo": d["GH"],
                    "layerNo": d["CH"],
                    "sequenceNo": d["XH"],
                    "sender": d["SHR"],
                    "senderDate": d["SHRQ"],
                    "returnDate": d["HZRQ"],
                    "storageDate": d["RKRQ"],
                    "storageApprover": d["RKSPR"],
                    "personName": d["TXM"],
                    "archiveType": d["AJZL"],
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
            cursor.execute("DELETE FROM YW_JSDA WHERE ID=?", (int(rid),))
            conn.commit()
            cursor.close()
            return JsonResponse({"code": 0, "msg": "删除成功"})

        # save
        rid = data.get("id")
        personRsid = data.get("personRsid", "")
        receiveDate = data.get("receiveDate", "")
        documentNo = data.get("documentNo", "")
        receiver = data.get("receiver", "")
        fromUnit = data.get("fromUnit", "")
        archiveNo = data.get("archiveNo", "")
        original = data.get("original", "")
        copy_ = data.get("copy", "")
        cabinetNo = data.get("cabinetNo", "")
        layerNo = data.get("layerNo", "")
        sequenceNo = data.get("sequenceNo", "")
        sender = data.get("sender", "")
        senderDate = data.get("senderDate", "")
        returnDate = data.get("returnDate", "")
        storageDate = data.get("storageDate", "")
        storageApprover = data.get("storageApprover", "")
        personName = data.get("personName", "")
        archiveType = data.get("archiveType", "")
        remark = data.get("remark", "")
        personCount = data.get("personCount", 0)

        if rid:
            cursor.execute(
                """
                UPDATE YW_JSDA SET RSID=?, SJSJ=?, SJWH=?, JSR=?, LJBM=?, DABH=?,
                ZB=?, FB=?, GH=?, CH=?, XH=?, SHR=?, SHRQ=?, HZRQ=?, RKRQ=?,
                RKSPR=?, TXM=?, AJZL=?, BZ=?, num=? WHERE ID=?
            """,
                (
                    personRsid,
                    receiveDate,
                    documentNo,
                    receiver,
                    fromUnit,
                    archiveNo,
                    original,
                    copy_,
                    cabinetNo,
                    layerNo,
                    sequenceNo,
                    sender,
                    senderDate,
                    returnDate,
                    storageDate,
                    storageApprover,
                    personName,
                    archiveType,
                    remark,
                    personCount,
                    int(rid),
                ),
            )
        else:
            cursor.execute("SELECT ISNULL(MAX(ID),0)+1 FROM YW_JSDA")
            new_id = cursor.fetchone()[0]
            cursor.execute(
                """
                INSERT INTO YW_JSDA (ID, RSID, SJSJ, SJWH, JSR, LJBM, DABH, ZB, FB, GH, CH, XH,
                SHR, SHRQ, HZRQ, RKRQ, RKSPR, TXM, AJZL, BZ, num)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    new_id,
                    personRsid,
                    receiveDate,
                    documentNo,
                    receiver,
                    fromUnit,
                    archiveNo,
                    original,
                    copy_,
                    cabinetNo,
                    layerNo,
                    sequenceNo,
                    sender,
                    senderDate,
                    returnDate,
                    storageDate,
                    storageApprover,
                    personName,
                    archiveType,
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
    """被接收人详细信息"""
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
