"""
党组会认定模块
this:myedu/main/views/archives/meeting.py
html:templates/archives/person_meeting.html, templates/archives/person_meeting_form.html
mssql:z_meeting, z_meeting_batch, RS_INFO, YW_ZXSHDJ, USERS_DEPARTMENT
route:archives/person-meeting/, archives/person-meeting-form/, archives/api/meeting-*
note:
========== 业务逻辑与权限控制说明 ==========
1. 【查】全库放行：普通用户可查看所有人员的数据（列表、详情、打开申请单均不拦截）。
2. 【写】严格受限：
   - 普通用户仅能操作【本单位】人员的数据（由 _rsid_in_perm 校验）。
   - 普通用户仅能操作【未分配届次且未作废】的数据（batch_id 为空且 is_deleted=0）。
   - 已上会记录普通用户不可修改，只能由管理员软删除后重新申请。
3. 【新增】rsid 必须在 RS_INFO 存在，且本单位，且无待分配有效行。
4. 【一人多行】z_meeting 主键为 id，rsid 可多行；软删除 is_deleted=1。
5. 【列表】全部行都显示（含已作废），前端按 is_deleted 标记状态。
6. 【无记录】新人员 z_meeting 无记录时，meeting_detail 从 RS_INFO 补基本信息。
7. 【非本单位】meeting_detail 返回 perm_msg，前端明确提示"非本单位，无权上会"。
8. 【申请类型】apply_type：新上会 / 外单位已上会。
==========================================
★ 连接管理：连接由 db_utils 线程本地缓存统一管理，业务层不手动 conn.close()。
  只关闭 cursor；如需强制释放连接，调用 db_utils.close_conn()。
"""

import hashlib
import json
import logging

from django.contrib.auth.decorators import login_required
from main.cache import redis_cache as cache
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt

from main.utils import _get_conn
from main.utils.decorators import archive_perm_required, _is_admin, _rsid_in_perm

logger = logging.getLogger(__name__)

FIELDS = [
    "school_name",
    "identification_type",
    "birth_summary",
    "birth_material_name",
    "birth_material_time",
    "birth_material_date",
    "birth_alteration",
    "birth_decision_date",
    "work_summary",
    "work_material_name",
    "work_material_time",
    "work_material_date",
    "work_alteration",
    "work_decision_date",
    "party_join_time",
    "party_material_date",
    "party_decision_date",
    "meeting_type",
    "remark",
    "apply_type",
]


