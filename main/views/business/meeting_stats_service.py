"""
党组会上会情况统计 —— 统计服务
this: main/views/business/meeting_stats_service.py
mssql: z_meeting, z_meeting_batch, RS_INFO, USERS_DEPARTMENT, DEPART
note:
- 复用 archive_stats_service 的 get_full_tree / get_unit_stats / get_persons_by_tid
- 本文件只写"上会维度"的聚合与下钻
- 统计口径（按人互斥）：
    总人数 = 已上会 + 未上会
    已上会 = 存在 is_deleted=0 AND batch_id IS NOT NULL 的记录（细分 1次 / 多次）
    未上会 = 无有效已上会记录（细分 待上会：有 is_deleted=0 AND batch_id IS NULL 行；
                                没上过会：无任何有效行）
- 作废记录（is_deleted=1）不计有效，但下钻"记录明细"全部展示
- type / batch 维度按"人"计（一个 rsid 含该类型/该届就算 1）
"""

import logging
from main.utils.retire_utils import clean_tids

logger = logging.getLogger(__name__)


def _fetch_unit_persons(cursor, unit_tids):
    """单位内全部人员：[(rsid, xm, xb, csny, worktime, rybh, jobunit), ...]"""
    if not unit_tids:
        return []
    placeholders = ",".join(["?"] * len(unit_tids))
    cursor.execute(
        f"""
        SELECT r.RSID, r.XM, r.XB, r.CSNY, r.WORKTIME, r.RYBH, r.JOBUNIT
        FROM RS_INFO r
        INNER JOIN USERS_DEPARTMENT u ON r.RSID = u.RSID
        WHERE u.DEPARTMENTID IN ({placeholders})
        """,
        unit_tids,
    )
    return cursor.fetchall()


def _fetch_meeting_records(cursor, rsids):
    """
    取这些 rsid 的全部 z_meeting 记录（含有效/作废/待分配）
    返回 {rsid: [dict(...), ...]}
    每条记录：rsid, id, batch_id, batch_name, batch_date, meeting_type,
              is_deleted, deleted_at, delete_reason, deleted_by

    分块查询：原来把所有 rsid 拼成一个 IN (...)，导出全量（几千上万人）时这句 SQL 会
    长得超限/超时，一失败整份「上会记录明细」就一条都出不来。按 800 个一批切，
    同一个 rsid 只会落在一批里，不影响聚合结果。
    """
    result = {}
    rsids = [int(x) for x in rsids if x is not None]
    if not rsids:
        return result

    chunk = 800
    for i in range(0, len(rsids), chunk):
        part = rsids[i : i + chunk]
        rsid_sql = ",".join(str(x) for x in part)
        cursor.execute(
            f"""
            SELECT z.rsid, z.id, z.batch_id,
                   b.batch_name, b.batch_date,
                   z.meeting_type, z.is_deleted,
                   z.deleted_at, z.delete_reason, z.deleted_by
            FROM z_meeting z
            LEFT JOIN z_meeting_batch b ON b.batch_id = z.batch_id
            WHERE z.rsid IN ({rsid_sql})
            ORDER BY z.rsid,
                     CASE WHEN z.is_deleted = 0 THEN 0 ELSE 1 END,
                     z.batch_id DESC, z.id DESC
            """
        )
        cols = [c[0] for c in cursor.description]
        for row in cursor.fetchall():
            d = dict(zip(cols, row))
            result.setdefault(d["rsid"], []).append(d)
    return result


def _calc_person_status(records):
    """
    按人算状态
    返回 (status, valid_met_count, pending_count)
    status ∈ {已上会, 未上会}
    """
    valid_met = 0
    pending = 0
    for r in records:
        if r["is_deleted"]:
            continue
        if r["batch_id"] is not None:
            valid_met += 1
        else:
            pending += 1
    status = "已上会" if valid_met >= 1 else "未上会"
    return status, valid_met, pending


