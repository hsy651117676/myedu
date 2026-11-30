# -*- coding: utf-8 -*-
"""
this: myedu/main/views/population/person_base_edit.py
html: myedu/templates/population/person_base_edit.html
基本信息变更与采集视图 (数据采集核心)
"""

import json
import re
import datetime
import logging

from django.contrib.auth.decorators import login_required
from main.cache import redis_cache as cache
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from main.utils import query_dict, execute_sql
from ._person_query import query_person_list, trim_date_fields

logger = logging.getLogger(__name__)
DB = "POPULATION_DB"

LIST_FIELDS = """
    p.RSID, p.Name, p.IDCard, p.Gender, p.BirthDate, p.DeathDate,
    p.region_id, p.region_level,
    p.PersonStatus, p.FormerName, p.Nation, p.Telephone,
    p.Education, p.MaritalStatus, p.PoliticalStatus, p.MilitaryStatus, p.Occupation,
    p.WorkUnit, p.HomeAddress, p.Profile
"""


def validate_idcard(idcard):
    idcard = str(idcard).strip().upper()
    if not re.match(r"^\d{17}[\dX]$", idcard):
        return False, "格式错误：必须为18位数字或X结尾"
    birth_str = idcard[6:14]
    try:
        birth_date = datetime.datetime.strptime(birth_str, "%Y%m%d").date()
        if birth_date > datetime.date.today():
            return False, "出生日期不能晚于今天"
    except ValueError:
        return False, "身份证中的出生日期不合法"

    weights = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
    check_codes = {
        "0": "1",
        "1": "0",
        "2": "X",
        "3": "9",
        "4": "8",
        "5": "7",
        "6": "6",
        "7": "5",
        "8": "4",
        "9": "3",
        "10": "2",
    }
    sum_val = sum(int(idcard[i]) * weights[i] for i in range(17))
    if idcard[-1] != check_codes[str(sum_val % 11)]:
        return False, "身份证校验码错误，请检查是否输错"
    return True, birth_date.strftime("%Y-%m-%d")


@login_required
def page(request):
    return render(request, "population/person_base_edit.html")


@login_required
def list_api(request):
    return query_person_list(
        request,
        select_fields=LIST_FIELDS,
        post_process=lambda rows: trim_date_fields(rows),
    )


