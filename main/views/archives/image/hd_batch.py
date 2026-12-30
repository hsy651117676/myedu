"""
整卷批量转高清（后台线程 + 进度）
this: main/views/archives/image/hd_batch.py
html: templates/archives/image/hd_editor.html（页面内弹窗进度条）
route: hd/api/convert-volume/ · hd/api/batch-progress/ · hd/api/batch-cancel/
permission: 视图层做 login_required + _parse_rsid_or_403；本模块只管跑
note: 不落库、不加"转换中"字段。进度存 Redis（6 小时过期），盘上的 GQ 目录才是
      唯一真相：进程被杀/服务重启，重新发起一次即可，已转的页靠 skip_exists 跳过，
      不会重算、不会转一半。整卷同一时刻只跑一个 job（Redis 锁），重复点按钮返回同一个 job。
"""

import json
import logging
import multiprocessing
import os
import threading
import time
import uuid
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from datetime import datetime

import cv2

from main.cache import redis_cache as cache
from main.utils import _get_conn
from main.views.archives.image.scan_service import build_image_dir
from main.views.archives.image import hd_convert as hc

logger = logging.getLogger(__name__)

JOB_KEY = "hd_batch:job:{}"
LOCK_KEY = "hd_batch:lock:{}"
CANCEL_KEY = "hd_batch:cancel:{}"
JOB_TTL = 6 * 3600      # 进度留 6 小时，够点开看结果
BEAT_LOST = 90          # 心跳 90 秒没动 → 判定进程已没了（gunicorn 重启/被 kill）
BATCH_VERSION = 6      # 6=并发默认/上限按实测拐点定死（8/24），界面上限与后端一致
# 上限 24：实测这台机器（2 路 Hygon 5380）8→16→32 并发的页速是 1.62/1.69/1.85 的抖动，
# 而一页峰值 RSS 约 550MB，32 并发就是 19G 内存换 0 收益。真要压满核，用环境变量
# HD_BATCH_JOBS 绕过本上限（1~64），不要改这个常量。
MAX_JOBS = 24
DEFAULT_JOBS = 8        # 实测 8 并发已到内存带宽的七成，再就是白占内存
MEM_PER_PAGE_MB = 600   # 一页转换实测峰值 RSS 约 500~550MB，留点余量
ERR_KEEP = 30           # 失败明细只留前 30 条
_DUP_LOG = {"on": False}   # 子进程模式才由父进程代打每页质检行（线程模式 hd_convert 自己会打）


# ==================== 进度存取 ====================

def _job_get(job_id):
    raw = cache.get(JOB_KEY.format(job_id))
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return None


def _job_set(data):
    """整份快照写回 Redis（一份 job 就十几 KB，一页写一次足够便宜）"""
    try:
        cache.set(JOB_KEY.format(data["job_id"]), json.dumps(data, ensure_ascii=False, default=str), JOB_TTL)
    except Exception as e:
        logger.warning("写批量进度失败 job=%s: %s", data.get("job_id"), e)


def _now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _cancelled(job_id):
    return bool(cache.get(CANCEL_KEY.format(job_id)))


def _beat_lost(data):
    try:
        return (time.time() - float(data.get("beat") or 0)) > BEAT_LOST
    except (TypeError, ValueError):
        return True


def _release_lock(rsid, job_id):
    try:
        if str(cache.get(LOCK_KEY.format(int(rsid))) or "") == str(job_id):
            cache.delete(LOCK_KEY.format(int(rsid)))
    except Exception:
        pass


# ==================== 对外：查询 / 取消 ====================

