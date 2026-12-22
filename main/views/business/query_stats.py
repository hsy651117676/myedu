"""
查借阅统计 —— 四类业务各自独立（借阅 / 查阅 / 接收 / 转递）
this: main/views/business/query_stats.py
html: templates/business/query_stats.html
mssql: YW_DAJY(借阅) · YW_CYDA(查阅) · YW_JSDA(接收) · YW_DAZD(转递)
route: /business/query/<biz>/                       页面（biz = borrow/look/receive/transfer）
       /business/api/query/<biz>/stats/             概览 + 年度 + 单位 + 理由（含月度，供二级下钻）
       /business/api/query/<biz>/detail/            明细分页（支持年度/月份/单位/理由下钻）
       /business/api/query/<biz>/export-summary/    导出汇总
       /business/api/query/<biz>/export-detail/     导出名单（全量明细）
permission: @archive_perm_required
note:
- 四类业务共用一套视图与模板，差异全在 TABLE_CONFIG 里，加一类只加配置。
- 页面可视化：年度（次数柱 + 人数线）、单位 Top10（横向条）、理由（饼图）；点图即下钻。
- 两个导出入口都跟随"当前筛选 + 当前下钻"，导出和屏幕上看到的必须是同一批数据。
- 汇总导出给全量单位和理由（页面只显示 Top10），明细导出不分页。
"""

import logging
from datetime import datetime
from urllib.parse import quote

from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import render

from main.utils import _get_conn
from main.utils.decorators import archive_perm_required
from main.views.business.query_stats_excel import (
    generate_detail_excel,
    generate_summary_excel,
)

logger = logging.getLogger(__name__)

# 四个业务表配置
TABLE_CONFIG = {
    "borrow": {
        "label": "借阅",
        "table": "YW_DAJY",
        "date_field": "JYRQ",
        "unit_field": "JYDW",
        "reason_field": "JYLY",
        "count_field": "XH",
        "person_name_field": "BJYRXM",
        "person_id_field": "DHHM",
        "columns": [
            "ID",
            "JYRQ",
            "JYR",
            "JYDW",
            "JYLY",
            "JYJBR",
            "PZR",
            "GHRQ",
            "GHJBR",
            "BZ",
            "BJYRXM",
            "XH",
        ],
        "col_names": [
            "ID",
            "借阅日期",
            "借阅人",
            "借阅单位",
            "借阅理由",
            "经办人",
            "批准人",
            "归还日期",
            "归还经办人",
            "备注",
            "被借阅人",
            "人数",
        ],
    },
    "look": {
        "label": "查阅",
        "table": "YW_CYDA",
        "date_field": "LCRQ",
        "unit_field": "CYDW",
        "reason_field": "CYLY",
        "count_field": "XH",
        "person_name_field": "BCYRXM",
        "person_id_field": "BCYRRSID",
        "columns": [
            "ID",
            "LCRQ",
            "CYR",
            "CYDW",
            "CYLY",
            "JBR",
            "PZR",
            "ZCFW",
            "ZCR",
            "BZ",
            "BCYRXM",
            "XH",
        ],
        "col_names": [
            "ID",
            "查阅日期",
            "查阅人",
            "查阅单位",
            "查阅理由",
            "经办人",
            "批准人",
            "摘抄范围",
            "摘抄人",
            "备注",
            "被查阅人",
            "人数",
        ],
    },
    "receive": {
        "label": "接收",
        "table": "YW_JSDA",
        "date_field": "SJSJ",
        "unit_field": "LJBM",
        "reason_field": "AJZL",
        "count_field": "num",
        "person_name_field": "TXM",
        "person_id_field": "RSID",
        "columns": [
            "ID",
            "SJSJ",
            "SJWH",
            "JSR",
            "LJBM",
            "DABH",
            "ZB",
            "FB",
            "GH",
            "CH",
            "XH",
            "SHR",
            "SHRQ",
            "HZRQ",
            "RKRQ",
            "RKSPR",
            "TXM",
            "AJZL",
            "BZ",
            "num",
        ],
        "col_names": [
            "ID",
            "收件时间",
            "收件文号",
            "接收人",
            "来件部门",
            "档案编号",
            "正本",
            "副本",
            "柜号",
            "层号",
            "序号",
            "送交人",
            "送交日期",
            "回执日期",
            "入库日期",
            "入库审批人",
            "被接收人",
            "案卷种类",
            "备注",
            "人数",
        ],
    },
    "transfer": {
        "label": "转递",
        "table": "YW_DAZD",
        "date_field": "ZDSJ",
        "unit_field": "ZWDW",
        "reason_field": "ZDYY",
        "count_field": "num",
        "person_name_field": "FB",
        "person_id_field": "RSID",
        "columns": [
            "ID",
            "ZDSJ",
            "WJH",
            "ZWDW",
            "ZDYY",
            "JBR",
            "ZB",
            "FB",
            "HZR",
            "HZSJ",
            "BZ",
            "num",
        ],
        "col_names": [
            "ID",
            "转递时间",
            "文件号",
            "转往单位",
            "转递原因",
            "经办人",
            "正本",
            "被转递人",
            "回执人",
            "回执时间",
            "备注",
            "人数",
        ],
    },
}

