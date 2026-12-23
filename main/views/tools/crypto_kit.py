"""
this: main/views/tools/crypto_kit.py
html: templates/tools/crypto_tool.html
mssql: （无，不直连库）
route: /tools/encrypt/  /tools/decrypt/  /tools/api/crypto/<op>/
permission: （无）工具菜单由后台菜单权限控制，接口只做纯计算
note: CTF 常用编解码与加解密，纯计算、不落库、不起进程。
      加密页 /tools/encrypt/、解密页 /tools/decrypt/ 共用一张模板，
      由 MODE 决定默认展开哪组算法；接口统一 POST JSON，避免长文本进 URL。
      输出约定：能按 UTF-8 解码且可打印就给文本，否则回 hex（kind=hex）。
      每个 handler 统一签名 fn(text, ctx) -> (out, kind) 或 (out, kind, extra)。
"""

import base64
import hashlib
import html
import json
import math
import re
import string
import urllib.parse

from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_POST

from Crypto.Cipher import AES, ARC4, DES
from Crypto.Util.Padding import pad, unpad


# ============================================================================
# 一、基础工具
# ============================================================================

MAX_INPUT = 1024 * 1024  # 1MB

MORSE = {
    "A": ".-",
    "B": "-...",
    "C": "-.-.",
    "D": "-..",
    "E": ".",
    "F": "..-.",
    "G": "--.",
    "H": "....",
    "I": "..",
    "J": ".---",
    "K": "-.-",
    "L": ".-..",
    "M": "--",
    "N": "-.",
    "O": "---",
    "P": ".--.",
    "Q": "--.-",
    "R": ".-.",
    "S": "...",
    "T": "-",
    "U": "..-",
    "V": "...-",
    "W": ".--",
    "X": "-..-",
    "Y": "-.--",
    "Z": "--..",
    "0": "-----",
    "1": ".----",
    "2": "..---",
    "3": "...--",
    "4": "....-",
    "5": ".....",
    "6": "-....",
    "7": "--...",
    "8": "---..",
    "9": "----.",
    ".": ".-.-.-",
    ",": "--..--",
    "?": "..--..",
    "'": ".----.",
    "!": "-.-.--",
    "/": "-..-.",
    "(": "-.--.",
    ")": "-.--.-",
    ":": "---...",
    "=": "-...-",
    "+": ".-.-.",
    "-": "-....-",
    "_": "..--.-",
    '"': ".-..-.",
    "@": ".--.-.",
}
MORSE_REV = {v: k for k, v in MORSE.items()}

B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def _fail(msg, code=400):
    return JsonResponse({"code": code, "msg": msg})


def _to_bytes(text, fmt="text"):
    """按 text / hex / base64 三种写法取字节。"""
    fmt = (fmt or "text").lower()
    text = text or ""
    if fmt == "hex":
        cleaned = re.sub(r"[^0-9a-fA-F]", "", text)
        if len(cleaned) % 2:
            raise ValueError("hex 长度必须为偶数")
        return bytes.fromhex(cleaned)
    if fmt == "b64":
        cleaned = re.sub(r"\s", "", text).replace("-", "+").replace("_", "/")
        return base64.b64decode(cleaned + "=" * (-len(cleaned) % 4))
    return text.encode("utf-8")


def _printable_ratio(text):
    if not text:
        return 1.0
    good = sum(1 for ch in text if ch.isprintable() or ch in "\r\n\t")
    return good / len(text)


def _present(data):
    """字节按 UTF-8 输出，解不开或不可打印就回 hex。"""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return data.hex(), "hex"
    if _printable_ratio(text) < 0.85:
        return data.hex(), "hex"
    return text, "text"


def _shift_char(ch, shift):
    if "a" <= ch <= "z":
        return chr((ord(ch) - 97 + shift) % 26 + 97)
    if "A" <= ch <= "Z":
        return chr((ord(ch) - 65 + shift) % 26 + 65)
    return ch


def _affine_apply(text, a, b):
    out = []
    for ch in text:
        if ch.islower():
            out.append(chr((a * (ord(ch) - 97) + b) % 26 + 97))
        elif ch.isupper():
            out.append(chr((a * (ord(ch) - 65) + b) % 26 + 65))
        else:
            out.append(ch)
    return "".join(out)


