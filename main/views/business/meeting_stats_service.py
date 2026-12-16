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
    """
    result = {}
    rsids = [int(x) for x in rsids if x is not None]
    if not rsids:
        return result
    rsid_sql = ",".join(str(x) for x in rsids)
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
                    "batch_date": r["batch_date"] or "",
                    "meeting_type": r["meeting_type"] or "",
                    "status": st,
                    "deleted_at": str(r["deleted_at"]) if r["deleted_at"] else "",
                    "delete_reason": r["delete_reason"] or "",
                    "deleted_by": r["deleted_by"] or "",
                }
            )
        out[rsid] = items
    return out
