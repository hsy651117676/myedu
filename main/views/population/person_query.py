# -*- coding: utf-8 -*-
"""
this: myedu/main/views/population/person_query.py
html: myedu/templates/population/person_query.html
人员信息查询与家庭溯源
"""

import logging
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from main.cache import redis_cache as cache
from main.utils import query_dict
from ._person_query import query_person_list, calc_age, DB

logger = logging.getLogger(__name__)
_PQ_TTL = 300

LIST_FIELDS = """
    p.RSID, p.Name, p.IDCard, p.Gender, p.BirthDate, p.DeathDate,
    p.region_id, p.region_level, p.PersonStatus, p.HomeAddress
"""


def _post_process(rows):
    for r in rows:
        r["BirthDate"] = str(r["BirthDate"])[:10] if r["BirthDate"] else ""
        r["DeathDate"] = str(r["DeathDate"])[:10] if r["DeathDate"] else ""
        r["Age"] = calc_age(r["BirthDate"], r["DeathDate"], r["PersonStatus"])
    return rows


@login_required
def page(request):
    return render(request, "population/person_query.html")


@login_required
def list_api(request):
    return query_person_list(request, LIST_FIELDS, post_process=_post_process)


@login_required
def family_query_api(request):
    rsid = request.GET.get("rsid", "")
    if not rsid:
        return JsonResponse({"code": 400, "msg": "缺少RSID"})

    ck = f"pq:family:{rsid}"
    cached = cache.get(ck)
    if cached is not None:
        return JsonResponse(cached)

    try:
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

        # 身份证类列（IDCard/fatherID/motherID/SpouseID）均为 varchar(18)。
        # pyodbc 默认把 Python 字符串绑成 nvarchar，列侧隐式转换会使索引失效；
        # 这里在谓词上把参数显式 CONVERT 成 varchar(18)，列保持原样可走索引。
        # 类型对齐只作用于本条家庭 SQL，公共层 db_utils.py 不做绑定改动。
        sql = """
            WITH Relations AS (
                SELECT RSID, '本人' AS 关系, 1 AS SortOrder FROM B_population
                WHERE IDCard = CONVERT(varchar(18), ?)
                UNION ALL
                SELECT RSID, '配偶', 2 FROM B_population
                WHERE IDCard = CONVERT(varchar(18), ?) AND ? != ''
                UNION ALL
                SELECT RSID, '配偶', 2 FROM B_population
                WHERE SpouseID = CONVERT(varchar(18), ?) AND IDCard != CONVERT(varchar(18), ?)
                UNION ALL
                SELECT RSID, '配偶', 2 FROM B_population
                WHERE IDCard IN (
                    SELECT motherID FROM B_population WHERE fatherID = CONVERT(varchar(18), ?) AND ISNULL(motherID, '') != ''
                    UNION ALL
                    SELECT fatherID FROM B_population WHERE motherID = CONVERT(varchar(18), ?) AND ISNULL(fatherID, '') != ''
                ) AND IDCard != CONVERT(varchar(18), ?) AND IDCard != ISNULL(?, '')
                UNION ALL
                SELECT RSID, '子女', 3 FROM B_population WHERE fatherID = CONVERT(varchar(18), ?)
                UNION ALL
                SELECT RSID, '子女', 3 FROM B_population WHERE motherID = CONVERT(varchar(18), ?)
                UNION ALL
                SELECT RSID, '父母', 4 FROM B_population
                WHERE IDCard IN (CONVERT(varchar(18), ?), CONVERT(varchar(18), ?)) AND IDCard != ''
                UNION ALL
                SELECT RSID, '兄弟姐妹', 5 FROM B_population
                WHERE fatherID = CONVERT(varchar(18), ?) AND ISNULL(?, '') != '' AND IDCard != CONVERT(varchar(18), ?)
                UNION ALL
                SELECT RSID, '兄弟姐妹', 5 FROM B_population
                WHERE motherID = CONVERT(varchar(18), ?) AND ISNULL(?, '') != '' AND IDCard != CONVERT(varchar(18), ?)
            ),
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
                   r.name_all AS 所属区划,
                   p.fatherID AS 父亲身份证号, p.motherID AS 母亲身份证号,
                   p.SpouseID AS 配偶身份证号, p.Profile AS 简介,
                   p.UpdateTime AS 更新时间,
                   u.SortOrder
            FROM UniqueRelations u
            JOIN B_population p ON u.RSID = p.RSID
            LEFT JOIN B_region r ON p.region_id = r.id
            ORDER BY u.SortOrder, p.BirthDate
        """

        params = (
            idcard,  # 1  本人 WHERE IDCard = ?
            spouse,  # 2  配偶 WHERE IDCard = ?
            spouse,  # 3  配偶 AND ? != ''
            idcard,  # 4  配偶 WHERE SpouseID = ?
            idcard,  # 5  配偶 AND IDCard != ?
            idcard,  # 6  配偶子查询 WHERE fatherID = ?
            idcard,  # 7  配偶子查询 WHERE motherID = ?
            idcard,  # 8  配偶 AND IDCard != ?
            spouse,  # 9  配偶 AND IDCard != ISNULL(?, '')
            idcard,  # 10 子女 WHERE fatherID = ?
            idcard,  # 11 子女 WHERE motherID = ?
            father,  # 12 父母 WHERE IDCard IN (?, ?)
            mother,  # 13 父母 ...
            father,  # 14 兄弟姐妹 WHERE fatherID = ?
            father,  # 15 兄弟姐妹 AND ISNULL(?, '') != ''
            idcard,  # 16 兄弟姐妹 AND IDCard != ?
            mother,  # 17 兄弟姐妹 WHERE motherID = ?
            mother,  # 18 兄弟姐妹 AND ISNULL(?, '') != ''
            idcard,  # 19 兄弟姐妹 AND IDCard != ?
        )
        rows = query_dict(sql, params, db_alias=DB)

        for r in rows:
            r["出生时间"] = str(r["出生时间"])[:10] if r["出生时间"] else ""
            r["死亡时间"] = str(r["死亡时间"])[:10] if r["死亡时间"] else ""
            r["更新时间"] = str(r["更新时间"])[:19] if r["更新时间"] else ""
            r["所属区划"] = r["所属区划"] or ""

        payload = {"code": 0, "data": rows}
        cache.set(ck, payload, _PQ_TTL)
        return JsonResponse(payload)
    except Exception as e:
        logger.error(f"家庭查询失败: {e}", exc_info=True)
        return JsonResponse({"code": 500, "msg": str(e)})