def _extract_values(conn, rsid):
    """从 RS_INFO / YW_ZXSHDJ 提取，返回 dict（键为 z_meeting 业务字段名）"""
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT
            r.JOBUNIT AS school_name,
            z.cssj AS birth_summary,
            r.CSNY AS birth_material_time,
            z.cssj2C AS birth_material_name,
            z.cssj2D AS birth_material_date,
            r.CSNY AS birth_decision_date,
            z.cjgz AS work_summary,
            r.WORKTIME AS work_material_time,
            z.cjgz3C AS work_material_name,
            z.cjgz3D AS work_material_date,
            r.WORKTIME AS work_decision_date,
            r.JOINTIME AS party_join_time,
            z.rdsj6D AS party_material_date,
            r.JOINTIME AS party_decision_date
        FROM RS_INFO r
        LEFT JOIN YW_ZXSHDJ z ON r.RSID = z.RSID
        WHERE r.RSID = ?
        """,
        (int(rsid),),
    )
    cols = [c[0] for c in cursor.description]
    row = cursor.fetchone()
    cursor.close()
    return dict(zip(cols, row)) if row else {}


def check_meeting_write_perm(request, rsid, record_id=None):
    """
    党组会专属写权限校验（仅在写操作前调用）
    返回: (bool 是否允许, str 错误信息)
    record_id: 可选。传入则按记录 id 判定该行是否已备案；不传则按 rsid 取当前有效行。
    """
    try:
        if not rsid or str(rsid).lower() in ("null", "undefined", "none"):
            return False, "参数无效"
        try:
            rsid = int(rsid)
        except (ValueError, TypeError):
            return False, "参数无效"

        if record_id and str(record_id).lower() in ("null", "undefined", "none", ""):
            record_id = None

        archive_user = request.session.get("archive_user", {}) or {}

        if _is_admin(request):
            return True, ""

        try:
            is_own = _rsid_in_perm(rsid, archive_user)
        except Exception as e:
            logger.warning(f"公共权限校验异常 rsid={rsid}: {e}")
            is_own = False
        if not is_own:
            return False, "无权操作该人员数据（非本单位）"

        try:
            conn = _get_conn()
            cursor = conn.cursor()
            if record_id:
                cursor.execute(
                    "SELECT batch_id, is_deleted FROM z_meeting WHERE id = ?",
                    (int(record_id),),
                )
                row = cursor.fetchone()
                cursor.close()
                if not row:
                    return False, "记录不存在"
                if row[1]:
                    return False, "该记录已作废"
                if row[0] is not None and str(row[0]).strip() not in ("", "0"):
                    return False, "该记录已分配届次或已备案，不可修改或删除"
                return True, ""
            else:
                cursor.execute(
                    """
                    SELECT TOP 1 batch_id FROM z_meeting
                    WHERE rsid = ? AND is_deleted = 0
                    ORDER BY CASE WHEN batch_id IS NULL THEN 0 ELSE 1 END, batch_id DESC, id DESC
                    """,
                    (rsid,),
                )
                row = cursor.fetchone()
                cursor.close()
                if row and row[0] is not None and str(row[0]).strip() not in ("", "0"):
                    return False, "该记录已分配届次或已备案，不可修改或删除"
                return True, ""
        except Exception as e:
            logger.error(f"查询备案状态失败 rsid={rsid} record_id={record_id}: {e}")
            return False, "校验备案状态失败"
    except Exception as e:
        logger.error(f"check_meeting_write_perm 发生未知异常: {e}")
        return False, "校验权限发生系统异常"


@login_required
@archive_perm_required
def person_meeting_view(request):
    return render(request, "archives/person_meeting.html")


@login_required
def person_meeting_form_view(request):
    return render(request, "archives/person_meeting_form.html")


@login_required
@archive_perm_required
def batch_list_api(request):
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT batch_id, batch_name, batch_date, leader, editable FROM z_meeting_batch ORDER BY batch_date DESC"
        )
        data = [
            {
                "batch_id": r[0],
                "batch_name": r[1],
                "batch_date": r[2],
                "leader": r[3],
                "editable": r[4],
            }
            for r in cursor.fetchall()
        ]
        cursor.close()
        return JsonResponse({"code": 0, "data": data})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
@archive_perm_required
def meeting_list_api(request):
    """列表接口：全部行都显示（含已作废），返回 id/is_deleted"""
    batch_id = request.GET.get("batch_id", "")
    name = request.GET.get("name", "")
    try:
        page = int(request.GET.get("page", 1))
    except (ValueError, TypeError):
        page = 1
    try:
        page_size = int(request.GET.get("pageSize", 30))
    except (ValueError, TypeError):
        page_size = 30
    page_size = min(max(page_size, 1), 1000)

    cache_key = (
        f"meeting:list:{request.user.id}:"
        f"{hashlib.md5(f'{batch_id}{name}{page}{page_size}'.encode()).hexdigest()}"
    )
    try:
        cached = cache.get(cache_key)
    except Exception:
        cached = None
    if cached is not None:
        return JsonResponse(
            {"code": 0, "data": cached.get("data", []), "total": cached.get("total", 0)}
        )

    rows = []
    total = 0
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        where = "WHERE 1=1"
        params = []

        if batch_id == "null":
            where += " AND z.batch_id IS NULL"
        elif batch_id:
            where += " AND z.batch_id = ?"
            params.append(int(batch_id))
        if name:
            where += " AND z.rsid IN (SELECT RSID FROM RS_INFO WHERE XM LIKE ?)"
            params.append(f"%{name}%")

        cursor.execute(f"SELECT COUNT(*) FROM z_meeting z {where}", params)
        row = cursor.fetchone()
        total = row[0] if row else 0

        offset = (page - 1) * page_size
        sql = f"""
            SELECT z.*,
                   (SELECT XM FROM RS_INFO WHERE RSID = z.rsid) AS XM,
                   (SELECT batch_name FROM z_meeting_batch WHERE batch_id = z.batch_id) AS batch_name,
                   (SELECT editable FROM z_meeting_batch WHERE batch_id = z.batch_id) AS editable
            FROM z_meeting z
            {where}
            ORDER BY z.rsid, z.batch_id DESC, z.id DESC
            OFFSET {offset} ROWS FETCH NEXT {page_size} ROWS ONLY
        """
        cursor.execute(sql, params)
        cols = [c[0] for c in cursor.description]
        for r in cursor.fetchall():
            row_dict = {}
            for i, val in enumerate(r):
                if isinstance(val, (bytes, bytearray)):
                    row_dict[cols[i]] = val.decode("utf-8", errors="ignore")
                elif hasattr(val, "isoformat"):
                    row_dict[cols[i]] = val.isoformat()
                elif type(val).__name__ == "Decimal":
                    row_dict[cols[i]] = float(val)
                else:
                    row_dict[cols[i]] = val
            rows.append(row_dict)
        cursor.close()
    except Exception as e:
        logger.error(f"SQL执行崩溃: {e}")
        return JsonResponse({"code": 400, "msg": f"数据库查询失败: {str(e)}"})

    archive_user = request.session.get("archive_user", {}) or {}
    try:
        is_admin = _is_admin(request)
    except Exception:
        is_admin = False

    for r in rows:
        try:
            rsid_val = r.get("rsid")
            if not rsid_val:
                r["can_edit"] = False
                r["is_own_depart"] = False
                continue
            if is_admin:
                is_own = True
            else:
                try:
                    is_own = _rsid_in_perm(int(rsid_val), archive_user)
                except Exception:
                    is_own = False
            r["is_own_depart"] = is_own
            is_uncertified = r.get("batch_id") in (None, "", 0, "0")
            r["can_edit"] = bool(is_own and is_uncertified and not r.get("is_deleted"))
        except Exception:
            r["is_own_depart"] = False
            r["can_edit"] = False

    result = {"data": rows, "total": total}
    try:
        cache.set(cache_key, result, 1800)
    except Exception:
        pass
    return JsonResponse({"code": 0, "data": rows, "total": total})


@login_required
def meeting_detail_api(request):
    """详情：支持 id；无 id 按 rsid 取待分配有效行 → 最近有效行 → 都没有时返回 RS_INFO 基本信息（新人员）"""
    rsid = request.GET.get("rsid", "")
    record_id = request.GET.get("id", "")
    if not rsid or str(rsid).lower() in ("null", "undefined", "none"):
        return JsonResponse({"code": 400, "msg": "缺少有效参数"})
    try:
        rsid_int = int(rsid)
    except (ValueError, TypeError):
        return JsonResponse({"code": 400, "msg": "无效的人员ID"})

    cursor = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        base_sql = """
            SELECT
                z.id AS ID, z.RSID AS RSID,
                z.SCHOOL_NAME AS SCHOOL_NAME, z.IDENTIFICATION_TYPE AS IDENTIFICATION_TYPE,
                z.BIRTH_SUMMARY AS BIRTH_SUMMARY, z.BIRTH_MATERIAL_NAME AS BIRTH_MATERIAL_NAME,
                z.BIRTH_MATERIAL_TIME AS BIRTH_MATERIAL_TIME, z.BIRTH_MATERIAL_DATE AS BIRTH_MATERIAL_DATE,
                z.BIRTH_ALTERATION AS BIRTH_ALTERATION, z.BIRTH_DECISION_DATE AS BIRTH_DECISION_DATE,
                z.WORK_SUMMARY AS WORK_SUMMARY, z.WORK_MATERIAL_NAME AS WORK_MATERIAL_NAME,
                z.WORK_MATERIAL_TIME AS WORK_MATERIAL_TIME, z.WORK_MATERIAL_DATE AS WORK_MATERIAL_DATE,
                z.WORK_ALTERATION AS WORK_ALTERATION, z.WORK_DECISION_DATE AS WORK_DECISION_DATE,
                z.PARTY_JOIN_TIME AS PARTY_JOIN_TIME, z.PARTY_MATERIAL_DATE AS PARTY_MATERIAL_DATE,
                z.PARTY_DECISION_DATE AS PARTY_DECISION_DATE, z.MEETING_TYPE AS MEETING_TYPE,
                z.REMARK AS REMARK, z.BATCH_ID AS BATCH_ID, z.IS_DELETED AS IS_DELETED,
                z.APPLY_TYPE AS APPLY_TYPE,
                r.XM AS XM, b.BATCH_NAME AS BATCH_NAME, b.EDITABLE AS EDITABLE,
                b.BATCH_DATE AS BATCH_DATE, b.LEADER AS LEADER,
                b.APPLICANT AS APPLICANT, b.BATCH_STATUS AS BATCH_STATUS
            FROM z_meeting z
            LEFT JOIN z_meeting_batch b ON z.BATCH_ID = b.BATCH_ID
            LEFT JOIN RS_INFO r ON z.RSID = r.RSID
        """
        if record_id and str(record_id).lower() not in (
            "null",
            "undefined",
            "none",
            "",
        ):
            cursor.execute(base_sql + " WHERE z.id = ?", (int(record_id),))
        else:
            cursor.execute(
                base_sql
                + """
                WHERE z.rsid = ? AND z.is_deleted = 0
                ORDER BY CASE WHEN z.batch_id IS NULL THEN 0 ELSE 1 END,
                         z.batch_id DESC, z.id DESC
                """,
                (rsid_int,),
            )
        cols = [c[0] for c in cursor.description]
        row = cursor.fetchone()
        data = {}
        if row:
            for i, col_name in enumerate(cols):
                val = row[i]
                if isinstance(val, (bytes, bytearray)):
                    val = val.decode("utf-8", errors="ignore")
                elif hasattr(val, "isoformat"):
                    val = val.isoformat()
                elif type(val).__name__ == "Decimal":
                    val = float(val)
                data[col_name.lower()] = val
                if col_name.upper() == "XM":
                    data["XM"] = val
        else:
            cursor.execute(
                "SELECT XM, XB, CSNY, WORKTIME, RYBH, JOBUNIT FROM RS_INFO WHERE RSID = ?",
                (rsid_int,),
            )
            rrow = cursor.fetchone()
            if rrow:
                data = {
                    "XM": rrow[0],
                    "xm": rrow[0],
                    "XB": rrow[1],
                    "xb": rrow[1],
                    "CSNY": rrow[2],
                    "csny": rrow[2],
                    "WORKTIME": rrow[3],
                    "worktime": rrow[3],
                    "RYBH": rrow[4],
                    "rybh": rrow[4],
                    "JOBUNIT": rrow[5],
                    "jobunit": rrow[5],
                    "school_name": rrow[5] or "",
                }
        cursor.close()
        cursor = None

        try:
            allowed, perm_msg = check_meeting_write_perm(
                request, rsid_int, record_id=data.get("id")
            )
            data["can_edit"] = bool(allowed and not data.get("is_deleted"))
            data["perm_msg"] = perm_msg
        except Exception as e:
            logger.error(f"详情页计算 can_edit 异常: {e}")
            data["can_edit"] = False
            data["perm_msg"] = ""
        return JsonResponse({"code": 0, "data": data})
    except Exception as e:
        logger.error(f"meeting_detail_api 异常: {e}")
        import traceback

        traceback.print_exc()
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if cursor is not None:
            try:
                cursor.close()
            except Exception:
                pass


@login_required
@archive_perm_required
@csrf_exempt
def meeting_save_api(request):
    """保存：无 id → INSERT（RS_INFO 存在 + 本单位 + 无待分配）；有 id → UPDATE（待分配且本单位）"""
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"code": 400})
    rsid = data.get("rsid")
    record_id = data.get("id")
    if not rsid or str(rsid).lower() in ("null", "undefined", "none"):
        return JsonResponse({"code": 400, "msg": "无效的人员ID"})
    try:
        rsid = int(rsid)
    except (ValueError, TypeError):
        return JsonResponse({"code": 400, "msg": "无效的人员ID"})

    allowed, msg = check_meeting_write_perm(request, rsid, record_id=record_id)
    if not allowed:
        return JsonResponse({"code": 403, "msg": msg})

    try:
        conn = _get_conn()
        cursor = conn.cursor()
        values = [data.get(f, "") for f in FIELDS]

        if record_id:
            set_clause = ",".join([f"{f}=?" for f in FIELDS])
            cursor.execute(
                f"UPDATE z_meeting SET {set_clause} "
                f"WHERE id=? AND is_deleted=0 AND batch_id IS NULL",
                values + [int(record_id)],
            )
            if cursor.rowcount == 0:
                conn.rollback()
                cursor.close()
                return JsonResponse(
                    {"code": 403, "msg": "该记录已上会或已作废，不可修改"}
                )
        else:
            cursor.execute("SELECT 1 FROM RS_INFO WHERE RSID=?", (rsid,))
            if not cursor.fetchone():
                conn.rollback()
                cursor.close()
                return JsonResponse(
                    {"code": 403, "msg": "该人员在人员库中不存在，不能新增"}
                )
            cursor.execute(
                "SELECT id FROM z_meeting WHERE rsid=? AND is_deleted=0 AND batch_id IS NULL",
                (rsid,),
            )
            existing = cursor.fetchone()
            if existing:
                conn.rollback()
                cursor.close()
                return JsonResponse(
                    {
                        "code": 409,
                        "msg": f"该人员已有待上会记录（id={existing[0]}），请编辑该记录",
                    }
                )
            placeholders = ",".join(["?"] * len(FIELDS))
            cursor.execute(
                f"INSERT INTO z_meeting (rsid,{','.join(FIELDS)}) OUTPUT INSERTED.id VALUES (?,{placeholders})",
                [rsid] + values,
            )
            data["id"] = cursor.fetchone()[0]

        conn.commit()
        cursor.close()
        cache.delete_pattern("meeting:list:*")
        cache.delete_pattern("meeting_admin:list:*")
        return JsonResponse({"code": 0, "msg": "保存成功", "id": data.get("id")})
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
@archive_perm_required
def meeting_extract_api(request):
    """提取：读取 RS_INFO/YW_ZXSHDJ，合并有效行，按清洗逻辑推断 meeting_type（覆盖），返回"""
    rsid = request.GET.get("rsid", "")
    if not rsid or str(rsid).lower() in ("null", "undefined", "none"):
        return JsonResponse({"code": 400})
    try:
        rsid = int(rsid)
    except (ValueError, TypeError):
        return JsonResponse({"code": 400})

    try:
        conn = _get_conn()
        cursor = conn.cursor()
        extracted = _extract_values(conn, rsid)

        cursor.execute(
            """
            SELECT TOP 1 z.*, b.batch_date
            FROM z_meeting z
            LEFT JOIN z_meeting_batch b ON b.batch_id = z.batch_id
            WHERE z.rsid = ? AND z.is_deleted = 0
            ORDER BY CASE WHEN z.batch_id IS NULL THEN 0 ELSE 1 END, z.batch_id DESC, z.id DESC
            """,
            (rsid,),
        )
        existing_cols = [c[0] for c in cursor.description]
        existing_row = cursor.fetchone()
        existing = dict(zip(existing_cols, existing_row)) if existing_row else {}
        cursor.close()

        for key in extracted:
            val = extracted[key]
            if val and isinstance(val, str) and len(str(val).strip()) > 2:
                existing[key] = val

        def _multi(v):
            return bool(v) and ("、" in str(v) or "," in str(v))

        def _has_alter(v):
            return bool(v) and str(v).strip() not in ("", "无", "否")

        birth_summary = existing.get("birth_summary", "") or ""
        work_summary = existing.get("work_summary", "") or ""
        birth_alteration = existing.get("birth_alteration", "") or ""
        work_decision_date = str(existing.get("work_decision_date", "") or "").strip()
        batch_date = str(existing.get("batch_date", "") or "").strip()

        if _has_alter(birth_alteration):
            inferred_type = "综合研判"
        else:
            bm = _multi(birth_summary)
            wm = _multi(work_summary)
            if bm and wm:
                inferred_type = "两龄不一致"
            elif bm:
                inferred_type = "出生年月记载不一致"
            elif wm:
                inferred_type = "参加工作时间记载不一致"
            elif (
                work_decision_date
                and batch_date
                and len(work_decision_date) >= 4
                and len(batch_date) >= 4
                and work_decision_date[:4] == batch_date[:4]
            ):
                inferred_type = "新参加工作认定"
            else:
                inferred_type = "两龄一致党组会备案"

        existing["meeting_type"] = inferred_type

        for k in ("rsid", "id", "is_deleted"):
            existing.pop(k, None)
        return JsonResponse({"code": 0, "data": existing})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
@archive_perm_required
@csrf_exempt
def meeting_delete_api(request):
    """删除：真实删除，普通用户仅能删本单位未上会（batch_id IS NULL）记录"""
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"code": 400})
    rsid = data.get("rsid")
    record_id = data.get("id")
    if not rsid and not record_id:
        return JsonResponse({"code": 400, "msg": "无效的人员ID"})

    allowed, msg = check_meeting_write_perm(request, rsid, record_id=record_id)
    if not allowed:
        return JsonResponse({"code": 403, "msg": msg})

    try:
        conn = _get_conn()
        cursor = conn.cursor()
        if record_id:
            cursor.execute(
                "DELETE FROM z_meeting WHERE id=? AND batch_id IS NULL AND is_deleted=0",
                (int(record_id),),
            )
        else:
            cursor.execute(
                "DELETE FROM z_meeting WHERE rsid=? AND batch_id IS NULL AND is_deleted=0",
                (int(rsid),),
            )
        if cursor.rowcount == 0:
            conn.rollback()
            cursor.close()
            return JsonResponse({"code": 404, "msg": "记录不存在或已上会，不可删除"})
        conn.commit()
        cursor.close()
        cache.delete_pattern("meeting:list:*")
        cache.delete_pattern("meeting_admin:list:*")
        return JsonResponse({"code": 0, "msg": "删除成功"})
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return JsonResponse({"code": 500, "msg": str(e)})
