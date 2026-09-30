"""
工具：令牌签名（HMAC-SHA256）
this: main/utils/token_utils.py
note: 防篡改；payload 明文可读
用法：
    token = make_token(rsid, salt="person-edit")   # 生成
    rsid_str = parse_token(token, salt="person-edit")  # 解析，失败返回 None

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
"""

import hmac
import hashlib
import time
import base64

from django.conf import settings

# 默认过期时间（秒）
DEFAULT_MAX_AGE = 1800  # 30 分钟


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
    salt     : 场景隔离字符串（各模块自己传）
    max_age  : 仅文档用；实际过期校验以 parse_token 的 max_age 为准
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
    msg = f"{encoded}|{ts}|{salt}|{flag}"  # flag 参与签名
    sig = _sign(msg)
    return f"{encoded}_{ts}_{sig}_{flag}"


def parse_token(token, salt="", max_age=DEFAULT_MAX_AGE):
    """
    解析令牌，校验签名和过期，自动识别明文/编码。

    成功返回 value（字符串）；失败返回 None。

    切分说明：
        令牌格式为 encoded_ts_sig_flag，其中 encoded 可能含下划线，
        故用 rsplit("_", 3) 从右往左切 3 次，
        确保 encoded 完整保留在 parts[0]。
    """
    if not token or not isinstance(token, str):
        return None

    parts = token.rsplit("_", 3)
    if len(parts) != 4:
        return None

    encoded, ts_str, sig, flag = parts

    if flag not in ("p", "b"):
        return None

    try:
        ts = int(ts_str)
    except ValueError:
        return None

    # 验签（flag 参与，防降级）
    msg = f"{encoded}|{ts}|{salt}|{flag}"
    expected = _sign(msg)
    if not hmac.compare_digest(expected, sig):
        return None

    # 验过期
    if max_age and (time.time() - ts) > max_age:
        return None

    # 解码
    if flag == "p":
        return encoded
    else:
        pad = 4 - len(encoded) % 4
        if pad != 4:
            encoded += "=" * pad
        try:
            return base64.urlsafe_b64decode(encoded.encode()).decode()
        except Exception:
            return None
