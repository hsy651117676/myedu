"""
档案人员维护：干部任免审批表
this: main/views/archives/cadre.py
html: templates/archives/person_cadre.html, templates/archives/person_cadre_js.html
mssql: CADREAPPROVE、RS_INFO、Z_FamilyMembers（存储过程 Z_supplement_EDIT）
route: /archives/person-cadre/, /archives/api/cadre-list/, /archives/api/cadre-detail/, /archives/api/cadre-save/, /archives/api/cadre-add/, /archives/api/cadre-delete/, /archives/api/cadre-extract/, /archives/api/cadre-export/, /archives/api/cadre-print/
permission: @archive_perm_required + _rsid_token（防篡改 rsid）
note: 任免表增删改查 + 从 RS_INFO 提取 + 导出 Excel；照片存文件系统
"""

from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from main.utils import _get_conn
import json
import logging
import base64
import os
from io import BytesIO
from urllib.parse import quote
from django.conf import settings
import openpyxl
from main.utils.decorators import archive_perm_required, _is_admin, _rsid_in_perm
from main.utils.token_utils import make_token, parse_token
from django.http import HttpResponse
import pyodbc
from main.utils.date_utils import birth_with_age
from openpyxl.styles import Alignment, Font, Border, Side
from main.utils.string_utils import wrap_text
from django.template.loader import render_to_string
from django.core.cache import cache
from weasyprint import HTML
import hashlib

logger = logging.getLogger(__name__)

SALT = "cadre-edit"

# ==================== 字段长度校验（严格按 CADREAPPROVE 真实表结构） ====================
# 依据：INFORMATION_SCHEMA.COLUMNS 查询结果
FIELD_LIMITS = {
    # 基本信息
    "CSNY": 20,
    "JG": 50,
    "JRSJ": 20,
    "JL": 2000,
    "MZ": 20,
    "XB": 20,
    "XM": 50,
    "ZZMM": 20,
    "BMMC": 50,
    "HEALTH": 10,
    "ZHUANYEJISHUZHIWU": 50,
    "XIANRENZHIWU": 1000,
    "NIRENZHIWU": 1000,
    "NIMIANZHIWU": 1000,
    "JIANGCHENGQINGKUANG": 1000,
    "YEARCHECK": 1000,
    "RENMIANREASON": 50,
    "CHENGBAODANWEI": 1000,
    "SHENPIJIGUANYIJIAN": 1000,
    "CHUSHENGDI": 180,
    "WORKTIME": 20,
    "QUANRIZIJIAOYU": 50,
    "QUANRIZIYXZY": 100,
    "ZAIZHIJIAOYU": 50,
    "ZAIZHIYXZY": 100,
    "NL": 10,
    "ZHUANCHANG": 50,
    "XZJGYJ": 2000,
    # 家庭成员 1~7（真实表结构：NIANLING 仅 2 位，ZHENGZHIMIANMAO 仅 10 位，UNITANDZHIWU 仅 50 位）
    **{f"CSNY{n}": 20 for n in range(1, 8)},
    **{f"CHENGWEI{n}": 20 for n in range(1, 8)},
    **{f"XINGMING{n}": 20 for n in range(1, 8)},
    **{f"NIANLING{n}": 2 for n in range(1, 8)},
    **{f"ZHENGZHIMIANMAO{n}": 10 for n in range(1, 8)},
    **{f"UNITANDZHIWU{n}": 50 for n in range(1, 8)},
}

# 字段中文名（用于提示用户）
FIELD_LABELS = {
    "CSNY": "出生年月",
    "JG": "籍贯",
    "JRSJ": "计算年龄年份",
    "JL": "简历",
    "MZ": "民族",
    "XB": "性别",
    "XM": "姓名",
    "ZZMM": "政治面貌",
    "BMMC": "表名称",
    "HEALTH": "健康状况",
    "ZHUANYEJISHUZHIWU": "专业技术职务",
    "XIANRENZHIWU": "现任职务",
    "NIRENZHIWU": "拟任职务",
    "NIMIANZHIWU": "拟免职务",
    "JIANGCHENGQINGKUANG": "奖惩情况",
    "YEARCHECK": "年度考核",
    "RENMIANREASON": "任免理由",
    "CHENGBAODANWEI": "呈报单位",
    "SHENPIJIGUANYIJIAN": "审批机关意见",
    "CHUSHENGDI": "出生地",
    "WORKTIME": "参工时间",
    "QUANRIZIJIAOYU": "全日制教育",
    "QUANRIZIYXZY": "全日制学校专业",
    "ZAIZHIJIAOYU": "在职教育",
    "ZAIZHIYXZY": "在职学校专业",
    "NL": "年龄",
    "ZHUANCHANG": "熟悉专业特长",
    "XZJGYJ": "行政机关意见",
}


