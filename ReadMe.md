# myedu — 盘州市教育系统干部人事档案信息管理平台

基于 Django 的档案业务平台，管理干部人事档案的**采集 → 扫描 → 审核 → 存储 → 查询 → 统计 → 转递**全流程，并在同一站点内集成了字典查询、AI 知识库问答、在线日记、媒体库等工具模块。

| 项 | 说明 |
| --- | --- |
| 访问地址（内网） | https://das.pzsjyj.top |
| 推荐浏览器 | Edge；页面错乱时 `Ctrl + Shift + R` 强制刷新 |
| 面向最终用户的操作说明 | [`manual.txt`](./manual.txt)（1192 行，含系统概述、访问方式与各业务操作步骤） |


## 技术栈

| 层次 | 选型 |
| --- | --- |
| 语言 / 运行时 | Python 3.11.17（conda 环境 `myedu_django_env`） |
| Web 框架 | Django 5.2.15 |
| 应用服务器 | gunicorn 26.0.0（生产）；`django-sslserver` 用于本地 HTTPS 调试 |
| 主数据库 | MySQL（`mysqlclient 2.2.8`）—— Django ORM 管理：用户、菜单权限、日记、歌单 |
| 业务数据库 | SQL Server（`pyodbc 5.3.0` + ODBC Driver 18）—— 人口库与档案库同实例，直连 + 存储过程，**不受 Django 迁移管理** |
| 缓存 / 会话 | Redis（`django-redis 7.0.0`、`redis 8.0.0`）；db0 业务缓存，db1 存 Session |
| 认证与口令 | Argon2（`argon2-cffi`）+ 自定义认证后端 `ArchiveAuthBackend` |
| OCR | `torch 2.6.0+cu124` + `easyocr 1.7.2`（绑定 P4）；`rapidocr-onnxruntime 1.4.4` 作为无 GPU 回退 |
| 大模型 | Qwen（外部服务 `qwen3.8-flash-next`，本地 8080），web 进程不加载 torch |
| 文档 / 图像 | `pymupdf`、`pikepdf`（PDF 解密合并）、`reportlab`、`weasyprint`（PDF 渲染）、`openpyxl`/`xlrd`/`xlutils`、`pillow`、`opencv-python` |
| 其他 | `qrcode`、`pypinyin`、`pycryptodome`（扫描件 AES 加密）、`mutagen`、`requests` |
| Admin 主题 | `django-simpleui`（`SIMPLEUI_STATIC_OFFLINE = True`） |
| 依赖管理 | pip-tools：改 `requirements.in` 后 `pip-compile` 生成 `requirements.txt` |


## 功能模块

### 档案人员维护 `main/views/archives/`

围绕单个人员（`RS_INFO`）的一组档案表，按材料类别拆成独立视图，前端对应 `templates/archives/person_*.html`。

- 人员基本信息、家庭成员、补充信息
- 干部任免审批表（`CADREAPPROVE`）
- 职务变动登记表 9-2-1（`YW_ZWBD`）
- 干部工资变动情况表 9-1-1（`YW_GZBD`、`Z_GZBZ`）
- 认定表、任前联审登记表、专项审核情况登记表（`YW_ZXSHDJ`）
- 档案目录（`CATETREE`、`RS_ARCHINFO`、`RS_DESCRIPT_{rsid}`）及目录打印
- 党组会认定、档案标签/条幅打印、数据导出

### 档案扫描与 OCR `main/views/archives/image/`

纸质档案数字化流水线：

1. 上传 / 删除 / 改页数 / 清理孤立记录（`scan_upload.py`）
2. 图像预处理：纠偏 + OTSU 二值化 + 150DPI 缩图（`ocr_engine.py`）
3. EasyOCR 识别（P4），低置信度或结构化失败时调用外部 Qwen（`ocr_ai_client.py`，JSON 逐级容错）
4. 正则三级漏斗匹配人员（`ocr_regex_matcher.py`）
5. Redis 双缓存（单位人员表 / 全局人员表）+ 防死锁落库（`ocr_writer.py`）
6. 生产者-消费者并发批量处理（`ocr_process_api.py`）
7. 扫描查看、PDF 合成与 AES 解密下载、单位扫描统计（`scan_viewer.py`、`scan_service.py`、`scan_stats.py`）
8. 本地图片自动修图（`image_editor.py`）

