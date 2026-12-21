"""
党组会上会统计 —— Excel 导出
this: main/views/business/meeting_stats_excel.py
note:
- generate_summary_excel(rows, stats)：汇总表（统计卡片 + 单位明细）
- generate_detail_excel(persons, record_rows=None)：人员明细 + 上会记录明细（两个 Sheet）
- 记录明细优先用调用方传进来的 record_rows（一条 JOIN 查出来的），
  不传时才退回从 persons 的 RECORDS / records 键收集 —— 别让导出依赖 person 字典结构
- 身份证号/出生年月/参工时间/档案编号/会议时间/作废时间一律按文本写，避免 18 位号码被 Excel 变成科学计数
- 明细含全部记录：有效/作废/待上会
- 空数据也要出表头 + 一句说明，不能给一张连表头都没有的白表
"""

import logging
from io import BytesIO
import openpyxl
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.properties import PageSetupProperties

logger = logging.getLogger(__name__)

HEADER_FILL = PatternFill("solid", fgColor="EAF2FE")
HEADER_FONT = Font(bold=True, color="1F2D3D")
TEXT_COLS = {
    "身份证号",
    "联系电话",
    "出生年月",
    "入党时间",
    "参工时间",
    "档案编号",
    "会议时间",
    "作废时间",
    # 认定模块的日期/年月列，避免被 Excel 自动转成日期或科学计数
    "出生年月记载",
    "出生材料形成时间",
    "出生材料日期",
    "认定出生时间",
    "参加工作时间记载",
    "参工材料形成时间",
    "参工材料日期",
    "认定参工时间",
    "入党材料日期",
    "认定入党时间",
}

# 长文本列：允许换行，别让一句话撑出格子
WRAP_COLS = {
    "认定原因",
    "备注",
    "作废原因",
    "出生记载更改情况",
    "参工记载更改情况",
    "工作单位及职务",
}

# 人员明细列：(表头, 取值键, 列宽)
PERSON_COLUMNS = [
    ("序号", "_seq", 6),
    ("姓名", "XM", 10),
    ("性别", "XB", 6),
    ("民族", "MZ", 8),
    ("出生年月", "CSNY", 11),
    ("身份证号", "IDCARD", 21),
    ("联系电话", "SFZH", 14),
    ("籍贯", "JG", 14),
    ("政治面貌", "ZZMM", 11),
    ("入党时间", "JOINTIME", 11),
    ("人员身份", "JRSJ", 13),
    ("最高学历", "WHCD", 10),
    ("全日制学历", "QUANRIZIXUELI", 11),
    ("全日制学校", "QUANRIZIYUANXIAO", 20),
    ("现任职称", "ZYZC", 15),
    ("领导职务", "ZW", 16),
    ("是否中层干部", "HSJS", 12),
    ("参工时间", "WORKTIME", 11),
    ("年龄", "AGE", 6),
    ("工龄", "WORK_AGE", 12),
    ("单位", "UNIT", 24),
    ("工作单位及职务", "JOBUNIT", 44),
    ("档案编号", "RYBH", 11),
    ("上会状态", "STATUS", 10),
    ("有效上会次数", "VALID_COUNT", 12),
    ("待上会", "PENDING_COUNT", 8),
    ("首次上会", "FIRST_MET", 12),
    ("最近上会", "LAST_MET", 12),
]

