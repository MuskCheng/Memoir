# 记忆相册（Memoir）📸

> AI 驱动的照片筛选与推送系统，专为 [ZecTrix Note4 便利贴](https://wiki.zectrix.com) 设计。

一键部署，让 E-Ink 便利贴每天自动推送一张"值得放在桌面"的回忆照片。

---

## ✨ 功能特性

| 特性 | 说明 |
|------|------|
| 🌐 **浏览器管理** | 无需学习命令行，打开浏览器即可操作全部功能 |
| 🎨 **墨纸双主题** | 「墨纸 Ink & Paper」界面：默认浅色纸感，侧栏底部可切换深色主题（暖黑 `#181715`）并记住选择；管理页为细线列表；移动端抽屉导航 |
| 🤖 **三阶段 AI 评分（v1.5.8）** | 规则预检（零 AI）→ 轻量 VLM 分类（landscape/portrait/other/uncertain）→ 四维深度评分（情绪/内容/构图/光影），挡住无意义照片后再花时间深评 |
| 🔁 **一键重新扫描（全库重评，v1.5.8）** | WebUI 操作页「一键重新扫描」二次确认后按当前模型重扫全部照片（含已评分/已推送/已排除），断点续跑、不写推送历史；CLI 等价命令 `python score.py rescan` |
| ✂️ **推送智能裁切（v1.5.9）** | 推送前用 OpenCV 人脸检测定位主体，裁切窗按人脸移动而不是机械居中：竖图保留头与上半身、横图跟随人物、多人优先最大脸、水印压脸自动避让；模型不可用时自动回退居中裁切 |
| 🖼️ **今日推送实际画面（v1.5.10）** | 面板「今日推送」缩略图改为展示实际发到设备的 4:3 画面（裁切/缩放/水印后），推送时缓存到 `DATA_DIR/pushed_cache/`，方便确认保脸裁切与取景范围；旧历史无缓存时按当前裁切规则即时生成 |
| 🎬 **自动忽略视频** | 目录扫描/索引/预检/分类/深评/统计全程跳过 `.mp4/.mov/avi/.mkv/.webm` 等视频文件，不调用 Pillow/ffmpeg，不产生记录与报错 |
| ⚡ **一键全流程** | 点一次按钮完成「建索引 + AI 评分 + 选片推送」，无需分步操作 |
| 📑 **首次启动引导** | 首次运行自动弹出设置向导，引导配置路径、建索引、创建定时任务 |
| 🎯 **规则过滤** | 模糊/截屏/表情包/过暗过曝/文档板书/镜头遮挡 — 低质量照片自动跳过，且不进入 AI 阶段 |
| ⚖️ **年份公平选片** | 兼顾各年份照片，不让某一年垄断推送；年份加成封顶，分数差距实际影响中选概率 |
| 🧹 **无意义照片过滤** | 截图/文档/板书/票据/遮挡/空场景 + AI 判定的物品局部特写，自动排除在推送之外 |
| 🖼️ **自动水印** | 右下角黑色铭牌 + 白色日期文字，像素字体 |
| 🧭 **方向自动纠正** | 选片后按 EXIF Orientation 旋转到正确方向，竖拍/倒置照片不再歪着上屏 |
| 🧠 **模型自动拉取** | 启动自检：模型未安装就在后台自动拉取并重试，进度实时可见，无需手动进容器执行命令 |
| 🚀 **断点续传** | 哈希去重 + SQLite 数据库，中断后自动跳过已处理照片 |
| 🐳 **Docker 一行启动** | 支持 NAS 部署、GPU 加速 |
| 📡 **极趣云推送** | Web UI 点一下直接推送到一台或全部 ZecTrix Note4 设备 |
| 🖥️ **多设备推送** | 设备卡片列表管理多台 Note4：添加/编辑/删除，支持「从云端获取」账号下设备一键预填；一次推送可给全部设备发同一张或每台各一张不同照片 |
| 🌗 **16 灰阶推图** | 每台设备可选 1-bit 黑白（默认）或 4-bit 16 灰阶显示（Note4 固件需 ≥3.7.9） |

---

## 🚀 快速开始（3 分钟）

### Docker（推荐）

```bash
# 1. 下载项目
git clone https://github.com/MuskCheng/Memoir.git
cd Memoir

# 2. 准备目录和水印字体
mkdir -p photos data                # 照片目录 + 数据目录

# 下载水印字体到项目根目录（中文显示必需）
# 下载后解压，将 .ttf 文件重命名为 ark-pixel-12px-monospaced-zh_cn.ttf 放在项目根目录

# 3. 构建并启动服务（首次会自动构建 Docker 镜像，约需 2-5 分钟）
#    配置文件首次运行自动生成，也可通过环境变量覆盖
docker compose up -d

# 5. AI 模型（约 4GB）：v1.3.5 起启动后自动在后台拉取，无需人工干预
#    （进度看 Web UI 面板的「Ollama 状态」卡片；想提前手动拉也可以）
docker compose exec ollama ollama pull qwen3.5:4b
```

> 模型可在 `config.json` 的 `ollama.model` 里更换（如 CPU 备选 `gemma3:4b` 或轻量 `minicpm-v4.6`），见[视觉模型](#-视觉模型)。
> 在配置页「推荐模型」里点「拉取」，或在「自定义模型」填好完整名称后点「拉取」即可，无需进容器执行命令（启动时若发现未安装也会自动补拉）。
> **换模型后必须全库重评**，否则新旧分数混在一起会让选片失真。v1.5.8 起推荐直接在 WebUI 操作页点「一键重新扫描」（二次确认），或执行 `python score.py rescan`。

> **镜像构建说明**：项目包含 `Dockerfile`，首次执行 `docker compose up -d` 会自动构建镜像。
> 也可提前单独构建：`docker compose build`

### 手动上传部署（不通过 Git，v1.5.11）

如果通过 NAS 文件管理器、SCP 等方式把项目手动上传到 NAS，再在项目目录执行 `docker compose up -d --build`，按下面清单取舍：

**需要上传的文件/目录（最小可运行集合）**

```text
Dockerfile
docker-compose.yml
.dockerignore
requirements.txt
config_module.py
filter.py
orientation.py
push.py
score.py
smart_crop.py
models/face_detection_yunet_2023mar.onnx
webui/app.py
webui/health.py
webui/scheduler.py
webui/templates/index.html
webui/static/css/app.css
webui/static/js/app.js
ark-pixel-12px-monospaced-zh_cn.ttf
```

> `README.md`、`DESIGN.md`、`docs/`、`LICENSE`、`.env.example` 不影响运行，可传可不传。

**必须排除（不要上传）**

| 文件/目录 | 原因 |
|---|---|
| `.env` | 含本机 API Key / 设备 MAC 等敏感配置；NAS 使用自己的 `.env` 或环境变量 |
| `config.json` | 本机配置（含设备密钥与本机路径）；NAS 的配置在 `data/config.json`，首次运行自动生成 |
| `data/` | 本机运行数据（评分库、定时任务、推送历史、`pushed_cache/`）；不要覆盖 NAS 的 data |
| `.workbuddy/` | 开发期项目记忆与任务书，非运行所需 |
| `.git/` | Git 历史，手动上传不需要（镜像构建也会排除） |
| `tests/` | 开发测试代码，生产镜像 `.dockerignore` 已排除 |
| `__pycache__/`、`*.pyc`、`*.pyo`、`.pytest_cache/` | Python / pytest 缓存 |
| `photopush.log`、`*.log` | 运行日志，容器会自动重建 |
| `zectrix_today.jpg`、`zectrix_shown.txt`、`zectrix_photo_index.txt`、`push_history.json`、`pushed_cache/` | 运行时产物 |
| `.DS_Store`、`Thumbs.db`、`*.tmp`、`*.swp` | 系统 / 编辑器临时文件 |
| `.vscode/`、`.idea/`、`.claude/` | 本地编辑器配置 |

**注意**

- `models/face_detection_yunet_2023mar.onnx` 必须一起上传：缺少时推送会退回 Haar 级联，人脸检测效果会变差。
- 字体 `ark-pixel-12px-monospaced-zh_cn.ttf` 必须放在项目根目录：中文日期水印需要它（Git 仓库不存字体，手动部署需单独补上）。
- 如果要把本机评分数据迁移到 NAS，只在**备份后**把 `data/zectrix_scores.sqlite` 等必要文件单独拷到 NAS 的 data 目录，不要整个 `data/` 覆盖。
- 上传完成后在项目目录执行 `mkdir -p photos data`（如尚未创建）和 `docker compose up -d --build`；NAS 上已有的 `.env`、`data/` 不要被覆盖。

打开浏览器访问 **http://NAS_IP:5000**，首次启动会自动弹出设置向导。

> **有 NVIDIA GPU？** 编辑 `docker-compose.yml`，取消 Ollama 服务中 `deploy` 部分的注释，安装 [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html) 后重启。

---

## 🌐 浏览器管理（主推操作方式）

Memoir 的所有功能都可以通过浏览器完成，无需接触命令行。

界面采用「墨纸 Ink & Paper」双主题：默认浅色纸感主题，侧栏底部可切换深浅主题，选择保存在浏览器 `localStorage`（键 `memoir-theme`）。左侧导航按「总览（面板/已评分）/ 自动化（定时任务/操作）/ 系统（健康检查/日志/配置/关于）」分组；移动端自动收起为抽屉导航。

界面遵循仓库根目录的 [`DESIGN.md`](DESIGN.md)（墨纸设计规范）：卡片默认无阴影、每屏至多一个填充式主按钮、中文标题用衬线而正文用无衬线、时间/路径/评分用等宽；面板「今日推送」以「左缩略图 + 右信息」行式展示推送结果，缩略图显示实际推送画面（实际发到设备的 4:3 画面：裁切/缩放/水印后，方便确认智能裁切效果），已评分页为瀑布流照片墙 + 右侧详情抽屉。

管理页（定时任务 / 健康检查 / 配置里的设备与推荐模型）统一为**细线列表**：同一区块只保留一张表面卡片，内部行用 hairline 分隔；日志页只有级别标签（ERROR / WARN / DEBUG）使用状态色，正文保持中性；深色主题校准为暖黑（页面底 `#181715`、卡片 `#211F1B`）。

### 首次启动

打开 Web UI 后，**设置向导**会自动弹出，引导你完成 3 步：

| 步骤 | 说明 |
|------|------|
| ① 确认照片目录 | 设置你的照片存放位置 |
| ② 建立索引 | 扫描目录，生成照片清单 |
| ③ 创建定时任务 | 设置每日自动评分和推送时间 |

> 跳过也无妨，随时可以通过页面操作。

### 📊 面板 — 状态总览 + 快捷操作

打开 Web UI 后默认进入「📊 面板」，顶部是**快捷操作区**，最常用的两个功能一步直达：

- **⚡ 一键全流程**：建索引 + AI 评分 + 选片推送（推荐日常入口）
- **📡 选片并推送**：选择「全部设备」或某一台设备后一键推送到 ZecTrix Note4；「今日推送」按**每台设备各自最新一次推送**展示所选日期（默认今天）的结果：单独重推某台设备只会替换它那一行、其它设备保留原照片；相同照片一张图并列出全部设备，不同照片每台设备一行并对应各自照片与推送时间。卡片右上角的日期下拉可回看历史推送（保留最近 30 天内有记录的日期）；推送失败的记录会以「失败」徽标/红色标记展示，并提供「重试」按钮一键重推该照片到对应设备

> 「一键重新扫描（全库重评）」涉及整库重跑、耗时较长，为避免在面板误操作，v1.5.9 起**只在「🔧 操作」页提供入口**（点击后弹出二次确认，主按钮「确认重新扫描」），面板快捷区不再放该按钮；可按当前配置模型重新扫描照片目录并同步索引，对全库所有照片（含已评分、已推送、此前判为「其他」或预检排除的）重跑三阶段流水线，中断可从断点续跑。

下方为系统状态概览：

- **评分概览**：已评分照片数、待处理数、失败数；面板新增三阶段统计（预检通过/排除、分类 landscape/portrait/other/uncertain、深评完成/失败/待处理）
- **任务进度**：除原有 8 项指标外，评分/重新扫描任务会展示预检、分类、深评三段已处理/排除/失败计数
- **Ollama 状态**：
  - 🟢 `模型 ✅` — 服务在线且模型已就绪
  - 🟡 `模型 ⚠️ 未安装` — 服务在线但模型还没装；系统会**自动在后台拉取**，此时显示 `⬇️ 拉取中 37% · pulling …`
  - 🔴 `Ollama 未连接` — 服务没起来，后台线程会持续重试直到它就绪
- **任务进度**：后台任务实时进度条
- **配置摘要**：当前照片目录、AI 模型、推送设备等关键信息

### 🔧 操作 — 完整功能列表

「🔧 操作」页面提供全部功能按钮（日常高频的「一键全流程」「选片并推送」也放到了面板顶部快捷区；「一键重新扫描」仅保留在本页以防误操作）：

| 按钮 | 作用 | 使用时机 |
|------|------|---------|
| 📑 建立索引 | 仅扫描目录，更新照片清单 | 新增照片后 |
| 🤖 AI评分（全量） | 对所有照片逐个 AI 评分 | 需要重新评全部照片 |
| 🔁 一键重新扫描（全库重评，v1.5.8） | 同步照片目录/索引，并用当前模型重跑全库三阶段流水线（含已评分/已排除照片） | 换模型后或想全库刷新时 |
| ⏳ 增量评分 | 只评未评过的新照片 | **日常使用** |
| ♻️ 补评语义字段 | 给老照片补上「主体/景别/回忆价值」，用于过滤截图、文档、物品局部特写 | 升级后跑一次（v1.3.5 起支持） |
| 🎯 选片预览 | 选一张照片但不推送 | 想看今天会推什么 |
| 🔄 重试失败 | 重置并重新评分失败的照片 | 出现批量错误后 |

> 任务执行时自动切到面板的实时进度条，支持中途停止。

### 🖼️ 已评分 — 浏览评分结果

「🖼️ 已评分」页面以**瀑布流照片墙**展示已评分照片（保持原图比例；仅深度评分完成的照片进入此页）：可按评分排序、按**拍摄年份**与场景筛选、按最低分过滤、搜索文件名/描述/标签；点击照片（或键盘 `Enter` / `Space`）打开**右侧详情抽屉**查看大图、AI 描述、标签与亮点，新数据还会展示 AI 分类（中文）与分类理由、情绪价值/内容/构图/光影四维分数及严重问题提示，旧记录或缺失字段优雅降级不报错；`Esc`、点击遮罩或关闭按钮即可关闭。场景以英文枚举存储、中文显示（筛选同时兼容中英文旧值）。

### ⏰ 定时任务 — 设置自动运行

「⏰ 定时任务」页面支持创建和管理定时计划，无需系统级 cron：

| 推荐任务 | 建议频率 | 说明 |
|---------|---------|------|
| 一键全流程 `score_full` | 每 30 分钟 | 增量建索引 + AI评分 + 选片推送（上一轮未结束自动跳过） |
| 选片并推送 `push_push` | 每天 8:00 | 仅选片推送（已有评分时） |
| 补评语义字段 `rescore` | 一次性 | 升级后跑一次（v1.3.5 起支持），给老照片补「主体/景别/回忆价值」 |

> 直接在浏览器里创建，支持 cron 表达式、间隔、一次性三种调度方式。
>
> **模型未就绪时**（刚启动、模型还在后台自动拉取中），评分类任务会自动跳过本次调度并记一条日志（`⏭️ 模型未安装…，跳过本次`），等模型就绪后下次调度自然成功；`同步索引`、`选片推送` 不受影响。

### ⚙️ 配置

所有配置可在浏览器中在线编辑：路径、AI 模型、推送设备、评分。配置页分为「路径 / AI 模型 / 推送设备 / 评分」四个分段标签；页面底部有粘性保存栏，仅当存在未保存修改时才出现，可一键保存或重置。已去掉原来的「当前配置预览」JSON 块。

「🤖 AI 模型」标签区分**选模型**和**取模型**两步：

| 区域 | 说明 |
|------|------|
| **使用模型** | 最终决定本项目评分用哪个模型（下拉 = 已安装模型 + 当前配置的模型，没装的标注**「（未安装）」**，避免保存时被静默替换），选好点底部「💾 保存配置」生效 |
| **推荐模型** | 按本机 CPU 能力精选的 4 个模型（`qwen3.5:4b` 默认 / `gemma3:4b` / `qwen3-vl:4b` / `minicpm-v4.6`），标注体积与适用场景，显示**「✓ 已安装 / ● 使用中」**状态，一键**「拉取」**；详见[视觉模型](#-视觉模型) |
| **自定义模型** | 手动填写**准确的模型名称**（须与 Ollama 仓库完全一致，含冒号后的尺寸），点「拉取」即向 Ollama 发送指令；名称格式会在服务端校验，填错立即报错 |
| **拉取进度** | 有任务时出现进度条（百分比 + 当前阶段），3 秒刷新一次，启动自检触发的自动拉取同样显示在这里 |

「📡 推送设备」标签以设备卡片列表管理多台 Note4：

- 每台设备字段：名称（唯一）、设备 MAC、API Key、API 地址、页面（1–5）、抖动（dither）、显示模式（黑白 1-bit 默认 / 16 灰阶 4-bit）
- 每张卡片支持 编辑 / 删除；不再有「默认设备」概念，推送时在面板选择「全部设备」或某一台设备
- **从云端获取**：调用极趣云 `GET https://cloud.zectrix.com/open/v1/devices`（请求头 `X-API-Key`），列出账号下的设备（`deviceId` / `alias` / `board`），点击即可预填到添加表单
- **删除规则**：被定时任务引用的设备禁止删除；至少保留一台设备；设备改名会同步更新定时任务里的设备引用（`__all__` 为保留字，不可用作设备名）
- 设备以 `config.json` 的 `devices` 数组为唯一来源，`push_settings` 仅作旧版单设备配置的兼容镜像，加载时自动迁移
- **多设备推送方式**：`push_settings.multi_device_mode` 为 `same`（默认，一次选片推送到全部目标设备，只消耗一张）或 `distinct`（每台设备各选一张互不重复的照片）；可在配置页该标签顶部的两段开关中切换
- 面板「选片并推送」在 ≥2 台设备时默认选中「全部设备（当前方式）」；「今日推送」按**每台设备最新一次推送**聚合：单独重推某台设备只替换该设备一行、其它设备保留；多台设备的最新记录同批且方式为相同照片时只显示一张并列出全部设备，否则按设备逐行对应显示（行内带推送时间，行序按配置设备顺序）；无 `batch_id` 的旧记录同样按设备聚合；右上角日期下拉可回看历史日期
- **失败记录与重试**：推送失败（含多设备批次中部分失败）会写入 `push_history.json` 的失败记录（`success: false`、`error`），但不会写入 `shown` 记录、不占用选片名额；面板「今日推送」里失败设备/行标红并带「重试」按钮，点击后调用 `POST /api/push/retry`（内部执行 `push.py push-photo --device 设备 --rel-path 相对路径`），重试成功后才把该照片记入 `shown` 并写入新的成功历史；刷新「今日推送」时只更新对应设备那一行、其它设备不受影响。单台推送也改为**推送成功后才写入已展示记录**

### 📋 日志

浏览器中实时查看运行日志，最新在前，无需翻到底部。日志框**铺满页面宽度**，随浏览器窗口自适应（高度也随视口伸缩），日志行自动换行不产生横向滚动。

已自动过滤两类噪声：HTTP 访问日志（太吵）、以及非 HTTP 流量探测产生的 `Bad request version / syntax` 400（用 `https://` 访问 5000 端口、端口扫描等，与本服务无关）。每 50 次探测会留一条汇总记录，便于发现异常访问。日志页支持关键词搜索、级别筛选、自动刷新开关与一键复制；只有 ERROR / WARN / DEBUG 级别标签着色，行正文保持中性；弹窗均支持 Esc 或点击遮罩关闭。

### ℹ️ 关于

「ℹ️ 关于」页面显示当前版本与更新状态（自动检查 GitHub 最新 Release，离线时优雅降级）、运行环境（Python/系统/已运行时长）与评分数据概览。

---

## 🐳 Docker 部署详情

### 环境要求

| 组件 | 最低配置 | 推荐配置 |
|------|---------|---------|
| CPU | x86_64 4核 | x86_64 8核+ |
| RAM | 8GB | 16GB+ |
| 磁盘 | 10GB | 50GB+ |
| Docker | 24+ | 最新版 |
| GPU（可选）| NVIDIA + CUDA | 显存 ≥6GB |

### 目录结构

```
memoir/
├── docker-compose.yml     # 服务编排（启动全部服务）
├── .env                   # 环境变量配置（可选，从 .env.example 复制）
├── photos/                # 你的照片目录（挂载）
└── data/                  # 数据目录（自动创建）
    ├── config.json        #   配置文件（首次运行自动生成）
    ├── zectrix_scores.sqlite  # 评分数据库
    ├── zectrix_photo_index.txt  # 照片索引
    ├── zectrix_shown.txt  #   已推送记录（跨年自动重置）
    ├── zectrix_today.jpg  #   当前推送输出图片
    ├── pushed_cache/      #   已推送画面缓存（面板"今日推送"缩略图展示实际发送画面）
    └── push_history.json  #   推送历史（面板"今日推送"卡片）
```

### 更新 / 重建镜像

更新代码后，前端静态资源（`webui/static/`）和模板都打包在镜像内，需要重新构建 `webui` 镜像才能生效：

```bash
git pull
docker compose build webui && docker compose up -d webui
# 或一步完成全部服务：
docker compose up -d --build
```

- 前端为本地静态文件（`webui/static/css/app.css` + `webui/static/js/app.js`），零构建、无外部 CDN/在线字体，随镜像打包
- `/data` 卷里的 `config.json` 会保留，启动时自动迁移到新的多设备模型（旧 `push_settings` 迁移为 `devices[0]`），无需手动改配置

### 环境变量

可通过环境变量覆盖配置，无需手动编辑 config.json：

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `OLLAMA_BASE_URL` | `http://ollama:11434` | Ollama 服务地址 |
| `OLLAMA_MODEL` | `qwen3.5:4b` | AI 模型 |
| `CPU_THREADS` | `0`（自动检测）| CPU 线程数 |
| `API_KEY` | — | 极趣云 API Key（旧版兼容：仅作用于第一台设备 `devices[0]` 与 `push_settings`） |
| `DEVICE_MAC` | — | 设备 MAC 地址（旧版兼容：仅作用于第一台设备 `devices[0]` 与 `push_settings`） |
| `PHOTO_DIR` | `/photos` | 照片目录 |
| `DATA_DIR` | `/data` | 数据目录 |
| `FILTER_ENABLED` | `true` | 是否启用规则过滤 |
| `EXIF_AUTO_ROTATE` | `true` | 推送前是否按 EXIF 方向旋转照片到正确方向 |
| `CONTENT_FILTER_ENABLED` | `true` | 是否排除截图/文档/物品局部特写等无意义照片 |

### GPU 加速

编辑 `docker-compose.yml`，取消 GPU 配置注释，安装 [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html) 即可。

---

## ⚙️ 配置指南

配置文件首次运行自动生成，也可以在 Web UI「⚙️ 配置」页面在线编辑。

### 核心配置项

```json
{
  "paths": {
    "photo_dir": "/photos",              // 照片目录
    "project_dir": "/data",              // 数据目录（索引、数据库）
    "score_db": "/data/zectrix_scores.sqlite"
  },
  "ollama": {
    "base_url": "http://ollama:11434",   // Docker 内使用服务名；本地运行改为 http://localhost:11434
    "model": "qwen3.5:4b",               // 视觉模型，可换成 gemma3:4b / qwen3-vl:4b / minicpm-v4.6
    "num_thread": 0,                     // 0=自动检测CPU核心数
    "temperature": 0.15,                 // 深度评分温度（v1.5.8 默认低温度 0.15，可配置 0.1–0.2）
    "disable_think": true                // 关闭模型的"思考"输出，避免污染 JSON
  },
  "classification": {                    // v1.5.8 轻量分类阶段（复用同一模型，成本更低）
    "max_side": 320,
    "temperature": 0,
    "num_predict": 96,
    "disable_think": true
  },
  "devices": [
    {
      "name": "客厅 Note4",                 // 显示名称，唯一
      "device_mac": "AA:BB:CC:DD:EE:FF",   // 设备 MAC 地址
      "api_key": "zt_xxx",                 // 极趣云 API Key
      "api_base": "https://cloud.zectrix.com/open/v1/devices",
      "page_id": 1,                        // 推送页面（1–5）
      "dither": true,                      // 1-bit 模式下的抖动；16 灰阶模式无效
      "bit_depth": 1                       // 1=黑白 1-bit（默认），4=16 灰阶
    }
  ]
}
```

> - `devices` 数组是**唯一的设备来源**，每项字段：`name`（唯一）、`device_mac`、`api_key`、`api_base`、`page_id`（1–5）、`dither`、`bit_depth`（1 或 4，默认 1）
> - 没有「默认设备」概念：`devices` 中所有设备平级；推送时在面板选择「全部设备」或某一台设备。CLI 不传 `--device` 时推送到**全部设备**
> - `push_settings` 仅作为旧版单设备配置的兼容镜像：加载时自动把旧配置迁移到第一台设备 `devices[0]`，保存第一台设备时同步更新；`cleanup_old_images`、`multi_device_mode` 等非设备字段仍保留在其中
> - `push_settings.multi_device_mode`：`same`（默认，多设备同一照片）/ `distinct`（多设备各选一张互不重复）；旧配置缺失时自动回退 `same`
> - 环境变量 `API_KEY` / `DEVICE_MAC` 只作用于第一台设备（`devices[0]`，旧版单设备兼容）和 `push_settings`，不会影响其他设备；多设备请在配置页或 `devices` 数组里维护

多设备示例：

```json
{
  "devices": [
    {
      "name": "客厅 Note4",
      "device_mac": "AA:BB:CC:DD:EE:FF",
      "api_key": "zt_xxx",
      "api_base": "https://cloud.zectrix.com/open/v1/devices",
      "page_id": 1,
      "dither": true,
      "bit_depth": 1
    },
    {
      "name": "书房 Note4",
      "device_mac": "11:22:33:44:55:66",
      "api_key": "zt_xxx",
      "api_base": "https://cloud.zectrix.com/open/v1/devices",
      "page_id": 2,
      "dither": false,
      "bit_depth": 4
    }
  ]
}
```

### 🧭 照片方向纠正

手机竖拍、相机倒持拍摄的照片会在 EXIF 里写入方向（Orientation）标签：像素本身可能是"横躺"的。
Memoir 在选片之后、裁切缩放之前会按这个标签把照片旋转到人眼看到的正确方向（默认开启）：

- 竖拍照片按竖构图裁切，不会连同画面一起"躺倒"上屏
- 倒置照片恢复到正常朝向
- HEIC 之外的主流格式（JPEG/PNG/WebP 等带 EXIF 方向标签）均支持

如确认照片方向已全部正常，可在 `config.json` 中关闭：

```json
{
  "image_processing": {
    "exif_auto_rotate": false
  }
}
```

Docker 部署也可用环境变量 `EXIF_AUTO_ROTATE=false` 关闭。

### ✂️ 推送智能裁切（v1.5.9）

推送前，`process_image()` 在 EXIF 方向转正之后会根据主体锚点移动 4:3 裁切窗（裁切尺寸不变，只改变位置），不再机械居中：

- **锚点优先级**：人脸检测（`opencv-python-headless` + 随仓库提供的 YuNet 模型 `models/face_detection_yunet_2023mar.onnx`；模型缺失时回退 OpenCV 自带 Haar 级联）→ 深度评分顺带输出的 VLM 主体位置 → 构图兜底（竖图略上移保留上半部）→ 居中。
- **竖图（头肩构图）**：裁切窗上边按人脸位置 + 头顶留白（约为脸高的 0.5 倍或窗高的 10%）定位，保证人脸完整、眼睛大致在上部，优先裁掉底部/腿部背景，保留头部与上半身。
- **横图（左右移动）**：保持完整高度，按人脸水平位置左右移动裁切窗，人脸四周留约 18% 安全边距。
- **多人**：尽量把最多的人脸纳入同一窗口；放不下时优先保证最大/最靠前的人脸完整，不再因平均中心把所有人都切到边缘。
- **水印避让**：日期水印默认右下角；若与输出图上的人脸重叠，自动移到左下角或右上角。
- **异常回退**：关闭 `smart_crop`、OpenCV/模型异常或检测失败时自动回到原居中裁切，不会导致推送失败。
- **配置（`config.json` → `image_processing`）**：`smart_crop`（默认 `true`）、`smart_crop_face_model`、`smart_crop_headroom_ratio`、`smart_crop_vertical_bias`、`smart_crop_watermark_avoid` 等，详见下方配置说明。
- **日志**：每次裁切记录 `裁切[face|vlm|fallback|center] 源图 WxH 裁切框 (left,top,w,h) 人脸 N 个 水印 br`，便于排查实际效果；只对推送时的临时图做内存检测，不保存任何人脸特征或身份信息。

### 🌗 16 灰阶显示（bitDepth=4）

把设备配置的 `bit_depth` 设为 `4`（或在 WebUI 添加/编辑设备时选择「16 灰阶 4-bit」）：

- **固件要求**：Note4 固件需 **≥3.7.9**
- **行为差异**：`bit_depth=4` 时推送请求带 `bitDepth=4`；`bit_depth=1`（默认）不发送 `bitDepth`，与原 1-bit 请求一致
- **抖动**：16 灰阶模式下 `dither` 无效，云端始终抖动
- **失败排查**：推送失败时日志会带 HTTP 状态码与响应体摘要，可在「📋 日志」中查看响应体，最常见原因是固件版本过低

---

## 📖 CLI 命令（进阶用户）

所有 CLI 命令均可在 Web UI「🔧 操作」页面一键完成。以下供自动化脚本或排查问题使用。

```bash
# 一键全流程（建索引 + 评分 + 选片推送）
python score.py auto --build-index --push

# 建立索引
python score.py index /photos -o /data/index.txt

# 全量评分
python score.py auto

# 增量评分（日常使用）
python score.py run

# 补评/重评语义字段（v1.3.5 新增）
#   不带参数：只给缺少「主体/景别/回忆价值」的老照片补评
#   --all：全库重新评分（规则过滤与语义判定都会刷新）
python score.py rescore
python score.py rescore --all

# 一键重新扫描（全库重评，v1.5.8 新增，与 WebUI「一键重新扫描」共用实现）
#   同步照片目录/索引 → 预检 → AI 分类 → 深度评分；含已评分/已排除/已推送照片
#   支持中断续跑、单张失败不中断；不推送、不写 push_history、不改 shown
python score.py rescan
python score.py rescan --dry-run    # 仅同步索引并预览待处理数量，不执行重评/不写断点

# 选片并推送全部设备（按 multi_device_mode 分发：same 同图 / distinct 各不同图）
python push.py push
python push.py push --all

# 只推指定单台设备：按设备名匹配，找不到时按 MAC（大小写不敏感）兜底
python push.py push --device "客厅 Note4"
python push.py push --device AA:BB:CC:DD:EE:FF

# 重试某张照片到指定设备（面板「重试」按钮的等价命令；相对路径见推送历史）
python push.py push-photo --device "书房 Note4" --rel-path "2023/0701/IMG_0001.jpg"

# 一键全流程：默认全部设备，也可只推某一台
python score.py auto --push
python score.py auto --push --device "书房 Note4"

# 查看统计
python score.py stats

# 查看高分照片
python score.py top --limit 10

# 按场景搜索
python score.py search 风景

# 重试失败照片
python score.py retry
```

> 不传 `--device`（或显式 `--all`）时推送到全部已配置设备；`--device` 与 `--all` 互斥。`--device` 找不到匹配设备，或该设备缺少 MAC / API Key 时会明确报错并以非 0 退出，不会回退到别的设备。
> 全部设备模式下先校验所有目标设备的 MAC/API Key（任意一台缺失即整体退出，不消耗选片记录），再按 `multi_device_mode` 推送；任一台失败不影响其余设备，最终退出码非 0。推送历史每条记录带 `mode`（`single` / `same` / `distinct`）、同批次共享的 `batch_id`、`success` 与失败时的 `error`；失败记录同样保留在推送历史中，可在面板重试。

### 🧹 无意义照片过滤

选片推送前会自动排除两类对"日常回忆"没有价值的照片，**已默认开启**：

| 层级 | 判定方式 | 覆盖内容 |
|------|---------|---------|
| 规则层 | 文件名 + 分辨率 + 画面特征（零成本） | 截图、录屏、表情包、缩略图、书页/票据/板书/PPT 等文档类、镜头遮挡、大面积纯色、模糊/过暗/过曝 |
| 语义层 | AI（复用现有 VLM，每张只多输出 3 个字段） | 屏幕类翻拍、文档资料一律排除；**物品/美食的局部特写排除，完整主体（全景/中景）保留** |

```json
{
  "content_filter": {
    "enabled": true,
    "apply_to_push": true,              // false = 只记录不排除
    "reject_document_like": true,       // 文档/板书/票据/PPT 类画面
    "reject_blocked_lens": true,        // 镜头遮挡/大面积纯色
    "reject_empty_scene": false,        // 空场景弱判（误杀略高）
    "ai_enabled": true,
    "exclude_subjects": ["文档", "屏幕"],
    "exclude_detail_subjects": ["物品", "美食"],   // 这些主体只保留全景/中景
    "exclude_low_memory": false                  // 打开后 AI 判「回忆价值=低」也排除（较激进）
  }
}
```

**回填历史照片**（新字段只对新评分生效，老照片默认放行不会误杀）：

```bash
python score.py rescore           # 只补评缺语义字段的照片
python score.py rescore --all     # 全库重新评分
```

> 候选池被清空时会在日志明确提示并给出调整建议，不会静默不推送。

### 🧠 三阶段评分流水线（v1.5.8）

v1.5.8 把评分拆成「规则预检 → 轻量 AI 分类 → 深度识别/评分」三个阶段；增量评分、全量评分与一键重新扫描（全库重评）共用同一套实现。

**① 规则预检（`filter.py`，零 AI 调用）**
- 复用并增强既有过滤规则：截图/缩略图/录屏、文档/票据/板书/PPT、动态图、镜头遮挡/大面积纯色、模糊、过暗/过曝、尺寸/比例/文件名/EXIF 软件标记等。
- 未通过规则的照片直接终止流水线：不调用任何 AI（既不分类也不深评），通过状态、分类（预检类别）与拒绝原因持久化到数据库，并在日志记录排除原因。
- 截图判定更稳健：仅分辨率/比例特征命中时还需要辅助证据（PNG、截图文件名、EXIF 软件标记或缺少相机 EXIF），避免误杀普通高分辨率照片。
- 阈值仍由 `config.json` 的 `filter_rules` 段调整；`filter_rules.enabled=false` 时所有照片直接放行并继续后续 AI 阶段。
- **视频文件完全忽略**：目录扫描、索引、预检、分类、深评、统计与日志都会跳过 `video_extensions`（默认含 `.mp4/.mov/.avi/.mkv/.webm/.m4v/.3gp/.flv/.wmv/.mts/.ts` 等），绝不打开 Pillow/ffmpeg，不产生视频记录或错误；混有视频的目录只处理配置的图片扩展名。旧版本遗留的视频记录会在同步索引/重评时自动清理。

**② 轻量 AI 分类（`classification` 段，复用同一个配置模型）**
- 只要求模型输出 `landscape`（风景）/ `portrait`（人像）/ `other`（其他）/ `uncertain`（不确定）与一句简短理由；为控成本不做模型切换，使用更小的 `classification.max_side`（默认 320）、更严格的 `num_predict`（默认 96）、`temperature=0` 且关闭思考。
- 判定口径：人物 + 风景以主体/构图比例判定；宠物 + 人物归为 `portrait`；只有宠物单独出现归为 `other`。
- `other` 直接终止：不进入深度评分、不写入已评分图库、永远不会成为推送候选，但结果、模型与时间仍会落库；`uncertain` 继续进入深度评分；分类结果/模型/时间可追溯，中断后可从断点续跑。

**③ 深度识别与评分（仅有通过预检且分类为 landscape/portrait/uncertain 的照片）**
- 提示词要求模型给出四个 0–10 分维度并附锚点说明：`emotion`（情绪价值）、`content`（内容）、`composition`（构图）、`lighting`（光影）；**总分由程序按权重计算，忽略模型自评分**：默认情绪 35% / 内容 30% / 构图 20% / 光影 15%，可在 `scoring.dimension_weights` 调整。加权结果写入 `vlm_score`，四个维度分别持久化在独立列。
- 保留 `description` / `tags` / `scene` / `highlights` / `issues` / `subject` / `shot` / `memory` 字段，并新增最终分类（可覆盖初步分类，例如初步 `uncertain` 深评后判定 `other` 则不入选）。
- `scene` 统一归一化为英文枚举：`landscape / portrait / food / pet / architecture / night / document / other`；前端显示中文，旧中文场景值在存储展示与筛选匹配中继续兼容。
- 评分前按 EXIF Orientation 旋转图片（复用 `orientation.py`），竖拍/倒置照片不再带着错误方向送模型；深度评分默认低温度（`ollama.temperature=0.15`，可配置 0.1–0.2）且关闭思考。
- 严重问题（模糊/失焦/严重过曝/遮挡/无主体等，关键词可配置）默认按 `scoring.severe_issue_penalty`（默认 1.5）从总分扣罚；将 `scoring.exclude_severe_issues` 设为 `true` 可直接排除。既有 `content_filter` 主体/景别/回忆价值语义过滤规则继续生效。

**选片与推送门槛**
- 只有「通过预检 + 完成深度评分 + 分类为 `landscape`/`portrait`（或 `uncertain` 的深评最终结果为风景/人像）」的照片才可能被选中；`other` 与预检失败照片永不入选。
- `scoring.min_score_threshold` 现在会真正过滤候选（默认 `0` 表示不限制）；`scoring.scene_weights` 对齐英文场景枚举生效（旧中文值自动归一化匹配）。
- 保留已展示衰减 `decay_factor`、年份公平轮盘赌与多设备 `same`/`distinct`。年份加成按 `year_bonus_per_year`（默认 0.1）计算并由 `year_bonus_cap`（默认 1.25）封顶，加上评分权重平方放大分差，老照片的年份加成不会压过近期明显更高分的照片。
- 升级前的历史记录（没有新字段）仍可正常展示与入选；执行一次一键重新扫描（全库重评）/全库评分后即按新规则生效。推送历史、`shown`、设备配置、推送协议与今日推送聚合语义均未改变。

**一键重新扫描（全库重评）**
- WebUI 操作页「一键重新扫描」入口：点击后弹出二次确认，说明将使用**当前配置模型**重扫**全库所有照片**、耗时长、不可与其他评分/推送/定时任务并发、不触发推送也不修改推送历史/已展示记录。
- 语义：重新扫描配置的照片目录并同步索引（新增入库、清理已删除照片与遗留视频记录），对全库所有照片（包括此前已评分、已推送、判为「其他」或预检排除的照片）重跑三阶段，记录本次模型与时间；每张结果独立落库，单张失败只记录错误并继续，后续重评会自动重试失败项。
- 支持随时停止/中断与断点续跑；中断或未完成时旧结果仍然可用、不会清空图库，已重评照片在新结果产生时覆盖旧结果；全部完成后所有评分均来自当前模型。
- 复用后台任务互斥：与评分、推送、定时任务等互斥，重复/并发触发会被安全拒绝（HTTP 409 /「已有任务」提示）。进度面板按「预检 / 分类 / 深评」显示已处理、排除、失败计数，完成后自动刷新面板、已评分图库与统计。
- CLI 等价入口（与 WebUI 共用同一实现）：`python score.py rescan`（`--dry-run` 仅同步索引并预览待处理数量，不执行重评、不改写评分结果或重评断点）。

```json
{
  "classification": {
    "max_side": 320,
    "temperature": 0,
    "num_predict": 96,
    "disable_think": true
  },
  "scoring": {
    "min_score_threshold": 0,
    "decay_factor": 0.15,
    "dimension_weights": {
      "emotion": 0.35,
      "content": 0.30,
      "composition": 0.20,
      "lighting": 0.15
    },
    "severe_issue_penalty": 1.5,
    "exclude_severe_issues": false,
    "severe_issue_keywords": ["模糊", "失焦", "过曝", "遮挡", "无主体"],
    "scene_weights": {
      "landscape": 1.0, "portrait": 1.0, "food": 0.9, "pet": 0.9,
      "architecture": 0.95, "night": 0.85, "document": 0.3, "other": 0.7
    },
    "year_bonus_enabled": true,
    "year_bonus_per_year": 0.1,
    "year_bonus_cap": 1.25
  },
  "video_extensions": [".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".3gp", ".flv", ".wmv", ".mts", ".ts"]
}
```

> **数据迁移**：启动/连接数据库时通过既有幂等迁移（`ensure_photo_scores_columns`）自动补齐预检状态、分类结果/模型/时间、四维分数、最终分类、严重问题标记、重评 run_id/时间等新列，并新建 `rescan_state` 断点表；不会破坏已有 `photo_scores`、`push_history.json`、`shown` 与配置结构。旧 `config.json` 加载时自动补齐 `classification`、评分新字段、`video_extensions` 等默认值，并补齐常见手机截图分辨率/极窄长屏幕比例（保留已有自定义项）；旧版默认 `ollama.temperature=0.7` 迁移为 0.15（自定义其他温度保持不变）。

### 🤖 视觉模型

默认使用 **`qwen3.5:4b`**（约 3.4GB）理解照片内容、生成评分与描述：

- 4B 级统一多模态模型，视觉理解与中文描述质量/速度平衡，适合纯 CPU 的 NAS
- 评分、描述、场景、主体、景别、回忆价值全部由同一个模型一次输出
- 相比 7B/9B 视觉模型，在 8 线程 CPU 上单张耗时低得多；9B 质量更高但纯 CPU 全库评分慢数倍，不建议作为默认

推荐清单（配置页可一键拉取，改 `ollama.model` 即可切换）：

| 模型 | 体积 | 适合场景 |
|---|---|---|
| `qwen3.5:4b`（默认） | 约 3.4GB | 质量与速度平衡，中文照片描述稳 |
| `gemma3:4b` | 约 3.3GB | CPU 备选：描述自然、速度较快；内部固定缩放图像，尺寸压力小 |
| `qwen3-vl:4b` | 约 3.3GB | 识别精度更高（文档/细节更强），但思考型推理偏慢，纯 CPU 日常全库不推荐 |
| `minicpm-v4.6` | 约 1.6GB | 极致轻量（1.3B），CPU 最快，质量略低 |

> 纯 CPU 建议停留在 4B 以内；`qwen3-vl:4b` 在部分 Ollama 版本下关闭思考参数可能无效导致更慢，切换前先用 `--limit 20` 试跑对比。

> **启动 CPU 说明**：启动时的模型预热已限制为只生成 1 个 token 并关闭思考（`num_predict=1`、`think=false`、`keep_alive=5m`），不会像旧版那样因无限制生成把 Ollama CPU 长时间拉满；首次加载模型时仍会有短暂的加载 CPU 峰值，属于正常现象。
>
> ⚠️ **换模型后必须全库重评**（WebUI 操作页「一键重新扫描」或 `python score.py rescan`）：不同模型的分数不可横向比较；重新扫描会用当前模型重跑全部照片并更新模型/时间记录。
> 建议先 `python score.py auto --limit 20` 验证：JSON 解析成功率 >95%、描述与「主体/景别/回忆价值」判读正常，再全量跑。
> 若模型输出里混入思考/推理文字导致解析失败，把 `ollama.disable_think` 保持 `true`（默认已开启）。

---

## 📁 项目结构

```
memoir/
├── score.py                 # AI 评分引擎 + 索引构建（score.py index）
├── push.py                  # 选片 + 推送
├── filter.py                # 规则过滤 + 无意义内容判定
├── orientation.py           # 照片方向检查与修正（EXIF Orientation）
├── config_module.py         # 统一配置模块 + 路径工具
├── DESIGN.md                # WebUI 设计规范（墨纸主题 token / 组件 / 页面规则）
├── Dockerfile               # Docker 构建
├── docker-compose.yml       # Docker 编排
├── webui/                   # 🌐 Web 管理面板（主推入口）
│   ├── app.py               #   Flask 后端
│   ├── health.py             #   启动自检 + 环境检测
│   ├── scheduler.py          #   定时任务
│   ├── static/
│   │   ├── css/app.css       #   墨纸双主题样式（遵循 DESIGN.md）
│   │   └── js/app.js         #   前端交互逻辑
│   └── templates/index.html  #   页面结构骨架
└── docs/
    └── local-operation-guide.md  # 大批量照片处理指南
```

> 📥 `ark-pixel-12px-monospaced-zh_cn.ttf`（水印字体）需自行下载，见 [FAQ](#水印字体在哪下载)。

---

## 📊 性能参考（i5-12500H / CPU 模式）

> 下表为 `qwen2.5vl:7b` 时代的实测值。自 v1.3.5 默认模型换成 `qwen3.5:4b`（更小、prompt 更短）后，单张耗时会明显低于表中数值，建议以 `--limit 100` 实测为准。

| 图片缩放 | 单张耗时 | 1,000 张 | 10,000 张 |
|---------|---------|----------|----------|
| 512px（默认）| ~55 秒 | ~15 小时 | ~6.4 天 |
| 384px（快速）| ~35 秒 | ~10 小时 | ~4 天 |

- **规则过滤**：毫秒级，自动标记约 20-30% 低质量照片（截图、文档、连拍等），未通过者零 AI 调用
- **三阶段流水线（v1.5.8）**：轻量分类使用 320px 小图 + 96 token 上限（temp=0、关闭思考），`other` 直接终止不再深度评分；仅 landscape/portrait/uncertain 进入四维深评，显著降低无效推理成本
- **视频文件**：目录扫描/索引阶段即忽略，不打开、不评分、不统计
- **无意义照片过滤**：规则层同样毫秒级；语义层复用同一次 AI 评分，无额外开销
- **GPU 加速**（NVIDIA）：预计提速 3-5 倍
- **增量处理**：每天新增 ≤50 张，几分钟完成

---

## ❓ 常见问题

### 没有 NVIDIA GPU 能用吗？
能。本项目设计目标就是 CPU 也能跑，图片已缩放到 512px。

### 水印字体在哪下载？
水印使用的像素字体 [Ark Pixel Font](https://github.com/TakWolf/ark-pixel-font/) 是开源项目。
项目仓库不包含字体文件，请自行下载。

> 缺少字体不影响主要功能运行，水印会回退使用系统默认字体（中文可能显示异常）。

### 模型没安装，系统会自动拉吗？
会。启动时自检（v1.3.5 新增），无需人工干预：

- Ollama 在线但模型没装 → **后台自动拉取**，拉完自动预热；进度在面板「Ollama 状态」卡片实时显示（`⬇️ 拉取中 37%`），日志页也会记录每 20% 的进度
- Ollama 还没起来 → 前 3 次每分钟重试，之后每 5 分钟，一直重试到成功
- 模型名写错 / 仓库不存在 → **立即停止**并提示检查配置中的模型名（这类错误重试也没用，不会刷屏）

拉取期间定时评分类任务会自动跳过本次调度（见「⏰ 定时任务」），不会因为缺模型刷一堆报错。
想手动触发：配置页「推荐模型」点「拉取」，或在「自定义模型」填名称后点「拉取」（等价于调 `POST /api/models/pull`）。

### 日志里一堆 `Bad request version` 400 报错？
那不是本服务的问题：报文里那串乱码是 TLS 握手字节，说明有人在用 **`https://` 打到 5000 这个纯 HTTP 端口**（浏览器/HSTS 自动升级、反向代理后端误配成 HTTPS、端口扫描都会这样）。

这类噪声已在日志里过滤掉，只留每 50 次的汇总记录。想根治：确认用 `http://` 访问；若前面挂了反向代理，后端协议选 **HTTP**（TLS 终止应放在代理层）。

### 怎么排查问题？
1. 看 Web UI「📋 日志」页（最新在前）
2. 检查 Ollama：`curl http://localhost:11434/api/tags`（Docker 内用 `http://ollama:11434`）
3. Web UI「🔧 操作」→ 试跑「⏳ 增量评分」，观察实时进度与错误信息

### 数据库在哪？
配置文件中的 `paths.score_db`（默认 `/data/zectrix_scores.sqlite`），单文件可直接拷贝迁移。

### 想换 / 换回 AI 模型怎么办？
改 `config.json` 的 `ollama.model` 一个字段即可，无需改代码；Docker 部署也可以直接改 `.env` 的 `OLLAMA_MODEL`：

```bash
# 例：换轻量的 minicpm-v4.6 或 CPU 备选 gemma3:4b —— 配置页「推荐模型」里点「拉取」即可
#    （或在「自定义模型」输入框填完整名称后点拉取）；习惯命令行的话等价于：
docker compose exec ollama ollama pull minicpm-v4.6
sed -i 's/^OLLAMA_MODEL=.*/OLLAMA_MODEL=minicpm-v4.6/' .env
docker compose up -d webui
```

改完在 WebUI 操作页点「一键重新扫描」（二次确认），或执行 `python score.py rescan` 用当前模型重跑全库（不同模型分数不可横向比较）；重新扫描会同步新增/删除照片并重跑所有照片（含此前已排除或判为「其他」的），中断可续跑，不会推送或改动推送历史/已展示记录。
备选见[视觉模型](#-视觉模型)，若输出里混入推理文字导致解析失败，确认 `ollama.disable_think` 为 `true`。

> **已部署的机器升级注意**：默认模型需要较新的 Ollama。升级项目后先
> `docker compose pull && docker compose up -d ollama`，再拉模型，否则可能报 412 / 无法加载。
> Ollama 版本可用 `docker compose exec ollama ollama --version` 查看。

### 截图、文档、物品局部特写被推送了怎么办？
这些由[无意义照片过滤](#-无意义照片过滤)拦截。如果还在推：

1. 先确认过滤开着：`content_filter.enabled` / `apply_to_push` 均为 `true`
2. 老照片可能还没有语义字段，跑一次 `python score.py rescore` 补评
3. 想更激进就把 `content_filter.exclude_low_memory` 打开（AI 判「回忆价值=低」也排除）

### 推送变少了 / 提示候选池为空？
`content_filter` 可能过滤过度。日志会打印当前候选数量和「排除 N 张」的提示，按需放宽：

- `apply_to_push: false` 临时关掉推送侧过滤（仍会记录）
- `reject_document_like` / `reject_blocked_lens` / `exclude_detail_subjects` 逐项调
- 只对某类照片误判时，把该主体从 `exclude_subjects` 里去掉

### 推送的照片方向是倒的 / 被切错了主体？
见[照片方向纠正](#-照片方向纠正)。默认按 EXIF Orientation 自动旋转；若照片本身是横竖混排的扫描件，可临时设 `image_processing.exif_auto_rotate: false`。

### 为什么有些照片没有 AI 评分 / 为什么视频没有出现在任何列表？
- 未通过规则预检的照片（截图、文档、模糊、过暗等）会在第一阶段终止，不调用 AI；结果与原因会记录在数据库中，可通过日志查看。
- 轻量分类为 `other`（静物/物品等非风景人像）的照片不会再深度评分，也不会进入「已评分」或推送候选。
- 视频文件（`.mp4/.mov/.webm` 等）在扫描/索引阶段即被完全忽略，不会打开、不会建记录、也不会报错；目录里混有视频时只处理图片扩展名。
- 升级前的旧照片没有新字段仍可正常入选与展示；想要全部按新规则刷新，点「一键重新扫描」或运行 `python score.py rescan`。

### 一键重新扫描（全库重评）为什么被拒绝 / 中断后怎么办？
一键重新扫描（全库重评）与评分、推送、定时任务互斥，同一时间只允许一个后台任务；重复点击会提示「已有任务」并返回 409。任务执行中可点击「停止」；中断或单张失败都不会清空图库，旧结果保持可用，下次执行会从断点继续并自动重试失败照片，全部完成后所有评分来自当前模型。

---

## ⚖️ 开源协议

[MIT License](LICENSE) — 自由使用、修改、发布。

## 🔗 相关链接

- [ZecTrix Note4 产品页](https://wiki.zectrix.com)
- [大批量照片本地处理指南](./docs/local-operation-guide.md)
- [Ollama](https://ollama.com)
