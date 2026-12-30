"""
高清图像处理（页面 + API）
this: main/views/archives/image/hd_editor.py
html: templates/archives/image/hd_editor.html
mssql: RS_ARCHINFO / RS_DESCRIPT_{rsid} / YW_INFO
route: main/views/archives/image/urls.py
permission: login_required
note: 本模块只管高清图像（YS → GQ），不产出 PDF、不涉及 PDF 合成与移交。
      转换口径见 hd_convert.py；人工修补见 api_paint（只刷背景色、不改尺寸、
      不改内容，依据 8.2.1 + 10.2.4 + 4.1.1）。
"""

import os
import json
import hashlib
import struct
import logging

from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_GET, require_POST
from django.views.decorators.csrf import csrf_exempt

from main.utils import _get_conn
from main.views.archives.image.scan_service import (
    build_image_dir,
    decrypt_image_bytes,
    encrypt_image,
)
from main.views.archives.image.scan_upload import _parse_rsid_or_403
from main.views.archives.image import hd_convert as hc
from main.views.archives.image import hd_batch

logger = logging.getLogger(__name__)

IMAGE_TYPES = ("YS", "GQ")


def _psize(path):
    """读 FTS 文件头 4 字节取明文大小（与 RS_DESCRIPT.Length 同口径）

    自包含，不依赖 hd_convert.plain_size —— 两个文件版本不一致时会 AttributeError。
    """
    try:
        with open(path, "rb") as f:
            head = f.read(4)
        if len(head) == 4:
            return struct.unpack("<I", head)[0]
    except OSError:
        return 0
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _resolve(request, src):
    """解析 rsid / fl / archid / image_type 并校验权限

    自带实现，不 import scan_edit._resolve——生产上 scan_edit.py 的版本可能较旧，
    少一个函数就会让整个 hd 模块导入失败。fl/archid 强制转 int，杜绝路径穿越。
    """
    rsid, err = _parse_rsid_or_403(request, src.get("rsid", ""))
    if err:
        return None, None, None, None, err
    try:
        fl = int(src.get("fl", ""))
    except (TypeError, ValueError):
        return None, None, None, None, JsonResponse({"code": 400, "msg": "fl 格式错误"})
    try:
        archid = int(src.get("archid", ""))
    except (TypeError, ValueError):
        return (
            None,
            None,
            None,
            None,
            JsonResponse({"code": 400, "msg": "archid 格式错误"}),
        )
    itype = (src.get("image_type") or "YS").upper()
    if itype not in IMAGE_TYPES:
        return (
            None,
            None,
            None,
            None,
            JsonResponse({"code": 400, "msg": "不支持的图像类型: %s" % itype}),
        )
    return rsid, fl, archid, itype, None


def _src(request):
    """合并 GET/POST 参数（前端用 axios.post + params，参数在 query 上）"""
    d = {}
    d.update(request.GET.dict())
    d.update(request.POST.dict())
    return d


@login_required
def page(request):
    return render(request, "archives/image/hd_editor.html")


# ==================== 材料清单 ====================


@login_required
@require_GET
def api_materials(request):
    """某人的材料清单（本卷全转时前端循环用）"""
    rid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return err
    conn = _get_conn()
    try:
        c = conn.cursor()
        c.execute(
            "SELECT ARCHID, FL, XH, BZ, ISNULL(YS,0) FROM RS_ARCHINFO WHERE RSID=? ORDER BY FL, XH, ARCHID",
            (int(rid),),
        )
        rows = [
            {
                "archid": int(a),
                "fl": int(f or 0),
                "xh": xh,
                "name": bz or "",
                "ys": int(ys or 0),
            }
            for a, f, xh, bz, ys in c.fetchall()
        ]
        # 顺带取姓名：从菜单进来时 URL 上没有 name 参数，
        # 左上角就只能显示"…"；rsid 有了就能查出 XM。
        person = ""
        try:
            c.execute("SELECT XM FROM RS_INFO WHERE RSID = ?", (int(rid),))
            row = c.fetchone()
            person = (row[0] or "").strip() if row else ""
        except Exception:
            person = ""
        # 每个材料已转的页数：按 RS_DESCRIPT 里 GaoQingLength>0 数。
        # 与批量任务池同一个口径（那边也是"表里一行一页"），
        # 也比数目录强：材料一多就要 stat 上千个文件，还会把历史遗留文件算进来。
        hd_cnt = {}
        try:
            c.execute("SELECT OBJECT_ID(?, 'U')", ("RS_DESCRIPT_%s" % int(rid),))
            if c.fetchone()[0]:
                c.execute(
                    "SELECT Archid, COUNT(*) FROM RS_DESCRIPT_%s "
                    "WHERE ISNULL(GaoQingLength,0)>0 GROUP BY Archid" % int(rid)
                )
                hd_cnt = {int(a): int(n) for a, n in c.fetchall()}
        except Exception as e:
            logger.warning("读已转页数失败 rsid=%s: %s", rid, e)
            hd_cnt = {}
        c.close()
    finally:
        conn.close()
    for r in rows:
        if hd_cnt:
            r["hd"] = hd_cnt.get(r["archid"], 0)
        else:
            # 表还没建（老数据）：退回数目录，至少不显示成 0
            try:
                r["hd"] = len(
                    hc.list_imgs(build_image_dir("GQ", rid, r["fl"], r["archid"]))
                )
            except Exception:
                r["hd"] = 0
    return JsonResponse({"code": 0, "data": rows, "person": person})


