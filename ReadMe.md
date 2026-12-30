# myedu — 盘州市教育系统干部人事档案信息管理平台

基于 Django 的档案业务平台，管理干部人事档案的**采集 → 扫描 → 审核 → 存储 → 查询 → 统计 → 转递**全流程，并在同一站点内集成了字典查询、AI 知识库问答、在线日记、媒体库等工具模块。

| 项 | 说明 |
| --- | --- |
| 访问地址（内网） | https://das.pzsjyj.top |
| 推荐浏览器 | Edge；页面错乱时 `Ctrl + Shift + R` 强制刷新 |
| 面向最终用户的操作说明 | [`manual.txt`](./manual.txt)（1192 行，含系统概述、访问方式与各业务操作步骤） |
| 代码组织约定 | 每个后端文件头部有 `this / html / mssql / route / permission / note` 索引块，改代码前先读那一段 |


## 技术栈

| 层次 | 选型 |
| --- | --- |
| 语言 / 运行时 | Python 3.11.17（conda 环境 `myedu_django_env`） |
| Web 框架 | Django 5.2.15 |
| 应用服务器 | gunicorn 26.0.0（生产）；`django-sslserver` 用于本地 HTTPS 调试 |
| 主数据库 | MySQL（`mysqlclient 2.2.8`）—— Django ORM 管理：用户、菜单权限、日记、歌单，以及字典 7 张 `kx_` 表 |
| 业务数据库 | SQL Server（`pyodbc 5.3.0` + ODBC Driver 18）—— 人口库与档案库同实例，直连 + 存储过程，**不受 Django 迁移管理** |
| 缓存 / 会话 | Redis（`django-redis 7.0.0`、`redis 8.0.0`）；db0 业务缓存，db1 存 Session |
| 认证与口令 | Argon2（`argon2-cffi`）+ 自定义认证后端 `ArchiveAuthBackend`；接口令牌用 HMAC-SHA256 自签 |
| OCR | `torch 2.6.0+cu124` + `easyocr 1.7.2`（绑定 P4）；`rapidocr-onnxruntime 1.4.4` 作为无 GPU 回退 |
| 大模型 | Qwen（外部服务 `qwen3.8-flash-next`，本地 8080），web 进程不加载 torch |
| 文档 / 图像 | `pymupdf`、`pikepdf`（PDF 嵌入与解密合并）、`reportlab`、`weasyprint`（PDF 渲染）、`openpyxl`/`xlrd`/`xlutils`、`pillow`、`opencv-python` |
| 其他 | `qrcode`、`pypinyin`、`pycryptodome`（扫描件 AES 加密）、`mutagen`、`requests`、`chromadb`（知识库） |
| Admin 主题 | `django-simpleui`（`SIMPLEUI_STATIC_OFFLINE = True`） |
| 依赖管理 | pip-tools：改 `requirements.in` 后 `pip-compile` 生成 `requirements.txt` |


## 模块地图

| 目录 | 文件数 | 职责 |
| --- | --- | --- |
| `main/views/archives/` | 16 | 围绕单个人员（`RS_INFO`）的档案表：基本信息、家庭成员、补充信息、任免表、职务、工资、认定、专审、目录、打印、导出 |
| `main/views/archives/image/` | 12 + `ocr/` 7 | 扫描上传、网页修图、高清件转换、PDF 合成、扫描统计、孤立件隔离 |
| `main/views/archivesSystem/` | 15 | 运维与基础数据：常用文件、批量建目录、机构人员、工资标准、党组会管理、日志、调转、孤立件清理 |
| `main/views/business/` | 17 | 四类业务（接收 / 查阅 / 借阅 / 转递）+ 学生档案 + 四套统计与导出、打印 |
| `main/views/population/` | 8 | 人口信息查询与家庭溯源、基本信息变更、关键数据变更、行政区划 |
| `main/views/components/` | 7 | 人员搜索、组织 / 档案 / 单位 / 区划树、个人扫描统计等公共控件 |
| `main/views/tools/` | 13 | 字典、AI 知识库、加解密、Linux 速查、日记、媒体库、钢琴页 |
| `main/system_admin/` | 6 | 登录认证、档案 + 平台用户管理、组与菜单 |
| `main/utils/` | 11 | 连接层、权限、令牌、日期、字符串、字段映射、学历 / 职称 / 退休三套口径 |


## 功能模块

### 档案人员维护 `main/views/archives/`

一表一页（模板 `person_*.html` + `person_*_js.html`），互相独立，可按表单独改：

| 页面 | 表 / 存储过程 | 备注 |
| --- | --- | --- |
| 人员基本信息 `person.py` | `RS_INFO`、`YW_INFO` | 照片缩略图入库，原图存文件系统 |
| 家庭成员 `family.py` | `Z_FamilyMembers` | 增查改 |
| 补充信息 `supplement.py` | `Z_supplement`（`Z_supplement_EDIT`） | 增查改 |
| 干部任免审批表 `cadre.py` | `CADREAPPROVE` | 字段长度按 `INFORMATION_SCHEMA.COLUMNS` 实测写死校验；Excel 导出 + weasyprint 打印；照片走文件系统 |
| 职务变动 9-2-1 `position.py` | `YW_ZWBD` | 增查改 + 导出 |
| 工资变动 9-1-1 `salary.py` | `YW_GZBD`、`Z_GZBZ` | 推理 / 重新生成、标准与档次查询、打印 |
| 认定表 `identify.py` | `YW_ZXSHDJ`、`YW_Alteration` | 生成认定意见 + 涂改记录管理 |
| 专项审核 `audit.py` | `YW_ZXSHDJ`（`ZXSH_DAZSQKDJB_WEB`） | 证明 PDF 需 5200 后台密码（md5 校验） |
| 任前联审 `preaudit.py` | `YW_ZXSHDJ`（`ZXSH_RQLSDJB`） | 只读 + 导出 + 打印 |
| 档案目录 `directory.py` | `CATETREE`、`RS_ARCHINFO`、`RS_DESCRIPT_{rsid}` | 见下方约束 |
| 目录打印 `directory_print.py` | — | PDF + Excel |
| 档案标签 `streamer.py` | `RS_ARCHINFO` | 条幅 / 姓名标签 / 柜号标签 |
| 党组会认定 `meeting.py` | `z_meeting`、`z_meeting_batch` | 查全放行，写严格受限 |
| 数据导出 `data_export.py` | — | 按人员导出 |

两条硬约束：

- **`rsid` 一律走令牌**：`main/utils/token_utils.py` 的 HMAC-SHA256 签名（各页一个 `SALT`），写接口解 token，读接口用 `_parse_rsid_or_403` 校验 session 权限；不要把明文 `rsid` 放请求里直接信任。
- **目录页有并发保护**：`RS_ARCHINFO` 带 `ROWVERSION` 乐观锁，前端提交旧版本号，冲突抛 `ConflictError` 提示重载；批量保存逐条 `commit` + 单条死锁重试（常量复用 `db_utils`）；新增行用 `OUTPUT INSERTED.ARCHID` 取主键；删目录条目会级联删对应扫描页。

### 档案扫描与 OCR `main/views/archives/image/`

纸质档案数字化流水线：

1. 上传 / 删除 / 改页数（`scan_upload.py`）—— 先写磁盘再写库，带并发保护、重试、跨人员越权校验、缓存失效；错扫产生的孤立页见下节
2. 网页修图（`scan_edit.py`）—— 单用户单页，进程内保留 `origin_im`，预览与保存都从「原图 + 前端 ops」重放，带前缀续跑缓存；**保存前跑判据**（整页压灰 / 整页抹空 / 黑带突增 / 九宫格抹平），不过就一个字节都不写；通过才加密覆盖落盘、更新 MD5。**不留 `.bak`**：原件只认磁盘上那一份，要还原就清空 ops 重放或重新扫描
3. 高清件转换（`hd_convert.py` + `hd_editor.py`）—— YS → GQ，指标见下表；人工修补只刷背景色
4. 图像预处理 + 识别：纠偏 + OTSU 二值化 + 150DPI 缩图（`ocr_engine.py`，EasyOCR 走 P4，RapidOCR 兜底 8 核 CPU）
5. 大模型复核（`ocr_ai_client.py`）—— 低置信度或结构化失败时调 Qwen，JSON 截断做逐级容错，置信度 ≥80% 自动过、否则转人工
6. 正则三级漏斗匹配人员（`ocr_regex_matcher.py`）：本单位精确唯一 → 全局精确唯一 → 本单位模糊唯一 → 交 AI
7. Redis 双缓存（单位人员表 / 全局人员表）+ 防死锁落库（`ocr_writer.py`）；`ocr_process_api.py` 只做生产者-消费者调度
8. 扫描查看与 PDF（`scan_viewer.py` + `scan_service.py`）—— `pikepdf` 直接嵌入 JPEG 不重编码（13 页 8s → 0.08s），网页端 AES 解密图片，YS / GQ 双轨，PDF 落盘缓存
9. 单位扫描统计（`scan_stats.py`）—— 按单位算每人完成率，结果缓存 10 分钟
10. 本地图片自动修图页（`image_editor.py`）—— 纯展示页不查库，共享路径由前端按 UA 算（Windows 走 UNC，Mac/Linux 走 SMB）

高清件（「优化图像」）按 **GB/T 33870-2017** 做，硬指标都在 `hd_convert.py` 头注释里：

| 条款 | 要求 | 本系统做法 |
| --- | --- | --- |
| 7.4 | 原始件 300dpi | 扫描端已固定，转换不再改分辨率 |
| 8.1.1 | 偏斜 > 1° 纠偏 | `_detect_skew` 5° 粗扫 + 0.5° 细扫 |
| 8.1.2 | 去白边 / 黑边 | **填色**把边带刷成背景色，不裁画幅 |
| 8.2.2a | 背景 RGB (254,246,197) | `_estimate_bg` + `_normalize_bg` |
| 8.2.2c | 字符灰度 ≤ 125.0 | `_compress_char` |
| 8.2.2d | 模糊度 ≤ 200 μm | `_measure_blur_um` + `_unsharp` |
| 9.1 | 优化图像不压缩 | 存储口径不变，仍走 AES 密文 + MD5 |
| 10.2.4 | 与原始图像尺寸一致 | **流程里没有 resize**，人工修补只刷背景色 |

> 这是「优化图像」，不是 DA/T 31 的 600dpi 高精度仿真复制。转换后写 `RS_DESCRIPT.GaoQingLength / GAOQINGPDFKEY`，并重算 `YW_INFO.FB`。

### 孤立扫描件清查与清理 `main/views/archives/image/orphan_service.py`

扫描上传的异常分支，单独成一套功能，**按单位**整体处理，不逐人勾选。

