# myedu/utils/db_utils.py
"""
this:myedu/main/utils/db_utils.py
功能：数据库连接公共层。提供线程本地连接缓存（_ConnProxy 代理）、
      连接失效自愈、死锁重试、query_dict / execute_sql / call_proc 三个
      通用入口，以及 close_conn 手动释放。
说明：本模块仅适用于 Django 同步视图（threading.local 缓存连接）。
"""

import logging
import threading
import time

import pyodbc
from django.conf import settings

logger = logging.getLogger(__name__)

# ==================== 配置 ====================

CONN_TIMEOUT = 60  # 本地缓存时长（秒），远小于服务端/网络空闲断连窗口
CONNECT_TIMEOUT = 5  # 建立连接超时（秒）
QUERY_TIMEOUT = 30  # 单次查询超时（秒）
MAX_RETRIES = 3  # 死锁最大重试次数
RETRY_DELAY = 0.5  # 重试基础间隔（秒）
HEALTH_CHECK_SQL = "SELECT 1"
KEEPALIVE_SECONDS = 30  # TCP keepalive 间隔（秒）

# ==================== 线程本地存储 ====================

_local = threading.local()


# ==================== 连接代理 ====================


class _ConnProxy:
    """
    代理 pyodbc 连接，把业务层的 close() 翻译成 rollback()，不真关共享连接。

    背景：
        业务层拿到 _get_conn() 返回的共享连接后，按常规习惯写 conn.close()。
        但连接是线程本地缓存的，真 close 会让缓存里留下"已关闭但引用还在"的坏对象，
        下次复用报 "Attempt to use a closed connection"。

    语义：
        业务层调 conn.close() → 只 rollback，不真关连接；
        业务层调 conn.cursor() / commit() / rollback() → 透传给真实连接；
        代理层自身不持有任何业务逻辑，只做转发 + close 拦截。
    """

    __slots__ = ("_conn",)

    def __init__(self, conn):
        object.__setattr__(self, "_conn", conn)

    def close(self):
        """业务层调 close()：只回滚事务，不真关连接。"""
        try:
            self._conn.rollback()
        except Exception:
            pass

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def __setattr__(self, name, value):
        if name == "_conn":
            object.__setattr__(self, name, value)
        else:
            setattr(self._conn, name, value)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        # with 块结束：不关连接，只回滚
        try:
            self._conn.rollback()
        except Exception:
            pass
        return False

    def __repr__(self):
        return f"<_ConnProxy {self._conn!r}>"


def _unwrap(conn):
    """拿到真实 pyodbc 连接（兼容代理和非代理）"""
    if conn is None:
        return None
    return getattr(conn, "_conn", conn)


# ==================== 安全操作 ====================


def _is_connection_error(e):
    """
    判断异常是否为"连接已失效"类错误（可安全重试一次）。

    典型信息：
        - Attempt to use a closed connection.
        - [08S01] Communication link failure
        - [08003] Connection not open
    """
    msg = str(e).lower()
    code = str(e.args[0]).lower() if e.args else ""
    return (
        "closed connection" in msg
        or "connection is closed" in msg
        or "connection not open" in msg
        or "communication link failure" in msg
        or "08s01" in code
        or "08003" in code
    )


def _safe_close(conn):
    """安全关闭真实连接（用于丢弃缓存时）"""
    try:
        real = _unwrap(conn)
        if real is not None:
            real.close()
    except Exception:
        pass


def _safe_rollback(conn):
    """安全回滚（代理和非代理都有 rollback）"""
    try:
        if conn is not None:
            conn.rollback()
    except Exception:
        pass


def _build_conn_str(db_config):
    """根据配置构造 ODBC 连接串"""
    return (
        f"DRIVER={{{db_config['DRIVER']}}};"
        f"SERVER={db_config['SERVER']},{db_config['PORT']};"
        f"DATABASE={db_config['DATABASE']};"
        f"UID={db_config['UID']};"
        f"PWD={db_config['PWD']};"
        f"Encrypt={db_config.get('Encrypt', 'Optional')};"
        f"TrustServerCertificate={db_config.get('TrustServerCertificate', 'Yes')};"
        f"Connection Timeout={CONNECT_TIMEOUT};"
        f"KeepAlive={KEEPALIVE_SECONDS};"
    )


