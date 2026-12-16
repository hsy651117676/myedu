# mediaplayer.py
# 媒体播放 / 媒体管理 / 歌单（按用户隔离的收藏 + 自定义歌单）
#
# 表结构依据线上真实 DDL（MusicFiles / MusicVideoFiles / MovieFiles / TvFiles）
# 歌单三张表用 Django ORM，见 main/models.py

import functools
import hashlib
import json
import mimetypes
import os
import re
import uuid
from urllib.parse import quote

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, connection
from django.db.models import Count, Max
from django.http import (
    FileResponse,
    Http404,
    HttpResponse,
    JsonResponse,
    StreamingHttpResponse,
)
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt

try:
    from ...models import MediaFavorite, MediaPlaylist, MediaPlaylistItem
except ImportError:
    try:
        from main.models import MediaFavorite, MediaPlaylist, MediaPlaylistItem
    except ImportError:
        # 模型还没加进 models.py 时不让整个模块崩掉，歌单接口单独返回提示
        MediaFavorite = MediaPlaylist = MediaPlaylistItem = None

# /mnt/media 是独立挂载点；MEDIA_MUSIC_DIR 是 mediaplayer 专用键，MEDIA_BASE_DIR 仅作回退
MEDIA_MUSIC_DIR = getattr(settings, "MEDIA_MUSIC_DIR", None) or settings.MEDIA_BASE_DIR
FALLBACK_OPEN_RANGE_MAX = 8 * 1024 * 1024  # 无 nginx 时开放式 Range 单次上限
ALLOWED_AUDIO = {"mp3", "wav", "flac", "ogg", "aac", "wma"}
ALLOWED_VIDEO = {"mp4", "mkv", "avi", "mov", "wmv", "flv", "webm"}

CATEGORY_TABLE = {
    "music": "MusicFiles",
    "video_music": "MusicVideoFiles",
    "movie": "MovieFiles",
    "tv": "TvFiles",
}
CATEGORY_NAME = {
    "music": "音乐",
    "video_music": "视频音乐",
    "movie": "电影",
    "tv": "电视剧",
}
CATEGORY_KIND = {
    "music": "audio",
    "video_music": "video",
    "movie": "video",
    "tv": "video",
}

# 关键字搜索列（按真实字段）
SEARCH_COLS = {
    "music": ("Title", "Artist"),
    "video_music": ("Title", "Artist"),
    "movie": ("Title", "Director"),
    "tv": ("Title", "Director"),
}
# "人"字段
PERSON_COL = {
    "music": "Artist",
    "video_music": "Artist",
    "movie": "Director",
    "tv": "Director",
}

# 列表返回列（不带 Lyric，避免每页驮着一堆歌词）
LIST_COLS = {
    "music": "ID, Title, Artist, FirstLetter, MediaType, FileSize, Duration, PlayCount, IsActive",
    "video_music": "ID, Title, Artist, Category, FirstLetter, MediaType, FileSize, Duration, PlayCount, IsActive",
    "movie": "ID, Title, Director, Year, Genre, FirstLetter, MediaType, FileSize, Duration, PlayCount, IsActive",
    "tv": "ID, Title, Director, Season, Episode, EpisodeTitle, Year, Genre, FirstLetter, MediaType, FileSize, Duration, PlayCount, IsActive",
}

# 视频音乐的子分类（MusicVideoFiles.Category）
MV_CATEGORY = {"mv": "MV", "live": "现场", "concert": "演唱会", "karaoke": "卡拉OK"}

# 字段长度上限（严格模式下超长会 1406 报错）
FIELD_LIMIT = {
    "Title": 200,
    "Artist": 200,
    "Director": 200,
    "FirstLetter": 10,
    "FilePath": 500,
    "FileName": 300,
    "Instrument": 50,
    "Style": 50,
    "MD5Hash": 32,
    "Year": 10,
    "Genre": 100,
    "Season": 10,
    "Episode": 10,
    "EpisodeTitle": 200,
    "Category": 20,
}

MAX_CUSTOM_PLAYLISTS = 100
PLAYLIST_NAME_LIMIT = 40
MAX_LYRIC_CHARS = 200000
TMP_DIR_NAME = ".tmp"


# ---------------------------------------------------------------- 基础工具


def _norm_category(value, default="music"):
    v = str(value or "").strip()
    return v if v in CATEGORY_TABLE else default


def _allowed_ext(category):
    return ALLOWED_AUDIO if category == "music" else ALLOWED_VIDEO


def _to_int(value, default=0):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _strip_non_bmp(text):
    """Title/Artist/FilePath/FileName 是 utf8mb3 列，存不了 4 字节字符（emoji），
    严格模式下会报 1366，这里直接剔除。"""
    return "".join(ch for ch in str(text or "") if ord(ch) <= 0xFFFF)


def _clip(text, field):
    limit = FIELD_LIMIT.get(field)
    text = "" if text is None else str(text)
    return text[:limit] if limit else text


def _clean(text, field, default=""):
    text = _strip_non_bmp(text).strip()
    if not text:
        text = default
    return _clip(text, field)


def _table_columns(table):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT * FROM %s LIMIT 1" % table)
            return tuple(col[0] for col in cursor.description)
    except Exception:
        return ()


def _safe_filename_part(text, default="未知"):
    if not text:
        return default
    base = os.path.basename(_strip_non_bmp(text))
    from django.utils.text import get_valid_filename

    safe = get_valid_filename(base).strip(" .")
    if not safe or safe in (".", ".."):
        return default
    return _clip(safe, "FileName")


def _assert_under_media_base(path):
    base = os.path.abspath(MEDIA_MUSIC_DIR)
    target = os.path.abspath(path)
    return target == base or target.startswith(base + os.sep)


def _normalize_ext(filename):
    raw = os.path.splitext(filename or "")[1].lstrip(".").lower()
    return re.sub(r"[^a-z0-9]", "", raw)


def _md5_of(path, chunk_size=1024 * 1024):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk_size), b""):
            h.update(block)
    return h.hexdigest()


