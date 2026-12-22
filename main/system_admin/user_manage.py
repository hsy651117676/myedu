"""
this: myedu/main/system_admin/user_manage.py
route: /system-users/                    页面
       /api/system-users/list/           列表（一人一行）
       /api/system-users/save/           所有人的写操作
       /api/system-users/options/        单位树 / 用户组 / 权限位
permission: @login_required + @admin_required（四个入口全部）

## 一行是什么

主键是「一个人」，也就是 USERS 的一行（YHBH）。没有档案身份的纯平台账号单列一行。
一个 YHBH 下面最多挂两类 auth_user：

  1. 真人账号 —— profile.yhbh 指向他，密码可登录，有用户组
  2. 系统镜像 archive_{YHBH} —— 系统自动建，密码不可用，只为挂 Django session

镜像不在列表里出现，也不单独作为一行；它只随行带出，供「勾选档案用户登录」使用。

## 设计约束（据实库结构，别改）

  1. USERS.YHBH 是 MAX+1 序号，不是人员编号，不要和 RS_INFO.RSID 关联。
  2. 停用只写 USERS.off，禁止物理删除档案账号（DAYLOG/PRINTLOG 等按 YHBH 引用）。
  3. 口令写 USERS.YHMM（无盐 MD5 大写），与 auth_user 的 PBKDF2 各管各的，不统一。
  4. 系统管理员是一个开关，不是第 16 个权限位：一次写 USERPOWER.SYSTEMMANA 和
     main_userprofile.group。档案用户勾选登录时 backends.py 会按 SYSTEMMANA 覆写
     用户组，所以两处必须一起改，否则下次登录被改回去。
  5. 绑定关系只认 UserProfile.yhbh，不信用户名。镜像的 profile.yhbh 不算占用。
"""

import hashlib
import json
import logging
import secrets
import string
from datetime import datetime

from django.contrib.auth.models import User
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.contrib.auth.decorators import login_required

from main.models import MenuGroup, UserGroup, UserProfile
from main.utils.db_utils import (
    query_dict,
    execute_sql,
    execute_transaction,
)
from main.utils.decorators import admin_required

logger = logging.getLogger("main")

MIRROR_PREFIX = "archive_"  # 与 backends.ArchiveAuthBackend 保持一致

ADMIN_GROUP = "admin"
REVIEWER_GROUP = "archive_reviewer"

# USERPOWER 的 16 个位。SYSTEMMANA 单独拿出来做开关，其余 15 位可勾。
PERM_BITS = [
    ("LURU", "录入", "档案业务"),
    ("SCAN", "扫描", "档案业务"),
    ("CHECKARCH", "审核", "档案业务"),
    ("PRINTVIEW", "打印查看", "档案业务"),
    ("RCYW", "日常业务", "档案业务"),
    ("DOUBLEVIEW", "双人查看", "档案业务"),
    ("DAXX", "档案信息", "功能模块"),
    ("RSXX", "人事信息", "功能模块"),
    ("FLGL", "分类管理", "功能模块"),
    ("BMGL", "部门管理", "功能模块"),
    ("GPZZ", "干部转正", "功能模块"),
    ("MLDY", "目录打印", "功能模块"),
    ("RZGL", "日志管理", "功能模块"),
    ("SJBF", "数据备份", "功能模块"),
    ("SEARCHCOUNT", "检索次数", "限额"),
]
ADMIN_BIT = "SYSTEMMANA"
BIT_KEYS = [b[0] for b in PERM_BITS] + [ADMIN_BIT]

USER_COLUMNS = """
    u.YHBH, u.USERID, u.YHMC, u.ZW, u.DEPARTID, u.DOORSTR, u.HANDSTR,
    u.[off], u.STARTTIME, u.ENDTIME, u.MIJIBIAOSHI, u.JGQX
"""


# ==================== 小工具 ====================


_TRUE_VALUES = ("1", "y", "yes", "true", "t", "on", "是", "有")


def _bit(value):
    """
    USERPOWER 的位读成 0/1。

    实测这一批列的类型并不统一：SYSTEMMANA 是数值，SCAN/LURU/RCYW 等存的是
    varchar 的 '0' / '1'。所以不能用 `1 if value else 0` —— '0' 是非空字符串，
    会被判成真，结果所有人看起来都是全权限。数值和字符串都在这里收敛。
    """
    if value is None or isinstance(value, bool):
        return 1 if value is True else 0
    if isinstance(value, (int, float)):
        return 1 if value else 0
    return 1 if str(value).strip().lower() in _TRUE_VALUES else 0