def job_progress(job_id):
    """单条 job 的最新进度；顺手把"进程死了"的 job 标成 lost"""
    if not job_id:
        return None
    data = _job_get(job_id)
    if not data:
        return None
    if data.get("status") == "running" and _beat_lost(data):
        data["status"] = "lost"
        data["error"] = "转换进程已中断（服务重启或被 kill）。已转好的页不会重算，重新点一次即可。"
        _job_set(data)
        _release_lock(data.get("rsid"), job_id)
    # 派生的速度和剩余时间不落库，每读一次现算，免得前端看到"速度"停在旧值
    done = int(data.get("done") or 0)
    total = int(data.get("total") or 0)
    conv = int(data.get("conv") or 0)
    t0 = float(data.get("t_conv") or data.get("ts0") or 0) or None
    elapsed = max(0.0, time.time() - t0) if t0 else 0.0
    speed = round(conv / elapsed, 2) if elapsed > 1 and conv else 0.0
    data["elapsed"] = int(data.get("elapsed") or 0) if data.get("status") != "running" else int(elapsed)
    data["speed"] = speed
    left = total - done
    data["eta"] = int(left / speed) if (speed > 0 and left > 0) else 0
    data["pct"] = int(round(done * 100.0 / total)) if total else 0
    return data


def active_job(rsid):
    """这一卷正在跑的 job（没有就 None），刷新页面时用它恢复进度条"""
    if not rsid:
        return None
    try:
        jid = cache.get(LOCK_KEY.format(int(rsid)))
    except Exception:
        jid = None
    if not jid:
        return None
    data = job_progress(str(jid))
    if not data or data.get("status") != "running":
        return None
    return data


def cancel_job(job_id):
    """给 worker 立个标记：跑完手上这一批（≤jobs 页）就停，已转的照常回写"""
    data = _job_get(job_id)
    if not data:
        return False
    if data.get("status") != "running":
        return False
    try:
        cache.set(CANCEL_KEY.format(job_id), 1, JOB_TTL)
    except Exception as e:
        logger.warning("置取消标记失败 job=%s: %s", job_id, e)
        return False
    return True


# ==================== 对外：发起 ====================

def cpu_info():
    """核数 + cgroup CPU 配额。配额这个数最关键：

    htop/nproc 看到的是宿主机的核数，容器/云主机上很可能只给了 8 核配额
    （cpu.max = "800000 100000"）。那种情况下并发开到 16/32/64 都不会更快，
    因为内核在配额用完时直接把进程 throttle 掉。
    """
    cores = os.cpu_count() or 0
    quota = None
    try:
        parts = open("/sys/fs/cgroup/cpu.max").read().split()
        if parts and parts[0] != "max":
            quota = round(int(parts[0]) / int(parts[1]), 1)
    except Exception:
        pass
    if quota is None:
        try:
            q = int(open("/sys/fs/cgroup/cpu/cpu.cfs_quota_us").read().strip())
            p = int(open("/sys/fs/cgroup/cpu/cpu.cfs_period_us").read().strip())
            if q > 0 and p > 0:
                quota = round(q / p, 1)
        except Exception:
            pass
    return cores, quota


def default_jobs():
    """页级并发的默认值：环境变量优先，否则 DEFAULT_JOBS，再按配额/内存夹一次

    为什么不再按"核数-2"：这条流水线是访存密集型，不是算力密集型。同机实测
    （2 路 Hygon 5380 / 32 物理核 / 4 NUMA 节点）三代探测脚本的一致结论是：
      · 纯计算（64KB 工作集）能扩到 26 倍，32 个核是真的；
      · 流式访存（8MB 工作集）4 个进程就顶住，32 个进程才 5.6 倍；
      · 真实转页 8 并发 = 单页串行的 3.7 倍，8/16/32 并发页速几乎不动。
    也就是说每页要过十几遍 23MB 全图，瓶颈在内存带宽（本机约 52GB/s，单流约 9GB/s），
    核再多也是排队。所以默认给 8，上限 24 只是留个手动余量。
    """
    try:
        n = int(os.environ.get("HD_BATCH_JOBS") or 0)
    except ValueError:
        n = 0
    if n > 0:
        return max(1, min(n, 64))
    n = DEFAULT_JOBS
    cores, quota = cpu_info()
    if cores:
        n = min(n, max(2, cores))        # 小机器别开 8
    if quota:
        n = min(n, max(1, int(quota)))
    try:
        import psutil
        free_mb = psutil.virtual_memory().available / 1024 / 1024
        n = min(n, max(1, int(free_mb * 0.5 / MEM_PER_PAGE_MB)))
    except Exception:
        pass
    return max(1, min(n, MAX_JOBS))


def version():
    return BATCH_VERSION