def _discard_local_conn(db_alias):
    """
    彻底丢弃当前线程的缓存连接。
    先关真实连接，再清 _local 引用，保证下次 _get_conn 走"新建连接"分支，
    不会拿到一个"已关闭但引用还在"的脏对象。
    """
    conn_attr = f"conn_{db_alias}"
    last_use_attr = f"last_use_{db_alias}"
    proxy = getattr(_local, conn_attr, None)
    if proxy is not None:
        _safe_close(proxy)
    setattr(_local, conn_attr, None)
    setattr(_local, last_use_attr, 0)


def _get_conn(db_alias="ARCHIVES_DB"):
    """
    获取线程本地数据库连接（返回 _ConnProxy 代理）。

    Args:
        db_alias: 数据库配置别名，默认 'ARCHIVES_DB'，也可传 'POPULATION_DB'
    """
    now = time.time()
    conn_attr = f"conn_{db_alias}"
    last_use_attr = f"last_use_{db_alias}"

    proxy = getattr(_local, conn_attr, None)
    last_use = getattr(_local, last_use_attr, 0)
    thread_id = threading.get_ident()

    # ----- 连接存在且未超时：做一次健康检查 -----
    if proxy and (now - last_use) < CONN_TIMEOUT:
        cursor = None
        try:
            cursor = proxy.cursor()
            cursor.execute(HEALTH_CHECK_SQL)
            setattr(_local, last_use_attr, now)
            return proxy
        except pyodbc.Error as e:
            # 连接失效属于预期内的自愈行为，降级为 debug，避免刷屏
            logger.debug(f"[线程{thread_id}] {db_alias} 复用连接失效，重建: {e}")
            _discard_local_conn(db_alias)
        except Exception as e:
            logger.debug(f"[线程{thread_id}] {db_alias} 健康检查异常，重建: {e}")
            _discard_local_conn(db_alias)
        finally:
            if cursor is not None:
                try:
                    cursor.close()
                except Exception:
                    pass

    # ----- 连接超时：主动关闭重建 -----
    elif proxy and (now - last_use) >= CONN_TIMEOUT:
        logger.debug(f"[线程{thread_id}] {db_alias} 连接超时，关闭重建")
        _discard_local_conn(db_alias)

    # ----- 创建新连接 -----
    db_config = getattr(settings, db_alias)
    conn_str = _build_conn_str(db_config)

    try:
        real_conn = pyodbc.connect(conn_str, timeout=CONNECT_TIMEOUT)
        real_conn.timeout = QUERY_TIMEOUT
        real_conn.autocommit = False

        proxy = _ConnProxy(real_conn)
        setattr(_local, conn_attr, proxy)
        setattr(_local, last_use_attr, now)
        logger.debug(
            f"[线程{thread_id}] {db_alias} 新建连接: "
            f"{db_config['SERVER']}:{db_config['PORT']}/{db_config['DATABASE']}"
        )
        return proxy

    except pyodbc.Error as e:
        logger.error(f"[线程{thread_id}] {db_alias} 连接失败: {e}")
        raise
    except Exception as e:
        logger.error(f"[线程{thread_id}] {db_alias} 未知连接错误: {e}")
        raise


def close_conn(db_alias="ARCHIVES_DB"):
    """
    手动关闭当前线程的连接，并清空线程本地引用。

    ★ 视图层如确实需要释放连接，应调用本函数，而不是 conn.close()。
      conn.close() 在代理层会被翻译成 rollback（不真关），
      只有本函数会真正关闭底层连接并清引用。
    """
    _discard_local_conn(db_alias)


def query_dict(sql, params=None, db_alias="ARCHIVES_DB"):
    """执行查询，返回字典列表；连接失效时自动重试一次"""
    for attempt in range(2):
        conn = _get_conn(db_alias)
        cursor = conn.cursor()
        try:
            if params:
                cursor.execute(sql, params)
            else:
                cursor.execute(sql)
            columns = [col[0] for col in cursor.description]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]

        except pyodbc.Error as e:
            if attempt == 0 and _is_connection_error(e):
                logger.debug(f"{db_alias} 查询时连接失效，重试一次: {e}")
                close_conn(db_alias)
                continue
            raise

        finally:
            try:
                cursor.close()
            except Exception:
                pass
            # 只读查询在 autocommit=False 下会开启事务，这里回滚释放，无副作用
            _safe_rollback(conn)


def execute_sql(sql, params=None, db_alias="ARCHIVES_DB"):
    """执行增删改SQL；连接失效重试一次，死锁按 MAX_RETRIES 重试"""
    try:
        return _execute_sql_once(sql, params, db_alias)
    except pyodbc.Error as e:
        if _is_connection_error(e):
            logger.debug(f"{db_alias} 执行时连接失效，重试一次: {e}")
            close_conn(db_alias)
            return _execute_sql_once(sql, params, db_alias)
        raise


def _execute_sql_once(sql, params=None, db_alias="ARCHIVES_DB"):
    """execute_sql 的单次执行主体（含死锁重试）"""
    last_error = None

    for attempt in range(MAX_RETRIES):
        conn = _get_conn(db_alias)
        cursor = conn.cursor()
        try:
            if params:
                cursor.execute(sql, params)
            else:
                cursor.execute(sql)
            conn.commit()
            return cursor.rowcount

        except pyodbc.Error as e:
            _safe_rollback(conn)
            # SQL Server 死锁(1205)/锁超时(1222) 号在异常消息正文里，
            # 不在 e.args[0]（那是 SQLSTATE，如 '40001'）；必须判断 str(e)。
            if ("1205" in str(e) or "1222" in str(e)) and attempt < MAX_RETRIES - 1:
                delay = RETRY_DELAY * (attempt + 1)
                logger.warning(f"死锁/锁超时，第{attempt + 1}次重试（{delay}s后）: {e}")
                time.sleep(delay)
                last_error = e
                continue

            raise

        except Exception as e:
            _safe_rollback(conn)
            logger.error(f"SQL执行失败: {e}")
            raise

        finally:
            try:
                cursor.close()
            except Exception:
                pass

    raise last_error


def call_proc(proc_name, *params, db_alias="ARCHIVES_DB"):
    """调用存储过程，返回所有结果集；连接失效时自动重试一次"""
    try:
        return _call_proc_once(proc_name, *params, db_alias=db_alias)
    except pyodbc.Error as e:
        if _is_connection_error(e):
            logger.debug(f"{db_alias} 调用存储过程时连接失效，重试一次: {e}")
            close_conn(db_alias)
            return _call_proc_once(proc_name, *params, db_alias=db_alias)
        raise


def _call_proc_once(proc_name, *params, db_alias="ARCHIVES_DB"):
    """call_proc 的单次执行主体。

    commit 只在正常流程末尾执行；异常时 rollback 后抛出，
    避免中途 fetchall 失败却把不完整事务提交掉。
    """
    conn = _get_conn(db_alias)
    cursor = conn.cursor()
    results = []

    try:
        placeholders = ",".join(["?"] * len(params))
        cursor.execute(f"{{CALL {proc_name}({placeholders})}}", params)

        if cursor.description:
            columns = [col[0] for col in cursor.description]
            results.append([dict(zip(columns, row)) for row in cursor.fetchall()])

        while cursor.nextset():
            if cursor.description:
                columns = [col[0] for col in cursor.description]
                results.append([dict(zip(columns, row)) for row in cursor.fetchall()])

    except Exception:
        _safe_rollback(conn)
        raise
    else:
        try:
            conn.commit()
        except Exception:
            pass
        return results
    finally:
        try:
            cursor.close()
        except Exception:
            pass


def execute_transaction(statements, db_alias="ARCHIVES_DB"):
    """
    按顺序执行多条 (sql, params) 并统一 commit；任一条失败整体 rollback。
    仅用于需要原子性的多条 DML 场景。
    """
    conn = _get_conn(db_alias)
    cursor = conn.cursor()
    try:
        for sql, params in statements:
            if params:
                cursor.execute(sql, params)
            else:
                cursor.execute(sql)
        conn.commit()
        return True
    except Exception:
        _safe_rollback(conn)
        raise
    finally:
        try:
            cursor.close()
        except Exception:
            pass