def get_meeting_dimensions_stats(cursor, unit_tids):
    """
    单位集合的上会维度统计
    返回 {summary, status, sub_status, count, type, batch}
    """
    unit_tids = clean_tids(unit_tids)
    if not unit_tids:
        return {}

    persons = _fetch_unit_persons(cursor, unit_tids)
    rsids = [p[0] for p in persons]
    records_map = _fetch_meeting_records(cursor, rsids)

    status_stats = {"已上会": 0, "未上会": 0}
    sub_stats = {"上过1次": 0, "上过多次": 0, "待上会": 0, "没上过会": 0}
    count_stats = {"0次": 0, "1次": 0, "2次": 0, "3次及以上": 0}
    type_stats = {}
    batch_stats = {}

    for p in persons:
        rsid = p[0]
        recs = records_map.get(rsid, [])
        status, valid_met, pending = _calc_person_status(recs)
        status_stats[status] += 1

        if status == "已上会":
            sub_stats["上过1次" if valid_met == 1 else "上过多次"] += 1
        else:
            sub_stats["待上会" if pending > 0 else "没上过会"] += 1

        if valid_met == 0:
            count_stats["0次"] += 1
        elif valid_met == 1:
            count_stats["1次"] += 1
        elif valid_met == 2:
            count_stats["2次"] += 1
        else:
            count_stats["3次及以上"] += 1

        seen_types = set()
        seen_batches = set()
        for r in recs:
            if r["is_deleted"] or r["batch_id"] is None:
                continue
            if r["meeting_type"]:
                seen_types.add(r["meeting_type"])
            if r["batch_name"]:
                seen_batches.add(r["batch_name"])
        for t in seen_types:
            type_stats[t] = type_stats.get(t, 0) + 1
        for b in seen_batches:
            batch_stats[b] = batch_stats.get(b, 0) + 1

    total = len(persons)
    met = status_stats["已上会"]
    summary = {
        "总人数": total,
        "已上会": met,
        "未上会": status_stats["未上会"],
        "上会率": round(met / total * 100, 1) if total else 0,
        "上过1次": sub_stats["上过1次"],
        "上过多次": sub_stats["上过多次"],
        "待上会": sub_stats["待上会"],
        "没上过会": sub_stats["没上过会"],
    }

    return {
        "summary": summary,
        "status": [
            {"name": "已上会", "人数": status_stats["已上会"]},
            {"name": "未上会", "人数": status_stats["未上会"]},
        ],
        "sub_status": [
            {"name": "上过1次", "人数": sub_stats["上过1次"]},
            {"name": "上过多次", "人数": sub_stats["上过多次"]},
            {"name": "待上会", "人数": sub_stats["待上会"]},
            {"name": "没上过会", "人数": sub_stats["没上过会"]},
        ],
        "count": [{"name": k, "人数": v} for k, v in count_stats.items()],
        "type": [
            {"name": k, "人数": v}
            for k, v in sorted(type_stats.items(), key=lambda x: x[1], reverse=True)
        ],
        "batch": [
            {"name": k, "人数": v}
            for k, v in sorted(batch_stats.items(), key=lambda x: x[1], reverse=True)
        ],
    }