存储与生成参数集中在 `settings.py` 第三节：图像根目录 `/mnt/raid10/das_images`，PDF 输出 `/mnt/raid10/das_images/PERSON`，A4 纵向、150 DPI、JPEG 质量 85。

### 档案业务办理 `main/views/business/`

- 档案接收 `YW_JSDA`、档案查阅 `YW_CYDA`、档案借阅 `YW_DAJY`、档案转递 `YW_DAZD`
- 学生档案管理 `StudentArchives`
- 借阅 / 查阅 / 接收 / 转递单据打印
- 查询统计、档案统计报表与 Excel 导出
- 党组会上会统计（`meeting_stats.py` / `meeting_stats_service.py` / `meeting_stats_excel.py`），口径按人互斥：总人数 = 已上会 + 未上会

### 常用文件与运维 `main/views/archivesSystem/`

- 常用文件（`common_files_*`）：分页浏览、批量新增（≤200 个，pdf/docx/xlsx）、管理、编辑弹窗、改名改类别、MD5 查重、路径搬迁
- 机构与人员维护、工资标准维护、档案目录批量添加与名称自动提示
- 档案人员调转、党组会管理（管理员）、日志查询

### 系统管理 `main/system_admin/`

- SQL Server 档案用户（`USERS`、`USERPOWER`、`DEPART`）
- MySQL 平台用户（`auth_user`、`main_userprofile`、`main_usergroup`）
- 菜单与用户组 API、权限认证

### 人口与行政区划 `main/views/population/`

人员信息查询与家庭溯源、基本信息变更采集、关键数据变更（超管 / 人口管理员）、行政区划管理与区划统计。区划统一改用 `level_id` + `regison_id`（原乡镇 id / 村 id 逐步废弃）。

### 工具集 `main/views/tools/`

- `ai_kb.py` — AI 知识库问答（本地向量检索，`chroma_db/` 持久化）
- `dictquery.py` / `dict_render.py` — 康熙字典查询：拼音 / 简体部首 / 繁体部首 / 康熙查字法 / 笔画五种查法，多书体字形图与服务端 PDF 渲染
- `archive_rules.py` — 档案十大类规则文案（正向大类说明与反向归类）
- `mediaplayer.py` — 音乐 / 影片播放与歌单（按用户隔离的收藏，Django ORM）
- `markdown.py` — 在线日记 Markdown 编辑
- `linux_cmd.py` — Linux 命令速查
- `html5piano.py`、`qwen.py` — 钢琴页、Qwen 对话页
- `build_webfont.py` — 按字典实际用字裁剪网页子集字体（`kx-sub.woff2` / `kx-sub-b.woff2`）

### 公共组件 `main/views/components/`

人员搜索、组织树 / 档案树 / 单位树、区划树与级联选择器、个人扫描统计，均由各业务页按需 AJAX 加载。


## 硬件与进程约定

这几条是踩过坑之后的固定约定，改动前先看：

- **显卡索引与 `nvidia-smi` 相反**：`CUDA_VISIBLE_DEVICES="1"` 才是 P4（8G，EasyOCR 用）。该变量必须在 `import torch` 之前设好，`settings.py` 已用 `setdefault` 处理。
- **P40 被外部 Qwen 服务（`strata.service`）占满**，web 进程不加载 torch，避免抢显存。
- **OCR 与 Qwen 服务同机或同网段独立部署**，不与 web 进程争显存。
- **`manage.py` 设 `PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True`**，用于抑制显存碎片。
- **知识库构建强制 CPU**：`build_kb.py` 屏蔽 GPU，避免 float16/float32 的 embedding 漂移导致"构建用 GPU、检索用 CPU"的结果无法复现。


## 项目规模

| 指标 | 数量 |
| --- | --- |
| Python 代码 | 约 28,500 行 |
| Python 文件 | 123 个（其中 78 个带 `this:` 头部索引） |
| 页面模板 | 92 个 HTML（`archives` / `archivesSystem` / `business` / `population` / `system` / `tools` / `components` / `layout` / `auth`） |
| 模型 | 8 个：`Menu`、`UserGroup`、`MenuGroup`、`UserProfile`、`Diary`、`MediaFavorite`、`MediaPlaylist`、`MediaPlaylistItem` |
| 迁移 | 6 个（0001 ~ 0006） |
| 自定义命令 | `init_menus`（初始化菜单与用户组） |


## 目录结构

