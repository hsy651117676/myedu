"""
this: myedu/main/views/population/person_query.py
html: myedu/templates/population/person_query.html
人员信息查询与家庭溯源视图
功能：支持多条件搜索人员、区划级联过滤、展示人员详细档案。通过 UNION ALL 拉取家庭关系。
"""

import logging
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from main.utils import query_dict

logger = logging.getLogger(__name__)
DB = "POPULATION_DB"


@login_required
def page(request):
    return render(request, "population/person_query.html")


@login_required
def list_api(request):
    name = request.GET.get("name", "").strip()
    idcard = request.GET.get("idCard", "").strip()
    address = request.GET.get("address", "").strip()

    town_id = request.GET.get("town_id")
    village_id = request.GET.get("village_id")
    region_id = request.GET.get("region_id")
    region_level = request.GET.get("region_level")

    try:
        page = max(1, int(request.GET.get("page", 1)))
        page_size = min(200, max(1, int(request.GET.get("pageSize", 30))))
    except ValueError:
        return JsonResponse({"code": 400, "msg": "分页参数错误"})

    where_clause = "WHERE 1=1"
    params = []

    # 区划过滤：村居 > 乡镇 > 县/市/省（按层级展开）
    if village_id:
        where_clause += " AND village_id = ?"
        params.append(int(village_id))
    elif town_id:
        where_clause += " AND town_id = ?"
        params.append(int(town_id))
    elif region_id and region_level:
        try:
            region_id = int(region_id)
            region_level = int(region_level)
        except ValueError:
            return JsonResponse({"code": 400, "msg": "区划参数错误"})
        if region_level == 3:  # 县级：下辖所有乡镇
            where_clause += " AND town_id IN (SELECT id FROM B_region WHERE pid = ?)"
            params.append(region_id)
        elif region_level == 2:  # 市级：下辖县级 → 乡镇
            where_clause += (
                " AND town_id IN (SELECT id FROM B_region WHERE pid IN "
                "(SELECT id FROM B_region WHERE pid = ?))"
            )
            params.append(region_id)
        elif region_level == 1:  # 省级：下辖市级 → 县级 → 乡镇
            where_clause += (
                " AND town_id IN (SELECT id FROM B_region WHERE pid IN "
                "(SELECT id FROM B_region WHERE pid IN "
                "(SELECT id FROM B_region WHERE pid = ?)))"
            )
            params.append(region_id)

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
            r["BirthDate"] = str(r["BirthDate"])[:10] if r["BirthDate"] else ""
            r["DeathDate"] = str(r["DeathDate"])[:10] if r["DeathDate"] else ""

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
        # 1. 先查目标人的关键字段（毫秒级）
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

        # 2. 核心查询：只用 RSID 找关系，最后一次性 JOIN 输出全字段
        sql = """
            WITH Relations AS (
                -- 本人
                SELECT RSID, '本人' AS 关系, 1 AS SortOrder FROM B_population WHERE IDCard = ?
                UNION ALL
                -- 配偶：现任指认
                SELECT RSID, '配偶', 2 FROM B_population WHERE IDCard = ? AND ? != ''
                UNION ALL
                -- 配偶：反指认本人
                SELECT RSID, '配偶', 2 FROM B_population WHERE SpouseID = ? AND IDCard != ?
                UNION ALL
                -- 配偶：共同子女反推
                SELECT RSID, '配偶', 2 FROM B_population 
                WHERE IDCard IN (
                    SELECT motherID FROM B_population WHERE fatherID = ? AND ISNULL(motherID, '') != ''
                    UNION ALL
                    SELECT fatherID FROM B_population WHERE motherID = ? AND ISNULL(fatherID, '') != ''
                ) AND IDCard != ? AND IDCard != ISNULL(?, '')
                UNION ALL
                -- 子女
                SELECT RSID, '子女', 3 FROM B_population WHERE fatherID = ?
                UNION ALL
                SELECT RSID, '子女', 3 FROM B_population WHERE motherID = ?
                UNION ALL
                -- 父母
                SELECT RSID, '父母', 4 FROM B_population WHERE IDCard IN (?, ?) AND IDCard != ''
                UNION ALL
                -- 兄弟姐妹
                SELECT RSID, '兄弟姐妹', 5 FROM B_population WHERE fatherID = ? AND ISNULL(?, '') != '' AND IDCard != ?
                UNION ALL
                SELECT RSID, '兄弟姐妹', 5 FROM B_population WHERE motherID = ? AND ISNULL(?, '') != '' AND IDCard != ?
            ),
            -- 去重（极端情况下某人既是配偶又是兄妹）
            UniqueRelations AS (
                SELECT RSID, 关系, MIN(SortOrder) AS SortOrder
                FROM Relations
                GROUP BY RSID, 关系
            )
            SELECT p.RSID, u.关系,
                   p.Name AS 姓名, p.FormerName AS 曾用名, p.Gender AS 性别, p.Nation AS 民族,
                   p.BirthDate AS 出生时间, p.DeathDate AS 死亡时间, p.IDCard AS 身份证号,
                   p.PersonStatus AS 人员状态, p.Education AS 文化程度,
                   p.MaritalStatus AS 婚姻状况, p.PoliticalStatus AS 政治面貌,
                   p.MilitaryStatus AS 兵役状况, p.Occupation AS 职业,
                   p.WorkUnit AS 工作单位, p.Telephone AS 联系电话,
                   p.HomeAddress AS 家庭住址,
                   t.short_name AS 所属乡镇, v.short_name AS 所属村居,
                   p.fatherID AS 父亲身份证号, p.motherID AS 母亲身份证号,
                   p.SpouseID AS 配偶身份证号, p.Profile AS 简介,
                   p.UpdateTime AS 更新时间,
                   u.SortOrder
            FROM UniqueRelations u
            JOIN B_population p ON u.RSID = p.RSID
            LEFT JOIN B_region t ON p.town_id = t.id
            LEFT JOIN B_region v ON p.village_id = v.id
            ORDER BY u.SortOrder, p.BirthDate
        """

        # 3. 参数严格按顺序对应
        params = (
            idcard,  # 本人
            spouse,
            spouse,  # 配偶：本人指他
            idcard,
            idcard,  # 配偶：反指认
            idcard,
            idcard,
            idcard,
            spouse,  # 配偶：共同子女
            idcard,  # 子女：父
            idcard,  # 子女：母
            father,
            mother,  # 父母
            father,
            father,
            idcard,  # 兄弟姐妹：同父
            mother,
            mother,
            idcard,  # 兄弟姐妹：同母
        )

        rows = query_dict(sql, params, db_alias=DB)

        # 4. 格式化日期与区划字段
        for r in rows:
            r["出生时间"] = str(r["出生时间"])[:10] if r["出生时间"] else ""
            r["死亡时间"] = str(r["死亡时间"])[:10] if r["死亡时间"] else ""
            r["更新时间"] = str(r["更新时间"])[:19] if r["更新时间"] else ""

            t_name = r["所属乡镇"] or ""
            v_name = r["所属村居"] or ""
            r["所属区划"] = (
                f"{t_name} / {v_name}" if (t_name and v_name) else (t_name or "")
            )

        return JsonResponse({"code": 0, "data": rows})
    except Exception as e:
        logger.error(f"家庭查询失败: {e}", exc_info=True)
        return JsonResponse({"code": 500, "msg": str(e)})
