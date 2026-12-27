"""
this:main/views/business/archive_stats_excel.py
note:
"""

from io import BytesIO
import openpyxl
from datetime import datetime
from main.utils.retire_utils import extract_year, calc_delay_retire


def generate_summary_excel(rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "档案库存统计"

    ws.cell(row=1, column=1, value="单位")
    ws.cell(row=1, column=2, value="人数")

    for i, r in enumerate(rows, 2):
        ws.cell(row=i, column=1, value=r.get("tname", ""))
        ws.cell(row=i, column=2, value=r.get("人数", 0))

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def generate_detail_excel(persons):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "人员信息"

    headers = [
        "姓名",
        "性别",
        "出生年月",
        "年龄",
        "身份证号",
        "民族",
        "籍贯",
        "政治面貌",
        "最高学历",
        "参加工作时间",
        "工龄(年)",
        "人员身份",
        "人员状态",
        "领导职务",
        "职业职称",
        "档案编号",
        "联系电话",
        "工作单位及职务",
        "实际退休时间",
        "退休(不延迟)",
        "退休(法定)",
        "退休(弹性延迟最晚)",
    ]
    for i, h in enumerate(headers, 1):
        ws.cell(row=1, column=i, value=h)

    current_year = datetime.now().year
    for i, p in enumerate(persons, 2):
        by = extract_year(p.get("CSNY"))
        age = current_year - by if by else ""
        wy = extract_year(p.get("WORKTIME"))
        wage = current_year - wy if wy else ""

        tzsj = p.get("TZSJ", "")

        row_data = [
            p.get("XM", ""),
            p.get("XB", ""),
            p.get("CSNY", ""),
            age,
            p.get("IDCARD", ""),
            p.get("MZ", ""),
            p.get("JG", ""),
            p.get("ZZMM", ""),
            p.get("WHCD", ""),
            p.get("WORKTIME", ""),
            wage,
            p.get("JRSJ", ""),
            p.get("RYLB", ""),
            p.get("ZW", ""),
            p.get("ZYZC", ""),
            p.get("RYBH", ""),
            p.get("SFZH", ""),
            p.get("JOBUNIT", ""),
            tzsj,
            p.get("退休(不延迟)", "") if not tzsj else "",
            p.get("退休(法定)", "") if not tzsj else "",
            p.get("退休(弹性延迟)", "") if not tzsj else "",
        ]
        for j, val in enumerate(row_data, 1):
            ws.cell(row=i, column=j, value=val)

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf
