"""
人员搜索组件 API
this:myedu/main/views/components/person_search.py
note：
"""

import logging
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from main.cache import redis_cache as cache
from main.utils import _get_conn

logger = logging.getLogger(__name__)


@login_required
def person_search_api(request):
    keyword = request.GET.get("keyword", "").strip()
    if not keyword:
        return JsonResponse({"code": 400, "msg": "缺少关键词"})

    page = int(request.GET.get("page", 1))
    page_size = min(int(request.GET.get("pageSize", 30)), 200)
    offset = (page - 1) * page_size
    is_pinyin = keyword.isalpha() and all(ord(c) < 128 for c in keyword)

    cache_key = f"person_search:{keyword}:{page}:{page_size}"
    cached = cache.get(cache_key)
    if cached:
        return JsonResponse(
            {
                "code": 0,
                "data": cached["data"],
                "total": cached["total"],
                "page": page,
                "pageSize": page_size,
            }
        )

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()

        like = f"%{keyword}%"

        if is_pinyin:
            # 拼音搜索：只查 STRXMPY
            cursor.execute(
                "SELECT COUNT(*) FROM RS_INFO r WHERE r.STRXMPY LIKE ?",
                [like],
            )
            total = cursor.fetchone()[0]

            cursor.execute(
                """SELECT r.RSID, r.XM AS 姓名, r.RYBH AS 档案编号, r.CSNY, r.WORKTIME,
                          ISNULL(d.BMMC, '') AS 单位名称
                   FROM RS_INFO r
                   LEFT JOIN USERS_DEPARTMENT ud ON r.RSID = ud.RSID
                   LEFT JOIN DEPART d ON ud.DEPARTMENTID = d.BM
                   WHERE r.STRXMPY LIKE ?
                   ORDER BY r.RYBH, r.RSID
                   OFFSET ? ROWS FETCH NEXT ? ROWS ONLY""",
                [like, offset, page_size],
            )
        else:
            # 中文搜索：按姓名
            cursor.execute(
                "SELECT COUNT(*) FROM RS_INFO r WHERE r.XM LIKE ?",
                [like],
            )
            total = cursor.fetchone()[0]

            cursor.execute(
                """SELECT r.RSID, r.XM AS 姓名, r.RYBH AS 档案编号, r.CSNY, r.WORKTIME,
                          ISNULL(d.BMMC, '') AS 单位名称
                   FROM RS_INFO r
                   LEFT JOIN USERS_DEPARTMENT ud ON r.RSID = ud.RSID
                   LEFT JOIN DEPART d ON ud.DEPARTMENTID = d.BM
                   WHERE r.XM LIKE ?
                   ORDER BY r.RYBH, r.RSID
                   OFFSET ? ROWS FETCH NEXT ? ROWS ONLY""",
                [like, offset, page_size],
            )

        cols = [col[0] for col in cursor.description]
        rows = [dict(zip(cols, r)) for r in cursor.fetchall()]
        cursor.close()

        results = []
        for r in rows:
            results.append(
                {
                    "rsid": str(r["RSID"]),
                    "displayName": r.get("姓名", "未知"),
                    "unitName": r.get("单位名称", ""),
                    "archiveNo": r.get("档案编号", ""),
                    "csny": r.get("CSNY", "") or "",
                    "worktime": r.get("WORKTIME", "") or "",
                    "matchType": "拼音匹配" if is_pinyin else "",
                }
            )

        cache.set(cache_key, {"data": results, "total": total}, 300)

        return JsonResponse(
            {
                "code": 0,
                "data": results,
                "total": total,
                "page": page,
                "pageSize": page_size,
            }
        )
    except Exception as e:
        logger.error(f"搜索失败: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()
