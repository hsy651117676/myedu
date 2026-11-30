# build_webfont.py
# 从字库里抽出「字典实际用到的字符」，压成两个网页子集字体：
#   kx-sub.woff2    主体字（BMP + 扩展A）   —— 源字体花园明朝 A
#   kx-sub-b.woff2  补充字（扩展B 及以后）  —— 源字体花园明朝 B
#
# 为什么要分两个：花园明朝 A 没有扩展B 的码位，B 又缺 BMP 里的常用字，
# 单个文件覆盖不全；浏览器按 font-family 列表逐个回退，两个拼起来才全。
#
# 为什么不直接挂 20MB+ 的整字库：字典只用到几千个字符，切完通常几百 KB。
#
# 用法（项目根目录、Django 环境里跑）：
#   python build_webfont.py
#   python build_webfont.py --dir /home/hsy/myedu/static/fonts
#
# 依赖：pip install fonttools brotli

import argparse
import os
import sys

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "myedu.settings")

TEXT_COLUMNS = [
    ("kx_dicts", ["word", "word1", "kangxi", "xinhua", "zhonghua"]),
    ("kx_hanzi", ["hanzi", "pinyin"]),
    ("kx_pinyin", ["name"]),
    ("kx_jt_bushuo", ["name"]),
    ("kx_ft_bushou", ["name"]),
    ("kx_kxindex", ["zj_name"]),
]

EXTRA_CHARS = (
    "　、，。：；！？（）【】〈〉·—…《》「」『』％－／0123456789"
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz "
)

DEFAULT_DIR = "/home/hsy/myedu/static/fonts"


def src_candidates(dir_path, name):
    return [
        os.environ.get("KX_WEBFONT_SRC", "") if name == "HanaMinA.ttf" else "",
        os.path.join(dir_path, name),
        os.path.join("/mnt/work/ftp/fonts", name),
        os.path.join("/usr/share/fonts/truetype/hanazono", name),
    ]


def pick(paths, what):
    for path in paths:
        if path and os.path.exists(path) and os.path.getsize(path) > 200000:
            return path
    sys.exit("找不到%s，请先跑 get_fonts.sh（或用 --dir 指向字体所在目录）" % what)


def collect_chars(verbose=True):
    import django
    from django.db import connection

    django.setup()
    chars = set()
    with connection.cursor() as cursor:
        for table, columns in TEXT_COLUMNS:
            select = ", ".join("COALESCE(%s, '')" % c for c in columns)
            try:
                cursor.execute("SELECT %s FROM %s" % (select, table))
            except Exception as exc:  # noqa: BLE001
                print("   跳过 %s：%s" % (table, exc))
                continue
            rows = cursor.fetchall()
            for row in rows:
                for value in row:
                    if value:
                        chars.update(value)
            if verbose:
                print("   %-14s %6d 行" % (table, len(rows)))
    chars.update(EXTRA_CHARS)
    return {c for c in chars if c.strip() or c == "　"}


def build_subset(src, codepoints, out_prefix, woff2=True):
    """把 src 里指定码位的字形切出来，写 ttf（和 woff2）

    返回 (切出的字数, 缺字数, 缺失码位集合)
    """
    from fontTools import subset
    from fontTools.ttLib import TTFont

    options = subset.Options()
    options.layout_features = ["*"]
    options.name_IDs = ["*"]
    options.notdef_outline = True
    options.recalc_bounds = True
    options.drop_tables += ["DSIG", "FFTM"]

    cmap = set(TTFont(src, fontNumber=0, lazy=True).getBestCmap().keys())
    missing = set(codepoints) - cmap
    usable = sorted(set(codepoints) & cmap)
    if not usable:
        return 0, len(missing), missing

    subsetter = subset.Subsetter(options=options)
    subsetter.populate(unicodes=usable)
    font = subset.load_font(src, options)
    subsetter.subset(font)

    subset.save_font(font, out_prefix + ".ttf", options)
    if woff2:
        try:
            options.flavor = "woff2"
            font.flavor = "woff2"
            subset.save_font(font, out_prefix + ".woff2", options)
        except Exception as exc:  # noqa: BLE001
            print("   woff2 失败（多半没装 brotli）：%s" % exc)

    return len(usable), len(missing), missing


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--dir", default=DEFAULT_DIR, help="字体目录，默认 %s" % DEFAULT_DIR
    )
    parser.add_argument("--no-woff2", action="store_true", help="只出 ttf")
    args = parser.parse_args()

    try:
        import fontTools  # noqa: F401
    except ImportError:
        sys.exit("缺少 fonttools：pip install fonttools brotli")

    print("== 收集字典用到的字符 ==")
    chars = collect_chars()
    bmp = {ord(c) for c in chars if ord(c) <= 0xFFFF}
    supp = {ord(c) for c in chars if ord(c) > 0xFFFF}
    print("   去重 %d 个：BMP/扩展A %d，扩展B+ %d" % (len(chars), len(bmp), len(supp)))

    a_src = pick(src_candidates(args.dir, "HanaMinA.ttf"), "花园明朝 A")
    b_src = pick(src_candidates(args.dir, "HanaMinB.ttf"), "花园明朝 B")
    print(
        "== 源字体：%s（%.1f MB） / %s（%.1f MB）"
        % (
            os.path.basename(a_src),
            os.path.getsize(a_src) / 1048576.0,
            os.path.basename(b_src),
            os.path.getsize(b_src) / 1048576.0,
        )
    )

    base = os.path.join(args.dir, "kx-sub")
    jobs = [(a_src, bmp, base, "主体字"), (b_src, supp, base + "-b", "补充字")]

    missing_all = set()
    for src, cps, prefix, label in jobs:
        if not cps:
            print("   %s：没有需要切的字符，跳过" % label)
            continue
        n, n_missing, missing = build_subset(src, cps, prefix, woff2=not args.no_woff2)
        missing_all |= missing
        for suffix in (".ttf", ".woff2"):
            path = prefix + suffix
            if os.path.exists(path):
                print(
                    "   %s：%s  %.1f KB（%d 字）"
                    % (label, os.path.basename(path), os.path.getsize(path) / 1024.0, n)
                )

    if missing_all:
        sample = "".join(chr(c) for c in list(missing_all)[:40])
        print("\n!! 另有 %d 个字符两个源字体都不覆盖：%s" % (len(missing_all), sample))
        print("   这些字在释义里会显示成方块。")
    else:
        print("\n覆盖完整，没有缺字。")

    print("页面 @font-face 指向 /static/fonts/kx-sub.woff2 与 kx-sub-b.woff2 即可。")


if __name__ == "__main__":
    main()