def build_meeting_filter_sql(stat_type, range_name, unit_tids):
    """
    下钻过滤：返回 (where_sql, params)
    针对 rsid 聚合过滤，用子查询
    stat_type ∈ {status, sub_status, count, type, batch}
    """
    params = list(unit_tids)
    where = ""

    valid_met_sub = (
        "(SELECT COUNT(*) FROM z_meeting zm WHERE zm.rsid = r.RSID "
        "AND zm.is_deleted = 0 AND zm.batch_id IS NOT NULL)"
    )
    pending_sub = (
        "(SELECT COUNT(*) FROM z_meeting zm WHERE zm.rsid = r.RSID "
        "AND zm.is_deleted = 0 AND zm.batch_id IS NULL)"
    )

    if stat_type == "status":
        if range_name == "已上会":
            where = f"AND {valid_met_sub} >= 1"
        elif range_name == "未上会":
            where = f"AND {valid_met_sub} = 0"

    elif stat_type == "sub_status":
        if range_name == "上过1次":
            where = f"AND {valid_met_sub} = 1"
        elif range_name == "上过多次":
            where = f"AND {valid_met_sub} >= 2"
        elif range_name == "待上会":
            where = f"AND {valid_met_sub} = 0 AND {pending_sub} > 0"
        elif range_name == "没上过会":
            where = f"AND {valid_met_sub} = 0 AND {pending_sub} = 0"

    elif stat_type == "count":
        if range_name == "0次":
            where = f"AND {valid_met_sub} = 0"
        elif range_name == "1次":
            where = f"AND {valid_met_sub} = 1"
        elif range_name == "2次":
            where = f"AND {valid_met_sub} = 2"
        elif range_name == "3次及以上":
            where = f"AND {valid_met_sub} >= 3"

    elif stat_type == "type":
        where = (
            "AND EXISTS (SELECT 1 FROM z_meeting zm WHERE zm.rsid = r.RSID "
            "AND zm.is_deleted = 0 AND zm.batch_id IS NOT NULL AND zm.meeting_type = ?)"
        )
        params.append(range_name)

    elif stat_type == "batch":
        where = (
            "AND EXISTS (SELECT 1 FROM z_meeting zm "
            "LEFT JOIN z_meeting_batch mb ON mb.batch_id = zm.batch_id "
            "WHERE zm.rsid = r.RSID AND zm.is_deleted = 0 "
            "AND zm.batch_id IS NOT NULL AND mb.batch_name = ?)"
        )
        params.append(range_name)

    # 维度名对不上任何分支时不能静默放开：where 留空就等于不加过滤，
    # 结果是「查某一类人」变成「导出全部人」，页面上看不出错，数据却是错的。
    # 这里直接把问题抛出去，由接口回 400，别让它在导出文件里悄悄发生。
    if range_name and not where:
        raise ValueError(f"未知的统计维度：{stat_type} / {range_name}")

    return where, params


def build_detail_records(cursor, rsids):
    """
    下钻"记录明细"：全部 z_meeting 行（有效/作废/待分配）
    返回 {rsid: [ {batch_name, batch_date, meeting_type, status,
                  deleted_at, delete_reason, deleted_by}, ... ]}
    """
    records_map = _fetch_meeting_records(cursor, rsids)
    out = {}
    for rsid, recs in records_map.items():
        items = []
        for r in recs:
            if r["is_deleted"]:
                st = "已作废"
            elif r["batch_id"] is None:
                st = "待上会"
            else:
                st = "有效"
            items.append(
                {
                    "batch_name": r["batch_name"] or "未分配",
                    # 统一成 YYYY-MM-DD 字符串，导出时按文本写入不会变成日期序列号
                    "batch_date": _fmt_date(r["batch_date"]),
                    "meeting_type": r["meeting_type"] or "",
                    "status": st,
                    "deleted_at": str(r["deleted_at"]) if r["deleted_at"] else "",
                    "delete_reason": r["delete_reason"] or "",
                    "deleted_by": r["deleted_by"] or "",
                }
            )
        out[rsid] = items

    # 作废人同样补成「姓名（登录标识）」，前端列表直接可读
    users = {
        i.get("deleted_by")
        for items in out.values()
        for i in items
        if i.get("deleted_by")
    }
    if users:
        name_map = fetch_user_names(cursor, users)
        for items in out.values():
            for i in items:
                raw = i.get("deleted_by") or ""
                if not raw:
                    continue
                nm = name_map.get(raw)
                i["deleted_by_id"] = raw
                i["deleted_by"] = f"{nm}（{raw}）" if nm and nm != raw else raw
    return out


# ==================== 导出：上会记录明细（独立查询） ====================