def _ensure_media_dir():
    """启动即校验目录可写，避免上传到一半才炸。"""
    os.makedirs(MEDIA_MUSIC_DIR, exist_ok=True)
    tmp = os.path.join(MEDIA_MUSIC_DIR, TMP_DIR_NAME)
    os.makedirs(tmp, exist_ok=True)
    if not os.access(tmp, os.W_OK):
        raise RuntimeError("媒体目录不可写: %s" % tmp)
    return tmp


def _new_tmp_path(ext):
    # 必须落在 MEDIA_MUSIC_DIR 同盘的 .tmp 下，跨文件系统 rename 会 EXDEV
    return os.path.join(_ensure_media_dir(), "%s.%s" % (uuid.uuid4().hex, ext or "bin"))


def _remove_quiet(path):
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except Exception:
        pass


def _first_letter(text):
    if not text:
        return "#"
    ch = text[0]
    if "a" <= ch.lower() <= "z":
        return ch.upper()
    if "0" <= ch <= "9":
        return "0-9"
    try:
        from pypinyin import lazy_pinyin

        py = lazy_pinyin(ch)
        if py and py[0]:
            first = py[0][0].upper()
            if "A" <= first <= "Z":
                return first
    except Exception:
        pass
    return "#"


def _row_dicts(cursor):
    cols = [d[0] for d in cursor.description]
    return [dict(zip(cols, r)) for r in cursor.fetchall()]


def _json_error(code, msg, status=200):
    return JsonResponse({"code": code, "msg": msg}, status=status)


# ---------------------------------------------------------------- 鉴权


def _orm_ready():
    return (
        MediaFavorite is not None
        and MediaPlaylist is not None
        and MediaPlaylistItem is not None
    )


def _not_ready():
    return JsonResponse(
        {
            "code": 500,
            "msg": "歌单功能未初始化：请把 models_playlist_append.py 追加到 models.py 并执行 migrate",
        },
        status=500,
    )


def _api_login_required(view):
    """未登录返回 body code=401（HTTP 200），避免触发全局 401 跳转。"""

    @functools.wraps(view)
    def wrapper(request, *args, **kwargs):
        user = getattr(request, "user", None)
        if not user or not getattr(user, "is_authenticated", False):
            # 注意：不能返回 HTTP 401。base.html 里的全局 axios 拦截器会把整页跳去 /login/，
            # 播放页是允许游客听的，所以用 200 + body 里的 code: 401。
            return JsonResponse({"code": 401, "msg": "请先登录"})
        return view(request, *args, **kwargs)

    return wrapper


# ---------------------------------------------------------------- 页面


def player_page(request):
    # 游客可听，歌单接口单独要求登录
    return render(request, "tools/media_player.html")


@login_required
def manage_page(request):
    return render(request, "tools/media_manage.html")


@login_required
def lyric_editor_page(request):
    return render(request, "tools/lyric_editor.html")


# ---------------------------------------------------------------- 媒体库


def list_api(request):
    """媒体列表。

    电视剧（category=tv）默认按「剧」聚合返回，一页是若干部剧而不是若干集：
      - group=1（默认）：返回剧目行（Title/Year/EpisodeCount/FirstID...），total 是剧的部数
      - group=0 + series=<剧名>[&year=<年份>]：返回该剧的分集明细
    其它分类行为不变。
    """
    category = _norm_category(request.GET.get("category"))
    table = CATEGORY_TABLE[category]
    letter = (request.GET.get("letter") or "").strip()
    keyword = (request.GET.get("keyword") or "").strip()
    instrument = (request.GET.get("instrument") or "").strip()
    style = (request.GET.get("style") or "").strip()
    series = (request.GET.get("series") or "").strip()
    series_year = (request.GET.get("year") or "").strip()
    page = max(1, _to_int(request.GET.get("page"), 1))
    page_size = min(max(_to_int(request.GET.get("pageSize"), 20), 1), 500)
    # 只有显式 group=1 才聚合，避免管理页等其它调用方拿到剧目行
    group_flag = (request.GET.get("group") or "0").strip()
    tv_grouped = category == "tv" and group_flag == "1" and not series

    clauses = ["IsActive = 1"]
    params = []
    if series:
        clauses.append("Title = %s")
        params.append(series)
        if series_year:
            clauses.append("IFNULL(Year, '') = %s")
            params.append(series_year)
    if letter:
        clauses.append("FirstLetter = %s")
        params.append(letter)
    if keyword:
        scols = SEARCH_COLS[category]
        clauses.append("(" + " OR ".join("%s LIKE %%s" % c for c in scols) + ")")
        params.extend(["%%%s%%" % keyword] * len(scols))
    if instrument and category == "music":
        clauses.append("Instrument = %s")
        params.append(instrument)
    if style and category == "music":
        clauses.append("Style = %s")
        params.append(style)
    where = " WHERE " + " AND ".join(clauses)
    fav = (
        _fav_ids(getattr(request.user, "pk", None))
        if getattr(request.user, "is_authenticated", False)
        else {}
    )

    if tv_grouped:
        # 按剧聚合：同一 Title + Year 视为同一部剧，total 是部数
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT COUNT(*) FROM (SELECT 1 FROM TvFiles%s"
                " GROUP BY Title, IFNULL(Year, '')) AS g" % where,
                params,
            )
            total = cursor.fetchone()[0] or 0
            cursor.execute(
                "SELECT MIN(ID) AS FirstID, Title, IFNULL(Year, '') AS Year,"
                " IFNULL(MAX(Genre), '') AS Genre, IFNULL(MAX(Director), '') AS Director,"
                " COUNT(*) AS EpisodeCount,"
                " SUM(CASE WHEN IFNULL(Season, '') <> '' THEN 1 ELSE 0 END) AS SeasonFilled,"
                " COUNT(DISTINCT IFNULL(Season, '')) AS SeasonCount"
                " FROM TvFiles%s GROUP BY Title, IFNULL(Year, '')"
                " ORDER BY MIN(FirstLetter), Title, IFNULL(Year, '') LIMIT %%s OFFSET %%s"
                % (where,),
                params + [page_size, (page - 1) * page_size],
            )
            rows = _row_dicts(cursor)
        for row in rows:
            row["Category"] = "tv"
            row["Key"] = "%s||%s" % (row.get("Title") or "", row.get("Year") or "")
            row["IsGroup"] = 1
            row["IsFav"] = 0
            if not row.get("SeasonFilled"):
                row["SeasonCount"] = 0
        return JsonResponse({"code": 0, "data": rows, "total": total, "grouped": 1})

    order = "FirstLetter, Title"
    if category == "tv" and series:
        # 分集按季/集号数字序，Season/Episode 存的是字符串，必须 CAST
        order = (
            "CAST(NULLIF(Season, '') AS UNSIGNED),"
            " CAST(NULLIF(Episode, '') AS UNSIGNED), Title, ID"
        )

    with connection.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM %s%s" % (table, where), params)
        total = cursor.fetchone()[0] or 0
        cursor.execute(
            "SELECT %s FROM %s%s ORDER BY %s LIMIT %%s OFFSET %%s"
            % (LIST_COLS[category], table, where, order),
            params + [page_size, (page - 1) * page_size],
        )
        rows = _row_dicts(cursor)

    for row in rows:
        row["Category"] = category
        row["IsFav"] = 1 if row.get("ID") in fav.get(category, ()) else 0
    return JsonResponse({"code": 0, "data": rows, "total": total})