| 概念 | 口径 |
| --- | --- |
| 孤立扫描件 | `RS_DESCRIPT_{rsid}` 里有扫描记录、`RS_ARCHINFO` 里该人员名下没有对应 `ARCHID`——有页、无目录条目，材料树里无处安放 |
| 成因 | 扫描时错选人员或错选门类后上传，属操作失误，不是文件损坏 |
| 范围 | 一次跑完本单位（`USERS_DEPARTMENT.DEPARTMENTID`）全部人员，公共单位树的 `TID` 与之同号 |
| 隔离 | 搬文件 → 登记表 → 按 `Archid` 精确删掉原记录 → 重算 `ZB`。**密文与 md5 原样搬迁，不解密、不转码、不改名** |
| 删除 | 仅管理员可删，用意是拦住普通用户误删；**不存在回写**——清查做完，其它接口按定义就查不到这些页了 |

存储布局：`{SCAN_IMAGE_BASE_DIR}/ORPHAN/{ys|gq}/{自增ID}/`，一件一目录，目录名就是表主键；没有高清页就不建 `gq` 目录。目录内保留原始 `Oldfilename`，`PAGES_JSON` 逐页记 `sxh / oldfile / len / md5 / uptime / gq_len / gq_md5`，回源靠它重建 `RS_DESCRIPT` 的十列。隔离区根可用 `settings.ORPHAN_IMAGE_BASE_DIR` 覆盖，默认 `{SCAN_IMAGE_BASE_DIR}/ORPHAN`。

登记表 `IMAGE_ORPHAN_SCAN`（15 列：`ID`/`RSID`/`ARCHID`/`FL`/`PAGE_COUNT`/`TOTAL_BYTES`/`FIRST_UPTIME`/`LAST_UPTIME`/`PAGES_JSON`/`STATUS`/`OP_USER`/`OP_TIME`/`CLEAN_USER`/`CLEAN_TIME`/`MEMO`，索引 `IX_STATUS`、`IX_RSID_ARCHID`）由 `ensure_table` 首次调用幂等建出；`STATUS`：0 待审 / 1 已删除 / 2 失败 / 3 搬迁中 / 4 已回源。**不冗余存单位**，按 `RSID` join `USERS_DEPARTMENT` 即得。

| 页面 / 入口 | 路径 | 权限 |
| --- | --- | --- |
| 孤立扫描清查（档案图像维护） | `/archives/image/orphan-audit/` | 登录 + `archive_perm_required`；非管理员只能清查本单位 |
| 孤立扫描清理（档案系统管理） | `/archivesSystem/orphan-clean/` | 仅管理员，接口 403 走 JSON；删除前可缩略图 / 解密预览 |
| 回源兜底命令 | `python manage.py orphan_restore --list`、`orphan_restore 128 --dry-run`、`orphan_restore 128` | 命令行 |

两页均为左侧公共单位树 iframe（`/components/unit-tree-embed/`）+ 右侧操作区，明细走服务端真分页；清查为后台线程任务，进度写 Redis，同一单位有锁防重复启动。部署要求：隔离区须与 `YS`/`GQ` **同分区**（跨分区 rename 退化为 copy），首次建表需 `CREATE TABLE` 权限。

### 档案业务办理 `main/views/business/`

| 业务 | 表 | 人员字段（口径差异） |
| --- | --- | --- |
| 档案接收 `archive_receive.py` | `YW_JSDA` | `RSID` 单值（int），实际只能 1 人 |
| 档案查阅 `archive_read.py` | `YW_CYDA` | `BCYRRSID`（varchar，逗号分隔，可多人） |
| 档案借阅 `archive_borrow.py` | `YW_DAJY` | `DHHM`（varchar，逗号分隔，可多人） |
| 档案转递 `archive_transfer.py` | `YW_DAZD` | `RSID` 单值；新增时同步两件事（编辑不重复做） |

统计与导出都拆成「接口 / 服务 / 排版」三层，不要往视图里塞口径：

- 查借阅统计 `query_stats.py` + `query_stats_excel.py` —— 接收 / 查阅 / 借阅 / 转递**四类各自独立**，概览 + 年度 + 单位 + 理由 + 月度下钻，导出汇总与名单两个文件
- 档案统计 `archive_stats.py` + `archive_stats_service.py` + `archive_stats_excel.py` —— 复用学历 / 职称 / 退休三套口径
- 党组会上会统计 `meeting_stats.py` + `meeting_stats_service.py` + `meeting_stats_excel.py` —— 口径按人互斥，见「统计口径」；Excel 里身份证号、出生年月等一律按文本写，避免 18 位号码被转成科学计数
- 数字化统计 `digitize_stats.py` —— 数据源 `YW_INFO` 一人一条，三个字段（`IsDigital` = 应扫页数，未登记记 0）不改表结构
- 学生档案 `student_archives.py` —— 独立表 `StudentArchives`，登录即可用
- 单据打印 `transfer_print.py`

### 常用文件与运维 `main/views/archivesSystem/`

常用文件四件套（浏览 / 管理 / 弹窗 / 批量）+ **公共服务层** `common_files_service.py`：

- 磁盘根 `settings.COMMON_FILES_BASE_DIR`（默认 `/mnt/raid10/ReadFiles`）；`Year` 列是 int；文号可能重复 → **对外一律用文件 ID**，不用文号定位
- **职责边界不许越界**：`save_file_info` / `update_file_info` 只写 `CommonFiles`（归档信息 + 磁盘搬迁）；`update_persons_only` 只写 `CommonFilePersons`（人员）
- 写唯一索引前必须执行 `_SETUP_SQL` 那 7 个 `SET`（`ARITHABORT` / `ANSI_PADDING` / `ANSI_NULLS` / `QUOTED_IDENTIFIER` / `ANSI_WARNINGS` / `CONCAT_NULL_YIELDS_NULL` / `NUMERIC_ROUNDABORT`）——pyodbc 默认 `ARITHABORT=OFF`，少一项就报 **1934**
- `PLACEHOLDER_FILE_NO = "CATEGORY_PLACEHOLDER"` 是「新增类别」的占位行，不能出现在列表里
- 支持 MD5 查重、按路径反查、改名改类别改年度（含磁盘搬迁）

其他：

- 机构与人员维护 `organization.py` —— 新增人员用 `OUTPUT INSERTED.RSID` + `SCOPE_IDENTITY` + 身份证反查三级兜底，全失败就回滚（防 `RS_DESCRIPT_None`）；建表幂等 `IF OBJECT_ID(...) IS NULL`；表名数字白名单防注入
- 工资标准 `salary_standard.py`、档案目录批量添加 `batch.py`、材料名称自动提示 `auto_names.py`、人员调转 `archive_transfer.py`
- 党组会管理 `meeting_admin.py` —— 一人多行（`z_meeting` 主键 id），软删 `is_deleted=1`，只更新请求里实际传入的字段
- 日志查询 `log_query.py`、孤立扫描清理 `orphan_clean.py`

### 系统管理 `main/system_admin/`

`user_manage.py` 是唯一的用户管理入口（原「档案用户管理」「平台用户管理」两个模块已合并下线），**一行 = 一个 `USERS.YHBH`**。没有档案身份的纯平台账号单列一行；`archive_{YHBH}` 是系统镜像账号（密码不可用，只为挂 Django session），不单独成行。五条不能改的约束：

1. `USERS.YHBH` 是 `MAX+1` 序号，**不是人员编号**，别拿去 join `RS_INFO.RSID`
2. 停用只写 `USERS.off`，**禁止物理删除**档案账号（`DAYLOG` / `PRINTLOG` 按 YHBH 引用）
3. 口令写 `USERS.YHMM`（无盐 MD5 大写），与 `auth_user` 的 PBKDF2 各管各的，不统一
4. 「系统管理员」是开关不是第 16 个权限位：一次同时写 `USERPOWER.SYSTEMMANA` 和 `main_userprofile.group`，否则下次登录会被 `backends.py` 改回去
5. 绑定关系只认 `UserProfile.yhbh`，不信用户名；镜像账号的 `profile.yhbh` 不算占用

另：`auth.py` 登录 / 登出 / 改密；`group_admin.py` 组与菜单（提权入口，必须管理员）；`menus.py` 菜单 API。

### 人口与行政区划 `main/views/population/`

人员查询与家庭溯源（`person_query.py`）、基本信息变更采集（`person_base_edit.py`）、关键数据变更 / 涂改（`person_key_edit.py`，超管或人口管理员）、区划管理与区划统计（`region_manage.py`、`region_stats.py`）。三个人员列表统一走 `_person_query.query_person_list()`。

区划统一用 `level_id` + `regison_id`（原乡镇 id / 村 id 逐步废弃）；`name_all` 全路径名在改名时级联刷新所有子孙；建树时孤儿节点降级为根并告警；数值字段区分 NULL（未采集）与 0。

### 工具集 `main/views/tools/`

- `mediaplayer.py` —— 媒体播放 / 管理 / 歌单。4 张媒体表按线上真实 DDL（`MusicFiles` / `MusicVideoFiles` / `MovieFiles` / `TvFiles`），歌单三张表走 ORM（`MediaFavorite` / `MediaPlaylist` / `MediaPlaylistItem`）；所有路径经 `_assert_under_media_base` 校验不许出 `/mnt/media`；有 nginx 时返回内部跳转头直发文件，无 nginx 时退回 Range 流式（单次开放区间上限 8MB）
- `dictquery.py` / `dict_render.py` —— 康熙字典：拼音 / 简体部首 / 繁体部首 / 康熙查字法 / 笔画五种查法，三级钻取（索引 → 条目 → 字），共 7 张 `kx_` 表；多书体字形图与释义 PDF 在**服务端**渲染（客户端装不了甲骨文、篆体这些字库）
- `build_webfont.py` —— 按字典实际用字裁剪网页子集字体，输出 `kx-sub.woff2`（BMP + 扩展A）与 `kx-sub-b.woff2`（扩展B 及以后）；必须两个，花园明朝 A/B 单文件覆盖不全
- `ai_kb.py` —— AI 知识库问答，`chroma_db/` 持久化，`HF_HUB_OFFLINE=1` 强制离线
- `crypto_kit.py` —— CTF 常用编解码 / 加解密，纯计算、不落库、不起进程；接口统一 POST JSON（长文本不进 URL），输出能按 UTF-8 解码且可打印就给文本，否则给 hex
- `archive_rules.py`（十大类规则文案）、`linux_cmd.py`、`markdown.py`（在线日记）、`html5piano.py`、`qwen.py`

### 公共组件 `main/views/components/`

