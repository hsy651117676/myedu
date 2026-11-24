# -*- coding: utf-8 -*-
"""
this: myedu/main/views/population/person_key_edit.py
html: myedu/templates/population/person_key_edit.html
关键数据变更（超管/人口管理员）
"""

import json
from os import wait

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from main.utils import execute_sql
from ._person_query import query_person_list, trim_date_fields, DB

KEY_FIELDS = """
    p.RSID, p.Name, p.IDCard, p.Gender, p.BirthDate, p.DeathDate,
    p.PersonStatus, p.HomeAddress,
    p.fatherID, p.motherID, p.SpouseID
"""


@login_required
def page(request):
    return render(request, "population/person_key_edit.html")


@login_required
def query_api(request):
    return query_person_list(
        request,
        select_fields=KEY_FIELDS,
        post_process=lambda rows: trim_date_fields(rows),
    )


@login_required
@csrf_exempt
@require_http_methods(["POST"])
def update_api(request):
    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({"code": 400, "msg": "参数格式错误"})

    rsid = data.get("RSID")
    new_idcard = (data.get("IDCard") or "").strip().upper()

    if not rsid or not new_idcard:
        return JsonResponse({"code": 400, "msg": "缺少必要参数"})

    # 复用严格身份证校验（格式、出生日期、校验码）
    is_valid, msg = validate_idcard(new_idcard)
    if not is_valid:
        return JsonResponse({"code": 400, "msg": msg})

    conn = _get_conn(DB)
    real_conn = getattr(conn, "_conn", conn)
    cursor = real_conn.cursor()

    try:
        # 1. 以数据库为准取旧身份证，不信任前端
        cursor.execute("SELECT IDCard FROM B_population WHERE RSID = ?", (rsid,))
        row = cursor.fetchone()
        if not row:
            return JsonResponse({"code": 404, "msg": "人员不存在"})
        old_idcard = (row[0] or "").strip().upper()

        # 2. 身份证变更时，检查新号是否被其他人员占用
        if old_idcard != new_idcard:
            cursor.execute(
                "SELECT RSID FROM B_population WHERE IDCard = ? AND RSID != ?",
                (new_idcard, rsid),
            )
            if cursor.fetchone():
                return JsonResponse(
                    {"code": 400, "msg": "该新身份证号已被系统内其他人员占用！"}
                )

        # 3. 主更新
        update_sql = """
            UPDATE B_population 
            SET Name=?, Gender=?, IDCard=?, BirthDate=?, DeathDate=?, 
                fatherID=?, motherID=?, SpouseID=?, UpdateTime=GETDATE()
            WHERE RSID=?
        """
        cursor.execute(
            update_sql,
            (
                data.get("Name"),
                data.get("Gender"),
                new_idcard,
                data.get("BirthDate") or None,
                data.get("DeathDate") or None,
                data.get("fatherID") or "",
                data.get("motherID") or "",
                data.get("SpouseID") or "",
                rsid,
            ),
        )

        # 4. 身份证变更时级联更新关系网（旧值来自数据库，非前端）
        if old_idcard != new_idcard:
            logger.info(
                f"用户 {request.user.username} 修改身份证: {old_idcard} -> {new_idcard}，触发级联更新"
            )
            cursor.execute(
                "UPDATE B_population SET fatherID=?, UpdateTime=GETDATE() WHERE fatherID=?",
                (new_idcard, old_idcard),
            )
            cursor.execute(
                "UPDATE B_population SET motherID=?, UpdateTime=GETDATE() WHERE motherID=?",
                (new_idcard, old_idcard),
            )
            cursor.execute(
                "UPDATE B_population SET SpouseID=?, UpdateTime=GETDATE() WHERE SpouseID=?",
                (new_idcard, old_idcard),
            )

        # 关键修复：用 pyodbc 的 commit，而非 SQL BEGIN/COMMIT TRANSACTION
        real_conn.commit()
        return JsonResponse(
            {
                "code": 0,
                "msg": "关键数据已保存"
                + ("，且关系网已同步更新" if old_idcard != new_idcard else ""),
            }
        )

    except Exception as e:
        logger.error(f"关键数据保存失败: {e}", exc_info=True)
        return JsonResponse({"code": 500, "msg": "保存失败：" + str(e)})
    finally:
        try:
            cursor.close()
        except Exception:
            pass
        # commit 成功后 rollback 为 no-op；提前 return（无 DML）时清理 SELECT 事务
        try:
            real_conn.rollback()
        except Exception:
            pass