def extract_application_map(cursor, unit_tids):
    """
    把「申请单内容」从人员库补出来（RS_INFO + YW_ZXSHDJ）。

    为什么要这一步：没上过会的人 z_meeting 里一行都没有，只按党组会表取数，
    导出的申请单字段就是一片空白；待上会的人如果当时没点「提取」，字段同样是空的。
    取值口径与 meeting.py 的 _extract_values 完全一致：
      school_name←JOBUNIT、birth_summary←cssj、birth_material_name←cssj2C、
      birth_material_date←cssj2D、work_summary←cjgz、work_material_name←cjgz3C、
      work_material_date←cjgz3D、party_material_date←rdsj6D，
      材料形成时间/认定时间分别取 CSNY、WORKTIME、JOINTIME。
    YW_ZXSHDJ 不存在或缺列时退回只用 RS_INFO，不让整张导出失败。
    """
    unit_tids = clean_tids(unit_tids)
    if not unit_tids:
        return {}
    # 部门 id 内联成整数，勾整棵树也不会撞参数上限
    as_sql = ",".join(str(int(t)) for t in unit_tids)

    sqls = [
        f"""
        SELECT r.RSID, r.JOBUNIT, r.CSNY, r.WORKTIME, r.JOINTIME,
               y.cssj, y.cssj2C, y.cssj2D, y.cjgz, y.cjgz3C, y.cjgz3D, y.rdsj6D
        FROM RS_INFO r
        LEFT JOIN YW_ZXSHDJ y ON y.RSID = r.RSID
        WHERE r.RSID IN (
            SELECT u.RSID FROM USERS_DEPARTMENT u
            WHERE u.DEPARTMENTID IN ({as_sql})
        )
        """,
        f"""
        SELECT r.RSID, r.JOBUNIT, r.CSNY, r.WORKTIME, r.JOINTIME
        FROM RS_INFO r
        WHERE r.RSID IN (
            SELECT u.RSID FROM USERS_DEPARTMENT u
            WHERE u.DEPARTMENTID IN ({as_sql})
        )
        """,
        f"""
        SELECT r.RSID, r.JOBUNIT, r.CSNY, r.WORKTIME
        FROM RS_INFO r
        WHERE r.RSID IN (
            SELECT u.RSID FROM USERS_DEPARTMENT u
            WHERE u.DEPARTMENTID IN ({as_sql})
        )
        """,
    ]

    rows, cols = [], []
    for sql in sqls:
        try:
            cursor.execute(sql)
            cols = [c[0] for c in cursor.description]
            rows = cursor.fetchall()
            break
        except Exception as e:
            logger.warning(f"申请单提取失败，降级取数: {e}")
            continue
    if not cols:
        return {}

    out = {}
    for row in rows:
        r = dict(zip(cols, row))
        rsid = r.get("RSID")
        if rsid is None or rsid in out:
            continue
        out[rsid] = {
            "school_name": _txt(r.get("JOBUNIT")),
            "identification_type": "",
            "birth_summary": _txt(r.get("cssj")),
            "birth_material_name": _txt(r.get("cssj2C")),
            "birth_material_time": _txt(r.get("CSNY")),
            "birth_material_date": _txt(r.get("cssj2D")),
            "birth_alteration": "",
            "birth_decision_date": _txt(r.get("CSNY")),
            "work_summary": _txt(r.get("cjgz")),
            "work_material_name": _txt(r.get("cjgz3C")),
            "work_material_time": _txt(r.get("WORKTIME")),
            "work_material_date": _txt(r.get("cjgz3D")),
            "work_alteration": "",
            "work_decision_date": _txt(r.get("WORKTIME")),
            "party_join_time": _txt(r.get("JOINTIME")),
            "party_material_date": _txt(r.get("rdsj6D")),
            "party_decision_date": _txt(r.get("JOINTIME")),
        }

    # ★ 涂改信息补数：只维护在认定表 YW_Alteration，句子格式复用 meeting._alter_text
    if out:
        try:
            from main.views.archives.meeting import _alter_text

            ids = ",".join(str(int(k)) for k in out.keys())
            cursor.execute(
                f"""
                SELECT rsid, xh, lx, name, createTime, totalTime
                FROM YW_Alteration WHERE rsid IN ({ids}) ORDER BY rsid, xh
                """
            )
            buckets = {}
            for rsid_a, xh_a, lx, name, create_time, total_time in cursor.fetchall():
                buckets.setdefault(rsid_a, []).append(
                    (xh_a, lx, name, create_time, total_time)
                )
            for rsid_a, alt_rows in buckets.items():
                if rsid_a not in out:
                    continue
                out[rsid_a]["birth_alteration"] = _alter_text(alt_rows, "出生年月")
                out[rsid_a]["work_alteration"] = _alter_text(alt_rows, "参加工作时间")
        except Exception as e:
            logger.warning(f"补涂改信息失败，申请单涂改留空: {e}")

    return out