@login_required
@csrf_exempt
@require_http_methods(["POST"])
def save_api(request):
    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({"code": 400, "msg": "参数格式错误"})

    rsid = data.get("RSID")
    idcard = data.get("IDCard", "").strip().upper()
    name = data.get("Name", "").strip()
    region_id = data.get("region_id")
    region_level = data.get("region_level")

    if not name:
        return JsonResponse({"code": 400, "msg": "姓名不能为空"})
    if not region_id:
        return JsonResponse({"code": 400, "msg": "请选择所属区划"})

    # 区划层级不再强制到第 5 级（村/社区）：
    # 库内不少乡镇本身就无下辖村居（直辖市涉农街道之外的地区、跨级市直管乡镇等），
    # 强制 5 级会导致这些地方根本无法建档。规则改为：4 级（乡镇/街道）或 5 级（村/社区）均可。
    # 层级以库内真实数据为准，不信任前端传值，避免伪造 level 绕过校验。
    try:
        region_level = int(region_level) if region_level not in (None, "") else 0
    except (TypeError, ValueError):
        return JsonResponse({"code": 400, "msg": "区划层级参数错误"})

    reg = query_dict(
        "SELECT id, level, short_name, node_type FROM B_region "
        "WHERE id = ? AND (is_active = 1 OR is_active IS NULL)",
        (region_id,),
        db_alias=DB,
    )
    if not reg:
        return JsonResponse({"code": 400, "msg": "所选区划不存在或已停用，请重新选择"})
    if (reg[0].get("node_type") or "normal") == "virtual":
        return JsonResponse(
            {
                "code": 400,
                "msg": "该节点是补层容器（市辖区/省直辖等），请选择其下级区划",
            }
        )
    # 前端与库内不一致时，一律以库为准
    region_level = int(reg[0]["level"])
    if region_level not in (4, 5):
        return JsonResponse(
            {"code": 400, "msg": "所属区划请选到乡镇/街道（4级）或村/社区（5级）"}
        )

    if rsid:
        # 编辑：身份证号本身是不可修改字段（UPDATE 语句里根本没有它），
        # 再校验就是自找麻烦——老库里存在大量更正不了的错号（重号、校验位不符），
        # 一旦拦下来，这条人永远改不了其他信息。
        # 也不再用身份证反推出生日期（错号会把生日算错），
        # 出生日期以传入值为准，没传就保持库里原值（UPDATE 里用 COALESCE）。
        b_date_str = (data.get("BirthDate") or "").strip() or None
    else:
        if not idcard:
            return JsonResponse({"code": 400, "msg": "身份证号不能为空"})
        is_valid, msg = validate_idcard(idcard)
        if not is_valid:
            return JsonResponse({"code": 400, "msg": msg})
        b_date_str = msg  # 新增：用身份证里的出生日期回填

    try:
        if not rsid:
            if query_dict(
                "SELECT 1 FROM B_population WHERE IDCard = ?", (idcard,), db_alias=DB
            ):
                return JsonResponse(
                    {"code": 400, "msg": "该身份证号已存在，无法重复新增"}
                )

            insert_sql = """
                INSERT INTO B_population (
                    IDCard, Name, Gender, BirthDate, DeathDate, region_id, region_level,
                    PersonStatus, FormerName, Nation, Telephone, Education, MaritalStatus,
                    PoliticalStatus, MilitaryStatus, Occupation, WorkUnit, HomeAddress, Profile, UpdateTime
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, GETDATE())
            """
            execute_sql(
                insert_sql,
                (
                    idcard,
                    name,
                    data.get("Gender") or "",
                    b_date_str,
                    data.get("DeathDate") or None,
                    region_id,
                    int(region_level),
                    data.get("PersonStatus") or "正常",
                    data.get("FormerName") or "",
                    data.get("Nation") or "",
                    data.get("Telephone") or "",
                    data.get("Education") or "",
                    data.get("MaritalStatus") or "",
                    data.get("PoliticalStatus") or "",
                    data.get("MilitaryStatus") or "",
                    data.get("Occupation") or "",
                    data.get("WorkUnit") or "",
                    data.get("HomeAddress") or "",
                    data.get("Profile") or "",
                ),
                db_alias=DB,
            )
            cache.delete_pattern("stats:*")
            return JsonResponse({"code": 0, "msg": "新增人员成功"})

        update_sql = """
            UPDATE B_population
            SET region_id=?, region_level=?, PersonStatus=?, FormerName=?, Nation=?, Telephone=?,
                Education=?, MaritalStatus=?, PoliticalStatus=?, MilitaryStatus=?, Occupation=?,
                Profile=?, Name=?, Gender=?, BirthDate=COALESCE(?, BirthDate), DeathDate=?, HomeAddress=?, WorkUnit=?,
                UpdateTime=GETDATE()
            WHERE RSID=?
        """
        rowcount = execute_sql(
            update_sql,
            (
                region_id,
                int(region_level),
                data.get("PersonStatus") or "正常",
                data.get("FormerName") or "",
                data.get("Nation") or "",
                data.get("Telephone") or "",
                data.get("Education") or "",
                data.get("MaritalStatus") or "",
                data.get("PoliticalStatus") or "",
                data.get("MilitaryStatus") or "",
                data.get("Occupation") or "",
                data.get("Profile") or "",
                name,
                data.get("Gender") or "",
                b_date_str,
                data.get("DeathDate") or None,
                data.get("HomeAddress") or "",
                data.get("WorkUnit") or "",
                rsid,
            ),
            db_alias=DB,
        )
        if rowcount == 0:
            return JsonResponse({"code": 404, "msg": "人员不存在或数据未变化"})
        cache.delete_pattern("stats:*")
        return JsonResponse({"code": 0, "msg": "信息更新成功"})
    except Exception as e:
        logger.error(f"人员保存失败: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})
