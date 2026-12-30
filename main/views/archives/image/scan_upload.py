"""
档案扫描：上传 / 删除 / 改页数 / 清理孤立记录
this: main/views/archives/image/scan_upload.py
mssql: RS_ARCHINFO, RS_DESCRIPT_{rsid}
route: /archives/image/api/upload-scan/, /archives/image/api/delete-scan/, /archives/image/api/update-page-count/, /archives/image/clean-orphans/
permission: @login_required + 手动 _is_admin / _rsid_in_perm
note: 加固版 - 先写磁盘，再写数据库，带并发保护、重试机制、跨人员越权校验、缓存自动失效
"""

import logging
import os
import random
import re
import time
from datetime import datetime
import json
import struct
import hashlib
from Crypto.Cipher import AES

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.conf import settings
from main.cache import redis_cache as cache

from main.utils import _get_conn
from main.utils.decorators import _is_admin, _rsid_in_perm
from main.views.archives.image.scan_service import (
    build_image_dir,
    encrypt_image,
)

logger = logging.getLogger(__name__)


def _parse_rsid_or_403(request, raw_rsid):
    """
    把 rsid 解析成 int，并校验权限。
    返回 (rsid_int, error_response)：
      - 成功: (int, None)
      - 失败: (None, JsonResponse)
    """
    try:
        rsid = int(raw_rsid)
    except (ValueError, TypeError):
        return None, JsonResponse({"code": 400, "msg": "rsid 格式错误"})

    if not _is_admin(request):
        archive_user = request.session.get("archive_user", {})
        if not _rsid_in_perm(rsid, archive_user):
            return None, JsonResponse({"code": 403, "msg": "无权限"})

    return rsid, None