def fetch_record_rows(cursor, unit_tids, stat_type="", range_name=""):
    """
    导出「上会记录明细」用：以人员为主表 LEFT JOIN 上会记录，两类人都要有位置。
      - 已上会 / 待上会：z_meeting 有行，一人可能多行，按记录展开
      - 从未上会：z_meeting 一行都没有，也输出一条（状态=未上会），
        否则这类人在导出里整条消失 —— 看起来就是"与上会相关的一条都没导出来"
    过滤口径与明细接口完全一致（都按 r.RSID 聚合）。
    """
    unit_tids = clean_tids(unit_tids)
    if not unit_tids:
        return []

    # 部门 id 直接内联成整数（clean_tids 已转 int，无注入风险），
    # 免得勾选整棵树时占位符数量撞上驱动的参数上限（SQL Server 2100 / MySQL 上限）
    tid_sql = ",".join(str(int(t)) for t in unit_tids)
    where, params = "", []
    if stat_type and range_name:
        where, params = build_meeting_filter_sql(stat_type, range_name, unit_tids)
        # build_meeting_filter_sql 的 params 前缀是 unit_tids（给外层占位符用的），
        # 这里部门 id 已内联，必须把这段前缀去掉，否则参数个数和 ? 对不上
        params = params[len(unit_tids) :]

    # 身份证号不是每套库都有，没有就留空，别让整条 SQL 挂掉
    idcard = "r.IDCARD" if "IDCARD" in get_rs_info_columns(cursor) else "''"

    cursor.execute(
        f"""
        SELECT r.RSID, r.XM, {idcard} AS IDCARD,
               r.CSNY AS rs_csny, r.WORKTIME AS rs_worktime, r.JOBUNIT AS rs_jobunit,
               z.id AS record_id,
               z.school_name, z.identification_type, z.apply_type,
               z.birth_summary, z.birth_material_name, z.birth_material_time,
               z.birth_material_date, z.birth_alteration, z.birth_decision_date,
               z.work_summary, z.work_material_name, z.work_material_time,
               z.work_material_date, z.work_alteration, z.work_decision_date,
               z.party_join_time, z.party_material_date, z.party_decision_date,
               z.remark,
               b.batch_name, b.batch_date,
               z.meeting_type, z.is_deleted, z.batch_id,
               z.deleted_at, z.delete_reason, z.deleted_by
        FROM RS_INFO r
        LEFT JOIN z_meeting z ON z.rsid = r.RSID
        LEFT JOIN z_meeting_batch b ON b.batch_id = z.batch_id
        WHERE r.RSID IN (
            SELECT u.RSID FROM USERS_DEPARTMENT u
            WHERE u.DEPARTMENTID IN ({tid_sql})
        ) {where}
        ORDER BY r.XM,
                 CASE WHEN z.is_deleted = 0 THEN 0 ELSE 1 END,
                 z.batch_id DESC, z.id DESC
        """,
        params,
    )
    cols = [c[0] for c in cursor.description]
    raw = [dict(zip(cols, r)) for r in cursor.fetchall()]

    # 申请单里的认定字段：列要和「申请上会」页面一致，不能只给届次和状态
    DETAIL_FIELDS = [
        "school_name",
        "identification_type",
        "birth_summary",
        "birth_material_name",
        "birth_material_time",
        "birth_material_date",
        "birth_alteration",
        "birth_decision_date",
        "work_summary",
        "work_material_name",
        "work_material_time",
        "work_material_date",
        "work_alteration",
        "work_decision_date",
        "party_join_time",
        "party_material_date",
        "party_decision_date",
        "remark",
    ]

    out = []
    for r in raw:
        if r.get("record_id") is None:
            # 党组会表里没有这个人的任何行：数据来源改成人员库
            st = "未上会"
        elif r.get("is_deleted"):
            st = "已作废"
        elif r.get("batch_id") is None:
            st = "待上会"
        else:
            st = "有效"

        item = {
            "RSID": r.get("RSID"),
            "XM": r.get("XM") or "",
            "IDCARD": r.get("IDCARD") or "",
            "status": st,
            "meeting_type": r.get("meeting_type") or "",
            "batch_name": (r.get("batch_name") or "")
            if r.get("record_id") is not None
            else "",
            "batch_date": _fmt_date(r.get("batch_date")),
            "deleted_at": str(r["deleted_at"]) if r.get("deleted_at") else "",
            "delete_reason": r.get("delete_reason") or "",
            "deleted_by": r.get("deleted_by") or "",
        }
        for f in DETAIL_FIELDS:
            item[f] = _txt(r.get(f))
        item["apply_type"] = _txt(r.get("apply_type"))

        if r.get("record_id") is None:
            # 未上过会：党组会表没数据，先把人员库三个基础项填上，下面再用提取结果补全
            item["school_name"] = _txt(r.get("rs_jobunit"))
            item["birth_summary"] = _txt(r.get("rs_csny"))
            item["work_summary"] = _txt(r.get("rs_worktime"))
            item["apply_type"] = ""
        out.append(item)

    # 申请单里没填全的字段，用人员库提取结果补（只补空，不覆盖申请单已填的内容）
    app_map = extract_application_map(cursor, unit_tids)
    for item in out:
        app = app_map.get(item.get("RSID")) or {}
        for k, v in app.items():
            if not item.get(k) and v:
                item[k] = v

    # 单位名称按 rsid 补齐（内部同样分块查）
    rsids = [r["RSID"] for r in out]
    if rsids:
        unit_map = fetch_unit_names(cursor, rsids)
        for r in out:
            r["UNIT"] = unit_map.get(r["RSID"]) or ""

    # 作废人：deleted_by 是登录标识，导出要给「姓名（标识）」
    users = {r.get("deleted_by") for r in out if r.get("deleted_by")}
    if users:
        name_map = fetch_user_names(cursor, users)
        for r in out:
            raw = r.get("deleted_by") or ""
            if not raw:
                continue
            nm = name_map.get(raw)
            r["deleted_by_id"] = raw
            r["deleted_by"] = f"{nm}（{raw}）" if nm and nm != raw else raw
    return out