def _truthy_off(value):
    """off 是 varchar(2)。库里 245 行全为 NULL，约定停用写 '1'、恢复写 NULL。"""
    return str(value or "").strip().lower() in _TRUE_VALUES


def _fmt_dt(value, fmt="%Y-%m-%d"):
    if not value:
        return ""
    if isinstance(value, datetime):
        return value.strftime(fmt)
    return str(value)


ARCHIVE_DEFAULT_PWD = "12345abcde"  # 沿用老系统：档案身份初始/重置口令


def _gen_password(length=10):
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def _hash_pwd(password):
    """
    档案口令的唯一算法：无盐 MD5，与 backends.ArchiveAuthBackend 的校验一致
    （那边是比较 input_md5.upper() != YHMM.upper()，所以这里给大写更直观）。
    平台账号（auth_user）沿用 Django 的 PBKDF2，两者不统一，也别统一。
    """
    return hashlib.md5(password.encode("utf-8")).hexdigest().upper()


def _ok(**kw):
    payload = {"code": 0, "msg": "ok"}
    payload.update(kw)
    return JsonResponse(payload)


def _err(msg, code=1, http=200):
    return JsonResponse({"code": code, "msg": msg}, status=http)


def _body(request):
    try:
        return json.loads(request.body or b"{}")
    except Exception:
        return None


def _dept_map():
    """DEPART 是树（BM / BMMC / PID），拼出「教育局 / 人事科」这种全路径。"""
    rows = query_dict("SELECT BM, BMMC, PID FROM DEPART")
    by_id = {r["BM"]: r for r in rows}
    paths = {}

    def build(bm, depth=0):
        if bm in paths:
            return paths[bm]
        row = by_id.get(bm)
        if not row or depth > 8:  # 防环
            paths[bm] = ""
            return ""
        name = (row.get("BMMC") or "").strip()
        pid = row.get("PID")
        if pid and pid in by_id:
            parent = build(pid, depth + 1)
            paths[bm] = (parent + " / " + name) if parent else name
        else:
            paths[bm] = name
        return paths[bm]

    for bm in by_id:
        build(bm)
    return by_id, paths


def _parse_jgqx(value):
    if not value:
        return []
    out = []
    for part in str(value).split(","):
        part = part.strip()
        if part.isdigit():
            out.append(int(part))
    return out


def _next_yhbh():
    rows = query_dict(
        "SELECT ISNULL(MAX(YHBH), 0) + 1 AS nxt FROM USERS WITH (UPDLOCK, HOLDLOCK)"
    )
    return rows[0]["nxt"] if rows else 1


def _userid_exists(userid, exclude_yhbh=None):
    if exclude_yhbh is None:
        rows = query_dict("SELECT COUNT(*) AS c FROM USERS WHERE USERID = ?", [userid])
    else:
        rows = query_dict(
            "SELECT COUNT(*) AS c FROM USERS WHERE USERID = ? AND YHBH <> ?",
            [userid, exclude_yhbh],
        )
    return bool(rows and rows[0]["c"])


def _yhbh_name(yhbh):
    """档案库里这个编号叫什么。绑定时用它做校验，避免绑成别人。"""
    rows = query_dict("SELECT YHMC FROM USERS WHERE YHBH = ?", [yhbh])
    if not rows:
        return None
    return (rows[0].get("YHMC") or "").strip()


# ==================== 读取：按人聚合 ====================


def _load_archive_rows():
    sql = """
        SELECT {cols},
               p.LURU, p.SCAN, p.CHECKARCH, p.PRINTVIEW, p.RCYW, p.DOUBLEVIEW,
               p.DAXX, p.RSXX, p.FLGL, p.BMGL, p.GPZZ,
               p.MLDY, p.RZGL, p.SJBF, p.SYSTEMMANA, p.SEARCHCOUNT
        FROM USERS u
        LEFT JOIN USERPOWER p ON p.YHBH = u.YHBH
        ORDER BY u.YHBH
    """.format(cols=USER_COLUMNS)
    return query_dict(sql)


def _load_platform_accounts():
    """
    平台账号一次取全（245 镜像 + 4 真人 = 249 条），不分页。
    返回扁列表，由 _merge_rows 按绑定关系归到人。
    """
    out = []
    qs = User.objects.select_related("profile__group").all()
    for u in qs:
        prof = getattr(u, "profile", None)
        yhbh = prof.yhbh if prof else None
        group = prof.group if prof else None
        out.append(
            {
                "id": u.id,
                "username": u.username,
                "real_name": (prof.real_name or "").strip() if prof else "",
                "yhbh": yhbh,
                "group": group.code if group else "",
                "group_name": group.name if group else "",
                "active": u.is_active,
                "is_superuser": u.is_superuser,
                "last_login": _fmt_dt(u.last_login, "%Y-%m-%d %H:%M")
                if u.last_login
                else "",
                "mirror": u.username.startswith(MIRROR_PREFIX),
            }
        )
    return out