RECORD_COLUMNS = [
    ("序号", "_seq", 6),
    ("姓名", "XM", 10),
    ("身份证号", "IDCARD", 21),
    ("归属单位", "UNIT", 24),
    ("记录状态", "status", 10),
    ("申请类型", "apply_type", 14),
    # ↓↓↓ 以下与「申请上会」表单字段一一对应，未上过会的人取人员库数据 ↓↓↓
    ("单位及职务", "school_name", 24),
    ("人员身份", "identification_type", 14),
    ("出生年月记载", "birth_summary", 18),
    ("出生材料名称", "birth_material_name", 18),
    ("出生材料形成时间", "birth_material_time", 16),
    ("出生材料日期", "birth_material_date", 16),
    ("出生记载更改情况", "birth_alteration", 24),
    ("认定出生时间", "birth_decision_date", 14),
    ("参加工作时间记载", "work_summary", 18),
    ("参工材料名称", "work_material_name", 18),
    ("参工材料形成时间", "work_material_time", 16),
    ("参工材料日期", "work_material_date", 16),
    ("参工记载更改情况", "work_alteration", 24),
    ("认定参工时间", "work_decision_date", 14),
    ("入党时间", "party_join_time", 14),
    ("入党材料日期", "party_material_date", 16),
    ("认定入党时间", "party_decision_date", 16),
    ("认定事项", "meeting_type", 24),
    ("认定原因", "_reason", 52),
    ("会议届次", "batch_name", 30),
    ("会议时间", "batch_date", 12),
    ("备注", "remark", 26),
    ("作废时间", "deleted_at", 20),
    ("作废原因", "delete_reason", 26),
    ("作废人", "deleted_by", 20),
]


def _write_sheet(ws, columns, rows, empty_hint=""):
    """统一写表头 + 数据 + 样式；没有数据时也保留表头，并写一句说明"""
    for idx, (title, _, width) in enumerate(columns, 1):
        c = ws.cell(row=1, column=idx, value=title)
        c.fill = HEADER_FILL
        c.font = HEADER_FONT
        c.alignment = Alignment(horizontal="center", vertical="center")
        ws.column_dimensions[get_column_letter(idx)].width = width

    # 每列只建一个 Alignment 复用：几千人 × 三十几列时，
    # 每格 new 一个样式对象会凭空多出十万级对象，实测能省掉约两成写入时间
    aligns = [
        Alignment(vertical="center", wrap_text=(title in WRAP_COLS))
        for title, _, _ in columns
    ]
    text_idx = {i for i, (title, _, _) in enumerate(columns) if title in TEXT_COLS}

    for r_idx, item in enumerate(rows, 2):
        for c_idx, (title, key, _) in enumerate(columns, 1):
            val = item.get(key, "")
            if val is None:
                val = ""
            cell = ws.cell(row=r_idx, column=c_idx, value=val)
            if (c_idx - 1) in text_idx:
                cell.number_format = "@"
            cell.alignment = aligns[c_idx - 1]

    # 空数据也要有个交代，别交付一张只有表头的表，用户会以为导出坏了
    if not rows and empty_hint:
        c = ws.cell(row=2, column=1, value=empty_hint)
        c.font = Font(color="909399", italic=True)
        ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=len(columns))

    ws.freeze_panes = "A2"
    # 打印：横向、按宽度压到一页、表头每页重复
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    ws.print_title_rows = "1:1"
    if rows:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{len(rows) + 1}"
    ws.row_dimensions[1].height = 22


def _write_sheet_stream(wb, title, columns, rows, empty_hint=""):
    """
    流式写一张表（write_only）：一行接一行 append，不在内存里留 Cell 对象。

    为什么要这样写：上万行 × 三十几列时，openpyxl 普通模式每格都要建 Cell +
    样式，实测 12371 人 + 12371 条记录要 12.4s / 47.8s（生产机）；
    同样的数据流式写只要 4.4s。差别全在"每格一个样式对象"上。

    代价（都是显示层面的，数据不受影响）：
      - 单元格不再逐个设 number_format="@"。身份证号等本来就是字符串写入，
        Excel 照样按文本显示，不会变成科学计数。
      - 不再逐格设置自动换行，长内容不再自动撑高行；点格子内容完整可见。
      - 空数据时的说明句无法合并单元格（write_only 不支持 merge_cells）。
    """
    ws = wb.create_sheet(title)

    for idx, (_, _, width) in enumerate(columns, 1):
        ws.column_dimensions[get_column_letter(idx)].width = width

    header = []
    for t, _, _ in columns:
        c = WriteOnlyCell(ws, value=t)
        c.fill = HEADER_FILL
        c.font = HEADER_FONT
        c.alignment = Alignment(horizontal="center", vertical="center")
        header.append(c)
    ws.append(header)

    keys = [k for _, k, _ in columns]
    if rows:
        for item in rows:
            ws.append(["" if item.get(k) is None else item.get(k) for k in keys])
        ws.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{len(rows) + 1}"
    elif empty_hint:
        ws.append([empty_hint] + [""] * (len(columns) - 1))

    # 这些属性在旧版 openpyxl 的 write_only 工作表上不一定有，缺就跳过，别让导出失败
    for setter in (
        lambda: setattr(ws, "freeze_panes", "A2"),
        lambda: setattr(ws, "print_title_rows", "1:1"),
        lambda: setattr(ws.page_setup, "orientation", "landscape"),
        lambda: setattr(ws.page_setup, "fitToWidth", 1),
        lambda: setattr(ws.page_setup, "fitToHeight", 0),
        lambda: setattr(
            ws.sheet_properties, "pageSetUpPr", PageSetupProperties(fitToPage=True)
        ),
    ):
        try:
            setter()
        except Exception:
            pass
    return ws


