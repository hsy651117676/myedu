"""
档案人员维护：人员基本信息
this: main/views/archives/person.py
html: templates/archives/person_basic.html, templates/archives/person_basic_js.html
mssql: RS_INFO, YW_INFO
mysql: auth_user, main_userprofile
route: /archives/person-basic/, /archives/api/person-detail/, /archives/api/person-save/,
       /archives/api/person-cqcltzs/
permission: @archive_perm_required + _rsid_token
note: 人员基本信息的修改。人员照片缩略图写进数据库，上传图片存文件

本次新增：
    person_cqcltzs_api —— 差缺材料通知书（干部人事档案专项复审情况通知书）数据接口。
    对应 C# 端 buttonZXSHTZS_Click 里的存储过程 ZXSH_CQCLTZS(@rsid, @userid)，
    返回字段与 RDLC 报表 R_ZXSHTZS 的 DataSet1 一致。
"""

from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from main.cache import redis_cache as cache
from django.conf import settings
import json
import logging
import os
from pypinyin import pinyin, Style
from itertools import product
import pyodbc
from contextlib import contextmanager
from main.utils.field_maps import RS_INFO_MAP, to_frontend, to_backend
from main.utils.xueli import highest_xueli
from main.utils import _get_conn
from main.utils.decorators import archive_perm_required, _is_admin, _rsid_in_perm
from main.utils.token_utils import make_token, parse_token

logger = logging.getLogger(__name__)

# 本模块的 salt（用于令牌签名）
SALT = "person-edit"

# 差缺材料通知书（RDLC DataSet1）的字段清单，用于统一小写键 + 空值归一
CQCLTZS_FIELDS = [
    "name",
    "nation",
    "nationResult",
    "birthDate",
    "birthDateEarliest",
    "birthDateResult",
    "workDate",
    "workDateBased",
    "workDateResult",
    "joinTheParty",
    "joinThePartyResult",
    "fullTimeEducation",
    "inServiceEducation",
    "archivesProblems",
]


@contextmanager
def db():
    conn = cursor = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        yield cursor
        conn.commit()
    except Exception as e:
        logger.error(f"DB Error: {e}")
        if conn:
            try:
                conn.rollback()
            except:
                pass
        raise
    finally:
        if cursor:
            cursor.close()


# ==================== 权限 ====================


def _get_yhbh(request):
    archive_user = request.session.get("archive_user", {})
    if archive_user.get("yhbh"):
        return archive_user["yhbh"]
    try:
        return request.user.profile.yhbh
    except:
        return None


def _check_perm(request):
    return _get_yhbh(request) is not None


# ==================== 页面 ====================


@login_required
@archive_perm_required
def person_view(request):
    return render(request, "archives/person.html")


@login_required
@archive_perm_required
def person_basic_view(request):
    return render(request, "archives/person_basic.html")


@login_required
@archive_perm_required
def person_salary_view(request):
    return render(request, "archives/person_salary.html")


# ==================== 单位列表 ====================


@login_required
def unit_list_api(request):
    try:
        with db() as c:
            c.execute("{CALL z_selectname(0, '')}")
            cols = [col[0] for col in c.description]
            rows = [dict(zip(cols, r)) for r in c.fetchall()]
            data = [
                {"id": r.get("序号"), "name": r.get("单位"), "total": r.get("总人数")}
                for r in rows
            ]
        return JsonResponse({"code": 0, "data": data})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})


# ==================== 人员详情 ====================