# ==================== 下钻明细：常用信息 / 单位 / 上会轨迹 ====================

# 下钻与导出想要的人员附加列（按需取，库里没有的自动跳过）
# 注意：身份证号是 IDCARD，SFZH 在 RS_INFO 里存的是联系电话
DETAIL_WANTED = [
    "MZ",
    "IDCARD",
    "SFZH",
    "JG",
    "ZZMM",
    "JOINTIME",
    "JRSJ",
    "WHCD",
    "QUANRIZIXUELI",
    "QUANRIZIYUANXIAO",
    "ZYZC",
    "ZW",
    "HSJS",
]

# 兼容旧版 meeting_stats.py 的导入名：旧版会把这个字符串直接拼进 SQL。
# 新版请用 detail_select_sql()，它是按表结构过滤过的。此别名后续删除。
DETAIL_EXTRA_COLS = ", ".join(f"r.{c}" for c in DETAIL_WANTED)

# RS_INFO 真实列名缓存：字段映射文档里有些是前端显示名，库里并没有（如 AGE）
_RS_COLS = {}


def get_rs_info_columns(cursor):
    """
    读 RS_INFO 的表结构拿字段清单（不取数据行），结果进程内缓存
    先查 INFORMATION_SCHEMA；查不到时再退回 TOP 1 探测（个别库视图权限受限时）
    """
    if "cols" in _RS_COLS:
        return _RS_COLS["cols"]

    cursor.execute(
        """
        SELECT COLUMN_NAME
        FROM INFORMATION_SCHEMA.COLUMNS
        WHERE TABLE_NAME = 'RS_INFO'
        """
    )
    cols = {(row[0] or "").upper() for row in cursor.fetchall()}
    cols.discard("")

    if not cols:
        logger.warning("RS_INFO 表结构查询为空，退回 TOP 1 探测")
        cursor.execute("SELECT TOP 1 * FROM RS_INFO")
        cols = {c[0].upper() for c in cursor.description}

    _RS_COLS["cols"] = cols
    return cols