# ==================== 页列表（原始 + 高清对照） ====================


@login_required
@require_GET
def api_pages(request):
    """这一卷的页明细：原始大小/尺寸 + 高清是否存在/大小/尺寸"""
    rsid, fl, archid, image_type, err = _resolve(request, request.GET)
    if err:
        return err

    ys_dir = build_image_dir("YS", rsid, fl, archid)
    gq_dir = build_image_dir("GQ", rsid, fl, archid)
    ys_files = hc.list_imgs(ys_dir)
    if not ys_files:
        return JsonResponse(
            {"code": 0, "data": [], "hz_count": len(hc.list_imgs(gq_dir))}
        )

    data = []
    for fn in ys_files:
        p = os.path.join(ys_dir, fn)
        # 明文大小（读 FTS 头 4 字节），与 RS_DESCRIPT.Length / GaoQingLength 同口径
        size = _psize(p)
        hp = os.path.join(gq_dir, fn)
        exists = os.path.exists(hp) and os.path.getsize(hp) > 0
        data.append(
            {
                "filename": fn,
                "size": size,
                "hd": exists,
                "hd_size": _psize(hp) if exists else 0,
            }
        )

    # 高清尺寸只在打开页面时算一次（每页要解密解码，全卷算会慢）
    return JsonResponse(
        {"code": 0, "data": data, "hz_count": len(hc.list_imgs(gq_dir))}
    )


@login_required
@require_GET
def api_img(request):
    """取单页图像流：tz=YS 原始 / GQ 高清"""
    rsid, fl, archid, image_type, err = _resolve(request, request.GET)
    if err:
        return err
    fn = os.path.basename(request.GET.get("filename", ""))
    if not fn.lower().endswith(hc.IMG_EXT):
        return JsonResponse({"code": 400, "msg": "文件名不合法"})

    path = os.path.join(build_image_dir(image_type, rsid, fl, archid), fn)
    if not os.path.isfile(path):
        return HttpResponse(status=404)
    try:
        raw = decrypt_image_bytes(path)
    except Exception as e:
        logger.warning("解密失败 %s: %s", path, e)
        return HttpResponse(status=500)
    return HttpResponse(raw, content_type="image/jpeg")


# ==================== 转换 ====================


@login_required
@csrf_exempt
@require_POST
def api_convert_one(request):
    """转单页"""
    src = _src(request)
    rsid, fl, archid, image_type, err = _resolve(request, src)
    if err:
        return err
    fn = os.path.basename(src.get("filename", ""))
    if not fn.lower().endswith(hc.IMG_EXT):
        return JsonResponse({"code": 400, "msg": "文件名不合法"})

    src = os.path.join(build_image_dir("YS", rsid, fl, archid), fn)
    dst = os.path.join(build_image_dir("GQ", rsid, fl, archid), fn)
    if not os.path.isfile(src):
        return JsonResponse({"code": 404, "msg": "原始件不存在"})

    try:
        r = hc.convert_one_page(src, dst, _cfg(request))
    except Exception as e:
        logger.exception("转高清失败 %s/%s/%s/%s", rsid, fl, archid, fn)
        return JsonResponse({"code": 500, "msg": "转换失败: %s" % e})

    # 回写 GaoQingLength + FB（各写各的列）
    conn = _get_conn()
    try:
        c = conn.cursor()
        # 旧版 hd_convert 不返回 md5，取不到就只写长度，不让这里炸
        hc.sync_descript_hd(c, rsid, fl, archid, {fn: (r.get("size", 0), r.get("md5"))})
        fb = hc.refresh_fb(c, rsid)
        conn.commit()
        c.close()
    except Exception as e:
        logger.warning("回写失败 rsid=%s: %s", rsid, e)
        fb = None
    finally:
        conn.close()

    return JsonResponse({"code": 0, "data": dict(filename=fn, **r), "fb": fb})


@login_required
@csrf_exempt
@require_POST
def api_convert_material(request):
    """转整个材料（同步执行，几百页约 1~3 分钟，前端加超时）"""
    rsid, fl, archid, image_type, err = _resolve(request, _src(request))
    if err:
        return err

    try:
        skip = str(_src(request).get("skip_exists", "1")).lower()
        r = hc.convert_material(
            rsid,
            fl,
            archid,
            _cfg(request),
            skip_exists=skip not in ("0", "false", "off"),
        )
    except Exception as e:
        logger.exception("整材料转高清失败 %s/%s/%s", rsid, fl, archid)
        return JsonResponse({"code": 500, "msg": "转换失败: %s" % e})

    hd_map = r.pop("hd_map", None)  # 内部回写用，不回给前端
    conn = _get_conn()
    try:
        c = conn.cursor()
        hc.sync_descript_hd(c, rsid, fl, archid, hd_map)
        fb = hc.refresh_fb(c, rsid)
        conn.commit()
        c.close()
    except Exception as e:
        logger.warning("回写失败 rsid=%s: %s", rsid, e)
        fb = None
    finally:
        conn.close()

    return JsonResponse({"code": 0, "data": r, "fb": fb})


@login_required
@csrf_exempt
@require_POST
def api_paint(request):
    """人工修补高清件：把笔画区域刷成背景色

    只改颜色不改尺寸（10.2.4），只许刷背景色不许改内容（4.1.1）。
    写完必须重算 MD5 并回写 GAOQINGPDFKEY（该列名是表里既有的历史命名，存的是本页图像的 MD5）。
    """
    body = {}
    try:
        body = json.loads((request.body or b"").decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"code": 400, "msg": "请求体不是合法 JSON"})
    if not isinstance(body, dict):
        return JsonResponse({"code": 400, "msg": "请求体格式错误"})

    src = dict(request.GET.dict())
    src.update({k: v for k, v in body.items() if k != "strokes"})
    rsid, fl, archid, image_type, err = _resolve(request, src)
    if err:
        return err

    fn = os.path.basename(str(body.get("filename") or ""))
    if not fn.lower().endswith(hc.IMG_EXT):
        return JsonResponse({"code": 400, "msg": "文件名不合法"})
    strokes = body.get("strokes")
    if not isinstance(strokes, list) or not strokes:
        return JsonResponse({"code": 400, "msg": "没有笔画"})
    if len(strokes) > 500:
        return JsonResponse({"code": 400, "msg": "笔画过多，请分批保存"})

    dst = os.path.join(build_image_dir("GQ", rsid, fl, archid), fn)
    if not os.path.isfile(dst):
        return JsonResponse({"code": 404, "msg": "高清件不存在，请先转换"})

    cfg = _cfg(request)
    try:
        raw = decrypt_image_bytes(dst)
        out, n = hc.apply_strokes(
            raw, strokes, cfg.get("bg_rgb"), cfg.get("quality", 98)
        )
        with open(dst, "wb") as f:
            f.write(encrypt_image(out))
    except Exception as e:
        logger.exception("修补失败 %s/%s/%s/%s", rsid, fl, archid, fn)
        return JsonResponse({"code": 500, "msg": "修补失败: %s" % e})

    md5 = hashlib.md5(out).hexdigest()
    conn = _get_conn()
    try:
        c = conn.cursor()
        hc.sync_descript_hd(c, rsid, fl, archid, {fn: (len(out), md5)})
        conn.commit()
        c.close()
    except Exception as e:
        logger.warning("修补回写失败 rsid=%s: %s", rsid, e)
    finally:
        conn.close()

    return JsonResponse(
        {
            "code": 0,
            "data": {
                "filename": fn,
                "size": len(out),
                "md5": md5,
                "strokes": n,
            },
        }
    )