# ============================================================================
# 二、编码 / 解码
# ============================================================================


def _b64_encode(text, ctx):
    raw = text.encode("utf-8")
    if ctx.get("urlsafe"):
        return base64.urlsafe_b64encode(raw).decode(), "text"
    return base64.b64encode(raw).decode(), "text"


def _b64_decode(text, ctx):
    cleaned = re.sub(r"\s", "", text).replace("-", "+").replace("_", "/").rstrip("=")
    raw = base64.b64decode(cleaned + "=" * (-len(cleaned) % 4))
    return _present(raw)


def _b32_encode(text, ctx):
    return base64.b32encode(text.encode("utf-8")).decode(), "text"


def _b32_decode(text, ctx):
    cleaned = re.sub(r"\s", "", text).upper().rstrip("=")
    raw = base64.b32decode(cleaned + "=" * (-len(cleaned) % 8))
    return _present(raw)


def _b58_encode(text, ctx):
    num = int.from_bytes(text.encode("utf-8"), "big")
    out = ""
    while num:
        num, rem = divmod(num, 58)
        out = B58[rem] + out
    return out or "1", "text"


def _b58_decode(text, ctx):
    num = 0
    for ch in text.strip():
        if ch not in B58:
            raise ValueError("含非 base58 字符：%r" % ch)
        num = num * 58 + B58.index(ch)
    raw = num.to_bytes((num.bit_length() + 7) // 8, "big")
    return _present(raw)


def _hex_encode(text, ctx):
    raw = text.encode("utf-8")
    if ctx.get("prefix"):
        return " ".join("0x%02x" % b for b in raw), "text"
    if ctx.get("upper"):
        return raw.hex().upper(), "text"
    return raw.hex(), "text"


def _hex_decode(text, ctx):
    return _present(_to_bytes(text, "hex"))


def _url_encode(text, ctx):
    return urllib.parse.quote(text, safe=""), "text"


def _url_decode(text, ctx):
    return urllib.parse.unquote(text), "text"


def _unicode_encode(text, ctx):
    out = []
    for ch in text:
        code = ord(ch)
        if code < 128:
            out.append(ch)
        elif code <= 0xFFFF:
            out.append("\\u%04x" % code)
        else:
            out.append("\\U%08x" % code)
    return "".join(out), "text"


def _unicode_decode(text, ctx):
    fixed = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), text)
    fixed = re.sub(r"\\U([0-9a-fA-F]{8})", lambda m: chr(int(m.group(1), 16)), fixed)
    fixed = re.sub(r"&#x([0-9a-fA-F]+);", lambda m: chr(int(m.group(1), 16)), fixed)
    fixed = re.sub(r"&#(\d+);", lambda m: chr(int(m.group(1))), fixed)
    return fixed, "text"


def _html_encode(text, ctx):
    return html.escape(text, quote=True), "text"


def _html_decode(text, ctx):
    return html.unescape(text), "text"


def _morse_encode(text, ctx):
    words = []
    dropped = 0
    for word in text.upper().split():
        codes = []
        for ch in word:
            if ch in MORSE:
                codes.append(MORSE[ch])
            else:
                dropped += 1
        if codes:
            words.append(" ".join(codes))
    if not words:
        raise ValueError("摩斯表只含英文字母、数字与常用标点")
    return " / ".join(words), "text"


def _morse_decode(text, ctx):
    out = []
    for word in re.split(r"\s*/\s*|\s{2,}", text.strip()):
        chars = [MORSE_REV.get(code, "?") for code in word.split()]
        if chars:
            out.append("".join(chars))
    return " ".join(out), "text"


def _rot13(text, ctx):
    table = str.maketrans(
        string.ascii_lowercase + string.ascii_uppercase,
        string.ascii_lowercase[13:]
        + string.ascii_lowercase[:13]
        + string.ascii_uppercase[13:]
        + string.ascii_uppercase[:13],
    )
    return text.translate(table), "text"


def _reverse(text, ctx):
    return text[::-1], "text"


