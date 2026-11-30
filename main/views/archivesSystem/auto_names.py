"""
档案目录名称自动提示管理
this:myedu/main/views/archivesSystem/auto_name.py
note:
"""

from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.conf import settings
from main.utils import _get_conn
import json
import os
import logging

logger = logging.getLogger(__name__)


@login_required
def archives_auto_view(request):
    return render(request, "archivesSystem/archives_auto.html")


@login_required
def archives_auto_list_api(request):
    keyword = request.GET.get("keyword", "")
    fl = request.GET.get("fl", "")
    page = int(request.GET.get("page", 1))
    page_size = int(request.GET.get("pageSize", 30))
    offset = (page - 1) * page_size

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()

        where = "WHERE 1=1"
        params = []
        if keyword:
            where += " AND ArchivesName LIKE ?"
            params.append(f"%{keyword}%")
        if fl:
            where += " AND FL = ?"
            params.append(int(fl))

        cursor.execute(f"SELECT COUNT(*) FROM ArchivesAuto {where}", params)
        total = cursor.fetchone()[0]

        cursor.execute(
            f"""
            SELECT ID, FL, FlName, Number, ArchivesName, UpdateTime
            FROM ArchivesAuto {where}
            ORDER BY ID
            OFFSET {offset} ROWS FETCH NEXT {page_size} ROWS ONLY
        """,
            params,
        )
        rows = [
            {
                "id": r[0],
                "fl": r[1],
                "flName": r[2],
                "number": r[3],
                "archivesName": r[4],
                "updateTime": str(r[5]) if r[5] else "",
            }
            for r in cursor.fetchall()
        ]
        cursor.close()
        return JsonResponse({"code": 0, "data": rows, "total": total})
    except Exception as e:
        logger.error(f"list error: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
@csrf_exempt
def archives_auto_save_api(request):
    """单条保存（保留兼容）"""
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
    except:
        return JsonResponse({"code": 400})

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()

        action = data.get("action")
        if action == "add":
            cursor.execute(
                "INSERT INTO ArchivesAuto (FL, FlName, Number, ArchivesName) VALUES (?, ?, ?, ?)",
                (
                    data.get("fl") if data.get("fl") is not None else 0,
                    data.get("flName", ""),
                    data.get("number", ""),
                    data.get("archivesName", ""),
                ),
            )
        elif action == "update":
            cursor.execute(
                "UPDATE ArchivesAuto SET FL=?, FlName=?, Number=?, ArchivesName=?, UpdateTime=GETDATE() WHERE ID=?",
                (
                    data.get("fl") if data.get("fl") is not None else 0,
                    data.get("flName", ""),
                    data.get("number", ""),
                    data.get("archivesName", ""),
                    data.get("id"),
                ),
            )
        elif action == "delete":
            cursor.execute("DELETE FROM ArchivesAuto WHERE ID=?", (data.get("id"),))

        conn.commit()
        cursor.close()
        return JsonResponse({"code": 0, "msg": "操作成功"})
    except Exception as e:
        if conn:
            conn.rollback()
        logger.error(f"save error: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
@csrf_exempt
def archives_auto_batch_save_api(request):
    """批量保存：新增/更新/删除，单事务"""
    if request.method != "POST":
        return JsonResponse({"code": 405})
    try:
        data = json.loads(request.body)
        rows = data.get("rows", [])
    except:
        return JsonResponse({"code": 400, "msg": "参数格式错误"})

    if not rows:
        return JsonResponse({"code": 400, "msg": "无数据"})

    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()

        add_count = 0
        update_count = 0
        delete_count = 0

        for r in rows:
            action = r.get("action")
            if action == "add":
                cursor.execute(
                    "INSERT INTO ArchivesAuto (FL, FlName, Number, ArchivesName) VALUES (?, ?, ?, ?)",
                    (
                        r.get("fl") if r.get("fl") is not None else 0,
                        r.get("flName", ""),
                        r.get("number", ""),
                        r.get("archivesName", ""),
                    ),
                )
                add_count += 1
            elif action == "update":
                cursor.execute(
                    "UPDATE ArchivesAuto SET FL=?, FlName=?, Number=?, ArchivesName=?, UpdateTime=GETDATE() WHERE ID=?",
                    (
                        r.get("fl") if r.get("fl") is not None else 0,
                        r.get("flName", ""),
                        r.get("number", ""),
                        r.get("archivesName", ""),
                        r.get("id"),
                    ),
                )
                update_count += 1
            elif action == "delete":
                cursor.execute("DELETE FROM ArchivesAuto WHERE ID=?", (r.get("id"),))
                delete_count += 1

        conn.commit()
        cursor.close()

        msg_parts = []
        if add_count:
            msg_parts.append(f"新增 {add_count}")
        if update_count:
            msg_parts.append(f"更新 {update_count}")
        if delete_count:
            msg_parts.append(f"删除 {delete_count}")
        msg = "、".join(msg_parts) if msg_parts else "无操作"

        return JsonResponse({"code": 0, "msg": msg})
    except Exception as e:
        if conn:
            conn.rollback()
        logger.error(f"batch save error: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
def archives_auto_fl_api(request):
    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT DISTINCT FL, FlName FROM ArchivesAuto WHERE FlName IS NOT NULL ORDER BY FlName"
        )
        rows = [{"fl": r[0], "flName": r[1]} for r in cursor.fetchall()]
        cursor.close()
        return JsonResponse({"code": 0, "data": rows})
    except Exception as e:
        logger.error(f"fl error: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()


@login_required
def archives_auto_export_api(request):
    conn = None
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            """SELECT a.FL, a.ArchivesName, c.JBBH
               FROM ArchivesAuto a
               LEFT JOIN CATETREE c ON a.FL = c.FL
               WHERE a.ArchivesName IS NOT NULL AND a.ArchivesName != ''
               ORDER BY a.FL, a.ArchivesName"""
        )
        rows = cursor.fetchall()
        cursor.close()

        # 按 FL 分组，带上 JBBH
        groups = {}
        for fl, name, jbbh in rows:
            if fl not in groups:
                groups[fl] = {"fl": fl, "jbbh": jbbh or str(fl), "names": []}
            groups[fl]["names"].append(name)

        data = list(groups.values())
        js_content = (
            "window.ARCHIVES_AUTO_DATA = "
            + json.dumps(data, ensure_ascii=False)
            + ";\n"
        )

        # FLAT：用 JBBH、材料名
        flat = []
        for g in data:
            for n in g["names"]:
                flat.append(f"{g['jbbh']}、{n}")
        js_content += (
            "window.ARCHIVES_AUTO_FLAT = "
            + json.dumps(flat, ensure_ascii=False)
            + ";\n"
        )

        js_dir = os.path.join(settings.BASE_DIR, "static", "js")
        os.makedirs(js_dir, exist_ok=True)
        js_path = os.path.join(js_dir, "archives_auto_names.js")

        with open(js_path, "w", encoding="utf-8") as f:
            f.write(js_content)

        return JsonResponse(
            {"code": 0, "msg": f"已生成，共 {len(rows)} 条，{len(groups)} 个分类"}
        )
    except Exception as e:
        logger.error(f"export error: {e}")
        return JsonResponse({"code": 500, "msg": str(e)})
    finally:
        if conn:
            conn.close()
