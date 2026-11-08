"""
this:main/views/archives/meeting.py
党组会认定模块

========== 业务逻辑与权限控制说明 ==========
1. 【查】全库放行：普通用户可查看所有人员的数据（列表、详情、打开申请单均不拦截）。
2. 【写】严格受限：
   - 普通用户仅能操作【本单位】人员的数据（由公共件 _rsid_in_perm 校验）。
   - 普通用户仅能操作【未备案/未分配届次】的数据（batch_id 为空）。
   - 已备案数据只有管理员能通过管理页面修改/删除。
3. 【容错】所有判断 can_edit 的地方均使用 try-except 包裹，防止权限组件报错导致接口 500。
4. 【前端交互】后端动态下发 can_edit 字段，前端据此控制按钮置灰及表单只读。
==========================================
"""

import hashlib
import json
import logging

from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt

from main.utils import _get_conn
from main.utils.decorators import archive_perm_required, _is_admin, _rsid_in_perm

logger = logging.getLogger(__name__)


def check_meeting_write_perm(request, rsid):
    """
    党组会专属写权限校验（仅在写操作前调用）
    返回: (bool 是否允许, str 错误信息)
    """
    try:
        if not rsid or str(rsid).lower() in ("null", "undefined", "none"):
            return False, "参数无效"

        rsid = int(rsid)
        archive_user = request.session.get("archive_user", {}) or {}

        # 1. 管理员直接放行
        if _is_admin(request):
            return True, ""

        # 2. 校验是否本人单位（容错处理）
        try:
            is_own = _rsid_in_perm(rsid, archive_user)
        except Exception as e:
            logger.warning(f"公共权限校验异常 rsid={rsid}: {e}")
            is_own = False

        if not is_own:
            return False, "无权操作该人员数据（非本单位）"

        # 3. 校验是否已备案
        conn = None
        try:
            conn = _get_conn()
            cursor = conn.cursor()
            cursor.execute("SELECT batch_id FROM z_meeting WHERE rsid = ?", (rsid,))
            row = cursor.fetchone()
            cursor.close()

            # 排除 None, '', 0, '0' 等空值
            if row and row[0] is not None and str(row[0]).strip() not in ("", "0"):
                return False, "该记录已分配届次或已备案，不可修改或删除"

            return True, ""
        except Exception as e:
            logger.error(f"查询备案状态失败 rsid={rsid}: {e}")
            return False, "校验备案状态失败"
        finally:
            if conn:
                conn.close()

    except Exception as e:
        logger.error(f"check_meeting_write_perm 发生未知异常: {e}")
        return False, "校验权限发生系统异常"


@login_required
@archive_perm_required
def person_meeting_view(request):
    """主页面渲染"""
    return render(request, "archives/person_meeting.html")


@login_required
def person_meeting_form_view(request):
    """
    申请单页面（纯读取）
    去掉 @archive_perm_required，保证所有人能打开框架
    """
    return render(request, "archives/person_meeting_form.html")


@login_required
@archive_perm_required
def batch_list_api(request):
    """届次列表接口"""
    conn = None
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
    finally:
        if conn:
            conn.close()