def detail_select_sql(cursor, alias="r"):
    """
    拼出附加列的 SELECT 片段，只保留库里真实存在的列
    返回形如 ", r.MZ, r.IDCARD, ..."；一个都不存在时返回空串
    """
    cols = get_rs_info_columns(cursor)
    parts = [f"{alias}.{c}" for c in DETAIL_WANTED if c in cols]
    return (", " + ", ".join(parts)) if parts else ""


def _parse_ym(value):
    """198103 / 1981-03 / 1981年3月 -> (1981, 3)"""
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    if len(digits) < 6:
        return None
    year, month = int(digits[:4]), int(digits[4:6])
    if not (1900 < year < 2100) or not (1 <= month <= 12):
        return None
    return year, month


def _months_between(ym, today):
    (y, m), (ty, tm) = ym, (today.year, today.month)
    return max((ty - y) * 12 + (tm - m), 0)


def fill_derived(persons):
    """
    库里的 RS_INFO 没有 AGE / WORK_AGE 两列，年龄和工龄都由这里的出生年月、参工时间算
    年龄取整岁，工龄写成 "31年6个月"
    """
    from datetime import date

    today = date.today()
    for p in persons:
        if not p.get("AGE"):
            ym = _parse_ym(p.get("CSNY"))
            p["AGE"] = _months_between(ym, today) // 12 if ym else ""
        if not p.get("WORK_AGE"):
            ym = _parse_ym(p.get("WORKTIME"))
            total = _months_between(ym, today) if ym else None
            p["WORK_AGE"] = (
                f"{total // 12}年{total % 12}个月" if total is not None else ""
            )
    return persons


def _dept_index(cursor):
    """
    DEPART 全表 -> (depts, name_counts)
    depts: bm -> (BMMC, PID)，name_counts: 部门名出现次数（用于识别同名部门）
    """
    cursor.execute("SELECT bm, BMMC, PID FROM DEPART")
    depts, counts = {}, {}
    for bm, name, pid in cursor.fetchall():
        name = (name or "").strip()
        depts[bm] = (name, pid)
        if name:
            counts[name] = counts.get(name, 0) + 1
    return depts, counts


def _unit_label(depts, counts, bm):
    """
    单位 = 人员实际所在的末级部门（主单位下的小单位）
    多个学校都有同名部门（如"教务处"）时，加父级前缀避免分不清
    """
    if bm not in depts:
        return ""
    own, pid = depts[bm]
    if not own:
        return ""
    if counts.get(own, 0) > 1 and pid in depts and depts[pid][0]:
        return f"{depts[pid][0]}·{own}"
    return own


def fetch_unit_names(cursor, rsids):
    """
    rsid -> 单位名称
    一人挂多个部门时用"、"连接；分块查，避免 IN 列表过长
    取的是末级部门（主单位下的小单位），不是汇总用的主单位
    """
    rsids = [int(x) for x in rsids if x is not None]
    unit_map = {}
    if not rsids:
        return unit_map

    depts, counts = _dept_index(cursor)
    chunk = 800
    for i in range(0, len(rsids), chunk):
        part = rsids[i : i + chunk]
        rsid_sql = ",".join(str(x) for x in part)
        cursor.execute(
            f"""
            SELECT DISTINCT u.RSID, u.DEPARTMENTID
            FROM USERS_DEPARTMENT u
            WHERE u.RSID IN ({rsid_sql})
            """
        )
        for rsid, bm in cursor.fetchall():
            name = _unit_label(depts, counts, bm)
            if not name:
                continue
            unit_map.setdefault(rsid, [])
            if name not in unit_map[rsid]:
                unit_map[rsid].append(name)

    return {k: "、".join(v) for k, v in unit_map.items()}


# 作废人姓名：deleted_by 存的是 request.user.username（登录名）。
# USERS 表结构（实测数据）：YHBH 用户编号 / YHMC 用户名称 / MCPY 拼音码 / DEPARTID / USERID ...，
# 登录名可能是编号(80)、拼音码(simaweiqiong)或姓名，三列都是唯一标识，
# 所以一条 SQL 三个等值条件全兜住，命中哪列都取同一行 YHMC，不需要知道认证后端用哪个当 username。
# 注意：YHBH 在库里是 int，而 deleted_by 是 nvarchar（如 archive_288），
# 直接把字符串参数塞进 YHBH IN (...) 会报 "Conversion failed when converting the nvarchar value"，必须先转成字符串再比。
ARCHIVE_PREFIX = "archive_"

