from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.models import User
from .models import UserProfile, Menu, UserGroup, MenuGroup
from .models_kx import (
    KxDicts,
    KxHanzi,
    KxJtBushuo,
    KxFtBushou,
    KxKxindex,
    KxPinyin,
    KxWuxing,
)


class UserProfileInline(admin.StackedInline):
    model = UserProfile
    can_delete = False
    fields = ["real_name", "phone", "id_card", "address", "yhbh"]


class UserAdmin(BaseUserAdmin):
    inlines = [UserProfileInline]


admin.site.unregister(User)
admin.site.register(User, UserAdmin)


@admin.register(Menu)
class MenuAdmin(admin.ModelAdmin):
    list_display = ["name", "url", "parent", "sort", "is_active"]


@admin.register(UserGroup)
class UserGroupAdmin(admin.ModelAdmin):
    list_display = ["name", "code"]


@admin.register(MenuGroup)
class MenuGroupAdmin(admin.ModelAdmin):
    list_display = ["menu", "group"]


# ============ 康熙字典 7 张表：只读登记 ============
# 数据由 kxdicts.db 导入，Django 不管表结构（managed=False），
# 后台也只让看，不给增删改，防止手滑把字典数据改坏。


class KxReadOnlyAdmin(admin.ModelAdmin):
    """字典表统一只读策略：能看、能搜，不能增改删"""

    list_per_page = 50
    show_full_result_count = False  # 4 万多行的 COUNT(*) 每次都很慢

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(KxDicts)
class KxDictsAdmin(KxReadOnlyAdmin):
    list_display = ["id", "word", "word1", "kxindex"]
    search_fields = ["word", "word1"]
    list_filter = ["kxindex"]


@admin.register(KxHanzi)
class KxHanziAdmin(KxReadOnlyAdmin):
    list_display = ["id", "hanzi", "pinyin", "jt_zongbihua", "kx_bihua", "wuxing_id"]
    search_fields = ["hanzi", "pinyin"]


@admin.register(KxPinyin)
class KxPinyinAdmin(KxReadOnlyAdmin):
    list_display = ["id", "first", "name", "zhuyun", "mid"]
    search_fields = ["first", "name", "zhuyun"]


@admin.register(KxKxindex)
class KxKxindexAdmin(KxReadOnlyAdmin):
    list_display = ["id", "kx_index", "zj_index", "zj_name", "bushou", "volume"]
    search_fields = ["zj_name", "bushou"]


@admin.register(KxJtBushuo)
class KxJtBushuoAdmin(KxReadOnlyAdmin):
    list_display = ["id", "name", "bihua"]
    search_fields = ["name"]


@admin.register(KxFtBushou)
class KxFtBushouAdmin(KxReadOnlyAdmin):
    list_display = ["id", "name", "bihua"]
    search_fields = ["name"]


@admin.register(KxWuxing)
class KxWuxingAdmin(KxReadOnlyAdmin):
    list_display = ["id", "name"]