def _base_conv(text, ctx):
    src = int(ctx.get("from_base") or 10)
    dst = int(ctx.get("to_base") or 16)
    if not 2 <= src <= 36 or not 2 <= dst <= 36:
        raise ValueError("进制必须在 2–36 之间")
    num = int(re.sub(r"[\s_]", "", text), src)
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    if num == 0:
        return "0", "text"
    negative, num = num < 0, abs(num)
    out = ""
    while num:
        num, rem = divmod(num, dst)
        out = digits[rem] + out
    return ("-" if negative else "") + out, "text"


# ============================================================================
# 三、古典密码
# ============================================================================


def _caesar(text, ctx):
    shift = int(ctx.get("shift") or 0) % 26
    if (ctx.get("direction") or "enc") == "dec":
        shift = (-shift) % 26
    return "".join(_shift_char(ch, shift) for ch in text), "text"


def _atbash(text, ctx):
    out = []
    for ch in text:
        if "a" <= ch <= "z":
            out.append(chr(219 - ord(ch)))
        elif "A" <= ch <= "Z":
            out.append(chr(155 - ord(ch)))
        else:
            out.append(ch)
    return "".join(out), "text"


def _vigenere(text, ctx):
    key = re.sub(r"[^A-Za-z]", "", ctx.get("key") or "").upper()
    if not key:
        raise ValueError("维吉尼亚需要密钥（只取字母，A–Z）")
    direction = ctx.get("direction") or "enc"
    out, idx = [], 0
    for ch in text:
        if ch.isalpha():
            base = 97 if ch.islower() else 65
            k = ord(key[idx % len(key)]) - 65
            if direction == "dec":
                k = -k
            out.append(chr((ord(ch) - base + k) % 26 + base))
            idx += 1
        else:
            out.append(ch)
    return "".join(out), "text"


def _fence_rails(text, rails, direction):
    if rails < 2:
        return text
    if direction == "enc":
        rows = [""] * rails
        row, step = 0, 1
        for ch in text:
            rows[row] += ch
            if row == 0:
                step = 1
            elif row == rails - 1:
                step = -1
            row += step
        return "".join(rows)

    pattern, row, step = [], 0, 1
    for _ in text:
        pattern.append(row)
        if row == 0:
            step = 1
        elif row == rails - 1:
            step = -1
        row += step
    counts = [pattern.count(r) for r in range(rails)]
    chunks, pos = [], 0
    for c in counts:
        chunks.append(list(text[pos : pos + c]))
        pos += c
    pointers, out = [0] * rails, []
    for r in pattern:
        out.append(chunks[r][pointers[r]])
        pointers[r] += 1
    return "".join(out)


def _fence(text, ctx):
    rails = int(ctx.get("rails") or 3)
    if not 2 <= rails <= 20:
        raise ValueError("栏数在 2–20 之间")
    return _fence_rails(text, rails, ctx.get("direction") or "enc"), "text"


BACON = {
    "A": "AAAAA",
    "B": "AAAAB",
    "C": "AAABA",
    "D": "AAABB",
    "E": "AABAA",
    "F": "AABAB",
    "G": "AABBA",
    "H": "AABBB",
    "I": "ABAAA",
    "K": "ABAAB",
    "L": "ABABA",
    "M": "ABABB",
    "N": "ABBAA",
    "O": "ABBAB",
    "P": "ABBBA",
    "Q": "ABBBB",
    "R": "BAAAA",
    "S": "BAAAB",
    "T": "BAABA",
    "U": "BAABB",
    "W": "BABAA",
    "X": "BABAB",
    "Y": "BABBA",
    "Z": "BABBB",
}
BACON_REV = {v: k for k, v in BACON.items()}


def _bacon(text, ctx):
    if (ctx.get("direction") or "enc") == "enc":
        codes = [BACON[ch] for ch in text.upper() if ch in BACON]
        if not codes:
            raise ValueError("培根表只含字母（I/J、U/V 合并）")
        return " ".join(codes), "text"
    bits = re.sub(r"[^ABab]", "", text).upper()
    chunks = [bits[i : i + 5] for i in range(0, len(bits) - 4, 5)]
    if not chunks:
        raise ValueError("没有可解析的 A/B 序列")
    return "".join(BACON_REV.get(c, "?") for c in chunks), "text"


