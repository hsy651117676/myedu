"""
档案人员维护：补充信息
this: myedu/main/views/archives/supplement.py
html: myedu/templates/archives/person_supplement.html, myedu/templates/archives/person_supplement_js.html
mssql: Z_supplement（存储过程 Z_supplement_EDIT）
route: /archives/person-supplement/, /archives/api/supplement/, /archives/api/supplement-save/
permission: @archive_perm_required + _rsid_token（写操作）
note: 补充信息增查改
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

SALT = "supplement-edit"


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
def person_supplement_view(request):
    return render(request, "archives/person_supplement.html")


@login_required
@archive_perm_required(json_response=True)
def supplement_data_api(request):
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return err

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            "{CALL Z_supplement_EDIT(?, ?, '', '', '', 'SELECT')}",
            (rsid, _get_yhbh(request)),
        )
        cols = [col[0] for col in cursor.description]
        row = cursor.fetchone()
        data = dict(zip(cols, row)) if row else {}
        cursor.close()

        return JsonResponse(
            {
                "code": 0,
                "data": data,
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
def supplement_save_api(request):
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

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            "{CALL Z_supplement_EDIT(?, ?, ?, ?, ?, 'UPDATE')}",
            (
                rsid,
                _get_yhbh(request),
                data.get("assessmentResults", ""),
                data.get("reward", ""),
                data.get("resume", ""),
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
