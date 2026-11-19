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
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from main.utils import query_dict, execute_sql

logger = logging.getLogger(__name__)
DB = "POPULATION_DB"
CACHE_TIMEOUT = 300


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
    expected_code = check_codes[str(sum_val % 11)]
    if idcard[-1] != expected_code:
        return False, "身份证校验码错误，请检查是否输错"
    return True, birth_date.strftime("%Y-%m-%d")


@login_required
def page(request):
    return render(request, "population/person_base_edit.html")


@login_required
def list_api(request):
    name = request.GET.get("name", "").strip()
    idcard = request.GET.get("idCard", "").strip()
    address = request.GET.get("address", "").strip()

    town_id = request.GET.get("town_id")
    village_id = request.GET.get("village_id")
    is_unmatched = request.GET.get("is_unmatched") == "1"

    try:
        page = max(1, int(request.GET.get("page", 1)))
        page_size = min(200, max(1, int(request.GET.get("pageSize", 20))))
    except ValueError:
        return JsonResponse({"code": 400, "msg": "分页参数错误"})

    where_clause = "WHERE 1=1"
    params = []

    if is_unmatched:
        where_clause += " AND p.town_id IS NULL"
    elif village_id:
        where_clause += " AND p.village_id = ?"
        params.append(int(village_id))
    elif town_id:
        where_clause += " AND p.town_id = ?"
        params.append(int(town_id))

    if name:
        where_clause += " AND p.Name LIKE ?"
        params.append(f"%{name}%")
    if idcard:
        where_clause += " AND p.IDCard LIKE ?"
        params.append(f"%{idcard}%")
    if address:
        where_clause += " AND p.HomeAddress LIKE ?"
        params.append(f"%{address}%")

    offset = (page - 1) * page_size

    try:
        count_sql = f"SELECT COUNT(*) AS total FROM B_population p {where_clause}"
        total = query_dict(count_sql, tuple(params), db_alias=DB)[0]["total"]

        data_sql = f"""
            SELECT p.RSID, p.Name, p.IDCard, p.Gender, p.BirthDate, p.DeathDate,
                   p.town_id, p.village_id, t.short_name AS town_name, v.short_name AS village_name,
                   p.PersonStatus, p.FormerName, p.Nation, p.Telephone,
                   p.Education, p.MaritalStatus, p.PoliticalStatus, p.MilitaryStatus, p.Occupation,
                   p.WorkUnit, p.HomeAddress, p.Profile
            FROM B_population p
            LEFT JOIN B_region t ON p.town_id = t.id
            LEFT JOIN B_region v ON p.village_id = v.id
            {where_clause} 
            ORDER BY p.RSID DESC
            OFFSET ? ROWS FETCH NEXT ? ROWS ONLY
        """
        params.extend([offset, page_size])
        rows = query_dict(data_sql, tuple(params), db_alias=DB)

        for r in rows:
            if r["BirthDate"]:
                r["BirthDate"] = str(r["BirthDate"])[:10]
            else:
                r["BirthDate"] = ""

            if r["DeathDate"]:
                r["DeathDate"] = str(r["DeathDate"])[:10]
            else:
                r["DeathDate"] = ""

        return JsonResponse({"code": 0, "data": rows, "total": total})
    except Exception as e:
        logger.error(f"基本信息查询失败: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})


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

    town_id = data.get("town_id")
    village_id = data.get("village_id")

    if not name:
        return JsonResponse({"code": 400, "msg": "姓名不能为空"})
    if not town_id or not village_id:
        return JsonResponse({"code": 400, "msg": "数据采集要求：必须精确到村/社区"})

    is_valid, msg = validate_idcard(idcard)
    if not is_valid:
        return JsonResponse({"code": 400, "msg": msg})
    b_date_str = msg

    try:
        if not rsid:
            # 新增分支：RSID 自增，不需要在代码中干预
            if query_dict(
                "SELECT 1 FROM B_population WHERE IDCard = ?", (idcard,), db_alias=DB
            ):
                return JsonResponse(
                    {"code": 400, "msg": "该身份证号已存在，无法重复新增"}
                )

            insert_sql = """
                INSERT INTO B_population (
                    IDCard, Name, Gender, BirthDate, DeathDate, town_id, village_id, 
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
                    town_id,
                    village_id,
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
            # 精确失效统计缓存
            cache.delete_pattern("stats:*")
            return JsonResponse({"code": 0, "msg": "新增人员成功"})
        else:
            # 修改分支
            update_sql = """
                UPDATE B_population 
                SET town_id=?, village_id=?, PersonStatus=?, FormerName=?, Nation=?, Telephone=?,
                    Education=?, MaritalStatus=?, PoliticalStatus=?, MilitaryStatus=?, Occupation=?,
                    Profile=?, Name=?, Gender=?, BirthDate=?, DeathDate=?, HomeAddress=?, WorkUnit=?,
                    UpdateTime=GETDATE()
                WHERE RSID=?
            """
            rowcount = execute_sql(
                update_sql,
                (
                    town_id,
                    village_id,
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

            # 精确失效统计缓存
            cache.delete_pattern("stats:*")
            return JsonResponse({"code": 0, "msg": "信息更新成功"})

    except Exception as e:
        logger.error(f"人员保存失败: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})