```
myedu/
├── manage.py
├── requirements.in / requirements.txt  # pip-tools 声明与锁定
├── .env  # 本地开发备用环境变量
├── build_kb.py  # 知识库构建脚本
├── manual.txt  # 用户操作手册
├── db.sqlite3  # 开发期临时库
├── chroma_db/  # 向量库持久化
├── cert.crt / cert.key  # 本地 HTTPS 证书（django-sslserver）
├── myedu/  # 工程配置
│  ├── settings.py  # 十三节结构：凭据 / 数据库 / 缓存 / 安全 / 日志
│  ├── urls.py  # admin + main.urls
│  ├── wsgi.py / asgi.py
│  └── storage.py  # LooseManifestStaticFilesStorage
├── main/  # 唯一业务 app
│  ├── models.py  admin.py  apps.py  signals.py
│  ├── backends.py  # ArchiveAuthBackend（档案库账号登录）
│  ├── cache.py  # Redis 统一入口
│  ├── middleware.py  # IPRedirectMiddleware / LoginJumpMiddleware
│  ├── migrations/  # 0001 ~ 0006
│  ├── management/commands/init_menus.py
│  ├── system_admin/  # 系统管理子模块
│  ├── utils/  # 日期、数据库、权限、令牌、字符串、退休算法、字段映射
│  └── views/
│  ├── home.py
│  ├── archives/ (+ image/ + image/ocr/)
│  ├── archivesSystem/
│  ├── business/
│  ├── population/
│  ├── components/
│  └── tools/
├── templates/  # 按模块分目录；表单页 + *_js.html 片段
├── static/  # 源静态资源
├── static_collect/  # collectstatic 输出
├── media/  # 导出文件（media/exports）
└── logs/  # info.log / error.log，按大小滚动
```


## 环境要求

| 组件 | 要求 |
| --- | --- |
| Python | 3.11.17（conda 环境 `myedu_django_env`） |
| MySQL | 8.x，平台库，默认 3306，`utf8mb4` + `STRICT_TRANS_TABLES` |
| SQL Server | 同实例 1433，库名 `rs_new`，需预置表与存储过程，ODBC Driver 18 |
| Redis | 单实例，db0（业务缓存）/ db1（Session） |
| GPU | NVIDIA + CUDA 12.4；P4 跑 EasyOCR，P40 跑 Qwen |
| 磁盘 | `/mnt/raid10/das_images`（扫描件与 PDF）、`/mnt/media`（音乐库）需独立挂载 |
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
| `SCAN_AES_KEY` | 扫描件加解密密钥（截断/补齐到 16 字节） | **缺失即抛 `RuntimeError`** |
| `STRATA_API_KEY` | 调用 Qwen 服务的 API Key | 空 |
| `EMAIL_HOST` / `EMAIL_PORT` / `EMAIL_USE_SSL` / `EMAIL_HOST_USER` / `EMAIL_HOST_PASSWORD` | 邮件（登录验证码等） | `smtp.qq.com` / `465` / `True` / 空 |

### 需要留意的硬编码项

- `ARCHIVE_AI`：`http://127.0.0.1:8080/v1/chat/completions`，模型 `qwen3.8-flash-next`，温度 0.2，超时 120s。**换机器或换模型时改这里**。
- `ALLOWED_HOSTS`：`das.pzsjyj.top`、公网 IP `218.201.223.229`、三台内网 `192.168.16/17/18.100`。
- `CSRF_TRUSTED_ORIGINS`：`https://das.pzsjyj.top`、`https://218.201.223.229:8341` 及本地 8000。
- `AUTHENTICATION_BACKENDS`：`main.backends.ArchiveAuthBackend` 在前（用 SQL Server 档案账号登录），`ModelBackend` 兜底（平台用户 / 超管）。
- `PASSWORD_HASHERS`：Argon2 优先，其余四种保留以兼容历史口令。

### 缓存与 Session

- `redis_cache`（`KEY_PREFIX="myedu"`，`TIMEOUT=300`）是业务缓存，业务代码统一 `from main.cache import redis_cache as cache` 取用。
- `session`（`KEY_PREFIX="myedu_session"`，`TIMEOUT=8h`）独立 db1，与业务缓存隔离。
- Django 强制要求的 `default` 别名复用 `redis_cache` 配置，仅作框架兜底。
- `SESSION_ENGINE = cache`，Session 不落库；连接池 100 连接、socket 超时 5s。

### 其他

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
python manage.py init_menus

