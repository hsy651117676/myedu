# -*- coding: utf-8 -*-
"""
康熙字典数据集（7 张表）的 ORM 登记
this: main/models_kx.py

来历：
    2026-11-28 从 kxdicts.db 一次性导入 MySQL，建表时间是同一秒，
    不是 Django 迁移建的，所以迁移记录里没有它们。

为什么登记：
    这 7 张表在 main/views/tools/dictquery.py、dict_render.py、
    build_webfont.py 里全部走裸 SQL，此前没有 model，属于"库里存在但
    Django 不知道"的无主表。登记后它们会出现在 model 清单、后台和
    inspectdb 里，不再隐形。

为什么全部 managed = False：
    表结构由外部数据决定，Django 不建、不改、不删。若哪天误写成
    managed = True，makemigrations 会生成一串 AlterField，
    真跑 migrate 就会去改字典表 —— 绝对不能。

字段与库中一致（information_schema.columns 核对过，2026-12-30）：
    引擎 InnoDB，排序规则 utf8mb4_general_ci
"""

from django.db import models


class KxWuxing(models.Model):
    """五行（6 行）—— 汉字的五行归属"""

    id = models.IntegerField("主键", primary_key=True)
    name = models.CharField("五行", max_length=16, null=True, blank=True)

    class Meta:
        managed = False
        db_table = "kx_wuxing"
        verbose_name = "康熙字典·五行"
        verbose_name_plural = "康熙字典·五行"
        ordering = ["id"]

    def __str__(self):
        return f"{self.name or self.id}"


class KxJtBushuo(models.Model):
    """简体部首（264 行）—— kx_hanzi.jt_bushou_id 指向这里"""

    id = models.IntegerField("主键", primary_key=True)
    name = models.CharField("部首", max_length=64, null=True, blank=True)
    bihua = models.SmallIntegerField("笔画数", null=True, blank=True, db_index=True)

    class Meta:
        managed = False
        db_table = "kx_jt_bushuo"
        verbose_name = "康熙字典·简体部首"
        verbose_name_plural = "康熙字典·简体部首"
        ordering = ["id"]

    def __str__(self):
        return f"{self.name or self.id}（{self.bihua}画）"


class KxFtBushou(models.Model):
    """繁体部首（93 行）—— kx_hanzi.ft_bushou_id 指向这里"""

    id = models.IntegerField("主键", primary_key=True)
    name = models.CharField("部首", max_length=64, null=True, blank=True)
    bihua = models.SmallIntegerField("笔画数", null=True, blank=True, db_index=True)

    class Meta:
        managed = False
        db_table = "kx_ft_bushou"
        verbose_name = "康熙字典·繁体部首"
        verbose_name_plural = "康熙字典·繁体部首"
        ordering = ["id"]

    def __str__(self):
        return f"{self.name or self.id}（{self.bihua}画）"


class KxPinyin(models.Model):
    """韵书（1314 行）—— 平水韵，first 是声母，zhuyun 是韵目"""

    id = models.IntegerField("主键", primary_key=True)
    mid = models.SmallIntegerField("韵部序号", null=True, blank=True, db_index=True)
    first = models.CharField("声母", max_length=4, null=True, blank=True, db_index=True)
    name = models.CharField("韵部名称", max_length=64, null=True, blank=True)
    zhuyun = models.CharField("韵目", max_length=64, null=True, blank=True)

    class Meta:
        managed = False
        db_table = "kx_pinyin"
        verbose_name = "康熙字典·韵书"
        verbose_name_plural = "康熙字典·韵书"
        ordering = ["id"]

    def __str__(self):
        return f"{self.first or ''}{self.name or self.id}"


class KxKxindex(models.Model):
    """康熙部首索引（593 行）—— 部首 → 康熙部首页码/卷次"""

    id = models.IntegerField("主键", primary_key=True)
    kx_index = models.SmallIntegerField(
        "康熙序号", null=True, blank=True, db_index=True
    )
    zj_index = models.SmallIntegerField(
        "字典索引", null=True, blank=True, db_index=True
    )
    zj_name = models.CharField("字典部首名", max_length=64, null=True, blank=True)
    bushou = models.CharField("部首", max_length=64, null=True, blank=True)
    volume = models.CharField("卷次", max_length=64, null=True, blank=True)

    class Meta:
        managed = False
        db_table = "kx_kxindex"
        verbose_name = "康熙字典·部首索引"
        verbose_name_plural = "康熙字典·部首索引"
        ordering = ["kx_index", "id"]

    def __str__(self):
        return f"{self.zj_name or self.bushou or self.id}（{self.kx_index}）"


class KxHanzi(models.Model):
    """汉字表（18950 行）—— 笔画、部首、五行、拼音都在这里，字典渲染的主表"""

    id = models.AutoField("主键", primary_key=True)
    hanzi = models.CharField("汉字", max_length=16, db_index=True)
    pinyin = models.CharField("拼音", max_length=255, null=True, blank=True)
    pyid = models.SmallIntegerField("韵书ID", null=True, blank=True, db_index=True)
    jt_bushou_id = models.SmallIntegerField(
        "简体部首ID", null=True, blank=True, db_index=True
    )
    jt_zongbihua = models.SmallIntegerField("简体总笔画", null=True, blank=True)
    ft_bushou_id = models.SmallIntegerField(
        "繁体部首ID", null=True, blank=True, db_index=True
    )
    ft_zongbihua = models.SmallIntegerField("繁体总笔画", null=True, blank=True)
    kx_hanzi = models.CharField("康熙字形", max_length=16, null=True, blank=True)
    kx_bihua = models.SmallIntegerField(
        "康熙笔画", null=True, blank=True, db_index=True
    )
    shurufa_wubi86 = models.CharField("五笔86码", max_length=16, null=True, blank=True)
    wuxing_id = models.SmallIntegerField("五行ID", null=True, blank=True, db_index=True)

    class Meta:
        managed = False
        db_table = "kx_hanzi"
        verbose_name = "康熙字典·汉字"
        verbose_name_plural = "康熙字典·汉字"
        ordering = ["hanzi"]

    def __str__(self):
        return f"{self.hanzi}（{self.pinyin or ''}）"


class KxDicts(models.Model):
    """字典主表（47868 行）—— 一个字对应康熙/新华/中华三套释义"""

    id = models.IntegerField("主键", primary_key=True)
    word = models.CharField("字头", max_length=64, null=True, blank=True, db_index=True)
    word1 = models.CharField("异体/繁体字头", max_length=255, null=True, blank=True)
    kangxi = models.TextField("康熙字典释义", null=True, blank=True)
    xinhua = models.TextField("新华字典释义", null=True, blank=True)
    zhonghua = models.TextField("中华字典释义", null=True, blank=True)
    kxindex = models.SmallIntegerField(
        "康熙部首序号", null=True, blank=True, db_index=True
    )

    class Meta:
        managed = False
        db_table = "kx_dicts"
        verbose_name = "康熙字典·释义"
        verbose_name_plural = "康熙字典·释义"
        ordering = ["word"]

    def __str__(self):
        return f"{self.word or self.id}"