人员搜索（`person_search.py`，带缓存）、组织树（`org_tree.py`）、档案材料树（`archive_tree.py`，`?pid=-1` 返回 `tree/sub4/sub9`）、区划树与级联选择器（`region_tree.py`）、个人扫描统计（`scan_stats.py`，供 C# 客户端调用）。均由业务页按需 AJAX / iframe 加载，不预置进模板。


## 统计口径

口径只有一个来源，视图层不许自己重算；同一指标在不同页面必须同值。

| 指标 | 唯一来源 | 口径要点 |
| --- | --- | --- |
| 学历 | `main/utils/xueli.py` | 8 档（博士研究生 / 硕士研究生 / 大学本科 / 大学专科 / 中专师范类 / 中专非师范类 / 高中 / 初中及以下）；统计时两类中专合并成一根柱并给分项，未分师范的旧值单列「未分」；异体写法经 `LEGACY_ALIASES` 归一 |
| 职称 | `main/utils/zhicheng.py` | 5 档（正高级 / 副高级 / 中级 / 初级（助理级）/ 员级）；库存储资格名称原值（一级教师、中学高级教师、高级讲师、主治医师……），这里只做「名称 → 级别」归一，**不改写库里的值**；柱按级别出，柱上给同级别的名称分项 |
| 退休 | `main/utils/retire_utils.py` | 三种口径一次算清：不延迟（男 60 / 女干部 55 / 女工人 50）、法定（渐进式延迟到 63 / 58 / 55）、弹性延迟（法定基础上最多 36 个月） |
| 上会 | `main/views/business/meeting_stats_service.py` | 总人数 = 已上会 + 未上会；已上会 = 存在 `is_deleted=0 AND batch_id IS NOT NULL` 的记录（细分 1 次 / 多次）；未上会细分「待上会」与「没上过会」；作废记录不计有效，但下钻明细全展示；类型 / 届次按人计 |
| 已扫页数 | `YW_INFO.ZB` | 由 `RS_DESCRIPT_{rsid}` 数出来，上传 / 删页 / 孤立件隔离后重算；写库锁序见「关键设计说明」第 8 条 |
| 数字化进度 | `YW_INFO` 三字段 | 应扫页数取 `IsDigital`，未登记按 0；不改表结构 |

新页面要出这几类数字，**import 口径模块**，不要在视图里再写一遍 case when。


## 硬件与进程约定

这几条是踩过坑之后的固定约定，改动前先看：

- **显卡索引与 `nvidia-smi` 相反**：物理机 0=P4、1=P40，而 CUDA 底层 1=P4。`CUDA_VISIBLE_DEVICES="1"` 才是 P4（8G，EasyOCR 用），该变量必须在 `import torch` 之前设好（`settings.py` 用 `setdefault` 兜住）。
- **P40 被外部 Qwen 服务（`strata.service`）占满**，web 进程不加载 torch，避免抢显存。
- **OCR 与 Qwen 服务同机或同网段独立部署**，不与 web 进程争显存。
- **`manage.py` 设 `PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True`**，抑制显存碎片。
- **150 DPI 是性能红线**：原图 600 DPI 单页 3.2s，缩到 150 DPI 2.1s，再往下会截断字。别为了「更准」调高。
- **知识库构建强制 CPU**：`build_kb.py` 屏蔽 GPU，避免 float16 / float32 的 embedding 漂移导致「构建用 GPU、检索用 CPU」的结果无法复现。


## 项目规模

| 指标 | 数量 |
| --- | --- |
| Python 文件 | 134 个（不含 `migrations`） |
| 头部索引 | 92 个带规范 `this:`；41 个没有（含 18 个 `__init__` 与工程配置，真缺口集中在 `tools/`、`ocr/`），1 个写法残缺（`population/region_manage.py` 少了 `.py`） |
| 页面模板 | 106 个 HTML（`archives` 45 / `archivesSystem` 13 / `business` 18 / `tools` 7 / `components` 6 / `population` 6 / `auth` 5 / `system` 2 / `layout` 1 / 根 3） |
| 模型 | 8 个：`Menu`、`UserGroup`、`MenuGroup`、`UserProfile`、`Diary`、`MediaFavorite`、`MediaPlaylist`、`MediaPlaylistItem` |
| 迁移 | 6 个（0001 ~ 0006） |
| 自定义命令 | 2 个：`init_menus`（初始化菜单与用户组）、`orphan_restore`（孤立件回源兜底） |
| 外部 SQL Server 表 | 40+ 张（`RS_*` / `YW_*` / `Z_*` / `z_meeting*` / `USERS*` / `DEPART` / `CATETREE`），全部不参与迁移 |


## 目录结构

