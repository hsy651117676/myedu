# -*- coding: utf-8 -*-
"""
this: myedu/main/views/population/_person_query.py
人员列表公共查询（被 person_base_edit / person_query / person_key_edit 复用）

对外：
  query_person_list(request, select_fields, post_process=None) -> JsonResponse
"""

import datetime
import hashlib

from main.cache import redis_cache as cache
from django.http import JsonResponse
from main.utils import query_dict

DB = "POPULATION_DB"

# 区划浏览列表缓存 TTL（秒）。人口台账数据基本不变，走 TTL 自动过期，不做主动清除。
_LIST_REGION_CACHE_TTL = 300
_LIST_REGION_CACHE_PREFIX = "pq:list:region:"

# 区划子树 id 集合缓存（3 级县用）。区划树基本不变。
_SUBTREE_CACHE_PREFIX = "pq:subtree:"
_SUBTREE_CACHE_TTL = 3600


def _load_subtree_ids(rid):
    """
    返回该区划及其所有子孙的 id 列表（递归 CTE，结果缓存）。
    只用于 3 级（县）——1/2 级子树过大，不走这里。
    区划不存在或子树为空时返回 []，空列表同样缓存，避免反复递归查询。
    """
    cache_key = f"{_SUBTREE_CACHE_PREFIX}{rid}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    rows = query_dict(
        "WITH RegionTree AS ("
        "  SELECT id FROM B_region WHERE id = ?"
        "  UNION ALL"
        "  SELECT r.id FROM B_region r INNER JOIN RegionTree t ON r.pid = t.id"
        ") SELECT id FROM RegionTree",
        (rid,),
        db_alias=DB,
    )
    ids = [r["id"] for r in rows]
    cache.set(cache_key, ids, _SUBTREE_CACHE_TTL)
    return ids


