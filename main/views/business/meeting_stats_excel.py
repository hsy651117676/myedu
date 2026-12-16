"""
党组会上会统计 —— Excel 导出
this: main/views/business/meeting_stats_excel.py
note:
- generate_summary_excel(rows, stats)：汇总表（单位 + 统计卡片）
- generate_detail_excel(persons)：人员明细（含全部记录：有效/作废/待上会）
"""

from io import BytesIO
import openpyxl


def generate_summary_excel(rows, stats):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "党组会上会统计"

    summary = (stats or {}).get("summary", {})
    ws.cell(row=1, column=1, value="统计项")
    ws.cell(row=1, column=2, value="数值")
    items = [
        ("总人数", summary.get("总人数", 0)),
        ("已上会", summary.get("已上会", 0)),
        ("未上会", summary.get("未上会", 0)),
        ("上过1次", summary.get("上过1次", 0)),
        ("上过多次", summary.get("上过多次", 0)),
        ("待上会", summary.get("待上会", 0)),
        ("没上过会", summary.get("没上过会", 0)),
        ("上会率(%)", summary.get("上会率", 0)),
    ]
    r = 2
    for k, v in items:
        ws.cell(row=r, column=1, value=k)
        ws.cell(row=r, column=2, value=v)
        r += 1

    r += 1
    ws.cell(row=r, column=1, value="单位")
    ws.cell(row=r, column=2, value="人数")
    r += 1
    for row in rows or []:
        ws.cell(row=r, column=1, value=row.get("tname", ""))
        ws.cell(row=r, column=2, value=row.get("人数", 0))
        r += 1

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def generate_detail_excel(persons):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "上会人员明细"

    headers = [
        "姓名",
        "性别",
        "出生年月",
        "参工时间",
        "档案号",
        "单位",
        "上会状态",
        "有效次数",
        "记录明细",
    ]
    for i, h in enumerate(headers, 1):
        ws.cell(row=1, column=i, value=h)

    for i, p in enumerate(persons, 2):
        recs = p.get("records", [])
        rec_text = []
        for r in recs:
            if r["status"] == "已作废":
                rec_text.append(
                    f"{r['batch_name']} / {r['meeting_type']} / 已作废"
                    f"（原因:{r['delete_reason']}，时间:{r['deleted_at']}）"
                )
            elif r["status"] == "待上会":
                rec_text.append("待上会")
            else:
                rec_text.append(f"{r['batch_name']} / {r['meeting_type']} / 有效")

        row_data = [
            p.get("XM", ""),
            p.get("XB", ""),
            p.get("CSNY", ""),
            p.get("WORKTIME", ""),
            p.get("RYBH", ""),
            p.get("JOBUNIT", ""),
            p.get("status", ""),
            p.get("valid_count", 0),
            "；".join(rec_text),
        ]
        for j, val in enumerate(row_data, 1):
            ws.cell(row=i, column=j, value=val)

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf
