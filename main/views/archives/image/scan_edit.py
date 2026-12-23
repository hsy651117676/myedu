"""
档案扫描：网页修图（页面清单 / 取单页 / 存单页）
this: main/views/archives/image/scan_edit.py
html: templates/archives/image/image_editor.html
mssql: RS_ARCHINFO, RS_DESCRIPT_{rsid}
route: /archives/image/api/pages/, /archives/image/api/page-image/, /archives/image/api/save-page/
permission: @login_required + 手动 _rsid_in_perm
note: AES key 只留在服务端，浏览器拿到的是解密后的明文 JPEG/PNG，
      所以既不用把 key 发到前端，也不走 /das_images/ 那条无鉴权直出。
      保存沿用 upload-scan 的落盘范式：.tmp 中转 + os.replace 原子替换，
      并刷新 RS_DESCRIPT 的 Pdfkey(MD5)，否则客户端会认为本地那份还是最新的、不重下。
"""

import os
import re
import struct
import time
import hashlib
import logging

from Crypto.Cipher import AES

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.conf import settings

from main.cache import redis_cache as cache
from main.utils import _get_conn
from main.views.archives.image.scan_service import (
    build_image_dir,
    build_pdf_path,
    encrypt_image,
)
from main.views.archives.image.scan_upload import (
    _parse_rsid_or_403,
    _update_descript,
)

logger = logging.getLogger(__name__)

IMAGE_TYPES = ("YS", "GQ")
FN_RE = re.compile(r"^\d{3}\.(?:JPG|JPEG|PNG)$", re.IGNORECASE)


def _decrypt_payload(path):
    """
    读 FTS 格式文件并解出原图字节。
    和 scan_service.decrypt_image_bytes 是同一套算法（8 字节头 + AES-128-ECB），
    区别只有一点：这里不强制要求 JPEG。那边的函数遇到 PNG 会直接抛 ValueError，
    放在修图链路上会把 PNG 页判成"解密失败"，所以这里单独实现一份。
    """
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
    """
    统一解析 rsid / fl / archid / image_type，并做权限校验。
    返回 (rsid, fl, archid, image_type, err)；err 不为 None 时直接 return err。
    fl/archid 强制转 int，从根上杜绝 ../ 之类的路径穿越。
    """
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


# ==================== 1. 页面清单 ====================


@login_required
def api_pages(request):
    """列出这一卷的所有页（按文件名排序，文件名就是页码 001.JPG 起）"""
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


# ==================== 2. 取单页（服务端解密） ====================


@login_required
def api_page_image(request):
    """解密出一页，明文直接回给浏览器。前端 <img>/canvas 直接用。"""
    rsid, fl, archid, image_type, err = _resolve(request, request.GET)
    if err:
        return err

    filename = request.GET.get("filename", "")
    if not FN_RE.match(filename):
        return JsonResponse({"code": 400, "msg": "文件名不合法"})

    path = os.path.join(build_image_dir(image_type, rsid, fl, archid), filename)
    if not os.path.exists(path):
        return JsonResponse({"code": 404, "msg": "这一页不存在"})

    try:
        plain = _decrypt_payload(path)
    except Exception as e:
        logger.error(f"取图解密失败 {path}: {e}")
        return JsonResponse({"code": 500, "msg": "解密失败"})

    mime = "image/png" if plain[:4] == b"\x89PNG" else "image/jpeg"
    resp = HttpResponse(plain, content_type=mime)
    resp["Content-Length"] = str(len(plain))
    # 改完图要立刻看到新的，别让浏览器拿缓存糊弄人
    resp["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp["Pragma"] = "no-cache"
    return resp


# ==================== 3. 存单页（前端修好回传） ====================


@login_required
@csrf_exempt
def api_save_page(request):
    """
    接收前端修好的图，加密覆盖原文件，刷新 RS_DESCRIPT。
    只覆盖已存在的页，不允许凭空新建（新建走 upload-scan）。
    """
    if request.method != "POST":
        return JsonResponse({"code": 405, "msg": "仅支持POST"})

    rsid, fl, archid, image_type, err = _resolve(request, request.POST)
    if err:
        return err

    filename = request.POST.get("filename", "")
    if not FN_RE.match(filename):
        return JsonResponse({"code": 400, "msg": "文件名不合法"})

    uploaded = request.FILES.get("file")
    if not uploaded:
        return JsonResponse({"code": 400, "msg": "缺少文件"})

    plain = uploaded.read()
    if not plain:
        return JsonResponse({"code": 400, "msg": "空文件"})

    is_jpeg = plain[:3] == b"\xff\xd8\xff"
    is_png = plain[:8] == b"\x89PNG\r\n\x1a\n"
    if not (is_jpeg or is_png):
        return JsonResponse({"code": 400, "msg": "不是有效的 JPEG/PNG"})

    # ---------- 防盗门：材料真正的主人必须等于当前 rsid ----------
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
        logger.error(f"越权改图拦截: 人员{rsid} 试图改 人员{real_rsid} 的材料{archid}")
        return JsonResponse(
            {"code": 403, "msg": f"安全拦截：该材料属于其他人员({real_rsid})"}
        )

    image_dir = build_image_dir(image_type, rsid, fl, archid)
    save_path = os.path.join(image_dir, filename)
    if not os.path.exists(save_path):
        # 防止有人拿一个不存在的页码把文件凭空写进去
        return JsonResponse({"code": 404, "msg": "这一页不存在，不能凭空新建"})

    # ---------- 1. 先落盘：.tmp 中转 + 原子替换 ----------
    tmp_path = save_path + ".tmp"
    try:
        os.makedirs(image_dir, exist_ok=True)
        with open(tmp_path, "wb") as f:
            f.write(encrypt_image(plain))
        os.replace(tmp_path, save_path)
    except Exception as e:
        logger.error(f"改图落盘失败 {save_path}: {e}")
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        return JsonResponse({"code": 500, "msg": f"存储失败: {e}"})

    # ---------- 2. 再落库：Pdfkey 必须是新的 MD5 ----------
    md5 = hashlib.md5(plain).hexdigest()
    for attempt in range(3):
        try:
            _update_descript(rsid, archid, filename, len(plain), md5, fl)
            break
        except Exception as db_err:
            if attempt == 2:
                logger.error(
                    f"⚠ 严重警告: 图片已存盘，但 RS_DESCRIPT 更新失败! "
                    f"RSID={rsid} ARCHID={archid} 文件={filename} 错误={db_err}"
                )
            else:
                time.sleep(0.5)

    # ---------- 3. 缓存失效 ----------
    try:
        cache.delete(f"scan:pages:{rsid}:{archid}")
        cache.delete_pattern(f"ocr:archinfo:{rsid}:*")
        cache.delete_pattern("scan_stats:*")
    except Exception as ce:
        logger.warning(f"清理缓存失败: {ce}")

    # ---------- 4. 清掉这一卷的旧 PDF ----------
    # get_or_generate_pdf() 是「文件存在就直接返回」，图改了不删 PDF，
    # 「档案扫描查看」里翻到的永远是改之前的旧图。
    for hd in (False, True):
        try:
            pdf_path = build_pdf_path(rsid, archid, hd=hd)
            if os.path.exists(pdf_path):
                os.remove(pdf_path)
                logger.info(f"改图后删除旧PDF: {pdf_path}")
        except Exception as pe:
            logger.warning(f"删除旧PDF失败 archid={archid} hd={hd}: {pe}")

    return JsonResponse({"code": 0, "msg": "已保存", "md5": md5, "size": len(plain)})
