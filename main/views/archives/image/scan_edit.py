"""
档案扫描：网页修图（单用户单页、内存重放、保存才写盘）
this: main/views/archives/image/scan_edit.py
html: templates/archives/image/image_editor.html
route: /archives/image/api/pages/, /archives/image/api/preview/,
       /archives/image/api/analyze/, /archives/image/api/save-page/,
       /archives/image/api/heartbeat/, /archives/image/api/release/
note: 单用户单页；进程内维护当前页 origin_im；预览/保存从 origin_im + 前端 ops 重放；
      支持前缀续跑缓存；不保存即丢弃，只有保存才加密写盘并更新 MD5；
      保存前跑判据（整页压灰/整页抹空/黑带突增/九宫格抹平），不过就一个字节都不写；
      通过才覆盖落盘。
"""

import os
import io
import re
import json
import math
import struct
import time
import hashlib
import logging
import threading

from Crypto.Cipher import AES
from PIL import Image, ImageEnhance, ImageOps, ImageDraw

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.conf import settings

from main.cache import redis_cache as cache
from main.utils import _get_conn
from main.views.archives.image.scan_service import (
    build_image_dir,
    encrypt_image,
)
from main.views.archives.image.scan_upload import (
    _parse_rsid_or_403,
    _update_descript,
)

logger = logging.getLogger(__name__)

IMAGE_TYPES = ("YS", "GQ")
FN_RE = re.compile(r"^\d{3}\.(?:JPG|JPEG|PNG)$", re.IGNORECASE)

SESSION_TTL = 60

_SESSIONS = {}
_SESSIONS_LOCK = threading.Lock()
_cleanup_started = False
_cleanup_lock = threading.Lock()


# ==================== 基础 ====================