def detail_api(request):
    file_id = _to_int(request.GET.get("id"))
    category = _norm_category(request.GET.get("category"))
    if not file_id:
        return _json_error(400, "缺少ID")

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT * FROM %s WHERE ID = %%s" % CATEGORY_TABLE[category], (file_id,)
        )
        row = cursor.fetchone()
        if not row:
            return _json_error(404, "记录不存在")
        data = dict(zip([d[0] for d in cursor.description], row))

    data["Category"] = category
    return JsonResponse({"code": 0, "data": data})


def play_api(request):
    file_id = _to_int(request.GET.get("id"))
    category = _norm_category(request.GET.get("category"))
    if not file_id:
        raise Http404

    table = CATEGORY_TABLE[category]
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT * FROM %s WHERE ID = %%s AND IsActive = 1" % table, (file_id,)
        )
        row = cursor.fetchone()
        if not row:
            raise Http404
        data = dict(zip([d[0] for d in cursor.description], row))
        cursor.execute(
            "UPDATE %s SET PlayCount = PlayCount + 1 WHERE ID = %%s" % table, (file_id,)
        )

    relative = (data.get("FilePath") or "").replace("\\", "/").lstrip("/")
    full_path = os.path.join(MEDIA_MUSIC_DIR, relative)
    if (
        not relative
        or not _assert_under_media_base(full_path)
        or not os.path.exists(full_path)
    ):
        raise Http404

    filename = data.get("FileName") or os.path.basename(full_path)
    is_download = request.GET.get("download") == "1"

    # ===== 快路径：nginx 直发，Python 不碰字节 =====
    accel = getattr(settings, "MEDIA_X_ACCEL_PREFIX", "") or ""
    if accel:
        rel_url = quote(relative, safe="/")
        if is_download:
            dl = getattr(settings, "MEDIA_X_ACCEL_DL_PREFIX", "") or accel
            target = "%s%s?fn=%s" % (dl, rel_url, quote(str(filename)))
        else:
            target = accel + rel_url
        resp = HttpResponse(status=200)
        resp["X-Accel-Redirect"] = target
        return resp

    # ===== 慢路径：没有 nginx 时退回 Python 流 =====
    ext = (data.get("MediaType") or "").lower()
    if not ext:
        ext = os.path.splitext(relative)[1].lstrip(".").lower()

    content_type = mimetypes.guess_type(full_path)[0]
    if not content_type:
        if ext in ALLOWED_AUDIO:
            content_type = "audio/%s" % ext
        elif ext in ALLOWED_VIDEO:
            content_type = "video/%s" % ext
        else:
            content_type = "application/octet-stream"

    disposition = "%s; filename*=UTF-8''%s" % (
        "attachment" if is_download else "inline",
        quote(str(filename)),
    )

    file_size = os.path.getsize(full_path)
    range_header = request.META.get("HTTP_RANGE", "").strip()

    if range_header:
        m = re.search(r"bytes\s*=\s*(\d+)\s*-\s*(\d*)", range_header)
        if m:
            start = int(m.group(1))
            if start >= file_size:
                resp = HttpResponse(status=416)
                resp["Content-Range"] = "bytes */%d" % file_size
                return resp
            if m.group(2):
                end = min(int(m.group(2)), file_size - 1)
            else:
                end = min(start + FALLBACK_OPEN_RANGE_MAX - 1, file_size - 1)
            length = end - start + 1

            def file_iterator(path, offset, length_, chunk_size=65536):
                with open(path, "rb") as f:
                    f.seek(offset)
                    remaining = length_
                    while remaining > 0:
                        chunk = f.read(min(chunk_size, remaining))
                        if not chunk:
                            break
                        remaining -= len(chunk)
                        yield chunk

            resp = StreamingHttpResponse(
                file_iterator(full_path, start, length),
                status=206,
                content_type=content_type,
            )
            resp["Content-Range"] = "bytes %d-%d/%d" % (start, end, file_size)
            resp["Content-Length"] = str(length)
            resp["Accept-Ranges"] = "bytes"
            resp["Content-Disposition"] = disposition
            return resp

    resp = FileResponse(open(full_path, "rb"), content_type=content_type)
    resp["Content-Length"] = str(file_size)
    resp["Accept-Ranges"] = "bytes"
    resp["Content-Disposition"] = disposition
    return resp


