from django.db import models
from django.contrib.auth.models import User
from django.core.validators import RegexValidator


class Menu(models.Model):
    """菜单表"""

    name = models.CharField("菜单名称", max_length=50)
    url = models.CharField("URL", max_length=200)
    icon = models.CharField("图标", max_length=50, blank=True, default="")
    parent = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="children",
        verbose_name="父菜单",
    )
    sort = models.IntegerField("排序", default=0)
    is_active = models.BooleanField("是否启用", default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "main_menu"
        verbose_name = "菜单"
        verbose_name_plural = "菜单"
        ordering = ["sort"]

    def __str__(self):
        return self.name


class UserGroup(models.Model):
    """用户组"""

    name = models.CharField("组名称", max_length=50)
    code = models.CharField("组代码", max_length=50, unique=True)
    description = models.CharField("描述", max_length=200, blank=True, default="")
    menus = models.ManyToManyField(Menu, through="MenuGroup", verbose_name="菜单权限")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "main_usergroup"
        verbose_name = "用户组"
        verbose_name_plural = "用户组"

    def __str__(self):
        return self.name


class MenuGroup(models.Model):
    """菜单-用户组关联"""

    menu = models.ForeignKey(Menu, on_delete=models.CASCADE)
    group = models.ForeignKey(UserGroup, on_delete=models.CASCADE)

    class Meta:
        db_table = "main_menugroup"
        verbose_name = "菜单权限"
        verbose_name_plural = "菜单权限"
        unique_together = ("menu", "group")

    def __str__(self):
        return f"{self.group.name} - {self.menu.name}"


class UserProfile(models.Model):
    """用户扩展信息"""

    phone_validator = RegexValidator(
        regex=r"^1[3-9]\d{9}$", message="请输入有效的手机号码"
    )
    id_card_validator = RegexValidator(
        regex=r"^(\d{15}|\d{17}[\dXx])$", message="请输入有效的身份证号"
    )
    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="profile", verbose_name="用户"
    )
    real_name = models.CharField("真实姓名", max_length=20, blank=True, db_index=True)
    phone = models.CharField(
        "联系电话", max_length=11, blank=True, validators=[phone_validator]
    )
    id_card = models.CharField(
        "身份证号",
        max_length=18,
        blank=True,
        null=True,
        validators=[id_card_validator],
        unique=True,
    )
    address = models.CharField("居住地址", max_length=200, blank=True)
    group = models.ForeignKey(
        UserGroup,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name="用户组",
    )
    create_time = models.DateTimeField("创建时间", auto_now_add=True)
    update_time = models.DateTimeField("更新时间", auto_now=True)
    yhbh = models.IntegerField(
        "档案系统用户编号", null=True, blank=True, help_text="对应USERS表的YHBH"
    )

    class Meta:
        verbose_name = "用户扩展信息"
        verbose_name_plural = "用户扩展信息"

    def __str__(self):
        return self.real_name or self.user.username


class Diary(models.Model):
    """在线日记"""

    user = models.ForeignKey(User, on_delete=models.CASCADE, verbose_name="用户")
    title = models.CharField(max_length=200, verbose_name="标题")
    content = models.TextField(blank=True, verbose_name="内容")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="修改时间")

    class Meta:
        db_table = "tools_diary"
        ordering = ["-updated_at"]
        verbose_name = "日记"
        verbose_name_plural = "日记"


class MediaFavorite(models.Model):
    """用户收藏（「我喜欢」），按 用户 + 分类 + 媒体ID 唯一"""

    user = models.ForeignKey(
        "auth.User",
        on_delete=models.CASCADE,
        related_name="media_favorites",
        verbose_name="用户",
    )
    category = models.CharField("分类", max_length=20)
    media_id = models.IntegerField("媒体ID")
    created_at = models.DateTimeField("收藏时间", auto_now_add=True)

    class Meta:
        db_table = "main_media_favorite"
        verbose_name = "媒体收藏"
        verbose_name_plural = "媒体收藏"
        unique_together = ("user", "category", "media_id")
        indexes = [models.Index(fields=["user", "id"], name="idx_mfav_user")]
        ordering = ["-id"]

    def __str__(self):
        return "%s#%s" % (self.category, self.media_id)


class MediaPlaylist(models.Model):
    """用户自建歌单"""

    user = models.ForeignKey(
        "auth.User",
        on_delete=models.CASCADE,
        related_name="media_playlists",
        verbose_name="用户",
    )
    name = models.CharField("歌单名", max_length=40)
    sort = models.IntegerField("排序", default=0)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        db_table = "main_media_playlist"
        verbose_name = "媒体歌单"
        verbose_name_plural = "媒体歌单"
        unique_together = ("user", "name")
        ordering = ["sort", "id"]

    def __str__(self):
        return self.name


