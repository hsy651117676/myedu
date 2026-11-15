"""
this: myedu/main/views/population/person_key_edit.py
html: myedu/templates/population/person_key_edit.html
关键数据变更视图 (仅超级管理员、人口管理员可操作)
"""

import json
import logging
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from main.utils import query_dict, _get_conn
from main.utils.decorators import population_admin_required  # 引入新装饰器

logger = logging.getLogger(__name__)
DB = "POPULATION_DB"


@login_required
@population_admin_required
def page(request):
    return render(request, "population/person_key_edit.html")


@login_required
@population_admin_required
def query_api(request):
    name = request.GET.get("name", "").strip()
    idcard = request.GET.get("idCard", "").strip()

    try:
        page = max(1, int(request.GET.get("page", 1)))
        page_size = min(100, max(1, int(request.GET.get("pageSize", 30))))
    except ValueError:
        return JsonResponse({"code": 400, "msg": "分页参数错误"})

    where_clause = "WHERE 1=1"
    params = []
    if name:
        where_clause += " AND Name LIKE ?"
        params.append(f"%{name}%")
    if idcard:
        where_clause += " AND IDCard LIKE ?"
        params.append(f"%{idcard}%")

    offset = (page - 1) * page_size

    try:
        count_sql = f"SELECT COUNT(*) AS total FROM B_population {where_clause}"
        total = query_dict(count_sql, tuple(params), db_alias=DB)[0]["total"]

        data_sql = f"""
            SELECT RSID, Name, Gender, IDCard, BirthDate, DeathDate, 
                   fatherID, motherID, SpouseID, PersonStatus
            FROM B_population 
            {where_clause} 
            ORDER BY RSID 
            OFFSET ? ROWS FETCH NEXT ? ROWS ONLY
        """
        params.extend([offset, page_size])
        rows = query_dict(data_sql, tuple(params), db_alias=DB)

        for r in rows:
            if r["BirthDate"]:
                r["BirthDate"] = str(r["BirthDate"])[:10]
            if r["DeathDate"]:
                r["DeathDate"] = str(r["DeathDate"])[:10]

        return JsonResponse({"code": 0, "data": rows, "total": total})
    except Exception as e:
        logger.error(f"关键数据查询失败: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
@csrf_exempt
@require_http_methods(["POST"])
@population_admin_required
def update_api(request):
    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({"code": 400, "msg": "参数格式错误"})

    rsid = data.get("RSID")
    old_idcard = data.get("OldIDCard")
    new_idcard = data.get("IDCard", "").strip()

    if not rsid or not old_idcard or not new_idcard:
        return JsonResponse({"code": 400, "msg": "缺少必要参数"})
    if len(new_idcard) != 18:
        return JsonResponse({"code": 400, "msg": "身份证号必须为18位"})

    if old_idcard != new_idcard:
        check = query_dict(
            "SELECT RSID FROM B_population WHERE IDCard = ?", (new_idcard,), db_alias=DB
        )
        if check:
            return JsonResponse(
                {"code": 400, "msg": "该新身份证号已被系统内其他人员占用！"}
            )

    conn = _get_conn(DB)
    real_conn = getattr(conn, "_conn", conn)
    try:
        cursor = real_conn.cursor()
        cursor.execute("BEGIN TRANSACTION")

        update_sql = """
            UPDATE B_population 
            SET Name=?, Gender=?, IDCard=?, BirthDate=?, DeathDate=?, 
                fatherID=?, motherID=?, SpouseID=?, UpdateTime=GETDATE()
            WHERE RSID=?
        """
        b_date = data.get("BirthDate") or None
        d_date = data.get("DeathDate") or None

        cursor.execute(
            update_sql,
            (
                data.get("Name"),
                data.get("Gender"),
                new_idcard,
                b_date,
                d_date,
                data.get("fatherID") or "",
                data.get("motherID") or "",
                data.get("SpouseID") or "",
                rsid,
            ),
        )

        if old_idcard != new_idcard:
            logger.info(
                f"用户 {request.user.username} 修改身份证: {old_idcard} -> {new_idcard}，触发级联更新"
            )
            cursor.execute(
                "UPDATE B_population SET fatherID=? WHERE fatherID=?",
                (new_idcard, old_idcard),
            )
            cursor.execute(
                "UPDATE B_population SET motherID=? WHERE motherID=?",
                (new_idcard, old_idcard),
            )
            cursor.execute(
                "UPDATE B_population SET SpouseID=? WHERE SpouseID=?",
                (new_idcard, old_idcard),
            )

        cursor.execute("COMMIT TRANSACTION")
        return JsonResponse(
            {
                "code": 0,
                "msg": "关键数据已保存"
                + ("，且关系网已同步更新" if old_idcard != new_idcard else ""),
            }
        )

    except Exception as e:
        try:
            real_conn.rollback()
        except:
            pass
        logger.error(f"关键数据保存失败: {e}")
        return JsonResponse({"code": 500, "msg": "保存失败：" + str(e)})
    finally:
        conn.close()