@login_required
@csrf_exempt
def upload_api(request):
    if request.method != "POST":
        return _json_error(405, "请求方式错误")

    uploaded = request.FILES.get("file")
    category = _norm_category(request.POST.get("category"))
    if not uploaded:
        return _json_error(400, "请选择文件")

    ext = _normalize_ext(uploaded.name)
    if not ext:
        return _json_error(400, "无法识别文件扩展名")
    if ext not in _allowed_ext(category):
        return _json_error(
            400, "「%s」分类不支持 .%s 格式" % (CATEGORY_NAME[category], ext)
        )

    max_size = getattr(settings, "MEDIA_MAX_UPLOAD_SIZE", 0)
    if max_size and getattr(uploaded, "size", 0) > max_size:
        return _json_error(400, "文件超过大小限制")

    tmp_path = _new_tmp_path(ext)
    try:
        with open(tmp_path, "wb+") as f:
            for chunk in uploaded.chunks():
                f.write(chunk)
    except Exception:
        _remove_quiet(tmp_path)
        return _json_error(500, "文件写入失败，请检查 /mnt/media 权限")

    md5_value = _md5_of(tmp_path)[:32]
    table = CATEGORY_TABLE[category]

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT ID FROM %s WHERE MD5Hash = %%s AND MD5Hash <> '' AND IsActive = 1"
            % table,
            (md5_value,),
        )
        if cursor.fetchone():
            _remove_quiet(tmp_path)
            return _json_error(400, "文件已存在")

    title = (request.POST.get("title") or "").strip()
    artist = (request.POST.get("artist") or "").strip()

    # 音频/视频音乐读 ID3 补标签
    if category in ("music", "video_music") and (not title or not artist):
        try:
            from mutagen.id3 import ID3

            tags = ID3(tmp_path)
            if not title:
                t = tags.get("TIT2")
                if t:
                    title = str(t.text[0]) if hasattr(t, "text") else str(t)
            if not artist:
                a = tags.get("TPE1")
                if a:
                    artist = str(a.text[0]) if hasattr(a, "text") else str(a)
        except Exception:
            try:
                from mutagen.easyid3 import EasyID3

                easy = EasyID3(tmp_path)
                title = title or (easy.get("title") or [""])[0]
                artist = artist or (easy.get("artist") or [""])[0]
            except Exception:
                pass

    name_no_ext = os.path.splitext(uploaded.name)[0]
    if " - " in name_no_ext and category in ("music", "video_music"):
        parts = name_no_ext.split(" - ", 1)
        artist = artist or parts[0].strip()
        title = title or parts[1].strip()

    title = _clean(title or name_no_ext, "Title", "untitled")
    artist = _clean(
        artist, "Artist", "未知歌手" if category in ("music", "video_music") else "未知"
    )

    letter_source = artist if category in ("music", "video_music") else title
    first_letter = _first_letter(letter_source)

    if category in ("music", "video_music"):
        dir_path = os.path.join(MEDIA_MUSIC_DIR, ext, first_letter, artist)
    elif category == "movie":
        dir_path = os.path.join(MEDIA_MUSIC_DIR, ext, first_letter)
    else:
        dir_path = os.path.join(MEDIA_MUSIC_DIR, ext, first_letter, title)
    os.makedirs(dir_path, exist_ok=True)

    file_name = "%s.%s" % (title, ext)
    full_path = os.path.join(dir_path, file_name)
    if not _assert_under_media_base(full_path):
        _remove_quiet(tmp_path)
        return _json_error(400, "非法文件名")

    if os.path.exists(full_path):
        i = 1
        while os.path.exists(os.path.join(dir_path, "%s_%d.%s" % (title, i, ext))):
            i += 1
        file_name = "%s_%d.%s" % (title, i, ext)
        full_path = os.path.join(dir_path, file_name)

    os.rename(tmp_path, full_path)
    file_size = os.path.getsize(full_path)

    duration = 0
    bitrate = 0
    try:
        from mutagen import File as MutagenFile

        audio = MutagenFile(full_path)
        if audio and getattr(audio, "info", None) is not None:
            duration = int(getattr(audio.info, "length", 0) or 0)
            bitrate = int((getattr(audio.info, "bitrate", 0) or 0) // 1000)
    except Exception:
        pass

    is_faststart = 0
    if category in ("movie", "tv", "video_music") and ext in ALLOWED_VIDEO:
        try:
            import subprocess

            fast_path = full_path + ".fast"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    full_path,
                    "-c",
                    "copy",
                    "-movflags",
                    "+faststart",
                    fast_path,
                ],
                check=True,
                capture_output=True,
                timeout=120,
            )
            if os.path.exists(fast_path):
                os.replace(fast_path, full_path)
                is_faststart = 1
        except Exception as e:
            print("faststart 转换失败: %s" % e)

    relative_path = os.path.relpath(full_path, MEDIA_MUSIC_DIR)
    if len(relative_path) > FIELD_LIMIT["FilePath"]:
        _remove_quiet(full_path)
        return _json_error(400, "文件路径过长（超过 500 字符），请缩短标题或歌手名")

    try:
        with connection.cursor() as cursor:
            if category == "music":
                cursor.execute(
                    """INSERT INTO MusicFiles
                       (Title, Artist, FirstLetter, FilePath, FileName, MediaType,
                        FileSize, Duration, BitRate, Instrument, Style, MD5Hash, IsActive)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1)""",
                    (
                        title,
                        artist,
                        first_letter,
                        relative_path,
                        file_name,
                        ext,
                        file_size,
                        duration,
                        bitrate,
                        _clip(
                            (request.POST.get("instrument") or "").strip(), "Instrument"
                        ),
                        _clip((request.POST.get("style") or "").strip(), "Style"),
                        md5_value,
                    ),
                )
            elif category == "video_music":
                mv_cat = (request.POST.get("mv_category") or "mv").strip()
                if mv_cat not in MV_CATEGORY:
                    mv_cat = "mv"
                cursor.execute(
                    """INSERT INTO MusicVideoFiles
                       (Title, Artist, FirstLetter, FilePath, FileName, MediaType,
                        FileSize, Duration, MD5Hash, IsActive, Category)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,1,%s)""",
                    (
                        title,
                        artist,
                        first_letter,
                        relative_path,
                        file_name,
                        ext,
                        file_size,
                        duration,
                        md5_value,
                        mv_cat,
                    ),
                )
            elif category == "movie":
                cursor.execute(
                    """INSERT INTO MovieFiles
                       (Title, Director, FirstLetter, FilePath, FileName, MediaType,
                        FileSize, Duration, Year, Genre, MD5Hash, IsActive, IsFastStart)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1,%s)""",
                    (
                        title,
                        artist,
                        first_letter,
                        relative_path,
                        file_name,
                        ext,
                        file_size,
                        duration,
                        _clip((request.POST.get("year") or "").strip(), "Year"),
                        _clip((request.POST.get("genre") or "").strip(), "Genre"),
                        md5_value,
                        is_faststart,
                    ),
                )
            else:
                cursor.execute(
                    """INSERT INTO TvFiles
                       (Title, Director, Season, Episode, EpisodeTitle, FirstLetter,
                        FilePath, FileName, MediaType, FileSize, Duration, Year, Genre,
                        MD5Hash, IsActive, IsFastStart)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1,%s)""",
                    (
                        title,
                        artist,
                        _clip((request.POST.get("season") or "").strip(), "Season"),
                        _clip((request.POST.get("episode") or "").strip(), "Episode"),
                        _clip(
                            (request.POST.get("episode_title") or "").strip(),
                            "EpisodeTitle",
                        ),
                        first_letter,
                        relative_path,
                        file_name,
                        ext,
                        file_size,
                        duration,
                        _clip((request.POST.get("year") or "").strip(), "Year"),
                        _clip((request.POST.get("genre") or "").strip(), "Genre"),
                        md5_value,
                        is_faststart,
                    ),
                )
    except Exception as e:
        _remove_quiet(full_path)
        return _json_error(500, "入库失败: %s" % e)

    return JsonResponse({"code": 0, "msg": "上传成功"})