@login_required
@archive_perm_required(json_response=True)
def person_detail_api(request):
    rsid = request.GET.get("rsid", "")
    if not rsid:
        return JsonResponse({"code": 400, "msg": "缺少RSID"})

    try:
        rsid_int = int(rsid)
    except (ValueError, TypeError):
        return JsonResponse({"code": 400, "msg": f"RSID格式错误: {rsid}"})

    try:
        with db() as c:
            c.execute("SELECT * FROM RS_INFO WHERE RSID = ?", (rsid_int,))
            cols = [col[0] for col in c.description]
            row = c.fetchone()
            if not row:
                return JsonResponse({"code": 404, "msg": "人员不存在"})
            row_dict = dict(zip(cols, row))

            c.execute("SELECT GH, CH FROM YW_INFO WHERE RSID = ?", (rsid_int,))
            yw = c.fetchone()

        data = to_frontend(row_dict, RS_INFO_MAP)
        data["柜号"] = yw[0] or "" if yw else ""
        data["层号"] = yw[1] or "" if yw else ""
        data["rsid"] = rsid

        # ===== 派生字段：各自 try，算不出就空着 =====
        # 年龄
        try:
            csny = data.get("出生年月", "")
            if csny and len(csny) >= 6:
                from datetime import datetime

                now = datetime.now()
                age = now.year - int(csny[:4])
                if now.month < int(csny[4:6]):
                    age -= 1
                data["年龄"] = str(age)
            else:
                data["年龄"] = ""
        except Exception:
            data["年龄"] = ""

        # 工龄
        try:
            worktime = data.get("参工时间", "")
            tzsj = data.get("退休时间", "")
            if worktime and len(worktime) >= 6:
                from datetime import datetime

                now = datetime.now()
                end_y, end_m = now.year, now.month
                if tzsj and len(tzsj) >= 6:
                    end_y, end_m = int(tzsj[:4]), int(tzsj[4:6])
                years = end_y - int(worktime[:4])
                months = end_m - int(worktime[4:6])
                if months < 0:
                    years -= 1
                    months += 12
                data["工龄"] = f"{years}年{months}个月"
            else:
                data["工龄"] = ""
        except Exception:
            data["工龄"] = ""

        # 退休时间（派生，算不出就不设）
        try:
            if not data.get("退休时间") and data.get("出生年月"):
                csny = data["出生年月"]
                if len(csny) >= 6:
                    y, m = int(csny[:4]), int(csny[4:6])
                    data["退休时间"] = (
                        f"{y + (60 if data.get('性别') == '男' else 55)}{m:02d}"
                    )
        except Exception:
            pass

        # 照片
        try:
            if row_dict.get("DQZP"):
                import base64

                data["照片"] = (
                    "data:image/jpeg;base64,"
                    + base64.b64encode(row_dict["DQZP"]).decode()
                )
            else:
                data["照片"] = None
        except Exception:
            data["照片"] = None

        # ===== 加 rsid 编辑令牌 =====
        # 默认明文（plain=True），方便调试
        # 将来若要隐藏，改 plain=False
        data["_rsid_token"] = make_token(rsid_int, salt=SALT)

        return JsonResponse({"code": 0, "data": data})

    except Exception as e:
        logger.error(f"详情失败: rsid={rsid}, {e}")
        return JsonResponse({"code": 500, "msg": str(e)})


# ==================== 差缺材料通知书 ====================


@login_required
@archive_perm_required(json_response=True)
def person_cqcltzs_api(request):
    """
    差缺材料通知书数据接口（只读）。

    对应 C# 端：
        sqlhelper.SqlHelper.ExecuteDatasetTypedParams(dasjk, "ZXSH_CQCLTZS", row)
        row = { rsid, userid }
    即 EXEC ZXSH_CQCLTZS @rsid=?, @userid=?
    userid 传当前登录人的 yhbh，与 C# 端 Hshy.z.system_userId 同义。

    返回 data 为 RDLC DataSet1 的字段（键统一为小写，NULL 归一为空串）。
    """
    rsid = request.GET.get("rsid", "")
    if not rsid:
        return JsonResponse({"code": 400, "msg": "缺少RSID"})
    try:
        rsid_int = int(rsid)
    except (ValueError, TypeError):
        return JsonResponse({"code": 400, "msg": f"RSID格式错误: {rsid}"})

    # 权限校验（只读接口，不需要 token）
    if not _is_admin(request):
        archive_user = request.session.get("archive_user", {})
        if not _rsid_in_perm(rsid_int, archive_user):
            return JsonResponse({"code": 403, "msg": "无权限"})

    yhbh = _get_yhbh(request) or 0

    try:
        with db() as c:
            c.execute("EXEC ZXSH_CQCLTZS ?, ?", (rsid_int, yhbh))
            cols = [col[0] for col in c.description]
            row = c.fetchone()

        if not row:
            return JsonResponse({"code": 404, "msg": "该人员没有专项复审记录"})

        raw = dict(zip(cols, row))

        # 键统一小写、NULL -> ""、bytes -> 忽略，避免前端取值踩坑
        lowered = {str(k).lower(): v for k, v in raw.items()}
        data = {}
        for field in CQCLTZS_FIELDS:
            v = lowered.get(field.lower(), "")
            if v is None:
                v = ""
            elif isinstance(v, (bytes, bytearray)):
                v = ""
            else:
                v = str(v).strip()
            data[field.lower()] = v

        return JsonResponse({"code": 0, "data": data})
    except Exception as e:
        logger.error(f"差缺材料通知书查询失败: rsid={rsid}, {e}", exc_info=True)
        return JsonResponse({"code": 500, "msg": f"通知书数据获取失败: {e}"})


