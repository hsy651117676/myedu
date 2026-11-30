"""
档案人员维护：家庭成员
this: myedu/main/views/archives/family.py
html: templates/archives/person_family.html, templates/archives/person_family_js.html
mssql: Z_FamilyMembers
route: /archives/person-family/, /archives/api/family/, /archives/api/family-save/
permission: @archive_perm_required + _rsid_token（写操作）
note: 家庭成员增查改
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
            "SELECT serialNumber, appellation AS 称谓, name AS 姓名, sex AS 性别, IDCard AS 身份证号, workUnit AS 工作单位及职务 FROM Z_FamilyMembers WHERE rsid=? ORDER BY serialNumber",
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
            try:
                sn = int(row.get("serialNumber", 0))
            except (ValueError, TypeError):
                sn = 0
            cursor.execute(
                "SELECT COUNT(*) FROM Z_FamilyMembers WHERE rsid=? AND serialNumber=?",
                (rsid, sn),
            )
            if cursor.fetchone()[0] > 0:
                cursor.execute(
                    "UPDATE Z_FamilyMembers SET appellation=?, name=?, sex=?, IDCard=?, workUnit=? WHERE rsid=? AND serialNumber=?",
                    (
                        row.get("称谓", ""),
                        row.get("姓名", ""),
                        row.get("性别", ""),
                        row.get("身份证号", ""),
                        row.get("工作单位及职务", ""),
                        rsid,
                        sn,
                    ),
                )
            else:
                cursor.execute(
                    "INSERT INTO Z_FamilyMembers (rsid, serialNumber, appellation, name, sex, IDCard, workUnit) VALUES (?,?,?,?,?,?,?)",
                    (
                        rsid,
                        sn,
                        row.get("称谓", ""),
                        row.get("姓名", ""),
                        row.get("性别", ""),
                        row.get("身份证号", ""),
                        row.get("工作单位及职务", ""),
                    ),
                )
        conn.commit()
        cursor.close()
        return JsonResponse({"code": 0, "msg": "保存成功"})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()