@login_required
@csrf_exempt
def delete_api(request):
    if request.method != "POST":
        return _json_error(405, "请求方式错误")
    try:
        payload = json.loads(request.body)
    except Exception:
        return _json_error(400, "参数错误")

    file_id = _to_int(payload.get("id"))
    category = _norm_category(payload.get("category"))
    if not file_id:
        return _json_error(400, "缺少ID")

    table = CATEGORY_TABLE[category]
    with connection.cursor() as cursor:
        cursor.execute("SELECT FilePath FROM %s WHERE ID = %%s" % table, (file_id,))
        row = cursor.fetchone()
        if row and row[0]:
            full_path = os.path.join(MEDIA_MUSIC_DIR, row[0])
            if _assert_under_media_base(full_path):
                _remove_quiet(full_path)
        cursor.execute("DELETE FROM %s WHERE ID = %%s" % table, (file_id,))

    # 连带清掉收藏与歌单里的悬空引用
    try:
        MediaFavorite.objects.filter(category=category, media_id=file_id).delete()
        MediaPlaylistItem.objects.filter(category=category, media_id=file_id).delete()
    except Exception:
        pass

    return JsonResponse({"code": 0, "msg": "删除成功"})


def letters_api(request):
    category = _norm_category(request.GET.get("category"))
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT DISTINCT FirstLetter FROM %s WHERE IsActive = 1 ORDER BY FirstLetter"
            % CATEGORY_TABLE[category]
        )
        letters = [r[0] for r in cursor.fetchall() if r[0]]
    return JsonResponse({"code": 0, "data": letters})


def instruments_api(request):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT DISTINCT Instrument FROM MusicFiles "
            "WHERE IsActive = 1 AND Instrument IS NOT NULL AND Instrument <> '' ORDER BY Instrument"
        )
        return JsonResponse({"code": 0, "data": [r[0] for r in cursor.fetchall()]})


def styles_api(request):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT DISTINCT Style FROM MusicFiles "
            "WHERE IsActive = 1 AND Style IS NOT NULL AND Style <> '' ORDER BY Style"
        )
        return JsonResponse({"code": 0, "data": [r[0] for r in cursor.fetchall()]})


@login_required
@csrf_exempt
def edit_api(request):
    if request.method != "POST":
        return _json_error(405, "请求方式错误")

    file_id = _to_int(request.POST.get("id"))
    category = _norm_category(request.POST.get("category"))
    title = (request.POST.get("title") or "").strip()
    artist = (request.POST.get("artist") or "").strip()

    if not file_id:
        return _json_error(400, "缺少ID")
    if not title:
        return _json_error(400, "标题不能为空")

    title = _clean(title, "Title", "untitled")
    artist = _clean(
        artist, "Artist", "未知歌手" if category in ("music", "video_music") else "未知"
    )

    table = CATEGORY_TABLE[category]
    with connection.cursor() as cursor:
        cursor.execute("SELECT * FROM %s WHERE ID = %%s" % table, (file_id,))
        row = cursor.fetchone()
        if not row:
            return _json_error(404, "记录不存在")
        data = dict(zip([d[0] for d in cursor.description], row))

        old_relative = data.get("FilePath") or ""
        ext = re.sub(r"[^a-z0-9]", "", (data.get("MediaType") or "").lower())
        if not ext:
            ext = os.path.splitext(old_relative)[1].lstrip(".").lower()
        if not ext:
            return _json_error(400, "记录扩展名非法")

        old_full = os.path.join(MEDIA_MUSIC_DIR, old_relative)
        old_name = data.get("FileName") or os.path.basename(old_relative)

        letter_source = artist if category in ("music", "video_music") else title
        first_letter = _first_letter(letter_source)

        if category in ("music", "video_music"):
            new_dir = os.path.join(MEDIA_MUSIC_DIR, ext, first_letter, artist)
        elif category == "movie":
            new_dir = os.path.join(MEDIA_MUSIC_DIR, ext, first_letter)
        else:
            new_dir = os.path.join(MEDIA_MUSIC_DIR, ext, first_letter, title)

        new_name = "%s.%s" % (title, ext)
        new_full = os.path.join(new_dir, new_name)
        if not _assert_under_media_base(new_full):
            return _json_error(400, "非法文件名")

        old_exists = os.path.exists(old_full)
        if old_exists and old_full != new_full:
            os.makedirs(new_dir, exist_ok=True)
            if os.path.exists(new_full):
                i = 1
                while os.path.exists(
                    os.path.join(new_dir, "%s_%d.%s" % (title, i, ext))
                ):
                    i += 1
                new_name = "%s_%d.%s" % (title, i, ext)
                new_full = os.path.join(new_dir, new_name)
            try:
                os.rename(old_full, new_full)
            except Exception:
                # 移动失败就保原文件，绝不丢数据
                new_full = old_full
                new_name = old_name

        new_relative = os.path.relpath(new_full, MEDIA_MUSIC_DIR)
        if len(new_relative) > FIELD_LIMIT["FilePath"]:
            return _json_error(400, "目标路径超过 500 字符，请缩短标题或歌手名")

        if category == "music":
            cursor.execute(
                """UPDATE MusicFiles SET Title=%s, Artist=%s, FirstLetter=%s, FilePath=%s,
                   FileName=%s, Instrument=%s, Style=%s WHERE ID=%s""",
                (
                    title,
                    artist,
                    first_letter,
                    new_relative,
                    new_name,
                    _clip((request.POST.get("instrument") or "").strip(), "Instrument"),
                    _clip((request.POST.get("style") or "").strip(), "Style"),
                    file_id,
                ),
            )
        elif category == "video_music":
            mv_cat = (request.POST.get("mv_category") or "mv").strip()
            if mv_cat not in MV_CATEGORY:
                mv_cat = "mv"
            cursor.execute(
                """UPDATE MusicVideoFiles SET Title=%s, Artist=%s, FirstLetter=%s,
                   FilePath=%s, FileName=%s, Category=%s WHERE ID=%s""",
                (title, artist, first_letter, new_relative, new_name, mv_cat, file_id),
            )
        elif category == "movie":
            cursor.execute(
                """UPDATE MovieFiles SET Title=%s, Director=%s, FirstLetter=%s, FilePath=%s,
                   FileName=%s, Year=%s, Genre=%s WHERE ID=%s""",
                (
                    title,
                    artist,
                    first_letter,
                    new_relative,
                    new_name,
                    _clip((request.POST.get("year") or "").strip(), "Year"),
                    _clip((request.POST.get("genre") or "").strip(), "Genre"),
                    file_id,
                ),
            )
        else:
            cursor.execute(
                """UPDATE TvFiles SET Title=%s, Director=%s, Season=%s, Episode=%s,
                   EpisodeTitle=%s, FirstLetter=%s, FilePath=%s, FileName=%s, Year=%s, Genre=%s
                   WHERE ID=%s""",
                (
                    title,
                    artist,
                    _clip((request.POST.get("season") or "").strip(), "Season"),
                    _clip((request.POST.get("episode") or "").strip(), "Episode"),
                    _clip(
                        (request.POST.get("episode_title") or "").strip(),
                        "EpisodeTitle",
                    ),
                    first_letter,
                    new_relative,
                    new_name,
                    _clip((request.POST.get("year") or "").strip(), "Year"),
                    _clip((request.POST.get("genre") or "").strip(), "Genre"),
                    file_id,
                ),
            )

    return JsonResponse({"code": 0, "msg": "保存成功"})


