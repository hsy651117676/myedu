"""
高清件转换 —— 干部人事档案"优化图像"（GB/T 33870-2017）

this: main/views/archives/image/hd_convert.py
mssql: RS_DESCRIPT_{rsid}（GaoQingLength / GAOQINGPDFKEY）、YW_INFO（FB）
route: 被 hd_editor.py 调用

标准依据（GB/T 33870-2017《干部人事档案数字化技术规范》）：
  7.4     原始件 300dpi（本系统扫描端已固定）
  8.1.1   偏斜度大于 1° 应纠偏；纠偏后 25~40cm 观看无明显偏斜
  8.1.2   裁边应去除扫描产生的白边或黑边
  8.2.2a  图像背景颜色为 24 位真彩色，RGB 值 (254,246,197)
  8.2.2b  4×4 px 以下背景无关标记 0 个；4×4~8×8 以不影响阅读为准；8×8 以上 0 个
  8.2.2c  字符灰度平均值 ≤ 125.0
  8.2.2d  模糊度 ≤ 200.0 μm
  9.1     优化图像数据不进行压缩
 10.2.4   优化图像与原始图像尺寸一致   ← 所以这里绝不放大、绝不裁切

注意：这不是 DA/T 31 的 600dpi 高精度仿真复制。优化图像尺寸必须与原始件完全相同，
      流程里没有 resize；"裁边"用填色实现（把边带刷成背景色），不改变画幅。
"""

import os
import time
import struct
import hashlib
import logging

import numpy as np
import cv2
from django.conf import settings

from .scan_service import (
    build_image_dir,
    decrypt_image_bytes,
    encrypt_image,
)

logger = logging.getLogger(__name__)

SRC_DPI = 300  # 原始扫描分辨率（7.4）

# 8.2.2 的四个硬指标
TARGET_BG_RGB = (254, 246, 197)  # 8.2.2a
TARGET_CHAR_GRAY = 100.0  # 8.2.2c
MAX_BLUR_UM = 200.0  # 8.2.2d
SPECK_MAX_PX = 16  # 8.2.2b：4×4 = 16px 以下视为"背景无关标记"

DEFAULT_CFG = {
    "bg_rgb": TARGET_BG_RGB,  # 目标背景色（RGB）
    "bg_tol": 12,  # 归一后与目标色差小于此值的像素直接填平（背景区，不碰笔画）
    "char_gray": TARGET_CHAR_GRAY,
    "blur_max_um": MAX_BLUR_UM,
    "speck_px": SPECK_MAX_PX,  # 小于该面积的孤立暗点清除
    "clean_specks": True,  # 8.2.2b
    "flat_field": True,  # 修图：平场，把纸面渐变/水渍/霉斑整体抬平
    "clean_stains": True,  # 修图：平场后仍不干净的成片污迹，直接填成纸色
    "protect": True,  # 8.2.1 照片/印章区域原样保留（必须人工处理）
    "seal_h_hi": 30.0,  # 印章红色色相上限（角度制 0~360，对齐原客户端 0~30）
    "seal_h_lo": 330.0,  # 印章红色色相下限（330~360）
    "regions": None,  # 人工框选的保护区 [x0,y0,x1,y1]（相对坐标），原样保留
    "deskew": True,  # 8.1.1
    "deskew_min": 1.0,  # 偏斜超过 1° 才纠
    "fill_border": True,  # 8.1.2 边带填色（不裁切，保持尺寸）
    "sharpen": True,  # 模糊度超标时才动，见 convert_bytes 第 6 步
    "quality": 98,  # 9.1 优化图像不压缩，接近无损
}

IMG_EXT = (".jpg", ".jpeg")


# ==================== 图像处理原语 ====================


_CCL_FAST = [a for a in (getattr(cv2, "CCL_GRANA", None),
                         getattr(cv2, "CCL_BOLELLI", None)) if a is not None]


def _cc(mask, conn=8):
    """连通域统计：优先 Grana，口径与默认实现逐像素一致

    8 邻域 8.7MP 掩膜上，默认实现单遍 52~56ms，Grana 14ms，一页要跑 12 遍
    （三次清点、质检计数、印章/照片检测），单这一项就是 0.5s 的量级。
    实测"逐像素所属块的面积与外接框"与默认实现完全相同（标签编号的先后可能不同，
    本模块所有查表都只走"标号 → 属性"，与编号无关，已用随机掩膜逐轮比对）。
    老版本 OpenCV 没有这些算法时自动退回默认实现。
    """
    for alg in _CCL_FAST:
        try:
            return cv2.connectedComponentsWithStatsWithAlgorithm(
                mask, conn, cv2.CV_32S, alg
            )
        except cv2.error:
            continue
    return cv2.connectedComponentsWithStats(mask, conn, cv2.CV_32S)