@login_required
@archive_perm_required
def meeting_list_api(request):
    """列表接口（查全库，下发 can_edit 控制前端置灰）"""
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

    cache_key = f"meeting:list:{request.user.id}:{hashlib.md5(f'{batch_id}{name}{page}{page_size}'.encode()).hexdigest()}"
    cached = None
    try:
        cached = cache.get(cache_key)
    except Exception:
        pass

    if cached is not None:
        return JsonResponse(
            {"code": 0, "data": cached.get("data", []), "total": cached.get("total", 0)}
        )

    conn = None
    rows = []
    total = 0
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        where = "WHERE 1=1"
        params = []

        # 1. 拼装 SQL 条件
        if batch_id == "null":
            where += " AND z.batch_id IS NULL"
        elif batch_id:
            where += " AND z.batch_id = ?"
            params.append(int(batch_id))
        if name:
            where += " AND z.rsid IN (SELECT RSID FROM RS_INFO WHERE XM LIKE ?)"
            params.append(f"%{name}%")

        # 2. 查总数
        cursor.execute(f"SELECT COUNT(*) FROM z_meeting z {where}", params)
        row = cursor.fetchone()
        total = row[0] if row else 0

        # 3. 查列表（加上了 ISNULL 防御，防止返回 NULL 导致后续异常）
        offset = (page - 1) * page_size
        sql = f"""
            SELECT z.*, 
                   (SELECT XM FROM RS_INFO WHERE RSID = z.rsid) AS XM,
                   (SELECT batch_name FROM z_meeting_batch WHERE batch_id = z.batch_id) AS batch_name,
                   (SELECT editable FROM z_meeting_batch WHERE batch_id = z.batch_id) AS editable
            FROM z_meeting z
            {where}
            ORDER BY z.rsid
            OFFSET {offset} ROWS FETCH NEXT {page_size} ROWS ONLY
        """
        cursor.execute(sql, params)
        cols = [c[0] for c in cursor.description]

        # 4. 最暴力的数据清洗
        for r in cursor.fetchall():
            row_dict = {}
            for i, val in enumerate(r):
                # 如果遇到 bytes 类型（某些特殊字段），强转字符串
                if isinstance(val, (bytes, bytearray)):
                    row_dict[cols[i]] = val.decode("utf-8", errors="ignore")
                # 如果是 Decimal 或日期，转成字符串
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
        # ！！关键点：如果SQL报错，直接返回具体错误信息，不要返回 500
        return JsonResponse({"code": 400, "msg": f"数据库查询失败: {str(e)}"})
    finally:
        if conn:
            conn.close()

    # 5. 计算权限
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
            r["can_edit"] = is_own and is_uncertified
        except Exception:
            r["is_own_depart"] = False
            r["can_edit"] = False

    result = {"data": rows, "total": total}
    try:
        cache.set(cache_key, result, 1800)
    except Exception:
        pass

    # 强制返回 JSON，禁用任何花里胡哨的序列化器
    return JsonResponse({"code": 0, "data": rows, "total": total})


@login_required
def meeting_detail_api(request):
    """详情接口（查全库放行，下发 can_edit）"""
    rsid = request.GET.get("rsid", "")
    if not rsid or str(rsid).lower() in ("null", "undefined", "none"):
        return JsonResponse({"code": 400, "msg": "缺少有效参数"})

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()

        # 为了避免大小写导致的问题，全部用大写 SQL，但下面转小写
        cursor.execute(
            """
            SELECT 
                z.RSID AS RSID,
                z.SCHOOL_NAME AS SCHOOL_NAME,
                z.IDENTIFICATION_TYPE AS IDENTIFICATION_TYPE,
                z.BIRTH_SUMMARY AS BIRTH_SUMMARY,
                z.BIRTH_MATERIAL_NAME AS BIRTH_MATERIAL_NAME,
                z.BIRTH_MATERIAL_TIME AS BIRTH_MATERIAL_TIME,
                z.BIRTH_MATERIAL_DATE AS BIRTH_MATERIAL_DATE,
                z.BIRTH_ALTERATION AS BIRTH_ALTERATION,
                z.BIRTH_DECISION_DATE AS BIRTH_DECISION_DATE,
                z.WORK_SUMMARY AS WORK_SUMMARY,
                z.WORK_MATERIAL_NAME AS WORK_MATERIAL_NAME,
                z.WORK_MATERIAL_TIME AS WORK_MATERIAL_TIME,
                z.WORK_MATERIAL_DATE AS WORK_MATERIAL_DATE,
                z.WORK_ALTERATION AS WORK_ALTERATION,
                z.WORK_DECISION_DATE AS WORK_DECISION_DATE,
                z.PARTY_JOIN_TIME AS PARTY_JOIN_TIME,
                z.PARTY_MATERIAL_DATE AS PARTY_MATERIAL_DATE,
                z.PARTY_DECISION_DATE AS PARTY_DECISION_DATE,
                z.MEETING_TYPE AS MEETING_TYPE,
                z.REMARK AS REMARK,
                z.BATCH_ID AS BATCH_ID,
                r.XM AS XM,
                b.BATCH_NAME AS BATCH_NAME, 
                b.EDITABLE AS EDITABLE, 
                b.BATCH_DATE AS BATCH_DATE, 
                b.LEADER AS LEADER, 
                b.APPLICANT AS APPLICANT, 
                b.BATCH_STATUS AS BATCH_STATUS
            FROM z_meeting z
            LEFT JOIN z_meeting_batch b ON z.BATCH_ID = b.BATCH_ID
            LEFT JOIN RS_INFO r ON z.RSID = r.RSID
            WHERE z.RSID = ?
            """,
            (int(rsid),),
        )
        cols = [c[0] for c in cursor.description]
        row = cursor.fetchone()

        data = {}
        if row:
            for i, col_name in enumerate(cols):
                val = row[i]
                # 遇到 bytes 强转字符串
                if isinstance(val, (bytes, bytearray)):
                    val = val.decode("utf-8", errors="ignore")
                # 日期转字符串
                elif hasattr(val, "isoformat"):
                    val = val.isoformat()
                # Decimal 转 float
                elif type(val).__name__ == "Decimal":
                    val = float(val)

                # 【关键】统一转小写给前端 v-model 用
                key_lower = col_name.lower()
                data[key_lower] = val

                # 【关键】大写的 XM 单独存一份给标题用
                if col_name.upper() == "XM":
                    data["XM"] = val

        cursor.close()

        # 计算权限，容错处理
        try:
            allowed, _ = check_meeting_write_perm(request, rsid)
            data["can_edit"] = allowed
        except Exception as e:
            logger.error(f"详情页计算 can_edit 异常: {e}")
            data["can_edit"] = False

        return JsonResponse({"code": 0, "data": data})
    except Exception as e:
        logger.error(f"meeting_detail_api 异常: {e}")
        import traceback

        traceback.print_exc()  # 在终端打印详细错误
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
@archive_perm_required
@csrf_exempt
def meeting_save_api(request):
    """保存接口（严格卡权限）"""
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"code": 400})
    rsid = data.get("rsid")
    if not rsid or str(rsid).lower() in ("null", "undefined", "none"):
        return JsonResponse({"code": 400, "msg": "无效的人员ID"})

    allowed, msg = check_meeting_write_perm(request, rsid)
    if not allowed:
        return JsonResponse({"code": 403, "msg": msg})

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()

        fields = [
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
        ]
        values = [data.get(f, "") for f in fields]

        cursor.execute("SELECT rsid FROM z_meeting WHERE rsid=?", (int(rsid),))
        exists = cursor.fetchone()

        if exists:
            set_clause = ",".join([f"{f}=?" for f in fields])
            cursor.execute(
                f"UPDATE z_meeting SET {set_clause} WHERE rsid=?", values + [int(rsid)]
            )
        else:
            placeholders = ",".join(["?"] * len(fields))
            cursor.execute(
                f"INSERT INTO z_meeting (rsid,{','.join(fields)}) VALUES (?,{placeholders})",
                [int(rsid)] + values,
            )
        conn.commit()
        cursor.close()
        cache.delete_pattern("meeting:list:*")
        return JsonResponse({"code": 0, "msg": "保存成功"})
    except Exception as e:
        if conn:
            conn.rollback()
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
@archive_perm_required
def meeting_extract_api(request):
    """提取接口（严格卡权限）"""
    rsid = request.GET.get("rsid", "")
    if not rsid or str(rsid).lower() in ("null", "undefined", "none"):
        return JsonResponse({"code": 400})

    allowed, msg = check_meeting_write_perm(request, rsid)
    if not allowed:
        return JsonResponse({"code": 403, "msg": msg})

    conn = None
    try:
        conn = _get_conn()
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
        extracted = dict(zip(cols, row)) if row else {}

        cursor.execute("SELECT * FROM z_meeting WHERE rsid=?", (int(rsid),))
        existing_cols = [c[0] for c in cursor.description]
        existing_row = cursor.fetchone()
        existing = dict(zip(existing_cols, existing_row)) if existing_row else {}

        for key in extracted:
            val = extracted[key]
            if val and isinstance(val, str) and len(str(val).strip()) > 2:
                existing[key] = val

        existing.pop("rsid", None)
        cursor.close()
        return JsonResponse({"code": 0, "data": existing})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
@archive_perm_required
@csrf_exempt
def meeting_delete_api(request):
    """删除接口（严格卡权限）"""
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"code": 400})
    rsid = data.get("rsid")
    if not rsid or str(rsid).lower() in ("null", "undefined", "none"):
        return JsonResponse({"code": 400, "msg": "无效的人员ID"})

    allowed, msg = check_meeting_write_perm(request, rsid)
    if not allowed:
        return JsonResponse({"code": 403, "msg": msg})

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM z_meeting WHERE rsid=?", (int(rsid),))
        conn.commit()
        cursor.close()
        cache.delete_pattern("meeting:list:*")
        return JsonResponse({"code": 0, "msg": "删除成功"})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()