def _member_label(col):
    """成员字段中文名"""
    if col.startswith("CSNY") and col[4:].isdigit():
        return f"家庭成员{col[4:]}出生年月"
    if col.startswith("CHENGWEI"):
        return f"家庭成员{col[8:]}称谓"
    if col.startswith("XINGMING"):
        return f"家庭成员{col[8:]}姓名"
    if col.startswith("NIANLING"):
        return f"家庭成员{col[8:]}年龄"
    if col.startswith("ZHENGZHIMIANMAO"):
        return f"家庭成员{col[14:]}政治面貌"
    if col.startswith("UNITANDZHIWU"):
        return f"家庭成员{col[12:]}工作单位"
    return None


def _validate_lengths(data):
    """
    按真实表结构校验字段长度，返回超长字段列表（空列表表示全部合法）。
    注意：前端成员字段 csnyN 是小写，这里统一 upper() 后比对 FIELD_LIMITS，
    但返回 raw_key 保留原始字段名，供前端高亮对应输入框。
    """
    over = []
    seen = set()

    for raw_key, value in data.items():
        if raw_key in ("id", "_rsid_token", "rsid"):
            continue
        if not isinstance(value, str):
            continue
        col = raw_key.upper()
        if col in seen:
            continue
        seen.add(col)

        limit = FIELD_LIMITS.get(col)
        if limit is None:
            continue
        if len(value) <= limit:
            continue

        label = FIELD_LABELS.get(col) or _member_label(col) or col
        over.append(
            {
                "field": col,
                "raw_key": raw_key,
                "label": label,
                "current": len(value),
                "limit": limit,
                "overflow": len(value) - limit,
                "value_preview": value[:50],
            }
        )

    return over


def _get_yhbh(request):
    try:
        return request.user.profile.yhbh or 0
    except Exception:
        return 0


def _parse_rsid_or_403(request, raw_rsid):
    try:
        rsid = int(raw_rsid)
    except (ValueError, TypeError):
        return None, JsonResponse({"code": 400, "msg": "rsid 格式错误"})

    if not _is_admin(request):
        archive_user = request.session.get("archive_user", {})
        if not _rsid_in_perm(rsid, archive_user):
            return None, JsonResponse({"code": 403, "msg": "无权限"})

    return rsid, None


def _find_cadre_photo(rsid, cadre_id):
    base_dir = os.path.join(
        settings.SCAN_IMAGE_BASE_DIR,
        "PERSON",
        str(rsid).zfill(8),
        "IMG",
    )
    for fname in (f"{cadre_id}.jpg", "001.jpg"):
        p = os.path.join(base_dir, fname)
        if os.path.exists(p):
            return p
    return None


@login_required
@archive_perm_required
def person_cadre_view(request):
    return render(request, "archives/person_cadre.html")


@login_required
@archive_perm_required(json_response=True)
def cadre_list_api(request):
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return err
    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT ID, BMMC AS 名称, XM AS 姓名, XIANRENZHIWU AS 现任职务 FROM CADREAPPROVE WHERE RSID=? ORDER BY ID",
            (rsid,),
        )
        cols = [col[0] for col in cursor.description]
        rows = [dict(zip(cols, r)) for r in cursor.fetchall()]
        cursor.close()

        return JsonResponse(
            {
                "code": 0,
                "data": rows,
                "_rsid_token": make_token(rsid, salt=SALT),
            }
        )
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
@archive_perm_required(json_response=True)
def cadre_detail_api(request):
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return err

    cadre_id = request.GET.get("id", "0")
    try:
        cadre_id = int(cadre_id)
    except (ValueError, TypeError):
        return JsonResponse({"code": 400, "msg": "id 格式错误"})

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM CADREAPPROVE WHERE ID=?", (cadre_id,))
        cols = [col[0] for col in cursor.description]
        row = cursor.fetchone()
        data = dict(zip(cols, row)) if row else {}
        cursor.close()

        data["DQZP"] = ""
        photo_path = _find_cadre_photo(rsid, cadre_id)
        if photo_path:
            with open(photo_path, "rb") as f:
                data["DQZP"] = base64.b64encode(f.read()).decode()

        return JsonResponse({"code": 0, "data": data})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