```
myedu/
├── manage.py  # 设 PYTORCH_CUDA_ALLOC_CONF
├── requirements.in / requirements.txt  # pip-tools 声明与锁定
├── .env  # 本地开发备用环境变量
├── build_kb.py  # 知识库构建（强制 CPU）
├── manual.txt  # 用户操作手册
├── db.sqlite3  # 开发期临时库
├── chroma_db/  # 向量库持久化
├── cert.crt / cert.key  # 本地 HTTPS 证书（django-sslserver）
├── myedu/  # 工程配置
│  ├── settings.py  # 十四节结构：路径凭据 / 数据库 / 缓存 / 安全 / 日志 / 业务常量
│  ├── urls.py  # admin + main.urls
│  ├── wsgi.py / asgi.py
│  └── storage.py  # LooseManifestStaticFilesStorage
├── main/  # 唯一业务 app
│  ├── models.py  admin.py  apps.py  signals.py
│  ├── backends.py  # ArchiveAuthBackend（档案库账号登录，按 SYSTEMMANA 覆写用户组）
│  ├── cache.py  # Redis 统一入口（业务侧只从这里取 cache）
│  ├── middleware.py  # IPRedirectMiddleware / LoginJumpMiddleware
│  ├── migrations/  # 0001 ~ 0006
│  ├── management/commands/  # init_menus.py / orphan_restore.py
│  ├── system_admin/  # 登录、用户、组与菜单
│  ├── utils/  # 连接层 / 权限 / 令牌 / 日期 / 字符串 / 字段映射 / 学历 / 职称 / 退休
│  └── views/
│     ├── home.py
│     ├── archives/  # 人员各档案表 + image/（scan_upload、scan_edit、hd_convert、orphan_service … 与 ocr/）
│     ├── archivesSystem/  # 常用文件、批量、机构、工资标准、党组会、日志、孤立件清理
│     ├── business/  # 四类业务 + 四套统计与导出
│     ├── population/
│     ├── components/
│     └── tools/
├── templates/  # 按模块分目录；表单页 + *_js.html 片段
├── static/  # 源静态资源（含 HTML5piano.html、kx-sub*.woff2）
├── static_collect/  # collectstatic 输出
├── media/  # 导出文件（media/exports）
└── logs/  # info.log / error.log，按大小滚动
```


## 环境要求

| 组件 | 要求 |
| --- | --- |
| Python | 3.11.17（conda 环境 `myedu_django_env`） |
| MySQL | 8.x，平台库，默认 3306，`utf8mb4` + `STRICT_TRANS_TABLES`；字典 7 张 `kx_` 表也在这里 |
| SQL Server | 同实例 1433，库名 `rs_new`，需预置表与存储过程，ODBC Driver 18；建 `IMAGE_ORPHAN_SCAN` 需 `CREATE TABLE` 权限 |
| Redis | 单实例，db0（业务缓存）/ db1（Session） |
| GPU | NVIDIA + CUDA 12.4；P4 跑 EasyOCR，P40 跑 Qwen |
| 磁盘 | `/mnt/raid10/das_images`（扫描件、PDF 与 `ORPHAN` 隔离区）、`/mnt/raid10/ReadFiles`（常用文件）、`/mnt/media`（音乐库）需独立挂载 |
| 凭据文件 | 生产必须存在 `/etc/myedu/credentials.conf` |


## 配置

### 凭据加载顺序

`settings.py` 开头调用 `load_credentials()` 读取 **`/etc/myedu/credentials.conf`**（`KEY=VALUE` 每行一条，支持 `#` 注释），用 `os.environ.setdefault` 写入环境变量——因此**已存在的真实环境变量优先，文件只作兜底**。随后所有 `os.environ.get()` 才能取到值。

### 变量清单

| 变量 | 作用 | 默认 / 缺失行为 |
| --- | --- | --- |
| `DJANGO_DEBUG` | 调试开关；`false` 时启用 SSL 跳转、HSTS、Secure Cookie | `True` |
| `DJANGO_SECRET_KEY` | 会话与签名密钥 | 缺失时随机生成；**生产态直接抛 `RuntimeError` 拒绝启动** |
| `DB_NAME` / `DB_USER` / `DB_PASSWORD` / `DB_HOST` / `DB_PORT` | MySQL 平台库 | `myedu` / `root` / 空 / `127.0.0.1` / `3306` |
| `POP_DB_NAME` / `POP_DB_USER` / `POP_DB_PASSWORD` | SQL Server 人口库（档案库复用同一 sa 密码） | `rs_new` / `sa` / 空 |
| `REDIS_URL` / `REDIS_PASSWORD` | 业务缓存与 Session 地址 | `redis://127.0.0.1:6379/0` / 空 |
| `REDIS_SESSION_URL` | 显式指定 Session 库 | 由 `REDIS_URL` 把 `/0` 替换为 `/1` |
| `SCAN_AES_KEY` | 扫描件加解密密钥（截断 / 补齐到 16 字节） | **缺失即抛 `RuntimeError`** |
| `STRATA_API_KEY` | 调用 Qwen 服务的 API Key | 空 |
| `MEDIA_X_ACCEL_PREFIX` / `MEDIA_X_ACCEL_DL_PREFIX` | nginx `sendfile` 内部跳转前缀 | 空（退回 Python 流式发送） |
| `EMAIL_HOST` / `EMAIL_PORT` / `EMAIL_USE_SSL` / `EMAIL_HOST_USER` / `EMAIL_HOST_PASSWORD` | 邮件（登录验证码等） | `smtp.qq.com` / `465` / `True` / 空 |

### 需要留意的硬编码项

- `ARCHIVE_AI`：`http://127.0.0.1:8080/v1/chat/completions`，模型 `qwen3.8-flash-next`，温度 0.2，超时 120s。**换机器或换模型时改这里**。
- `SCAN_IMAGE_BASE_DIR` / `SCAN_PDF_OUTPUT_DIR` / `COMMON_FILES_BASE_DIR` / `MEDIA_MUSIC_DIR`：都是 `settings` 常量（不是环境变量），迁机时改第三节。
- `AUTHENTICATION_BACKENDS`：`main.backends.ArchiveAuthBackend` 在前（用 SQL Server 档案账号登录），`ModelBackend` 兜底（平台用户 / 超管）。
- `PASSWORD_HASHERS`：Argon2 优先，其余四种保留以兼容历史口令。

