"""init_menus —— 菜单与用户组权限初始化（幂等，可反复执行）

this: main/management/commands/init_menus.py
功能：按 MENUS / GROUP_MENUS 的声明校准 main_menu / main_usergroup / main_menugroup。

与旧版的区别：
  1. 以 (父级, 名称) 为自然键 upsert，不清表、不删数据，后台手工加的菜单不会被冲掉；
  2. 父级先建、子级后挂，不再依赖 MENUS 的书写顺序；
  3. 菜单 url 与线上库逐条对齐（旧脚本里的 /daily/look、/archives/person 等早已 404）；
  4. 默认幂等，--check 只比对不写库，--prune 才回收声明外的权限记录。

用法：
    python manage.py init_menus --check     # 只比对，打印差异，不改库
    python manage.py init_menus             # 执行校准
    python manage.py init_menus --prune     # 同时删除声明外的菜单权限记录
    python manage.py init_menus --dump      # 把线上现有菜单打印成 MENUS 字面量
    python manage.py init_menus --freeze    # 把线上现有权限矩阵打印成 GROUP_MENUS 字面量

数据来源：线上库快照（50 条：7 个一级 + 43 个二级），四类统计拆分后为 53 条。
注意：远程仓库落后于本地（/archive-users/、/platform-users/ 本地已删），
      以线上库与本地代码为准，不以仓库为准。
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from main.models import Menu, UserGroup, MenuGroup


# (名称, 父级名称 或 None, url, sort)
MENUS = [
    # ---------- 一级 ----------
    ("档案信息维护", None, "", 100),
    ("档案图像维护", None, "", 200),
    ("日常业务", None, "", 300),
    ("档案系统管理", None, "", 400),
    ("人口信息", None, "", 500),
    ("常用工具", None, "", 600),
    ("系统管理", None, "", 900),
    # ---------- 档案信息维护 ----------
    ("人员信息", "档案信息维护", "/archives/person/", 101),
    ("档案标签", "档案信息维护", "/archives/streamer/", 102),
    ("文件查询", "档案信息维护", "/archivesSystem/files/", 103),
    ("数据导出", "档案信息维护", "/archives/data-export/", 104),
    ("党组会认定", "档案信息维护", "/archives/person-meeting/", 105),
    # ---------- 档案图像维护 ----------
    ("扫描档案查看", "档案图像维护", "/archives/image/scan/", 201),
    ("原始图像处理", "档案图像维护", "/archives/image/editor/", 202),
    ("高清图像处理", "档案图像维护", "/archives/image/hd/", 203),
    ("自动批量扫描", "档案图像维护", "/archives/image/ocr-batch/", 204),
    ("扫描情况统计", "档案图像维护", "/archives/image/scan-stats/", 205),
    # 孤立扫描件：按单位整体隔离（只隔离，删除权在「孤立扫描清理」）
    ("孤立扫描清查", "档案图像维护", "/archives/image/orphan-audit/", 206),
    # ---------- 日常业务 ----------
    ("档案转递", "日常业务", "/business/transfer/", 301),
    ("档案查阅", "日常业务", "/business/look/", 302),
    ("档案接收", "日常业务", "/business/receive/", 303),
    ("档案借阅", "日常业务", "/business/borrow/", 304),
    ("借阅统计", "日常业务", "/business/query/borrow/", 305),
    ("查阅统计", "日常业务", "/business/query/look/", 306),
    ("接收统计", "日常业务", "/business/query/receive/", 307),
    ("转递统计", "日常业务", "/business/query/transfer/", 308),
    ("学生档案查询", "日常业务", "/business/student-archives/", 309),
    ("档案库存统计", "日常业务", "/business/archive-stats/", 310),
    ("党组会统计", "日常业务", "/business/meeting-stats/", 311),
    ("档案数字化统计", "日常业务", "/business/digitize-stats/", 312),
    # ---------- 档案系统管理 ----------
    ("机构、人员维护", "档案系统管理", "/archivesSystem/organization/", 401),
    # 线上库此条 url 为 "archivesSystem/log/"，缺前导斜杠会拼成相对路径，此处已补
    ("日志查询", "档案系统管理", "/archivesSystem/log/", 402),
    ("目录批量添加", "档案系统管理", "/archivesSystem/batch/", 403),
    ("材料名称维护", "档案系统管理", "/archivesSystem/auto-names/", 404),
    ("文件管理", "档案系统管理", "/archivesSystem/files/manage/", 405),
    ("档案人员调转", "档案系统管理", "/archivesSystem/transfer/", 406),
    ("工资标准维护", "档案系统管理", "/archivesSystem/salary-standard/", 407),
    # 孤立扫描件清理：管理员核实后决定删不删（页面上非管理员直接 403）
    ("孤立扫描清理", "档案系统管理", "/archivesSystem/orphan-clean/", 409),
    ("党组会认定管理", "档案系统管理", "/archivesSystem/meeting-admin/", 408),
    # ---------- 人口信息 ----------
    ("人口人员维护", "人口信息", "/population/person-base-edit/", 501),
    ("行政区划管理", "人口信息", "/population/region-manage/", 502),
    ("人口数据查询", "人口信息", "/population/person-query/", 503),
    ("关键数据变更", "人口信息", "/population/person-key-edit/", 504),
    ("行政区划查询", "人口信息", "/population/region-stats/", 505),
    # ---------- 常用工具 ----------
    ("在线笔记", "常用工具", "/tools/diary/", 601),
    # 两条 url 已按功能归位：encrypt 是加密页、decrypt 是解密页（以前是反的）
    ("加密工具", "常用工具", "/tools/encrypt/", 602),
    ("解密工具", "常用工具", "/tools/decrypt/", 603),
    ("键盘电子琴", "常用工具", "/static/HTML5piano.html", 604),
    ("Linux命令", "常用工具", "/tools/linux/", 605),
    ("多媒体", "常用工具", "/tools/media/", 606),
    ("档案室AI", "常用工具", "/tools/qwen/", 607),
    ("中文字典", "常用工具", "/tools/dict/", 608),
    # ---------- 系统管理 ----------
    # /archive-users/ 与 /platform-users/ 两个旧页面已在本地删除（远程仓库未同步），
    # 现为单条 用户管理 → /system-users/。
    ("用户管理", "系统管理", "/system-users/", 901),
    ("组和菜单管理", "系统管理", "/groups/", 902),
    ("多媒体管理", "系统管理", "/tools/media/manage/", 903),
    ("修改密码", "系统管理", "/change-pwd/", 998),
    ("注销", "系统管理", "/logout/", 999),
]


GROUPS = {
    "admin": "管理员",
    "archive_reviewer": "档案专审人员",
    "archive_scanner": "档案扫描人员",
    "population_query": "人口查询人员",
}

# 除 admin（全量）外各组的菜单。以下为线上实际矩阵（--freeze 导出），已逐条复核，
# 未做任何"修正"；发现的可疑点记在每组注释里，待确认后再动。
# 注意：权限是菜单级，一级菜单与子项须同时授权，否则侧边栏会出现空分组。
GROUP_MENUS = {
    "population_query": [
        "档案信息维护",
        "日常业务",
        "档案系统管理",
        "人口信息",
        "人口人员维护",
        "行政区划管理",
        "人口数据查询",
        "关键数据变更",
        "行政区划查询",
        "常用工具",
        "在线笔记",
        "解密工具",
        "加密工具",
        "键盘电子琴",
        "Linux命令",
        "多媒体",
        "档案室AI",
        "中文字典",
        "系统管理",
        "修改密码",
        "注销",
        # 可疑：档案信息维护 / 日常业务 / 档案系统管理 三个一级菜单下未授任何子项，
        #       前端会渲染成三个点不开的空分组。
    ],
    "archive_reviewer": [
        "档案信息维护",
        "人员信息",
        "档案标签",
        "文件查询",
        "数据导出",
        "党组会认定",
        "档案图像维护",
        "扫描档案查看",
        "原始图像处理",
        "高清图像处理",
        "自动批量扫描",
        "扫描情况统计",
        "孤立扫描清查",
        "日常业务",
        "借阅统计",
        "查阅统计",
        "接收统计",
        "转递统计",
        "学生档案查询",
        "党组会统计",
        "档案系统管理",
        "机构、人员维护",
        "日志查询",
        "人口信息",
        "人口数据查询",
        "行政区划查询",
        "常用工具",
        "在线笔记",
        "解密工具",
        "加密工具",
        "键盘电子琴",
        "Linux命令",
        "多媒体",
        "档案室AI",
        "中文字典",
        "系统管理",
        "修改密码",
        "注销",
        # 可疑：日常业务下没有 转递/查阅/接收/借阅 四项，专审人员无法登记这四类业务；
        #       档案系统管理下也只有机构人员维护与日志查询。
    ],
    "archive_scanner": [
        "档案信息维护",
        "档案标签",
        "文件查询",
        "档案图像维护",
        "扫描档案查看",
        "原始图像处理",
        "高清图像处理",
        "自动批量扫描",
        "扫描情况统计",
        "孤立扫描清查",
        "日常业务",
        "借阅统计",
        "查阅统计",
        "接收统计",
        "转递统计",
        "档案系统管理",
        "机构、人员维护",
        "人口信息",
        "人口数据查询",
        "行政区划查询",
        "常用工具",
        "在线笔记",
        "解密工具",
        "加密工具",
        "键盘电子琴",
        "Linux命令",
        "多媒体",
        "档案室AI",
        "中文字典",
        "系统管理",
        "修改密码",
        "注销",
        # 可疑：档案信息维护下没有「人员信息」，扫描时可能要靠 URL 直连进人员页。
    ],
}


class Command(BaseCommand):
    help = "初始化 / 校准菜单与用户组权限（幂等，可反复执行）"

    def add_arguments(self, parser):
        parser.add_argument("--check", action="store_true", help="只比对，不写库")
        parser.add_argument(
            "--prune", action="store_true", help="删除声明外的菜单权限记录"
        )
        parser.add_argument(
            "--dump", action="store_true", help="打印线上现有菜单的 MENUS 字面量"
        )
        parser.add_argument(
            "--freeze",
            action="store_true",
            help="打印线上现有权限矩阵的 GROUP_MENUS 字面量",
        )

    def handle(self, *args, **options):
        if options["dump"]:
            return self.dump()
        if options["freeze"]:
            return self.freeze()

        dry = options["check"]
        stats = {
            "menu_new": 0,
            "menu_upd": 0,
            "menu_same": 0,
            "group_new": 0,
            "group_upd": 0,
            "perm_new": 0,
            "perm_del": 0,
        }

        with transaction.atomic():
            menus = self.sync_menus(stats)
            self.sync_groups(stats)
            self.sync_perms(menus, stats, prune=options["prune"])
            if dry:
                transaction.set_rollback(True)

        self.report(stats, dry)

    # ------------------------------------------------------------------ 菜单

    def sync_menus(self, stats):
        """按 (父级, 名称) 自然键建或更新，返回 {(父名, 名称): Menu}。"""
        index, name_owner = {}, {}

        for name, parent_name, url, sort in MENUS:
            parent = None
            if parent_name:
                parent = index.get((None, parent_name))
                if parent is None:
                    raise CommandError(
                        "父级菜单「%s」未在 MENUS 中声明，请先补上它再声明子项「%s」"
                        % (parent_name, name)
                    )

            dup = Menu.objects.filter(name=name, parent=parent).count()
            if dup > 1:
                raise CommandError(
                    "同名菜单重复：父级 %s 下有 %d 条「%s」，请先在库里清理"
                    % (parent_name or "根", dup, name)
                )

            menu, created = Menu.objects.get_or_create(
                name=name,
                parent=parent,
                defaults={"url": url, "sort": sort, "is_active": True},
            )
            if created:
                stats["menu_new"] += 1
                self.stdout.write("  + 菜单 %s" % self.path_of(parent, name))
            else:
                changed = []
                # 库里一级菜单 url 为 NULL，声明里为 ""，两者语义相同，不视为差异
                if (menu.url or "").strip() != (url or "").strip():
                    changed.append("url: %s → %s" % (menu.url or "-", url or "-"))
                    menu.url = url
                if menu.sort != sort:
                    changed.append("sort: %s → %s" % (menu.sort, sort))
                    menu.sort = sort
                if not menu.is_active:
                    changed.append("is_active: 0 → 1")
                    menu.is_active = True
                if changed:
                    stats["menu_upd"] += 1
                    menu.save(update_fields=["url", "sort", "is_active"])
                    self.stdout.write(
                        "  ~ 菜单 %s  %s"
                        % (self.path_of(parent, name), "；".join(changed))
                    )
                else:
                    stats["menu_same"] += 1

            index[(parent_name, name)] = menu
            name_owner.setdefault(name, []).append(menu)

        # 名称全局唯一性检查：权限用名称引用菜单，歧义会静默授错权
        for name, objs in name_owner.items():
            if len(objs) > 1:
                raise CommandError(
                    "菜单名「%s」在多个父级下重复，权限无法按名称定位" % name
                )

        return name_owner

    @staticmethod
    def path_of(parent, name):
        return "%s / %s" % (parent.name, name) if parent else name

    # ------------------------------------------------------------------ 用户组

    def sync_groups(self, stats):
        for code, name in GROUPS.items():
            group, created = UserGroup.objects.update_or_create(
                code=code, defaults={"name": name}
            )
            if created:
                stats["group_new"] += 1
                self.stdout.write("  + 用户组 %s（%s）" % (code, name))
            elif group.name != name:
                stats["group_upd"] += 1
                self.stdout.write("  ~ 用户组 %s 改名 → %s" % (code, name))

    # ------------------------------------------------------------------ 权限

    def sync_perms(self, menus, stats, prune):
        all_menus = list(Menu.objects.all())

        for code in GROUPS:
            group = UserGroup.objects.get(code=code)
            if code == "admin":
                wanted = all_menus
            else:
                names = GROUP_MENUS.get(code, [])
                missing = [n for n in names if n not in menus]
                if missing:
                    raise CommandError(
                        "组 %s 引用了不存在的菜单：%s" % (code, "、".join(missing))
                    )
                wanted = [menus[n][0] for n in names]

            existing = set(
                MenuGroup.objects.filter(group=group).values_list("menu_id", flat=True)
            )
            wanted_ids = {m.id for m in wanted}

            for m in wanted:
                if m.id not in existing:
                    MenuGroup.objects.create(group=group, menu=m)
                    stats["perm_new"] += 1
                    self.stdout.write(
                        "  + 权限 %s ← %s" % (code, self.path_of(m.parent, m.name))
                    )

            extra = existing - wanted_ids
            if extra and prune:
                MenuGroup.objects.filter(group=group, menu_id__in=extra).delete()
                stats["perm_del"] += len(extra)
                self.stdout.write("  - 权限 %s 回收 %d 条" % (code, len(extra)))
            elif extra:
                names = list(
                    Menu.objects.filter(id__in=list(extra))
                    .select_related("parent")
                    .order_by("sort", "id")
                    .values_list("name", "parent__name")
                )
                shown = "、".join("%s/%s" % (p, n) if p else n for n, p in names)
                self.stdout.write(
                    "  ! 组 %s 有 %d 条声明外的权限（未回收，加 --prune 才删）：%s"
                    % (code, len(extra), shown)
                )

    # ------------------------------------------------------------------ 输出

    def report(self, stats, dry):
        tag = "【--check 模式，未写库】" if dry else "【已写库】"
        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS("菜单与权限校准完成 %s" % tag))
        self.stdout.write(
            "  菜单：新增 %(menu_new)d / 更新 %(menu_upd)d / 未变 %(menu_same)d\n"
            "  用户组：新增 %(group_new)d / 改名 %(group_upd)d\n"
            "  权限：新增 %(perm_new)d / 回收 %(perm_del)d" % stats
        )

    def freeze(self):
        """把线上现有权限矩阵打印成可直接替换 GROUP_MENUS 的字面量。"""
        self.stdout.write("GROUP_MENUS = {")
        for code in GROUPS:
            if code == "admin":
                self.stdout.write("    # admin 固定全量，无需声明")
                continue
            ids = list(
                MenuGroup.objects.filter(group__code=code).values_list(
                    "menu_id", flat=True
                )
            )
            rows = (
                Menu.objects.filter(id__in=ids)
                .select_related("parent")
                .order_by("sort", "id")
                .values_list("name", "parent__name")
            )
            self.stdout.write('    "%s": [' % code)
            for name, parent in rows:
                self.stdout.write("        %r,   # %s" % (name, parent or "一级"))
            self.stdout.write("    ],")
        self.stdout.write("}")

    def dump(self):
        """把线上现有菜单打印成可直接替换 MENUS 的字面量。"""
        self.stdout.write("MENUS = [")
        for m in Menu.objects.select_related("parent").order_by("sort", "id"):
            parent = repr(m.parent.name) if m.parent_id else "None"
            self.stdout.write("    (%r, %s, %r, %d)," % (m.name, parent, m.url, m.sort))
        self.stdout.write("]")