def _affine(text, ctx):
    a = int(ctx.get("a") or 5)
    b = int(ctx.get("b") or 8) % 26
    if math.gcd(a, 26) != 1:
        raise ValueError("a 必须与 26 互素：1 3 5 7 9 11 15 17 19 21 23 25")
    if (ctx.get("direction") or "enc") == "enc":
        return _affine_apply(text, a, b), "text"
    inv = pow(a, -1, 26)
    return _affine_apply(text, inv, (-inv * b) % 26), "text"


# ============================================================================
# 四、哈希
# ============================================================================

HASHES = {
    "md5": hashlib.md5,
    "sha1": hashlib.sha1,
    "sha224": hashlib.sha224,
    "sha256": hashlib.sha256,
    "sha384": hashlib.sha384,
    "sha512": hashlib.sha512,
    "sha3_256": hashlib.sha3_256,
    "sha3_512": hashlib.sha3_512,
}

HASH_BY_LEN = {
    32: "MD5 / NTLM / MD4",
    40: "SHA1",
    56: "SHA224 / SHA3-224",
    64: "SHA256 / SHA3-256 / Keccak-256",
    96: "SHA384",
    128: "SHA512 / SHA3-512 / Whirlpool",
}


def _sm3_digest(raw):
    """SM3（GB/T 32905-2016），纯 Python，避免依赖库版本是否带 SM3。"""
    iv = [
        0x7380166F,
        0x4914B2B9,
        0x172442D7,
        0xDA8A0600,
        0xA96F30BC,
        0x163138AA,
        0xE38DEE4D,
        0xB0FB0E4E,
    ]
    mask = 0xFFFFFFFF

    def rotl(x, n):
        n %= 32
        return ((x << n) | (x >> (32 - n))) & mask

    def p0(x):
        return x ^ rotl(x, 9) ^ rotl(x, 17)

    def p1(x):
        return x ^ rotl(x, 15) ^ rotl(x, 23)

    t = [0x79CC4519] * 16 + [0x7A879D8A] * 48

    bit_len = len(raw) * 8
    raw += b"\x80"
    raw += b"\x00" * ((56 - len(raw) % 64) % 64)
    raw += bit_len.to_bytes(8, "big")

    v = iv[:]
    for off in range(0, len(raw), 64):
        block = raw[off : off + 64]
        w = [int.from_bytes(block[i * 4 : i * 4 + 4], "big") for i in range(16)]
        for j in range(16, 68):
            w.append(
                p1(w[j - 16] ^ w[j - 9] ^ rotl(w[j - 3], 15))
                ^ rotl(w[j - 13], 7)
                ^ w[j - 6]
            )
        w1 = [w[j] ^ w[j + 4] for j in range(64)]

        a, b, c, d, e, f, g, h = v
        for j in range(64):
            if j < 16:
                ff = a ^ b ^ c
                gg = e ^ f ^ g
            else:
                ff = (a & b) | (a & c) | (b & c)
                gg = (e & f) | ((~e & mask) & g)
            ss1 = rotl((rotl(a, 12) + e + rotl(t[j], j % 32)) & mask, 7)
            ss2 = ss1 ^ rotl(a, 12)
            tt1 = (ff + d + ss2 + w1[j]) & mask
            tt2 = (gg + h + ss1 + w[j]) & mask
            d, c, b, a = c, rotl(b, 9), a, tt1
            h, g, f, e = g, rotl(f, 19), e, p0(tt2)
        v = [x ^ y for x, y in zip(v, [a, b, c, d, e, f, g, h])]

    return "".join("%08x" % x for x in v)


def _hash(text, ctx):
    algo = (ctx.get("algo") or "md5").lower()
    raw = text.encode("utf-8")
    if algo == "sm3":
        return _sm3_digest(raw), "text"
    fn = HASHES.get(algo)
    if not fn:
        raise ValueError("不支持的哈希算法：%s" % algo)
    return fn(raw).hexdigest(), "text"


# ============================================================================
# 五、现代密码（pycryptodome）
# ============================================================================