@login_required
@csrf_exempt
def upload_scan_api(request):
    """档案扫描件上传（加固版：先写磁盘，再写数据库，含防盗门，含缓存失效）"""
    if request.method != "POST":
        return JsonResponse({"code": 405, "msg": "仅支持POST"})

    image_type = request.POST.get("image_type", "YS")
    fl = request.POST.get("fl", "")
    archid = request.POST.get("archid", "")
    filename = request.POST.get("filename", "")
    pdfkey = request.POST.get("pdfkey", "")

    # rsid 解析 + 权限校验
    rsid, err = _parse_rsid_or_403(request, request.POST.get("rsid", ""))
    if err:
        return err

    if not all([fl, archid, filename]):
        return JsonResponse({"code": 400, "msg": "参数不完整"})

    uploaded_file = request.FILES.get("file")
    if not uploaded_file:
        return JsonResponse({"code": 400, "msg": "缺少文件"})

    try:
        raw_data = uploaded_file.read()

        # ========== 解密 ==========
        aes_key = settings.SCAN_AES_KEY
        original_size = struct.unpack("<I", raw_data[:4])[0]
        enc = raw_data[8:]
        encrypted_size = ((original_size + 15) // 16) * 16
        enc = enc[:encrypted_size]

        cipher = AES.new(aes_key, AES.MODE_ECB)
        decrypted = cipher.decrypt(enc)
        plain = decrypted[:original_size]

        if plain[:2] != b"\xff\xd8" and plain[:4] != b"\x89PNG":
            return JsonResponse({"code": 400, "msg": "解密后不是有效图片"})

        # ========== MD5验证 ==========
        decrypted_md5 = hashlib.md5(plain).hexdigest()
        if pdfkey and decrypted_md5 != pdfkey:
            return JsonResponse(
                {"code": 400, "msg": f"MD5不匹配: 期望{pdfkey}, 实际{decrypted_md5}"}
            )

        # ========== 文件名验证 ==========
        if not re.match(r"^\d{3}\.JPG$", filename, re.IGNORECASE):
            return JsonResponse(
                {"code": 400, "msg": "文件名格式错误，必须为001.JPG格式"}
            )

        sxh = int(filename[:3])

        # ========== 材料存在性 + 页数验证（含跨人员防盗门） ==========
        conn = _get_conn()
        cursor = conn.cursor()

        # ★ 1. 查出这个材料的页数，以及它真正的归属人(RSID)
        cursor.execute("SELECT YS, RSID FROM RS_ARCHINFO WHERE ARCHID=?", (archid,))
        row = cursor.fetchone()
        if not row:
            cursor.close()
            conn.close()
            return JsonResponse({"code": 400, "msg": "材料不存在"})

        max_pages = row[0] or 0
        real_rsid = row[1]

        # ★ 2. 终极拦截：如果材料真正的主人，和正在上传的RSID不一致，直接打回！
        if real_rsid is not None and int(real_rsid) != int(rsid):
            cursor.close()
            conn.close()
            logger.error(
                f"越权上传拦截: 试图把人员{real_rsid}的材料{archid}传给人员{rsid}"
            )
            return JsonResponse(
                {
                    "code": 403,
                    "msg": f"安全拦截：该材料属于其他人员({real_rsid})，禁止跨人员上传！",
                }
            )

        if max_pages == 0:
            cursor.close()
            conn.close()
            return JsonResponse({"code": 400, "msg": "目录页数为0，无法上传"})

        if sxh > max_pages:
            cursor.close()
            conn.close()
            return JsonResponse(
                {
                    "code": 400,
                    "msg": f"超出目录页数限制: 目录{max_pages}页, 当前第{sxh}页",
                }
            )

        table_name = f"RS_DESCRIPT_{rsid}"
        cursor.execute(
            f"SELECT COUNT(*) FROM {table_name} WHERE Archid=? AND Newfilename=?",
            (archid, filename),
        )
        row = cursor.fetchone()
        existing = row[0] if row else 0

        if existing == 0:
            cursor.execute(
                f"SELECT COUNT(DISTINCT Newfilename) FROM {table_name} WHERE Archid=?",
                (archid,),
            )
            row = cursor.fetchone()
            uploaded_count = row[0] if row else 0
            if uploaded_count >= max_pages:
                cursor.close()
                conn.close()
                return JsonResponse(
                    {
                        "code": 400,
                        "msg": f"超出目录页数限制: 目录{max_pages}页, 已上传{uploaded_count}页",
                    }
                )

        cursor.close()
        conn.close()

        # ========== 1. 先写磁盘（保证物理文件绝对存在） ==========
        try:
            encrypted_data = encrypt_image(plain)
            image_dir = build_image_dir(image_type, rsid, fl, archid)
            os.makedirs(image_dir, exist_ok=True)
            save_path = os.path.join(image_dir, filename)

            # 用 .tmp 中转，防止客户端或PDF生成时读到写了一半的残缺文件
            tmp_path = save_path + ".tmp"
            with open(tmp_path, "wb") as f:
                f.write(encrypted_data)
            # 原子替换，瞬间完成，Linux 层面保证文件完整
            os.replace(tmp_path, save_path)
        except Exception as disk_err:
            logger.error(f"写磁盘失败: {disk_err}")
            return JsonResponse(
                {"code": 500, "msg": f"服务器存储失败: {str(disk_err)}"}
            )

        # ========== 2. 再写数据库（带重试机制） ==========
        max_retries = 3
        for attempt in range(max_retries):
            try:
                _update_descript(rsid, archid, filename, len(plain), pdfkey, fl)
                break  # 成功则跳出循环
            except Exception as db_err:
                if attempt == max_retries - 1:
                    # 数据库彻底失败，但图片已经在磁盘上了。
                    # 记录严重错误日志，但不报错给客户端（因为图已经存了，后续可通过脚本补库）
                    logger.error(
                        f"⚠ 严重警告: 磁盘已存图，但数据库写入失败! RSID={rsid}, ARCHID={archid}, 文件名={filename}, 错误={db_err}"
                    )
                else:
                    time.sleep(0.5)  # 等半秒再试

        # ★★★ 3. 缓存失效联动（谁污染，谁治理） ★★★
        try:
            cache.delete(f"scan:pages:{rsid}:{archid}")
            cache.delete_pattern(f"ocr:archinfo:{rsid}:*")
            # 清理全局扫描统计缓存（保障网页端统计立即更新）
            cache.delete_pattern("scan_stats:*")
        except Exception as ce:
            logger.warning(f"清理缓存失败: {ce}")

        return JsonResponse({"code": 0, "msg": "上传成功"})
    except Exception as e:
        logger.error(f"上传扫描件失败: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})


def _is_deadlock(exc):
    """SQL Server 死锁（1205）——可以安全重试的那类错误"""
    text = str(exc).lower()
    return "1205" in text or "deadlock" in text


def _zb_write(rsid, count, attempts=4):
    """单独一条短事务写 YW_INFO.ZB；1205 退避重试，失败只 warn（下次会计重算）"""
    rid = int(rsid)
    for i in range(attempts):
        conn = None
        try:
            conn = _get_conn()
            cursor = conn.cursor()
            cursor.execute("SET LOCK_TIMEOUT 5000")
            # 统计列优先级放最低：真撞上了先牺牲我，别把上传/入库拖下水
            cursor.execute("SET DEADLOCK_PRIORITY LOW")
            cursor.execute("UPDATE YW_INFO SET ZB=? WHERE RSID=?", (int(count), rid))
            n = cursor.rowcount
            conn.commit()
            cursor.close()
            return n
        except Exception as e:
            if conn:
                try:
                    conn.rollback()
                except Exception:
                    pass
            if _is_deadlock(e) and i < attempts - 1:
                time.sleep(0.15 * (2**i) + random.uniform(0, 0.05))
                continue
            logger.warning(f"同步原始已扫页数失败（可自愈） rsid={rid}: {e}")
            return 0
        finally:
            if conn:
                conn.close()
    return 0


def _refresh_zb(cursor, rsid, conn=None):
    """
    按扫描记录重算原始已扫页数，只写 YW_INFO.ZB 这一列。

    只碰 ZB，不碰 IsDigital / FB —— 三个字段各自更新，互不覆盖。
    用 COUNT 重算而不是 +1/-1：上传覆盖、删页、清理孤立记录都能自愈。

    ★ 防死锁的关键：COUNT 在调用方连接上读（能看到自己未提交的增删），
      读完立刻 commit 把 RS_DESCRIPT 上的锁放掉，再单开一条事务写 YW_INFO。
      以前是「持 RS_DESCRIPT 行锁 → 再要 YW_INFO 行锁」，
      与「持 YW_INFO → 再读 RS_DESCRIPT」的会话正好对着抢，1205 就是这么来的。
    """
    rid = int(rsid)
    table = f"RS_DESCRIPT_{rid}"
    try:
        cursor.execute("SELECT OBJECT_ID(?, 'U')", (table,))
        row = cursor.fetchone()
        if row and row[0]:
            cursor.execute(f"SELECT COUNT(*) FROM {table} WHERE Archid IS NOT NULL")
            cnt = int(cursor.fetchone()[0] or 0)
        else:
            cnt = 0
    except Exception as e:
        logger.warning(f"统计已扫页数失败 rsid={rid}: {e}")
        return 0

    owner = conn if conn is not None else getattr(cursor, "connection", None)
    if owner is not None:
        try:
            owner.commit()
        except Exception:
            pass
    return _zb_write(rid, cnt)


def _update_descript(rsid, archid, filename, length, pdfkey, fl):
    """更新RS_DESCRIPT表（并发安全版）"""
    table_name = f"RS_DESCRIPT_{rsid}"
    uptime = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # 直接从文件名截取页码，避免 SELECT MAX(Sxh) 并发死锁
    try:
        sxh = int(filename[:3])
    except:
        sxh = 1

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()

        cursor.execute(
            f"SELECT COUNT(*) FROM {table_name} WHERE Archid=? AND Newfilename=?",
            (archid, filename),
        )
        row = cursor.fetchone()

        if row and row[0] > 0:
            # 存在则更新
            cursor.execute(
                f"UPDATE {table_name} SET Length=?, Pdfkey=?, uptime=? WHERE Archid=? AND Newfilename=?",
                (length, pdfkey, uptime, archid, filename),
            )
        else:
            # 不存在则插入
            rsid_padded = str(rsid).zfill(8)
            path = f"{rsid_padded}\\{fl}\\{archid}\\"
            cursor.execute(
                f"INSERT INTO {table_name} (Archid, Sxh, Oldfilename, Newfilename, Length, Pdfkey, Path, uptime) VALUES (?,?,?,?,?,?,?,?)",
                (archid, sxh, filename, filename, length, pdfkey, path, uptime),
            )
        _refresh_zb(cursor, rsid, conn)
        conn.commit()
        cursor.close()
    except Exception as e:
        # 捕获并发主键冲突（多个线程同时传同一张图，另一个线程已经插入了）
        if (
            "PRIMARY KEY" in str(e)
            or "Violation of PRIMARY KEY" in str(e)
            or "2627" in str(e)
        ):
            logger.info(f"并发冲突已忽略：{rsid} - {archid} - {filename}")
            if conn:
                conn.rollback()
        elif _is_deadlock(e):
            # 1205 属于可重试错误，交给外层 3 次重试，不要打 error 刷屏
            logger.warning(
                f"更新RS_DESCRIPT 撞死锁，稍后重试 rsid={rsid} archid={archid}: {e}"
            )
            if conn:
                conn.rollback()
            raise
        else:
            logger.error(f"更新RS_DESCRIPT失败: {e}")
            if conn:
                conn.rollback()
            raise
    finally:
        if conn:
            conn.close()


@login_required
def clean_orphans_api(request):
    """隔离孤立扫描记录（原“清理”）

    ★ 语义已变：不再直接 DELETE 了事。以前只删库、不动盘，图会留在
      YS/GQ 里变成没有任何记录指向的“隐形孤儿”，再也发现不了。
      现在走 orphan_service：搬进 ORPHAN/{ys|gq}/{ID} → 登记 IMAGE_ORPHAN_SCAN
      → 再删 RS_DESCRIPT 原记录 → 重算 ZB + 清缓存。
      真正销毁由管理员在 /archivesSystem/orphan-clean/ 核实后决定。
      C# 客户端调的还是这个 URL，行为对客户端保持“已清理”的语义。
    """
    rsid, err = _parse_rsid_or_403(request, request.GET.get("rsid", ""))
    if err:
        return err

    # 延迟导入：orphan_service 反过来要用本模块的 _refresh_zb，避免循环导入
    from main.views.archives.image import orphan_service as svc

    user = request.session.get("archive_user", {}).get("xm") or getattr(
        request.user, "username", ""
    )
    try:
        picked, pages, failed = svc.isolate_person(rsid, user or "")
    except Exception as e:
        logger.exception("隔离孤立扫描件失败 rsid=%s", rsid)
        return JsonResponse({"code": 500, "msg": str(e)})

    if failed:
        logger.warning("孤立件隔离部分失败 rsid=%s: %s", rsid, failed[:3])
        return JsonResponse(
            {
                "code": 0,
                "msg": "已隔离 %d 件，%d 件失败（已登记，可重跑）：%s"
                % (picked, len(failed), failed[0].get("error")),
            }
        )
    return JsonResponse(
        {"code": 0, "msg": "已隔离 %d 件 / %d 页孤立扫描件" % (picked, pages)}
    )


@login_required
@csrf_exempt
def delete_scan_api(request):
    """删除单个扫描文件（磁盘+数据库）"""
    if request.method != "POST":
        return JsonResponse({"code": 405})

    data = json.loads(request.body)

    rsid, err = _parse_rsid_or_403(request, data.get("rsid", ""))
    if err:
        return err

    archid = data.get("archid", "")
    filename = data.get("filename", "")

    if not all([archid, filename]):
        return JsonResponse({"code": 400})

    # 文件名校验（防路径穿越）
    if not re.match(r"^\d{3}\.JPG$", filename, re.IGNORECASE):
        return JsonResponse({"code": 400, "msg": "文件名格式错误"})

    try:
        table_name = f"RS_DESCRIPT_{rsid}"
        conn = _get_conn()
        cursor = conn.cursor()

        # ========== 删磁盘文件：用 build_image_dir 重拼 Linux 路径 ==========
        cursor.execute("SELECT FL FROM RS_ARCHINFO WHERE ARCHID=?", (archid,))
        row = cursor.fetchone()
        if row and row[0] is not None:
            fl = row[0]
            image_dir = build_image_dir("YS", rsid, fl, archid)
            full_path = os.path.join(image_dir, filename)
            if os.path.exists(full_path):
                os.remove(full_path)
            # 高清件也尝试删（如果存在）
            hd_dir = build_image_dir("GQ", rsid, fl, archid)
            hd_path = os.path.join(hd_dir, filename)
            if os.path.exists(hd_path):
                os.remove(hd_path)

        # ========== 删 DB 记录 ==========
        cursor.execute(
            f"DELETE FROM {table_name} WHERE Archid=? AND Newfilename=?",
            (archid, filename),
        )
        _refresh_zb(cursor, rsid, conn)
        conn.commit()
        cursor.close()
        conn.close()

        # ★ 删除文件后，让缓存失效
        try:
            cache.delete(f"scan:pages:{rsid}:{archid}")
            cache.delete_pattern(f"ocr:archinfo:{rsid}:*")
            cache.delete_pattern("scan_stats:*")
        except Exception as ce:
            logger.warning(f"清理缓存失败: {ce}")

        return JsonResponse({"code": 0, "msg": "已删除"})
    except Exception as e:
        return JsonResponse({"code": 500, "msg": str(e)})


@login_required
@csrf_exempt
def update_page_count_api(request):
    """修改材料目录的页数"""
    if request.method != "POST":
        return JsonResponse({"code": 405, "msg": "仅支持POST"})

    try:
        data = json.loads(request.body)

        rsid, err = _parse_rsid_or_403(request, data.get("rsid", ""))
        if err:
            return err

        archid = data.get("archid", "")
        ys = data.get("ys", "")

        if not all([archid, ys]):
            return JsonResponse({"code": 400, "msg": "参数不完整"})

        try:
            new_ys = int(ys)
            if new_ys <= 0:
                return JsonResponse({"code": 400, "msg": "页数必须大于0"})
        except (ValueError, TypeError):
            return JsonResponse({"code": 400, "msg": "页数格式错误"})

        conn = _get_conn()
        cursor = conn.cursor()

        cursor.execute("SELECT CLTM, YS FROM RS_ARCHINFO WHERE ARCHID=?", (archid,))
        row = cursor.fetchone()
        if not row:
            cursor.close()
            conn.close()
            return JsonResponse({"code": 400, "msg": "材料不存在"})

        old_ys = row[1] or 0
        cltm = row[0]

        table_name = f"RS_DESCRIPT_{rsid}"
        cursor.execute(
            f"SELECT COUNT(DISTINCT Newfilename) FROM {table_name} WHERE Archid=?",
            (archid,),
        )
        uploaded = cursor.fetchone()[0]

        if new_ys < uploaded:
            cursor.close()
            conn.close()
            return JsonResponse(
                {
                    "code": 400,
                    "msg": f"新页数({new_ys})不能小于已上传页数({uploaded})，请先删除多余扫描件",
                }
            )

        cursor.execute("UPDATE RS_ARCHINFO SET YS=? WHERE ARCHID=?", (new_ys, archid))
        conn.commit()
        cursor.close()
        conn.close()

        # ★ 修改页数后，让缓存失效
        try:
            cache.delete(f"scan:pages:{rsid}:{archid}")
            cache.delete_pattern(f"ocr:archinfo:{rsid}:*")
            cache.delete_pattern("scan_stats:*")
        except Exception as ce:
            logger.warning(f"清理缓存失败: {ce}")

        logger.info(
            f"修改页码: rsid={rsid}, archid={archid}, {cltm}, {old_ys}→{new_ys}"
        )
        return JsonResponse({"code": 0, "msg": f"页码已更新: {old_ys}→{new_ys}"})

    except Exception as e:
        logger.error(f"修改页码失败: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})


def _delete_descript(rsid, archid, filename):
    """回滚：删除RS_DESCRIPT记录"""
    table_name = f"RS_DESCRIPT_{rsid}"
    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            f"DELETE FROM {table_name} WHERE Archid=? AND Newfilename=?",
            (archid, filename),
        )
        conn.commit()
        cursor.close()
    except Exception as e:
        logger.error(f"回滚RS_DESCRIPT失败: {e}")
    finally:
        if conn:
            conn.close()
