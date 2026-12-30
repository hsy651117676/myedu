"""
档案人员维护：家庭成员
this: myedu/main/views/archives/family.py
html: templates/archives/person_family.html, templates/archives/person_family_js.html
mssql: Z_FamilyMembers
route: /archives/person-family/, /archives/api/family/, /archives/api/family-save/
permission: @archive_perm_required + _rsid_token（写操作）
note: 家庭成员增查改
      字段与 Z_FamilyMembers 实际列一一对齐：
      称谓 appellation / 姓名 name / 性别 sex / 身份证号 idCard /
      出生年月 CSNY / 政治面貌 PoliticalLandscape / 工作单位及职务 workUnit
      年龄不落库（原 nianling 列不存在），前端按出生年月现算
      保存按主键 id 定位行（表里存在重复 rsid+serialNumber、以及序号为 NULL 的行，
      按序号定位会改错行或重复插入）；没有 id 的新行才退回按 rsid+serialNumber 判重
"""

from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from main.utils import _get_conn
import json
import logging
from main.utils.decorators import archive_perm_required, _is_admin, _rsid_in_perm
from main.utils.token_utils import make_token, parse_token

logger = logging.getLogger(__name__)

SALT = "family-edit"


def _get_yhbh(request):
    try:
        return request.user.profile.yhbh or 0
    except:
        return 0


def _s(v):
    """表单值统一成去首尾空白的字符串：None / 数字 / 空串都归一，别把 None 写进库"""
    if v is None:
        return ""
    return str(v).strip()


def _i(v):
    """整数归一：None / 空串 / 非数字都当 0（id、serialNumber 用）"""
    try:
        return int(v)
    except (ValueError, TypeError):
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


@login_required
@archive_perm_required
def person_family_view(request):
    return render(request, "archives/person_family.html")


@login_required
@archive_perm_required(json_response=True)
def family_data_api(request):
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return err

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            # id 是后加的自增主键，一并带出去：保存时按 id 改，一行只动一行
            "SELECT id, serialNumber, appellation AS 称谓, name AS 姓名, sex AS 性别, "
            "idCard AS 身份证号, CSNY AS 出生年月, PoliticalLandscape AS 政治面貌, "
            "workUnit AS 工作单位及职务 "
            "FROM Z_FamilyMembers WHERE rsid=? ORDER BY serialNumber, id",
            (rsid,),
        )
        cols = [col[0] for col in cursor.description]
        # 库里这几列都可空，NULL 直接回给前端会渲染成 "None"，统一成空串
        rows = [
            {k: ("" if v is None else v) for k, v in zip(cols, r)}
            for r in cursor.fetchall()
        ]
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
@csrf_exempt
def family_save_api(request):
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
    except:
        return JsonResponse({"code": 400})

    rsid_str = parse_token(data.get("_rsid_token"), salt=SALT)
    if rsid_str is None:
        return JsonResponse({"code": 403, "msg": "令牌无效或已过期"})
    rsid = int(rsid_str)

    if not _is_admin(request):
        archive_user = request.session.get("archive_user", {})
        if not _rsid_in_perm(rsid, archive_user):
            return JsonResponse({"code": 403, "msg": "无权限"})

    rows = data.get("rows", [])
    if not rows:
        return JsonResponse({"code": 400})

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        for row in rows:
            sn = _i(row.get("serialNumber"))
            rid = _i(row.get("id"))
            vals = (
                _s(row.get("称谓")),
                _s(row.get("姓名")),
                _s(row.get("性别")),
                _s(row.get("身份证号")),
                _s(row.get("出生年月")),
                _s(row.get("政治面貌")),
                _s(row.get("工作单位及职务")),
            )

            # 优先按主键 id 改：库里存在重复 (rsid, serialNumber)，也有一批序号为 NULL 的行，
            # 按 rsid+serialNumber 定位时——重复的会一次改掉多行，NULL 的永远匹配不到、
            # 每保存一次就多插一条。带上 id 之后这两种情况都不会再扩大。
            hit = False
            if rid:
                cursor.execute(
                    "SELECT COUNT(*) FROM Z_FamilyMembers WHERE id=? AND rsid=?",
                    (rid, rsid),
                )
                hit = cursor.fetchone()[0] > 0
            if hit:
                cursor.execute(
                    "UPDATE Z_FamilyMembers SET appellation=?, name=?, sex=?, idCard=?, "
                    "CSNY=?, PoliticalLandscape=?, workUnit=?, serialNumber=? "
                    "WHERE id=?",
                    vals + (sn, rid),
                )
                continue

            # 退路：新加的行（页面还没刷新、没有 id），或老页面没带 id 的情况
            cursor.execute(
                "SELECT COUNT(*) FROM Z_FamilyMembers WHERE rsid=? AND serialNumber=?",
                (rsid, sn),
            )
            if cursor.fetchone()[0] > 0:
                cursor.execute(
                    "UPDATE Z_FamilyMembers SET appellation=?, name=?, sex=?, idCard=?, "
                    "CSNY=?, PoliticalLandscape=?, workUnit=? "
                    "WHERE rsid=? AND serialNumber=?",
                    vals + (rsid, sn),
                )
            else:
                cursor.execute(
                    "INSERT INTO Z_FamilyMembers "
                    "(rsid, serialNumber, appellation, name, sex, idCard, CSNY, PoliticalLandscape, workUnit) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (rsid, sn) + vals,
                )
        conn.commit()
        cursor.close()
        return JsonResponse({"code": 0, "msg": "保存成功"})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()
