"""
this: myedu/main/views/population/person_query.py
html: myedu/templates/population/person_query.html
人员信息查询与家庭溯源视图
功能：支持多条件搜索人员、区划级联过滤、展示人员详细档案。通过存储过程极速拉取家庭关系。
"""

import logging
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from main.utils import query_dict, call_proc

logger = logging.getLogger(__name__)
DB = "POPULATION_DB"

FAMILY_FIELDS_MAP = {
    "RSID": "RSID",
    "关系": "关系",
    "姓名": "姓名",
    "民族": "民族",
    "性别": "性别",
    "出生时间": "出生时间",
    "家庭住址": "家庭住址",
    "工作单位": "工作单位",
    "联系电话": "联系电话",
    "身份证号": "身份证号",
    "死亡时间": "死亡时间",
    "父亲身份证号": "父亲身份证号",
    "母亲身份证号": "母亲身份证号",
    "配偶身份证号": "配偶身份证号",
}


@login_required
def page(request):
    return render(request, "population/person_query.html")


@login_required
def list_api(request):
    name = request.GET.get("name", "").strip()
    idcard = request.GET.get("idCard", "").strip()
    address = request.GET.get("address", "").strip()

    # 新增区划过滤参数
    town_id = request.GET.get("town_id")
    village_id = request.GET.get("village_id")

    try:
        page = max(1, int(request.GET.get("page", 1)))
        page_size = min(200, max(1, int(request.GET.get("pageSize", 30))))
    except ValueError:
        return JsonResponse({"code": 400, "msg": "分页参数错误"})

    where_clause = "WHERE 1=1"
    params = []

    # 区划过滤逻辑
    if village_id:
        where_clause += " AND village_id = ?"
        params.append(int(village_id))
    elif town_id:
        where_clause += " AND town_id = ?"
        params.append(int(town_id))

    if name:
        where_clause += " AND Name LIKE ?"
        params.append(f"%{name}%")
    if idcard:
        where_clause += " AND IDCard LIKE ?"
        params.append(f"%{idcard}%")
    if address:
        where_clause += " AND HomeAddress LIKE ?"
        params.append(f"%{address}%")

    offset = (page - 1) * page_size

    try:
        count_sql = f"SELECT COUNT(*) AS total FROM B_population {where_clause}"
        total = query_dict(count_sql, tuple(params), db_alias=DB)[0]["total"]

        data_sql = f"""
            SELECT RSID, Name, IDCard, Gender, BirthDate, DeathDate, HomeAddress
            FROM B_population 
            {where_clause} 
            ORDER BY RSID DESC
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
        logger.error(f"查询人员列表失败: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
def family_query_api(request):
    rsid = request.GET.get("rsid", "")
    if not rsid:
        return JsonResponse({"code": 400, "msg": "缺少RSID"})

    try:
        # 1. 先查出当前这个人的关键关联键
        me = query_dict(
            "SELECT IDCard, SpouseID, fatherID, motherID FROM B_population WHERE RSID = ?",
            (rsid,),
            db_alias=DB,
        )
        if not me:
            return JsonResponse({"code": 404, "msg": "人员不存在"})

        idcard = me[0]["IDCard"]
        spouse = me[0]["SpouseID"] or ""
        father = me[0]["fatherID"] or ""
        mother = me[0]["motherID"] or ""

        if not idcard or len(idcard) != 18:
            return JsonResponse({"code": 0, "data": []})

        # 2. 用 UNION ALL 查出全套关系，并 JOIN 行政区划表
        sql = """
            SELECT p.RSID, '本人' AS 关系, p.Name AS 姓名, p.Gender AS 性别, p.IDCard AS 身份证号, 
                   p.BirthDate AS 出生时间, p.DeathDate AS 死亡时间, p.Nation AS 民族,
                   p.PersonStatus AS 人员状态, p.Education AS 文化程度,
                   t.short_name AS 所属乡镇, v.short_name AS 所属村居,
                   p.HomeAddress AS 家庭住址, p.WorkUnit AS 工作单位, p.Telephone AS 联系电话, 1 AS SortOrder
            FROM B_population p
            LEFT JOIN B_region t ON p.town_id = t.id
            LEFT JOIN B_region v ON p.village_id = v.id
            WHERE p.IDCard = ?
            
            UNION ALL
            
            SELECT p.RSID, '配偶' AS 关系, p.Name, p.Gender, p.IDCard, p.BirthDate, p.DeathDate, p.Nation, 
                   p.PersonStatus, p.Education, t.short_name, v.short_name, p.HomeAddress, p.WorkUnit, p.Telephone, 2
            FROM B_population p
            LEFT JOIN B_region t ON p.town_id = t.id
            LEFT JOIN B_region v ON p.village_id = v.id
            WHERE p.IDCard = ? AND ? != ''
            
            UNION ALL
            
            SELECT p.RSID, '子女' AS 关系, p.Name, p.Gender, p.IDCard, p.BirthDate, p.DeathDate, p.Nation, 
                   p.PersonStatus, p.Education, t.short_name, v.short_name, p.HomeAddress, p.WorkUnit, p.Telephone, 3
            FROM B_population p
            LEFT JOIN B_region t ON p.town_id = t.id
            LEFT JOIN B_region v ON p.village_id = v.id
            WHERE (p.fatherID = ? OR p.motherID = ?)
            
            UNION ALL
            
            SELECT p.RSID, '父母' AS 关系, p.Name, p.Gender, p.IDCard, p.BirthDate, p.DeathDate, p.Nation, 
                   p.PersonStatus, p.Education, t.short_name, v.short_name, p.HomeAddress, p.WorkUnit, p.Telephone, 4
            FROM B_population p
            LEFT JOIN B_region t ON p.town_id = t.id
            LEFT JOIN B_region v ON p.village_id = v.id
            WHERE p.IDCard IN (?, ?)
            
            UNION ALL
            
            SELECT p.RSID, '兄弟姐妹' AS 关系, p.Name, p.Gender, p.IDCard, p.BirthDate, p.DeathDate, p.Nation, 
                   p.PersonStatus, p.Education, t.short_name, v.short_name, p.HomeAddress, p.WorkUnit, p.Telephone, 5
            FROM B_population p
            LEFT JOIN B_region t ON p.town_id = t.id
            LEFT JOIN B_region v ON p.village_id = v.id
            WHERE ((p.fatherID = ? AND p.fatherID != '') OR (p.motherID = ? AND p.motherID != '')) 
              AND p.IDCard != ?
            
            ORDER BY SortOrder
        """

        params = (
            idcard,
            spouse,
            spouse,
            idcard,
            idcard,
            father,
            mother,
            father,
            mother,
            idcard,
        )

        rows = query_dict(sql, params, db_alias=DB)

        # 处理日期格式和区划拼接
        for r in rows:
            if r["出生时间"]:
                r["出生时间"] = str(r["出生时间"])[:10]
            else:
                r["出生时间"] = ""
            if r["死亡时间"]:
                r["死亡时间"] = str(r["死亡时间"])[:10]
            else:
                r["死亡时间"] = ""

            # 拼接所属区划
            t_name = r["所属乡镇"] or ""
            v_name = r["所属村居"] or ""
            if t_name and v_name:
                r["所属区划"] = f"{t_name} / {v_name}"
            elif t_name:
                r["所属区划"] = t_name
            else:
                r["所属区划"] = ""

        return JsonResponse({"code": 0, "data": rows})
    except Exception as e:
        logger.error(f"家庭查询失败: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})