# ==================== 公共部分 ====================


def _cfg(biz):
    """取业务配置，非法 biz 直接 404，避免把脏参数带进 SQL"""
    cfg = TABLE_CONFIG.get(biz)
    if cfg is None:
        raise Http404(f"未知业务类型: {biz}")
    return cfg


def _build_where(config, params):
    """构建 WHERE 条件（页面筛选：年度/单位/理由/关键词）"""
    where = "WHERE 1=1"
    sql_params = []

    year = params.get("year", "").strip()
    unit = params.get("unit", "").strip()
    reason = params.get("reason", "").strip()
    keyword = params.get("keyword", "").strip()

    if year:
        where += f" AND {config['date_field']} LIKE ?"
        sql_params.append(f"{year}%")
    if unit:
        where += f" AND {config['unit_field']} LIKE ?"
        sql_params.append(f"%{unit}%")
    if reason:
        where += f" AND {config['reason_field']} LIKE ?"
        sql_params.append(f"%{reason}%")
    if keyword:
        where += (
            f" AND ({config['person_name_field']} LIKE ? "
            f"OR {config['unit_field']} LIKE ?)"
        )
        kw = f"%{keyword}%"
        sql_params.extend([kw, kw])

    return where, sql_params


def _add_drill(config, params, where, sql_params):
    """叠加下钻条件（点图进来的：年度 / 月份 / 单位 / 理由），与明细同一口径"""
    drill_year = params.get("drill_year", "").strip()
    drill_month = params.get("drill_month", "").strip()
    drill_unit = params.get("drill_unit", "").strip()
    drill_reason = params.get("drill_reason", "").strip()

    if drill_unit:
        where += f" AND {config['unit_field']} = ?"
        sql_params.append(drill_unit)
    if drill_reason:
        where += f" AND {config['reason_field']} = ?"
        sql_params.append(drill_reason)
    if drill_year:
        if drill_month:
            where += f" AND {config['date_field']} LIKE ?"
            sql_params.append(f"{drill_year}{str(drill_month).zfill(2)}%")
        else:
            where += f" AND {config['date_field']} LIKE ?"
            sql_params.append(f"{drill_year}%")

    return where, sql_params


def _filters_desc(params):
    """把当前筛选 + 下钻拼成一行说明，写进导出文件的第二行"""
    parts = []
    if params.get("year", "").strip():
        parts.append(f"年度={params['year'].strip()}")
    if params.get("unit", "").strip():
        parts.append(f"单位含“{params['unit'].strip()}”")
    if params.get("reason", "").strip():
        parts.append(f"理由含“{params['reason'].strip()}”")
    if params.get("keyword", "").strip():
        parts.append(f"关键词“{params['keyword'].strip()}”")
    if params.get("drill_year", "").strip():
        year = params["drill_year"].strip()
        month = params.get("drill_month", "").strip()
        parts.append(f"下钻={year}年" + (f"{int(month)}月" if month else "全年"))
    if params.get("drill_unit", "").strip():
        parts.append(f"下钻单位={params['drill_unit'].strip()}")
    if params.get("drill_reason", "").strip():
        parts.append(f"下钻理由={params['drill_reason'].strip()}")
    return "筛选条件：" + ("，".join(parts) if parts else "全部")