def _mirror_yhbh(mirror):
    """镜像的归属以用户名里的编号为准：archive_106 的 profile.yhbh 可能是空的。"""
    suffix = mirror["username"][len(MIRROR_PREFIX) :]
    return int(suffix) if suffix.isdigit() else None


def _merge_rows():
    depts, paths = _dept_map()
    archive = _load_archive_rows()
    accounts = _load_platform_accounts()

    by_yhbh = {}
    standalone = []
    for a in accounts:
        if a["mirror"]:
            code = _mirror_yhbh(a)
            if code is None:
                continue  # 名字里没编号，无从归属
            by_yhbh.setdefault(code, []).append(a)
        elif a["yhbh"]:
            by_yhbh.setdefault(a["yhbh"], []).append(a)
        else:
            standalone.append(a)

    today = timezone.localdate()
    rows = []

    for r in archive:
        yhbh = r["YHBH"]
        accs = by_yhbh.get(yhbh, [])
        # 真人账号排前面，镜像靠后
        accs.sort(key=lambda x: (x["mirror"], x["username"]))
        primary = next((a for a in accs if not a["mirror"]), None)

        depart_id = r.get("DEPARTID")
        try:
            depart_id = int(depart_id)
        except (TypeError, ValueError):
            depart_id = None

        perms = {k: _bit(r.get(k)) for k in BIT_KEYS}
        off = 1 if _truthy_off(r.get("off")) else 0
        end = _fmt_dt(r.get("ENDTIME"))

        status = "ok"
        if off:
            status = "off"
        elif end:
            try:
                if datetime.strptime(end, "%Y-%m-%d").date() < today:
                    status = "expired"
            except ValueError:
                pass
        if status == "ok" and depart_id and depart_id not in depts:
            status = "orphan"

        # 绑定和档案库姓名对不上，是历史误绑，页面上必须看得见
        warns = []
        for a in accs:
            if a["mirror"]:
                continue
            if a["real_name"] and r.get("YHMC") and a["real_name"] != r["YHMC"].strip():
                warns.append(
                    "%s 的平台账号「%s」和档案姓名「%s」不一致"
                    % (yhbh, a["real_name"], r["YHMC"])
                )

        rows.append(
            {
                "key": "a%d" % yhbh,
                "kind": "archive",
                "yhbh": yhbh,
                "userid": r.get("USERID") or "",
                "name": (r.get("YHMC") or "").strip(),
                "duty": (r.get("ZW") or "").strip(),
                "dept_id": depart_id,
                "dept": paths.get(depart_id) or "",
                "phone": r.get("DOORSTR") or "",
                "hand": r.get("HANDSTR") or "",
                "miji": r.get("MIJIBIAOSHI") or "",
                "off": off,
                "start": _fmt_dt(r.get("STARTTIME")),
                "end": end,
                "jgqx": _parse_jgqx(r.get("JGQX")),
                "perms": perms,
                "system_admin": bool(perms.get(ADMIN_BIT)),
                "status": status,
                "accounts": accs,
                "primary_username": primary["username"] if primary else "",
                "group": primary["group"] if primary else "",
                "last_login": primary["last_login"] if primary else "",
                "warns": warns,
            }
        )

    # 没有档案身份的纯平台账号（例如 hsy）
    for a in standalone:
        rows.append(
            {
                "key": "p%d" % a["id"],
                "kind": "platform",
                "yhbh": None,
                "userid": a["username"],
                "name": a["real_name"] or a["username"],
                "duty": "",
                "dept_id": None,
                "dept": "",
                "phone": "",
                "hand": "",
                "miji": "",
                "off": 0 if a["active"] else 1,
                "start": "",
                "end": "",
                "jgqx": [],
                "perms": {k: 0 for k in BIT_KEYS},
                "system_admin": False,
                "status": "ok" if a["active"] else "off",
                "accounts": [a],
                "primary_username": a["username"],
                "group": a["group"],
                "last_login": a["last_login"],
                "warns": [],
            }
        )

    return rows


# ==================== 视图 ====================


@login_required
@admin_required
def page(request):
    return render(request, "system/users/user_manage.html")