def cover_api(request):
    file_id = _to_int(request.GET.get("id"))
    if not file_id:
        raise Http404

    category = _norm_category(request.GET.get("category"))
    if category != "music":
        return _cover_placeholder()

    with connection.cursor() as cursor:
        cursor.execute("SELECT FilePath FROM MusicFiles WHERE ID = %s", (file_id,))
        row = cursor.fetchone()
        if not row:
            raise Http404
        full_path = os.path.join(MEDIA_MUSIC_DIR, row[0])
        if not _assert_under_media_base(full_path) or not os.path.exists(full_path):
            raise Http404

    try:
        from mutagen.id3 import ID3

        tags = ID3(full_path)
        for key in tags.keys():
            if key.startswith("APIC"):
                resp = HttpResponse(
                    tags[key].data, content_type=tags[key].mime or "image/jpeg"
                )
                resp["Cache-Control"] = "public, max-age=86400"
                return resp
    except Exception:
        pass

    return _cover_placeholder()


def _cover_placeholder():
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200" viewBox="0 0 200 200">'
        '<rect fill="#2a2a4a" width="200" height="200"/>'
        '<text fill="#8a8aa8" x="100" y="120" text-anchor="middle" font-size="56">\U0001f3b5</text>'
        "</svg>"
    )
    resp = HttpResponse(svg, content_type="image/svg+xml")
    resp["Cache-Control"] = "public, max-age=86400"
    return resp


# ---------------------------------------------------------------- 歌词

_TAG_RE = re.compile(r"\[(\d{1,3}):(\d{1,2}(?:\.\d+)?)\]")


def parse_lrc(text):
    """支持一行多个时间标签，兼容 CRLF / BOM。"""
    lines = []
    for raw in str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.strip().lstrip("\ufeff")
        tags = _TAG_RE.findall(line)
        if not tags:
            continue
        content = _TAG_RE.sub("", line).strip()
        for minute, second in tags:
            try:
                t = int(minute) * 60 + float(second)
            except ValueError:
                continue
            lines.append({"time": round(t, 2), "text": content})
    lines.sort(key=lambda x: x["time"])
    return lines


def lyric_api(request):
    file_id = _to_int(request.GET.get("id"))
    if not file_id:
        raise Http404
    category = _norm_category(request.GET.get("category"))
    if category != "music":
        return JsonResponse({"code": 0, "type": "none", "data": ""})

    with connection.cursor() as cursor:
        cursor.execute("SELECT Lyric FROM MusicFiles WHERE ID = %s", (file_id,))
        row = cursor.fetchone()
        if not row or not row[0]:
            return JsonResponse({"code": 0, "type": "none", "data": ""})

    return JsonResponse({"code": 0, "type": "lrc", "data": parse_lrc(row[0])})


@login_required
@csrf_exempt
def save_lyric_api(request):
    if request.method != "POST":
        return _json_error(405, "请求方式错误")
    try:
        payload = json.loads(request.body)
    except Exception:
        return _json_error(400, "参数错误")

    file_id = _to_int(payload.get("id"))
    lyric = payload.get("lyric") or ""
    if not file_id:
        return _json_error(400, "缺少ID")
    if not isinstance(lyric, str):
        return _json_error(400, "歌词格式错误")
    if len(lyric) > MAX_LYRIC_CHARS:
        return _json_error(400, "歌词过长")

    with connection.cursor() as cursor:
        cursor.execute("SELECT ID FROM MusicFiles WHERE ID = %s", (file_id,))
        if not cursor.fetchone():
            return _json_error(404, "歌曲不存在")
        cursor.execute(
            "UPDATE MusicFiles SET Lyric = %s WHERE ID = %s", (lyric, file_id)
        )

    return JsonResponse({"code": 0, "msg": "保存成功"})