### 缓存与 Session

- `redis_cache`（`KEY_PREFIX="myedu"`，`TIMEOUT=300`）是业务缓存，业务代码统一 `from main.cache import redis_cache as cache` 取用。
- `session`（`KEY_PREFIX="myedu_session"`，`TIMEOUT=8h`）独立 db1，与业务缓存隔离。
- Django 强制要求的 `default` 别名复用 `redis_cache` 配置，仅作框架兜底。
- `SESSION_ENGINE = cache`，Session 不落库；连接池 100 连接、socket 超时 5s。

### 业务常量

`PAGINATION`（默认 30 / 上限 100）、`CAPTCHA`（4 位、300s）、`LOGIN_LIMIT`（5 次失败锁 600s）、`EMAIL_LIMIT`（60s 间隔、每小时 10 条、验证码 300s）集中在第十四节，业务侧只读 `settings`，不再散落常量。


## 快速开始

```bash
# 1. 环境（conda，与现有部署一致）
conda create -n myedu_django_env python=3.11
conda activate myedu_django_env

# 2. 依赖（torch 需额外索引；改动依赖后重新锁定）
pip install -r requirements.txt
# pip-compile --extra-index-url=https://download.pytorch.org/whl/cu124 \
#  --index-url=https://pypi.org/simple --no-strip-extras requirements.in

# 3. 凭据（生产）：字段含义见上方「变量清单」
sudo install -d /etc/myedu
sudo tee /etc/myedu/credentials.conf >/dev/null <<'EOF'
DJANGO_DEBUG=false
DJANGO_SECRET_KEY=<随机 50 位>
DB_NAME=myedu
DB_USER=<mysql 用户>
DB_PASSWORD=<mysql 密码>
DB_HOST=127.0.0.1
DB_PORT=3306
POP_DB_NAME=rs_new
POP_DB_USER=sa
POP_DB_PASSWORD=<sqlserver 密码>
REDIS_URL=redis://127.0.0.1:6379/0
SCAN_AES_KEY=<16 字节密钥>
STRATA_API_KEY=<qwen key>
EOF
sudo chmod 600 /etc/myedu/credentials.conf

# 4. 平台库建表（仅 MySQL）
python manage.py migrate
python manage.py init_menus --check   # 先比对，确认无异动再执行
python manage.py init_menus

# 5. 静态资源
python manage.py collectstatic --noinput

# 6. 启动
python manage.py runserver 127.0.0.1:8000  # 开发
python manage.py runsslserver --certificate cert.crt --key cert.key  # 本地 HTTPS
gunicorn myedu.wsgi:application -b 127.0.0.1:8000 -w 4 --timeout 120  # 生产
```

生产建议：Nginx 终止 HTTPS 并托管 `static_collect/`、`media/`，透传 `X-Forwarded-Proto`（`SECURE_PROXY_SSL_HEADER` 依赖它）；`IPRedirectMiddleware` 会把 IP 访问 301 到域名。

**注意**：`migrate` 只创建平台侧表结构；SQL Server `rs_new` 为历史生产库，表与存储过程需自行还原，不参与迁移。两条例外都靠代码自建：

- 孤立件登记表 `IMAGE_ORPHAN_SCAN` 由 `orphan_service.ensure_table` 在首次调用时幂等建出（需 `CREATE TABLE` 权限；没有权限就手工执行该文件里的 `TABLE_DDL`）。
- 菜单「孤立扫描清查」（档案图像维护，206）与「孤立扫描清理」（档案系统管理，409）由 `init_menus` 写入。


## 关键设计说明

1. **双数据库分层**：平台数据走 ORM（可迁移、可回滚）；档案与人口数据走 `main/utils/db_utils.py`——线程本地连接缓存（60s 到期重连，远小于服务端空闲断连窗口）、连接失效自愈、`MAX_RETRIES=3` / `RETRY_DELAY=0.5s` 死锁重试，对外只有 `query_dict / execute_sql / call_proc / close_conn` 四个入口。`POPULATION_DB` 与 `ARCHIVES_DB` 指向同一实例同一库，只是按业务语义分开命名。
2. **登录与权限**：`ArchiveAuthBackend` 用档案库账号认证并按 `SYSTEMMANA` 覆写用户组；`utils/decorators.py` 的 `archive_perm_required` 支持 JSON 响应（`json_response=True`），内部 `jgqx` 走参数化查询防注入；`token_utils.py` 用 HMAC-SHA256 签发 `rsid` 令牌，payload 明文但不可篡改，失败能区分「过期」与「被篡改」。
3. **OCR 解耦**：识别（`ocr_engine`）、复核（`ocr_ai_client`）、匹配（`ocr_regex_matcher`）、落库（`ocr_writer`）四层分开，`ocr_process_api` 只做并发调度；大模型输出按 JSON 截断逐级容错。
4. **缓存优先**：`main/cache.py` 是全项目唯一 Redis 入口，业务侧不直接引用 Django 缓存 API，便于统一换实现。
5. **中间件**：`IPRedirectMiddleware` 统一 IP → 域名跳转；`LoginJumpMiddleware` 处理 iframe 场景下的登录跳转（为此有意关闭 COOP），C# 客户端的 `API_PREFIXES` 直接回 JSON 401，不让客户端拿到 HTML 解析失败。
6. **前端组织**：每张档案表一个页面模板 + 一个 `*_js.html`，可按表独立改动；人员搜索、各类树统一走 `components` 接口。
7. **静态资源**：`LooseManifestStaticFilesStorage` 仅在 `DEBUG=False` 时启用，`.map` 缺失不抛错，兼容模板引用未收集文件。
8. **写 `YW_INFO.ZB` 的锁序**：同连接读计数（能看到自己未提交的增删）→ **立刻 commit 放掉 `RS_DESCRIPT` 行锁** → 单开一条短事务 `UPDATE YW_INFO SET ZB=? WHERE RSID=?`，短事务带 `SET LOCK_TIMEOUT` / `DEADLOCK_PRIORITY LOW`，撞 1205 退避重试，彻底失败只 `warning`（ZB 可重算自愈）。此前「持 `RS_DESCRIPT` 再要 `YW_INFO`」与「持 `YW_INFO` 再读 `RS_DESCRIPT`」正好成环，生产上刷过成片 1205。上传入库、删页、孤立件隔离三条路径共用这一套。
9. **主键回填**：新增行一律 `OUTPUT INSERTED.<PK>` 与 INSERT 同批次取 ID，不再依赖 `SCOPE_IDENTITY()`（并发下会串号）；三级兜底都失败就回滚报错，绝不让 `None` 拼进 `RS_DESCRIPT_None`。
10. **建表幂等**：`IF OBJECT_ID(...) IS NULL CREATE TABLE ...`，重试不再撞 2714；表名拼接前做纯数字白名单校验。


