# dictquery.py
# 字典查询：5 种查法（拼音 / 简体部首 / 繁体部首 / 康熙查字法 / 笔画）+ 字详情
#
# 数据来源：kxdicts.db 导入到 MySQL 的 7 张 kx_ 表
#   kx_pinyin / kx_jt_bushuo / kx_ft_bushou / kx_wuxing / kx_kxindex / kx_hanzi / kx_dicts
#
# 三级钻取，和原 Android 版一致：
#   第一级 索引（字母 / 笔画数 / 地支分组）
#   第二级 条目（音节 / 部首 / 康熙部首 / 五行）
#   第三级 字
#
# 只读，不写库；页面和接口都不要求登录（工具菜单本身在后端已受控）

from django.db import connection
from django.http import JsonResponse
from django.shortcuts import render

# 五种查法的元信息
METHODS = {
    "py": {"name": "拼音", "hint": "先选首字母，再选音节"},
    "jt": {"name": "简体部首", "hint": "按简体部首的笔画数选"},
    "ft": {"name": "繁体部首", "hint": "按繁体部首的笔画数选"},
    "kx": {"name": "康熙查字法", "hint": "按地支分组选部首"},
    "bh": {"name": "笔画", "hint": "按康熙笔画 + 五行选字"},
}

DICT_COLS = "id, word, word1, kangxi, xinhua, zhonghua, kxindex"


def _rows(cursor):
    return cursor.fetchall()


def _err(msg, code=400):
    return JsonResponse({"code": code, "msg": msg})


def _method(request):
    method = (request.GET.get("method") or "py").strip()
    if method not in METHODS:
        method = "py"
    return method


# ------------------------------------------------------------------ 页面


def dict_page(request):
    return render(request, "tools/dict_query.html")


# ------------------------------------------------------------------ 第一级


def index_api(request):
    method = _method(request)
    items = []
    with connection.cursor() as cursor:
        if method == "py":
            cursor.execute(
                "SELECT DISTINCT first FROM kx_pinyin "
                "WHERE first IS NOT NULL AND first <> '' ORDER BY first"
            )
            for (first,) in _rows(cursor):
                items.append({"key": first, "label": first.upper(), "count": None})
        elif method in ("jt", "ft"):
            table = "kx_jt_bushuo" if method == "jt" else "kx_ft_bushou"
            cursor.execute(
                "SELECT bihua, COUNT(*) FROM %s WHERE bihua IS NOT NULL AND bihua > 0 "
                "GROUP BY bihua ORDER BY bihua" % table
            )
            for bihua, cnt in _rows(cursor):
                items.append({"key": str(bihua), "label": "%d画部首" % bihua, "count": cnt})
        elif method == "kx":
            cursor.execute(
                "SELECT zj_index, COALESCE(MAX(zj_name), ''), COUNT(*) "
                "FROM kx_kxindex WHERE zj_index IS NOT NULL "
                "GROUP BY zj_index ORDER BY zj_index"
            )
            for zj, zj_name, cnt in _rows(cursor):
                label = zj_name or ("%s组" % zj)
                items.append({"key": str(zj), "label": label, "count": cnt})
        else:  # bh
            cursor.execute(
                "SELECT kx_bihua, COUNT(*) FROM kx_hanzi "
                "WHERE kx_bihua IS NOT NULL GROUP BY kx_bihua ORDER BY kx_bihua"
            )
            for bihua, cnt in _rows(cursor):
                items.append({"key": str(bihua), "label": "%d画" % bihua, "count": cnt})

    return JsonResponse({"code": 0, "data": {"method": method, "items": items}})


# ------------------------------------------------------------------ 第二级


def second_api(request):
    method = _method(request)
    key = (request.GET.get("key") or "").strip()
    if not key:
        return _err("缺少索引参数")

    items = []
    with connection.cursor() as cursor:
        if method == "py":
            cursor.execute(
                "SELECT id, name, zhuyun FROM kx_pinyin WHERE first = %s ORDER BY id", [key]
            )
            for pid, name, zhuyun in _rows(cursor):
                items.append({"id": pid, "label": name or "", "hint": zhuyun or ""})
        elif method in ("jt", "ft"):
            table = "kx_jt_bushuo" if method == "jt" else "kx_ft_bushou"
            cursor.execute(
                "SELECT id, name FROM %s WHERE bihua = %%s ORDER BY id" % table, [key]
            )
            for bid, name in _rows(cursor):
                items.append({"id": bid, "label": name or "", "hint": ""})
        elif method == "kx":
            cursor.execute(
                "SELECT kx_index, bushou FROM kx_kxindex WHERE zj_index = %s ORDER BY kx_index",
                [key],
            )
            for kx_index, bushou in _rows(cursor):
                items.append({"id": kx_index, "label": bushou or "", "hint": ""})
        else:  # bh -> 五行
            cursor.execute(
                "SELECT w.id, w.name FROM kx_wuxing w WHERE EXISTS ("
                "  SELECT 1 FROM kx_hanzi h WHERE h.kx_bihua = %s AND h.wuxing_id = w.id"
                ") ORDER BY w.id",
                [key],
            )
            for wid, name in _rows(cursor):
                items.append({"id": wid, "label": name or "", "hint": ""})

    return JsonResponse({"code": 0, "data": {"method": method, "key": key, "items": items}})


# ------------------------------------------------------------------ 第三级