@login_required
@admin_required
def list_api(request):
    try:
        rows = _merge_rows()
    except Exception as e:
        logger.exception("用户合并查询失败")
        return _err("查询失败：%s" % e)

    real_accounts = sum(1 for r in rows for a in r["accounts"] if not a["mirror"])
    stat = {
        "total": len(rows),
        "archive": sum(1 for r in rows if r["kind"] == "archive"),
        "platform": sum(1 for r in rows if r["kind"] == "platform"),
        "accounts": real_accounts,
        "system_admin": sum(1 for r in rows if r["system_admin"]),
        "no_account": sum(1 for r in rows if not r["accounts"]),
        "never_login": sum(
            1
            for r in rows
            if r["kind"] == "archive"
            and not any(a["last_login"] for a in r["accounts"])
        ),
        "off": sum(1 for r in rows if r["status"] == "off"),
        "orphan": sum(1 for r in rows if r["status"] == "orphan"),
        "warn": sum(1 for r in rows if r["warns"]),
    }
    return _ok(rows=rows, stat=stat)


@login_required
@admin_required
def options_api(request):
    depts, paths = _dept_map()
    depart_tree = [
        {
            "id": bm,
            "name": row.get("BMMC") or "",
            "path": paths.get(bm) or "",
            "pid": row.get("PID"),
        }
        for bm, row in sorted(depts.items(), key=lambda kv: paths.get(kv[0]) or "")
    ]
    # 组带一句人话：这个组能进几个菜单，干什么用。
    groups = []
    for g in UserGroup.objects.all().order_by("code"):
        groups.append(
            {
                "code": g.code,
                "name": g.name,
                "desc": g.description or "",
                "menus": MenuGroup.objects.filter(group=g).count(),
            }
        )
    return _ok(
        departs=depart_tree,
        groups=groups,
        perm_bits=[{"key": k, "label": l, "group": g} for k, l, g in PERM_BITS],
        admin_bit=ADMIN_BIT,
    )


# ==================== 写入入口 ====================


@csrf_exempt
@login_required
@admin_required
def save_api(request):
    if request.method != "POST":
        return _err("只接受 POST", 405)

    data = _body(request)
    if data is None:
        return _err("请求体不是合法 JSON", 400)

    action = (data.get("action") or "").strip()

    # 删除类动作要防止把当前登录人自己删掉，这里把身份带进去，避免给每个 handler 加参数
    data["_cur_username"] = getattr(request.user, "username", "")
    try:
        data["_cur_yhbh"] = request.user.profile.yhbh
    except Exception:
        data["_cur_yhbh"] = None

    handler = {
        "update": _save_archive,
        "add": _add_archive,
        "set_off": _set_off,
        "reset_pwd": _reset_pwd,
        "update_platform": _update_platform,
        "bind": _bind,
        "unbind": _unbind,
        "delete_platform": _delete_platform,
        "add_platform": _add_platform,
        "check_delete_archive": _check_delete_archive,
        "delete_archive": _delete_archive,
    }.get(action)

    if handler is None:
        return _err("未知操作：%s" % action)
    try:
        return handler(data)
    except Exception as e:
        logger.exception("用户保存失败 action=%s", action)
        return _err("保存失败：%s" % e)


# ==================== 档案身份写入 ====================


def _save_archive(data):
    yhbh = data.get("yhbh")
    if not yhbh:
        return _err("缺少 YHBH")

    userid = (data.get("userid") or "").strip()
    name = (data.get("name") or "").strip()
    if not userid or not name:
        return _err("登录名和姓名不能为空")
    if _userid_exists(userid, exclude_yhbh=yhbh):
        return _err("登录名 %s 已被占用" % userid)

    jgqx = ",".join(str(x) for x in (data.get("jgqx") or []) if str(x).isdigit())
    perms = {k: (1 if (data.get("perms") or {}).get(k) else 0) for k in BIT_KEYS}
    admin_on = 1 if data.get("system_admin") else 0
    perms[ADMIN_BIT] = admin_on

    statements = [
        (
            """
            UPDATE USERS
               SET USERID = ?, YHMC = ?, ZW = ?, DEPARTID = ?,
                   DOORSTR = ?, HANDSTR = ?, MIJIBIAOSHI = ?, JGQX = ?
             WHERE YHBH = ?
            """,
            [
                userid,
                name,
                data.get("duty") or "",
                str(data.get("dept_id")) if data.get("dept_id") else None,
                data.get("phone") or "",
                data.get("hand") or "",
                data.get("miji") or "",
                jgqx,
                yhbh,
            ],
        )
    ]

    exists = query_dict("SELECT COUNT(*) AS c FROM USERPOWER WHERE YHBH = ?", [yhbh])
    if not (exists and exists[0]["c"]):
        cols = ", ".join(BIT_KEYS)
        marks = ", ".join("?" for _ in BIT_KEYS)
        statements.append(
            (
                "INSERT INTO USERPOWER (YHBH, %s) VALUES (?, %s)" % (cols, marks),
                [yhbh] + [perms[k] for k in BIT_KEYS],
            )
        )
    else:
        sets = ", ".join("%s = ?" % k for k in BIT_KEYS)
        statements.append(
            (
                "UPDATE USERPOWER SET %s WHERE YHBH = ?" % sets,
                [perms[k] for k in BIT_KEYS] + [yhbh],
            )
        )

    execute_transaction(statements)

    # 系统管理员开关和用户组必须一起改：档案用户下次勾选登录，
    # backends.py 会按 SYSTEMMANA 把组覆写成 admin / archive_reviewer。
    if data.get("group"):
        group_result = _sync_group(yhbh, (data.get("group") or "").strip())
    else:
        group_result = _sync_group(yhbh, ADMIN_GROUP if admin_on else REVIEWER_GROUP)

    if name:
        _sync_platform_name(yhbh, name)
    _bust_cache(yhbh)

    logger.info("更新档案账号 YHBH=%s userid=%s admin=%s", yhbh, userid, admin_on)
    return _ok(yhbh=yhbh, group_synced=group_result)