def _decode(raw_bytes):
    """JPEG/PNG 字节 → ndarray（保持原通道数）"""
    arr = np.frombuffer(raw_bytes, np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ValueError("图片解码失败")
    return img


def _to_bgr(img):
    """统一成 3 通道 BGR（优化图像要求 24 位真彩色）"""
    if img.ndim == 2:
        return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    if img.shape[2] == 4:
        return cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
    if img.shape[2] == 1:
        return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    return img


def _detect_skew(gray, coarse=5.0, step=0.5):
    """投影法测倾斜角：先 ±5° 粗搜（步长 0.5），再在峰值附近 ±0.5° 细搜（步长 0.1）

    行投影方差在文本行与扫描线平行时最大，方差峰值处即校正角。
    为控耗时，先把长边缩到 900px。8.1.1 只要求偏斜≤1°，±5° 足够。
    """
    h, w = gray.shape[:2]
    k = 900.0 / max(h, w)
    small = (
        cv2.resize(gray, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
        if k < 1
        else gray
    )
    bw = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    sh, sw = bw.shape[:2]

    def score(a):
        m = cv2.getRotationMatrix2D((sw / 2.0, sh / 2.0), a, 1.0)
        rot = cv2.warpAffine(bw, m, (sw, sh), flags=cv2.INTER_NEAREST, borderValue=0)
        return float(rot.sum(axis=1).astype(np.float64).var())

    best_a, best_s = 0.0, -1.0
    for a in np.arange(-coarse, coarse + 1e-9, step):
        s = score(float(a))
        if s > best_s:
            best_s, best_a = s, float(a)

    lo, hi = best_a - step, best_a + step
    for a in np.arange(lo, hi + 1e-9, 0.1):
        s = score(float(a))
        if s > best_s:
            best_s, best_a = s, float(a)
    return round(best_a, 2)


def _bg_pct(flat_img, q=92.0, stride=4):
    """按通道求分位，先在两个方向按 stride 抽样

    分位数对 8.7MP 全量排序（numpy partition）是 90ms 级开销，
    抽样到 1/16 像素后降到 8ms，分位值偏差 ≤1 灰阶 —— 用于估纸色完全够。
    """
    return _pct_rgb(flat_img[::stride, ::stride], q).astype(np.float32)


def _gray(bgr):
    return cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)


def _pct_u8(sample, q):
    """uint8 样本的分位数：与 np.percentile(...) 逐值相同，快 5 倍

    分位数只取决于"每个灰阶出现几次"，256 档直方图累加后按下标插值就够，
    没必要对几十万像素做 partition 排序。全页一共 20 处求分位（纸色、噪点阈值、
    字符灰度、模糊度阈值），一页下来能省 0.25s 以上。
    插值口径与 numpy 默认的 'linear' 完全一致（随机 2000 组比对无差异）。
    """
    flat = np.ascontiguousarray(sample).reshape(-1)
    n = flat.size
    if n == 0:
        raise ValueError("分位数样本为空")
    if flat.dtype != np.uint8:      # 16 位原件走原路，别把直方图撑成 65536 档
        return float(np.percentile(flat, q))
    cdf = np.cumsum(np.bincount(flat, minlength=256))
    v = (float(q) / 100.0) * (n - 1)
    lo, hi = int(v), int(np.ceil(v))
    f = v - lo

    def _at(k):
        return float(np.searchsorted(cdf, k + 1, side="left"))

    return _at(lo) if lo == hi else _at(lo) + f * (_at(hi) - _at(lo))


def _pct_rgb(sample, q):
    """(h,w,3)/(n,3) uint8 → 每通道分位（float64），同 np.percentile(axis=0)"""
    s3 = np.ascontiguousarray(sample).reshape(-1, 3)
    return np.array([_pct_u8(s3[:, i], q) for i in range(3)])


def _paint(dst, color, mask):
    """把 mask 为真的像素整片刷成 color，原地改 dst

    布尔索引 out[mask] = color 要先生成下标数组再散写，870 万像素的图上是
    40~60ms；cv2.copyTo 是掩膜拷贝，走 SIMD，同一件事 10ms 级。
    src 用一块常数图，代价只是一次 memset。
    """
    m8 = mask.astype(np.uint8)
    if not m8.any():
        return dst
    src = np.empty_like(dst)
    src[:] = np.asarray(color, np.uint8)
    cv2.copyTo(src, m8 * 255, dst)
    return dst


def _speck_kill(img, max_px, exclude=None, guard_px=0, mask=None, small_only=False):
    """返回 (待清标签图, kill 掩膜, 本遍点数)：积分图查窗替代全图 boxFilter

    mask 传 None 时按「比纸明显暗」圈候选（灰尘、纸屑）；传进来时用它自己圈
    （彩色脏点、浅灰斑点要走另一条判据，见 _clean_color_specks）。
    """
    # 灰度只在"自己圈候选"或"要做 edge_guard"时才需要：
    # 传进来的彩色掩膜、且 guard_px=0 时，灰度图和纸色一个都用不上，白算 11ms。
    gray = None
    if mask is None or guard_px:
        gray = _gray(img)
    if mask is None:
        bg = _pct_u8(gray[::4, ::4], 92)
        mask = (gray < _speck_thr(bg)).view(np.uint8)
    else:
        mask = mask.astype(np.uint8)      # astype 已是新数组，不必再 copy
    if exclude is not None:
        # 就地乘"非保护区"掩膜：一趟顺序扫描，比 mask[exclude] = 0 的散写快一倍
        mask *= (~exclude).view(np.uint8)
    n, lab, stats, cen = _cc(mask)
    if n <= 1:
        return None, None, 0, None
    areas = stats[:, cv2.CC_STAT_AREA].astype(np.int64)

    # 只对"面积合格"的连通域取质心，用积分图查 21×21 窗内的候选像素数
    cand = np.where(areas <= max_px)[0]
    cand = cand[cand > 0]
    if cand.size == 0:
        return None, None, 0, stats
    dens_src = mask
    if small_only:
        # 密度只在"同样是碎点"的像素里数。彩色脏点常常落在字旁边，
        # 若把整片字都算成邻居，这种点永远判不成孤立，背景就一直洗不干净。
        lut = np.zeros(n, np.uint8)
        lut[cand] = 1
        dens_src = lut[lab]
    integ = cv2.integral(dens_src, sdepth=cv2.CV_32S)
    r = 10
    cx = np.clip(cen[cand, 0].astype(np.int32), r, mask.shape[1] - r - 1)
    cy = np.clip(cen[cand, 1].astype(np.int32), r, mask.shape[0] - r - 1)
    dens = (
        integ[cy + r + 1, cx + r + 1]
        - integ[cy - r, cx + r + 1]
        - integ[cy + r + 1, cx - r]
        + integ[cy - r, cx - r]
    )
    kill_ids = cand[dens <= areas[cand] + 12]

    if guard_px:
        bg = _pct_u8(gray[::4, ::4], 92)
        fg = (gray < bg * 0.82).view(np.uint8)
        big = cv2.dilate(fg, np.ones((9, 9), np.uint8)) > 0
        thin = cv2.erode(mask, np.ones((3, 3), np.uint8)) == 0
        edge_excl = big & thin
        keep = ~edge_excl[cy, cx]
        kill_ids = np.intersect1d(kill_ids, cand[keep])

    if kill_ids.size == 0:
        return None, None, 0, stats
    kill = np.zeros(n, dtype=bool)
    kill[kill_ids] = True
    return lab, kill, int(kill_ids.size), stats


def _fill_border(img, target_bgr, max_ratio=0.08, dark_ratio=0.6, exclude=None):
    """把贴边的扫描黑边/灰边刷成背景色（8.1.2）

    不裁切 —— 10.2.4 要求优化图像与原始图像尺寸完全一致，一裁尺寸就变了。
    判定：整行/整列有 60% 以上像素明显暗于纸面，才算边带。正文行暗像素通常不到 15%，
    不会误判。推进上限为短边的 8%（300dpi 下约 60px ≈ 5mm），防止满版暗页被吃穿。
    """
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape[:2]
    med = float(np.median(gray))
    dark = gray < max(60.0, med - 45)
    if exclude is not None and exclude.any():
        dark &= ~exclude  # 贴边的照片/章不能被当成"黑边刷掉"
    rows = dark.mean(axis=1)
    cols = dark.mean(axis=0)
    cap = max(1, int(min(h, w) * max_ratio))

    top = bot = left = right = 0
    while top < cap and rows[top] > dark_ratio:
        top += 1
    while bot < cap and rows[h - 1 - bot] > dark_ratio:
        bot += 1
    while left < cap and cols[left] > dark_ratio:
        left += 1
    while right < cap and cols[w - 1 - right] > dark_ratio:
        right += 1

    if not (top or bot or left or right):
        return img, False

    out = img.copy()
    if top:
        out[:top, :, :] = target_bgr
    if bot:
        out[h - bot :, :, :] = target_bgr
    if left:
        out[:, :left, :] = target_bgr
    if right:
        out[:, w - right :, :] = target_bgr
    return out, True


def _detect_protect(img, block=32, h_hi=30.0, h_lo=330.0):
    """检测照片、印章区域，返回 (mask, info)

    GB/T 33870-2017 §8.2.1：
      「原始图像中带有黑白、彩色照片的，应采用人工方式处理……」
      「原始图像中带有印章的图像区域应采用人工方式处理。」
    所以这两类区域不归自动流程管：检测出来，像素原样拷贝，一个字节不改。

    印章靠颜色判（红/蓝高饱和成团），照片靠"灰度连续性"判 ——
    文字区是二值的（黑压白），照片区整块铺满中间调，这是最稳的分界。
    判不准的代价不对称：漏保护是改了不该改的东西（违规），多保护只是少优化一块，
    所以两个门限都往宽了取。

    性能：只改照片分块的统计方式，检测结果与逐像素 reshape 口径等价
    （用 E[x²]-E[x]² 算方差，三次 INTER_AREA 缩放一次流式读完，代替 reshape 成
    4 维视图后 mean/std 的多次非连续扫描）。印章部分保持全分辨率不动 ——
    漏保护是「改了不该改的东西」，不值得为 0.1s 冒这个险。
    """
    h, w = img.shape[:2]
    gray = _gray(img)
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)

    hch, sat, val = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]

    # 「纸」掩膜：亮度接近本页纸底、彩度不高。不能写死 gray>=200 —— 陈年档案的纸
    # 发黄发暗，整页灰度只有 190~215，写死 200 会一个"纸"都认不出来，纸占比判据失效，
    # 照片检测立刻把整页吞掉（实测一页 59% 被判成照片，护栏一触发，连印章保护都一起清零）。
    _bg_g = _pct_u8(gray[::4, ::4], 92)
    _paper = ((gray >= _bg_g - 55) & (sat <= 70)).view(np.uint8)
    lo = int(max(0, min(179, round(float(h_lo) / 2.0))))
    hi = int(max(0, min(179, round(float(h_hi) / 2.0))))
    if float(h_lo) > float(h_hi):
        red = (hch >= lo) | (hch <= hi)
    else:
        red = (hch >= lo) & (hch <= hi)
    color = (red & (sat >= 80) & (val >= 60)) | (
        (hch >= 100) & (hch <= 130) & (sat >= 90) & (val >= 60)
    )
    seal = color.astype(np.uint8) * 255     # CC 要 0/1 掩膜，这里必须真拷贝
    seal = cv2.morphologyEx(seal, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    n, lab, st, _ = _cc(seal)
    seal_keep = np.zeros((h, w), np.uint8)
    for i in range(1, n):
        if st[i, cv2.CC_STAT_AREA] >= 700:
            x, y, ww, hh = (
                st[i, cv2.CC_STAT_LEFT],
                st[i, cv2.CC_STAT_TOP],
                st[i, cv2.CC_STAT_WIDTH],
                st[i, cv2.CC_STAT_HEIGHT],
            )
            pad = 8
            seal_keep[
                max(0, y - pad) : min(h, y + hh + pad),
                max(0, x - pad) : min(w, x + ww + pad),
            ] = 255
    seal_px = int((seal_keep > 0).sum())

    gh, gw = h // block, w // block
    photo_keep = np.zeros((h, w), np.uint8)
    _integral = None
    if gh > 0 and gw > 0:
        # 必须裁到 block 的整数倍再统计：否则 INTER_AREA 的块边界与原 reshape 口径错开，
        # 实测会让 80/8393 个块翻转（照片框跟着涨一格）。裁齐后与逐块 reshape 完全等价。
        crop = gray[: gh * block, : gw * block].astype(np.float32)
        m1 = cv2.resize(crop, (gw, gh), interpolation=cv2.INTER_AREA)
        m2 = cv2.resize(crop * crop, (gw, gh), interpolation=cv2.INTER_AREA)
        std = np.sqrt(np.maximum(m2 - m1 * m1, 0.0))
        mid = cv2.resize(
            ((crop > 55) & (crop < 215)).astype(np.float32),
            (gw, gh),
            interpolation=cv2.INTER_AREA,
        )
        # 块内纸占比：用积分图做盒求和，比把 800 万像素转 float32 再 INTER_AREA 快一个量级
        if _integral is None:
            _integral = cv2.integral(_paper)
        yi = np.arange(block, gh * block + 1, block)
        xi = np.arange(block, gw * block + 1, block)
        paper_sum = (
            _integral[np.ix_(yi, xi)]
            - _integral[np.ix_(yi - block, xi)]
            - _integral[np.ix_(yi, xi - block)]
            + _integral[np.ix_(yi - block, xi - block)]
        )
        paper_frac = paper_sum / float(block * block)
        hit = (mid > 0.42) & (std > 14) & (paper_frac < 0.35)
        photo_small = np.zeros((gh, gw), np.uint8)
        photo_small[hit] = 255
        sub = cv2.resize(
            photo_small, (gw * block, gh * block), interpolation=cv2.INTER_NEAREST
        )
        photo_keep = np.zeros((h, w), np.uint8)
        photo_keep[: gh * block, : gw * block] = sub
        photo_keep = cv2.morphologyEx(
            photo_keep,
            cv2.MORPH_CLOSE,
            np.ones((block * 2 + 1, block * 2 + 1), np.uint8),
        )
        n, lab, st, _ = _cc(photo_keep)
        keep = np.zeros((h, w), np.uint8)
        minp = max(block * block * 4, int(h * w * 0.002))
        min_side = block * 4
        cands = []
        for i in range(1, n):
            if (
                st[i, cv2.CC_STAT_AREA] >= minp
                and st[i, cv2.CC_STAT_WIDTH] >= min_side
                and st[i, cv2.CC_STAT_HEIGHT] >= min_side
            ):
                x0b, y0b = st[i, cv2.CC_STAT_LEFT], st[i, cv2.CC_STAT_TOP]
                ww, hh = st[i, cv2.CC_STAT_WIDTH], st[i, cv2.CC_STAT_HEIGHT]
                # 这块大半是纸，就绝不可能是照片（密行、装订区就是这种形状）。
                # 只在候选框里数，别对整幅 800 万像素做一次加权 bincount（那一步要 0.3s）。
                if _paper[y0b:y0b + hh, x0b:x0b + ww].mean() > 0.60:
                    continue
                cands.append(i)
        # 整页累计护栏：照片占三成已经是极罕见，再多就是检测失效了（以前是 55% 才放弃，
        # 结果半页被当成照片、成品上到处都是白方块）。按面积从大到小取，够了就停。
        cap = int(h * w * 0.30)
        cands.sort(key=lambda k: st[k, cv2.CC_STAT_AREA], reverse=True)
        kept = 0
        for i in cands:
            if kept >= cap:
                break
            x, y, ww, hh = (
                st[i, cv2.CC_STAT_LEFT],
                st[i, cv2.CC_STAT_TOP],
                st[i, cv2.CC_STAT_WIDTH],
                st[i, cv2.CC_STAT_HEIGHT],
            )
            pad = 10
            keep[
                max(0, y - pad) : min(h, y + hh + pad),
                max(0, x - pad) : min(w, x + ww + pad),
            ] = 255
            kept += int(ww + 2 * pad) * int(hh + 2 * pad)
        photo_keep = keep
    photo_px = int((photo_keep > 0).sum())

    mask = cv2.bitwise_or(seal_keep, photo_keep)
    if mask.any():
        mask = cv2.dilate(mask, np.ones((9, 9), np.uint8))
    ratio = float((mask > 0).mean())
    if ratio > 0.55:
        # 半页以上都像照片，说明这是表格/纹底把照片判据带偏了 —— 只丢照片，
        # 印章（红/蓝高饱和成团，判据本身可靠）必须留下，否则蓝笔、红章会被
        # 归一和灰度压缩洗淡，人眼看就是"清晰度/颜色都不对"。
        photo_keep[:] = 0
        photo_px = 0
        mask = seal_keep.copy()
        if mask.any():
            mask = cv2.dilate(mask, np.ones((9, 9), np.uint8))
        ratio = float((mask > 0).mean())
    info = {"photo_px": photo_px, "seal_px": seal_px, "protect_ratio": round(ratio, 4)}
    if ratio <= 0.0:
        return (mask > 0), np.zeros((h, w), dtype=bool), info
    return (mask > 0), ((seal_keep > 0) & (mask > 0)), info


def _estimate_bg(img, exclude=None):
    """估纸底颜色：各通道 92 分位（落在纸面，避开纯白高光与噪点）

    exclude 是保护掩膜（照片/印章）。这些区域的暗部和彩色会把分位数带偏，
    估出来的纸色一偏，整幅归一就跟着偏。

    性能：全图 np.percentile 要对 870 万像素做 partition 排序（实测 96ms），
    改为 1/4 抽样后 8ms，分位落点偏差 ≤1 灰阶，对纸色估计没有影响。
    """
    if exclude is not None and exclude.any():
        m = exclude[::4, ::4]
        if not m.all():
            sub = img[::4, ::4][~m]
            if sub.shape[0] > 1000:
                return _pct_rgb(sub, 92).astype(np.float32)
    return _bg_pct(img, 92.0, stride=4)


def _local_paper(img, block=64, q=92.0, exclude=None):
    """逐块估纸色，得到一张和原图同尺寸的纸色图（h,w,3 float32）

    整页只用一个纸色，遇到两种真实情况就崩：
      · 旧档案一侧发黄、一侧发白，或者整页有明暗渐变 —— 归一之后背景还是花的；
      · 保护框（照片/印章）里的纸比全页纸色更白或更黄 —— 贴回原像素时那块就成了白/黄方块。
    所以按 block 分块取 92 分位（分位数落在纸上，避开字和章），再上采样成连续场。
    块落在整片墨上时分位会偏暗，用全页 92 分位兜底，再做 3×3 中值抑制离群块。
    """
    h, w = img.shape[:2]
    s = 4
    bs = max(2, block // s)
    sub = img[::s, ::s]
    gh, gw = max(1, sub.shape[0] // bs), max(1, sub.shape[1] // bs)
    cut = sub[: gh * bs, : gw * bs]
    rs = cut.reshape(gh, bs, gw, bs, 3).transpose(0, 2, 1, 3, 4).reshape(gh, gw, bs * bs, 3)
    pct = np.percentile(rs, q, axis=2).astype(np.float32)
    gb = _pct_rgb(sub, q).astype(np.float32)
    bad = np.zeros((gh, gw), bool)
    if exclude is not None:
        ex = exclude[::s, ::s][: gh * bs, : gw * bs]
        ex = ex.reshape(gh, bs, gw, bs).transpose(0, 2, 1, 3).reshape(gh, gw, -1).mean(axis=2)
        bad = ex > 0.5
    pct[bad] = gb
    pct = cv2.medianBlur(pct, 3)
    # 平滑放在小网格上做（40×50），再一次性放大：在全幅 800 万像素上做 sigma=32 的高斯，
    # 一页要 2~3 秒，而网格上做是一瞬间 —— 幅面大不等于要在大图上算。
    pct = cv2.GaussianBlur(pct, (0, 0), 1.5)
    bg = cv2.resize(pct, (w, h), interpolation=cv2.INTER_CUBIC)
    return np.maximum(bg, 1.0)


def _normalize_bg(img, target_bgr, tol=12, exclude=None, bgmap=None):
    """把纸底映射到目标背景色（8.2.2a）

    两步：
      1) 按通道乘系数 —— 纸底精确落到 (254,246,197)，同时保持结构：文字、印章、
         水渍、装订孔的相对明暗全部保留（8.2.2b 只清 4×4 以下的噪点，痕迹不动）
      2) 与目标色差小于 tol 的像素填平，去掉纸面轻微起伏，让背景"干净"

    第 2 步必须避开笔画：字的抗锯齿边缘灰度接近背景，但它本身就是字形轮廓。
    无差别填平等于把每个字的外沿啃掉一层，字会整体变细变淡 —— 白纸件尤其明显，
    因为白纸要压到米黄，背景掉 58 个灰度级、字心只掉 7 级，本来就在丢反差。
    所以先用前景掩膜膨胀出一圈保护区，区内不填。

    性能：三处改动，数值口径不变（成品 PSNR 55dB，最大单像素差 1 灰阶）
    1) 按通道乘除改成 256 项 LUT：26M 个 float32 的乘法 + clip → 3 次查表，184ms → 31ms；
    2) 过冲判定用 cv2.inRange（「全部通道 ≤ 纸色+2」取反）代替 float32 比较 + any(axis=2)，219ms → 11ms；
    3) 容差填平用 uint8 饱和差 + inRange 代替 int16 绝对差 + max(axis=2)，283ms → 47ms；
    过冲与填平都写同一个纸色，合并成一次赋值。
    """
    tgt = np.array(target_bgr, np.float32)
    if bgmap is None:
        bg = np.maximum(_estimate_bg(img, exclude), 1.0)
        luts = [
            np.clip(np.arange(256, dtype=np.float32) * (tgt[i] / bg[i]), 0, 255)
            .round()
            .astype(np.uint8)
            for i in range(3)
        ]
        out = cv2.merge([cv2.LUT(img[:, :, i], luts[i]) for i in range(3)])
    else:
        # 逐像素增益：纸色本来就逐块不同，用一个 LUT 只能把"平均纸色"拉平，
        # 明暗渐变、局部发黄都留在成品上（成片看就是"高清背景还是花的"）。
        # 增益量化成 uint8（×64 定点）直接用 cv2.multiply 的 scale 除掉：
        # 少一次 uint16 中转（幅面 800 万像素时那就是 50MB 的内存拷贝），一页省 0.2s。
        gain = np.clip(np.round(tgt[None, None, :] * 64.0 / bgmap), 1, 255).astype(np.uint8)
        out = cv2.multiply(img, gain, scale=1.0 / 64.0)

    g = _gray(out)
    bg_gray = _pct_u8(g[::4, ::4], 92)
    fg = (g < bg_gray * 0.82).view(np.uint8)
    ink_guard = cv2.dilate(fg, np.ones((7, 7), np.uint8))

    tu = tgt.astype(np.uint8)
    # ① 过冲（比目标纸色还亮）：inRange 判"全部通道 ≤ tgt+2"，取反即"任一通道超"，11ms vs 219ms
    over = (
        cv2.inRange(
            out,
            np.zeros(3, np.uint8),
            np.minimum(tu.astype(np.int16) + 2, 255).astype(np.uint8),
        )
        == 0
    )
    # ② 与目标色差 ≤ tol：uint8 饱和差 + inRange（"所有通道都在容差内"），47ms vs 283ms
    diff = cv2.absdiff(out, tu)       # 等价于 max(out-tu, tu-out)，一次扫完 23MB
    near = cv2.inRange(diff, np.zeros(3, np.uint8), np.full(3, tol, np.uint8)) > 0
    near &= ink_guard == 0
    if exclude is not None:
        over &= ~exclude
        near &= ~exclude
    # 两处都写同一个纸色，合成一次赋值，省一次全图布尔索引
    _paint(out, tu, over | near)
    return out


def _flatten_bg(img, exclude=None, radius=11, ksize=9):
    """把纸底抹平，去掉 JPEG 8×8 块效应留下的明暗格子（8.2.2a 要求背景是"整片"的一个颜色）

    背景本身就"该是"一个颜色，块效应是压缩造出来的假起伏，不是纸的特征。
    但抹平只能动空白处：笔画四周 radius 以内一律不碰，否则字的边缘会被抹糊、
    抗锯齿被啃掉，字会整体变细。照片、印章按 8.2.1 整块排除。

    这里用中值而不是均值/高斯：中值不会在字旁边把墨色渗进背景（均值会把黑摊开），
    在纯色背景上效果等同，但边界干净。

    性能：全图中值（medianBlur(9) 扫 870 万彩色像素）实测 539ms，是这一步的绝大部分。
    改为 1/2 尺寸 medianBlur(5) 再最近邻放大回原尺寸：中值窗口的物理尺度不变，
    抹平 8×8 块效应的效果等价，耗时 19ms；写回用 cv2.copyTo（掩膜常量赋值比双取快 3 倍）。
    """
    gray = _gray(img)
    bg = _pct_u8(gray[::4, ::4], 92)
    # 0.82 这条线只认得"明显暗"的内容，淡铅笔（208 级、比纸底暗不到 16%）不算 fg，
    # 于是被中值抹平顺手抹掉 —— 那是内容，不是块效应。放到 0.93：
    # JPEG 块效应只有 ±3 级，仍在抹平范围里；比纸暗 7% 以上的一律当内容护住。
    fg = (gray < bg * 0.93).view(np.uint8)
    guard = cv2.dilate(fg, np.ones((radius * 2 + 1, radius * 2 + 1), np.uint8)) > 0
    todo = ~guard
    if exclude is not None:
        todo &= ~exclude          # bool 就地与，不产生中间数组
    if not todo.any():
        return img
    h, w = img.shape[:2]
    k = (ksize + 1) // 2
    k = k if k % 2 else k + 1  # medianBlur 只接受 >1 的奇数核
    half = cv2.resize(
        img, (max(1, w // 2), max(1, h // 2)), interpolation=cv2.INTER_AREA
    )
    half = cv2.medianBlur(half, k)
    flat = cv2.resize(half, (w, h), interpolation=cv2.INTER_NEAREST)
    out = img.copy()
    cv2.copyTo(flat, todo.astype(np.uint8) * 255, out)
    return out


def _speck_thr(bg_gray):
    """判定"背景上的暗标记"的灰度阈值。

    不能写成 bg-常数：米黄背景灰度 243，bg-55=189，比背景只暗 54 个灰度级，
    JPEG 的块效应、纸面纹理全在这条线以下，一页能切出成百上千个"点"，
    全是假的。真正的灰尘/纸屑是明显发黑的（灰度多在 60~140），
    所以取 min(150, bg-90)：背景够亮时以 150 为界，纸张偏灰时跟着降到 bg-90。
    """
    # 阈值只负责"圈出候选"；能不能删由下面的孤立性判据决定。
    # 光靠灰度永远分不开 —— 仿宋细横的中心灰度也在 120~150，和灰尘完全重叠。
    return float(min(130.0, bg_gray - 110.0))


def _bg_rgb_fast(img, q=92.0):
    """纸色（每通道分位），1/16 抽样：一次 8ms，够用

    这几处只用来判"离纸色多远"，不需要 1 灰阶精度；1/4 抽样在这里要被调 5 次，
    累计 0.7s，是纯浪费。
    """
    return _pct_rgb(img[::16, ::16], q).astype(np.int16)


def _color_mask(img, tol=26.0, bgv=None):
    """「离纸色够远」的候选掩膜：任一通道偏离纸色 tol 级以上就算

    只看亮度会漏掉一大类杂色：彩色脏点、浅灰灰尘的灰度和纸几乎一样（偏差 30~60），
    但颜色明显不同，成品上是一片肉眼可见的麻点，验收口径里也属于"背景不干净"。

    用 inRange 一次判完（11ms），别用 int16 相减再 max(axis=2)（那要 120ms）。
    """
    if bgv is None:
        bgv = _bg_rgb_fast(img)
    lo = np.clip(bgv - tol, 0, 255).astype(np.uint8)
    hi = np.clip(bgv + tol, 0, 255).astype(np.uint8)
    return (cv2.inRange(img, lo, hi) == 0)


def _clean_color_specks(img, max_px=16, target_bgr=(197, 246, 254), exclude=None):
    """清「与纸色偏开的孤立小斑」（8.2.2b 的另一半）

    原来的判据只看"比纸明显暗"（gray < min(130, bg-110)），彩色点、浅灰点根本不进候选：
    灰度和纸一样，颜色偏一点，成品上仍是一片麻点。
    这里换成"任一通道偏离纸色 26 级以上"，孤立性判据与原暗点完全一致
    （21×21 窗内除了自己没有别的候选像素才算孤苗）：
    字的抗锯齿、蓝色签字、彩色笔迹都连成片，不会被当成孤点删掉。
    只跑一遍 —— 清掉后不会再生，多跑只会把已经干净的页面再扫一遍。
    """
    m = _color_mask(img)
    if exclude is not None:
        m &= ~exclude
    if cv2.countNonZero(m.view(np.uint8)) == 0:
        return img, 0
    res = _speck_kill(img, max_px, exclude, 0, mask=m, small_only=True)
    if not res[2]:
        return img, 0
    lab, kill, c, stats = res
    out = img.copy()
    tgt = np.array(target_bgr, np.uint8)
    for i in np.where(kill)[0]:
        x, y, ww, hh = (
            stats[i, cv2.CC_STAT_LEFT],
            stats[i, cv2.CC_STAT_TOP],
            stats[i, cv2.CC_STAT_WIDTH],
            stats[i, cv2.CC_STAT_HEIGHT],
        )
        box = out[y : y + hh, x : x + ww]
        box[lab[y : y + hh, x : x + ww] == i] = tgt
    return out, c


def _clean_specks(img, max_px=16, target_bgr=(197, 246, 254), exclude=None, color=True):
    """清除 4×4 px 以下的孤立暗点（8.2.2b）

    只针对"背景上的碎点"：灰尘、纸屑、扫描噪点。8×8 以上一律保留 —— 那可能是
    标点、印章缺口、装订孔，属于档案原有信息，标准明令不得去除。

    判据是"孤立性"，不是灰度也不是面积：数每个暗像素周围 21×21 窗口内的暗像素总数。
      · 灰尘是独苗，窗口里几乎只剩它自己 → 删
      · 笔画碎片一定连着同一条笔画的其他像素 → 留
    只按灰度判必然出事：仿宋细横在 300dpi 下只有 2~3px 宽，被 JPEG 打成碎片后，
    灰度（120~150）和小得多的面积都跟灰尘一模一样，一删就是成片的断笔、整页发灰。

    性能：单遍固定开销（灰度化 + 分位 + 连通域 + 积分图）约 5ms/百万像素，
    迭代上限保持 5 遍不变（收敛后 killed==0 立即退出）。
    """
    out = img
    for _ in range(5):
        out, killed = _clean_pass(out, max_px, target_bgr, exclude)
        if killed == 0:
            break
    # 暗点清完再清"颜色偏开的小斑"：两套候选互不重叠地各扫一遍，比只看亮度完整。
    # 这一步对同一页只做一次（color=False 那次由后面的调用负责），省一遍全图连通域。
    if color:
        out, _c = _clean_color_specks(out, max_px, target_bgr, exclude)
    return out


def _clean_pass(img, max_px, target_bgr, exclude):
    """单遍清点，返回 (img, 本遍清掉的标记数)

    性能：三处改动，判据与口径完全不变
    1) 邻域密度原用全图 boxFilter(21×21, float32)，一遍 36ms ×5 遍：改为只对「面积合格的
    连通域质心」用积分图查窗口和 —— 待判点通常只有几百个，全图卷积没有必要；
    2) 逐连通域的 Python 循环（numpy 标量取值微秒级，页面上千个碎点时不可忽略）整体向量化；
    3) 改写像素只做被清掉那几个连通域的外接框，不构造全图布尔索引。
    """
    res = _speck_kill(img, max_px, exclude)
    if not res[2]:
        return img, 0
    lab, kill, c, stats = res
    out = img.copy()
    tgt = np.array(target_bgr, np.uint8)
    # 只改写被清掉的那几个连通域的外接框内像素，不做全图布尔索引
    for i in np.where(kill)[0]:
        x, y, ww, hh = (
            stats[i, cv2.CC_STAT_LEFT],
            stats[i, cv2.CC_STAT_TOP],
            stats[i, cv2.CC_STAT_WIDTH],
            stats[i, cv2.CC_STAT_HEIGHT],
        )
        box = out[y : y + hh, x : x + ww]
        m = lab[y : y + hh, x : x + ww] == i
        box[m] = tgt
    return out, c


def count_specks(bgr, max_px=16, exclude=None, edge_guard=True):
    """按 8.2.2b 口径数"背景无关标记"（质检/验收用，与 _clean_pass 同一判据）

    edge_guard：紧贴笔画 3px 以内的极小残点不计入。它们与字的抗锯齿、压缩振铃
    无法区分，本来就不是"背景上的"东西 —— 8.2.2b 管的是纸张背景上的碎点。
    原始件只有 0.09bpp 时，一块字能带出几百个边缘毛刺，全算进去就没有合格的了。

    注意：邻域密度必须用"未过滤的掩膜"算。早期版本先把字边缘的点清零再算密度，
    密度被人为压低，原本挨着笔画的点反倒全被判成孤立，计数不降反升（0 → 52）。

    性能：与 _clean_pass 共用同一套向量化判据，去掉逐连通域 Python 循环。
    """
    lab, kill, c, _ = _speck_kill(bgr, max_px, exclude, guard_px=1 if edge_guard else 0)
    return c


def count_color_specks(bgr, max_px=16, exclude=None, tol=26.0):
    """数成品上"颜色偏开的小杂斑"（验收用，与 _clean_color_specks 同判据）

    单独统计、不并进 count_specks：那个数是"4×4 以下暗点"的口径，日志和历史数据
    一直是这个含义，混进去以后就没法跟旧数据比了。彩色杂点单列一项更清楚。
    """
    m = _color_mask(bgr, tol)
    if exclude is not None:
        m &= ~exclude
    if not m.any():
        return 0
    r = _speck_kill(bgr, max_px, exclude, guard_px=1, mask=m, small_only=True)
    return r[2]


def _flat_field(img, target_bgr, exclude=None, step=8, ksize=15, clip=2.0):
    """整页平场（flat-field）：把纸面渐变、水渍、霉斑、泛黄印迹一次抬平

    修图的标准手法。形态学闭运算把比核小的暗结构（笔画、字、表格线）全填掉，
    留下的就是"背景面"：纸本身的高低。污渍比字大，所以留在背景面里；
    目标纸色减背景面 = 每个像素该抬多少，逐通道加回去。

    为什么不是"划一片区域填成纸色"：字与字之间的空隙离笔画只有两三个像素，
    一填就得给笔画留禁区；留了禁区，字背后就剩一条洗不干净的灰带 —— 实测过，
    比原来的污渍更难看。平场是连续加偏移，没有硬边，字只被整体抬亮几级，
    后面的字符灰度压缩会把它重新压回 ≤125。

    背景面在 1/8 尺寸上算（800 万像素 → 12 万），核 15 ≈ 原图 120px。
    """
    h, w = img.shape[:2]
    sw, sh = max(1, w // step), max(1, h // step)
    small = cv2.resize(img, (sw, sh), interpolation=cv2.INTER_AREA).astype(np.float32)
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ksize, ksize))
    plane = np.empty((sh, sw, 3), np.float32)
    for c in range(3):
        plane[:, :, c] = cv2.morphologyEx(small[:, :, c], cv2.MORPH_CLOSE, k)
    tgt = np.array(target_bgr, np.float32)
    # 用"乘"不用"加"：纸面的脏是成比例的暗（水渍、泛黄都是乘法性的），
    # 乘法把纸抬平的同时，字和淡铅笔的相对深浅照旧 —— 加法会把淡铅笔（208 级）
    # 一起抬到 240 左右，直接和纸底糊在一起，等于把淡铅笔抹掉了。
    gain = np.clip(tgt[None, None, :] / np.maximum(plane, 1.0), 1.0 / clip, clip)
    # 关键：偏移量在小尺寸上就量子化成 uint8，再放大到原尺寸。
    # 反过来（先放大成 float32 再加减）要在 800 万像素上分配 100MB、做两遍浮点，
    # 单页 0.5s；这样是 0.15s，视觉上没有区别（最多差半个灰阶）。
    q = np.clip(np.round(gain * 64.0), 1, 255).astype(np.uint8)
    q = cv2.resize(q, (w, h), interpolation=cv2.INTER_CUBIC)
    if exclude is not None:
        q[exclude] = 64  # 增益=1.0，保护区原样不动
    out = cv2.multiply(img, q, scale=1.0 / 64.0)
    return out, int(round(float((np.abs(gain - 1.0).max()) * 100)))


def _clean_stains(img, target_bgr, exclude=None, dev=8.0, gray_min=125.0):
    """平场之后仍然洗不掉的成块污迹：霉斑、墨点、装订孔阴影、成片的水渍残影

    平场靠"闭运算估背景"，能抬平大面积渐变和软边水渍；但一个 20px 的霉斑、
    一块 60px 的孔阴影，闭运算会把它们整个填进背景面里当"纸"，抬不掉。

    这里换一个判据：厚度。字、表格线、铅笔线都是细的（宽 2~4px），
    用 5×5 开运算（半幅 ≈ 原图 10px）一过就全没了；霉斑、孔影是成块的，
    开运算之后还在。再加两条：比目标纸色偏 8 级以上、又不是真墨
    （灰度 > 125，真黑字 20~110 扫不到），候选就只剩"纸面上多出来的脏块"。

    填充用羽化，边界不是硬切口；保护区（照片/印章）整块排除。
    """
    h, w = img.shape[:2]
    sw, sh = max(1, w // 2), max(1, h // 2)
    small = cv2.resize(img, (sw, sh), interpolation=cv2.INTER_AREA)
    gs = _gray(small)
    tgt = np.array(target_bgr, np.uint8)
    coldev = _color_mask(small, tol=dev, bgv=tgt.astype(np.int16))
    cand = coldev.view(np.uint8)
    if exclude is not None:
        ex = (
            cv2.resize(
                exclude.astype(np.uint8) * 255, (sw, sh), interpolation=cv2.INTER_NEAREST
            )
            > 0
        )
        cand[ex] = 0
    if not cand.any():
        return img, 0
    # 厚度判据：只留"成块"的，细笔画全被抹掉
    cand = cv2.morphologyEx(
        cand, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    )
    if not cand.any():
        return img, 0
    # 再一条"核心够不够黑"：标点、字的粗点、钢印残影跟霉斑一样是"成块的"，
    # 厚度判据分不开；但真墨的核心在 20~80，霉斑最深处也有 140 以上。
    # 逐块比"最深处"，不逐像素比 —— 块的边缘本来就是渐变的。
    n, lab, _st, _ = _cc(cand)
    if n > 1:
        # 逐块最深处：np.minimum.at 一次扫完，别写 for+布尔索引（那是 O(块数×全幅)，
        # 一页有几十个块时就慢了 1.5s）
        mins = np.full(n, 255.0, np.float32)
        # 只有 cand>0 的像素才有标号，其余全是 0 号；把这些零号像素也丢进 minimum.at
        # 是纯浪费（一页 190 万次），只取有标号的那几万个点，结果不变。
        on = cand.ravel() > 0
        np.minimum.at(mins, lab.ravel()[on], gs.ravel()[on].astype(np.float32))
        keep = mins >= gray_min
        keep[0] = False
        if not keep.any():
            return img, 0
        cand = keep[lab].astype(np.uint8)
    # 只在污块的外接框里合成：脏块一般占不到一页的 5%，没必要整幅做浮点混色
    _px, _py, _pw, _ph = cv2.boundingRect(cand)
    _px, _py = _px * 2, _py * 2
    _pw, _ph = min(w - _px, _pw * 2 + 8), min(h - _py, _ph * 2 + 8)
    if _pw <= 0 or _ph <= 0:
        return img, 0
    # 羽化在半幅做（尺度不变，像素少 4 倍），只把外接框那点放大回原尺寸
    alpha = cv2.GaussianBlur((cand * 255).astype(np.float32), (0, 0), 0.75) / 255.0
    sub_a = cv2.resize(
        alpha[_py // 2 : _py // 2 + _ph // 2 + 1, _px // 2 : _px // 2 + _pw // 2 + 1],
        (_pw, _ph),
        interpolation=cv2.INTER_LINEAR,
    )[:, :, None]
    if exclude is not None:
        sub_a = sub_a.copy()
        sub_a[exclude[_py : _py + _ph, _px : _px + _pw]] = 0.0
    sub_a = np.clip(sub_a, 0.0, 1.0)
    n_px = int((sub_a[:, :, 0] > 0.5).sum())
    if n_px == 0:
        return img, 0
    sub = img[_py : _py + _ph, _px : _px + _pw].astype(np.float32)
    sub = sub * (1.0 - sub_a) + tgt[None, None, :] * sub_a
    # 两头都是 0~255 的凸组合，结果必然仍在 [0,255]，不用再 clip 一遍整个外接框
    out = img.copy()
    out[_py : _py + _ph, _px : _px + _pw] = sub.astype(np.uint8)
    return out, n_px


def _snap_bg(img, target_bgr, exclude=None, dev_tol=8, max_area=400):
    """把背景上的小杂斑定成纸色（8.2.2a「背景应是整片一个颜色」）

    各步归一之后，背景上剩下的是一层浅淡的杂色：纸屑、扫描仪彩噪、JPEG 色斑。
    偏差只有 10~40 级，但铺满整页，成片看就是"背景很多杂色"。

    判据：离纸色 dev_tol 以上、又不是真墨（灰度 ≤110）的像素，连成面积 ≤max_area 的一块，
    就是杂斑，刷成纸色。三点考虑：
      · 真墨（字、标点、印章）灰度都在 110 以下，直接不进候选，所以句号、顿号不会被抹；
      · 字的抗锯齿环是"围着笔画的一圈"，面积远大于 max_area，也不会被当成杂斑；
      · 水渍、霉斑、装订孔痕迹是成片大块，面积超限，照样保留。
    """
    gray = _gray(img)
    dev = _color_mask(img, dev_tol)
    cand = (dev & (gray > 110)).view(np.uint8)
    if exclude is not None:
        cand = cand * (~exclude).view(np.uint8)
    if not cand.any():
        return img, 0
    n, lab, st, _ = _cc(cand)
    if n <= 1:
        return img, 0
    small = st[:, cv2.CC_STAT_AREA] <= max_area
    small[0] = False
    if not small.any():
        return img, 0
    lut = np.zeros(n, np.uint8)
    lut[small] = 1
    todo = lut[lab] > 0
    out = img.copy()
    _paint(out, target_bgr, todo)
    return out, int(todo.sum())


def _char_gray(bgr, exclude=None):
    """字符（前景）灰度均值：只统计明显暗于纸面的像素，纸面不计入

    必须排除照片/印章：照片整块是中间调、印章转灰度后也偏暗，混进来以后
    "字符灰度"反映的就不是字，而是一堆图像噪声。

    性能：92 分位改为 1/4 抽样（见 _estimate_bg），其余不变。
    """
    g8 = _gray(bgr)
    bg = _pct_u8(g8[::4, ::4], 92)
    g = g8.astype(np.float32)
    fg = g < bg * 0.72
    if exclude is not None:
        fg &= ~exclude
    if int(fg.sum()) < 50:
        return 255.0
    return float(g[fg].mean())


def _compress_char(img, target=125.0, exclude=None):
    """按 gamma 曲线压低字符灰度（8.2.2c）

    曲线锚点：0→0，背景 bg→bg 不变。所以纸面颜色不动，只有字被压黑。
    幂次由"前景当前均值 → 目标均值"反解，一次到位，不做迭代。

    性能：灰度化与纸色分位与上游同口径（1/4 抽样），其余不变。
    """
    g8 = _gray(img)
    bg = _pct_u8(g8[::4, ::4], 92)
    g = g8.astype(np.float32)
    fg = g < bg * 0.72
    if exclude is not None:
        fg &= ~exclude
    if bg <= 1 or int(fg.sum()) < 50:
        return img, 255.0
    m = float(g[fg].mean())
    if m <= target:
        return img, round(m, 1)
    gamma = float(np.log(target / bg) / np.log(max(m / bg, 1e-3)))
    gamma = float(np.clip(gamma, 1.0, 4.5))
    lut = np.clip(bg * (np.arange(256, dtype=np.float32) / bg) ** gamma, 0, 255).astype(
        np.uint8
    )
    out = cv2.LUT(img, lut)
    if exclude is not None:
        out[exclude] = img[exclude]
    g2 = _gray(out).astype(np.float32)
    back = g2 > (bg - 20)
    if exclude is not None:
        back &= ~exclude
    out[back] = img[back]
    return out, round(_char_gray(out, exclude), 1)


def _measure_blur_um(gray, dpi=SRC_DPI, exclude=None):
    """模糊度：文字边缘 10%→90% 过渡宽度的中位数，换算 μm（8.2.2d ≤200μm）

    300dpi 下 1px = 25400/300 ≈ 84.7μm，即 200μm ≈ 2.4px。

    性能：99 分位改在 1/4 抽样上求（它只用来筛候选点），Sobel 仍走全图。
    """
    g = gray
    gx = np.abs(cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3))
    thr = max(float(np.percentile(gx[::4, ::4], 99.0)), 1e-3)
    ys, xs = np.where(gx > thr)
    if len(xs) < 30:
        return 0.0
    step = max(1, len(xs) // 600)
    widths = []
    for y, x in zip(ys[::step], xs[::step]):
        if x < 6 or x > g.shape[1] - 7:
            continue
        prof = g[y, x - 6 : x + 7].astype(np.float32)
        lo, hi = float(prof.min()), float(prof.max())
        if hi - lo < 50:
            continue
        t10 = lo + 0.1 * (hi - lo)
        t90 = lo + 0.9 * (hi - lo)
        widths.append(
            abs(int(np.argmax(prof >= t90)) - int(np.argmax(prof >= t10))) + 1
        )
    if not widths:
        return 0.0
    return float(np.median(widths)) * 25400.0 / dpi


def _unsharp(img, amount=0.45, sigma=1.1):
    """USM 锐化：只在模糊度超标时补偿边缘陡度，不改变任何内容"""
    blur = cv2.GaussianBlur(img, (0, 0), sigma)
    return cv2.addWeighted(img, 1 + amount, blur, -amount, 0)


def convert_bytes(raw_bytes, cfg=None):
    """原始 JPEG 字节 → 优化图像 JPEG 字节

    尺寸与原始严格一致（10.2.4），返回 (out_bytes, width, height, meta)
    meta 带质检数值，供界面显示与成果验收核对。
    """
    c = dict(DEFAULT_CFG)
    if cfg:
        c.update(cfg)

    img = _to_bgr(_decode(raw_bytes))
    src_h, src_w = img.shape[:2]
    tgt_rgb = tuple(c["bg_rgb"])
    tgt_bgr = tuple(int(x) for x in tgt_rgb[::-1])  # RGB → BGR

    meta = {"skew": 0.0, "filled": False, "rotated": False, "sharpened": False}

    # 0) 照片 / 印章：§8.2.1 要求人工处理，自动流程一律不碰。
    #    先留一份原图，最后整块贴回去 —— 中间不管做了多少步，保护区都是原始像素。
    orig = img.copy()
    if c.get("protect", True):
        # seal_area（章的掩膜）不再单独区分：贴回规则已统一到「框内纸色跟流程走」，
        # 章的红色、照片灰阶自然由 paper_like 判据分开，不需要两套分支。
        protect, _seal_area, pinfo = _detect_protect(
            orig, h_hi=c.get("seal_h_hi", 30.0), h_lo=c.get("seal_h_lo", 330.0)
        )

        # ---- 人工框选保护区（8.2.1 的"应采用人工方式处理"）----
        # 自动检测只认高饱和红章和照片，黑章、钢印、暗红老章一律漏；
        # 让人手动画框兜住这些，比把算法做到极致更可靠。
        # 框在旋转前就画进掩膜，跟着图一起转，纠偏后位置仍然对得上。
        mrects = c.get("regions") or []
        if protect is not None and mrects:
            man = np.zeros((orig.shape[0], orig.shape[1]), np.uint8)
            for r in mrects:
                try:
                    x0, y0, x1, y1 = [float(v) for v in r[:4]]
                except (TypeError, ValueError):
                    continue
                W, H = orig.shape[1], orig.shape[0]
                a0 = max(0, min(W, int(round(x0 * W))))
                b0 = max(0, min(H, int(round(y0 * H))))
                a1 = max(0, min(W, int(round(x1 * W))))
                b1 = max(0, min(H, int(round(y1 * H))))
                if a1 > a0 and b1 > b0:
                    cv2.rectangle(man, (a0, b0), (a1, b1), 255, -1)
            if man.any():
                protect = protect | (man > 0)
                pinfo["manual_px"] = int((man > 0).sum())
                pinfo["protect_ratio"] = round(float(protect.mean()), 4)
    else:
        protect = np.zeros(orig.shape[:2], dtype=bool)
        pinfo = {"photo_px": 0, "seal_px": 0, "protect_ratio": 0.0}
    meta.update(pinfo)
    if protect.any():
        meta["protect"] = True

    # 1) 清 4×4 以下噪点（8.2.2b）—— 必须在原始坐标系里做。
    #    旋转/缩放都会用插值把 2px 的灰点扩散成 20~40px 的斑块，
    #    到那时再判断"4×4 以下"，永远判不中，噪点会全部漏网。
    if c["clean_specks"]:
        img = _clean_specks(img, c["speck_px"], tgt_bgr, protect)

    # 2) 纠偏（8.1.1）—— 必须在填边之前。
    #    原件常有 1~2° 的歪斜，此时黑边是斜的，"整行 60% 都暗"永远取不到，
    #    先转正，边带才重新变平，才能被识别。
    if c["deskew"]:
        angle = _detect_skew(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
        meta["skew"] = angle
        if abs(angle) >= c["deskew_min"]:
            m = cv2.getRotationMatrix2D((src_w / 2.0, src_h / 2.0), angle, 1.0)
            img = cv2.warpAffine(
                img,
                m,
                (src_w, src_h),
                flags=cv2.INTER_LINEAR,
                borderMode=cv2.BORDER_CONSTANT,
                borderValue=tgt_bgr,
            )
            # 原图和保护掩膜必须跟着转同样的角度、同样的插值，
            # 否则最后贴回去的位置就错开了，章会"印"到别的地方
            orig = cv2.warpAffine(
                orig,
                m,
                (src_w, src_h),
                flags=cv2.INTER_LINEAR,
                borderMode=cv2.BORDER_CONSTANT,
                borderValue=tgt_bgr,
            )
            protect = (
                cv2.warpAffine(
                    protect.astype(np.uint8),
                    m,
                    (src_w, src_h),
                    flags=cv2.INTER_NEAREST,
                    borderMode=cv2.BORDER_CONSTANT,
                    borderValue=0,
                )
                > 0
            )
            if protect.any():
                protect = (
                    cv2.dilate(protect.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
                )
            meta["rotated"] = True

    # 3) 边带刷色（8.1.2）：不裁切，画幅不变
    if c["fill_border"]:
        img, meta["filled"] = _fill_border(img, tgt_bgr, exclude=protect)

    # 4) 背景归一（8.2.2a）：按逐块纸色做逐像素增益，旧档案的明暗/发黄
    #    渐变才能一起压平；用一个全局 LUT 只能拉平"平均纸色"，花底照旧。
    bgmap = _local_paper(img, exclude=protect)
    img = _normalize_bg(img, tgt_bgr, c["bg_tol"], protect, bgmap=bgmap)
    # 4a) 平场：把水渍/霉斑/泛黄印迹从背景面上减掉（修图，不是换背景）
    if c.get("flat_field", True):
        img, ff = _flat_field(img, tgt_bgr, protect)
        meta["flat_field"] = ff

    if c.get("flatten_bg", True):
        img = _flatten_bg(img, protect)

    # 4a) 抹平整片污渍（修图，不是换背景）：水渍、霉斑、装订孔阴影、泛黄印迹
    if c.get("clean_stains", True):
        img, stains = _clean_stains(img, tgt_bgr, protect)
        meta["stains_cleaned"] = stains

    # 4b) 再扫一遍小点：纠偏的插值本身也会在笔画边缘振铃出新点，
    #     这时背景已统一，阈值最稳，判断最准。
    if c["clean_specks"]:
        img = _clean_specks(
            img, c["speck_px"], tgt_bgr, protect, color=False
        )

    # 5) 字符灰度压到 ≤125（8.2.2c）
    img, char_gray = _compress_char(img, c["char_gray"], protect)
    meta["char_gray"] = char_gray

    # 5b) gamma 会把背景纹理的暗部一起压下去，跨过阈值变成新的"点"
    #     （成品上比原件还多就荒唐了），压完再扫一遍
    if c["clean_specks"]:
        img = _clean_specks(img, c["speck_px"], tgt_bgr, protect)

    # 6) 模糊度 ≤200μm（8.2.2d）：超标才锐化，锐化后复测
    blur_um = _measure_blur_um(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), exclude=protect)
    if blur_um > c["blur_max_um"] and c["sharpen"]:
        img = _unsharp(img)
        blur_um = _measure_blur_um(
            cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), exclude=protect
        )
        meta["sharpened"] = True
    meta["blur_um"] = round(blur_um, 1)

    # 5d) 背景定色：远离墨迹的浅色区一律等于纸色（浮尘/彩噪/JPEG 色斑的最后一遍）
    img, snapped = _snap_bg(img, tgt_bgr, protect)
    meta["bg_snapped"] = snapped

    # 5c) 把照片/印章贴回原始像素，放在编码前最后一步：
    #     前面所有归一、去噪、压缩、锐化，对这些区域一律作废。
    #
    #     但"整块贴回"会留下一块块白方块——被保护的区域里，绝大部分像素其实就是纸：
    #     印章框里是纸，密行框里是纸，照片的白底也还是纸。纸是背景，必须跟流程一起归一，
    #     否则整页到处是白补丁，人工根本补不完。
    #     所以拆开：保护框内的"平铺纸色像素"跟流程走（变米黄），
    #     章的红、章压着的字、照片的灰阶主体，仍旧是原始像素。
    if protect.any():
        # 只在保护区的外接框里算：保护区一般不到 10%，没必要为它把整幅 800 万像素
        # 做两遍模糊再开方（按整幅算是 0.25s/页，这么算是 5~20ms）。
        _px, _py, _pw, _ph = cv2.boundingRect(protect.astype(np.uint8))
        sub_o = orig[_py : _py + _ph, _px : _px + _pw]
        bg_orig = bgmap[_py : _py + _ph, _px : _px + _pw].astype(np.int16)
        sub_m = protect[_py : _py + _ph, _px : _px + _pw]
        g = _gray(sub_o).astype(np.float32)
        g1 = cv2.blur(g, (5, 5))
        g2 = cv2.blur(g * g, (5, 5))
        flat = np.sqrt(np.maximum(g2 - g1 * g1, 0)) < 10.0  # 平铺（无纹理）才算纸
        # 纸色判据必须是"逐像素的局部纸色"，不能是全页一个纸色：真实页的纸是渐变的
        # （一边发黄、一边发白，还有比整页纸底更白的扫描条带），用全局纸色一比，
        # 框里大半纸像素被误判成"内容"，整块贴回原像素 —— 成品上就是一个个白/黄方块。
        white = sub_o.min(axis=2) >= 232
        near = np.abs(sub_o.astype(np.int16) - bg_orig).max(axis=2) <= 30
        paper_like = (near | white) & flat
        dst = img[_py : _py + _ph, _px : _px + _pw]
        dst[sub_m & ~paper_like] = sub_o[sub_m & ~paper_like]
        # 保护框内的纸像素本来就从未参与归一（前面每步都 exclude=protect），
        # 所以"跳过贴回"不等于"已归一"，得显式刷成整页纸色，否则那块还是原来的白。
        dst[sub_m & paper_like] = tgt_bgr
        img[_py : _py + _ph, _px : _px + _pw] = dst
        meta["protect_paper_fixed"] = int((sub_m & paper_like).sum())

    # 尺寸护栏：任何一步改了画幅都违规（10.2.4）
    if img.shape[0] != src_h or img.shape[1] != src_w:
        img = cv2.resize(img, (src_w, src_h), interpolation=cv2.INTER_NEAREST)
        logger.warning(
            "画幅被改动 %sx%s→%sx%s，已强制拉回",
            src_w,
            src_h,
            img.shape[1],
            img.shape[0],
        )

    # 7) 编码（9.1 不压缩 → 高 quality + 4:4:4 无色度下采样）
    q = int(c["quality"])
    params = [int(cv2.IMWRITE_JPEG_QUALITY), q]
    if q >= 95 and hasattr(cv2, "IMWRITE_JPEG_SAMPLING_FACTOR"):
        try:
            params += [
                int(cv2.IMWRITE_JPEG_SAMPLING_FACTOR),
                int(cv2.IMWRITE_JPEG_SAMPLING_FACTOR_444),
            ]
        except AttributeError:
            pass
    ok, buf = cv2.imencode(".jpg", img, params)
    if not ok:
        raise ValueError("JPEG 编码失败")

    out = buf.tobytes()

    # 质检复测必须在成品上做：JPEG 有损，编码前干净不代表编码后干净
    # 两个数分开记：specks_pre 是编码前（算法没清干净），specks 是编码后（JPEG 振铃）
    meta["specks_pre"] = count_specks(img, c["speck_px"], protect)
    chk = cv2.imdecode(np.frombuffer(out, np.uint8), cv2.IMREAD_COLOR)
    meta["specks"] = count_specks(chk, c["speck_px"], protect)
    meta["color_specks"] = count_color_specks(chk, c["speck_px"], protect)
    # 两个数打到日志里：界面上看不出时，从日志就能判断残点是算法没清干净
    # （specks_pre>0）还是 JPEG 压缩在细笔画边缘振铃（specks_pre=0、specks>0）
    logger.info(
        "优化图像 %dx%d: 4x4暗点 编码前=%d 编码后=%d 彩色杂斑=%d 字符灰度=%.1f 模糊=%.0fμm "
        "倾斜=%.2f° 保护=%.1f%%(照片%d 印章%d 人工%d) 刷边=%s",
        src_w,
        src_h,
        meta["specks_pre"],
        meta["specks"],
        meta["color_specks"],
        meta.get("char_gray", 0),
        meta.get("blur_um", 0),
        meta.get("skew", 0),
        meta.get("protect_ratio", 0) * 100,
        meta.get("photo_px", 0),
        meta.get("seal_px", 0),
        meta.get("manual_px", 0),
        meta.get("filled"),
    )
    meta["bg_bgr_final"] = [int(v) for v in _pct_rgb(chk, 92)]

    meta.update(
        {
            "src_w": src_w,
            "src_h": src_h,
            "bytes_in": len(raw_bytes),
            "bytes_out": len(out),
            "bg_rgb": list(tgt_rgb),
        }
    )
    return out, src_w, src_h, meta


# ==================== 文件级转换 ====================


def _encode_jpeg(img, q=98):
    """统一出口：quality>=95 时强制 4:4:4，避免色度二次抽样把米黄背景带去色偏"""
    params = [int(cv2.IMWRITE_JPEG_QUALITY), int(q)]
    if q >= 95 and hasattr(cv2, "IMWRITE_JPEG_SAMPLING_FACTOR"):
        try:
            params += [
                int(cv2.IMWRITE_JPEG_SAMPLING_FACTOR),
                int(cv2.IMWRITE_JPEG_SAMPLING_FACTOR_444),
            ]
        except AttributeError:
            pass
    ok, buf = cv2.imencode(".jpg", img, params)
    if not ok:
        raise ValueError("JPEG 编码失败")
    return buf.tobytes()


def apply_strokes(raw_bytes, strokes, color_rgb=None, quality=98):
    """人工修补：把笔画经过的地方刷成背景色

    8.2.1 要求照片、印章区域"应采用人工方式处理"，本函数就是那个"人工"的落地手段：
    机器先把整页优化好，剩下的白块、残边、压在纸上的污点由人在界面上一笔笔刷掉。

    只能刷背景色，不给任意取色 —— 一旦允许随手取色，就等于允许把人看不清的字涂成
    "看起来清楚"，那是改档案内容，违反 4.1.1 真实性。

    strokes: [{"pts": [[x, y], ...], "r": 半径}]，x/y 归一化到 0~1，r 相对图像宽度；
             归一化是为了前端不管缩放多少、后端不管原图多少像素，坐标都对得上。
    返回 (jpeg_bytes, 笔画数)，尺寸与原图完全一致（10.2.4）。
    """
    img = _to_bgr(_decode(raw_bytes))
    h, w = img.shape[:2]
    rgb = color_rgb or TARGET_BG_RGB
    color = (int(rgb[2]), int(rgb[1]), int(rgb[0]))  # cv2 是 BGR
    n = 0
    for st in strokes or []:
        pts = st.get("pts") or []
        if not pts:
            continue
        r = float(st.get("r") or 0.004)
        rad = max(2, int(round(r * w)))
        arr = np.array(
            [
                [int(round(float(p[0]) * w)), int(round(float(p[1]) * h))]
                for p in pts
                if len(p) >= 2
            ],
            np.int32,
        )
        if not len(arr):
            continue
        if len(arr) == 1:
            cv2.circle(
                img, (int(arr[0][0]), int(arr[0][1])), rad, color, -1, cv2.LINE_AA
            )
        else:
            cv2.polylines(img, [arr], False, color, rad * 2, cv2.LINE_AA)
            # 折线两端是平头，补两个圆盖住，否则接笔处会留缺口
            cv2.circle(
                img, (int(arr[0][0]), int(arr[0][1])), rad, color, -1, cv2.LINE_AA
            )
            cv2.circle(
                img, (int(arr[-1][0]), int(arr[-1][1])), rad, color, -1, cv2.LINE_AA
            )
        n += 1
    return _encode_jpeg(img, quality), n


def plain_size(enc_path):
    """从 FTS 文件头 4 字节读原始（明文）长度，无需解密

    GaoQingLength / Length 存的都是明文字节数，用加密文件大小会偏大 8~23 字节。
    """
    try:
        with open(enc_path, "rb") as f:
            head = f.read(4)
        if len(head) < 4:
            return 0
        return struct.unpack("<I", head)[0]
    except OSError:
        return 0


def convert_one_page(src_path, dst_path, cfg=None):
    """单页：解密读 → 优化 → 加密写

    返回 dict(size, w, h, md5, meta)
    """
    raw = decrypt_image_bytes(src_path)
    out, w, h, meta = convert_bytes(raw, cfg)
    os.makedirs(os.path.dirname(dst_path), exist_ok=True)
    with open(dst_path, "wb") as f:
        f.write(encrypt_image(out))
    # MD5 取明文 JPEG 的（与 ocr_writer 写 Pdfkey 的口径一致，不是加密后的字节）
    return {
        "size": len(out),
        "w": w,
        "h": h,
        "md5": hashlib.md5(out).hexdigest(),
        "meta": meta,
    }


def list_imgs(folder):
    """目录下所有 jpg（按文件名排序，与扫描流水号一致）"""
    if not os.path.isdir(folder):
        return []
    return sorted([f for f in os.listdir(folder) if f.lower().endswith(IMG_EXT)])


def convert_material(rsid, fl, archid, cfg=None, on_page=None, skip_exists=True):
    """整个材料转优化图像

    on_page(idx, total, filename, result) 用于前端进度回调
    返回 {total, done, skipped, failed, seconds, hd_map}
    """
    t0 = time.time()
    src_dir = build_image_dir("YS", rsid, fl, archid)
    dst_dir = build_image_dir("GQ", rsid, fl, archid)
    files = list_imgs(src_dir)
    if not files:
        return {
            "total": 0,
            "done": 0,
            "skipped": 0,
            "failed": 0,
            "seconds": 0,
            "msg": "该材料没有原始扫描件",
        }

    done = skipped = failed = 0
    errs = []
    hd_map = {}  # filename -> (size, md5)，供 sync_descript_hd 回写，省一次解密
    for i, fn in enumerate(files):
        src = os.path.join(src_dir, fn)
        dst = os.path.join(dst_dir, fn)
        try:
            if skip_exists and os.path.exists(dst) and os.path.getsize(dst) > 0:
                skipped += 1
                # 已存在的只回填长度，md5 置 None，免得把库里原有值冲成空
                hd_map[fn] = (plain_size(dst), None)
                if on_page:
                    on_page(i, len(files), fn, {"skipped": True})
                continue
            r = convert_one_page(src, dst, cfg)
            hd_map[fn] = (r["size"], r["md5"])
            done += 1
            if on_page:
                on_page(i, len(files), fn, r)
        except Exception as e:  # 单页失败不阻断整卷
            failed += 1
            errs.append(f"{fn}: {e}")
            logger.warning("优化转换失败 %s/%s/%s %s: %s", rsid, fl, archid, fn, e)

    return {
        "total": len(files),
        "done": done,
        "skipped": skipped,
        "failed": failed,
        "seconds": round(time.time() - t0, 1),
        "errors": errs[:20],
        "hd_map": hd_map,
    }


# ==================== 数据库回写 ====================


def sync_descript_hd(cursor, rsid, fl, archid, hd_map=None):
    """把高清件的长度与 MD5 写回 RS_DESCRIPT_{rsid}

    两个列各有含义，不能混：
      Pdfkey        ← 原图 JPEG 的 MD5（scan_edit.py：不刷新 MD5 客户端不重下）
      GAOQINGPDFKEY ← 优化图像 JPEG 的 MD5，语义与之对齐
      GaoQingLength ← 优化图像明文字节数

    定位必须带 Archid：同一人的不同材料都有 001.JPG，只按文件名会一次改错多行。
    hd_map 为空时从 GQ 目录解密重算（兜底，慢）。
    """
    cursor.execute("SELECT OBJECT_ID(?, 'U')", ("RS_DESCRIPT_%s" % rsid,))
    if not cursor.fetchone()[0]:
        return 0

    dst_dir = build_image_dir("GQ", rsid, fl, archid)
    if hd_map is None:
        hd_map = {}
        for fn in list_imgs(dst_dir):
            try:
                raw = decrypt_image_bytes(os.path.join(dst_dir, fn))
            except Exception:
                continue
            hd_map[fn] = (len(raw), hashlib.md5(raw).hexdigest())

    n = 0
    for fn, pair in hd_map.items():
        size, md5v = pair
        if md5v:
            cursor.execute(
                "UPDATE RS_DESCRIPT_%s SET GaoQingLength=?, GAOQINGPDFKEY=?, "
                "uptime=GETDATE() WHERE Archid=? AND Newfilename=?" % rsid,
                (size, md5v, archid, fn),
            )
        else:
            # 已存在的页没重算 md5，只补长度，不动原有 GAOQINGPDFKEY
            cursor.execute(
                "UPDATE RS_DESCRIPT_%s SET GaoQingLength=?, "
                "uptime=GETDATE() WHERE Archid=? AND Newfilename=?" % rsid,
                (size, archid, fn),
            )
        n += 1
    return n


def count_hd_pages(rsid):
    """数某人高清件总页数（FB 的口径：GQ 目录下的图片文件数）"""
    root = os.path.join(settings.SCAN_IMAGE_BASE_DIR, "GQ", str(rsid).zfill(8))
    n = 0
    if not os.path.isdir(root):
        return 0
    for _, _, fs in os.walk(root):
        n += sum(1 for f in fs if f.lower().endswith(IMG_EXT))
    return n


def refresh_fb(cursor, rsid):
    """只写 YW_INFO.FB 一列（谁动了谁写自己那列，不与其他两列合并）"""
    try:
        n = count_hd_pages(rsid)
        cursor.execute("UPDATE YW_INFO SET FB=? WHERE RSID=?", (n, rsid))
        return n
    except Exception as e:
        logger.warning("刷新 FB 失败 rsid=%s: %s", rsid, e)
        return None