def _cipher_run(text, ctx, cipher_cls, block, direction, key_len_text):
    key = _to_bytes(ctx.get("key") or "", ctx.get("key_fmt") or "text")
    if len(key) not in key_len_text:
        raise ValueError(
            "密钥长度不对：当前 %d 字节，应为 %s"
            % (len(key), "/".join(str(x) for x in sorted(key_len_text)))
        )

    mode = (ctx.get("mode") or "ECB").upper()
    pad_mode = (ctx.get("padding") or "pkcs7").lower()

    if mode == "ECB":
        cipher = cipher_cls.new(key, cipher_cls.MODE_ECB)
    elif mode == "CBC":
        iv = _to_bytes(ctx.get("iv") or "", ctx.get("iv_fmt") or "text")
        if len(iv) != block:
            raise ValueError("IV 必须是 %d 字节，当前 %d" % (block, len(iv)))
        cipher = cipher_cls.new(key, cipher_cls.MODE_CBC, iv)
    else:
        raise ValueError("只支持 ECB / CBC")

    if direction == "enc":
        raw = text.encode("utf-8")
        if pad_mode == "none":
            if len(raw) % block:
                raise ValueError("无填充时明文长度必须是 %d 的倍数" % block)
        elif pad_mode == "zero":
            if len(raw) % block:
                raw += b"\x00" * (block - len(raw) % block)
        else:
            raw = pad(raw, block)
        return cipher.encrypt(raw)

    raw = _to_bytes(text, ctx.get("data_fmt") or "hex")
    if len(raw) % block:
        raise ValueError("密文长度必须是 %d 的倍数，检查输入格式" % block)
    out = cipher.decrypt(raw)
    if pad_mode == "none":
        return out
    if pad_mode == "zero":
        return out.rstrip(b"\x00")
    try:
        return unpad(out, block)
    except ValueError:
        raise ValueError("去填充失败：密钥/模式/IV 或密文格式选错了")


def _pack(raw, ctx):
    fmt = (ctx.get("out_fmt") or "hex").lower()
    return (raw.hex() if fmt == "hex" else base64.b64encode(raw).decode()), "text"


def _aes(text, ctx):
    direction = ctx.get("direction") or "enc"
    raw = _cipher_run(text, ctx, AES, 16, direction, {16, 24, 32})
    return _pack(raw, ctx) if direction == "enc" else _present(raw)


def _des(text, ctx):
    direction = ctx.get("direction") or "enc"
    raw = _cipher_run(text, ctx, DES, 8, direction, {8})
    return _pack(raw, ctx) if direction == "enc" else _present(raw)


def _rc4(text, ctx):
    direction = ctx.get("direction") or "enc"
    key = _to_bytes(ctx.get("key") or "", ctx.get("key_fmt") or "text")
    if not key:
        raise ValueError("RC4 需要密钥")
    cipher = ARC4.new(key)
    if direction == "enc":
        return _pack(cipher.encrypt(text.encode("utf-8")), ctx)
    return _present(cipher.decrypt(_to_bytes(text, ctx.get("data_fmt") or "hex")))


def _xor_bytes(raw, key):
    if not key:
        raise ValueError("XOR 需要密钥")
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(raw))


def _xor(text, ctx):
    direction = ctx.get("direction") or "enc"
    key = _to_bytes(ctx.get("key") or "", ctx.get("key_fmt") or "text")
    if direction == "enc":
        return _pack(_xor_bytes(text.encode("utf-8"), key), ctx)
    return _present(_xor_bytes(_to_bytes(text, ctx.get("data_fmt") or "hex"), key))


# ============================================================================
# 六、爆破与自动识别
# ============================================================================

COMMON = ["flag", "ctf", "the", "and", "you", "this", "that", "key", "is", "are"]
CJK = re.compile(r"[\u4e00-\u9fff]")