def _add_archive(data):
    userid = (data.get("userid") or "").strip()
    name = (data.get("name") or "").strip()
    if not userid or not name:
        return _err("登录名和姓名必填")
    if _userid_exists(userid):
        return _err("登录名 %s 已存在" % userid)

    password = ARCHIVE_DEFAULT_PWD
    yhbh = _next_yhbh()
    jgqx = ",".join(str(x) for x in (data.get("jgqx") or []) if str(x).isdigit())
    perms = {k: (1 if (data.get("perms") or {}).get(k) else 0) for k in BIT_KEYS}
    perms[ADMIN_BIT] = 1 if data.get("system_admin") else 0

    cols = ", ".join(BIT_KEYS)
    marks = ", ".join("?" for _ in BIT_KEYS)

    execute_transaction(
        [
            (
                """
                INSERT INTO USERS
                    (YHBH, USERID, YHMM, YHMC, ZW, DEPARTID, DOORSTR, HANDSTR,
                     MIJIBIAOSHI, JGQX, [off], STARTTIME, PWDCHANGETIME)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, GETDATE())
                """,
                [
                    yhbh,
                    userid,
                    _hash_pwd(password),
                    name,
                    data.get("duty") or "",
                    str(data.get("dept_id")) if data.get("dept_id") else None,
                    data.get("phone") or "",
                    data.get("hand") or "",
                    data.get("miji") or "",
                    jgqx,
                    None,
                    datetime.now(),
                ],
            ),
            (
                "INSERT INTO USERPOWER (YHBH, %s) VALUES (?, %s)" % (cols, marks),
                [yhbh] + [perms[k] for k in BIT_KEYS],
            ),
        ]
    )

    # 镜像账号由 backends.py 首次登录时创建，这里不预建。
    logger.info("新增档案账号 YHBH=%s userid=%s", yhbh, userid)
    return _ok(yhbh=yhbh, password=password, once=True)


def _set_off(data):
    yhbh = data.get("yhbh")
    if not yhbh:
        return _err("缺少 YHBH")
    off = 1 if data.get("off") else 0

    # off 约定：停用写 '1'，恢复写回 NULL，不引入 '0'。
    execute_sql(
        "UPDATE USERS SET [off] = ? WHERE YHBH = ?", ["1" if off else None, yhbh]
    )

    # 停用要同时关掉这个人名下的所有平台账号（含镜像），否则还能从公网进
    _set_accounts_active(yhbh, not off)
    _bust_cache(yhbh)
    logger.info("设置账号状态 YHBH=%s off=%s", yhbh, off)
    return _ok(yhbh=yhbh, off=off)


def _reset_pwd(data):
    yhbh = data.get("yhbh")
    if not yhbh:
        return _err("缺少 YHBH")
    password = ARCHIVE_DEFAULT_PWD
    execute_sql(
        "UPDATE USERS SET YHMM = ?, PWDCHANGETIME = GETDATE() WHERE YHBH = ?",
        [_hash_pwd(password), yhbh],
    )
    # 镜像的 auth_user 口令必须保持不可用，登录一律走档案库 MD5
    try:
        u = User.objects.get(username=MIRROR_PREFIX + str(yhbh))
        u.set_unusable_password()
        u.save(update_fields=["password"])
    except User.DoesNotExist:
        pass
    logger.info("重置档案口令 YHBH=%s", yhbh)
    return _ok(yhbh=yhbh, password=password, once=True)