def build_region_filter(region_id, region_level, alias="p"):
    """
    返回 (sql片段, params)；参数非法返回 (None, None)
    规则：
      - level=5：仅本级落村
      - level=4：本级落镇 + 下辖村
      - level=3：本级落县 + 下辖镇/村（子树 id 走缓存列表，见 _load_subtree_ids）
    1/2 级不走这里（在 query_person_list 里走 summary 分支）。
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
        # 镇本级 + 其下村居。同一列 region_id 的 OR，SQL Server 可做 OR 展开走 seek。
        return (
            f" AND ({alias}.region_id = ?"
            f" OR {alias}.region_id IN (SELECT id FROM B_region WHERE pid = ?))",
            [rid, rid],
        )
    if lvl == 3:
        # 县子树：本级 + 下辖镇 + 下辖村。
        # 子树 id 集合缓存（区划树基本不变），拼成 IN (?, ?, ...) 走 seek。
        # 县下村庄数量几百~几千，未超 SQL Server 2100 参数上限。
        ids = _load_subtree_ids(rid)
        if not ids:
            # 区划不存在或子树为空：返回恒假条件，明确空结果。
            # 不能返回 ""（空片段 = 不过滤 = 全表 118 万）。
            return " AND 1=0", []
        placeholders = ",".join("?" * len(ids))
        return f" AND {alias}.region_id IN ({placeholders})", ids
    return "", []


def build_common_filters(request):
    # ----- 查询条件，分两路 -----
    # 第一路（关键词）：
    #  - 身份证号有值 → 只按身份证精确匹配，忽略姓名、地址；
    #  - 身份证号为空 → 姓名、地址模糊查询（二者 OR，任一命中）；
    #  - 进入关键词路时不走区划过滤（与区划互斥）。
    # 第二路（区划）：三个条件都没值时，才按区划过滤。
    idcard = request.GET.get("idCard", "").strip()
    name = request.GET.get("name", "").strip()
    address = request.GET.get("address", "").strip()
    is_unmatched_raw = request.GET.get("is_unmatched")
    is_unmatched = is_unmatched_raw == "1"
    is_matched = is_unmatched_raw == "0"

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
    else:
        # 前端两个页签都会带 is_unmatched：matched 传 "0"。
        # 之前只判断了 == "1"，matched 页签等于没有任何过滤，
        # 列表把全部百万人当成"已匹配"返回（实际应为 111 万）。
        if is_matched:
            where += " AND p.region_id IS NOT NULL"
        if not has_keyword:
            # 三个条件都没值：走区划过滤
            region_sql, region_params = build_region_filter(
                request.GET.get("region_id"),
                request.GET.get("region_level"),
            )
            if region_sql is None:
                return None, None, JsonResponse({"code": 400, "msg": "区划参数错误"})
            where += region_sql
            params.extend(region_params)

    # ----- 无任何有效过滤条件 → 不查库，直接空返回 -----
    # 场景：首次进入页面、重置后、清空条件后点查询、点 1~2 级区划
    # （前端 1~2 级已不发请求，此处为后端兜底）。
    # 否则 COUNT(*) 会返回全表百万，首页 30 条 ORDER BY RSID DESC
    # 全表分页纯属浪费。
    region_id_raw = (request.GET.get("region_id") or "").strip()
    if not has_keyword and not region_id_raw and not is_unmatched and not is_matched:
        return (
            None,
            None,
            JsonResponse(
                {"code": 0, "data": [], "total": 0, "empty_reason": "no_filter"}
            ),
        )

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

    # ----- 1~2 级（省/市）：只回区划树上维护的人数，不查人员表 -----
    # 3 级（县）改为走明细：县下村庄数量可控，子树 id 缓存后 IN 查询走 seek。
    # 1/2 级若去人员表做子树统计，需要对 118 万行逐节点 seek，代价不可控。
    if (
        region_id
        and region_level in ("1", "2")
        and not is_unmatched
        and not (idcard or name or address)
    ):
        try:
            rid = int(region_id)
        except (TypeError, ValueError):
            return JsonResponse({"code": 400, "msg": "区划参数错误"})
        tree_key = f"{_LIST_REGION_CACHE_PREFIX}tree:{rid}"
        cached = cache.get(tree_key)
        if cached is not None:
            return JsonResponse(cached)
        rows = query_dict(
            "SELECT resident_pop AS total FROM B_region WHERE id = ?",
            (rid,),
            db_alias=DB,
        )
        total = (rows[0]["total"] or 0) if rows else 0
        payload = {"code": 0, "data": [], "total": total, "summary_only": True}
        cache.set(tree_key, payload, 300)
        return JsonResponse(payload)

    # ----- 区划不存在/子树为空短路：不进 COUNT -----
    # build_region_filter 对不存在的 3 级区划返回 " AND 1=0"，
    # 这里识别后直接空返回，避免有人循环传随机 region_id 反复 COUNT。
    if region_id and not (idcard or name or address) and not is_unmatched:
        if "1=0" in where:
            payload = {
                "code": 0,
                "data": [],
                "total": 0,
                "empty_reason": "region_not_found",
            }
            # 短 TTL 缓存该结论，防止随机 id 循环打库。
            cache.set(
                f"{_LIST_REGION_CACHE_PREFIX}empty:{region_id}:{region_level}",
                payload,
                120,
            )
            return JsonResponse(payload)

    cache_key = None
    if not (idcard or name or address) and region_id and not is_unmatched:
        cache_key = (
            f"{_LIST_REGION_CACHE_PREFIX}{region_id}:{region_level}:{page}:{size}"
        )
        cached = cache.get(cache_key)
        if cached is not None:
            return JsonResponse(cached)

    offset = (page - 1) * size

    count_key = None
    if not (idcard or name or address):
        key_src = where + "|" + repr(sorted(params))
        count_key = "pq:count:" + hashlib.md5(key_src.encode("utf-8")).hexdigest()

    try:
        total = cache.get(count_key) if count_key else None
        if total is None:
            total = query_dict(
                f"SELECT COUNT(*) AS total FROM B_population p {where}",
                tuple(params),
                db_alias=DB,
            )[0]["total"]
            if count_key:
                cache.set(count_key, total, 120)

        data_sql = f"""
            SELECT {select_fields},
                   r.name_all AS region_full_name
            FROM B_population p
            LEFT JOIN B_region r ON p.region_id = r.id
            {where}
            ORDER BY p.RSID DESC
            OFFSET ? ROWS FETCH NEXT ? ROWS ONLY
        """
        # 该区划下无人时，优化器会因 row goal 选择"顺着聚集索引全表扫描"
        # （实测 11355 页，约 6 秒）；关掉 row goal 后强制走 region_id 索引 seek（4 页）。
        # 低版本 SQL Server 不认这个 hint 时自动退回原写法。
        rows = None
        for suffix in (
            "\n  OPTION (USE HINT('DISABLE_OPTIMIZER_ROWGOAL'))",
            "",
        ):
            try:
                rows = query_dict(
                    data_sql + suffix, tuple(params + [offset, size]), db_alias=DB
                )
                break
            except Exception:
                if not suffix:
                    raise
        if post_process:
            rows = post_process(rows) or rows

        # 给行补 region_path（id 数组），供前端级联回填使用。
        # 只有 SELECT 里带了 region_id 的调用方才有意义（person_base_edit 的 LIST_FIELDS 有）。
        # 函数内 import 规避循环导入。
        try:
            from main.views.components.region_tree import _build_path_map

            rids = [r.get("region_id") for r in rows if r.get("region_id")]
            if rids:
                pmap = _build_path_map(rids)
                for r in rows:
                    rid = r.get("region_id")
                    r["region_path"] = pmap.get(int(rid), []) if rid else []
            else:
                for r in rows:
                    r["region_path"] = []
        except Exception:
            for r in rows:
                r.setdefault("region_path", [])

        payload = {"code": 0, "data": rows, "total": total}

        if cache_key is not None:
            # 归一后再写缓存，保证可序列化；cached 命中时直接返回原始 payload。
            # total=0 / data=[] 同样写入，避免空结果反复打库（不穿透）。
            cache.set(
                cache_key,
                {"code": 0, "data": _normalize_rows(rows), "total": total},
                _LIST_REGION_CACHE_TTL,
            )

        return JsonResponse(payload)
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})