def start_volume(rsid, cfg=None, replace=False, jobs=None, op_user=""):
    """给整卷排一个后台 job，立刻返回 job_id

    返回 (job_id, reused)；reused=True 表示这卷本来就在跑，把在跑的那个还给你。
    """
    rsid = int(rsid)
    jobs = min(int(jobs or 0) or default_jobs(), MAX_JOBS)

    cur = active_job(rsid)
    if cur:
        return cur["job_id"], True

    job_id = uuid.uuid4().hex[:12]
    lock = LOCK_KEY.format(rsid)
    # 锁值就是 job_id，一步到位：不先占空锁再补值，免得两个请求同时挤进来
    if not cache.add(lock, job_id, JOB_TTL):
        cur = active_job(rsid)
        if cur:
            return cur["job_id"], True
        cache.set(lock, job_id, JOB_TTL)   # 锁还在但 job 已经没了（进程被杀）：直接接管
    data = {
        "job_id": job_id,
        "ver": BATCH_VERSION,
        "rsid": rsid,
        "op_user": op_user or "",
        "status": "running",
        "replace": bool(replace),
        "jobs": jobs,
        "started": _now_str(),
        "ts0": time.time(),
        "beat": time.time(),
        "total": 0,          # 全卷原始页数
        "done": 0,           # 已处理（转完 + 跳过）
        "conv": 0,           # 真正转换的页数（算速度用，跳过的不算）
        "skipped": 0,
        "failed": 0,
        "errors": [],
        "materials": 0,
        "material_done": 0,
        "current": None,     # {i, n, name, fl, archid, page, pages}
        "fb": None,
    }
    _job_set(data)

    t = threading.Thread(
        target=_job_main,
        args=(job_id, rsid, dict(cfg or {}), bool(replace), jobs, data["op_user"]),
        name="hd-batch-%s" % job_id,
        daemon=True,
    )
    t.start()
    _cores, _quota = cpu_info()
    if jobs > 12:
        logger.info("整卷转高清 并发=%s 已超实测拐点（本机 8~16 之后页速不再涨），"
                    "多出来的只会更占内存", jobs)
    logger.info("整卷转高清开始 rsid=%s job=%s 并发=%s 模式=%s 核数=%s CPU配额=%s replace=%s op=%s",
                rsid, job_id, jobs,
                (os.environ.get("HD_BATCH_MODE") or "proc").lower(), _cores, _quota,
                replace, data["op_user"])
    return job_id, False


# ==================== 内部：取材料 / 排页 ====================

def _rows(rsid):
    """本卷材料清单。查完立刻关连接，后面的长耗时处理不再占着它"""
    conn = _get_conn()
    try:
        c = conn.cursor()
        c.execute(
            "SELECT ARCHID, FL, BZ FROM RS_ARCHINFO WHERE RSID=? ORDER BY FL, XH, ARCHID",
            (int(rsid),),
        )
        rows = [(int(a), int(f or 0), (bz or "").strip()) for a, f, bz in c.fetchall()]
        c.close()
    finally:
        conn.close()
    return rows


def _pages(rsid):
    """任务池 = RS_DESCRIPT_{rsid} 的页行（Archid + Newfilename + GaoQingLength）

    盘上扫目录只能看到"文件在不在"，看不到"库里记没记"，而且目录里混着历史遗留。
    表里一行就是一页，总数和已转数都能直接从表里算，进度条和库永远是一个口径。
    """
    table = "RS_DESCRIPT_%s" % int(rsid)
    conn = _get_conn()
    try:
        c = conn.cursor()
        c.execute("SELECT OBJECT_ID(?, 'U')", (table,))
        if not c.fetchone()[0]:
            c.close()
            return {}
        sql = ("SELECT Archid, Newfilename, ISNULL(GaoQingLength,0) FROM %s "
               "ORDER BY Archid, Sxh" % table)
        try:
            c.execute(sql)
        except Exception:   # 老库里没有 Sxh 列
            c.execute("SELECT Archid, Newfilename, ISNULL(GaoQingLength,0) FROM %s "
                      "ORDER BY Archid, Newfilename" % table)
        out = {}
        for archid, fn, gq in c.fetchall():
            out.setdefault(int(archid), []).append(((fn or "").strip(), int(gq or 0)))
        c.close()
    finally:
        conn.close()
    return out


