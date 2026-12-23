"""
this:myedu/main/views/tools/urls.py
urls:tools/
"""

from django.conf import settings
from django.http import HttpResponse
from django.urls import path
from . import html5piano
from . import markdown
from . import mediaplayer
from . import dictquery
from . import linux_cmd
from . import qwen
from . import dict_render
from . import crypto_kit

app_name = "tools"


urlpatterns = [
    path("linux/", linux_cmd.linux_page, name="tools_linux"),
    path("api/linux/categories/", linux_cmd.categories_api, name="linux-categories"),
    path("api/linux/list/", linux_cmd.list_api, name="linux-list"),
    path("api/linux/detail/", linux_cmd.detail_api, name="linux-detail"),
    path("api/linux/save/", linux_cmd.save_api, name="linux-save"),
    path("api/linux/delete/", linux_cmd.delete_api, name="linux-delete"),
    # 加密 / 解密（CTF 工具，纯计算不落库，两页共用一张模板）
    path("encrypt/", crypto_kit.encrypt_page, name="tools_encrypt"),
    path("decrypt/", crypto_kit.decrypt_page, name="tools_decrypt"),
    path("api/crypto/<str:op>/", crypto_kit.api, name="crypto-api"),
    path("piano/", html5piano.piano, name="tools_html5piano"),
    path("diary/", markdown.page, name="diary"),
    path("api/diary/list/", markdown.list_api, name="diary-list"),
    path("api/diary/detail/", markdown.detail_api, name="diary-detail"),
    path("api/diary/save/", markdown.save_api, name="diary-save"),
    path("api/diary/delete/", markdown.delete_api, name="diary-delete"),
    path("qwen/", qwen.qwen_page, name="tools_qwen"),
    # 多媒体
    path("media/", mediaplayer.player_page, name="media-player"),
    path("media/manage/", mediaplayer.manage_page, name="media-manage"),
    path(
        "media/lyric-editor/", mediaplayer.lyric_editor_page, name="media-lyric-editor"
    ),
    path("api/media/list/", mediaplayer.list_api, name="media-list"),
    path("api/media/detail/", mediaplayer.detail_api, name="media-detail"),
    path("api/media/play/", mediaplayer.play_api, name="media-play"),
    path("api/media/upload/", mediaplayer.upload_api, name="media-upload"),
    path("api/media/delete/", mediaplayer.delete_api, name="media-delete"),
    path("api/media/edit/", mediaplayer.edit_api, name="media-edit"),
    path("api/media/letters/", mediaplayer.letters_api, name="media-letters"),
    path(
        "api/media/instruments/", mediaplayer.instruments_api, name="media-instruments"
    ),
    path("api/media/styles/", mediaplayer.styles_api, name="media-styles"),
    path("api/media/cover/", mediaplayer.cover_api, name="media-cover"),
    path("api/media/lyric/", mediaplayer.lyric_api, name="media-lyric"),
    path("api/media/save-lyric/", mediaplayer.save_lyric_api, name="media-save-lyric"),
    # 歌单 / 收藏（按用户隔离，未登录返回 401）
    path("api/media/playlists/", mediaplayer.playlists_api, name="media-playlists"),
    path("api/media/favorites/", mediaplayer.favorites_api, name="media-favorites"),
    path("api/media/favorite/", mediaplayer.favorite_api, name="media-favorite"),
    path(
        "api/media/playlist/create/",
        mediaplayer.playlist_create_api,
        name="media-playlist-create",
    ),
    path(
        "api/media/playlist/rename/",
        mediaplayer.playlist_rename_api,
        name="media-playlist-rename",
    ),
    path(
        "api/media/playlist/delete/",
        mediaplayer.playlist_delete_api,
        name="media-playlist-delete",
    ),
    path(
        "api/media/playlist/items/",
        mediaplayer.playlist_items_api,
        name="media-playlist-items",
    ),
    path(
        "api/media/playlist/add/",
        mediaplayer.playlist_add_api,
        name="media-playlist-add",
    ),
    path(
        "api/media/playlist/remove/",
        mediaplayer.playlist_remove_api,
        name="media-playlist-remove",
    ),
    # 字典查询（只读，数据来自 kxdicts.db 导入的 7 张 kx_ 表）
    path("dict/", dictquery.dict_page, name="dict-query"),
    path("api/dict/index/", dictquery.index_api, name="dict-index"),
    path("api/dict/second/", dictquery.second_api, name="dict-second"),
    path("api/dict/words/", dictquery.words_api, name="dict-words"),
    path("api/dict/detail/", dictquery.detail_api, name="dict-detail"),
    path("api/dict/search/", dictquery.search_api, name="dict-search"),
    path("api/dict/glyph/", dict_render.glyph_api, name="dict-glyph"),
    path("api/dict/pdf/", dict_render.detail_pdf_api, name="dict-pdf"),
    path("api/dict/font/", dict_render.font_status_api, name="dict-font"),
]