def _overview_and_dims(cursor, config, where, sql_params):
    """概览四项 + 年度 / 单位 / 理由三个维度。统计页和汇总导出共用，避免两套口径。"""
    cursor.execute(
        f"SELECT COUNT(*), ISNULL(SUM({config['count_field']}),0) "
        f"FROM {config['table']} {where}",
        sql_params,
    )
    total_count, total_persons = cursor.fetchone()

    cursor.execute(
        f"SELECT COUNT(DISTINCT {config['unit_field']}) FROM {config['table']} {where} "
        f"AND {config['unit_field']} IS NOT NULL AND {config['unit_field']} != ''",
        sql_params,
    )
    unit_count = cursor.fetchone()[0]

    cursor.execute(
        f"SELECT COUNT(DISTINCT {config['reason_field']}) FROM {config['table']} {where} "
        f"AND {config['reason_field']} IS NOT NULL AND {config['reason_field']} != ''",
        sql_params,
    )
    reason_count = cursor.fetchone()[0]

    cursor.execute(
        f"""
        SELECT SUBSTRING({config["date_field"]},1,4) AS yr,
               COUNT(*) AS cnt,
               ISNULL(SUM({config["count_field"]}),0) AS psum
        FROM {config["table"]} {where}
        GROUP BY SUBSTRING({config["date_field"]},1,4)
        ORDER BY yr DESC
    """,
        sql_params,
    )
    year_stats = [
        {"name": r[0], "count": r[1], "persons": r[2]} for r in cursor.fetchall()
    ]

    cursor.execute(
        f"""
        SELECT {config["unit_field"]} AS nm,
               COUNT(*) AS cnt,
               ISNULL(SUM({config["count_field"]}),0) AS psum
        FROM {config["table"]} {where}
          AND {config["unit_field"]} IS NOT NULL AND {config["unit_field"]} != ''
        GROUP BY {config["unit_field"]}
        ORDER BY cnt DESC
    """,
        sql_params,
    )
    unit_stats = [
        {"name": r[0], "count": r[1], "persons": r[2]} for r in cursor.fetchall()
    ]

    cursor.execute(
        f"""
        SELECT {config["reason_field"]} AS nm,
               COUNT(*) AS cnt,
               ISNULL(SUM({config["count_field"]}),0) AS psum
        FROM {config["table"]} {where}
          AND {config["reason_field"]} IS NOT NULL AND {config["reason_field"]} != ''
        GROUP BY {config["reason_field"]}
        ORDER BY cnt DESC
    """,
        sql_params,
    )
    reason_stats = [
        {"name": r[0], "count": r[1], "persons": r[2]} for r in cursor.fetchall()
    ]

    return {
        "overview": {
            "total_count": total_count,
            "total_persons": total_persons,
            "unit_count": unit_count,
            "reason_count": reason_count,
        },
        "year_stats": year_stats,
        "unit_stats": unit_stats,
        "reason_stats": reason_stats,
    }


def _month_stats(cursor, config, where, sql_params):
    """某一年内的月度分布，供年度 → 月份二级下钻"""
    cursor.execute(
        f"""
        SELECT SUBSTRING({config["date_field"]},5,2) AS mt,
               COUNT(*) AS cnt,
               ISNULL(SUM({config["count_field"]}),0) AS psum
        FROM {config["table"]} {where}
        GROUP BY SUBSTRING({config["date_field"]},5,2)
        ORDER BY mt
    """,
        sql_params,
    )
    out = []
    for mt, cnt, psum in cursor.fetchall():
        if not mt or not str(mt).isdigit():
            continue
        m = int(mt)
        if not 1 <= m <= 12:
            continue
        out.append({"name": f"{m}月", "month": m, "count": cnt, "persons": psum})
    return out


# ==================== 页面 ====================


@login_required
@archive_perm_required
def page(request, biz="borrow"):
    config = _cfg(biz)
    return render(
        request,
        "business/query_stats.html",
        {"BIZ": biz, "BIZ_LABEL": config["label"]},
    )


# ==================== 统计 ====================