@csrf_exempt
def cadre_save_api(request):
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({"code": 400})

    # 从 token 解 rsid
    rsid_str = parse_token(data.get("_rsid_token"), salt=SALT)
    if rsid_str is None:
        return JsonResponse({"code": 403, "msg": "令牌无效或已过期"})
    rsid = int(rsid_str)

    # 权限校验
    if not _is_admin(request):
        archive_user = request.session.get("archive_user", {})
        if not _rsid_in_perm(rsid, archive_user):
            return JsonResponse({"code": 403, "msg": "无权限"})

    cadre_id = data.get("id", 0)
    try:
        cadre_id = int(cadre_id)
    except (ValueError, TypeError):
        return JsonResponse({"code": 400, "msg": "id 格式错误"})

    # ★ 按真实表结构校验长度，超长直接返回 422，不写库
    over = _validate_lengths(data)
    if over:
        return JsonResponse(
            {
                "code": 422,
                "msg": f"有 {len(over)} 个字段超长，请修改后再保存",
                "over_fields": over,
            }
        )

    # 照片写文件
    dqzp = data.get("DQZP", "")
    if dqzp and isinstance(dqzp, str) and cadre_id and cadre_id > 0:
        if "," in dqzp:
            dqzp = dqzp.split(",", 1)[1]
        try:
            dqzp_bytes = base64.b64decode(dqzp)
            base_dir = os.path.join(
                settings.SCAN_IMAGE_BASE_DIR,
                "PERSON",
                str(rsid).zfill(8),
                "IMG",
            )
            os.makedirs(base_dir, exist_ok=True)
            with open(os.path.join(base_dir, f"{cadre_id}.jpg"), "wb") as f:
                f.write(dqzp_bytes)
        except Exception as e:
            logger.error(f"照片保存失败: {e}")

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        if cadre_id > 0:
            cursor.execute(
                "UPDATE CADREAPPROVE SET CSNY=?, JG=?, JRSJ=?, JL=?, MZ=?, XB=?, XM=?, ZZMM=?, BMMC=?, HEALTH=?, ZHUANYEJISHUZHIWU=?, XIANRENZHIWU=?, NIRENZHIWU=?, NIMIANZHIWU=?, JIANGCHENGQINGKUANG=?, YEARCHECK=?, RENMIANREASON=?, CHENGBAODANWEI=?, SHENPIJIGUANYIJIAN=?, CHENGWEI1=?, XINGMING1=?, NIANLING1=?, ZHENGZHIMIANMAO1=?, UNITANDZHIWU1=?, CHENGWEI2=?, XINGMING2=?, NIANLING2=?, ZHENGZHIMIANMAO2=?, UNITANDZHIWU2=?, CHENGWEI3=?, XINGMING3=?, NIANLING3=?, ZHENGZHIMIANMAO3=?, UNITANDZHIWU3=?, CHENGWEI4=?, XINGMING4=?, NIANLING4=?, ZHENGZHIMIANMAO4=?, UNITANDZHIWU4=?, CHENGWEI5=?, XINGMING5=?, NIANLING5=?, ZHENGZHIMIANMAO5=?, UNITANDZHIWU5=?, CHENGWEI6=?, XINGMING6=?, NIANLING6=?, ZHENGZHIMIANMAO6=?, UNITANDZHIWU6=?, CHENGWEI7=?, XINGMING7=?, NIANLING7=?, ZHENGZHIMIANMAO7=?, UNITANDZHIWU7=?, ZHUANCHANG=?, XZJGYJ=?, CHUSHENGDI=?, WORKTIME=?, QUANRIZIJIAOYU=?, QUANRIZIYXZY=?, ZAIZHIJIAOYU=?, ZAIZHIYXZY=?, NL=?, CSNY1=?, CSNY2=?, CSNY3=?, CSNY4=?, CSNY5=?, CSNY6=?, CSNY7=? WHERE ID=?",
                (
                    data.get("CSNY", ""),
                    data.get("JG", ""),
                    data.get("JRSJ", ""),
                    data.get("JL", ""),
                    data.get("MZ", ""),
                    data.get("XB", ""),
                    data.get("XM", ""),
                    data.get("ZZMM", ""),
                    data.get("BMMC", ""),
                    data.get("HEALTH", ""),
                    data.get("ZHUANYEJISHUZHIWU", ""),
                    data.get("XIANRENZHIWU", ""),
                    data.get("NIRENZHIWU", ""),
                    data.get("NIMIANZHIWU", ""),
                    data.get("JIANGCHENGQINGKUANG", ""),
                    data.get("YEARCHECK", ""),
                    data.get("RENMIANREASON", ""),
                    data.get("CHENGBAODANWEI", ""),
                    data.get("SHENPIJIGUANYIJIAN", ""),
                    data.get("CHENGWEI1", ""),
                    data.get("XINGMING1", ""),
                    data.get("NIANLING1", ""),
                    data.get("ZHENGZHIMIANMAO1", ""),
                    data.get("UNITANDZHIWU1", ""),
                    data.get("CHENGWEI2", ""),
                    data.get("XINGMING2", ""),
                    data.get("NIANLING2", ""),
                    data.get("ZHENGZHIMIANMAO2", ""),
                    data.get("UNITANDZHIWU2", ""),
                    data.get("CHENGWEI3", ""),
                    data.get("XINGMING3", ""),
                    data.get("NIANLING3", ""),
                    data.get("ZHENGZHIMIANMAO3", ""),
                    data.get("UNITANDZHIWU3", ""),
                    data.get("CHENGWEI4", ""),
                    data.get("XINGMING4", ""),
                    data.get("NIANLING4", ""),
                    data.get("ZHENGZHIMIANMAO4", ""),
                    data.get("UNITANDZHIWU4", ""),
                    data.get("CHENGWEI5", ""),
                    data.get("XINGMING5", ""),
                    data.get("NIANLING5", ""),
                    data.get("ZHENGZHIMIANMAO5", ""),
                    data.get("UNITANDZHIWU5", ""),
                    data.get("CHENGWEI6", ""),
                    data.get("XINGMING6", ""),
                    data.get("NIANLING6", ""),
                    data.get("ZHENGZHIMIANMAO6", ""),
                    data.get("UNITANDZHIWU6", ""),
                    data.get("CHENGWEI7", ""),
                    data.get("XINGMING7", ""),
                    data.get("NIANLING7", ""),
                    data.get("ZHENGZHIMIANMAO7", ""),
                    data.get("UNITANDZHIWU7", ""),
                    data.get("ZHUANCHANG", ""),
                    data.get("XZJGYJ", ""),
                    data.get("CHUSHENGDI", ""),
                    data.get("WORKTIME", ""),
                    data.get("QUANRIZIJIAOYU", ""),
                    data.get("QUANRIZIYXZY", ""),
                    data.get("ZAIZHIJIAOYU", ""),
                    data.get("ZAIZHIYXZY", ""),
                    data.get("NL", ""),
                    data.get("csny1", ""),
                    data.get("csny2", ""),
                    data.get("csny3", ""),
                    data.get("csny4", ""),
                    data.get("csny5", ""),
                    data.get("csny6", ""),
                    data.get("csny7", ""),
                    cadre_id,
                ),
            )
        else:
            cursor.execute(
                "INSERT INTO CADREAPPROVE (RSID, CSNY, JG, JRSJ, JL, MZ, XB, XM, ZZMM, BMMC, HEALTH, ZHUANYEJISHUZHIWU, XIANRENZHIWU, NIRENZHIWU, NIMIANZHIWU, JIANGCHENGQINGKUANG, YEARCHECK, RENMIANREASON, CHENGBAODANWEI, SHENPIJIGUANYIJIAN, CHENGWEI1, XINGMING1, NIANLING1, ZHENGZHIMIANMAO1, UNITANDZHIWU1, CHENGWEI2, XINGMING2, NIANLING2, ZHENGZHIMIANMAO2, UNITANDZHIWU2, CHENGWEI3, XINGMING3, NIANLING3, ZHENGZHIMIANMAO3, UNITANDZHIWU3, CHENGWEI4, XINGMING4, NIANLING4, ZHENGZHIMIANMAO4, UNITANDZHIWU4, CHENGWEI5, XINGMING5, NIANLING5, ZHENGZHIMIANMAO5, UNITANDZHIWU5, CHENGWEI6, XINGMING6, NIANLING6, ZHENGZHIMIANMAO6, UNITANDZHIWU6, CHENGWEI7, XINGMING7, NIANLING7, ZHENGZHIMIANMAO7, UNITANDZHIWU7, ZHUANCHANG, XZJGYJ, CHUSHENGDI, WORKTIME, QUANRIZIJIAOYU, QUANRIZIYXZY, ZAIZHIJIAOYU, ZAIZHIYXZY, NL, CSNY1, CSNY2, CSNY3, CSNY4, CSNY5, CSNY6, CSNY7) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    rsid,
                    data.get("CSNY", ""),
                    data.get("JG", ""),
                    data.get("JRSJ", ""),
                    data.get("JL", ""),
                    data.get("MZ", ""),
                    data.get("XB", ""),
                    data.get("XM", ""),
                    data.get("ZZMM", ""),
                    data.get("BMMC", "干部任免审批表"),
                    data.get("HEALTH", ""),
                    data.get("ZHUANYEJISHUZHIWU", ""),
                    data.get("XIANRENZHIWU", ""),
                    data.get("NIRENZHIWU", ""),
                    data.get("NIMIANZHIWU", ""),
                    data.get("JIANGCHENGQINGKUANG", ""),
                    data.get("YEARCHECK", ""),
                    data.get("RENMIANREASON", ""),
                    data.get("CHENGBAODANWEI", ""),
                    data.get("SHENPIJIGUANYIJIAN", ""),
                    data.get("CHENGWEI1", ""),
                    data.get("XINGMING1", ""),
                    data.get("NIANLING1", ""),
                    data.get("ZHENGZHIMIANMAO1", ""),
                    data.get("UNITANDZHIWU1", ""),
                    data.get("CHENGWEI2", ""),
                    data.get("XINGMING2", ""),
                    data.get("NIANLING2", ""),
                    data.get("ZHENGZHIMIANMAO2", ""),
                    data.get("UNITANDZHIWU2", ""),
                    data.get("CHENGWEI3", ""),
                    data.get("XINGMING3", ""),
                    data.get("NIANLING3", ""),
                    data.get("ZHENGZHIMIANMAO3", ""),
                    data.get("UNITANDZHIWU3", ""),
                    data.get("CHENGWEI4", ""),
                    data.get("XINGMING4", ""),
                    data.get("NIANLING4", ""),
                    data.get("ZHENGZHIMIANMAO4", ""),
                    data.get("UNITANDZHIWU4", ""),
                    data.get("CHENGWEI5", ""),
                    data.get("XINGMING5", ""),
                    data.get("NIANLING5", ""),
                    data.get("ZHENGZHIMIANMAO5", ""),
                    data.get("UNITANDZHIWU5", ""),
                    data.get("CHENGWEI6", ""),
                    data.get("XINGMING6", ""),
                    data.get("NIANLING6", ""),
                    data.get("ZHENGZHIMIANMAO6", ""),
                    data.get("UNITANDZHIWU6", ""),
                    data.get("CHENGWEI7", ""),
                    data.get("XINGMING7", ""),
                    data.get("NIANLING7", ""),
                    data.get("ZHENGZHIMIANMAO7", ""),
                    data.get("UNITANDZHIWU7", ""),
                    data.get("ZHUANCHANG", ""),
                    data.get("XZJGYJ", ""),
                    data.get("CHUSHENGDI", ""),
                    data.get("WORKTIME", ""),
                    data.get("QUANRIZIJIAOYU", ""),
                    data.get("QUANRIZIYXZY", ""),
                    data.get("ZAIZHIJIAOYU", ""),
                    data.get("ZAIZHIYXZY", ""),
                    data.get("NL", ""),
                    data.get("csny1", ""),
                    data.get("csny2", ""),
                    data.get("csny3", ""),
                    data.get("csny4", ""),
                    data.get("csny5", ""),
                    data.get("csny6", ""),
                    data.get("csny7", ""),
                ),
            )
        conn.commit()
        cursor.close()
        return JsonResponse({"code": 0, "msg": "保存成功"})
    except Exception as e:
        logger.error(f"任免表保存失败: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
@archive_perm_required(json_response=True)
def cadre_add_api(request):
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return err
    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute("SELECT ISNULL(MAX(ID),0)+1 FROM CADREAPPROVE")
        new_id = cursor.fetchone()[0]
        cursor.execute(
            "INSERT INTO CADREAPPROVE (ID, RSID, XM, BMMC) VALUES (?, ?, '', '干部任免审批表')",
            (new_id, rsid),
        )
        conn.commit()
        cursor.execute(
            "SELECT ID, BMMC AS 名称, XM AS 姓名, XIANRENZHIWU AS 现任职务 FROM CADREAPPROVE WHERE RSID=? ORDER BY ID",
            (rsid,),
        )
        rows = [
            dict(zip([col[0] for col in cursor.description], r))
            for r in cursor.fetchall()
        ]
        cursor.close()
        return JsonResponse({"code": 0, "data": rows, "new_id": new_id})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
@archive_perm_required(json_response=True)
def cadre_delete_api(request):
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return err

    cadre_id = request.GET.get("id", "0")
    try:
        cadre_id = int(cadre_id)
    except (ValueError, TypeError):
        return JsonResponse({"code": 400, "msg": "id 格式错误"})

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM CADREAPPROVE WHERE ID=?", (cadre_id,))
        conn.commit()
        cursor.execute(
            "SELECT ID, BMMC AS 名称, XM AS 姓名, XIANRENZHIWU AS 现任职务 FROM CADREAPPROVE WHERE RSID=? ORDER BY ID",
            (rsid,),
        )
        rows = [
            dict(zip([col[0] for col in cursor.description], r))
            for r in cursor.fetchall()
        ]
        cursor.close()
        return JsonResponse({"code": 0, "data": rows})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
@archive_perm_required(json_response=True)
def cadre_extract_api(request):
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return err

    cadre_id = request.GET.get("id", "0")
    try:
        cadre_id = int(cadre_id)
    except (ValueError, TypeError):
        return JsonResponse({"code": 400, "msg": "id 格式错误"})

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT XM, XB, MZ, JG, CHUSHENGDI, CSNY, WORKTIME, ZZMM, JOBUNIT AS XIANRENZHIWU,
                   QUANRIZIXUELI + CHAR(13)+CHAR(10) + ISNULL(QUANRIZIXUEWEI,'') AS QUANRIZIJIAOYU,
                   QUANRIZIYUANXIAO + CHAR(13)+CHAR(10) + ISNULL(QUANRIZIZHUANYE,'') AS QUANRIZIYXZY,
                   ZAIZHIXUELI + CHAR(13)+CHAR(10) + ISNULL(ZAIZHIXUEWEI,'') AS ZAIZHIJIAOYU,
                   ZAIZHIYUANXIAO + CHAR(13)+CHAR(10) + ISNULL(ZAIZHIZHUANYE,'') AS ZAIZHIYXZY,
                   ZYZC AS ZHUANYEJISHUZHIWU, '' AS NL, '' AS JRSJ, '' AS HEALTH,
                   '' AS NIRENZHIWU, '' AS NIMIANZHIWU, '' AS ZHUANCHANG, '' AS XZJGYJ
            FROM RS_INFO WHERE RSID=?
        """,
            (rsid,),
        )
        cols = [col[0] for col in cursor.description]
        row = cursor.fetchone()
        data = dict(zip(cols, row)) if row else {}

        for i in range(1, 8):
            cursor.execute(
                "SELECT appellation, name, csny, PoliticalLandscape, workUnit FROM Z_FamilyMembers WHERE rsid=? AND serialNumber=?",
                (rsid, i),
            )
            fm = cursor.fetchone()
            if fm:
                data[f"CHENGWEI{i}"] = fm[0] or ""
                data[f"XINGMING{i}"] = fm[1] or ""
                data[f"csny{i}"] = fm[2] or ""
                data[f"ZHENGZHIMIANMAO{i}"] = fm[3] or ""
                data[f"UNITANDZHIWU{i}"] = fm[4] or ""

        cursor.execute(
            "{CALL Z_supplement_EDIT(?, ?, '', '', '', 'SELECT')}",
            (rsid, _get_yhbh(request)),
        )
        cols2 = [col[0] for col in cursor.description]
        supp = cursor.fetchone()
        if supp:
            supp_data = dict(zip(cols2, supp))
            data["JL"] = supp_data.get("resume", "")
            data["JIANGCHENGQINGKUANG"] = supp_data.get("reward", "")
            data["YEARCHECK"] = supp_data.get("assessmentResults", "")

        data["DQZP"] = ""

        cursor.close()
        return JsonResponse({"code": 0, "data": data})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
@archive_perm_required(json_response=True)
def cadre_export_api(request):
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return err

    cadre_id = request.GET.get("id", "0")
    try:
        cadre_id = int(cadre_id)
    except (ValueError, TypeError):
        return JsonResponse({"code": 400, "msg": "id 格式错误"})

    export_type = request.GET.get("type", "normal")

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM CADREAPPROVE WHERE ID=?", (cadre_id,))
        cols = [col[0] for col in cursor.description]
        row = cursor.fetchone()
        data = dict(zip(cols, row)) if row else {}
        cursor.close()
    finally:
        if conn:
            conn.close()

    template_path = os.path.join(
        settings.BASE_DIR, "static", "excel_templates", "干部任免审批表.xlsx"
    )
    wb = openpyxl.load_workbook(template_path)
    ws = wb["干部任免审批表"]

    if export_type == "special":
        ws["A1"] = "全国干部人事档案专项审核专用"

    def gv(k, d=""):
        v = data.get(k)
        return str(v) if v is not None else str(d)

    ws["C4"] = gv("XM")
    ws["E4"] = gv("XB")
    ws["H4"] = birth_with_age(gv("CSNY"))
    ws["H4"].alignment = Alignment(wrap_text=True, vertical="center")
    ws["C5"] = gv("MZ")
    ws["E5"] = gv("JG")
    ws["H5"] = gv("CHUSHENGDI")
    ws["C6"] = gv("ZZMM")
    ws["E6"] = gv("WORKTIME")
    ws["H6"] = gv("HEALTH")
    ws["C7"] = gv("ZHUANYEJISHUZHIWU")
    ws["F7"] = gv("ZHUANCHANG")
    ws["D8"] = gv("QUANRIZIJIAOYU")
    ws["H8"] = gv("QUANRIZIYXZY")
    ws["D9"] = gv("ZAIZHIJIAOYU")
    ws["H9"] = gv("ZAIZHIYXZY")
    ws["D10"] = gv("XIANRENZHIWU")
    ws["D11"] = gv("NIRENZHIWU")
    ws["D12"] = gv("NIMIANZHIWU")
    ws["B13"] = wrap_text(gv("JL"))
    ws["B13"].alignment = Alignment(wrap_text=True, vertical="top")
    ws["B14"] = gv("JIANGCHENGQINGKUANG")
    ws["B15"] = gv("YEARCHECK")
    ws["B16"] = gv("RENMIANREASON")
    for i in range(1, 8):
        r = 17 + i
        ws.cell(row=r, column=2).value = gv(f"CHENGWEI{i}")
        ws.cell(row=r, column=4).value = gv(f"XINGMING{i}")
        ws.cell(row=r, column=5).value = birth_with_age(gv(f"CSNY{i}"))
        ws.cell(row=r, column=5).alignment = Alignment(
            wrap_text=True, vertical="center"
        )
        ws.cell(row=r, column=6).value = gv(f"ZHENGZHIMIANMAO{i}")
        ws.cell(row=r, column=8).value = gv(f"UNITANDZHIWU{i}")
    ws["B25"] = gv("CHENGBAODANWEI")
    ws["B26"] = gv("SHENPIJIGUANYIJIAN")
    ws["H26"] = gv("XZJGYJ")

    zp_path = _find_cadre_photo(rsid, cadre_id)
    if zp_path:
        try:
            from openpyxl.drawing.image import Image
            from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, TwoCellAnchor

            img = Image(zp_path)
            img.anchor = TwoCellAnchor(
                _from=AnchorMarker(col=8, colOff=0, row=3, rowOff=0),
                to=AnchorMarker(col=9, colOff=0, row=7, rowOff=0),
            )
            img.anchor.editAs = "twoCell"
            ws.add_image(img)
        except Exception as e:
            print(f"插入照片失败: {e}")

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    resp = HttpResponse(
        buf,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    if export_type == "special":
        filename = f"{gv('XM')}_专审_干部任免审批表.xlsx"
    else:
        filename = f"{gv('XM')}_干部任免审批表.xlsx"
    resp["Content-Disposition"] = f"attachment; filename={quote(filename)}"
    return resp


def _fit_fs(text, w_mm, h_pt, base=14.0, lh=1.4, floor=6.0):
    """按字数选字号，保证塞进 w_mm × h_pt 的框里（不撑破行高）"""
    t = str(text or "")
    if not t.strip():
        return base
    pt = base
    while pt >= floor:
        cpl = max(1, int((w_mm - 3) / (pt * 0.3528) * 0.95))
        lines = 0
        for seg in t.split("\n"):
            lines += max(1, -(-len(seg) // cpl))
        if lines * pt * lh <= h_pt - 3:
            return round(pt, 1)
        pt -= 0.5
    return floor


def _fs_one_line(text, w_mm, base=14.0, floor=6.5):
    """把一段文字压到单行所需字号（用于行高极小、不允许折行的格）"""
    t = str(text or "").replace("\n", "").replace("\r", "").strip()
    if not t:
        return base
    pt = w_mm / (len(t) * 0.3528) * 0.98
    return round(max(floor, min(base, pt)), 1)


def _fit_block(text, w_mm, h_pt, base=14.0, lh=1.4, floor=6.0):
    """返回 (字号, 行距)：先降字号，字号到底再压行距，保证不撑高"""
    t = str(text or "")
    if not t.strip():
        return base, lh
    pt = base
    while pt >= floor:
        cpl = max(1, int((w_mm - 3) / (pt * 0.3528) * 0.95))
        lines = sum(max(1, -(-len(seg) // cpl)) for seg in t.split("\n"))
        if lines * pt * lh <= h_pt - 3:
            return round(pt, 1), lh
        if pt <= 7:
            nl = max(1.05, round((h_pt - 3) / (lines * pt), 2))
            return round(pt, 1), nl
        pt -= 0.5
    return floor, 1.05


# ==================== 打印（A4 纵向 2 页 PDF） ====================
CADRE_PRINT_CACHE_TTL = 300


def _photo_data_uri(rsid, cadre_id):
    """任免表照片转 data URI，供 PDF 内嵌"""
    path = _find_cadre_photo(rsid, cadre_id)
    if not path:
        return ""
    try:
        with open(path, "rb") as f:
            raw = f.read()
        ext = os.path.splitext(path)[1].lower().lstrip(".")
        mime = {"png": "image/png", "bmp": "image/bmp", "gif": "image/gif"}.get(
            ext, "image/jpeg"
        )
        return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
    except Exception:
        logger.warning("任免表照片读取失败 path=%s", path)
        return ""


def _cadre_print_ctx(data, export_type, photo_uri):
    """CADREAPPROVE 一行数据 → 模板上下文（与导出 Excel 的取值口径一致）"""

    def gv(k, d=""):
        v = data.get(k)
        return str(v).strip() if v is not None else str(d)

    fam = []
    for i in range(1, 8):
        fam.append(
            {
                "cw": gv(f"CHENGWEI{i}"),
                "xm": gv(f"XINGMING{i}"),
                "nl": birth_with_age(gv(f"CSNY{i}")),
                "zzmm": gv(f"ZHENGZHIMIANMAO{i}"),
                "dwzw": gv(f"UNITANDZHIWU{i}"),
                # 家庭行高固定 26.25pt，长单位名一律压到单行，避免撑破行高
                "dwzw_fs": _fs_one_line(gv(f"UNITANDZHIWU{i}"), 59.5, base=12.0),
            }
        )

    return {
        "v": {
            "xm": gv("XM"),
            "xb": gv("XB"),
            "csny": birth_with_age(gv("CSNY")),
            "mz": gv("MZ"),
            "jg": gv("JG"),
            "csd": gv("CHUSHENGDI"),
            "zzmm": gv("ZZMM"),
            "gzsj": gv("WORKTIME"),
            "jk": gv("HEALTH"),
            "zjjszw": gv("ZHUANYEJISHUZHIWU"),
            "sc": gv("ZHUANCHANG"),
            "qrjy": gv("QUANRIZIJIAOYU"),
            "qrzy": gv("QUANRIZIYXZY"),
            "zzjy": gv("ZAIZHIJIAOYU"),
            "zzyx": gv("ZAIZHIYXZY"),
            "xrzw": gv("XIANRENZHIWU"),
            "nrzw": gv("NIRENZHIWU"),
            "nmzw": gv("NIMIANZHIWU"),
            "jl": gv("JL"),
            "jccs": gv("JIANGCHENGQINGKUANG"),
            "ndkh": gv("YEARCHECK"),
            "rmly": gv("RENMIANREASON"),
            "cbdw": gv("CHENGBAODANWEI"),
            "spyj": gv("SHENPIJIGUANYIJIAN"),
            "xzgyj": gv("XZJGYJ"),
            "tbr": "",
            "tbsj": "      年  月  日",
            "jl_fs": _fit_block(gv("JL"), 143.6, 288.75, base=12.0, lh=1.5)[0],
            "jl_lh": _fit_block(gv("JL"), 143.6, 288.75, base=12.0, lh=1.5)[1],
            "jccs_fs": _fit_fs(gv("JIANGCHENGQINGKUANG"), 143.6, 93.75),
            "ndkh_fs": _fit_fs(gv("YEARCHECK"), 143.6, 84.0),
            "rmly_fs": _fit_fs(gv("RENMIANREASON"), 143.6, 93.0),
            "cbdw_fs": _fit_fs(gv("CHENGBAODANWEI"), 143.6, 91.5),
            "spyj_fs": _fit_fs(gv("SHENPIJIGUANYIJIAN"), 67.7, 109.5, lh=1.3),
            "xzgyj_fs": _fit_fs(gv("XZJGYJ"), 62.4, 109.5, lh=1.3),
        },
        "fam": fam,
        "photo": photo_uri,
        "special": export_type == "special",
    }


@login_required
@archive_perm_required
def cadre_print_api(request):
    """打印干部任免审批表：A4 纵向 2 页 PDF；type=normal|special"""
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return HttpResponse("无权限访问", status=403)

    try:
        cadre_id = int(request.GET.get("id", "0"))
    except (ValueError, TypeError):
        return HttpResponse("id 格式错误", status=400)

    export_type = request.GET.get("type", "normal")

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM CADREAPPROVE WHERE ID=?", (cadre_id,))
        cols = [col[0] for col in cursor.description]
        row = cursor.fetchone()
        cursor.close()
        if not row:
            return HttpResponse("未找到任免表数据", status=404)
        data = dict(zip(cols, row))

        photo_uri = _photo_data_uri(rsid, cadre_id)

        fp = hashlib.md5(
            (
                repr(sorted((k, str(v)) for k, v in data.items()))
                + export_type
                + ("1" if photo_uri else "0")
            ).encode("utf-8")
        ).hexdigest()
        cache_key = f"cadre_pdf:{rsid}:{cadre_id}:{fp}"
        try:
            cached = cache.get(cache_key)
        except Exception:
            cached = None
        if cached:
            resp = HttpResponse(cached, content_type="application/pdf")
            resp["X-Print-Cache"] = "HIT"
            return resp

        html = render_to_string(
            "archives/print/cadre_rdb.html",
            _cadre_print_ctx(data, export_type, photo_uri),
        )
        buf = BytesIO()
        HTML(string=html, base_url=str(settings.BASE_DIR)).write_pdf(buf)
        pdf = buf.getvalue()
        try:
            cache.set(cache_key, pdf, CADRE_PRINT_CACHE_TTL)
        except Exception:
            pass
        resp = HttpResponse(pdf, content_type="application/pdf")
        resp["X-Print-Cache"] = "MISS"
        return resp
    except Exception as e:
        logger.exception("任免表打印失败 rsid=%s id=%s", rsid, cadre_id)
        return HttpResponse(f"PDF 生成失败：{e}", status=500)
    finally:
        if conn:
            conn.close()