def _plan(rsid, rows, replace):
    """按表排任务：每材料要转哪几页、哪几页只需补记录、哪几页跳过

    一页有四种状态，判定只看"表里记没记（GaoQingLength）+ 盘上文件在不在"：
      ┌ 盘有 · 表有 → 跳过（正常已转）
      ├ 盘有 · 表无 → 只补回写，不重转（老口径生成、库里没回写，白转一遍没意义）
      ├ 盘无 · 表有 → 转（文件被删/搬走，库里的记录是假的）
      └ 盘无 · 表无 → 转
    勾了"替换已有"就全部重转，覆盖盘上文件并刷新 GaoQingLength / GAOQINGPDFKEY。
    """
    pages = _pages(rsid)
    plan = []
    skipped = 0
    total = 0
    for archid, fl, name in rows:
        plist = pages.get(archid) or []
        if not plist:
            continue    # 表里没登记这一材料的页：不动（盘上多出来的文件属"孤立扫描件"那套）
        src_dir = build_image_dir("YS", rsid, fl, archid)
        dst_dir = build_image_dir("GQ", rsid, fl, archid)
        todo, back = [], {}
        for fn, gq_len in plist:
            dst = os.path.join(dst_dir, fn)
            try:
                on_disk = os.path.exists(dst) and os.path.getsize(dst) > 0
            except OSError:
                on_disk = False
            if replace:
                todo.append(fn)
            elif on_disk and gq_len > 0:
                skipped += 1
            elif on_disk:
                back[fn] = (hc.plain_size(dst), None)   # md5 不重算，别把库里原值冲空
                skipped += 1
            else:
                todo.append(fn)
        total += len(plist)
        if todo or back:
            plan.append({"archid": archid, "fl": fl, "name": name,
                         "src": src_dir, "dst": dst_dir, "todo": todo, "back": back})
    return plan, total, skipped


def _child_init():
    """子进程初始化：单线程 OpenCV；关掉 INFO 日志

    fork 出来的孩子可能继承到"别的线程正持有"的 logging 锁，第一条日志就会卡死；
    这一页的进度父进程本来就要记，孩子不打印反而更干净。
    """
    try:
        cv2.setNumThreads(1)
    except Exception:
        pass
    logging.disable(logging.INFO)


def _page(src_dir, dst_dir, fn, cfg):
    """转一页。成功/失败都用字典返回：

    跨进程时，异常对象（尤其 cv2.error）不一定能 pickle，包成字符串最稳。
    """
    t0 = time.time()
    try:
        r = hc.convert_one_page(os.path.join(src_dir, fn), os.path.join(dst_dir, fn), cfg)
        return {"fn": fn, "ok": True, "size": r["size"], "md5": r["md5"], "sec": time.time() - t0,
                "w": r.get("w"), "h": r.get("h"), "meta": r.get("meta") or {}}
    except Exception as e:
        return {"fn": fn, "ok": False, "err": str(e)[:200]}


def _log_page(name, r):
    """子进程被禁了 INFO，这一页的质检数字由父进程代打一行（口径同 hd_convert）"""
    if not _DUP_LOG["on"]:
        return
    m = r.get("meta") or {}
    logger.info(
        "优化图像 %s/%s %sx%s 用时=%.2fs: 4x4暗点 编码前=%s 编码后=%s 彩色杂斑=%s 字符灰度=%s "
        "模糊=%sμm 倾斜=%s° 保护=%.1f%% 刷边=%s",
        name, r.get("fn"), r.get("w"), r.get("h"), float(r.get("sec") or 0),
        m.get("specks_pre"), m.get("specks"), m.get("color_specks"),
        round(float(m.get("char_gray") or 0), 1), int(float(m.get("blur_um") or 0)),
        round(float(m.get("skew") or 0), 2),
        float(m.get("protect_ratio") or 0) * 100, m.get("filled"),
    )