## 开发约定

- **头部注释**：每个后端文件保留 `this`（自身路径）、`html`（对应模板）、`mssql`（涉及表与存储过程）、`route`（路由），另常用 `mysql`、`permission`、`note`。无对应资源写 `-`，不要省略键，便于脚本统一解析。当前 134 个 `.py` 中 92 个合规，缺口集中在 `tools/`、`ocr/` 与工程配置层。
- `settings.py` 按节编号分区，新增配置请归入对应小节，不要散落在文件末尾。
- 路由按模块拆分：`main/urls.py` → `views/<模块>/urls.py`，子模块再向下 include。`views/archives/image/urls.py` 里网页修图那几条用 `getattr` 容错挂载——生产副本可能缺某个视图，不能让一条路由把整个 urlconf 导入搞崩（否则 `manage.py` 任何命令都起不来）。
- 页面与接口同文件（function view + `JsonResponse`），未引入 DRF。
- **服务层与视图分离**：有磁盘 + 多表事务的模块（`common_files_service`、`orphan_service`、`ocr_writer`、`*_stats_service`）把 SQL 与文件操作收在服务层，视图只做参数校验与响应组装。
- **口径只 import 不复制**：学历 / 职称 / 退休 / 上会四套口径见「统计口径」，视图里禁止再写一遍判断。
- 表名、字段名沿用档案库原始命名（`RS_INFO`、`YW_ZXSHDJ` 等），改名前需同步 `main/utils/field_maps.py`。
- 主线 `master`，远端 `github.com:hsy651117676/myedu`。
- **模板分隔符**：`{{ }}` 属 Django，`[[ ]]` 属 Vue（项目已改 Vue 分隔符）。依赖 Vue 数据的表达式必须用 `[[ ]]`，误写 `{{ }}` 会因 Django 先解析 JS 语法（正则 / 可选链 / `||`）而 500，报 `Could not parse the remainder`。复杂表达式抽到 `setup()` 方法里。
- **Vue 挂载**：根节点保留 `id="app"`，`app.mount('#app')` 的异常要包起来并打日志，别让插值原样露在页面上（`[[ ... ]]` 直接可见＝没挂上）。
- **门类中文名**：`FL` 的 1~18 映射（十类 + `4-1`~`4-4` / `9-1`~`9-4`）以客户端 `myedu-scan/UI/MaterialTreeManager.cs` 的 `TreeDef` 为唯一口径，页面写死一份字典即可——不新增取名称接口，也不为它加 `JOIN CATETREE`。


## 运维要点

- 日志：`logs/info.log`（100MB × 10 滚动）、`logs/error.log`（10MB × 10）；`django.request` / `django.security` 的 ERROR 会经 `AdminEmailHandler` 发邮件给管理员（需配好 `EMAIL_*` 与 `ADMINS`）。
- 磁盘规划：扫描件与 PDF 在 `/mnt/raid10`，音乐库在 `/mnt/media`，常用文件在 `/mnt/raid10/ReadFiles`，都不在项目目录内，备份策略需单独覆盖。
- 孤立件隔离区 `/mnt/raid10/das_images/ORPHAN` 同样要进备份；它只增不减，除非管理员在「孤立扫描清理」里核实删除（页面上的合计体积就是它的实际占地）。
- 扫描写入失败的样本会留在 `_failed_uploads/`，用 `python check_failed_upload.py [文件或目录]` 现场判断是「传输缺字节」「浏览器没编完」还是「图正常、解码器问题」。
- 备份：MySQL 平台库用常规 dump 即可；`rs_new` 与扫描文件目录需与业务方约定窗口期。
- 换机器先核这几处：`ARCHIVE_AI` 地址、`SCAN_IMAGE_BASE_DIR` / `COMMON_FILES_BASE_DIR` / `MEDIA_MUSIC_DIR`、`CUDA_VISIBLE_DEVICES`（1 才是 P4）。