def generate_summary_excel(rows, stats):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "党组会上会统计"

    summary = (stats or {}).get("summary", {})
    ws.cell(row=1, column=1, value="统计项").font = HEADER_FONT
    ws.cell(row=1, column=2, value="数值").font = HEADER_FONT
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
    ws.cell(row=r, column=1, value="单位").font = HEADER_FONT
    ws.cell(row=r, column=2, value="人数").font = HEADER_FONT
    r += 1
    for row in rows or []:
        ws.cell(row=r, column=1, value=row.get("tname", ""))
        ws.cell(row=r, column=2, value=row.get("人数", 0))
        r += 1
    # 单位明细为空时也要说明原因，避免"整张表只有统计项、下面空空"被当成导出失败
    if not rows:
        c = ws.cell(
            row=r,
            column=1,
            value="所选范围内没有匹配的单位，请先勾选左侧单位后再导出。",
        )
        c.font = Font(color="909399", italic=True)

    ws.column_dimensions["A"].width = 32
    ws.column_dimensions["B"].width = 12

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def _collect_record_rows(persons):
    """
    兜底：从人员字典里收集记录（RECORDS / records 两种键都认）。
    正常情况下接口会直接传 record_rows，走不到这里。
    """
    rows = []
    for p in persons or []:
        recs = p.get("RECORDS")
        if recs is None:
            recs = p.get("records")
        if not recs:
            continue
        base = {
            "XM": p.get("XM", ""),
            "IDCARD": p.get("IDCARD", ""),
            "UNIT": p.get("UNIT", ""),
        }
        for r in recs:
            item = dict(base)
            item.update(r or {})
            rows.append(item)
    return rows


def _reason_of(row):
    """
    把散在 20 个字段里的信息拼成一句「为什么」，让不看申请单的人也能看明白：
    哪个时间有几种记载、依据的是哪份材料、为什么判成这个认定事项。
    口径与 meeting.py 的 _infer_meeting_type 一致，这里只做文字说明，不改判定。
    """
    status = (row.get("status") or "").strip()
    mt = (row.get("meeting_type") or "").strip()

    if status == "未上会":
        return "尚未提交上会申请（记载信息由人员库自动提取，尚无认定结论）"

    bs = (row.get("birth_summary") or "").strip()
    ws_ = (row.get("work_summary") or "").strip()
    bmat = (row.get("birth_material_name") or "").strip()
    wmat = (row.get("work_material_name") or "").strip()
    bdate = (row.get("birth_material_date") or "").strip()
    wdate = (row.get("work_material_date") or "").strip()
    balt = (row.get("birth_alteration") or "").strip()
    wdec = (row.get("work_decision_date") or "").strip()
    batch_date = (row.get("batch_date") or "").strip()

    def _mat(name, date):
        if name and date:
            return f"档案最早材料《{name}》{date}"
        if name:
            return f"档案最早材料《{name}》"
        return ""

    if mt == "综合研判":
        if balt:
            text = f"出生年月记载有更改（{balt}），现有记载 {bs or '—'}，需结合档案综合研判"
        else:
            text = f"出生年月记载 {bs or '—'}，存在复杂情形，需综合研判"
    elif mt == "两龄不一致":
        text = (
            f"出生年月有多个记载（{bs or '—'}），参加工作时间也有多个记载（{ws_ or '—'}），"
            "两项都需认定"
        )
    elif mt == "出生年月记载不一致":
        m = _mat(bmat, bdate)
        if m:
            text = f"出生年月有多个记载（{bs or '—'}），与{m}不一致，需认定"
        else:
            text = f"出生年月有多个记载（{bs or '—'}），申请单未填最早材料，无法比对"
    elif mt == "参加工作时间记载不一致":
        m = _mat(wmat, wdate)
        if m:
            text = f"参加工作时间有多个记载（{ws_ or '—'}），与{m}不一致，需认定"
        else:
            text = (
                f"参加工作时间有多个记载（{ws_ or '—'}），申请单未填最早材料，无法比对"
            )
    elif mt == "新参加工作认定":
        same_year = ""
        if wdec and batch_date and wdec[:4] == batch_date[:4]:
            same_year = f"，与会议时间 {batch_date} 同一年"
        text = f"认定参工时间 {wdec or '—'}{same_year}，属新参加工作认定"
    elif mt == "两龄一致党组会备案":
        text = f"出生年月 {bs or '—'}、参加工作时间 {ws_ or '—'} 与档案记载一致，无需更正，提交党组会备案"
    elif not mt:
        text = "未填写认定事项，申请单信息不完整"
    else:
        text = f"{mt}（申请单未填写完整认定依据）"

    if status == "已作废":
        reason = (row.get("delete_reason") or "").strip() or "未填原因"
        text = f"已作废（{reason}）：{text}"
    elif status == "待上会":
        text = f"待上会：{text}"
    return text


