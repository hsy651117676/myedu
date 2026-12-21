"""
党组会管理（管理员）
this:myedu/main/views/archivesSystem/meeting_admin.py
html:templates/archivesSystem/meeting_admin.html
mssql:z_meeting, z_meeting_batch, RS_INFO
route:archivesSystem/meeting-admin/, archivesSystem/api/meeting-admin-*
note:
- 一人多行：z_meeting 主键 id，rsid 可多行，软删除 is_deleted=1
- 管理员拥有修改权限：待上会、已上会记录均允许直接编辑（不再做"仅提取回写"的 403 拦截）
- 修改时只更新请求中实际传入的字段，未传字段保留库中原值
- 列表/导出全部显示（含已作废）
- batch_file_api / batch_delete_api 传 ids（记录 id）
- 新增 restore_api（恢复，撞唯一约束拒绝）
- 新增 hard_delete_api（真实删除，不留日志，用于历史错误数据）
- admin_save_api 的 INSERT 支持 batch_id（直接指定届次，新增即已上会）
- apply_type：新上会 / 外单位已上会；外单位已上会管理员"同意"→ batch_id=外单位已上会届次
- 已去掉文件上传/下载功能（upload_file_api / download_file_api 及路由已删）
- 已去掉导出功能（export_excel_api / export_template_api 及路由已删），导出统一走统计页
- 连接由 db_utils 线程本地缓存管理，业务层不手动 conn.close()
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
from main.utils.decorators import admin_required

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

EXTERNAL_BATCH_NAME = "外单位已上会"


@login_required
@admin_required
def page(request):
    return render(request, "archivesSystem/meeting_admin.html")


@login_required
@admin_required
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
@admin_required
def all_batches_api(request):
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM z_meeting_batch ORDER BY batch_id DESC")
        cols = [c[0] for c in cursor.description]
        rows = [dict(zip(cols, r)) for r in cursor.fetchall()]
        cursor.close()
        return JsonResponse({"code": 0, "data": rows})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
@admin_required
def list_api(request):
    """列表：全部行显示（含已作废），返回 id/is_deleted/apply_type"""
    batch_id = request.GET.get("batch_id", "")
    name = request.GET.get("name", "")
    page = int(request.GET.get("page", 1))
    page_size = int(request.GET.get("pageSize", 30))

    cache_key = f"meeting_admin:list:{hashlib.md5(f'{batch_id}{name}{page}{page_size}'.encode()).hexdigest()}"
    try:
        cached = cache.get(cache_key)
    except Exception:
        cached = None
    if cached is not None:
        return JsonResponse(
            {"code": 0, "data": cached.get("data", []), "total": cached.get("total", 0)}
        )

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
        total = cursor.fetchone()[0]

        offset = (page - 1) * page_size
        cursor.execute(
            f"""
            SELECT z.*,
                   (SELECT XM FROM RS_INFO WHERE RSID = z.rsid) AS XM,
                   (SELECT batch_name FROM z_meeting_batch WHERE batch_id = z.batch_id) AS batch_name,
                   (SELECT editable FROM z_meeting_batch WHERE batch_id = z.batch_id) AS editable
            FROM z_meeting z
            {where}
            ORDER BY z.rsid, z.batch_id DESC, z.id DESC
            OFFSET {offset} ROWS FETCH NEXT {page_size} ROWS ONLY
            """,
            params,
        )
        cols = [c[0] for c in cursor.description]
        rows = [dict(zip(cols, r)) for r in cursor.fetchall()]
        cursor.close()

        result = {"data": rows, "total": total}
        try:
            cache.set(cache_key, result, 1800)
        except Exception:
            pass
        return JsonResponse({"code": 0, "data": rows, "total": total})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
@admin_required
@csrf_exempt
def save_batch_api(request):
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"code": 400})

    batch_id = data.get("batch_id")
    batch_name = data.get("batch_name", "")
    batch_date = data.get("batch_date", "")
    leader = data.get("leader", "")
    applicant = data.get("applicant", "")
    editable = 1 if data.get("editable", 1) else 0
    batch_status = data.get("batch_status", "进行中")
    if not batch_name:
        return JsonResponse({"code": 400, "msg": "届次名称不能为空"})

    try:
        conn = _get_conn()
        cursor = conn.cursor()
        if batch_id:
            cursor.execute(
                "UPDATE z_meeting_batch SET batch_name=?, batch_date=?, leader=?, applicant=?, editable=?, batch_status=? WHERE batch_id=?",
                (
                    batch_name,
                    batch_date,
                    leader,
                    applicant,
                    editable,
                    batch_status,
                    int(batch_id),
                ),
            )
        else:
            cursor.execute(
                "INSERT INTO z_meeting_batch (batch_name, batch_date, leader, applicant, editable, batch_status) VALUES (?,?,?,?,?,?)",
                (batch_name, batch_date, leader, applicant, editable, batch_status),
            )
        conn.commit()
        cursor.close()
        cache.delete_pattern("meeting_admin:list:*")
        return JsonResponse({"code": 0, "msg": "保存成功"})
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
@admin_required
@csrf_exempt
def delete_batch_api(request):
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"code": 400})
    batch_id = data.get("batch_id")
    if not batch_id:
        return JsonResponse({"code": 400})
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT COUNT(*) FROM z_meeting WHERE batch_id=? AND is_deleted=0",
            (int(batch_id),),
        )
        if cursor.fetchone()[0] > 0:
            cursor.close()
            return JsonResponse({"code": 400, "msg": "该届次下有人员，无法删除"})
        cursor.execute("DELETE FROM z_meeting_batch WHERE batch_id=?", (int(batch_id),))
        conn.commit()
        cursor.close()
        cache.delete_pattern("meeting_admin:list:*")
        return JsonResponse({"code": 0, "msg": "删除成功"})
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
@admin_required
@csrf_exempt
def batch_file_api(request):
    """批量分配到届次：传 ids（记录 id），事务；目标届次已有该 rsid 有效行则整批拒绝"""
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"code": 400})
    ids = data.get("ids", [])
    batch_id = data.get("batch_id", "")
    if not ids or not batch_id:
        return JsonResponse({"code": 400})

    try:
        conn = _get_conn()
        cursor = conn.cursor()
        placeholders = ",".join(["?"] * len(ids))
        cursor.execute(
            f"""
            SELECT z.rsid, r.XM
            FROM z_meeting z
            LEFT JOIN RS_INFO r ON r.RSID = z.rsid
            WHERE z.id IN ({placeholders})
              AND EXISTS (
                SELECT 1 FROM z_meeting z2
                WHERE z2.rsid = z.rsid AND z2.batch_id = ? AND z2.is_deleted = 0
              )
            """,
            [int(x) for x in ids] + [int(batch_id)],
        )
        conflicts = cursor.fetchall()
        if conflicts:
            names = "、".join(f"{c[1] or c[0]}" for c in conflicts)
            cursor.close()
            return JsonResponse(
                {
                    "code": 409,
                    "msg": f"以下人员在目标届次已有有效记录，整批未处理：{names}",
                }
            )

        for rid in ids:
            cursor.execute(
                "UPDATE z_meeting SET batch_id=? WHERE id=? AND is_deleted=0 AND batch_id IS NULL",
                (int(batch_id), int(rid)),
            )
        conn.commit()
        cursor.close()
        cache.delete_pattern("meeting:list:*")
        cache.delete_pattern("meeting_admin:list:*")
        return JsonResponse({"code": 0, "msg": f"成功上会 {len(ids)} 条"})
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
@admin_required
@csrf_exempt
def batch_delete_api(request):
    """批量软删除：传 ids"""
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"code": 400})
    ids = data.get("ids", [])
    if not ids:
        return JsonResponse({"code": 400})
    reason = data.get("reason", "")
    deleted_by = getattr(request.user, "username", "") or ""

    try:
        conn = _get_conn()
        cursor = conn.cursor()
        for rid in ids:
            cursor.execute(
                "UPDATE z_meeting SET is_deleted=1, deleted_at=GETDATE(), "
                "delete_reason=?, deleted_by=? WHERE id=? AND is_deleted=0",
                (reason, deleted_by, int(rid)),
            )
        conn.commit()
        cursor.close()
        cache.delete_pattern("meeting:list:*")
        cache.delete_pattern("meeting_admin:list:*")
        return JsonResponse({"code": 0, "msg": f"成功删除 {len(ids)} 条"})
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
@admin_required
@csrf_exempt
def hard_delete_api(request):
    """真实删除（物理删），仅管理员，用于历史错误数据，不留日志"""
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"code": 400})
    ids = data.get("ids", [])
    if not ids:
        return JsonResponse({"code": 400})
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        for rid in ids:
            cursor.execute("DELETE FROM z_meeting WHERE id=?", (int(rid),))
        conn.commit()
        cursor.close()
        cache.delete_pattern("meeting:list:*")
        cache.delete_pattern("meeting_admin:list:*")
        return JsonResponse({"code": 0, "msg": f"已真实删除 {len(ids)} 条"})
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
@admin_required
@csrf_exempt
def admin_save_api(request):
    """
    管理员保存：
    - 无 id → INSERT（RS_INFO 存在；带 batch_id 直接已上会，不带则待上会）
    - 有 id → UPDATE（待上会、已上会均可直接修改，管理员拥有修改权限，不做 403 拦截）
      只更新请求中实际带了的字段，未传字段保留库中原值，避免局部提交清空数据
    """
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"code": 400})
    rsid = data.get("rsid")
    record_id = data.get("id")
    if not rsid:
        return JsonResponse({"code": 400})
    try:
        rsid = int(rsid)
    except (ValueError, TypeError):
        return JsonResponse({"code": 400})

    try:
        conn = _get_conn()
        cursor = conn.cursor()

        if record_id:
            try:
                rid = int(record_id)
            except (ValueError, TypeError):
                cursor.close()
                return JsonResponse({"code": 400})

            cursor.execute(
                "SELECT batch_id, is_deleted FROM z_meeting WHERE id=?",
                (rid,),
            )
            row = cursor.fetchone()
            if not row or row[1]:
                cursor.close()
                return JsonResponse({"code": 404, "msg": "记录不存在或已作废"})

            update_fields = [f for f in FIELDS if f in data]
            if not update_fields:
                cursor.close()
                return JsonResponse({"code": 0, "msg": "保存成功", "id": rid})

            set_clause = ",".join([f"{f}=?" for f in update_fields])
            values = ["" if data.get(f) is None else data.get(f) for f in update_fields]
            cursor.execute(
                f"UPDATE z_meeting SET {set_clause} WHERE id=?",
                values + [rid],
            )
            data["id"] = rid
        else:
            cursor.execute("SELECT 1 FROM RS_INFO WHERE RSID=?", (rsid,))
            if not cursor.fetchone():
                cursor.close()
                return JsonResponse(
                    {"code": 400, "msg": "该人员在人员库中不存在，不能新增"}
                )

            batch_id = data.get("batch_id")
            if batch_id not in (None, "", "null", "undefined"):
                cursor.execute(
                    "SELECT 1 FROM z_meeting_batch WHERE batch_id=?", (int(batch_id),)
                )
                if not cursor.fetchone():
                    cursor.close()
                    return JsonResponse({"code": 400, "msg": "届次不存在"})
                cursor.execute(
                    "SELECT id FROM z_meeting WHERE rsid=? AND batch_id=? AND is_deleted=0",
                    (rsid, int(batch_id)),
                )
                if cursor.fetchone():
                    cursor.close()
                    return JsonResponse(
                        {"code": 409, "msg": "该人员在此届次已有有效记录"}
                    )
                values = [data.get(f, "") for f in FIELDS]
                placeholders = ",".join(["?"] * len(FIELDS))
                cursor.execute(
                    f"INSERT INTO z_meeting (rsid, batch_id, {','.join(FIELDS)}) "
                    f"OUTPUT INSERTED.id VALUES (?,?,{placeholders})",
                    [rsid, int(batch_id)] + values,
                )
                data["id"] = cursor.fetchone()[0]
            else:
                cursor.execute(
                    "SELECT id FROM z_meeting WHERE rsid=? AND is_deleted=0 AND batch_id IS NULL",
                    (rsid,),
                )
                if cursor.fetchone():
                    cursor.close()
                    return JsonResponse({"code": 409, "msg": "该人员已有待上会记录"})
                values = [data.get(f, "") for f in FIELDS]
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
@admin_required
@csrf_exempt
def restore_api(request):
    """恢复已作废行：撞唯一约束一律拒绝"""
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"code": 400})
    record_id = data.get("id")
    if not record_id:
        return JsonResponse({"code": 400})

    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT rsid, batch_id, is_deleted FROM z_meeting WHERE id=?",
            (int(record_id),),
        )
        row = cursor.fetchone()
        if not row:
            cursor.close()
            return JsonResponse({"code": 404, "msg": "记录不存在"})
        rsid, batch_id, is_deleted = row
        if not is_deleted:
            cursor.close()
            return JsonResponse({"code": 400, "msg": "该记录未作废"})

        if batch_id is not None:
            cursor.execute(
                "SELECT id FROM z_meeting WHERE rsid=? AND batch_id=? AND is_deleted=0",
                (int(rsid), batch_id),
            )
        else:
            cursor.execute(
                "SELECT id FROM z_meeting WHERE rsid=? AND is_deleted=0 AND batch_id IS NULL",
                (int(rsid),),
            )
        if cursor.fetchone():
            cursor.close()
            return JsonResponse(
                {"code": 409, "msg": "该人员在此届次/待上会已有有效记录，不能恢复"}
            )

        cursor.execute(
            "UPDATE z_meeting SET is_deleted=0, deleted_at=NULL, delete_reason=NULL, deleted_by=NULL WHERE id=?",
            (int(record_id),),
        )
        conn.commit()
        cursor.close()
        cache.delete_pattern("meeting:list:*")
        cache.delete_pattern("meeting_admin:list:*")
        return JsonResponse({"code": 0, "msg": "恢复成功"})
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
@admin_required
@csrf_exempt
def approve_external_api(request):
    """外单位已上会申请：管理员同意 → 归到'外单位已上会'届次"""
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"code": 400})
    ids = data.get("ids", [])
    if not ids:
        return JsonResponse({"code": 400})

    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT batch_id FROM z_meeting_batch WHERE batch_name=?",
            (EXTERNAL_BATCH_NAME,),
        )
        row = cursor.fetchone()
        if not row:
            cursor.close()
            return JsonResponse({"code": 400, "msg": "未找到'外单位已上会'届次"})
        ext_batch_id = row[0]

        for rid in ids:
            cursor.execute(
                "UPDATE z_meeting SET batch_id=? WHERE id=? AND is_deleted=0 AND batch_id IS NULL AND apply_type=?",
                (int(ext_batch_id), int(rid), "外单位已上会"),
            )
        conn.commit()
        cursor.close()
        cache.delete_pattern("meeting:list:*")
        cache.delete_pattern("meeting_admin:list:*")
        return JsonResponse({"code": 0, "msg": f"已同意备案 {len(ids)} 条"})
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return JsonResponse({"code": 500, "msg": str(e)})