# ==================== 平台账号写入 ====================


def _add_platform(data):
    """
    新建一个纯平台账号（公网入口）。口令随机生成、只返回一次。

    和档案身份不同：档案身份在 USERS 里，口令是 MD5；平台账号在 auth_user 里，
    口令是 Django 的 PBKDF2。两套算法各管各的，这里不去碰 USERS。
    可以顺带绑定一个档案编号，绑的时候照样按档案库里的真实姓名复核。
    """
    username = (data.get("userid") or "").strip()
    if not username:
        return _err("登录名必填")
    if username.startswith(MIRROR_PREFIX):
        return _err("登录名不能以 archive_ 开头（系统保留给档案镜像）")
    if User.objects.filter(username=username).exists():
        return _err("登录名 %s 已被占用" % username)

    email = (data.get("email") or "").strip()
    if email and User.objects.filter(email=email).exists():
        return _err("邮箱 %s 已被使用" % email)

    yhbh = None
    actual = None
    raw = data.get("yhbh")
    if raw not in (None, ""):
        try:
            yhbh = int(raw)
        except (TypeError, ValueError):
            return _err("档案编号必须是数字")
        actual = _yhbh_name(yhbh)
        if actual is None:
            return _err("档案库里没有编号 %s" % yhbh)
        expect = (data.get("name") or "").strip()
        if expect and actual and expect != actual and not data.get("force"):
            return _err(
                "编号 %s 在档案库里是「%s」，不是「%s」。确认无误请带上 force"
                % (yhbh, actual, expect),
                code=2,
            )
        conflict = (
            UserProfile.objects.filter(yhbh=yhbh)
            .exclude(user__username__startswith=MIRROR_PREFIX)
            .exclude(user__is_superuser=True)
            .select_related("user")
            .first()
        )
        if conflict:
            return _err("编号 %s 已经绑给「%s」了" % (yhbh, conflict.user.username))

    password = _gen_password()
    group = None
    code = (data.get("group") or "").strip()
    if code:
        group = UserGroup.objects.filter(code=code).first()
        if group is None:
            return _err("用户组 %s 不存在" % code)

    with transaction.atomic():
        u = User.objects.create_user(username=username, email=email, password=password)
        profile, _ = UserProfile.objects.get_or_create(user=u)
        profile.real_name = (data.get("name") or actual or "")[:20]
        profile.group = group
        profile.yhbh = yhbh
        profile.save()

    logger.info("新增平台账号 %s，绑定 YHBH=%s", username, yhbh)
    return _ok(
        userid=username,
        password=password,
        once=True,
        yhbh=yhbh,
        actual_name=actual or "",
    )


def _update_platform(data):
    username = (data.get("userid") or "").strip()
    if not username:
        return _err("缺少登录名")
    try:
        u = User.objects.get(username=username)
    except User.DoesNotExist:
        return _err("平台账号 %s 不存在" % username)

    changed = []
    if "active" in data:
        u.is_active = bool(data["active"])
        changed.append("is_active")

    if "group" in data:
        code = (data["group"] or "").strip()
        group = UserGroup.objects.filter(code=code).first() if code else None
        if code and group is None:
            return _err("用户组 %s 不存在" % code)
        profile = getattr(u, "profile", None)
        if profile is None:
            return _err("账号缺少 profile，无法改用户组")
        profile.group = group
        profile.save(update_fields=["group"])

    if changed:
        u.save(update_fields=changed)
    return _ok(userid=username)


