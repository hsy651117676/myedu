# -*- coding: utf-8 -*-
"""
this: myedu/main/views/population/person_key_edit.py
html: myedu/templates/population/person_key_edit.html
关键数据变更（超管/人口管理员）
"""

import json
import logging

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from main.cache import redis_cache as cache
from main.utils import query_dict, execute_sql
from main.utils.string_utils import validate_idcard
from ._person_query import query_person_list, trim_date_fields, DB

logger = logging.getLogger(__name__)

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
def preview_impact_api(request):
    """预演修改身份证号的影响范围（只查不写）"""
    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({"code": 400, "msg": "参数格式错误"})

    rsid = data.get("RSID")
    new_idcard = (data.get("IDCard") or "").strip().upper()

    if not rsid or not new_idcard:
        return JsonResponse({"code": 400, "msg": "缺少参数"})

    try:
        # 获取旧身份证
        rows = query_dict(
            "SELECT IDCard FROM B_population WHERE RSID = ?", (rsid,), db_alias=DB
        )
        if not rows:
            return JsonResponse({"code": 404, "msg": "人员不存在"})

        old_idcard = (rows[0]["IDCard"] or "").strip().upper()
        if old_idcard == new_idcard:
            return JsonResponse({"code": 0, "data": [], "msg": "身份证未变更"})

        # 查全库受影响的人
        impact_sql = """
            SELECT RSID, Name, IDCard, 
                   CASE 
                       WHEN fatherID = ? THEN '父亲'
                       WHEN motherID = ? THEN '母亲'
                       WHEN SpouseID = ? THEN '配偶'
                   END AS relation_type
            FROM B_population 
            WHERE fatherID = ? OR motherID = ? OR SpouseID = ?
        """
        impacts = query_dict(
            impact_sql,
            (old_idcard, old_idcard, old_idcard, old_idcard, old_idcard, old_idcard),
            db_alias=DB,
        )

        return JsonResponse({"code": 0, "data": impacts})

    except Exception as e:
        logger.error(f"预演查询失败: {e}", exc_info=True)
        return JsonResponse({"code": 500, "msg": str(e)})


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

    # 严格校验身份证
    is_valid, msg = validate_idcard(new_idcard)
    if not is_valid:
        return JsonResponse({"code": 400, "msg": msg})

    try:
        # 1. 获取旧身份证及旧的家庭关系字段
        rows = query_dict(
            "SELECT IDCard, fatherID, motherID, SpouseID FROM B_population WHERE RSID = ?",
            (rsid,),
            db_alias=DB,
        )
        if not rows:
            return JsonResponse({"code": 404, "msg": "人员不存在"})

        old_row = rows[0]
        old_idcard = (old_row["IDCard"] or "").strip().upper()

        # 收集需要清理缓存的 RSID 列表
        rsids_to_clear = {rsid}

        # 2. 如果改了身份证，查重
        if old_idcard != new_idcard:
            dup = query_dict(
                "SELECT RSID FROM B_population WHERE IDCard = ? AND RSID != ?",
                (new_idcard, rsid),
                db_alias=DB,
            )
            if dup:
                return JsonResponse(
                    {"code": 400, "msg": "该新身份证号已被系统内其他人员占用！"}
                )

        # 3. 主更新（修改本人信息）
        update_sql = """
            UPDATE B_population
            SET Name=?, Gender=?, IDCard=?, BirthDate=?, DeathDate=?,
                fatherID=?, motherID=?, SpouseID=?, UpdateTime=GETDATE()
            WHERE RSID=?
        """
        execute_sql(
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
            db_alias=DB,
        )

        # 4. 级联更新（根据前端传回来的具体 RSID 列表精准更新）
        if old_idcard != new_idcard:
            sync_rsids = data.get("sync_rsids", [])
            if sync_rsids:
                placeholders = ",".join("?" * len(sync_rsids))
                logger.info(
                    f"用户 {request.user.username} 修改身份证: {old_idcard} -> {new_idcard}，级联更新 {len(sync_rsids)} 条记录"
                )

                # 把选中的受影响人员 RSID 加入缓存清理列表
                rsids_to_clear.update(sync_rsids)

                # 只有满足 RSID 在被选中列表里，且旧号匹配时，才执行替换
                execute_sql(
                    f"UPDATE B_population SET fatherID=? WHERE RSID IN ({placeholders}) AND fatherID=?",
                    (new_idcard, *sync_rsids, old_idcard),
                    db_alias=DB,
                )
                execute_sql(
                    f"UPDATE B_population SET motherID=? WHERE RSID IN ({placeholders}) AND motherID=?",
                    (new_idcard, *sync_rsids, old_idcard),
                    db_alias=DB,
                )
                execute_sql(
                    f"UPDATE B_population SET SpouseID=? WHERE RSID IN ({placeholders}) AND SpouseID=?",
                    (new_idcard, *sync_rsids, old_idcard),
                    db_alias=DB,
                )

        # 5. 收集受影响的亲属 RSID，确保家庭树缓存被清空
        # 查一下旧的父母/配偶/子女，以及新的父母/配偶/子女
        family_sql = """
            SELECT RSID FROM B_population WHERE IDCard IN (?, ?, ?)
            UNION
            SELECT RSID FROM B_population WHERE fatherID = ? OR motherID = ? OR SpouseID = ?
        """
        family_rows = query_dict(
            family_sql,
            (
                old_row["fatherID"] or "",
                old_row["motherID"] or "",
                old_row["SpouseID"] or "",
                new_idcard,
                new_idcard,
                new_idcard,
            ),
            db_alias=DB,
        )
        for fr in family_rows:
            rsids_to_clear.add(fr["RSID"])

        # 6. 批量清理 Redis 缓存
        for target_rsid in rsids_to_clear:
            cache.delete(f"pq:family:{target_rsid}")

        logger.info(
            f"用户 {request.user.username} 修改身份证，已清理 {len(rsids_to_clear)} 个家庭树缓存"
        )

        return JsonResponse(
            {
                "code": 0,
                "msg": "关键数据已保存"
                + (
                    "，且勾选的关联数据已同步更新"
                    if (old_idcard != new_idcard and data.get("sync_rsids"))
                    else ""
                ),
            }
        )

    except Exception as e:
        logger.error(f"关键数据保存失败: {e}", exc_info=True)
        return JsonResponse({"code": 500, "msg": "保存失败：" + str(e)})