def _score(text):
    """候选明文打分：可打印比例 + 中文占比 + 常见词 + flag 特征。"""
    if not text:
        return 0.0
    score = _printable_ratio(text) * 40
    cjk = len(CJK.findall(text))
    if cjk:
        score += min(35, cjk * 4)
    lower = text.lower()
    if "flag" in lower or "ctf" in lower:
        score += 20
    else:
        for word in COMMON:
            if word in lower:
                score += 6
    letters = sum(1 for ch in text if ch.isalpha())
    score += min(10, letters / len(text) * 12)
    if re.search(r"flag\s*\{|ctf\s*\{", lower):
        score += 15
    elif re.search(r"^[\x20-\x7e\u4e00-\u9fff]+$", text) and text.isascii() is False:
        score += 5
    for ch in text:
        if ord(ch) < 32 and ch not in "\r\n\t":
            score -= 8
    return round(score, 1)


def _ranked(rows, label, limit=8):
    rows.sort(key=lambda r: r["score"], reverse=True)
    return rows[0]["out"], "text", {"label": label, "rows": rows[:limit]}


def _caesar_brute(text, ctx):
    rows = [
        {
            "key": "ROT%d" % s,
            "out": "".join(_shift_char(ch, -s) for ch in text),
            "score": 0,
        }
        for s in range(26)
    ]
    for row in rows:
        row["score"] = _score(row["out"])
    return _ranked(rows, "凯撒爆破，按可读性排序")


def _fence_brute(text, ctx):
    rows = []
    for rails in range(2, 11):
        plain = _fence_rails(text, rails, "dec")
        rows.append({"key": "%d 栏" % rails, "out": plain, "score": _score(plain)})
    return _ranked(rows, "栅栏爆破，按可读性排序", 6)


def _xor_brute(text, ctx):
    raw = _to_bytes(text, ctx.get("data_fmt") or "hex")
    rows = []
    for k in range(256):
        plain = _xor_bytes(raw, bytes([k]))
        try:
            shown = plain.decode("utf-8")
        except UnicodeDecodeError:
            continue
        rows.append(
            {
                "key": "0x%02x %s" % (k, chr(k) if 32 <= k < 127 else ""),
                "out": shown,
                "score": _score(shown),
            }
        )
    if not rows:
        raise ValueError("单字节爆破没有可读结果，确认输入是 hex 或 base64 密文")
    return _ranked(rows, "单字节 XOR 爆破，按可读性排序")


def _affine_brute(text, ctx):
    rows = []
    for a in (1, 3, 5, 7, 9, 11, 15, 17, 19, 21, 23, 25):
        inv = pow(a, -1, 26)
        for b in range(26):
            plain = _affine_apply(text, inv, (-inv * b) % 26)
            rows.append(
                {"key": "a=%d b=%d" % (a, b), "out": plain, "score": _score(plain)}
            )
    return _ranked(rows, "仿射爆破 312 种，按可读性排序")


DECODERS = [
    ("base64", _b64_decode),
    ("base32", _b32_decode),
    ("hex", _hex_decode),
    ("URL 编码", _url_decode),
    ("ROT13", _rot13),
    ("HTML 实体", _html_decode),
    ("Unicode 转义", _unicode_decode),
    ("摩斯电码", _morse_decode),
]


def _auto(text, ctx):
    """广度优先枚举解码链，取可读性最高的那条（最多 6 层、400 个节点）。

    只用"分数要涨"做贪心爬不上去：base64 和 hex 都是可打印字符串，
    解码前后分数几乎一样。所以改成枚举路径、对终点打分。
    """
    start = text.strip()
    best_out, best_score, best_chain = start, _score(start), []

    queue = [(start, [])]
    seen = {start}
    nodes = 0

    while queue and nodes < 400:
        current, chain = queue.pop(0)
        if len(chain) >= 6:
            continue
        for label, fn in DECODERS:
            try:
                out, _kind = fn(current, {})
            except Exception:
                continue
            if not out or out == current or out in seen:
                continue
            if len(out) > 4 * len(current) + 64:
                continue
            seen.add(out)
            nodes += 1
            new_chain = chain + [{"label": label, "out": out[:200]}]
            sc = _score(out)
            if sc > best_score:
                best_out, best_score, best_chain = out, sc, new_chain
            queue.append((out, new_chain))

    hints = []
    stripped = re.sub(r"\s", "", best_out)
    if re.fullmatch(r"[0-9a-fA-F]+", stripped) and len(stripped) in HASH_BY_LEN:
        hints.append(
            "长度 %d，像哈希：%s（不可逆，只能靠字典或彩虹表）"
            % (len(stripped), HASH_BY_LEN[len(stripped)])
        )
    if re.search(r"flag\s*\{|ctf\s*\{", best_out, re.I):
        hints.append("命中 flag 特征，基本可以收工")
    if not best_chain and best_score < 60:
        hints.append("没有可用的解码路径，可能是自定义加密或需要密钥")
    if best_chain:
        hints.append("已解码 %d 层" % len(best_chain))

    return (
        best_out,
        "text",
        {
            "label": "自动识别路径",
            "rows": best_chain,
            "hints": hints,
            "score": best_score,
        },
    )


