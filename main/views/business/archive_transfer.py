"""
档案转递
this: main/views/business/archive_transfer.py
html: templates/business/archive_transfer.html, templates/business/archive_transfer_print.html
mssql: YW_DAZD
route: /business/transfer/, /business/api/transfer/list/, /business/api/transfer/save/,
       /business/api/transfer/persons/
permission: @login_required + @archive_perm_required
note: 档案转递登记。1 次只能转递 1 人，人员 rsid 存 RSID（int），单个值。
      新增转递时同步两件事（编辑不重复做）：
        1. USERS_DEPARTMENT 里把该人的单位改成「档案提走人员」；
        2. RS_INFO.QINGKUANSHUOMI（档案存在问题）追加一句「X年X月X日 档案提走，调往XX（单号）」。
      删除转递不回滚这两处，需要反悔请到人员页面手工改回。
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

# 转递后人员要落到这个单位下（老系统 yw_dazd_EDIT 里写死 63）
TRANSFER_DEPT_BM = 63
TRANSFER_DEPT_NAME = "档案提走人员"

# 下面三个开关照老系统口径，想关哪个改 False
# 老系统是「覆盖」CS，但 CS 本来是记录材料补齐情况的，
# 库里已有 38 人的 CS 写着「推荐表」「对参加工作时间不认可」这类真业务内容，
# 覆盖就把它们冲掉了。所以默认改成「只有空着才写块」，要完全照老系统就设 CS_MODE="overwrite"。
CS_MODE = "if_empty"  # "if_empty" | "overwrite" | "off"
WRITE_RYBH = True  # 覆盖「档案编号 RYBH」为 [年]文号（老系统口径，谨慎）
WRITE_QINGKUAN = True  # 在「档案存在问题 QINGKUANSHUOMI」追加提走时间（本次新增）
# QINGKUANSHUOMI 长度查不到时的兜底
DEFAULT_NOTE_LIMIT = 2000


# YW_DAZD 各字段的字节上限见 save_api，存储过程参数都是 varchar


def _cut_bytes(text, limit):
    """
    按字节截断，避免 SQL Server 报「将截断字符串或二进制数据」。
    varchar 列存中文是按 2 字节算，所以 ZDYY 写 50 只能放 25 个汉字。
    """
    s = "" if text is None else str(text)
    try:
        if len(s.encode("gbk", errors="ignore")) <= limit:
            return s
        out, used = [], 0
        for ch in s:
            n = len(ch.encode("gbk", errors="ignore")) or 1
            if used + n > limit:
                break
            out.append(ch)
            used += n
        return "".join(out)
    except Exception:
        return s[:limit]


def _dept_exists(cursor, bm):
    cursor.execute("SELECT BMMC FROM DEPART WHERE BM = ?", (bm,))
    row = cursor.fetchone()
    return row[0] if row else None


def _apply_transfer_side_effects(cursor, rsid, zdsj, zwdw, zdyy, wjh):
    """
    照搬老系统 yw_dazd_EDIT 的保存后动作，再加一条本次新增的问题说明。

    老系统原文（每次 save 都执行，不是只在新增时）：
        update RS_INFO set cs = '{' + @ZDSJ + '调' + @ZDYY + ';档案传递至' + @ZWDW +
               ';盘教档传递[' + LEFT(@ZDSJ,4) + ']第' + @WJH + '号}',
               RYBH = '[' + LEFT(@ZDSJ,4) + ']' + @WJH
        where RSID = @rsid
        update USERS_DEPARTMENT set DEPARTMENTID = 63 where RSID = @rsid

    返回 (ok, msg)。
    """
    zdsj = "" if zdsj is None else str(zdsj).strip()
    zdyy = "" if zdyy is None else str(zdyy).strip()
    zwdw = "" if zwdw is None else str(zwdw).strip()
    wjh = "" if wjh is None else str(wjh).strip()
    year = zdsj[:4]

    done = []

    # ---- 先确认目标单位存在，避免写了一半才发现单位没了 ----
    dept_name = _dept_exists(cursor, TRANSFER_DEPT_BM)
    if dept_name is None:
        return (
            False,
            "DEPART 里没有编号 %s 的单位（老系统写死的就是这个号），单位没改"
            % (TRANSFER_DEPT_BM,),
        )

    # ---- 材料补齐情况 / 档案编号 ----
    cs = "{%s调%s;档案传递至%s;盘教档传递[%s]第%s号}" % (zdsj, zdyy, zwdw, year, wjh)
    write_cs = CS_MODE == "overwrite"
    if CS_MODE == "if_empty":
        cursor.execute("SELECT CS FROM RS_INFO WHERE RSID = ?", (rsid,))
        _r = cursor.fetchone()
        write_cs = _r is not None and not (_r[0] or "").strip()

    # 文件号为空就别写 CS，否则块里会出现「盘教档传递[2026]第号」
    if not wjh:
        write_cs = False

    sets, params = [], []
    if write_cs:
        sets.append("CS = ?")
        params.append(cs)
    if WRITE_RYBH and wjh:  # 文件号为空就别动编号，否则会写成「[2026]」
        sets.append("RYBH = ?")
        params.append("[%s]%s" % (year, wjh))
    if sets:
        params.append(rsid)
        cursor.execute(
            "UPDATE RS_INFO SET %s WHERE RSID = ?" % ", ".join(sets), tuple(params)
        )
        if cursor.rowcount:
            if write_cs:
                done.append("材料补齐情况")
            if WRITE_RYBH and wjh:
                done.append("档案编号")

    # ---- 档案存在问题：追加提走时间 ----（原来没有就跳过）
    if WRITE_QINGKUAN:
        if _append_transfer_note(cursor, rsid, zdsj, zdyy or zwdw, wjh):
            done.append("档案存在问题")

    # ---- 单位改成档案提走人员 ----
    cursor.execute(
        "UPDATE USERS_DEPARTMENT SET DEPARTMENTID = ? WHERE RSID = ?",
        (TRANSFER_DEPT_BM, rsid),
    )
    if cursor.rowcount == 0:
        cursor.execute(
            "INSERT INTO USERS_DEPARTMENT (RSID, DEPARTMENTID) VALUES (?, ?)",
            (rsid, TRANSFER_DEPT_BM),
        )
        done.append("单位→%s(新建关联)" % dept_name)
    else:
        done.append("单位→%s" % dept_name)

    return True, "已同步：" + "、".join(done)


def _fmt_date(value):
    """
    转递时间在库里有两种写法：老系统存 yyyyMMdd（20261222），Django 页面存 yyyy-MM-dd。
    统一成 2026年12月22日 再写进问题说明。
    """
    if not value:
        return ""
    if hasattr(value, "strftime"):
        return "%d年%d月%d日" % (value.year, value.month, value.day)
    raw = str(value).strip().replace("/", "-").replace(".", "-")
    parts = [x for x in raw.split("-") if x.strip()]
    if len(parts) == 3 and all(x.strip().isdigit() for x in parts):
        try:
            return "%d年%d月%d日" % (int(parts[0]), int(parts[1]), int(parts[2]))
        except ValueError:
            pass
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) >= 8:
        y, m, d = digits[0:4], digits[4:6], digits[6:8]
        try:
            return "%d年%d月%d日" % (int(y), int(m), int(d))
        except ValueError:
            pass
    return raw


def _note_limit(cursor):
    """QINGKUANSHUOMI 的字符上限，避免追加后超长整条写入失败。"""
    try:
        cursor.execute(
            "SELECT CHARACTER_MAXIMUM_LENGTH FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_NAME = 'RS_INFO' AND COLUMN_NAME = 'QINGKUANSHUOMI'"
        )
        row = cursor.fetchone()
        if row and row[0]:
            return int(row[0])
    except Exception:
        pass
    return DEFAULT_NOTE_LIMIT


def _append_transfer_note(cursor, rsid, when, unit, fileno):
    """
    在「档案存在问题」后面追加一句提走记录，保留原有内容。
    已有一模一样的句子就不再加，避免重复点保存时越写越长。
    """
    cursor.execute("SELECT QINGKUANSHUOMI FROM RS_INFO WHERE RSID = ?", (rsid,))
    row = cursor.fetchone()
    if row is None:
        return False

    old = (row[0] or "").strip()
    words = []
    when = _fmt_date(when)
    if when:
        words.append(str(when))
    words.append("档案提走")
    note = " ".join(words)
    if unit:
        note += "，调往" + str(unit)
    if fileno:
        note += "（" + str(fileno) + "）"

    if note in old:
        return False

    limit = _note_limit(cursor)
    new = (old + "；" + note) if old else note
    if len(new) > limit:
        # 超长就砍掉老内容的头部，保住最新的这句
        new = new[-limit:]
    cursor.execute("UPDATE RS_INFO SET QINGKUANSHUOMI = ? WHERE RSID = ?", (new, rsid))
    return True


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
            return JsonResponse(
                {
                    "code": 0,
                    "msg": "删除成功。人员的单位和档案存在问题不会自动改回，需要的话请到人员页面手工修改。",
                }
            )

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

        # 老库这些列都是 varchar，超长会直接抛 8152 错误，先按字节截断
        transferDate = _cut_bytes(transferDate, 40)  # ZDSJ
        fileNo = _cut_bytes(fileNo, 40)  # WJH
        transferUnit = _cut_bytes(transferUnit, 130)  # ZWDW
        transferReason = _cut_bytes(transferReason, 50)  # ZDYY
        handler = _cut_bytes(handler, 160)  # JBR
        original = _cut_bytes(original, 50)  # ZB
        personName = _cut_bytes(personName, 40)  # FB
        receiptPerson = _cut_bytes(receiptPerson, 180)  # HZR
        receiptDate = _cut_bytes(receiptDate, 80)  # HZSJ
        remark = _cut_bytes(remark, 40)  # BZ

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

        # ---- 保存后同步人员：单位、材料补齐情况、档案编号、档案存在问题 ----
        side_msg = ""
        side_ok = True
        try:
            rsid_int = int(personRsid) if personRsid not in (None, "") else None
        except (TypeError, ValueError):
            rsid_int = None

        if rsid_int is not None:
            side_ok, side_msg = _apply_transfer_side_effects(
                cursor,
                rsid_int,
                transferDate,
                transferUnit,
                transferReason,
                fileNo,
            )

        conn.commit()
        cursor.close()

        msg = "操作成功"
        if side_msg:
            msg += "；" + side_msg
        if not side_ok:
            msg = "转递已登记，但" + side_msg
        return JsonResponse({"code": 0, "msg": msg, "synced": side_ok})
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