def words_api(request):
    method = _method(request)
    key = (request.GET.get("key") or "").strip()
    sub = (request.GET.get("sub") or "").strip()
    if not key or not sub:
        return _err("缺少参数")

    items = []
    with connection.cursor() as cursor:
        if method == "py":
            cursor.execute(
                "SELECT hanzi, pinyin FROM kx_hanzi WHERE pyid = %s ORDER BY hanzi", [sub]
            )
            for hanzi, pinyin in _rows(cursor):
                items.append({"word": hanzi, "pinyin": pinyin or ""})
        elif method in ("jt", "ft"):
            col = "jt_bushou_id" if method == "jt" else "ft_bushou_id"
            cursor.execute(
                "SELECT hanzi, pinyin FROM kx_hanzi WHERE %s = %%s ORDER BY hanzi" % col,
                [sub],
            )
            for hanzi, pinyin in _rows(cursor):
                items.append({"word": hanzi, "pinyin": pinyin or ""})
        elif method == "kx":
            cursor.execute(
                "SELECT id, word FROM kx_dicts WHERE kxindex = %s ORDER BY word", [sub]
            )
            for did, word in _rows(cursor):
                items.append({"word": word or "", "pinyin": "", "id": did})
        else:  # bh
            cursor.execute(
                "SELECT hanzi, pinyin FROM kx_hanzi WHERE kx_bihua = %s AND wuxing_id = %s "
                "ORDER BY hanzi",
                [key, sub],
            )
            for hanzi, pinyin in _rows(cursor):
                items.append({"word": hanzi, "pinyin": pinyin or ""})

    return JsonResponse({"code": 0, "data": {"method": method, "items": items}})


# ------------------------------------------------------------------ 详情


def _split_pinyin(text):
    if not text:
        return []
    raw = text.replace("\u3000", " ").replace("、", " ")
    return [p for p in raw.split() if p]


def detail_api(request):
    word = (request.GET.get("word") or "").strip()
    if not word:
        return _err("缺少字")

    result = {"word": word, "found": False}
    with connection.cursor() as cursor:
        # 字头：先精确匹配，再退回「简繁异补充」包含匹配
        cursor.execute("SELECT %s FROM kx_dicts WHERE word = %%s LIMIT 1" % DICT_COLS, [word])
        row = cursor.fetchone()
        match_type = "word"
        if not row:
            cursor.execute(
                "SELECT %s FROM kx_dicts WHERE word1 LIKE %%s LIMIT 1" % DICT_COLS,
                ["%" + word + "%"],
            )
            row = cursor.fetchone()
            match_type = "word1"

        if row:
            result["found"] = True
            (did, dword, word1, kangxi, xinhua, zhonghua, kxindex) = row
            result.update({
                "dict_id": did,
                "dict_word": dword,
                "word1": word1 or "",
                "kangxi": kangxi or "",
                "xinhua": xinhua or "",
                "zhonghua": zhonghua or "",
                "match_type": match_type,
            })

            # 该字头所属的康熙部首与卷次
            cursor.execute(
                "SELECT bushou, volume FROM kx_kxindex WHERE kx_index = %s LIMIT 1", [kxindex]
            )
            kx_row = cursor.fetchone()
            if kx_row:
                result["kx_bushou"] = kx_row[0] or ""
                result["kx_volume"] = kx_row[1] or ""

        # 字形信息（拼音 / 笔画 / 五行 / 五笔 / 部首）
        cursor.execute(
            "SELECT h.hanzi, h.pinyin, h.jt_zongbihua, h.kx_bihua, h.kx_hanzi, "
            "       h.shurufa_wubi86, w.name, jt.name, ft.name "
            "FROM kx_hanzi h "
            "LEFT JOIN kx_wuxing w ON w.id = h.wuxing_id "
            "LEFT JOIN kx_jt_bushuo jt ON jt.id = h.jt_bushou_id "
            "LEFT JOIN kx_ft_bushou ft ON ft.id = h.ft_bushou_id "
            "WHERE h.hanzi = %s LIMIT 1",
            [word],
        )
        hz = cursor.fetchone()
        if hz:
            result["found"] = True
            result.update({
                "hanzi": hz[0] or "",
                "pinyin": hz[1] or "",
                "pinyin_list": _split_pinyin(hz[1]),
                "jt_zongbihua": hz[2],
                "kx_bihua": hz[3],
                "kx_hanzi": hz[4] or "",
                "wubi": hz[5] or "",
                "wuxing": hz[6] or "",
                "jt_bushou": hz[7] or "",
                "ft_bushou": hz[8] or "",
            })

    if not result["found"]:
        return JsonResponse({"code": 0, "data": {"word": word, "found": False,
                                                "msg": "字典里没有这个字"}})
    return JsonResponse({"code": 0, "data": result})


# ------------------------------------------------------------------ 搜索字头


def search_api(request):
    q = (request.GET.get("q") or "").strip()
    if not q:
        return JsonResponse({"code": 0, "data": {"items": []}})

    items = []
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT word FROM kx_dicts WHERE word = %s LIMIT 1", [q]
        )
        for (word,) in cursor.fetchall():
            items.append({"word": word or q})
        if not items:
            cursor.execute(
                "SELECT word FROM kx_dicts WHERE word1 LIKE %s ORDER BY word LIMIT 30",
                ["%" + q + "%"],
            )
            for (word,) in cursor.fetchall():
                items.append({"word": word or ""})
        if not items:
            cursor.execute(
                "SELECT hanzi FROM kx_hanzi WHERE hanzi LIKE %s ORDER BY hanzi LIMIT 30",
                ["%" + q + "%"],
            )
            for (hanzi,) in cursor.fetchall():
                items.append({"word": hanzi or ""})

    return JsonResponse({"code": 0, "data": {"items": items}})
