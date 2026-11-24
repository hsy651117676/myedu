# -*- coding: utf-8 -*-
"""
this: myedu/main/views/population/_person_query.py
人员列表公共查询（被 person_base_edit / person_query / person_key_edit 复用）

对外：
  query_person_list(request, select_fields, post_process=None) -> JsonResponse
"""

import datetime

from django.core.cache import cache
from django.http import JsonResponse
from main.utils import query_dict

DB = "POPULATION_DB"

# 区划浏览列表缓存 TTL（秒）。人口台账数据基本不变，走 TTL 自动过期，不做主动清除。
_LIST_REGION_CACHE_TTL = 300
_LIST_REGION_CACHE_PREFIX = "pq:list:region:"


def build_region_filter(region_id, region_level, alias="p"):
    """
    返回 (sql片段, params)；参数非法返回 (None, None)
    规则：
      - level=5：仅本级落村
      - level=4：本级落镇 + 下辖村
    """
    if not region_id:
        return "", []
    try:
        rid = int(region_id)
    except (TypeError, ValueError):
        return None, None
    try:
        lvl = int(region_level) if region_level else None
    except (TypeError, ValueError):
        lvl = None

    if lvl == 5:
        return f" AND {alias}.region_id = ? AND {alias}.region_level = 5", [rid]
    if lvl == 4:
        return (
            f" AND (({alias}.region_level = 4 AND {alias}.region_id = ?)"
            f" OR ({alias}.region_level = 5 AND {alias}.region_id IN"
            f"  (SELECT id FROM B_region WHERE pid = ?)))",
            [rid, rid],
        )
    return "", []


def build_common_filters(request):
    # ----- 查询条件，分两路 -----
    # 第一路（关键词）：
    #   - 身份证号有值 → 只按身份证精确匹配，忽略姓名、地址；
    #   - 身份证号为空 → 姓名、地址模糊查询（二者 OR，任一命中）；
    #   - 进入关键词路时不走区划过滤（与区划互斥）。
    # 第二路（区划）：三个条件都没值时，才按区划过滤。
    idcard = request.GET.get("idCard", "").strip()
    name = request.GET.get("name", "").strip()
    address = request.GET.get("address", "").strip()
    is_unmatched = request.GET.get("is_unmatched") == "1"

    where = "WHERE 1=1"
    params = []

    if idcard:
        # 身份证有值：精确匹配，姓名/地址不参与
        # IDCard 为 varchar(18)，pyodbc 默认把字符串绑成 nvarchar，
        # 列侧隐式转换会使索引失效退化为扫描；这里把参数显式转成 varchar(18)，
        # 列保持原样可走索引 Seek。
        where += " AND p.IDCard = CONVERT(varchar(18), ?)"
        params.append(idcard)
    elif name or address:
        # 身份证为空：姓名、地址模糊，二者 OR
        name_addr_clauses = []
        if name:
            name_addr_clauses.append("p.Name LIKE ?")
            params.append(f"%{name}%")
        if address:
            name_addr_clauses.append("p.HomeAddress LIKE ?")
            params.append(f"%{address}%")
        where += " AND (" + " OR ".join(name_addr_clauses) + ")"

    has_keyword = bool(idcard or name or address)

    if is_unmatched:
        where += " AND p.region_id IS NULL"
    elif not has_keyword:
        # 三个条件都没值：走区划过滤
        region_sql, region_params = build_region_filter(
            request.GET.get("region_id"),
            request.GET.get("region_level"),
        )
        if region_sql is None:
            return None, None, JsonResponse({"code": 400, "msg": "区划参数错误"})
        where += region_sql
        params.extend(region_params)

    return where, params, None


def parse_paging(request, default_size=20, max_size=200):
    try:
        page = max(1, int(request.GET.get("page", 1)))
        size = min(max_size, max(1, int(request.GET.get("pageSize", default_size))))
    except ValueError:
        return None, None
    return page, size


def trim_date_fields(rows, fields=("BirthDate", "DeathDate")):
    for r in rows:
        for f in fields:
            v = r.get(f)
            r[f] = str(v)[:10] if v else ""
    return rows


def calc_age(birth, death=None, status=None):
    if not birth:
        return ""
    try:
        if status == "死亡" and not death:
            return ""
        base = (
            datetime.date.fromisoformat(str(death)[:10])
            if death
            else datetime.date.today()
        )
        bd = datetime.date.fromisoformat(str(birth)[:10])
        age = base.year - bd.year
        if base < datetime.date(base.year, bd.month, bd.day):
            age -= 1
        return age
    except Exception:
        return ""


def _normalize_rows(rows):
    """
    缓存前把行内值归一为可序列化的原生类型：
    日期/datetime 转字符串，其余非原生类型转 str，避免 Redis 序列化/反序列化报错。
    """
    out = []
    for r in rows:
        item = {}
        for k, v in r.items():
            if v is None or isinstance(v, (str, int, float, bool)):
                item[k] = v
            elif isinstance(v, datetime.datetime):
                item[k] = str(v)
            elif isinstance(v, datetime.date):
                item[k] = v.isoformat()
            else:
                item[k] = str(v)
        out.append(item)
    return out


def query_person_list(request, select_fields, post_process=None):
    where, params, err = build_common_filters(request)
    if err:
        return err

    page, size = parse_paging(request)
    if page is None:
        return JsonResponse({"code": 400, "msg": "分页参数错误"})

    # ----- 仅区划浏览路进入缓存 -----
    # 条件：关键词（身份证/姓名/地址）全空、带 region_id、非未匹配分支。
    # 关键词路与未匹配分支每次实时查库。
    region_id = (request.GET.get("region_id") or "").strip()
    region_level = (request.GET.get("region_level") or "").strip()
    is_unmatched = request.GET.get("is_unmatched") == "1"
    idcard = (request.GET.get("idCard") or "").strip()
    name = (request.GET.get("name") or "").strip()
    address = (request.GET.get("address") or "").strip()

    cache_key = None
    if not (idcard or name or address) and region_id and not is_unmatched:
        cache_key = (
            f"{_LIST_REGION_CACHE_PREFIX}{region_id}:{region_level}:{page}:{size}"
        )
        cached = cache.get(cache_key)
        if cached is not None:
            return JsonResponse(cached)

    offset = (page - 1) * size
    try:
        total = query_dict(
            f"SELECT COUNT(*) AS total FROM B_population p {where}",
            tuple(params),
            db_alias=DB,
        )[0]["total"]

        data_sql = f"""
            SELECT {select_fields},
                   r.name_all AS region_full_name
            FROM B_population p
            LEFT JOIN B_region r ON p.region_id = r.id
            {where}
            ORDER BY p.RSID DESC
            OFFSET ? ROWS FETCH NEXT ? ROWS ONLY
        """
        rows = query_dict(data_sql, tuple(params + [offset, size]), db_alias=DB)
        if post_process:
            rows = post_process(rows) or rows

        payload = {"code": 0, "data": rows, "total": total}

        if cache_key is not None:
            # 归一后再写缓存，保证可序列化；cached 命中时直接返回原始 payload。
            cache.set(
                cache_key,
                {"code": 0, "data": _normalize_rows(rows), "total": total},
                _LIST_REGION_CACHE_TTL,
            )

        return JsonResponse(payload)
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})