def _make_pool(jobs):
    """页级并发用子进程：一个进程一页

    用子进程的理由不是"线程到不了几十核"（那是早期的猜测，已被实测推翻），而是：
    每页要开十几份 20MB 级中间图，线程模式在 8 线程就把页速顶住了，且 GIL 让父进程
    的进度写入/日志和页计算互相拖；子进程各带一套 GIL 和分配器，行为更可预期。
    真正的上限是内存带宽，不是核数：本机 8 并发已是单页串行的 3.7 倍，
    8→16→32 页速不涨（见 default_jobs 的说明）。
    HD_BATCH_MODE=thread 可退回线程（排障用）。
    """
    mode = (os.environ.get("HD_BATCH_MODE") or "proc").strip().lower()
    if mode == "thread" or jobs <= 1:
        _DUP_LOG["on"] = False
        return ThreadPoolExecutor(max_workers=max(1, jobs))
    ctx = multiprocessing.get_context("fork")
    _DUP_LOG["on"] = True
    return ProcessPoolExecutor(max_workers=jobs, mp_context=ctx, initializer=_child_init)


def _writeback(rsid, fl, archid, hd_map):
    """单个材料回写：本线程串行做，别让工作线程抢同一个连接"""
    conn = _get_conn()
    try:
        c = conn.cursor()
        hc.sync_descript_hd(c, rsid, fl, archid, hd_map)
        conn.commit()
        c.close()
    finally:
        conn.close()


# ==================== 内部：worker ====================

def _job_main(job_id, rsid, cfg, replace, jobs, op_user):
    fail_errors = []
    status = "done"
    err = ""
    data = _job_get(job_id) or {}
    data.update({"status": "running", "beat": time.time()})
    _job_set(data)

    # 一组线程里每页都单线程跑：线程数×1 ≈ 核数，比一页开满 OpenCV 的线程快
    prev_threads = cv2.getNumThreads() if hasattr(cv2, "getNumThreads") else 1

    try:
        rows = _rows(rsid)
        plan, total, skipped = _plan(rsid, rows, replace)
        data = _job_get(job_id) or data
        data.update({"total": total, "skipped": skipped, "done": skipped,
                     "materials": len(plan), "beat": time.time()})
        _job_set(data)

        if total == 0:
            status = "done"
            err = "本卷没有原始扫描件"
        else:
            cv2.setNumThreads(1)
            # 关键：把整卷的页摊平成一张任务表，一个池子跑到底。
            # 以前是"按材料分批"，人事档案一个材料往往只有 2 页，池子宽度被卡死在 2，
            # 日志里就成了"并发 8，均 2.5s/页"——8 个线程里只有 2 个在干活，
            # 64 核也只用 2 核。摊平后池子一直是满的 jobs 宽，只有收尾才会掉下来。
            tasks = [(mi, fn) for mi, m in enumerate(plan) for fn in m["todo"]]
            left = {mi: len(m["todo"]) for mi, m in enumerate(plan)}
            maps = {mi: dict(m.get("back") or {}) for mi, m in enumerate(plan)}
            stopped = False
            t_all = time.time()
            last_log = 0

            def _flush(mi):
                m = plan[mi]
                try:
                    _writeback(rsid, m["fl"], m["archid"], maps[mi])
                    ok = True
                except Exception as e:
                    logger.warning("批量回写失败 rsid=%s archid=%s: %s", rsid, m["archid"], e)
                    data["failed"] = int(data.get("failed") or 0) + len(maps[mi])
                    if len(fail_errors) < ERR_KEEP:
                        fail_errors.append("%s: 回写失败 %s" % (m["name"], str(e)[:120]))
                    data["errors"] = fail_errors
                    ok = False
                maps[mi] = {}
                if ok:
                    data["material_done"] = int(data.get("material_done") or 0) + 1
                data["beat"] = time.time()
                _job_set(data)

            for mi in list(maps):
                if left.get(mi) == 0 and maps[mi]:
                    _flush(mi)

            with _make_pool(jobs) as ex:
                it = iter(tasks)
                inflight = {}

                def _feed():
                    while not stopped and len(inflight) < jobs:
                        nxt = next(it, None)
                        if nxt is None:
                            return
                        mi, fn = nxt
                        m = plan[mi]
                        inflight[ex.submit(_page, m["src"], m["dst"], fn, cfg)] = (mi, fn)

                _feed()
                while inflight:
                    fut = next(iter(as_completed(list(inflight))))
                    mi, fn = inflight.pop(fut)
                    m = plan[mi]
                    r = fut.result()
                    if r["ok"]:
                        maps[mi][fn] = (r["size"], r["md5"])
                        data["conv"] = int(data.get("conv") or 0) + 1
                        _log_page(m["name"], r)
                    else:   # 单页失败不阻断整卷
                        data["failed"] = int(data.get("failed") or 0) + 1
                        if len(fail_errors) < ERR_KEEP:
                            fail_errors.append("%s/%s: %s" % (m["name"], fn, r["err"]))
                        logger.warning("批量转高清单页失败 rsid=%s %s/%s: %s",
                                       rsid, m["archid"], fn, r["err"])
                    left[mi] -= 1
                    data["done"] = int(data.get("done") or 0) + 1
                    data["current"] = {"i": mi + 1, "n": len(plan), "name": m["name"],
                                       "fl": m["fl"], "archid": m["archid"],
                                       "page": len(m["todo"]) - left[mi], "pages": len(m["todo"])}
                    data["beat"] = time.time()
                    if not data.get("t_conv"):
                        data["t_conv"] = time.time()
                    data["elapsed"] = int(time.time() - float(data.get("ts0") or time.time()))
                    data["errors"] = fail_errors
                    _job_set(data)

                    # 一个材料的页齐了立刻回写：不攒到最后，取消时也不丢已转的页
                    if left[mi] == 0 and maps[mi]:
                        _flush(mi)

                    if not stopped and _cancelled(job_id):
                        stopped = True
                        status = "cancelled"
                        logger.info("整卷转高清收到取消 rsid=%s job=%s 已完成 %s/%s 页",
                                    rsid, job_id, data.get("done"), data.get("total"))

                    if data["done"] - last_log >= 20:
                        last_log = data["done"]
                        wall = max(0.1, time.time() - float(data.get("t_conv") or time.time()))
                        logger.info("整卷转高清 进度 %s/%s 页，有效 %.2f 页/s，并发 %d",
                                    data["done"], data["total"],
                                    int(data.get("conv") or 0) / wall, jobs)

                    _feed()

            # 取消/出错时，手上已经转好的页也要回写
            for mi, mp in maps.items():
                if mp:
                    _flush(mi)
            if data.get("conv"):
                wall = max(0.1, time.time() - float(data.get("t_conv") or t_all))
                logger.info("整卷转高清 收尾 rsid=%s 转 %s 页 %.1fs 有效 %.2f 页/s 并发 %d",
                            rsid, data.get("conv"), time.time() - t_all,
                            int(data.get("conv") or 0) / wall, jobs)

            # 全卷 FB 汇总一次即可（每材料都刷是白跑 N 次 COUNT）
            try:
                conn = _get_conn()
                try:
                    c = conn.cursor()
                    data["fb"] = hc.refresh_fb(c, rsid)
                    conn.commit()
                    c.close()
                    data["beat"] = time.time()
                    _job_set(data)   # 这一份带着 fb，别被 finally 里的旧快照盖掉
                finally:
                    conn.close()
            except Exception as e:
                logger.warning("刷新 FB 失败 rsid=%s: %s", rsid, e)

    except Exception as e:
        status = "error"
        err = str(e)[:300]
        logger.exception("整卷转高清异常 rsid=%s job=%s", rsid, job_id)
    finally:
        try:
            cv2.setNumThreads(prev_threads)
        except Exception:
            pass
        data = _job_get(job_id) or data
        data.update({
            "status": status,
            "error": err,
            "finished": _now_str(),
            "elapsed": int(time.time() - float(data.get("ts0") or time.time())),
            "beat": time.time(),
            "current": None,
            "errors": fail_errors,
        })
        _job_set(data)
        _release_lock(rsid, job_id)
        _el = max(1, int(data.get("elapsed") or 1))
        logger.info("整卷转高清结束 rsid=%s job=%s status=%s done=%s/%s 失败=%s 用时=%ss 有效=%.2f 页/s",
                    rsid, job_id, status, data.get("done"), data.get("total"),
                    data.get("failed"), data.get("elapsed"),
                    int(data.get("conv") or 0) / _el)