class MediaPlaylistItem(models.Model):
    """歌单条目"""

    playlist = models.ForeignKey(
        MediaPlaylist,
        on_delete=models.CASCADE,
        related_name="items",
        verbose_name="歌单",
    )
    category = models.CharField("分类", max_length=20)
    media_id = models.IntegerField("媒体ID")
    sort = models.IntegerField("排序", default=0)
    created_at = models.DateTimeField("加入时间", auto_now_add=True)

    class Meta:
        db_table = "main_media_playlist_item"
        verbose_name = "歌单条目"
        verbose_name_plural = "歌单条目"
        unique_together = ("playlist", "category", "media_id")
        indexes = [models.Index(fields=["playlist", "sort"], name="idx_mpitem_pl")]
        ordering = ["sort", "id"]

    def __str__(self):
        return "%s#%s" % (self.category, self.media_id)


# ============ 历史媒体库 / 工具表接入 ORM（表名、列名沿用原库，managed=False 不参与迁移） ============


class MovieFile(models.Model):
    """电影文件"""

    title = models.CharField("标题", max_length=200, db_column="Title")
    director = models.CharField(
        "导演", max_length=200, blank=True, default="未知", db_column="Director"
    )
    first_letter = models.CharField("首字母", max_length=10, db_column="FirstLetter")
    file_path = models.CharField("文件路径", max_length=500, db_column="FilePath")
    file_name = models.CharField("文件名", max_length=300, db_column="FileName")
    media_type = models.CharField(
        "媒体类型", max_length=10, blank=True, default="mp4", db_column="MediaType"
    )
    file_size = models.BigIntegerField(
        "文件大小(字节)", default=0, db_column="FileSize"
    )
    duration = models.IntegerField("时长(秒)", default=0, db_column="Duration")
    year = models.CharField("年份", max_length=10, blank=True, db_column="Year")
    genre = models.CharField("类型", max_length=100, blank=True, db_column="Genre")
    md5_hash = models.CharField("MD5", max_length=32, blank=True, db_column="MD5Hash")
    play_count = models.IntegerField("播放次数", default=0, db_column="PlayCount")
    is_active = models.BooleanField("是否启用", default=True, db_column="IsActive")
    create_time = models.DateTimeField(
        "创建时间", auto_now_add=True, db_column="CreateTime"
    )
    update_time = models.DateTimeField(
        "更新时间", auto_now=True, db_column="UpdateTime"
    )
    is_fast_start = models.BooleanField(
        "是否快速播放", default=False, db_column="IsFastStart"
    )

    class Meta:
        db_table = "MovieFiles"
        managed = False  # 历史表已存在，不由 Django 迁移建/改表
        verbose_name = "电影文件"
        verbose_name_plural = "电影文件"
        ordering = ["-id"]

    def __str__(self):
        return self.title


class MusicFile(models.Model):
    """音乐文件"""

    title = models.CharField("曲名", max_length=200, db_column="Title")
    artist = models.CharField(
        "歌手", max_length=200, blank=True, default="未知歌手", db_column="Artist"
    )
    first_letter = models.CharField("首字母", max_length=10, db_column="FirstLetter")
    file_path = models.CharField("文件路径", max_length=500, db_column="FilePath")
    file_name = models.CharField("文件名", max_length=300, db_column="FileName")
    media_type = models.CharField(
        "媒体类型", max_length=10, blank=True, default="mp3", db_column="MediaType"
    )
    file_size = models.BigIntegerField(
        "文件大小(字节)", default=0, db_column="FileSize"
    )
    duration = models.IntegerField("时长(秒)", default=0, db_column="Duration")
    bit_rate = models.IntegerField("比特率", default=0, db_column="BitRate")
    instrument = models.CharField(
        "乐器", max_length=50, blank=True, db_column="Instrument"
    )
    style = models.CharField("风格", max_length=50, blank=True, db_column="Style")
    md5_hash = models.CharField("MD5", max_length=32, blank=True, db_column="MD5Hash")
    play_count = models.IntegerField("播放次数", default=0, db_column="PlayCount")
    is_active = models.BooleanField("是否启用", default=True, db_column="IsActive")
    create_time = models.DateTimeField(
        "创建时间", auto_now_add=True, db_column="CreateTime"
    )
    update_time = models.DateTimeField(
        "更新时间", auto_now=True, db_column="UpdateTime"
    )
    lyric = models.TextField("歌词", blank=True, db_column="Lyric")

    class Meta:
        db_table = "MusicFiles"
        managed = False  # 历史表已存在，不由 Django 迁移建/改表
        verbose_name = "音乐文件"
        verbose_name_plural = "音乐文件"
        ordering = ["-id"]

    def __str__(self):
        return self.title


