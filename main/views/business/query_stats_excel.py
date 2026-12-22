"""
this: main/views/business/query_stats_excel.py
html: （无，被 query_stats 的导出接口调用）
mssql: （无，数据由调用方查好后传入）
route: （无）
permission: （无）
note: 查借阅统计两个导出文件的排版。
      generate_summary_excel → 汇总：概览 + 按年度 + 按单位（全量）+ 按理由（全量）+ 按月份（下钻时才有）
      generate_detail_excel  → 名单：筛选说明 + 表头 + 全量明细，带筛选器与冻结首行
      两个函数都只排版不查库，连接和 SQL 在 query_stats.py 里。
"""

from io import BytesIO

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

HEAD_FILL = PatternFill("solid", fgColor="D9E2F3")
TITLE_FONT = Font(bold=True, size=13)
SECTION_FONT = Font(bold=True, size=11)
HEAD_FONT = Font(bold=True, size=10)
DESC_FONT = Font(size=10, color="666666")
THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def _display_width(value):
    """中文/全角按 2 个字符宽算，其余 1"""
    return sum(2 if ord(ch) > 127 else 1 for ch in str(value))


def _autofit(ws, min_w=8, max_w=42):
    """按内容自适应列宽，超长列封顶，避免备注把表撑飞"""
    widths = {}
    for row in ws.iter_rows():
        for cell in row:
            if cell.value is None:
                continue
            w = _display_width(cell.value)
            if w > widths.get(cell.column, 0):
                widths[cell.column] = w
    for col, w in widths.items():
        ws.column_dimensions[get_column_letter(col)].width = max(
            min_w, min(max_w, w + 2)
        )


def _write_table(ws, start_row, headers, rows):
    """写一个带表头的块，返回下一块的起始行（块尾空一行）"""
    for i, h in enumerate(headers, 1):
        cell = ws.cell(row=start_row, column=i, value=h)
        cell.font = HEAD_FONT
        cell.fill = HEAD_FILL
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = BORDER

    r = start_row
    for row in rows:
        r += 1
        for i, v in enumerate(row, 1):
            cell = ws.cell(row=r, column=i, value=v)
            cell.border = BORDER
            cell.alignment = Alignment(
                vertical="center", horizontal="left" if i == 1 else "center"
            )
    return start_row + len(rows) + 2


def generate_summary_excel(
    biz_label,
    filters_desc,
    overview,
    year_rows,
    unit_rows,
    reason_rows,
    month_rows=None,
):
    """汇总页：一页看完四张表"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "汇总"

    ws.cell(row=1, column=1, value=f"{biz_label}统计汇总").font = TITLE_FONT
    ws.cell(row=2, column=1, value=filters_desc).font = DESC_FONT

    r = 4
    ws.cell(row=r, column=1, value="总览").font = SECTION_FONT
    r = _write_table(
        ws,
        r + 1,
        ["指标", "数值"],
        [
            ["总次数", overview.get("total_count", 0)],
            ["总人数", overview.get("total_persons", 0)],
            ["涉及单位数", overview.get("unit_count", 0)],
            ["涉及理由数", overview.get("reason_count", 0)],
        ],
    )

    ws.cell(row=r, column=1, value="按年度").font = SECTION_FONT
    r = _write_table(
        ws,
        r + 1,
        ["年份", "次数", "人数"],
        [[x["name"], x["count"], x["persons"]] for x in year_rows],
    )

    if month_rows:
        ws.cell(row=r, column=1, value="按月份").font = SECTION_FONT
        r = _write_table(
            ws,
            r + 1,
            ["月份", "次数", "人数"],
            [[x["name"], x["count"], x["persons"]] for x in month_rows],
        )

    ws.cell(row=r, column=1, value="按单位").font = SECTION_FONT
    r = _write_table(
        ws,
        r + 1,
        ["单位", "次数", "人数"],
        [[x["name"], x["count"], x["persons"]] for x in unit_rows],
    )

    ws.cell(row=r, column=1, value="按理由").font = SECTION_FONT
    _write_table(
        ws,
        r + 1,
        ["理由", "次数", "人数"],
        [[x["name"], x["count"], x["persons"]] for x in reason_rows],
    )

    _autofit(ws, min_w=10)
    ws.column_dimensions["A"].width = max(ws.column_dimensions["A"].width or 10, 24)
    ws.freeze_panes = "A3"

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def generate_detail_excel(biz_label, filters_desc, columns, rows):
    """名单页：一行一条记录，表头上方带业务名与筛选说明"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "名单"

    ws.cell(
        row=1, column=1, value=f"{biz_label}名单（共 {len(rows)} 条）"
    ).font = TITLE_FONT
    ws.cell(row=2, column=1, value=filters_desc).font = DESC_FONT

    head_row = 4
    for i, h in enumerate(columns, 1):
        cell = ws.cell(row=head_row, column=i, value=h)
        cell.font = HEAD_FONT
        cell.fill = HEAD_FILL
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = BORDER

    for ri, row in enumerate(rows, head_row + 1):
        for ci, v in enumerate(row, 1):
            cell = ws.cell(row=ri, column=ci, value=v)
            cell.border = BORDER
            cell.alignment = Alignment(horizontal="center", vertical="center")

    if rows:
        ws.auto_filter.ref = (
            f"A{head_row}:{get_column_letter(len(columns))}{head_row + len(rows)}"
        )
    _autofit(ws, min_w=8, max_w=40)
    ws.freeze_panes = f"A{head_row + 1}"

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf
