"""
工具：令牌签名（HMAC-SHA256）
this: main/utils/token_utils.py
note: 防篡改；payload 明文可读
用法：
    token = make_token(rsid, salt="person-edit")      # 生成
    rsid_str = parse_token(token, salt="person-edit") # 解析，失败返回 None

    # 推荐：需要区分「过期」和「被篡改」时，用统一入口
    rsid, err = resolve_rsid_token(request, data.get("_rsid_token"),
                                  salt=SALT, logger=logger, scene="directory_save")
    if err is not None:
        return err          # 已是 JsonResponse，直接返回
    # 此后 rsid 一定是合法 int

令牌格式（下划线 _ 为分隔符，共 4 段）：
    encoded _ ts _ sig _ flag
       ↑      ↑    ↑     ↑
      值    时间戳 签名  标记

    - encoded : 受保护的值。plain=True 时为明文；plain=False 时为 base64
    - ts      : 生成时的 Unix 时间戳（秒）
    - sig     : HMAC-SHA256 签名前 16 位 hex
    - flag    : "p"=明文，"b"=base64；参与签名，防降级

注意：
    ts / sig / flag 均不含下划线，但 encoded 可能含下划线
    （plain=False 时 base64 字母表含 "_"，plain=True 时值本身也可能含 "_"）。
    因此解析时必须从右边切分，即 rsplit("_", 3)，
    保证 encoded 中出现的下划线不被误当作分隔符。

修订说明：
    1. DEFAULT_MAX_AGE 由 1800（30 分钟）调整为 12 小时。
       该令牌只用于「防止客户端篡改 rsid」，不是会话凭证；
       身份与权限由 @archive_perm_required、session、_rsid_in_perm 每次请求实时校验。
       签名不会因为时间流逝而更易伪造，因此放宽时效不降低安全性，
       却能避免「档案整理超过 30 分钟 → 保存必然失败 → 编辑内容全部丢失」。
    2. 新增 parse_token_detail()，把「已过期」与「签名无效」区分开：
       前者是正常业务态（记 INFO，引导刷新），后者可能是篡改探测（记 WARNING，需告警）。
       parse_token() 行为完全不变，向后兼容所有既有调用方。
    3. 新增 resolve_rsid_token() 统一入口，供 10 处 archives 视图复用，
       避免同一段解析+日志+响应逻辑复制 10 遍。
    4. make_token 的 max_age 参数依然不参与签名（历史行为），
       保留是为了不破坏既有调用；请勿用它来设置有效期，有效期只在解析侧生效。
    5. 签名长度保持 16 位 hex 不变——改动会让所有已打开页面持有的令牌立即失效。
"""

import base64
import hashlib
import hmac
import logging
import time

from django.conf import settings
from django.http import JsonResponse

logger = logging.getLogger(__name__)

# 默认有效期（秒）。
# 档案编辑属于长耗时操作，放宽到一个工作日，覆盖"上午打开、下午保存"的场景。
DEFAULT_MAX_AGE = 12 * 3600

# 解析结果标记
TOKEN_OK = "ok"
TOKEN_EXPIRED = "expired"  # 签名正确，仅超过有效期
TOKEN_INVALID = "invalid"  # 格式错误 / 签名不匹配 / SALT 不对 / 解码失败

# 返回给前端的业务码，便于前端区分处理
CODE_TOKEN_EXPIRED = 4010
CODE_TOKEN_INVALID = 4031


def _sign(msg):
    """HMAC-SHA256 签名，取前 16 位 hex"""
    return hmac.new(
        settings.SECRET_KEY.encode(),
        msg.encode(),
        hashlib.sha256,
    ).hexdigest()[:16]


def make_token(value, salt="", max_age=DEFAULT_MAX_AGE, plain=True):
    """
    生成令牌

    value    : 要保护的值（如 rsid）
    salt     : 场景隔离字符串（各模块自己传，模块之间必须互不相同）
    max_age  : 【不生效】仅为兼容既有调用而保留；有效期由 parse_token 侧决定
    plain    : True=明文（默认）；False=base64 编码

    返回: 例 "19360_1696000000_a3f8b2c1d4e5f6a7_p"
    """
    if plain:
        encoded = str(value)
        flag = "p"
    else:
        encoded = base64.urlsafe_b64encode(str(value).encode()).decode().rstrip("=")
        flag = "b"

    ts = int(time.time())
    msg = f"{encoded}|{ts}|{salt}|{flag}"  # flag 参与签名，防降级
    sig = _sign(msg)
    return f"{encoded}_{ts}_{sig}_{flag}"


def parse_token_detail(token, salt="", max_age=DEFAULT_MAX_AGE):
    """
    解析令牌并返回失败原因。

    返回 (value, reason)：
        成功 -> (value字符串, TOKEN_OK)
        失败 -> (None, TOKEN_EXPIRED | TOKEN_INVALID)

    校验顺序：格式 -> 签名 -> 有效期 -> 解码。
    签名校验先于有效期，避免通过"过期"响应反推签名是否正确。
    """
    if not token or not isinstance(token, str):
        return None, TOKEN_INVALID

    parts = token.rsplit("_", 3)
    if len(parts) != 4:
        return None, TOKEN_INVALID

    encoded, ts_str, sig, flag = parts

    if flag not in ("p", "b"):
        return None, TOKEN_INVALID

    try:
        ts = int(ts_str)
    except ValueError:
        return None, TOKEN_INVALID

    # 验签（flag 参与，防降级）
    msg = f"{encoded}|{ts}|{salt}|{flag}"
    if not hmac.compare_digest(_sign(msg), sig):
        return None, TOKEN_INVALID

    # 验过期
    if max_age and (time.time() - ts) > max_age:
        return None, TOKEN_EXPIRED

    # 解码
    if flag == "p":
        return encoded, TOKEN_OK

    pad = 4 - len(encoded) % 4
    if pad != 4:
        encoded += "=" * pad
    try:
        return base64.urlsafe_b64decode(encoded.encode()).decode(), TOKEN_OK
    except Exception:  # noqa: BLE001
        return None, TOKEN_INVALID


def parse_token(token, salt="", max_age=DEFAULT_MAX_AGE):
    """
    解析令牌，校验签名和过期，自动识别明文/编码。
    成功返回 value（字符串）；失败返回 None。

    向后兼容包装：需要区分失败原因时请改用 parse_token_detail()。
    """
    value, _reason = parse_token_detail(token, salt=salt, max_age=max_age)
    return value


def resolve_rsid_token(
    request,
    token,
    salt,
    max_age=DEFAULT_MAX_AGE,
    logger=None,
    scene="",
    require_int=True,
    client_ip=None,
):
    """
    archives 各视图的统一入口：解析 _rsid_token，记日志，构造响应。

    参数：
        request     : 用于取 username（client_ip 未传时也用它兜底取 IP）
        token       : 原始令牌字符串（通常为 data.get("_rsid_token")）
        salt        : 本模块的 SALT
        logger      : 调用方模块的 logger（不传则用本模块的）
        scene       : 日志前缀，如 "directory_save"
        require_int : True 时把结果转成 int，转换失败按无效令牌处理
        client_ip   : 调用方已算好的客户端 IP；传入可保证与既有日志口径一致，
                      不传则按 X-Forwarded-For -> REMOTE_ADDR 兜底解析

    返回 (rsid, error_response)：
        成功 -> (rsid, None)，rsid 为 int（require_int=False 时为字符串）
        失败 -> (None, JsonResponse)，调用方直接 return 该 response
    """
    log = logger or globals()["logger"]
    prefix = f"{scene} " if scene else ""
    username = getattr(getattr(request, "user", None), "username", "?")
    if not client_ip:
        client_ip = request.META.get("X-Forwarded-For", "").split(",")[
            0
        ].strip() or request.META.get("REMOTE_ADDR", "?")
    token_prefix = str(token)[:20]

    value, reason = parse_token_detail(token, salt=salt, max_age=max_age)

    if value is None:
        if reason == TOKEN_EXPIRED:
            # 正常业务态：页面挂太久。用 INFO，避免污染告警。
            log.info(
                "%stoken 已过期 user=%s ip=%s token_prefix=%r max_age=%s",
                prefix,
                username,
                client_ip,
                token_prefix,
                max_age,
            )
            return None, JsonResponse(
                {
                    "code": CODE_TOKEN_EXPIRED,
                    "reason": "expired",
                    "msg": "页面停留时间过长，请刷新后重新编辑（已录入内容不会丢失，请先复制备份）",
                },
                status=403,
            )

        # 签名不匹配 / 格式错误：可能是篡改探测，保留 WARNING
        log.warning(
            "%stoken 签名无效 user=%s ip=%s token_prefix=%r",
            prefix,
            username,
            client_ip,
            token_prefix,
        )
        return None, JsonResponse(
            {
                "code": CODE_TOKEN_INVALID,
                "reason": "invalid",
                "msg": "令牌无效，请刷新页面",
            },
            status=403,
        )

    if require_int:
        try:
            return int(value), None
        except (TypeError, ValueError):
            log.warning(
                "%stoken 载荷非法 user=%s value=%r",
                prefix,
                username,
                value,
            )
            return None, JsonResponse(
                {"code": CODE_TOKEN_INVALID, "reason": "invalid", "msg": "令牌无效"},
                status=403,
            )

    return value, None