# ---------------------------------------------------------------- 歌单/收藏（ORM）


def _fav_ids(user_id):
    if not user_id or not _orm_ready():
        return {}
    result = {}
    try:
        for category, media_id in MediaFavorite.objects.filter(
            user_id=user_id
        ).values_list("category", "media_id"):
            result.setdefault(category, set()).add(media_id)
    except Exception:
        return {}
    return result


def _fav_count(user_id):
    if not _orm_ready():
        return 0
    try:
        return MediaFavorite.objects.filter(user_id=user_id).count()
    except Exception:
        return 0


def _fetch_media(ids_by_category):
    """ids_by_category: {category: [id, ...]} -> {(category, id): row dict}"""
    result = {}
    with connection.cursor() as cursor:
        for category, ids in ids_by_category.items():
            table = CATEGORY_TABLE.get(category)
            if not table or not ids:
                continue
            ph = ", ".join(["%s"] * len(ids))
            cursor.execute("SELECT * FROM %s WHERE ID IN (%s)" % (table, ph), list(ids))
            for d in _row_dicts(cursor):
                if not d.get("IsActive", 1):
                    continue
                d["Category"] = category
                result[(category, d["ID"])] = d
    return result


def _with_fav_flags(rows, user_id):
    fav = _fav_ids(user_id) if user_id else {}
    for row in rows:
        row["IsFav"] = (
            1 if row.get("ID") in fav.get(row.get("Category") or "", ()) else 0
        )
    return rows


@_api_login_required
def playlists_api(request):
    """我的歌单 + 收藏数量"""
    if not _orm_ready():
        return _not_ready()
    user = request.user
    qs = (
        MediaPlaylist.objects.filter(user=user)
        .annotate(item_count=Count("items"))
        .order_by("sort", "id")
    )
    data = [
        {
            "ID": p.id,
            "Name": p.name,
            "Sort": p.sort,
            "ItemCount": p.item_count,
        }
        for p in qs
    ]
    return JsonResponse(
        {"code": 0, "data": data, "favorite_count": _fav_count(user.pk)}
    )


@_api_login_required
@csrf_exempt
def playlist_create_api(request):
    if not _orm_ready():
        return _not_ready()
    if request.method != "POST":
        return _json_error(405, "请求方式错误")
    try:
        payload = json.loads(request.body)
    except Exception:
        return _json_error(400, "参数错误")

    name = (payload.get("name") or "").strip()
    if not name:
        return _json_error(400, "歌单名不能为空")
    if len(name) > PLAYLIST_NAME_LIMIT:
        return _json_error(400, "歌单名最多 %d 个字" % PLAYLIST_NAME_LIMIT)
    if name == "我喜欢":
        return _json_error(400, "「我喜欢」是收藏的固定名字，换一个吧")

    user = request.user
    if MediaPlaylist.objects.filter(user=user).count() >= MAX_CUSTOM_PLAYLISTS:
        return _json_error(400, "歌单数量已达上限 %d 个" % MAX_CUSTOM_PLAYLISTS)
    if MediaPlaylist.objects.filter(user=user, name=name).exists():
        return _json_error(400, "已存在同名歌单")

    max_sort = (
        MediaPlaylist.objects.filter(user=user).aggregate(m=Max("sort"))["m"] or 0
    ) + 1
    try:
        obj = MediaPlaylist.objects.create(user=user, name=name, sort=max_sort)
    except IntegrityError:
        return _json_error(400, "已存在同名歌单")

    return JsonResponse(
        {"code": 0, "msg": "创建成功", "data": {"ID": obj.id, "Name": obj.name}}
    )


@_api_login_required
@csrf_exempt
def playlist_rename_api(request):
    if not _orm_ready():
        return _not_ready()
    if request.method != "POST":
        return _json_error(405, "请求方式错误")
    try:
        payload = json.loads(request.body)
    except Exception:
        return _json_error(400, "参数错误")

    playlist_id = _to_int(payload.get("id"))
    name = (payload.get("name") or "").strip()
    if not playlist_id:
        return _json_error(400, "缺少歌单ID")
    if not name or len(name) > PLAYLIST_NAME_LIMIT:
        return _json_error(400, "歌单名不合法")

    user = request.user
    obj = MediaPlaylist.objects.filter(user=user, id=playlist_id).first()
    if not obj:
        return _json_error(404, "歌单不存在")
    if (
        MediaPlaylist.objects.filter(user=user, name=name)
        .exclude(id=playlist_id)
        .exists()
    ):
        return _json_error(400, "已存在同名歌单")

    obj.name = name
    obj.save(update_fields=["name", "updated_at"])
    return JsonResponse({"code": 0, "msg": "已重命名"})


@_api_login_required
@csrf_exempt
def playlist_delete_api(request):
    if not _orm_ready():
        return _not_ready()
    if request.method != "POST":
        return _json_error(405, "请求方式错误")
    try:
        payload = json.loads(request.body)
    except Exception:
        return _json_error(400, "参数错误")

    playlist_id = _to_int(payload.get("id"))
    if not playlist_id:
        return _json_error(400, "缺少歌单ID")

    obj = MediaPlaylist.objects.filter(user=request.user, id=playlist_id).first()
    if not obj:
        return _json_error(404, "歌单不存在")
    obj.delete()  # 条目由 FK CASCADE 一起删
    return JsonResponse({"code": 0, "msg": "已删除"})


def _add_to_favorite(user, category, media_id):
    MediaFavorite.objects.get_or_create(user=user, category=category, media_id=media_id)