def generate_detail_excel(persons, record_rows=None, sheet="all"):
    """
    两个 Sheet（sheet="person" / "record" 时只出其中一张）：
      1. 人员明细 —— 一行一人，含单位、身份证号、上会状态与次数
      2. 上会记录明细 —— 一行一条上会记录，列与「申请上会」表单一致（认定字段全给）

    record_rows：接口用一条 JOIN 查好的记录列表。传了就用它，
    Sheet2 与人员列表彻底解耦 —— 之前这里读 person["RECORDS"]，
    键名对不上或某人为空，整张记录表就静默变空。
    """
    # 明细动辄上万行，用 write_only 流式写：不建 Cell 对象、不逐格设样式，
    # 实测同样数据 12.4s -> 4.4s（生产机上 47.8s -> 十几秒）
    sheet = (sheet or "all").strip().lower()
    if sheet in ("person", "record"):
        want_person, want_record = sheet == "person", sheet == "record"
    elif sheet in ("all", "both"):
        want_person = want_record = True
    else:
        raise ValueError(f"未知的 sheet 参数：{sheet}（只能是 person / record / all）")

    wb = openpyxl.Workbook(write_only=True)

    if want_person:
        person_rows = []
        for i, p in enumerate(persons or [], 1):
            row = dict(p)
            row["_seq"] = i
            person_rows.append(row)
        _write_sheet_stream(
            wb,
            "人员明细",
            PERSON_COLUMNS,
            person_rows,
            empty_hint="所选范围内没有人员，请调整左侧单位勾选后重试。",
        )

    if not want_record:
        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        return buf

    # 第二张表：一条记录一行（含申请单的认定字段；未上过会的人取人员库数据）
    if record_rows is None:
        record_rows = _collect_record_rows(persons)
        # 兜底数据只带届次/状态，没有申请单字段，整片列会是空的 —— 别再静默发生
        if record_rows and not any(
            k in record_rows[0]
            for k in ("school_name", "birth_summary", "work_summary")
        ):
            logger.warning(
                "上会记录明细缺少申请单字段：调用方没有传 record_rows，"
                "请在导出接口里用 fetch_record_rows(cursor, unit_tids, stat_type, range_name) 查一次再传进来"
            )
    rows2 = []
    for i, item in enumerate(record_rows or [], 1):
        row = dict(item)
        row["_seq"] = i
        row["_reason"] = _reason_of(row)
        rows2.append(row)
    _write_sheet_stream(
        wb,
        "上会记录明细",
        RECORD_COLUMNS,
        rows2,
        empty_hint="所选范围内没有人员，请调整左侧单位勾选后重试。",
    )

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf
