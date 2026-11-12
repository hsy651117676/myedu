# main/utils/db_utils.py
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


def _is_connection_error(e):
    """
    判断异常是否为“连接已失效”类错误（可安全重试一次）。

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
    """安全关闭连接"""
    try:
        conn.close()
    except Exception:
        pass


def _safe_rollback(conn):
    """安全回滚"""
    try:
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
    ★ 新增：彻底丢弃当前线程的缓存连接。
    先关连接，再清 _local 引用，保证下次 _get_conn 一定走“新建连接”分支，
    不会拿到一个“已关闭但引用还在”的脏对象。
    """
    conn_attr = f"conn_{db_alias}"
    last_use_attr = f"last_use_{db_alias}"
    conn = getattr(_local, conn_attr, None)
    if conn is not None:
        _safe_close(conn)
    setattr(_local, conn_attr, None)
    setattr(_local, last_use_attr, 0)


def _get_conn(db_alias="ARCHIVES_DB"):
    """
    获取线程本地数据库连接

    Args:
        db_alias: 数据库配置别名，默认 'ARCHIVES_DB'，也可传 'POPULATION_DB'
    """
    now = time.time()
    conn_attr = f"conn_{db_alias}"
    last_use_attr = f"last_use_{db_alias}"

    conn = getattr(_local, conn_attr, None)
    last_use = getattr(_local, last_use_attr, 0)
    thread_id = threading.get_ident()

    # ----- 连接存在且未超时：做一次健康检查 -----
    if conn and (now - last_use) < CONN_TIMEOUT:
        try:
            cursor = conn.cursor()
            cursor.execute(HEALTH_CHECK_SQL)
            cursor.close()
            setattr(_local, last_use_attr, now)
            return conn
        except pyodbc.Error as e:
            # 连接失效属于预期内的自愈行为，降级为 debug，避免刷屏
            logger.debug(f"[线程{thread_id}] {db_alias} 复用连接失效，重建: {e}")
            _discard_local_conn(db_alias)
        except Exception as e:
            logger.debug(f"[线程{thread_id}] {db_alias} 健康检查异常，重建: {e}")
            _discard_local_conn(db_alias)

    # ----- 连接超时：主动关闭重建 -----
    elif conn and (now - last_use) >= CONN_TIMEOUT:
        logger.debug(f"[线程{thread_id}] {db_alias} 连接超时，关闭重建")
        _discard_local_conn(db_alias)

    # ----- 创建新连接 -----
    db_config = getattr(settings, db_alias)
    conn_str = _build_conn_str(db_config)

    try:
        conn = pyodbc.connect(conn_str, timeout=CONNECT_TIMEOUT)
        conn.timeout = QUERY_TIMEOUT
        conn.autocommit = False

        setattr(_local, conn_attr, conn)
        setattr(_local, last_use_attr, now)
        logger.debug(
            f"[线程{thread_id}] {db_alias} 新建连接: "
            f"{db_config['SERVER']}:{db_config['PORT']}/{db_config['DATABASE']}"
        )
        return conn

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
      直接 conn.close() 只关连接不清引用，会导致下次复用拿到坏对象，
      这正是 'Attempt to use a closed connection' 的根因。
    """
    _discard_local_conn(db_alias)


def query_dict(sql, params=None, db_alias="ARCHIVES_DB"):
    """执行查询，返回字典列表；连接失效时自动重试一次"""
    last_error = None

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
            last_error = e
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

    raise last_error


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
            error_code = e.args[0] if e.args else ""

            if (
                "1205" in str(error_code) or "1222" in str(error_code)
            ) and attempt < MAX_RETRIES - 1:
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
    """call_proc 的单次执行主体"""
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

        return results

    finally:
        try:
            cursor.close()
        except Exception:
            pass
        try:
            conn.commit()
        except Exception:
            pass