@_api_login_required
@csrf_exempt
def playlist_add_api(request):
    if not _orm_ready():
        return _not_ready()
    if request.method != "POST":
        return _json_error(405, "请求方式错误")
    try:
        payload = json.loads(request.body)
    except Exception:
        return _json_error(400, "参数错误")

    media_id = _to_int(payload.get("media_id"))
    category = _norm_category(payload.get("category"))
    raw_playlist = payload.get("playlist_id")
    if not media_id:
        return _json_error(400, "缺少媒体ID")

    # 媒体必须真实存在
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT ID FROM %s WHERE ID = %%s" % CATEGORY_TABLE[category], (media_id,)
        )
        if not cursor.fetchone():
            return _json_error(404, "媒体不存在，可能已被删除")

    user = request.user
    if raw_playlist in (None, "", "fav", "favorite"):
        _add_to_favorite(user, category, media_id)
        return JsonResponse(
            {"code": 0, "msg": "已收藏", "data": {"playlist_id": "fav", "existed": 0}}
        )

    playlist_id = _to_int(raw_playlist)
    obj = MediaPlaylist.objects.filter(user=user, id=playlist_id).first()
    if not obj:
        return _json_error(404, "歌单不存在")

    if MediaPlaylistItem.objects.filter(
        playlist=obj, category=category, media_id=media_id
    ).exists():
        return JsonResponse(
            {
                "code": 0,
                "msg": "已在歌单中",
                "data": {"playlist_id": obj.id, "existed": 1},
            }
        )

    max_sort = (
        MediaPlaylistItem.objects.filter(playlist=obj).aggregate(m=Max("sort"))["m"]
        or 0
    ) + 1
    MediaPlaylistItem.objects.create(
        playlist=obj, category=category, media_id=media_id, sort=max_sort
    )
    return JsonResponse(
        {"code": 0, "msg": "已加入", "data": {"playlist_id": obj.id, "existed": 0}}
    )


@_api_login_required
@csrf_exempt
def playlist_remove_api(request):
    if not _orm_ready():
        return _not_ready()
    if request.method != "POST":
        return _json_error(405, "请求方式错误")
    try:
        payload = json.loads(request.body)
    except Exception:
        return _json_error(400, "参数错误")

    media_id = _to_int(payload.get("media_id"))
    category = _norm_category(payload.get("category"))
    raw_playlist = payload.get("playlist_id")
    if not media_id:
        return _json_error(400, "缺少媒体ID")

    user = request.user
    if raw_playlist in (None, "", "fav", "favorite"):
        MediaFavorite.objects.filter(
            user=user, category=category, media_id=media_id
        ).delete()
        return JsonResponse({"code": 0, "msg": "已取消收藏"})

    playlist_id = _to_int(raw_playlist)
    obj = MediaPlaylist.objects.filter(user=user, id=playlist_id).first()
    if not obj:
        return _json_error(404, "歌单不存在")

    MediaPlaylistItem.objects.filter(
        playlist=obj, category=category, media_id=media_id
    ).delete()
    return JsonResponse({"code": 0, "msg": "已移除"})


@_api_login_required
@csrf_exempt
def favorite_api(request):
    """action: add / remove / toggle"""
    if request.method != "POST":
        return _json_error(405, "请求方式错误")
    try:
        payload = json.loads(request.body)
    except Exception:
        return _json_error(400, "参数错误")

    media_id = _to_int(payload.get("media_id"))
    category = _norm_category(payload.get("category"))
    action = (payload.get("action") or "toggle").strip()
    if not media_id:
        return _json_error(400, "缺少媒体ID")

    user = request.user
    existed = MediaFavorite.objects.filter(
        user=user, category=category, media_id=media_id
    ).exists()

    if action == "remove" or (action == "toggle" and existed):
        MediaFavorite.objects.filter(
            user=user, category=category, media_id=media_id
        ).delete()
        is_fav = 0
    else:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT ID FROM %s WHERE ID = %%s" % CATEGORY_TABLE[category],
                (media_id,),
            )
            if not cursor.fetchone():
                return _json_error(404, "媒体不存在，可能已被删除")
        if not existed:
            _add_to_favorite(user, category, media_id)
        is_fav = 1

    return JsonResponse(
        {
            "code": 0,
            "msg": "已收藏" if is_fav else "已取消收藏",
            "data": {"is_fav": is_fav, "favorite_count": _fav_count(user.pk)},
        }
    )


def _collect_rows(user, entries, playlist=None):
    """entries: [(category, media_id), ...] 按顺序取详情。

    playlist=None 表示「我喜欢」，否则为 MediaPlaylist 实例；
    悬空条目只从当前容器里清，不动别的歌单。
    """
    grouped = {}
    for category, media_id in entries:
        if category in CATEGORY_TABLE:
            grouped.setdefault(category, []).append(media_id)
    media_map = _fetch_media(grouped)

    rows, dangling = [], []
    for category, media_id in entries:
        media = media_map.get((category, media_id))
        if media:
            rows.append(media)
        elif category in CATEGORY_TABLE:
            dangling.append((category, media_id))

    if dangling:
        try:
            for category, media_id in dangling:
                if playlist is None:
                    MediaFavorite.objects.filter(
                        user=user, category=category, media_id=media_id
                    ).delete()
                else:
                    MediaPlaylistItem.objects.filter(
                        playlist=playlist, category=category, media_id=media_id
                    ).delete()
        except Exception:
            pass
    return _with_fav_flags(rows, user.pk)


@_api_login_required
def favorites_api(request):
    """「我喜欢」列表，最近的排前面。"""
    if not _orm_ready():
        return _not_ready()
    user = request.user
    entries = list(
        MediaFavorite.objects.filter(user=user)
        .order_by("-id")
        .values_list("category", "media_id")[:1000]
    )
    data = _collect_rows(user, entries)
    return JsonResponse(
        {
            "code": 0,
            "data": data,
            "total": len(data),
            "playlist": {"ID": "fav", "Name": "我喜欢"},
        }
    )


@_api_login_required
def playlist_items_api(request):
    """歌单内容，整份返回，播放页直接当播放队列。"""
    if not _orm_ready():
        return _not_ready()
    playlist_id = _to_int(request.GET.get("id"))
    if not playlist_id:
        return _json_error(400, "缺少歌单ID")

    user = request.user
    obj = MediaPlaylist.objects.filter(user=user, id=playlist_id).first()
    if not obj:
        return _json_error(404, "歌单不存在")

    entries = list(
        MediaPlaylistItem.objects.filter(playlist=obj)
        .order_by("sort", "id")
        .values_list("category", "media_id")[:2000]
    )
    data = _collect_rows(user, entries, playlist=obj)
    return JsonResponse(
        {
            "code": 0,
            "data": data,
            "total": len(data),
            "playlist": {"ID": obj.id, "Name": obj.name},
        }
    )