def _bind(data):
    """
    把平台账号绑到一个人身上。前端传的是「人选出来的编号」，
    但仍然按档案库里的真实姓名复核一遍——历史上就是手填数字填错才串的身份。
    """
    username = (data.get("userid") or "").strip()
    if not username:
        return _err("缺少登录名")
    if username.startswith(MIRROR_PREFIX):
        return _err("镜像账号由系统维护，不能手工绑定")

    raw = data.get("yhbh")
    try:
        yhbh = int(raw)
    except (TypeError, ValueError):
        return _err("档案编号必须是数字")

    actual = _yhbh_name(yhbh)
    if actual is None:
        return _err("档案库里没有编号 %s" % yhbh)

    expect = (data.get("name") or "").strip()
    if expect and actual and expect != actual and not data.get("force"):
        return _err(
            "编号 %s 在档案库里是「%s」，不是「%s」。确认无误请带上 force"
            % (yhbh, actual, expect),
            code=2,
        )

    try:
        u = User.objects.select_related("profile").get(username=username)
    except User.DoesNotExist:
        return _err("平台账号 %s 不存在" % username)

    # 一个编号只能有一个真人账号；镜像和超管不算占用
    conflict = (
        UserProfile.objects.filter(yhbh=yhbh)
        .exclude(user=u)
        .exclude(user__username__startswith=MIRROR_PREFIX)
        .exclude(user__is_superuser=True)
        .select_related("user")
        .first()
    )
    if conflict:
        return _err(
            "编号 %s 已经绑给「%s」了，先解除再绑" % (yhbh, conflict.user.username)
        )

    profile = getattr(u, "profile", None)
    if profile is None:
        return _err("账号缺少 profile，无法绑定")
    profile.yhbh = yhbh
    if not profile.real_name and actual:
        profile.real_name = actual
    profile.save(update_fields=["yhbh", "real_name"])

    # 绑完立刻按 SYSTEMMANA 对齐用户组，避免两边不一致
    admin_on = _archive_is_admin(yhbh)
    _sync_group(yhbh, ADMIN_GROUP if admin_on else REVIEWER_GROUP)

    logger.info("绑定平台账号 %s -> YHBH=%s（档案姓名=%s）", username, yhbh, actual)
    return _ok(userid=username, yhbh=yhbh, actual_name=actual, system_admin=admin_on)


def _unbind(data):
    username = (data.get("userid") or "").strip()
    if not username:
        return _err("缺少登录名")
    if username.startswith(MIRROR_PREFIX):
        return _err("镜像账号由系统维护，不能解除")
    try:
        u = User.objects.select_related("profile").get(username=username)
    except User.DoesNotExist:
        return _err("平台账号 %s 不存在" % username)
    profile = getattr(u, "profile", None)
    if profile is None:
        return _err("账号缺少 profile")
    profile.yhbh = None
    profile.save(update_fields=["yhbh"])
    logger.info("解除绑定 %s", username)
    return _ok(userid=username)


def _yhbh_ref_tables():
    """
    库里所有含 YHBH 列的表，去掉 USERS 和 USERPOWER 本身。

    不写死表名：旧系统那批日志表叫什么我不知道，让数据库自己列，
    这样以后加了什么表也能自动纳入检查。
    """
    try:
        rows = query_dict(
            """
            SELECT t.name AS tbl
              FROM sys.columns c
              JOIN sys.tables t ON t.object_id = c.object_id
             WHERE c.name = 'YHBH'
             ORDER BY t.name
            """
        )
    except Exception as e:
        logger.warning("查询 YHBH 引用表失败: %s", e)
        return []
    return [
        r["tbl"] for r in rows if str(r["tbl"]).upper() not in ("USERS", "USERPOWER")
    ]


def _yhbh_refs(yhbh):
    """这个编号在别的表里被引用了几次。有引用就不能物理删。"""
    refs = []
    for tbl in _yhbh_ref_tables():
        safe = str(tbl).replace("]", "]]")
        try:
            rows = query_dict(
                "SELECT COUNT(*) AS c FROM [%s] WHERE YHBH = ?" % safe, [yhbh]
            )
            n = int(rows[0]["c"]) if rows else 0
        except Exception:
            continue
        if n:
            refs.append({"table": tbl, "count": n})
    return refs


def _archive_accounts(yhbh):
    return list(
        UserProfile.objects.filter(yhbh=yhbh)
        .select_related("user")
        .values_list("user__username", flat=True)
    )


def _check_delete_archive(data):
    """删之前先看清楚：被谁引用、会连带解绑哪些平台账号。"""
    try:
        yhbh = int(data.get("yhbh"))
    except (TypeError, ValueError):
        return _err("缺少 YHBH")
    name = _yhbh_name(yhbh)
    if name is None:
        return _err("档案库里没有编号 %s" % yhbh)

    refs = _yhbh_refs(yhbh)
    real_accounts = [
        a for a in _archive_accounts(yhbh) if not a.startswith(MIRROR_PREFIX)
    ]
    return _ok(
        yhbh=yhbh,
        name=name,
        refs=refs,
        deletable=not refs,
        unbind_accounts=real_accounts,
        will_delete_mirror=bool(
            User.objects.filter(username=MIRROR_PREFIX + str(yhbh)).exists()
        ),
    )