USER_NAME_SQL = (
    "SELECT YHBH, YHMC, MCPY FROM USERS "
    "WHERE CAST(YHBH AS NVARCHAR(50)) IN ({ph}) OR MCPY IN ({ph}) OR YHMC IN ({ph})"
)


def fetch_user_names(cursor, usernames):
    """
    username -> 姓名（登录标识里的前一段）。
    deleted_by 是登录名，按 YHBH / MCPY / YHMC 任一列匹配 USERS，取 YHMC 作姓名。
    查不到就原样显示标识，不影响导出。
    """
    usernames = [str(x).strip() for x in (usernames or []) if str(x or "").strip()]
    names = {}
    if not usernames or not USER_NAME_SQL:
        return names

    # 内网档案用户的登录名形如 archive_288（日志里出现过），真实用户编号是后面那段数字，
    # 查询前把前缀去掉，命中后两种写法都登记成别名
    def _keys(u):
        ks = [u]
        if u.lower().startswith(ARCHIVE_PREFIX):
            ks.append(u[len(ARCHIVE_PREFIX) :])
        return [k for k in ks if k]

    query = []
    for u in usernames:
        for k in _keys(u):
            if k not in query:
                query.append(k)

    chunk = 200
    repeat = USER_NAME_SQL.count("{ph}") or 1
    for i in range(0, len(query), chunk):
        part = query[i : i + chunk]
        ph = ",".join(["?"] * len(part))
        try:
            cursor.execute(USER_NAME_SQL.format(ph=ph), part * repeat)
            for row in cursor.fetchall():
                yhbh, yhmc, mcpy = row[0], row[1], row[2]
                mc = (yhmc or "").strip()
                if not mc:
                    continue
                # 编号 / 拼音码 / 姓名 三列都登记，deleted_by 存哪个都查得到
                for alias in (yhbh, mcpy, yhmc):
                    if alias is not None and str(alias).strip():
                        names[str(alias).strip()] = mc
                if yhbh is not None and str(yhbh).strip():
                    names[f"{ARCHIVE_PREFIX}{str(yhbh).strip()}"] = mc
        except Exception as e:
            logger.warning(f"作废人姓名查询失败（检查 USER_NAME_SQL）: {e}")
            break
    return names


def _txt(v):
    """单元格文本：日期统一 YYYY-MM-DD，其余原样，不截断（"1981.03、1981.05"不能被切）"""
    if v is None:
        return ""
    if hasattr(v, "strftime"):
        return v.strftime("%Y-%m-%d")
    return str(v).strip()


def _fmt_date(v):
    """batch_date 可能是 datetime/date/字符串，统一成 YYYY-MM-DD"""
    if not v:
        return ""
    if hasattr(v, "strftime"):
        return v.strftime("%Y-%m-%d")
    return str(v)[:10]


def decorate_details(persons, records_map, unit_map):
    """
    给人员补上下钻要展示的常用信息：
    UNIT(单位) / STATUS / VALID_COUNT / PENDING_COUNT / FIRST_MET / LAST_MET / RECORDS
    单位只认 DEPART，查不到就留空，不做任何猜测性兜底
    """
    out = []
    for p in persons:
        rsid = p["RSID"]
        recs = records_map.get(rsid, [])
        valid = [r for r in recs if r["status"] == "有效"]
        pending = [r for r in recs if r["status"] == "待上会"]
        dates = sorted(d for d in (_fmt_date(r["batch_date"]) for r in valid) if d)

        d = dict(p)
        d["UNIT"] = unit_map.get(rsid) or ""
        d["STATUS"] = "已上会" if valid else "未上会"
        d["VALID_COUNT"] = len(valid)
        d["PENDING_COUNT"] = len(pending)
        d["FIRST_MET"] = dates[0] if dates else ""
        d["LAST_MET"] = dates[-1] if dates else ""
        d["RECORDS"] = recs
        out.append(d)
    return out