def _cfg(request):
    """从请求里取转换参数（GB/T 33870-2017 优化图像口径）

    这里的键必须和 hd_convert.DEFAULT_CFG 完全一致：少一个键，转换就用默认值，
    界面上调了也不生效；多一个旧键（scale/trim_margin_mm）不会报错，但会误导人。
    """
    g = request.POST or request.GET
    out = {}
    for k in (
        "bg_tol",
        "char_gray",
        "blur_max_um",
        "speck_px",
        "deskew_min",
        "quality",
        "seal_h_hi",
        "seal_h_lo",
    ):
        v = g.get(k)
        if v not in (None, ""):
            try:
                out[k] = float(v)
            except ValueError:
                pass
    for k in ("clean_specks", "deskew", "fill_border", "sharpen", "protect"):
        v = g.get(k)
        if v is not None and v != "":
            out[k] = str(v).lower() in ("1", "true", "on", "yes")
    # 人工框选保护区：前端序列化成 "x0,y0,x1,y1|x0,y0,x1,y1"（相对坐标，0~1）
    # 用管道拼串而不是 JSON 数组，是为了能塞进 query string，axios 的 params 不认数组
    v = g.get("regions")
    if v:
        rects = []
        for seg in str(v).split("|")[:50]:
            parts = [x for x in seg.split(",") if x.strip() != ""]
            if len(parts) != 4:
                continue
            try:
                rects.append([min(1.0, max(0.0, float(x))) for x in parts])
            except ValueError:
                continue
        if rects:
            out["regions"] = rects

    # 背景色按国标 (254,246,197) 固定，仅在纸张本身严重偏色时允许微调
    v = g.get("bg_rgb")
    if v:
        parts = [x for x in str(v).replace("，", ",").split(",") if x.strip()]
        if len(parts) == 3:
            try:
                out["bg_rgb"] = tuple(max(0, min(255, int(float(x)))) for x in parts)
            except ValueError:
                pass
    return out


# ==================== 整卷批量：后台跑 + 弹窗进度 ====================
# 之前是前端逐材料 POST convert-material，一个材料要等几分钟，整卷几百页就得
# 十几分钟、还得靠 1800000 毫秒的超时硬扛。改成：这里只排一个后台 job 立刻返回，
# 真正干活在 hd_batch 的线程里，前端 2 秒轮询一次进度、用弹窗进度条表示。


@login_required
@csrf_exempt
@require_POST
def api_convert_volume(request):
    """发起整卷转高清：立刻返回 job_id，进度去 api_batch_progress 查"""
    src = _src(request)
    rid, err = _parse_rsid_or_403(request, src.get("rsid", ""))
    if err:
        return err
    replace = str(src.get("skip_exists", "1")).lower() in ("0", "false", "off")
    try:
        jobs = int(src.get("jobs") or 0)
    except (TypeError, ValueError):
        jobs = 0
    try:
        job_id, reused = hd_batch.start_volume(
            int(rid),
            _cfg(request),
            replace=replace,
            jobs=jobs,
            op_user=getattr(request.user, "username", "") or "",
        )
    except Exception as e:
        logger.exception("发起整卷转高清失败 rsid=%s", rid)
        return JsonResponse({"code": 500, "msg": "发起失败: %s" % e})
    return JsonResponse({"code": 0, "data": {"job_id": job_id, "reused": reused}})


@login_required
@require_GET
def api_batch_progress(request):
    """查进度：带 job_id 就查那条；只带 rsid 就找这卷正在跑的那条"""
    job_id = (request.GET.get("job_id") or "").strip()
    rid = (request.GET.get("rsid") or "").strip()
    data = hd_batch.job_progress(job_id) if job_id else hd_batch.active_job(rid)
    if not data:
        return JsonResponse({"code": 0, "data": None})
    # 权限按 job 自己的 rsid 校验：别让人随便报个 job_id 就看别人卷的进度
    _, err = _parse_rsid_or_403(request, str(data.get("rsid") or ""))
    if err:
        return err
    return JsonResponse({"code": 0, "data": data})


@login_required
@csrf_exempt
@require_POST
def api_batch_cancel(request):
    """取消：只立标记，worker 跑完手上这一批（≤jobs 页）就停，已转的照常回写"""
    job_id = (_src(request).get("job_id") or "").strip()
    if not job_id:
        return JsonResponse({"code": 400, "msg": "缺少 job_id"})
    ok = hd_batch.cancel_job(job_id)
    return JsonResponse(
        {"code": 0 if ok else 400, "msg": "" if ok else "任务已结束或已不在运行"}
    )