# ============================================================================
# 七、操作注册表
# ============================================================================

OPERATIONS = {
    "b64e": (_b64_encode, "base64 编码"),
    "b64d": (_b64_decode, "base64 解码"),
    "b32e": (_b32_encode, "base32 编码"),
    "b32d": (_b32_decode, "base32 解码"),
    "b58e": (_b58_encode, "base58 编码"),
    "b58d": (_b58_decode, "base58 解码"),
    "hexe": (_hex_encode, "hex 编码"),
    "hexd": (_hex_decode, "hex 解码"),
    "urle": (_url_encode, "URL 编码"),
    "urld": (_url_decode, "URL 解码"),
    "unicodee": (_unicode_encode, "Unicode 转义"),
    "unicoded": (_unicode_decode, "Unicode 还原"),
    "htmle": (_html_encode, "HTML 实体编码"),
    "htmled": (_html_decode, "HTML 实体还原"),
    "morsee": (_morse_encode, "摩斯电码编码"),
    "morsed": (_morse_decode, "摩斯电码解码"),
    "rot13": (_rot13, "ROT13"),
    "rev": (_reverse, "字符串反转"),
    "baseconv": (_base_conv, "进制转换"),
    "caesar": (_caesar, "凯撒"),
    "atbash": (_atbash, "Atbash 反切"),
    "vigenere": (_vigenere, "维吉尼亚"),
    "fence": (_fence, "栅栏"),
    "bacon": (_bacon, "培根"),
    "affine": (_affine, "仿射"),
    "hash": (_hash, "哈希计算"),
    "aes": (_aes, "AES"),
    "des": (_des, "DES"),
    "rc4": (_rc4, "RC4"),
    "xor": (_xor, "XOR"),
    "caesar_brute": (_caesar_brute, "凯撒爆破"),
    "fence_brute": (_fence_brute, "栅栏爆破"),
    "xor_brute": (_xor_brute, "单字节 XOR 爆破"),
    "affine_brute": (_affine_brute, "仿射爆破"),
    "auto": (_auto, "自动识别"),
}


# ============================================================================
# 八、视图
# ============================================================================


@ensure_csrf_cookie
def _page(request, mode):
    return render(
        request,
        "tools/crypto_tool.html",
        {"MODE": mode, "PAGE_TITLE": "加密工具" if mode == "encrypt" else "解密工具"},
    )


def encrypt_page(request):
    return _page(request, "encrypt")


def decrypt_page(request):
    return _page(request, "decrypt")


@require_POST
def api(request, op):
    entry = OPERATIONS.get(op)
    if not entry:
        return _fail("未知操作：%s" % op, 404)

    try:
        payload = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return _fail("请求体不是合法 JSON")
    if not isinstance(payload, dict):
        return _fail("请求体必须是 JSON 对象")

    text = payload.pop("text", "") or ""
    if not isinstance(text, str):
        return _fail("text 必须是字符串")
    if len(text) > MAX_INPUT:
        return _fail("输入超过 1MB，先截断再试")

    try:
        result = entry[0](text, payload)
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        return _fail("%s: %s" % (type(exc).__name__, exc), 500)

    if len(result) == 2:
        out, kind = result
        extra = {}
    else:
        out, kind, extra = result

    return JsonResponse(
        {"code": 0, "msg": entry[1], "data": {"out": out, "kind": kind, **extra}}
    )