# ==================== 保存 ====================


@login_required
@csrf_exempt
def person_save_api(request):
    if request.method != "POST":
        return JsonResponse({"code": 405, "msg": "仅支持POST"})
    try:
        data = json.loads(request.body)
    except:
        return JsonResponse({"code": 400, "msg": "JSON格式错误"})

    # ===== 从 token 解出 rsid，不信前端传的 rsid =====
    rsid_str = parse_token(data.get("_rsid_token"), salt=SALT)
    if rsid_str is None:
        return JsonResponse({"code": 403, "msg": "令牌无效或已过期，请刷新页面"})
    try:
        rsid = int(rsid_str)
    except (ValueError, TypeError):
        return JsonResponse({"code": 403, "msg": "令牌无效"})

    # ===== 权限校验 =====
    if not _is_admin(request):
        archive_user = request.session.get("archive_user", {})
        if not _rsid_in_perm(rsid, archive_user):
            return JsonResponse({"code": 403, "msg": "无权限"})

    db_data = to_backend(data, RS_INFO_MAP)

    # 最高学历按「全日制 / 在职」取高。highest_xueli 接收当前值一起比，
    # 所以天然只升不降——库里有 133 人真实学历高于这两个字段，不能被降级。
    # 三个都判不出时返回 None，此时保留原值不动。
    _whcd = highest_xueli(
        db_data.get("WHCD"),
        db_data.get("QUANRIZIXUELI"),
        db_data.get("ZAIZHIXUELI"),
    )
    if _whcd:
        db_data["WHCD"] = _whcd

    yhbh = _get_yhbh(request) or 0
    strxmpy = gen_strxmpy(db_data.get("XM") or "")

    try:
        with db() as c:
            c.execute(
                """
                EXEC rs_info_EDIT
                    @RSID=?, @userid=?, @XM=?, @XB=?, @MZ=?, @CHUSHENGDI=?, @JG=?, @RYLB=?,
                    @CSNY=?, @WORKTIME=?, @ZZMM=?, @JOINTIME=?, @JOBUNIT=?, @APPOINTTIME=?,
                    @ZW=?, @HSJS=?, @ZYZC=?, @IDCARD=?, @JRSJ=?, @WHCD=?, @SFZH=?, @RYBH=?,
                    @HSGZ=?, @ZN=?, @TZSJ=?, @QSSJ=?, @DUANQUECAILIAO=?,
                    @QUANRIZIXUELI=?, @QUANRIZIYUANXIAO=?, @QUANRIZIZHUANYE=?, @RMSJ=?, @BYSJ=?, @QUANRIZIXUEWEI=?,
                    @ZAIZHIXUELI=?, @ZAIZHIYUANXIAO=?, @ZAIZHIZHUANYE=?, @PPSJ=?, @YGXZ=?, @ZAIZHIXUEWEI=?,
                    @DANGANZHENGLIREN=?, @SHUZIHUACAIJIREN=?, @DANGANJUANSHU=?, @BAOSONGRIQI=?,
                    @DANGANSHENHEREN=?, @SHUZIHUASHENHEREN=?, @BAOSONGDANWEI=?,
                    @QINGKUANSHUOMI=?, @CS=?, @DJYY=?,
                    @GH=?, @CH=?
                """,
                (
                    rsid,
                    yhbh,
                    db_data.get("XM"),
                    db_data.get("XB"),
                    db_data.get("MZ"),
                    db_data.get("CHUSHENGDI"),
                    db_data.get("JG"),
                    db_data.get("RYLB"),
                    db_data.get("CSNY"),
                    db_data.get("WORKTIME"),
                    db_data.get("ZZMM"),
                    db_data.get("JOINTIME"),
                    db_data.get("JOBUNIT"),
                    db_data.get("APPOINTTIME"),
                    db_data.get("ZW"),
                    db_data.get("HSJS"),
                    db_data.get("ZYZC"),
                    db_data.get("IDCARD"),
                    db_data.get("JRSJ"),
                    db_data.get("WHCD"),
                    db_data.get("SFZH"),
                    db_data.get("RYBH"),
                    db_data.get("HSGZ"),
                    db_data.get("ZN"),
                    db_data.get("TZSJ"),
                    db_data.get("QSSJ"),
                    db_data.get("DUANQUECAILIAO"),
                    db_data.get("QUANRIZIXUELI"),
                    db_data.get("QUANRIZIYUANXIAO"),
                    db_data.get("QUANRIZIZHUANYE"),
                    db_data.get("RMSJ"),
                    db_data.get("BYSJ"),
                    db_data.get("QUANRIZIXUEWEI"),
                    db_data.get("ZAIZHIXUELI"),
                    db_data.get("ZAIZHIYUANXIAO"),
                    db_data.get("ZAIZHIZHUANYE"),
                    db_data.get("PPSJ"),
                    db_data.get("YGXZ"),
                    db_data.get("ZAIZHIXUEWEI"),
                    db_data.get("DANGANZHENGLIREN"),
                    db_data.get("SHUZIHUACAIJIREN"),
                    db_data.get("DANGANJUANSHU"),
                    db_data.get("BAOSONGRIQI"),
                    db_data.get("DANGANSHENHEREN"),
                    db_data.get("SHUZIHUASHENHEREN"),
                    db_data.get("BAOSONGDANWEI"),
                    db_data.get("QINGKUANSHUOMI"),
                    db_data.get("CS"),
                    db_data.get("DJYY"),
                    data.get("柜号"),
                    data.get("层号"),
                ),
            )
            c.execute("UPDATE RS_INFO SET STRXMPY=? WHERE RSID=?", (strxmpy, rsid))

        return JsonResponse({"code": 0, "msg": "保存成功"})
    except Exception as e:
        logger.error(f"保存失败: rsid={rsid}, {e}")
        return JsonResponse({"code": 500, "msg": str(e)})


