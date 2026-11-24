"""
档案扫描：解密 + PDF 合成服务
this: main/views/archives/image/scan_service.py
mssql: RS_DESCRIPT_{rsid}
route: （被 scan_viewer.py 调用）
note: pikepdf 直接嵌入 JPEG（不重编码），13张从 8s 降到 0.08s；图片 AES 解密；支持原始(YS)和高清(GQ)双轨
"""

import os
import io
import time
import struct
import logging
from PIL import Image
from Crypto.Cipher import AES
from django.conf import settings
import pikepdf
from pikepdf import Pdf, Name, Dictionary

logger = logging.getLogger(__name__)


# ==================== 常量 ====================

IMAGE_TYPES = settings.SCAN_IMAGE_TYPES
_AES_KEY = settings.SCAN_AES_KEY

# 页面尺寸（pt，和 ReportLab 的 A4/A5/A3/B5 保持一致）
PAGE_SIZE_PT = {
    "A4": (595.276, 841.890),
    "A5": (419.528, 595.276),
    "A3": (841.890, 1190.551),
    "B5": (498.898, 708.661),
}


# ==================== 图片解密 ====================


def decrypt_image(encrypted_path):
    """解密FTS加密的图片文件（返回 PIL Image，保留兼容旧调用）"""
    with open(encrypted_path, "rb") as f:
        data = f.read()

    if len(data) < 8:
        raise ValueError(f"文件太小: {encrypted_path}")

    original_size = struct.unpack("<I", data[:4])[0]
    enc = data[8:]
    encrypted_size = ((original_size + 15) // 16) * 16
    if len(enc) > encrypted_size:
        enc = enc[:encrypted_size]

    cipher = AES.new(_AES_KEY, AES.MODE_ECB)
    decrypted = cipher.decrypt(enc)
    plain = decrypted[:original_size]

    if plain[:2] != b"\xff\xd8" and plain[:4] != b"\x89PNG":
        raise ValueError(f"解密后不是有效图片: {encrypted_path}")

    return Image.open(io.BytesIO(plain))


def decrypt_image_bytes(encrypted_path):
    """解密FTS加密的图片文件，返回原始 JPEG 字节"""
    with open(encrypted_path, "rb") as f:
        data = f.read()

    if len(data) < 8:
        raise ValueError(f"文件太小: {encrypted_path}")

    original_size = struct.unpack("<I", data[:4])[0]
    enc = data[8:]
    encrypted_size = ((original_size + 15) // 16) * 16
    if len(enc) > encrypted_size:
        enc = enc[:encrypted_size]

    cipher = AES.new(_AES_KEY, AES.MODE_ECB)
    decrypted = cipher.decrypt(enc)
    plain = decrypted[:original_size]

    if plain[:2] != b"\xff\xd8":
        raise ValueError(f"解密后不是有效JPEG: {encrypted_path}")

    return plain


def encrypt_image(raw_data):
    """将原始图片数据加密为FTS格式"""
    original_size = len(raw_data)
    pad_size = (16 - (original_size % 16)) % 16
    padded = raw_data + b"\x00" * pad_size

    cipher = AES.new(_AES_KEY, AES.MODE_ECB)
    encrypted = cipher.encrypt(padded)

    header = struct.pack("<I", original_size) + b"\x00" * 4
    return header + encrypted


# ==================== 路径构建 ====================


def build_image_dir(image_type, rsid, fl, archid):
    """构建图片源目录路径（YS 或 GQ）"""
    rsid_padded = str(rsid).zfill(8)
    return os.path.join(
        settings.SCAN_IMAGE_BASE_DIR, image_type, rsid_padded, str(fl), str(archid)
    )


def build_pdf_path(rsid, archid, hd=False):
    """
    构建PDF完整路径：
    原始版：{SCAN_PDF_OUTPUT_DIR}/{rsid8}/PDF/{archid}.PDF
    高清版：{SCAN_PDF_OUTPUT_DIR}/{rsid8}/PDF_HD/{archid}.PDF
    """
    rsid_padded = str(rsid).zfill(8)
    sub_dir = "PDF_HD" if hd else "PDF"
    pdf_dir = os.path.join(settings.SCAN_PDF_OUTPUT_DIR, rsid_padded, sub_dir)
    return os.path.join(pdf_dir, f"{archid}.PDF")


# ==================== 页面尺寸 ====================


def get_pdf_page_size(size_name, vertical=True):
    """获取页面尺寸（pt）"""
    width, height = PAGE_SIZE_PT.get(size_name.upper(), PAGE_SIZE_PT["A4"])
    if not vertical:
        width, height = height, width
    return width, height


# ==================== 高清转换预留接口 ====================


def ensure_hd_images_exist(rsid, fl, archid):
    """
    【预留接口】检查高清文件是否存在，如果不存在则进行转换。
    目前仅返回状态，不执行任何图像处理。
    未来你可以在这里调用你的转换脚本：
    1. 读 YS 目录解密
    2. 图像增强（去黄、纠偏等）
    3. 加密存入 GQ 目录
    4. 更新数据库 RS_DESCRIPT_{rsid} 的 GaoQingLength 和 GAOQINGPDFKEY
    """
    hd_dir = build_image_dir("GQ", rsid, fl, archid)
    if os.path.exists(hd_dir):
        files = [f for f in os.listdir(hd_dir) if f.lower().endswith((".jpg", ".jpeg"))]
        if files:
            return True  # 高清件已存在

    # TODO: 未来在这里加入转换逻辑
    logger.warning(f"高清件缺失，需转换。rsid={rsid}, fl={fl}, archid={archid}")
    return False


# ==================== PDF生成（pikepdf 手动嵌入） ====================


def images_to_pdf(
    image_dir,
    output_pdf_path,
    page_size=None,
    vertical=None,
    margin_up=None,
    margin_down=None,
    margin_left=None,
    margin_right=None,
    dpi=None,
    jpeg_quality=None,
    fallback_dir=None,
):
    """
    将目录下所有解密后的图片合成为一个多页PDF
    用 pikepdf 手动嵌入 JPEG（Filter=DCTDecode），保留页面尺寸/缩放/居中控制
    """
    # ----- 参数默认值 -----
    if page_size is None:
        page_size = settings.SCAN_PDF_PAGE_SIZE
    if vertical is None:
        vertical = settings.SCAN_PDF_VERTICAL
    if margin_up is None:
        margin_up = settings.SCAN_PDF_MARGIN_UP
    if margin_down is None:
        margin_down = settings.SCAN_PDF_MARGIN_DOWN
    if margin_left is None:
        margin_left = settings.SCAN_PDF_MARGIN_LEFT
    if margin_right is None:
        margin_right = settings.SCAN_PDF_MARGIN_RIGHT
    if dpi is None:
        dpi = settings.SCAN_PDF_DPI
    if jpeg_quality is None:
        jpeg_quality = 95

    if not os.path.exists(image_dir):
        return False, f"图片目录不存在: {image_dir}"

    image_files = sorted(
        [f for f in os.listdir(image_dir) if f.lower().endswith((".jpg", ".jpeg"))]
    )
    if not image_files:
        return False, "目录下无图片文件"

    os.makedirs(os.path.dirname(output_pdf_path), exist_ok=True)

    t0 = time.time()

    # ----- 页面尺寸（pt） -----
    page_w, page_h = get_pdf_page_size(page_size, vertical)
    m_up = margin_up
    m_down = margin_down
    m_left = margin_left
    m_right = margin_right

    usable_w = page_w - m_left - m_right
    usable_h = page_h - m_up - m_down

    # ----- 解密 + 读尺寸 + 读色彩模式 -----
    images_data = []  # [(raw_bytes, mode, w_pt, h_pt, w_px, h_px)]
    for f in image_files:
        p = os.path.join(image_dir, f)
        # 智能降级：如果高清目录缺失这页，去原始目录找
        if not os.path.exists(p) and fallback_dir:
            fallback_p = os.path.join(fallback_dir, f)
            if os.path.exists(fallback_p):
                p = fallback_p
                logger.debug(f"高清缺失，降级读取原始件: {f}")

        if not os.path.exists(p):
            logger.warning(f"文件完全不存在，跳过: {f}")
            continue

        try:
            raw = decrypt_image_bytes(p)
            img = Image.open(io.BytesIO(raw))
            w_px, h_px = img.size
            mode = img.mode  # ★ 1) 记录真实色彩模式
            img.close()
            w_pt = w_px / dpi * 72
            h_pt = h_px / dpi * 72
            images_data.append((raw, mode, w_pt, h_pt, w_px, h_px))
        except Exception as e:
            logger.warning(f"解密失败: {p}, 错误: {e}")

    if not images_data:
        return False, "所有图片解密失败"

    # ----- 构建 PDF -----
    pdf = Pdf.new()

    for raw, mode, w_pt, h_pt, w_px, h_px in images_data:
        # ★ 2) 按实际通道数声明 ColorSpace；1 通道必须是 DeviceGray
        if mode == "L":
            color_space = Name.DeviceGray
        elif mode == "RGB":
            color_space = Name.DeviceRGB
        else:
            # CMYK / YCCK / P / 16bit 等少见模式：转 RGB 后重新编码，避免解码器差异
            try:
                img = Image.open(io.BytesIO(raw))
                img = img.convert("RGB")
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=jpeg_quality)
                raw = buf.getvalue()
                w_px, h_px = img.size
                img.close()
                logger.info(f"色彩模式 {mode} 已转 RGB 后嵌入")
            except Exception as e:
                logger.warning(f"色彩模式转换失败({mode})，跳过该页: {e}")
                continue
            color_space = Name.DeviceRGB

        # 1) Image XObject（直接嵌入 JPEG，不解码）
        img_stream = pikepdf.Stream(pdf, raw)
        img_stream.Type = Name.XObject
        img_stream.Subtype = Name.Image
        img_stream.Width = w_px
        img_stream.Height = h_px
        img_stream.ColorSpace = color_space
        img_stream.BitsPerComponent = 8
        img_stream.Filter = Name.DCTDecode  # ← 关键

        # 2) 缩放 + 居中
        scale = min(usable_w / w_pt, usable_h / h_pt)
        new_w = w_pt * scale
        new_h = h_pt * scale
        x = m_left + (usable_w - new_w) / 2
        y = m_down + (usable_h - new_h) / 2

        # 3) 创建页面
        page = pdf.add_blank_page(page_size=(page_w, page_h))

        # 4) 资源字典
        page.Resources = Dictionary(XObject=Dictionary(Im0=img_stream))

        # 5) 内容流：q ... cm /Im0 Do Q
        content = f"q {new_w:.4f} 0 0 {new_h:.4f} {x:.4f} {y:.4f} cm /Im0 Do Q"
        page.Contents = pdf.make_stream(content.encode("ascii"))

    pdf.save(output_pdf_path)

    logger.info(f"[pikepdf] 共{len(images_data)}张: {time.time() - t0:.3f}s")
    return True, output_pdf_path


# ==================== 上层接口（兼容双轨） ====================


def get_or_generate_pdf(
    image_type,
    rsid,
    fl,
    archid,
    page_size=None,
    vertical=None,
    margin_up=None,
    margin_down=None,
    margin_left=None,
    margin_right=None,
    force_regenerate=False,
    use_hd=False,  # 新增：是否使用高清版
):
    """获取或生成PDF文件（支持降级兜底）"""
    if page_size is None:
        page_size = settings.SCAN_PDF_PAGE_SIZE
    if vertical is None:
        vertical = settings.SCAN_PDF_VERTICAL

    # 如果请求高清，先检查/尝试转换
    if use_hd:
        ensure_hd_images_exist(rsid, fl, archid)

    pdf_path = build_pdf_path(rsid, archid, hd=use_hd)

    if os.path.exists(pdf_path) and not force_regenerate:
        return True, pdf_path

    if use_hd:
        # 高清模式：主读 GQ，降级读 YS
        image_dir = build_image_dir("GQ", rsid, fl, archid)
        fallback_dir = build_image_dir("YS", rsid, fl, archid)
        # 如果完全没有 GQ 目录，直接用 YS
        if not os.path.exists(image_dir):
            image_dir = fallback_dir
            fallback_dir = None
    else:
        # 原始模式：只读 YS
        image_dir = build_image_dir(image_type, rsid, fl, archid)
        fallback_dir = None

    if not os.path.exists(image_dir):
        return False, "未扫描或扫描未上传"

    return images_to_pdf(
        image_dir=image_dir,
        output_pdf_path=pdf_path,
        page_size=page_size,
        vertical=vertical,
        margin_up=margin_up,
        margin_down=margin_down,
        margin_left=margin_left,
        margin_right=margin_right,
        fallback_dir=fallback_dir,
    )


def check_scan_exists(image_type, rsid, fl, archid):
    """检查是否已扫描（不变）"""
    image_dir = build_image_dir(image_type, rsid, fl, archid)
    if not os.path.exists(image_dir):
        return False, 0
    image_files = [
        f
        for f in os.listdir(image_dir)
        if f.lower().endswith((".jpg", ".jpeg", ".png"))
    ]
    return len(image_files) > 0, len(image_files)