# 5. 静态资源
python manage.py collectstatic --noinput

# 6. 启动
python manage.py runserver 0.0.0.0:8000  # 开发
python manage.py runsslserver --certificate cert.crt --key cert.key  # 本地 HTTPS
gunicorn myedu.wsgi:application -b 0.0.0.0:8000 -w 4 --timeout 120  # 生产
```

生产建议：Nginx 终止 HTTPS 并托管 `static_collect/`、`media/`，透传 `X-Forwarded-Proto`（`SECURE_PROXY_SSL_HEADER` 依赖它）；`IPRedirectMiddleware` 会把 IP 访问 301 到域名。

**注意**：`migrate` 只创建平台侧表结构；SQL Server `rs_new` 为历史生产库，表与存储过程需自行还原，不参与迁移。


## 关键设计说明

1. **双数据库分层**：平台数据走 ORM（可迁移、可回滚）；档案与人口数据走 `main/utils/db_utils.py` 的 `query_dict / execute_sql / call_proc`，带线程本地连接缓存、连接失效自愈、死锁重试。两个外部库配置（`POPULATION_DB`、`ARCHIVES_DB`）指向同一实例同一库，按业务语义分开命名。
2. **登录与权限**：自定义 `ArchiveAuthBackend` 用档案库账号认证，`utils/decorators.py` 提供 `archive_perm_required`（支持 JSON 响应，权限码参数化防注入），`utils/token_utils.py` 用 HMAC-SHA256 签发防篡改令牌。
3. **OCR 解耦**：识别、匹配、落库拆成 `ocr_engine` / `ocr_regex_matcher` / `ocr_writer` 三层，`ocr_process_api.py` 只做并发调度；大模型输出按 JSON 截断做逐级容错。
4. **缓存优先**：`main/cache.py` 是全项目唯一 Redis 入口，业务侧不直接引用 Django 缓存 API，便于统一换实现。
5. **中间件**：`IPRedirectMiddleware` 统一 IP → 域名跳转，`LoginJumpMiddleware` 处理 iframe 场景下的登录跳转（为此有意关闭 COOP）。
6. **前端组织**：每张档案表一个页面模板 + 一个 `*_js.html`，可按表独立改动；人员搜索、各类树统一走 `components` 接口。
7. **静态资源**：`LooseManifestStaticFilesStorage` 仅在 `DEBUG=False` 时启用，manifest 缺失不抛错，兼容模板引用未收集文件。


## 开发约定

- **头部注释**：每个后端文件保留 `this`（自身路径）、`html`（对应模板）、`mssql`（涉及表与存储过程）、`route`（路由），另常用 `mysql`、`permission`、`note`。无对应资源写 `-`，不要省略键，便于脚本统一解析。目前 123 个 `.py` 中 78 个已带 `this`，缺口集中在 `main/views/tools/`、部分 OCR 文件与工程配置层。
- `settings.py` 按十三节编号分区，新增配置请归入对应小节，不要散落在文件末尾。
- 路由按模块拆分：`main/urls.py` → `views/<模块>/urls.py`，子模块再向下 include。
- 页面与接口同文件（function view + `JsonResponse`），未引入 DRF。
- 表名、字段名沿用档案库原始命名（`RS_INFO`、`YW_ZXSHDJ` 等），改名前需同步 `main/utils/field_maps.py`。
- 主线 `master`，远端 `github.com:hsy651117676/myedu`。
- **模板分隔符**：`{{ }}` 属 Django，`[[ ]]` 属 Vue（项目已改 Vue 分隔符）。依赖 Vue 数据的表达式必须用 `[[ ]]`，误写 `{{ }}` 会因 Django 先解析 JS 语法（正则/可选链/`||`）而 500，报 `Could not parse the remainder`。复杂表达式抽到 `setup()` 方法里。


## 运维要点

- 日志：`logs/info.log`（100MB × 10 滚动）、`logs/error.log`（10MB × 10）；`django.request` / `django.security` 的 ERROR 会经 `AdminEmailHandler` 发邮件给管理员（需配好 `EMAIL_*` 与 `ADMINS`）。
- 磁盘规划：扫描件与 PDF 在 `/mnt/raid10`，音乐库在 `/mnt/media`，两者都不在项目目录内，备份策略需单独覆盖。
- 备份：MySQL 平台库用常规 dump 即可；`rs_new` 与扫描文件目录需与业务方约定窗口期。

