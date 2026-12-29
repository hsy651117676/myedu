#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
分析 _failed_uploads 里留存的"解不开的图"。

用法：
    python check_failed_upload.py                  # 分析默认目录下全部样本
    python check_failed_upload.py <文件或目录>

它会直接回答三个问题：
    1. 这份字节到底缺在哪 —— 缺尾巴、缺中间、还是根本没缺？
    2. 声明尺寸多大，实际能解出多少行？
    3. 是"浏览器没编完"、"传输丢了字节"，还是"图本身正常、是解码器的问题"。

只读，不改任何文件。
"""

import io
import os
import struct
import sys

from PIL import Image


def find_base_dir():
    """
    优先问 Django 要真实的 SCAN_IMAGE_BASE_DIR —— 项目里这个值可能跟
    环境变量、跟这里写死的默认值都不一样，猜错就会得出"目录不存在"这种假结论。
    """
    try:
        import django

        os.environ.setdefault("DJANGO_SETTINGS_MODULE", "myedu.settings")
        django.setup()
        from django.conf import settings

        base = getattr(settings, "SCAN_IMAGE_BASE_DIR", None)
        if base:
            return base, "Django settings"
    except Exception as e:
        print("（读 Django settings 失败：%s，改用环境变量）" % e)
    base = os.environ.get("SCAN_IMAGE_BASE_DIR", "/mnt/raid10/das_images")
    return base, "环境变量/默认值"


BASE_DIR, BASE_SRC = find_base_dir()
DEFAULT_DIR = os.path.join(BASE_DIR, "_failed_uploads")


def parse_png(raw):
    """逐块走一遍 PNG，返回 (宽度, 高度, 块清单, 是否以 IEND 结束)。"""
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos = 8
    chunks = []
    w = h = None
    while pos + 8 <= len(raw):
        length = struct.unpack(">I", raw[pos : pos + 4])[0]
        ctype = raw[pos + 4 : pos + 8].decode("latin-1")
        data_start = pos + 8
        data_end = data_start + length
        have = min(data_end, len(raw)) - data_start
        chunks.append((ctype, length, max(0, have)))
        if ctype == "IHDR" and have >= 8:
            w, h = struct.unpack(">II", raw[data_start : data_start + 8])
        pos = data_end + 4  # 跳过 CRC
        if ctype == "IEND":
            break
    ended = bool(chunks) and chunks[-1][0] == "IEND" and chunks[-1][2] == chunks[-1][1]
    return w, h, chunks, ended


def analyse(path):
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        raw = f.read()

    print("=" * 72)
    print("文件：%s" % path)
    print("大小：%d 字节（%.2f MB）" % (size, size / 2**20))
    print("头 8 字节：%s" % raw[:8].hex().upper())
    print("尾 8 字节：%s" % raw[-8:].hex().upper())

    is_png = raw[:8] == b"\x89PNG\r\n\x1a\n"
    is_jpeg = raw[:3] == b"\xff\xd8\xff"

    if is_png:
        w, h, chunks, ended = parse_png(raw)
        print("格式：PNG   声明尺寸：%s×%s" % (w, h))
        idat_decl = sum(c[1] for c in chunks if c[0] == "IDAT")
        idat_have = sum(c[2] for c in chunks if c[0] == "IDAT")
        print(
            "块总数：%d   IDAT 声明 %d 字节 / 实际 %d 字节（缺 %d）"
            % (len(chunks), idat_decl, idat_have, idat_decl - idat_have)
        )
        print(
            "最后一块：%s（%s）"
            % (chunks[-1][0] if chunks else "无", "完整" if ended else "不完整")
        )
        tail_has_iend = b"IEND" in raw[-32:]
        if not ended and tail_has_iend:
            print("结论：中间缺块 —— 头尾都在，但中间的 IDAT 数据不足。")
            print("　　　这基本只能是「传输过程中丢了字节」或「分块拼接漏了一段」。")
        elif not ended:
            print("结论：尾部缺失 —— 字节流没传完，或生成时就被截断。")
        elif idat_have < idat_decl:
            print("结论：中间缺块 —— 头尾都在，IDAT 数据不足，是传输中丢字节。")
        else:
            print("结论：PNG 结构完整（头尾和 IDAT 都对得上）。")
    elif is_jpeg:
        print(
            "格式：JPEG   结尾：%s"
            % ("FFD9 完整" if raw[-2:] == b"\xff\xd9" else "不是 FFD9，尾部缺")
        )
    else:
        print("格式：既不是 PNG 也不是 JPEG（%s）" % raw[:12].hex().upper())
        return

    # 实际解码
    try:
        im = Image.open(io.BytesIO(raw))
        im.load()
        print("解码：成功　实际尺寸 %s×%s" % (im.size[0], im.size[1]))
        if is_png and w and (im.size[0] != w or im.size[1] != h):
            print("　　！声明尺寸和实际尺寸不一致")
    except Exception as e:
        print("解码：失败 —— %s: %s" % (type(e).__name__, e))
        try:
            im = Image.open(io.BytesIO(raw))
            got = im.size
            print(
                "　　能读出的头部尺寸：%s×%s（%s）"
                % (got[0], got[1], "说明只是数据不全" if got[0] else "连头部都不完整")
            )
        except Exception:
            pass


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DIR
    if not os.path.exists(arg):
        print("图片根目录：%s（来源：%s）" % (BASE_DIR, BASE_SRC))
        print("路径不存在：%s" % arg)
        print("如果没传参数，默认找 %s" % DEFAULT_DIR)
        print("也可以直接指定：python check_failed_upload.py /path/to/xxx.bin")
        return
    if os.path.isdir(arg):
        files = sorted(
            (
                os.path.join(arg, n)
                for n in os.listdir(arg)
                if n.lower().endswith(".bin")
            ),
            key=os.path.getmtime,
        )
        if not files:
            print("目录里没有 .bin 样本：%s" % arg)
            print("可能的原因（按可能性排）：")
            print(
                "  1. 后端还是旧版 scan_edit.py —— 旧版没有留证代码，失败只写一行日志。"
            )
            print(
                "     先部署新的 scan_edit.py、重启，然后**再点一次保存**，样本才会出现。"
            )
            print("  2. 这一页的保存成功了（没有失败过）。")
            print(
                "  3. 图片根目录判断错了。当前用的是：%s（来源：%s）"
                % (BASE_DIR, BASE_SRC)
            )
            return
        print("共 %d 个样本，按时间从旧到新：\n" % len(files))
        for p in files:
            analyse(p)
    else:
        analyse(arg)


if __name__ == "__main__":
    main()