def _delete_archive(data):
    """
    物理删除一个档案身份：USERS 一行 + USERPOWER 一行 + 它的镜像。

    只在这个编号没有被任何其它表引用时才允许。有引用就只能停用——
    删了之后日志里的 YHBH 会指向一个不存在的人，历史查不出来。
    """
    try:
        yhbh = int(data.get("yhbh"))
    except (TypeError, ValueError):
        return _err("缺少 YHBH")

    if data.get("_cur_yhbh") == yhbh:
        return _err("不能删除当前登录人自己的档案身份")
    if data.get("confirm") != "yes":
        return _err("删除需要二次确认")

    name = _yhbh_name(yhbh)
    if name is None:
        return _err("档案库里没有编号 %s" % yhbh)

    refs = _yhbh_refs(yhbh)
    if refs:
        detail = "、".join("%s %s 条" % (r["table"], r["count"]) for r in refs)
        return _err(
            "编号 %s 仍被引用（%s），不能删，请改用停用" % (yhbh, detail), code=3
        )

    real_accounts = [
        a for a in _archive_accounts(yhbh) if a.startswith(MIRROR_PREFIX) is False
    ]

    with transaction.atomic():
        execute_transaction(
            [
                ("DELETE FROM USERPOWER WHERE YHBH = ?", [yhbh]),
                ("DELETE FROM USERS WHERE YHBH = ?", [yhbh]),
            ]
        )
        # 真人账号只是解绑，账号本身不能跟着没了
        UserProfile.objects.filter(yhbh=yhbh).exclude(
            user__username__startswith=MIRROR_PREFIX
        ).update(yhbh=None)
        # 镜像跟着删；它的 profile 是 OneToOne CASCADE，会一起走
        User.objects.filter(username=MIRROR_PREFIX + str(yhbh)).delete()

    _bust_cache(yhbh)
    logger.warning(
        "删除档案身份 YHBH=%s 姓名=%s 解绑账号=%s", yhbh, name, real_accounts
    )
    return _ok(yhbh=yhbh, name=name, unbound=real_accounts)


def _delete_platform(data):
    """只允许删纯平台账号。有档案身份的人只能停用，日志表按 YHBH 引用。"""
    username = (data.get("userid") or "").strip()
    if not username:
        return _err("缺少登录名")
    if username.startswith(MIRROR_PREFIX):
        return _err("这是档案身份的镜像记录，请改用停用")
    try:
        u = User.objects.select_related("profile").get(username=username)
    except User.DoesNotExist:
        return _err("账号不存在")
    if getattr(u, "profile", None) and u.profile.yhbh:
        return _err("该账号绑着档案身份 %s，请先解除绑定" % u.profile.yhbh)
    if u.is_superuser:
        return _err("超级管理员不能在这里删除")
    if username == data.get("_cur_username"):
        return _err("不能删除当前登录人自己的账号")
    with transaction.atomic():
        u.delete()
    logger.warning("删除平台账号 %s", username)
    return _ok(userid=username)


# ==================== 辅助 ====================


def _archive_is_admin(yhbh):
    rows = query_dict(
        "SELECT ISNULL(p.SYSTEMMANA, 0) AS a FROM USERS u "
        "LEFT JOIN USERPOWER p ON p.YHBH = u.YHBH WHERE u.YHBH = ?",
        [yhbh],
    )
    return bool(rows) and _bit(rows[0]["a"]) == 1


def _sync_group(yhbh, code):
    """把这个人名下所有非超管账号的用户组统一成 code（含镜像）。"""
    group = None
    if code:
        group = UserGroup.objects.filter(code=code).first()
        if group is None:
            raise ValueError("用户组 %s 不存在" % code)

    n = 0
    profiles = UserProfile.objects.filter(yhbh=yhbh).select_related("user")
    for p in profiles:
        if p.user.is_superuser:
            continue
        if p.group_id != (group.id if group else None):
            p.group = group
            p.save(update_fields=["group"])
        n += 1
    return n


def _set_accounts_active(yhbh, active):
    names = [MIRROR_PREFIX + str(yhbh)]
    names += list(
        UserProfile.objects.filter(yhbh=yhbh)
        .exclude(user__username__startswith=MIRROR_PREFIX)
        .values_list("user__username", flat=True)
    )
    User.objects.filter(username__in=names).exclude(is_superuser=True).update(
        is_active=active
    )


def _sync_platform_name(yhbh, name):
    try:
        User.objects.filter(username=MIRROR_PREFIX + str(yhbh)).update(
            first_name=name[:30]
        )
    except Exception:
        logger.debug("同步平台显示名失败 YHBH=%s", yhbh)


def _bust_cache(yhbh):
    try:
        from main.cache import redis_cache as cache

        cache.delete("user_real_name_%s" % yhbh)
        cache.delete("archive_user_%s" % yhbh)
    except Exception:
        pass