# ==================== 照片 ====================


@login_required
@csrf_exempt
def person_photo_api(request):
    if request.method != "POST":
        return JsonResponse({"code": 405, "msg": "仅支持POST"})

    rsid = request.POST.get("rsid")
    photo = request.FILES.get("photo")
    if not rsid or not photo:
        return JsonResponse({"code": 400, "msg": "缺少参数"})

    # rsid 必须是整数（防路径穿越，后端独立校验，不依赖前端）
    try:
        rsid_int = int(rsid)
    except (ValueError, TypeError):
        return JsonResponse({"code": 400, "msg": "rsid 格式错误"})

    # ===== 权限校验 =====
    if not _is_admin(request):
        archive_user = request.session.get("archive_user", {})
        if not _rsid_in_perm(rsid_int, archive_user):
            return JsonResponse({"code": 403, "msg": "无权限"})

    try:
        img_bytes = photo.read()

        base_dir = os.path.join(
            settings.SCAN_IMAGE_BASE_DIR, "PERSON", str(rsid_int).zfill(8), "IMG"
        )
        os.makedirs(base_dir, exist_ok=True)
        with open(os.path.join(base_dir, "001.jpg"), "wb") as f:
            f.write(img_bytes)

        from PIL import Image
        import io

        img = Image.open(io.BytesIO(img_bytes))
        img.thumbnail((200, 260))
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=80)

        with db() as c:
            c.execute(
                "UPDATE RS_INFO SET DQZP=? WHERE RSID=?", (buf.getvalue(), rsid_int)
            )
        return JsonResponse({"code": 0, "msg": "照片已保存"})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})


# ==================== 工具 ====================


def gen_strxmpy(xm):
    """根据姓名生成 STRXMPY"""
    if not xm or not xm.strip():
        return ""
    xm = xm.strip()
    py_list = pinyin(xm, style=Style.FIRST_LETTER, heteronym=True)
    combinations = []
    for combo in product(*py_list):
        s = "".join(combo)
        if s not in combinations:
            combinations.append(s)
    return "0" + "0".join(combinations) + "0"