def _decrypt_payload(path):
    with open(path, "rb") as f:
        raw = f.read()
    if len(raw) < 8:
        raise ValueError("文件过短，不是 FTS 格式")
    original_size = struct.unpack("<I", raw[:4])[0]
    enc_size = ((original_size + 15) // 16) * 16
    enc = raw[8 : 8 + enc_size]
    if len(enc) < enc_size:
        raise ValueError(f"密文被截断: 期望 {enc_size} 字节，实际 {len(enc)}")
    cipher = AES.new(settings.SCAN_AES_KEY, AES.MODE_ECB)
    return cipher.decrypt(enc)[:original_size]


def _parse_int(raw, name):
    try:
        return int(raw), None
    except (TypeError, ValueError):
        return None, JsonResponse({"code": 400, "msg": f"{name} 格式错误"})


def _resolve(request, src):
    rsid, err = _parse_rsid_or_403(request, src.get("rsid", ""))
    if err:
        return None, None, None, None, err
    fl, err = _parse_int(src.get("fl", ""), "fl")
    if err:
        return None, None, None, None, err
    archid, err = _parse_int(src.get("archid", ""), "archid")
    if err:
        return None, None, None, None, err
    image_type = (src.get("image_type") or "YS").upper()
    if image_type not in IMAGE_TYPES:
        return (
            None,
            None,
            None,
            None,
            JsonResponse({"code": 400, "msg": f"不支持的图像类型: {image_type}"}),
        )
    return rsid, fl, archid, image_type, None


def _safe_remove(path):
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def _flatten_rgb(im):
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    if im.mode != "RGB":
        return im.convert("RGB")
    return im


def _paper_rgb(im):
    try:
        small = im.copy()
        small.thumbnail((160, 4000))
        px = list(small.getdata())
        px.sort(key=lambda p: p[0] * 0.299 + p[1] * 0.587 + p[2] * 0.114)
        lo = int(len(px) * 0.85)
        hi = max(lo + 1, int(len(px) * 0.98))
        seg = px[lo:hi]
        if not seg:
            return (255, 255, 255)
        r = sum(p[0] for p in seg) // len(seg)
        g = sum(p[1] for p in seg) // len(seg)
        b = sum(p[2] for p in seg) // len(seg)
        if max(r, g, b) - min(r, g, b) > 40:
            return (255, 255, 255)
        return (r, g, b)
    except Exception:
        return (255, 255, 255)


# ==================== 保存前后的体检 ====================
# 内存重放这套架构，图一定"原样"落盘（预览和保存同一份像素源）。
# 但它挡不住"ops 本身就把图改坏"——实测 contrast -50 重放 0.06s 就能得到
# 一张整页 191 的灰图，而且照样写得进去。所以判据留在这里，按 ops 的结果判。


def _img_stats(im):
    """一次量出：墨迹占比 / 纸面亮度 / 白行占比 / 黑行占比（百分数）"""
    try:
        import numpy as np

        g = im.convert("L")
        g.thumbnail((480, 5600))
        a = np.asarray(g, dtype=np.float32)
        if a.size == 0:
            return None
        # 纸面亮度：最亮 90~99 分位均值，和前端 paperColor 同口径
        flat = np.sort(a.ravel())
        n = flat.size
        lo, hi = int(n * 0.90), max(int(n * 0.90) + 1, int(n * 0.99))
        paper = float(flat[lo:hi].mean()) if hi > lo else 255.0
        ink = float((a < 128).mean()) * 100.0
        rows = a.mean(axis=1) if a.ndim == 2 else a
        white = float((rows > 235).mean()) * 100.0
        black = float((rows < 40).mean()) * 100.0
        return {"ink": ink, "paper": paper, "white": white, "black": black}
    except Exception as e:
        logger.warning("_img_stats 失败: %s", e)
        return None


def _block_stats(im, n=3):
    """九宫格每块的 平均亮度 + 墨迹量（%）+ 纹理（标准差）

    只看平均亮度是不够的：一块内容被抹成纯白，亮度是"变亮"而不是"塌"，
    实测 248→255，用"亮度塌到 15%"永远抓不到。所以同时给块内墨迹量，
    内容被抹掉时墨迹会从几个点掉到 0。
    """
    try:
        import numpy as np

        g = im.convert("L")
        g.thumbnail((600, 5600))
        a = np.asarray(g, dtype=np.float32)
        if a.size == 0:
            return []
        h, w = a.shape
        out = []
        for r in range(n):
            for c in range(n):
                seg = a[r * h // n : (r + 1) * h // n, c * w // n : (c + 1) * w // n]
                if seg.size == 0:
                    out.append({"mean": 0.0, "ink": 0.0, "std": 0.0})
                    continue
                out.append(
                    {
                        "mean": float(seg.mean()),
                        "ink": float((seg < 128).mean()) * 100.0,
                        "std": float(seg.std()),
                    }
                )
        return out
    except Exception as e:
        logger.warning("_block_stats 失败: %s", e)
        return []


def _loose_ops(ops):
    """哪些操作是"用户正当减少内容"，碰它们时把"内容变少"类判据放宽"""
    for o in ops or []:
        t = (o.get("type") or "").lower()
        if t in ("erase", "deskew"):
            return True
    return False


def _judge(before_im, after_im, ops=None):
    """
    返回 (是否拒收, 原因文案, 明细dict)。判据全部"对比保存前"，
    不看绝对值 —— 老档案本来就灰、本来就有大片黑，按绝对值会误伤。
    擦除（erase）是用户的正当操作，有擦除时对"内容变少"类判据放宽。
    """
    b = _img_stats(before_im)
    a = _img_stats(after_im)
    if not b or not a:
        return False, "", {}
    det = {"before": b, "after": a}
    loose = _loose_ops(ops)
    det["loose"] = loose

    # 1) 整页压灰：纸面从白（>225）掉到 222 以下。放最前面，
    #    因为压灰时墨迹也会跟着"消失"，让后面几条先命中会给出错误的原因。
    #    contrast 0.7→217、0.5→191 都拦；contrast 0.8→229 放行。
    if b["paper"] > 225 and a["paper"] < 222:
        return (
            True,
            (
                "整页被压灰：纸面亮度 %.0f → %.0f"
                "（对比度调太低会把白纸压成灰纸，客户端看就是整页发灰）"
                % (b["paper"], a["paper"])
            ),
            det,
        )

    # 2) 整页内容被抹掉：墨迹大幅下降且几乎归零
    if b["ink"] > 1.0 and a["ink"] < b["ink"] * 0.30 and a["ink"] < 1.0:
        return (
            True,
            ("整页内容被抹掉：墨迹 %.2f%% → %.2f%%" % (b["ink"], a["ink"])),
            det,
        )

    # 3) 内容少了一大半：墨迹掉 45% 以上。
    #    擦除/纠偏本身会让内容变少（擦签名、旋转填角），碰它们时放宽到只拦"掉 55% 以上"。
    drop_line = 0.55 if loose else 0.30
    if b["ink"] > 2.0 and a["ink"] < b["ink"] * drop_line:
        return (
            True,
            ("内容少了一大半：墨迹 %.2f%% → %.2f%%" % (b["ink"], a["ink"])),
            det,
        )

    # 4) 黑带突增：黑行从原来的水平涨 10 个点以上且超过 15%
    if a["black"] > 15.0 and a["black"] - b["black"] >= 10.0:
        return (
            True,
            ("出现大片黑色：黑行 %.1f%% → %.1f%%" % (b["black"], a["black"])),
            det,
        )

    # 5) 局部内容被抹掉：九宫格里 ≥3 块墨迹塌到原来的 15% 以下，
    #    或单块墨迹从 ≥3% 直接掉到 0.2% 以下（整块被刷白）。
    bb, ba = _block_stats(before_im), _block_stats(after_im)
    if bb and ba and len(bb) == len(ba):
        dead = []
        for i in range(len(bb)):
            bi, ai = bb[i]["ink"], ba[i]["ink"]
            if bi > 1.0 and ai < bi * 0.15:
                dead.append("#%d(墨迹%.1f%%→%.1f%%)" % (i + 1, bi, ai))
            elif bi > 3.0 and ai < 0.2:
                dead.append("#%d(墨迹%.1f%%→%.1f%%)" % (i + 1, bi, ai))
        det["dead_blocks"] = dead
        limit = 6 if loose else 1  # 有擦除/纠偏时只拦"几乎全废"，否则一块都不许丢
        if len(dead) >= limit:
            return True, ("这些区块的内容被抹掉了：%s" % ", ".join(dead)), det

    return False, "", det


# ==================== 会话 ====================


def _close_images(origin, current, hist_imgs):
    try:
        if origin is not None:
            origin.close()
    except Exception:
        pass
    try:
        if current is not None and current is not origin:
            current.close()
    except Exception:
        pass
    for im in hist_imgs or []:
        try:
            if im is not None and im is not origin and im is not current:
                im.close()
        except Exception:
            pass


def _cleanup_expired():
    now = time.time()
    to_close = []
    with _SESSIONS_LOCK:
        for k, s in list(_SESSIONS.items()):
            if now - s["last_active"] > SESSION_TTL:
                _SESSIONS.pop(k, None)
                to_close.append(
                    (s.get("origin_im"), s.get("current_im"), s.get("hist_imgs"))
                )
    for origin, current, hist_imgs in to_close:
        _close_images(origin, current, hist_imgs)


def _ensure_cleanup_thread():
    global _cleanup_started
    if _cleanup_started:
        return
    with _cleanup_lock:
        if _cleanup_started:
            return
        _cleanup_started = True

        def _loop():
            while True:
                time.sleep(30)
                try:
                    _cleanup_expired()
                except Exception:
                    pass

        threading.Thread(target=_loop, daemon=True).start()


def _get_session(rsid, archid, filename, save_path):
    _ensure_cleanup_thread()
    key = (rsid, archid, filename)
    now = time.time()
    with _SESSIONS_LOCK:
        s = _SESSIONS.get(key)
        if s is not None:
            s["last_active"] = now
            return s
    if not os.path.exists(save_path):
        raise FileNotFoundError(save_path)
    plain = _decrypt_payload(save_path)
    im = Image.open(io.BytesIO(plain))
    im.load()
    im = _flatten_rgb(im)
    paper = _paper_rgb(im)
    s = {
        "origin_im": im,
        "paper": paper,
        "current_im": None,
        "ops_hash": None,
        # 前缀续跑缓存：ops 列表 -> 对应 Image（最多保留最近 2 个前缀）
        "hist_ops": [],
        "hist_imgs": [],
        "last_active": now,
        "lock": threading.Lock(),
    }
    with _SESSIONS_LOCK:
        old = _SESSIONS.get(key)
        if old is not None:
            try:
                im.close()
            except Exception:
                pass
            old["last_active"] = now
            return old
        _SESSIONS[key] = s
    return s


def _release_session(rsid, archid, filename):
    key = (rsid, archid, filename)
    with _SESSIONS_LOCK:
        s = _SESSIONS.pop(key, None)
    if s is not None:
        _close_images(s.get("origin_im"), s.get("current_im"), s.get("hist_imgs"))
        return True
    return False


# ==================== 操作重放 ====================


def _ops_hash(ops):
    return hashlib.md5(
        json.dumps(
            ops, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()


def _remove_background(im):
    """
    降采样估纸底 + 上采样回填。
    先把图缩到最长边 <= 800 做分块 90 分位纸底，再双线性放大回原尺寸。
    块数从几千降到几十，耗时从 3~5s 降到 <0.5s。
    """
    try:
        import numpy as np
    except ImportError:
        return _remove_background_py(im)

    orig_w, orig_h = im.size
    # 1. 缩到最长边 800 做纸底估计
    scale = min(1.0, 800.0 / max(orig_w, orig_h))
    sw = max(1, int(orig_w * scale))
    sh = max(1, int(orig_h * scale))
    small = im.resize((sw, sh), Image.BILINEAR)
    arr_s = np.asarray(small).astype(np.float32)  # sh × sw × 3
    BS = 48
    bw, bh = math.ceil(sw / BS), math.ceil(sh / BS)
    paper_s = np.zeros((bh, bw, 3), dtype=np.float32)
    for by in range(bh):
        y0, y1 = by * BS, min(sh, (by + 1) * BS)
        for bx in range(bw):
            x0, x1 = bx * BS, min(sw, (bx + 1) * BS)
            blk = arr_s[y0:y1:2, x0:x1:2, :]
            if blk.size == 0:
                paper_s[by, bx] = 255.0
                continue
            for ch in range(3):
                paper_s[by, bx, ch] = max(
                    110.0, float(np.percentile(blk[:, :, ch], 90))
                )

    # 2. 纸底上采样到原图尺寸
    paper_full_s = np.repeat(np.repeat(paper_s, BS, axis=0), BS, axis=1)[:sh, :sw, :]
    paper_img = Image.fromarray(np.clip(paper_full_s, 0, 255).astype(np.uint8), "RGB")
    paper_img = paper_img.resize((orig_w, orig_h), Image.BILINEAR)

    # 3. 原图逐通道归一化
    arr = np.asarray(im).astype(np.float32)
    paper = np.asarray(paper_img).astype(np.float32)
    out = arr * 255.0 / np.maximum(paper, 110.0)
    out = np.clip(out, 0, 255).astype(np.uint8)
    return Image.fromarray(out, "RGB")


def _remove_background_py(im):
    w, h = im.size
    px = im.load()
    BS = 48
    bw, bh = math.ceil(w / BS), math.ceil(h / BS)

    def block_paper(ch):
        out = [[255] * bw for _ in range(bh)]
        for by in range(bh):
            y0, y1 = by * BS, min(h, (by + 1) * BS)
            for bx in range(bw):
                x0, x1 = bx * BS, min(w, (bx + 1) * BS)
                hist = [0] * 256
                total = 0
                for y in range(y0, y1, 2):
                    for x in range(x0, x1, 2):
                        hist[px[x, y][ch]] += 1
                        total += 1
                if total == 0:
                    continue
                cum = 0
                need = total * 0.9
                v = 255
                for k in range(256):
                    cum += hist[k]
                    if cum >= need:
                        v = k
                        break
                out[by][bx] = max(110, v)
        return out

    mR = block_paper(0)
    mG = block_paper(1)
    mB = block_paper(2)

    def sample(m, fx, fy):
        cx = min(max(int(fx), 0), bw - 1)
        cy = min(max(int(fy), 0), bh - 1)
        return m[cy][cx]

    for y in range(h):
        fy = (y + 0.5) / BS - 0.5
        for x in range(w):
            fx = (x + 0.5) / BS - 0.5
            r, g, b = px[x, y]
            br = sample(mR, fx, fy)
            bg = sample(mG, fx, fy)
            bb = sample(mB, fx, fy)
            px[x, y] = (
                min(255, int(r * 255 / br)),
                min(255, int(g * 255 / bg)),
                min(255, int(b * 255 / bb)),
            )
    return im


def _apply_one_op(im, paper, op):
    t = (op.get("type") or "").lower()
    try:
        if t == "rotate":
            deg = int(op.get("deg", 0)) % 360
            if deg:
                im = im.rotate(-deg, expand=True, fillcolor=paper)
        elif t == "flip":
            if op.get("dir") == "h":
                im = ImageOps.mirror(im)
            else:
                im = ImageOps.flip(im)
        elif t == "crop":
            x = max(0, int(op.get("x", 0)))
            y = max(0, int(op.get("y", 0)))
            w = max(1, int(op.get("w", im.width)))
            h = max(1, int(op.get("h", im.height)))
            x2 = min(im.width, x + w)
            y2 = min(im.height, y + h)
            if x2 > x and y2 > y:
                im = im.crop((x, y, x2, y2))
        elif t == "bright":
            factor = max(0.1, 1.0 + float(op.get("delta", 0)) / 100.0)
            im = ImageEnhance.Brightness(im).enhance(factor)
        elif t == "contrast":
            factor = max(0.1, 1.0 + float(op.get("delta", 0)) / 100.0)
            im = ImageEnhance.Contrast(im).enhance(factor)
        elif t == "gray":
            im = ImageOps.grayscale(im).convert("RGB")
        elif t == "deskew":
            angle = float(op.get("angle", 0))
            if abs(angle) > 0.01:
                im = im.rotate(
                    angle, resample=Image.BICUBIC, expand=True, fillcolor=paper
                )
        elif t == "erase":
            draw = ImageDraw.Draw(im)
            brush = max(1, int(op.get("brush", 48)))
            path = op.get("path") or []
            if len(path) == 1:
                x, y = path[0]
                draw.ellipse(
                    (x - brush / 2, y - brush / 2, x + brush / 2, y + brush / 2),
                    fill=paper,
                )
            elif len(path) > 1:
                draw.line(
                    [(p[0], p[1]) for p in path], fill=paper, width=brush, joint="curve"
                )
        elif t == "remove_bg":
            im = _remove_background(im)
    except Exception as e:
        logger.warning("op %s 执行失败: %s", t, e)
    return im


def _apply_ops_with_cache(s, ops):
    """
    前缀续跑：如果新 ops 是 hist_ops 里某个前缀的延续，就从那个 Image 继续执行；
    否则从 origin_im 全量重放。会更新 s['current_im'] / ops_hash / hist。
    调用方需持有 s['lock']。
    """
    ops = ops or []
    h = _ops_hash(ops)
    if s["ops_hash"] == h and s["current_im"] is not None:
        return s["current_im"]

    # 找最长匹配前缀
    base_ops = []
    base_im = None
    for i, prev_ops in enumerate(s["hist_ops"]):
        if len(prev_ops) <= len(ops) and ops[: len(prev_ops)] == prev_ops:
            if len(prev_ops) > len(base_ops):
                base_ops = prev_ops
                base_im = s["hist_imgs"][i]

    if base_im is not None and len(base_ops) <= len(ops):
        im = base_im.copy()
        start = len(base_ops)
    else:
        im = s["origin_im"].copy()
        start = 0

    paper = s["paper"]
    for op in ops[start:]:
        im = _apply_one_op(im, paper, op)

    old_current = s["current_im"]
    s["current_im"] = im
    s["ops_hash"] = h

    # 只缓存"较长的前缀"：如果新 ops 比历史都长，push 进去；最多留 2 个
    if not s["hist_ops"] or len(ops) > len(s["hist_ops"][-1]):
        s["hist_ops"].append(list(ops))
        s["hist_imgs"].append(im.copy())
        while len(s["hist_ops"]) > 2:
            s["hist_ops"].pop(0)
            old_im = s["hist_imgs"].pop(0)
            try:
                if (
                    old_im is not None
                    and old_im is not im
                    and old_im is not old_current
                ):
                    old_im.close()
            except Exception:
                pass

    if old_current is not None and old_current is not im:
        try:
            old_current.close()
        except Exception:
            pass
    return im


ANALYZE_SKIP = {"remove_bg", "erase", "bright", "contrast", "gray", "deskew"}


def _ops_brief(ops):
    """把 ops 压成一行能读的摘要，日志里一眼看出这一步到底发了什么"""
    parts = []
    for o in ops or []:
        t = (o.get("type") or "?").lower()
        if t == "crop":
            parts.append(
                "crop(%s,%s,%sx%s)" % (o.get("x"), o.get("y"), o.get("w"), o.get("h"))
            )
        elif t in ("rotate", "deskew"):
            parts.append(
                "%s(%s°)" % (t, o.get("deg") if t == "rotate" else o.get("angle"))
            )
        elif t in ("bright", "contrast"):
            parts.append("%s(%+d%%)" % (t, int(float(o.get("delta", 0)))))
        elif t == "erase":
            p = o.get("path") or []
            parts.append("erase(%d点,笔刷%s)" % (len(p), o.get("brush")))
        else:
            parts.append(t)
    return "[" + " ".join(parts) + "]" if parts else "[]"


def _ops_for_analyze(ops):
    return [o for o in (ops or []) if (o.get("type") or "").lower() not in ANALYZE_SKIP]


# ==================== 自动分析 ====================


def _analyze_image(im):
    try:
        import cv2
        import numpy as np
    except ImportError:
        return {"error": "OpenCV/numpy 未安装，无法自动分析"}

    try:
        small = im.copy()
        small.thumbnail((900, 900))
        arr = np.array(small)
        gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)

        edges = cv2.Canny(gray, 50, 150)
        lines = cv2.HoughLinesP(
            edges,
            1,
            np.pi / 180,
            threshold=80,
            minLineLength=max(40, gray.shape[1] // 10),
            maxLineGap=10,
        )
        angles = []
        if lines is not None:
            for l in lines:
                x1, y1, x2, y2 = l[0]
                if x2 == x1:
                    continue
                ang = math.degrees(math.atan2(y2 - y1, x2 - x1))
                if -30 <= ang <= 30:
                    angles.append(ang)
        skew = 0.0
        if angles:
            angles.sort()
            skew = angles[len(angles) // 2]

        _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        h_proj = binary.sum(axis=1).astype("float32")
        v_proj = binary.sum(axis=0).astype("float32")
        h_var = float(np.var(h_proj))
        v_var = float(np.var(v_proj))
        text_dir = 0 if h_var >= v_var else 90

        return {
            "skew_angle": round(skew, 2),
            "text_direction": text_dir,
            "width": im.width,
            "height": im.height,
        }
    except Exception as e:
        return {"error": f"分析异常: {e}"}


# ==================== API ====================


@login_required
def api_version(request):
    return JsonResponse(
        {
            "ver": "v24-no-bak",
            "features": [
                "ops",
                "preview",
                "analyze",
                "heartbeat",
                "release",
                "mem_replay",
                "np_bg_fast",
                "prefix_cache",
                "judge",
            ],
        }
    )


@login_required
def api_pages(request):
    rsid, fl, archid, image_type, err = _resolve(request, request.GET)
    if err:
        return err
    image_dir = build_image_dir(image_type, rsid, fl, archid)
    if not os.path.isdir(image_dir):
        return JsonResponse({"code": 0, "data": []})
    try:
        files = sorted(f for f in os.listdir(image_dir) if FN_RE.match(f))
    except OSError as e:
        logger.error(f"列目录失败 {image_dir}: {e}")
        return JsonResponse({"code": 500, "msg": "读取目录失败"})
    data = []
    for f in files:
        try:
            size = os.path.getsize(os.path.join(image_dir, f))
        except OSError:
            size = 0
        data.append({"filename": f, "size": size})
    return JsonResponse({"code": 0, "data": data})


@login_required
@csrf_exempt
def api_preview(request):
    if request.method != "POST":
        return JsonResponse({"code": 405, "msg": "仅支持POST"})
    rsid, fl, archid, image_type, err = _resolve(request, request.POST)
    if err:
        return err
    filename = request.POST.get("filename", "")
    if not FN_RE.match(filename):
        return JsonResponse({"code": 400, "msg": "文件名不合法"})
    try:
        ops = json.loads(request.POST.get("ops") or "[]")
    except Exception:
        return JsonResponse({"code": 400, "msg": "ops 格式错误"})

    image_dir = build_image_dir(image_type, rsid, fl, archid)
    save_path = os.path.join(image_dir, filename)

    try:
        s = _get_session(rsid, archid, filename, save_path)
    except FileNotFoundError:
        return JsonResponse({"code": 404, "msg": "这一页不存在"})
    except Exception as e:
        logger.error("加载会话失败 %s: %s", filename, e)
        return JsonResponse({"code": 500, "msg": f"加载失败: {e}"})

    try:
        t0 = time.time()
        with s["lock"]:
            im = _apply_ops_with_cache(s, ops)
            out = io.BytesIO()
            im.save(out, "JPEG", quality=82)
            data = out.getvalue()
            w, hgt = im.size
        logger.info(
            "preview %s ops=%d %s → 输出 %d×%d %d B 耗时 %.2fs",
            filename,
            len(ops),
            _ops_brief(ops),
            w,
            hgt,
            len(data),
            time.time() - t0,
        )
    except Exception as e:
        logger.error("预览重放失败 %s: %s", filename, e)
        return JsonResponse({"code": 500, "msg": f"预览失败: {e}"})

    resp = HttpResponse(data, content_type="image/jpeg")
    resp["Content-Length"] = str(len(data))
    resp["Cache-Control"] = "no-store"
    resp["X-Image-Width"] = str(w)
    resp["X-Image-Height"] = str(hgt)
    return resp


@login_required
@csrf_exempt
def api_analyze(request):
    if request.method != "POST":
        return JsonResponse({"code": 405, "msg": "仅支持POST"})
    rsid, fl, archid, image_type, err = _resolve(request, request.POST)
    if err:
        return err
    filename = request.POST.get("filename", "")
    if not FN_RE.match(filename):
        return JsonResponse({"code": 400, "msg": "文件名不合法"})
    try:
        ops = json.loads(request.POST.get("ops") or "[]")
    except Exception:
        return JsonResponse({"code": 400, "msg": "ops 格式错误"})

    image_dir = build_image_dir(image_type, rsid, fl, archid)
    save_path = os.path.join(image_dir, filename)

    try:
        s = _get_session(rsid, archid, filename, save_path)
        ops_for = _ops_for_analyze(ops)
        with s["lock"]:
            im = s["origin_im"].copy()
            for op in ops_for:
                im = _apply_one_op(im, s["paper"], op)
    except FileNotFoundError:
        return JsonResponse({"code": 404, "msg": "这一页不存在"})
    except Exception as e:
        logger.error("分析失败 %s: %s", filename, e)
        return JsonResponse({"code": 500, "msg": f"分析失败: {e}"})

    try:
        result = _analyze_image(im)
    finally:
        try:
            im.close()
        except Exception:
            pass

    return JsonResponse({"code": 0, "data": result})


@login_required
@csrf_exempt
def api_heartbeat(request):
    if request.method != "POST":
        return JsonResponse({"code": 405, "msg": "仅支持POST"})
    rsid, fl, archid, image_type, err = _resolve(request, request.POST)
    if err:
        return err
    filename = request.POST.get("filename", "")
    if not FN_RE.match(filename):
        return JsonResponse({"code": 400, "msg": "文件名不合法"})
    key = (rsid, archid, filename)
    with _SESSIONS_LOCK:
        s = _SESSIONS.get(key)
        if s is not None:
            s["last_active"] = time.time()
            return JsonResponse({"code": 0, "alive": True})
    return JsonResponse({"code": 0, "alive": False})


@login_required
@csrf_exempt
def api_release(request):
    if request.method != "POST":
        return JsonResponse({"code": 405, "msg": "仅支持POST"})
    rsid, fl, archid, image_type, err = _resolve(request, request.POST)
    if err:
        return err
    filename = request.POST.get("filename", "")
    if not FN_RE.match(filename):
        return JsonResponse({"code": 400, "msg": "文件名不合法"})
    _release_session(rsid, archid, filename)
    return JsonResponse({"code": 0})


@login_required
@csrf_exempt
def api_save_page(request):
    if request.method != "POST":
        return JsonResponse({"code": 405, "msg": "仅支持POST"})
    rsid, fl, archid, image_type, err = _resolve(request, request.POST)
    if err:
        return err
    filename = request.POST.get("filename", "")
    if not FN_RE.match(filename):
        return JsonResponse({"code": 400, "msg": "文件名不合法"})
    try:
        ops = json.loads(request.POST.get("ops") or "[]")
    except Exception:
        return JsonResponse({"code": 400, "msg": "ops 格式错误"})

    image_dir = build_image_dir(image_type, rsid, fl, archid)
    save_path = os.path.join(image_dir, filename)

    conn = None
    row = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute("SELECT RSID FROM RS_ARCHINFO WHERE ARCHID=?", (archid,))
        row = cursor.fetchone()
        cursor.close()
    except Exception as e:
        logger.error(f"查材料归属失败 archid={archid}: {e}")
        return JsonResponse({"code": 500, "msg": "查询材料归属失败"})
    finally:
        if conn:
            conn.close()
    if not row:
        return JsonResponse({"code": 400, "msg": "材料不存在"})
    real_rsid = row[0]
    if real_rsid is not None and int(real_rsid) != int(rsid):
        return JsonResponse(
            {"code": 403, "msg": f"安全拦截：该材料属于其他人员({real_rsid})"}
        )

    if not os.path.exists(save_path):
        return JsonResponse({"code": 404, "msg": "这一页不存在"})

    try:
        s = _get_session(rsid, archid, filename, save_path)
    except FileNotFoundError:
        return JsonResponse({"code": 404, "msg": "这一页不存在"})
    except Exception as e:
        logger.error("加载会话失败 %s: %s", filename, e)
        return JsonResponse({"code": 500, "msg": f"加载失败: {e}"})

    reject = None
    det = {}
    try:
        t0 = time.time()
        with s["lock"]:
            im = _apply_ops_with_cache(s, ops)
            # 判据顺手在这个锁里算完：origin_im 就是磁盘上当前那张图，
            # im 就是这次 ops 重放的结果，两者对比才叫"保存前后"。
            bad, why, det = _judge(s["origin_im"], im, ops)
            if bad:
                reject = why
            out = io.BytesIO()
            if filename.lower().endswith(".png"):
                im.save(out, "PNG", optimize=True)
            else:
                im.save(out, "JPEG", quality=92)
            plain = out.getvalue()
        logger.info(
            "save 重放 %s ops=%d %s → 输出 %d×%d 耗时 %.2fs",
            filename,
            len(ops),
            _ops_brief(ops),
            im.width,
            im.height,
            time.time() - t0,
        )
    except Exception as e:
        logger.error("保存重放失败 %s: %s", filename, e)
        return JsonResponse({"code": 500, "msg": f"重放失败: {e}"})

    # 判据不通过：一个字节都不写，原图保持不动，把原因回给前端。
    # 这样"存坏"这件事从根本上不会发生，也就不需要回滚。
    if reject:
        b, a = det.get("before") or {}, det.get("after") or {}
        logger.error(
            "保存被拒 %s: %s | 之前 墨迹 %.2f%% 纸面 %.0f 白白行 %.1f%% 黑行 %.1f%%"
            " | 之后 墨迹 %.2f%% 纸面 %.0f 白行 %.1f%% 黑行 %.1f%%",
            filename,
            reject,
            b.get("ink", -1),
            b.get("paper", -1),
            b.get("white", -1),
            b.get("black", -1),
            a.get("ink", -1),
            a.get("paper", -1),
            a.get("white", -1),
            a.get("black", -1),
        )
        return JsonResponse(
            {
                "code": 409,
                "msg": reject + "。这次没有写入，原图没动；把对应的操作撤销后再保存。",
                "detail": det,
            }
        )

    # 判据通过，直接覆盖落盘：不留 .bak，原件只有磁盘上这一份，
    # 需要还原就走"清空 ops 重放 / 重新扫描"，不靠旁路备份。
    tmp_path = save_path + ".tmp"
    md5 = hashlib.md5(plain).hexdigest()
    try:
        with open(tmp_path, "wb") as f:
            f.write(encrypt_image(plain))
    except Exception as e:
        _safe_remove(tmp_path)
        return JsonResponse({"code": 500, "msg": f"存储失败: {e}"})

    try:
        with open(tmp_path, "rb") as f:
            back = f.read()
        if len(back) < 8:
            raise ValueError("文件不足 8 字节")
        back_n = struct.unpack("<I", back[:4])[0]
        need = ((back_n + 15) // 16) * 16
        cipher = AES.new(settings.SCAN_AES_KEY, AES.MODE_ECB)
        back_plain = cipher.decrypt(back[8 : 8 + need])[:back_n]
        if hashlib.md5(back_plain).hexdigest() != md5:
            _safe_remove(tmp_path)
            return JsonResponse({"code": 500, "msg": "回读 MD5 不一致"})
    except Exception as e:
        _safe_remove(tmp_path)
        return JsonResponse({"code": 500, "msg": f"回读异常: {e}"})

    try:
        os.replace(tmp_path, save_path)
    except Exception as e:
        _safe_remove(tmp_path)
        return JsonResponse({"code": 500, "msg": f"替换失败: {e}"})

    # 保存成功：新图成为基线，清空历史缓存
    with s["lock"]:
        old_origin = s.get("origin_im")
        old_current = s.get("current_im")
        old_hist = s.get("hist_imgs") or []
        new_paper = _paper_rgb(im)
        s["origin_im"] = im.copy()
        s["paper"] = new_paper
        s["current_im"] = None
        s["ops_hash"] = None
        s["hist_ops"] = []
        s["hist_imgs"] = []
        s["last_active"] = time.time()
    _close_images(old_origin, old_current, old_hist)

    for attempt in range(3):
        try:
            _update_descript(rsid, archid, filename, len(plain), md5, fl)
            break
        except Exception as db_err:
            if attempt == 2:
                logger.error(f"RS_DESCRIPT 更新失败: {db_err}")
            else:
                time.sleep(0.5)

    try:
        cache.delete(f"scan:pages:{rsid}:{archid}")
        cache.delete_pattern(f"ocr:archinfo:{rsid}:*")
        cache.delete_pattern("scan_stats:*")
    except Exception as ce:
        logger.warning(f"清理缓存失败: {ce}")

    _b, _a = det.get("before") or {}, det.get("after") or {}
    logger.info(
        "保存页 %s: ops=%d 落盘 %d B MD5 %s | 墨迹 %.2f%%→%.2f%% "
        "纸面 %.0f→%.0f 白行 %.1f%%→%.1f%% 黑行 %.1f%%→%.1f%%",
        filename,
        len(ops),
        len(plain),
        md5[:8],
        _b.get("ink", -1),
        _a.get("ink", -1),
        _b.get("paper", -1),
        _a.get("paper", -1),
        _b.get("white", -1),
        _a.get("white", -1),
        _b.get("black", -1),
        _a.get("black", -1),
    )
    return JsonResponse({"code": 0, "msg": "已保存", "md5": md5, "size": len(plain)})