@login_required
@archive_perm_required
def stats_api(request, biz="borrow"):
    config = _cfg(biz)
    where, sql_params = _build_where(config, request.GET)

    drill_year = request.GET.get("drill_year", "").strip()

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()

        data = _overview_and_dims(cursor, config, where, sql_params)

        # 下拉选项：年度 / 单位 / 理由
        cursor.execute(
            f"SELECT DISTINCT SUBSTRING({config['date_field']},1,4) "
            f"FROM {config['table']} ORDER BY 1 DESC"
        )
        data["years"] = [r[0] for r in cursor.fetchall() if r[0]]

        cursor.execute(
            f"SELECT DISTINCT {config['unit_field']} FROM {config['table']} "
            f"WHERE {config['unit_field']} IS NOT NULL AND {config['unit_field']} != '' "
            f"ORDER BY {config['unit_field']}"
        )
        data["units"] = [r[0] for r in cursor.fetchall()]

        cursor.execute(
            f"SELECT DISTINCT {config['reason_field']} FROM {config['table']} "
            f"WHERE {config['reason_field']} IS NOT NULL AND {config['reason_field']} != '' "
            f"ORDER BY {config['reason_field']}"
        )
        data["reasons"] = [r[0] for r in cursor.fetchall()]

        # 月度分布：只有点了某一年才查，避免每次打开页面多扫一遍表
        if drill_year:
            m_where, m_params = _build_where(config, request.GET)
            m_where += f" AND {config['date_field']} LIKE ?"
            m_params.append(f"{drill_year}%")
            data["month_stats"] = _month_stats(cursor, config, m_where, m_params)
        else:
            data["month_stats"] = []

        cursor.close()
        return JsonResponse({"code": 0, "data": data})
    except Exception as e:
        logger.exception("查借阅统计失败")
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


# ==================== 明细（含下钻） ====================


@login_required
@archive_perm_required
def detail_api(request, biz="borrow"):
    config = _cfg(biz)
    where, sql_params = _build_where(config, request.GET)
    where, sql_params = _add_drill(config, request.GET, where, sql_params)

    page_no = max(1, int(request.GET.get("page", 1) or 1))
    page_size = min(200, max(10, int(request.GET.get("pageSize", 20) or 20)))

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()

        cursor.execute(f"SELECT COUNT(*) FROM {config['table']} {where}", sql_params)
        total = cursor.fetchone()[0]

        offset = (page_no - 1) * page_size
        cols_str = ",".join(config["columns"])
        cursor.execute(
            f"""
            SELECT {cols_str} FROM {config["table"]} {where}
            ORDER BY {config["date_field"]} DESC, ID DESC
            OFFSET {offset} ROWS FETCH NEXT {page_size} ROWS ONLY
        """,
            sql_params,
        )
        rows = [list(r) for r in cursor.fetchall()]
        cursor.close()

        return JsonResponse(
            {
                "code": 0,
                "data": {"columns": config["col_names"], "rows": rows, "total": total},
            }
        )
    except Exception as e:
        logger.exception("查借阅统计明细失败")
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


# ==================== 导出 ====================


def _excel_response(buf, filename):
    resp = HttpResponse(
        buf.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    resp["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(filename)}"
    return resp


@login_required
@archive_perm_required
def export_summary_api(request, biz="borrow"):
    """导出汇总：概览 + 年度 + 单位（全量）+ 理由（全量）"""
    config = _cfg(biz)
    label = config["label"]
    where, sql_params = _build_where(config, request.GET)
    where, sql_params = _add_drill(config, request.GET, where, sql_params)

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        data = _overview_and_dims(cursor, config, where, sql_params)

        drill_year = request.GET.get("drill_year", "").strip()
        months = _month_stats(cursor, config, where, sql_params) if drill_year else []
        cursor.close()

        buf = generate_summary_excel(
            biz_label=label,
            filters_desc=_filters_desc(request.GET),
            overview=data["overview"],
            year_rows=data["year_stats"],
            unit_rows=data["unit_stats"],
            reason_rows=data["reason_stats"],
            month_rows=months,
        )
        filename = f"{label}统计汇总_{datetime.now().strftime('%Y%m%d')}.xlsx"
        return _excel_response(buf, filename)
    except Exception as e:
        logger.exception("导出汇总失败")
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
@archive_perm_required
def export_detail_api(request, biz="borrow"):
    """导出名单：当前筛选 + 下钻条件的全量明细"""
    config = _cfg(biz)
    label = config["label"]
    where, sql_params = _build_where(config, request.GET)
    where, sql_params = _add_drill(config, request.GET, where, sql_params)

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cols_str = ",".join(config["columns"])
        cursor.execute(
            f"""
            SELECT {cols_str} FROM {config["table"]} {where}
            ORDER BY {config["date_field"]} DESC, ID DESC
        """,
            sql_params,
        )
        rows = [list(r) for r in cursor.fetchall()]
        cursor.close()

        buf = generate_detail_excel(
            biz_label=label,
            filters_desc=_filters_desc(request.GET),
            columns=config["col_names"],
            rows=rows,
        )
        filename = f"{label}名单_{datetime.now().strftime('%Y%m%d')}.xlsx"
        return _excel_response(buf, filename)
    except Exception as e:
        logger.exception("导出名单失败")
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()