class MusicVideoFile(models.Model):
    """MV 视频文件"""

    title = models.CharField("标题", max_length=200, db_column="Title")
    artist = models.CharField(
        "歌手", max_length=200, blank=True, default="未知", db_column="Artist"
    )
    first_letter = models.CharField("首字母", max_length=10, db_column="FirstLetter")
    file_path = models.CharField("文件路径", max_length=500, db_column="FilePath")
    file_name = models.CharField("文件名", max_length=300, db_column="FileName")
    media_type = models.CharField(
        "媒体类型", max_length=10, blank=True, default="mp4", db_column="MediaType"
    )
    file_size = models.BigIntegerField(
        "文件大小(字节)", default=0, db_column="FileSize"
    )
    duration = models.IntegerField("时长(秒)", default=0, db_column="Duration")
    md5_hash = models.CharField("MD5", max_length=32, blank=True, db_column="MD5Hash")
    play_count = models.IntegerField("播放次数", default=0, db_column="PlayCount")
    is_active = models.BooleanField("是否启用", default=True, db_column="IsActive")
    create_time = models.DateTimeField(
        "创建时间", auto_now_add=True, db_column="CreateTime"
    )
    update_time = models.DateTimeField(
        "更新时间", auto_now=True, db_column="UpdateTime"
    )
    category = models.CharField(
        "分类",
        max_length=20,
        blank=True,
        default="mv",
        db_column="Category",
        help_text="mv/live/concert/karaoke",
    )

    class Meta:
        db_table = "MusicVideoFiles"
        managed = False  # 历史表已存在，不由 Django 迁移建/改表
        verbose_name = "MV文件"
        verbose_name_plural = "MV文件"
        ordering = ["-id"]

    def __str__(self):
        return self.title


class TvFile(models.Model):
    """剧集文件"""

    title = models.CharField("剧名", max_length=200, db_column="Title")
    director = models.CharField(
        "导演", max_length=200, blank=True, default="未知", db_column="Director"
    )
    season = models.CharField("季", max_length=10, blank=True, db_column="Season")
    episode = models.CharField("集", max_length=10, blank=True, db_column="Episode")
    episode_title = models.CharField(
        "分集标题", max_length=200, blank=True, db_column="EpisodeTitle"
    )
    first_letter = models.CharField("首字母", max_length=10, db_column="FirstLetter")
    file_path = models.CharField("文件路径", max_length=500, db_column="FilePath")
    file_name = models.CharField("文件名", max_length=300, db_column="FileName")
    media_type = models.CharField(
        "媒体类型", max_length=10, blank=True, default="mp4", db_column="MediaType"
    )
    file_size = models.BigIntegerField(
        "文件大小(字节)", default=0, db_column="FileSize"
    )
    duration = models.IntegerField("时长(秒)", default=0, db_column="Duration")
    year = models.CharField("年份", max_length=10, blank=True, db_column="Year")
    genre = models.CharField("类型", max_length=100, blank=True, db_column="Genre")
    md5_hash = models.CharField("MD5", max_length=32, blank=True, db_column="MD5Hash")
    play_count = models.IntegerField("播放次数", default=0, db_column="PlayCount")
    is_active = models.BooleanField("是否启用", default=True, db_column="IsActive")
    create_time = models.DateTimeField(
        "创建时间", auto_now_add=True, db_column="CreateTime"
    )
    update_time = models.DateTimeField(
        "更新时间", auto_now=True, db_column="UpdateTime"
    )
    is_fast_start = models.BooleanField(
        "是否快速播放", default=False, db_column="IsFastStart"
    )

    class Meta:
        db_table = "TvFiles"
        managed = False  # 历史表已存在，不由 Django 迁移建/改表
        verbose_name = "剧集文件"
        verbose_name_plural = "剧集文件"
        ordering = ["-id"]

    def __str__(self):
        return self.title


class LinuxCmd(models.Model):
    """Linux 命令速查"""

    name = models.CharField("命令名称", max_length=100, db_column="name")
    category = models.CharField("分类", max_length=50, db_column="category")
    description = models.TextField("简短描述", blank=True, db_column="description")
    markdown = models.TextField("详细说明(markdown)", blank=True, db_column="markdown")
    sort_order = models.IntegerField("排序", default=0, db_column="sort_order")
    created_at = models.DateTimeField(
        "创建时间", auto_now_add=True, db_column="created_at"
    )
    updated_at = models.DateTimeField("更新时间", auto_now=True, db_column="updated_at")

    class Meta:
        db_table = "linuxcmd"
        managed = False  # 历史表已存在，不由 Django 迁移建/改表
        verbose_name = "Linux命令"
        verbose_name_plural = "Linux命令"
        ordering = ["sort_order", "id"]

    def __str__(self):
        return self.name
