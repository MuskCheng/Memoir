# 📖 本地大批量照片操作指南

> 适用于数千到数万张照片的本地全量处理场景。
> 如果你的照片库达到 3000+ 张，VLM 推理需要数十小时，本指南教你如何高效完成。
>
> 🟩 **Windows 用户请注意**：本文档以 Linux/macOS 为例，Windows 下的关键差异：
> - 命令使用 `python` 而非 `python`（安装时请勾选「Add Python to PATH」）
> - 无 `nohup` 命令，建议使用 Web UI 面板的后台进程管理替代
> - 路径分隔符可用 `\` 或 `/`，建议在 `config.json` 中使用 `\\` 或 `/`
> - `cat` → `type`，`grep` → `findstr`，`wc` → 用 PowerShell 的 `Measure-Object`
> - **强烈建议使用 Web UI 的「🔧 操作」页面执行评分**，自带实时进度条和后台进程管理

---

## 📋 目录

1. [核心流程概述](#核心流程概述)
2. [环境准备](#环境准备)
3. [NAS 照片挂载](#nas-照片挂载)
4. [建立索引](#建立索引)
5. [全量评分](#全量评分)
6. [导出与迁移](#导出与迁移)
7. [Web 管理面板](#web-管理面板)
8. [定时任务配置](#定时任务配置)
9. [性能调优](#性能调优)
10. [常见问题](#常见问题)

---

## 核心流程概述

v1.5.8 起每张照片按**三阶段流水线**处理，并且本地批量处理与 Docker/NAS 日常运行可分工协作：

```
每张照片：规则预检（零 AI）→ 轻量 AI 分类 → 深度四维评分
          ├─ 未通过预检/其他：立即终止，不进入深评
          ├─ 分类 other：不深评、不进已评分、不作推送候选
          └─ 分类 uncertain：继续深评，以深评最终分类为准

                     本地 PC（耗时任务）
                     ┌────────────────────────────┐
                     │  ① mount NAS 照片           │
                     │  ② python score.py index   │ ← 扫描所有图片（自动忽略视频）
                     │  ③ python score.py auto    │ ← 三阶段评分（数小时~数天）
                     │  ④ python score.py export  │ ← 导出 JSONL
                     └──────────┬─────────────────┘
                                │ 拷贝 results.jsonl
                                ▼
                     Docker / NAS（日常运行）
                     ┌────────────────────────────┐
                     │  ⑤ score.py import          │ ← 导入评分结果
                     │  ⑥ score.py run（每日）      │ ← 增量评分（仅新增）
                     │  ⑦ push.py push（每日）      │ ← 选片推送
                     │ ⑧ WebUI「一键重新扫描」/rescan│ ← 换模型或全库刷新
                     └────────────────────────────┘
```

**为什么分两阶段部署？**

| 问题 | 解决方式 |
|------|---------|
| VLM 推理极慢（55s/张） | 本地 PC 有更强的 CPU，扛得住；规则预检零成本先挡掉截图/文档/模糊等，轻量分类也会挡住 `other` 减少深评调用 |
| NAS / Docker 环境受限 | 只需跑增量，每天几分钟 |
| 全量结果怎么搬到目标环境 | JSONL 导出，极小（1 万条约 2MB） |
| 中断后能否续跑 | 哈希去重 + SQLite 断点续传；一键重新扫描（全库重评）亦有独立断点状态 |
| 换模型后如何让全库一致 | 一键重新扫描（全库重评；WebUI 二次确认 / `python score.py rescan`） |

---

## 环境准备

### 硬件要求

| 项目 | 最低 | 推荐 |
|------|------|------|
| CPU | 4核 | 8核+（12-16核最佳） |
| RAM | 8GB | 16GB+ |
| 磁盘空间 | 10GB | 照片所在盘剩余 50GB+ |
| 网络 | — | 千兆（挂载 NAS 流畅） |

> 🌟 **CPU 核心数最关键**：Ollama 的 `num_thread` 参数直接决定推理速度。
> 本机 i5-12500H（12核/16线程）→ 每张 ~55 秒。
> ⚡ `config.json` 中 `num_thread` 已默认为 `0`（自动检测），无需手动设置。
> 自动规则：检测 CPU 核心数，保留 2 核给系统，其余全用于推理。

### 软件要求

```bash
# Python 3.8+
python --version

# 安装依赖
pip install Pillow requests  # Windows 下同样用这条命令

# Ollama
curl -fsSL https://ollama.com/install.sh | sh
ollama pull qwen3.5:4b
```

### 配置文件

从 `config.json` 开始，只需调整以下参数：

```json
{
  "paths": {
    "photo_dir": "/path/to/photos",          // NAS 挂载点
    "project_dir": "/path/to/memoir-data", // 本地数据目录
    "index_file": "/path/to/memoir-data/index.txt",
    "score_db": "/path/to/memoir-data/scores.sqlite"
  },
  "ollama": {
    "base_url": "http://localhost:11434",
    "temperature": 0.15,      // v1.5.8 深度评分默认低温度
    "num_thread": 0           // 0=自动检测，无需手动设置
  },
  "classification": {         // 轻量分类阶段（复用同一模型，默认 320px / 96 token / temp=0）
    "max_side": 320,
    "temperature": 0,
    "num_predict": 96,
    "disable_think": true
  },
  "video_extensions": [".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".3gp", ".flv", ".wmv", ".mts", ".ts"]
}
```

> 🧭 **照片方向**：预检、深度评分以及推送前都会按 EXIF Orientation 把照片旋转到正确方向（`image_processing.exif_auto_rotate` 默认 `true`）。
> 手机竖拍照片的像素是"横躺"的，不修正的话不仅推送会歪斜，送给视觉模型的图片方向也会错误，一般保持默认开启即可。
>
> 🎬 **视频文件**：配置的图片扩展名之外的文件（尤其是 `.mp4/.mov/.avi/.mkv/.webm` 等视频）在扫描/索引阶段就被完全忽略，不会打开 Pillow/ffmpeg、不会入库、不参与统计也不产生报错；老版本遗留的视频记录会在同步索引/重评时清理。

---

## NAS 照片挂载

> 如果你的照片存储在 NAS 上，需要先挂载到本地 PC。

### SMB/CIFS（推荐）

```bash
# Linux / macOS
sudo mkdir -p /path/to/photos
sudo mount -t cifs //NAS_IP/photo /path/to/photos \
  -o username=你的用户名,password=你的密码,vers=3.0

# macOS（使用 Finder 连接）
# Finder → 前往 → 连接服务器 → smb://NAS_IP/photo
```

**Windows 挂载 NAS：**

```powershell
# 方式一：映射网络驱动器（推荐）
# 在文件管理器 → 此电脑 → 右键「映射网络驱动器」
# 驱动器 Z: → 文件夹 \\NAS_IP\photo

# 方式二：命令行映射
net use Z: \\NAS_IP\photo /persistent:yes

# 方式三：使用 UNC 路径直接访问（无需映射）
# config.json 中 photo_dir 可直接写：
# "photo_dir": "\\\\NAS_IP\\photo\\照片"
# 或正斜杠写法：
# "photo_dir": "//NAS_IP/photo/照片"
```

> 映射后，`config.json` 中的 `photo_dir` 写盘符路径如 `Z:\photo`。
> 注意 PowerShell 脚本或命令中需用引号包裹含空格的路径。

### NFS

```bash
# Linux
sudo mount -t nfs NAS_IP:/path/to/photos /path/to/photos
```

> Windows 挂载 NFS：打开「控制面板 → 程序 → 启用或关闭 Windows 功能」→ 勾选「Services for NFS」→ 确定后：
> ```powershell
> mount NAS_IP:/path/to/photos Z:
> ```

### Synology 特殊目录

群晖 NAS 会在照片目录下生成系统缩略图目录，`config.json` 已预设排除：

```json
"exclude_dirs": ["@eaDir", "#recycle", ".thumbnails", ".DS_Store", "@__thumb"]
```

---

## 建立索引

在运行 `score.py` 之前，需要用 `build_index.py` 扫描照片库建立索引。

### 基本用法

```bash
python build_index.py /path/to/photos > /path/to/memoir-data/index.txt
```

### 索引格式

每行一条：`YYYY-MM-DD|文件绝对路径`

```
2024-08-15|/path/to/photos/2024/08/IMG_1234.jpg
2024-08-16|/path/to/photos/2024/08/IMG_1235.jpg
...
```

### 验证索引

```bash
# 总行数
wc -l /path/to/memoir-data/index.txt

# 随机抽查 5 行
shuf -n 5 /path/to/memoir-data/index.txt
```

---

## 全量评分

这是最耗时的一步。本部分涵盖了完整的操作方法。

### 先试跑（确认一切正常）

```bash
# 只处理 10 张，验证配置
cd /path/to/Memoir
python score.py auto --limit 10

# 查看结果
python score.py stats
python score.py top
```

### 后台全量运行

```bash
# 使用 nohup 后台运行，日志重定向到文件
nohup python score.py auto > batch.log 2>&1 &

# 💡 Windows 替代：使用 Web UI 的「操作」页执行评分，自带后台进程管理
# 或在 PowerShell 中使用 Start-Process：
# Start-Process -NoNewWindow python "score.py auto" -RedirectStandardOutput batch.log

# 查看进程号
echo $!
```

### 实时监控进度

**方式一：命令行**（SSH 或终端）

```bash
# 实时查看日志
tail -f batch.log

# 查看处理进度
python score.py stats

# 查看当前处理了多少张
grep -c "✅" batch.log

# 查看平均速度
tail -20 batch.log | grep "平均"
```

**方式二：Web 浏览器**（推荐，支持实时进度条）

```bash
# 启动 Web 管理面板（与评分进程并行）
python webui/app.py

# 浏览器访问 http://localhost:5000
# 在「操作」页点击「AI评分」→ 面板页自动显示实时进度
```

Web 面板提供图形化进度条，自动刷新，关闭浏览器不丢失进度：

```
┌─────────────────────────────────────────────────────┐
│ 🔄 AI评分（全量）                     [停止]         │
│ ████████████████████░░░░░░░░ 37.2%               │
│                                                     │
│  当前      总计     进度    平均     已用     剩余   │
│  1,861    5,000   37.2%   55.1s   28.4m   47.9m   │
│                                                     │
│         成功 1,832    失败 29                        │
│ 当前照片：IMG_1861 城市街道夜景                      │
└─────────────────────────────────────────────────────┘
```

> 💡 评分过程中的所有进度数据已持久化到 SQLite 数据库，
> 关闭浏览器、断网、甚至重启电脑后打开 Web 面板，进度仍在。
> 后台 `score.py` 使用文件哈希（路径+大小+修改时间）去重，已处理的照片不会重复评分。

日志输出示例：

```
2026-04-30 08:00:00 [INFO] 开始处理 5000 张照片
2026-04-30 08:00:00 [INFO]   CPU线程: 12  图片缩放: 512px  超时: 200s
2026-04-30 08:00:01 [INFO] [1/5000] IMG_0001.jpg
2026-04-30 08:00:08 [INFO]   🧭 预检通过 | 分类 landscape | 开阔风景
2026-04-30 08:00:56 [INFO]   ✅ 7.5/10 | 城市街道夜景 | 四维 情绪8/内容7/构图7/光影6 | 55.2s
2026-04-30 08:01:03 [INFO] [2/5000] Screenshot_20260430.png
2026-04-30 08:01:03 [INFO]   ⛔ 预检排除 | 截图 | 命中截图特征，跳过 AI
...
2026-04-30 08:09:16 [INFO]   📊 平均 55.1s/张, 预计剩余 458分钟
```

> 未通过规则预检的照片（截图/文档/模糊/过暗等）不会触发任何 AI 请求；分类为 `other` 的照片也不会进入深度评分，日志与数据库均记录原因。

### 中断后恢复

```bash
# 优雅停处理（会等当前张完成）
kill -SIGINT $(pgrep -f "score.py auto")

# 或直接停止进程
kill $(pgrep -f "score.py auto")

# 恢复运行（自动跳过已处理的，只处理剩余）
python score.py auto
```

> ✅ SQLite 数据库每处理 10 张自动 commit，中断后不丢失已处理的结果；预检/分类/深评各阶段状态也会持久化。

### 一键重新扫描（全库重评，v1.5.8）

换模型、调整评分权重/场景权重，或想把老库按三阶段规则整体刷新时，使用一键重新扫描（全库重评）：

- **WebUI**：「🔧 操作」页点击「一键重新扫描」（ghost 按钮；v1.5.9 起面板快捷区不再放该入口，避免误操作）→ 弹出二次确认，确认按钮为「确认重新扫描」，明确显示将使用**当前配置模型**全库重跑、耗时较长、不可并发、不触发推送也不修改推送历史/`shown` → 确认后进入实时进度与三阶段计数（预检/分类/深评）。
- **CLI（与 WebUI 共用实现）**：

```bash
python score.py rescan --dry-run   # 仅同步索引并预览待处理数量，不执行重评/不写断点
python score.py rescan             # 同步照片目录/索引并整库重跑三阶段
```

语义要点：

- 先同步配置的照片目录与索引：新增照片入库、已删除照片和遗留视频记录清理；随后对全库**所有照片**（含已评分、已推送、此前判为 `other` 或预检排除的）重跑三阶段，并记录本次模型与时间。
- 建议在换模型后执行一键重新扫描（全库重评）：全部完成后所有评分都来自当前模型，不会新旧分数混用。
- 单张失败不会中断整批：记录错误后继续其余照片，下次重评自动重试失败项；随时可停止/中断，未完成时**旧结果保持可用、不会清空图库**，续跑会跳过本轮已完成照片。
- 与评分、推送、定时任务互斥：同一时间只允许一个后台任务，重复或并发触发会被安全拒绝（HTTP 409 /「已有任务」）。
- 重评全程**不会推送**，不写入 `push_history.json`，也不修改 `shown` 已展示记录。

### 推送智能裁切（v1.5.9）

选片推送前，`push.py` 的 `process_image()` 会按主体锚点移动 4:3 裁切窗（裁切窗大小不变），让电子墨水屏上的画面尽量保留人脸和主体：

- **锚点优先级**：OpenCV 人脸检测（`opencv-python-headless` + `models/face_detection_yunet_2023mar.onnx`，缺失时回退 Haar 级联）→ VLM 深度评分顺带输出的主体位置 → 竖图略上移兜底 → 居中。
- **竖图**：头肩构图，头顶留白约脸高 0.5 倍（且不少于窗高 10%），保证人脸完整、优先裁掉底部背景。
- **横图**：保持完整高度，按人脸水平位置左右移动裁切窗，主体周围留约 18% 安全边距。
- **多人**：尽量同时纳入最多人脸；放不下时优先保证最大/最靠前的人脸完整。
- **水印避让**：日期水印默认右下；若压到人脸，自动移到左下或右上。
- **安全回退**：关闭开关、缺少 OpenCV/模型或检测异常时自动回到原居中裁切，不影响推送成功率；只做内存检测，不保存人脸特征。
- **配置（`config.json` → `image_processing`）**：`smart_crop`（默认 `true`）、`smart_crop_face_model`、`smart_crop_headroom_ratio`（0.5）、`smart_crop_headroom_min_ratio`（0.10）、`smart_crop_face_margin`（0.18）、`smart_crop_vertical_bias`（0.25）、`smart_crop_vlm_strength`（0.5）、`smart_crop_watermark_avoid`（`true`）。
- **日志**：`裁切[face|vlm|fallback|center] 源图 WxH 裁切框 (left,top,w,h) 人脸 N 个 水印 br/bl/tr`，可据此确认实际锚点来源与裁切结果。

### 处理失败照片

```bash
# 查看失败数量
python score.py stats

# 重试所有失败照片
python score.py retry
```

---

## 导出与迁移

全量评分完成后，将结果导出为轻量 JSONL 文件，再导入到 Docker/NAS 环境。

### 导出 JSONL

```bash
# 导出全部已完成的评分结果
python score.py export -o results.jsonl
```

### JSONL 文件格式

每行一条完整评分记录：

```json
{
  "file_path": "/path/to/photos/2024/08/IMG_1234.jpg",
  "file_name": "IMG_1234.jpg",
  "file_size": 3276800,
  "mtime": 1723680000.0,
  "scored_at": "2026-04-30T08:05:30",
  "d": "城市街道夜景，街灯点缀其间",
  "t": ["城市", "夜景", "街灯"],
  "s": "夜景",
  "q": 7.5,
  "h": "光线层次丰富",
  "i": "无"
}
```

### 文件大小参考

| 照片数量 | JSONL 大小 | 传输时间（千兆网） |
|---------|-----------|-----------------|
| 1,000 | ~200 KB | <1 秒 |
| 10,000 | ~2 MB | <1 秒 |
| 50,000 | ~10 MB | <1 秒 |
| 100,000 | ~20 MB | ~1 秒 |

> JSONL 非常轻量，只存文本，不存图片本身，几十万张也仅几十 MB。

### 传输到目标环境

```bash
# scp 传送到 NAS
scp results.jsonl user@NAS_IP:/path/to/data/

# 或拷贝到 Docker data 目录
cp results.jsonl /path/to/docker/data/
```

### 在目标环境导入

```bash
# NAS 环境
cd /path/to/data
python score.py import results.jsonl

# Docker 环境
docker compose run --rm -v $(pwd)/results.jsonl:/data/results.jsonl webui score.py import /data/results.jsonl
```

导入日志：
```
2026-04-30 08:10:00 [INFO] 开始导入: results.jsonl
2026-04-30 08:10:02 [INFO]   已导入 1000 条...
2026-04-30 08:10:03 [INFO] 导入完成: 新增 15000, 跳过 0
```

---

## Web 管理面板

> 浏览器管理界面，支持 Docker 和本地 PC 两种运行方式。
> 评分过程中提供实时进度条、断点续传，关闭浏览器不丢失进度。
> 界面为「墨纸 Ink & Paper」双主题：默认浅色纸感，深色为暖黑 `#181715`，侧栏底部切换并记忆；左侧导航按「总览 / 自动化 / 系统」分组，移动端为抽屉导航。任务 / 健康 / 设备 / 模型列表均为细线行列表。设计规范见仓库根目录 `DESIGN.md`。

### 启动方式

**方式一：Docker 环境**

```bash
docker compose up -d ollama webui
# 访问 http://localhost:5000
```

**方式二：本地 PC 环境**（用于全量评分时实时监控）

```bash
# 在 Memoir 目录下执行
python webui/app.py

# 访问 http://localhost:5000
# 然后在「操作」页点击「AI评分」→ 自动跳转面板显示实时进度
# 评分过程中可随时关闭浏览器，下次打开重新连接即可
```

### 面板功能

| 页面 | 功能 |
|------|------|
| 📊 面板 | 系统概览 + **实时进度条**（评分时自动弹出，保留 8 项统计指标，并新增预检/分类/深评阶段计数芯片）；概览卡下方新增三阶段统计卡；快捷区仅保留「一键全流程」「选片并推送」两张卡（「一键重新扫描」仅在操作页提供，防误操作）；顶部待处理只统计仍可继续处理的照片，完成率分母排除预检排除与分类 other；「今日推送」按每台设备最新一次推送聚合展示所选日期（默认今天）的结果，单独重推某台只更新该设备一行；照片缩略图 + 信息行式展示（相同照片 / 不同照片 / 单设备均为左小图 + 右信息，4:3 缩略图展示实际发送画面（v1.5.10）——裁切/缩放/水印后，推送时缓存于 `DATA_DIR/pushed_cache/`，旧历史按当前裁切规则即时生成），不同照片每行带推送时间；右上角日期下拉回看历史；失败记录标红并可点「重试」 |
| 🖼️ 已评分 | 仅展示深度评分完成的照片；瀑布流照片墙（原图比例）+ 右侧详情抽屉（大图 / AI 描述 / 标签 / 亮点，新数据含 AI 分类/理由与情绪/内容/构图/光影四维分数，旧记录优雅降级）；按评分排序 / 年份筛选 / 场景筛选（英文枚举、中文显示，兼容旧中文值）/ 最低分 / 搜索；支持键盘 Enter/Space 打开、Esc 关闭 |
| ⏰ 定时任务 | 细线列表展示任务（cron pill、下次/上次执行、设备），支持创建/编辑/启用/禁用定时计划任务 |
| ⚙️ 配置 | 分段标签（路径 / AI 模型 / 推送设备 / 评分）在线编辑，底部粘性保存栏；分区标题为 eyebrow 风格；支持多设备管理（无默认设备）、「从云端获取」设备与相同/不同照片推送方式切换 |
| 📋 日志 | 实时日志（仅级别标签着色），支持搜索、级别筛选、自动刷新与复制；预检/分类/深评结果及排除原因清晰记录 |
| 🔧 操作 | 一键执行增量评分、一键重新扫描（全库重评）、选片、推送等操作，无需命令 |

### 断点续传与去重

- **哈希去重**：每张照片使用 `MD5(路径+大小+修改时间)` 作为唯一标识
- **SQLite 持久化**：评分结果写入库后即使断电也不丢失
- **自动跳过**：已评分的照片重新运行会自动跳过，不会重复处理
- **进度恢复**：关闭浏览器、断网、重启电脑后打开面板，进度仍在

---

## PC 端本地识别完整操作流程

> 含 Web UI 实时监控。适合在本地电脑上处理大量照片。
> 你已跑通本地 Ollama（`qwen3.5:4b`），这套流程直接用。

### 流程图

```
① 安装依赖  →  ② 建立索引  →  ③ 启动 Web UI  →  ④ 开始评分  →  ⑤ 实时监控
                                                           ↓
                                                     关闭浏览器不丢失
                                                     重新打开继续看
```

### 第一步：安装依赖（一次性）

```bash
cd Memoir
pip install -r requirements.txt
# 注意：需要安装 Flask 和 APScheduler，已写入 requirements.txt
```

### 第二步：建立索引（一次性）

```bash
# 扫描照片目录，生成索引文件
python build_index.py /path/to/photos -o /path/to/index.txt

# 确认索引条目数
wc -l /path/to/index.txt
```

### 第三步：修改配置

编辑 `config.json`（或用 Web UI 的「配置」页在线修改），关键参数：

```json
{
  "paths": {
    "photo_dir": "/path/to/photos",
    "project_dir": "/path/to/data",
    "index_file": "/path/to/data/zectrix_photo_index.txt",
    "score_db": "/path/to/data/zectrix_scores.sqlite"
  },
  "ollama": {
    "base_url": "http://localhost:11434",
    "model": "qwen3.5:4b",
    "num_thread": 0
  },
  "devices": [
    {
      "name": "客厅 Note4",
      "device_mac": "AA:BB:CC:DD:EE:FF",
      "api_key": "zt_xxx",
      "page_id": 1,
      "bit_depth": 1
    }
  ],
  "push_settings": {
    "multi_device_mode": "same"
  }
}
```

> 设备以 `devices` 数组为准，没有「默认设备」概念；`push_settings` 仅作旧版单设备配置的兼容镜像，加载时自动迁移。多设备可继续往数组里追加，CLI 用 `--device "设备名或MAC"` 只推单台，不传 `--device` 或 `--all` 推全部设备；`push_settings.multi_device_mode` 为 `same`（全部设备同一张，默认）或 `distinct`（每台各选一张互不重复），也可在配置页「推送设备」顶部切换。`bit_depth: 4` 为 16 灰阶（固件需 ≥3.7.9）。

### 第四步：启动 Web UI（核心操作）

```bash
# 在 Memoir 目录下执行
python webui/app.py
```

终端输出：
```
🌐 Memoir Web 管理后台启动: http://0.0.0.0:5000
   配置文件: config.json
   数据库: /path/to/data/zectrix_scores.sqlite
```

浏览器打开 **http://localhost:5000**，看到 Web 管理面板即可。

### 第五步：启动评分

在 Web UI 中：

```
① 点击「操作」标签页
② 点击「AI评分（全量）」按钮
③ 自动跳转回「面板」标签页
④ 实时进度条开始滚动 ↓
```

面板页实时显示：

```
┌─────────────────────────────────────────────────────┐
│ 🔄 AI评分（全量）                     [停止]         │
│ ████████████████████░░░░░░░░ 37.2%               │
│                                                     │
│  当前      总计     进度    平均     已用     剩余   │
│  1,861    5,000   37.2%   55.1s   28.4m   47.9m   │
│                                                     │
│         成功 1,832    失败 29                        │
│ 当前照片：IMG_1861 城市街道夜景                      │
└─────────────────────────────────────────────────────┘
```

### 第六步：评分过程中

| 操作 | 说明 |
|------|------|
| **关闭浏览器** | 不影响后台评分，重新打开 `http://localhost:5000` 自动恢复进度 |
| **停止评分** | 点击「停止」按钮，下次重新评分自动跳过已处理的 |
| **电脑关机** | 先关 Web UI 再关评分进程（Ctrl+C），数据不会丢失 |
| **查看日志** | 点「日志」标签页看实时输出，或看 `memoir.log` 文件 |

> 💡 评分时长参考：3000 张照片在 i5-12500H 上约需 46 小时。
> 建议白天启动评分，下班后不用管，电脑不关机即可。

### 第七步：评分完成后

```bash
# 在命令行导出结果（备用）
python score.py export -o /path/to/results.jsonl

# 或直接在 Web UI 操作页点「导出评分结果」
```

### 第八步：日常维护

Ollama 保持运行，以后新增照片后：

```bash
# 启动 Web UI（如果没开）
python webui/app.py

# 浏览器操作：
# ① 「操作」→「增量评分」→ 面板看进度（每天几分钟）
# ② 「操作」→「选片并推送」→ 选择设备后推送到 ZecTrix Note4
```

---

## 定时任务配置

> **Docker 专用功能**。通过 Web 面板创建定时任务，替代系统 cron。

### 支持的定时操作

| 操作 | 说明 | 推荐执行时间 |
|------|------|-------------|
| `score_run` | 增量评分（处理新增照片） | 每日凌晨 3:00，照片库低负载 |
| `push_push` | 选片并推送 | 每日 8:00，起床前推送到设备 |
| `retry` | 重试失败照片 | 每周日 4:00 |
| `export` | 导出评分结果为 JSONL | 每周一 4:00，数据备份 |
| `score_stats` | 查看统计（记录日志） | 每日 23:59，日志归档 |

### 调度方式

| 类型 | 说明 | 示例 |
|------|------|------|
| **Cron 表达式** | 按固定时间规则 | `0 8 * * *` = 每天 8:00 |
| **间隔（秒）** | 按固定间隔 | `86400` = 24 小时一次 |
| **一次性** | 在指定时间执行一次 | 某日某时执行 |

### 常用 Cron 表达式

| 表达式 | 含义 | 适用场景 |
|--------|------|---------|
| `0 3 * * *` | 每天 3:00 | 增量评分（避开使用高峰） |
| `0 8 * * *` | 每天 8:00 | 定时推送 |
| `0 4 * * 0` | 每周日 4:00 | 重试失败照片 |
| `0 4 * * 1` | 每周一 4:00 | 导出备份 |
| `*/30 * * * *` | 每 30 分钟 | 测试/调试 |

### 完整每日流程示例

在 Web 面板中创建以下两个任务即可实现自动化：

```
任务 A: 每日增量评分
  - 操作: 增量评分（处理新增照片）
  - 调度: Cron `0 3 * * *`
  - 说明: 每天凌晨 3 点自动评分新增照片

任务 B: 每日定时推送
  - 操作: 选片并推送
  - 调度: Cron `0 8 * * *`
  - 说明: 每天 8 点自动推送照片到设备
```

> 💡 任务定义持久化在 `data/scheduled_tasks.json`，容器重启不丢失。

---

## 性能调优

### 关键参数

| 参数 | 默认 | 说明 | 调优建议 |
|------|------|------|---------|
| `num_thread` | 0（自动检测） | CPU 推理线程数 | 设为 `0` 自动检测 CPU 核心，保留 2 核给系统 |
| `image_processing.max_side` | 512 | 深度评分图片缩放边长（px） | 384 更快，768 更精细 |
| `jpeg_quality` | 80 | 图片压缩质量 | 50 更快，90 更清晰 |
| `timeout` | 200 | VLM 请求超时（秒） | CPU 慢的话设为 300 |
| `ollama.num_predict` | 320 | 深度评分输出 token 数 | 256 更快（需保证 JSON 完整） |
| `ollama.temperature` | 0.15 | 深度评分温度（低温度更稳定） | 可配置 0.1–0.2，默认即可 |
| `classification.max_side` | 320 | 轻量分类输入图片边长（px） | 保持小图控成本，不建议超过 448 |
| `classification.num_predict` | 96 | 轻量分类输出 token 上限 | 保持严格上限控成本 |
| `classification.temperature` | 0 | 分类温度（固定输出更稳定） | 建议保持 0 |
| `scoring.dimension_weights` | 情绪 0.35 / 内容 0.30 / 构图 0.20 / 光影 0.15 | 四维加权权重（程序计算总分，忽略模型自评分） | 按喜好调整权重；权重之和不必为 1，程序按给定权重加权后折算为 10 分制 |
| `scoring.min_score_threshold` | 0 | 推送候选最低加权分（0 = 不限制） | 想提高推送门槛可设为如 5.5 / 6 |
| `scoring.year_bonus_cap` | 1.25 | 老照片年份公平加成上限 | 越大越照顾老照片，但不会压过明显更高分的新照片 |
| `scoring.severe_issue_penalty` | 1.5 | 严重问题（模糊/过曝/遮挡/无主体等）扣分 | 设为 `exclude_severe_issues: true` 可直接排除 |

### 调优策略

在 `config.json` 中调整：

```json
{
  "ollama": {
    "num_thread": 0,            // 0=自动检测（保留2核给系统）
    "timeout": 300,
    "temperature": 0.15
  },
  "classification": {
    "max_side": 320,            // 轻量分类使用更小图，成本远低于深评
    "num_predict": 96,
    "temperature": 0,
    "disable_think": true
  },
  "image_processing": {
    "max_side": 384,            // 深度评分缩小到 384px，提速约 30%
    "jpeg_quality": 50          // 降低质量，提速约 10%
  },
  "scoring": {
    "dimension_weights": { "emotion": 0.35, "content": 0.30, "composition": 0.20, "lighting": 0.15 }
  },
  "processing": {
    "batch_save_interval": 20   // 减少 commit 频率
  }
}
```

> v1.5.8 的三阶段流水线中，规则预检（零 AI）和轻量分类（小图 + 严格 token 上限 + 低温度）会先挡掉截图/文档/模糊/过暗/`other` 等照片，只有 landscape/portrait/uncertain 才进入耗时深度评分，实际全库耗时通常明显低于上表估算。

### 速度对照表

| 缩放 + 质量 | CPU核心 | 单张耗时 | 3,000 张 | 10,000 张 |
|------------|--------|---------|---------|----------|
| 512px + 80 | 12核 | ~55s | ~46h | ~6.4天 |
| 384px + 50 | 12核 | ~35s | ~29h | ~4天 |
| 512px + 80 | 16核 | ~45s | ~37h | ~5.2天 |
| 384px + 80 | 16核 | ~30s | ~25h | ~3.5天 |

> ⚡ **GPU 加速**：如果有 NVIDIA GPU（≥6GB 显存），速度可提升 3-5 倍。
>
> 📌 上表数据基于早期的 7B 模型实测。自 v1.3.5 起默认模型换成 `qwen3.5:4b`（更小、prompt 更短），单张耗时会明显低于表中数值，可先 `--limit 100` 实测。

### 分批处理建议

对于 3000+ 张照片，建议分批运行：

```bash
# 方法 1: 使用 --limit 分批
python score.py auto --limit 500
# ❗ 完成后继续下一批
python score.py run --limit 500

# 方法 2: 一次性后台运行（自动处理所有，支持中断恢复）
# Linux: nohup python score.py auto > batch.log 2>&1 &
# Windows (PowerShell): Start-Process -NoNewWindow python "score.py auto"
# 推荐直接用 Web UI 的操作页面启动评分
```

---

## 完整工作流速查

### 方式一：Web UI 监控版（推荐）

```bash
# ====== 本地 PC （全量处理）======

# 1. 安装依赖（一次性）
pip install -r requirements.txt

# 2. 建立索引
python build_index.py /path/to/photos > /path/to/index.txt

# 3. 编辑 config.json
#    设置 paths.photo_dir、paths.index_file、paths.score_db

# 4. 启动 Web UI
python webui/app.py

# 5. 浏览器打开 http://localhost:5000
#    配置页 → 检查参数是否正确（或用 curl 导入索引）
#    操作页 → 点击「AI评分（全量）」→ 自动跳转面板看进度
```

### 方式二：CLI 命令行版

```bash
# ====== 本地 PC ======

# 1. 挂载 NAS
sudo mount -t cifs //NAS_IP/photo /path/to/photos -o username=user

# 2. 调整配置
vim config.json
# paths.photo_dir = /path/to/photos
# ollama.num_thread = 0  （0=自动检测，无需手动设置）

# 3. 建立索引
python build_index.py /path/to/photos > /path/to/index.txt

# 4. 检查照片数量
wc -l /path/to/index.txt

# 5. 试跑 10 张
python score.py auto --limit 10

# 6. 后台全量运行（推荐用 Web UI 的「操作」页执行评分）
# Linux: nohup python score.py auto > batch.log 2>&1 &
# Windows (PowerShell): Start-Process -NoNewWindow python "score.py auto"
# 查看实时日志
tail -f batch.log

# 7. 完成后导出
python score.py export -o results.jsonl

# ====== 传输到 NAS/Docker ======
scp results.jsonl user@NAS_IP:/data/

# ====== Docker 环境 ======
docker compose run --rm -v $(pwd)/results.jsonl:/data/results.jsonl \
  webui score.py import /data/results.jsonl
```

### 日常维护

```bash
# ====== Docker/NAS 环境（每天） ======

# 增量评分（只处理新增照片，通常几分钟）
docker compose run --rm webui score.py run

# 选片推送（默认全部设备，按配置的相同/不同照片方式分发；--device "设备名或MAC" 只推单台）
docker compose run --rm webui push.py push
```

---

## 常见问题

### Q: 处理到一半电脑关机了怎么办？

直接重新运行即可。SQLite 数据库已记录处理状态，自动跳过已处理的照片。

### Q: 怎么知道还要多久？

日志中每 10 张会输出一次预估：
```
📊 平均 55.1s/张, 预计剩余 458分钟
```
也可以用 `score.py stats` 查看当前进度。

### Q: 很多照片评分失败了怎么办？

```bash
# 查看失败数量与三阶段统计
python score.py stats

# 重试失败照片
python score.py retry

# 或直接重新执行一键重新扫描（全库重评，会自动重试失败项）
python score.py rescan
```

### Q: 换了 AI 模型，怎么让全库都用新模型重新评分？

在 WebUI「🔧 操作」页点击「一键重新扫描」（二次确认），或执行 `python score.py rescan`。重新扫描会同步照片目录与索引（新增入库、清理已删除照片和遗留视频记录），对全库所有照片（含已评分、已推送、此前判为 `other` 或预检排除的）按当前模型重跑三阶段，并更新模型/时间字段；支持中断续跑与单张失败重试，且不会触发推送或改动推送历史/`shown`。执行前请确认 Ollama 已就绪并已拉取新模型，建议先用 `python score.py auto --limit 20` 试跑抽查质量。

### Q: 视频文件会被评分或出现在数据库里吗？
不会。`.mp4/.mov/.avi/.mkv/.webm/.m4v/.3gp/.flv/.wmv/.mts/.ts` 等视频扩展名在目录扫描/索引阶段就被忽略（可在 `video_extensions` 调整），不会被 Pillow/ffmpeg 打开、不会创建数据库记录、不参与统计，也不会输出错误；混有视频的目录只处理图片扩展名。旧版本遗留的视频记录会在同步索引/重评时清理。

### Q: 截图、书页、物品局部特写也被推送了怎么办？

这些照片由三阶段流水线的前两阶段拦截：

- 规则预检（零成本、零 AI）：截图文件名/分辨率特征（需辅助证据，避免误杀普通高分照片；PNG 无相机 EXIF 且命中常见手机屏幕分辨率/极窄长屏幕比例会直接判截图）、文档板书类画面（高黑白占比 + 低饱和 + 有文字密度）、镜头遮挡/大面积纯色、模糊/过暗/过曝；未通过者不会调用任何 AI。
- 轻量 AI 分类：只输出 `landscape/portrait/other/uncertain`，`other` 直接终止，不进入深度评分也不成为推送候选；`uncertain` 继续深评并以最终分类为准。
- 语义层（AI 深评）：仍输出「主体/景别/回忆价值」，`文档`/`屏幕` 一律排除，`物品`/`美食` 只保留全景/中景。

```bash
# 确认/回填语义字段（老照片没有这三个字段，默认放行不误杀）
python score.py rescore            # 只补评缺字段的照片
python score.py rescore --all      # 全库重新评分
python score.py rescan             # v1.5.8 推荐：一键重新扫描，同步索引并按当前模型重跑三阶段全库重评

# 查看某张照片的判定
python filter.py C:\photos\xxx.jpg
```

判定规则在 `config.json` 的 `content_filter` 段调整，例如想更激进：

```json
{
  "content_filter": {
    "exclude_low_memory": true,     // AI 判「回忆价值=低」也排除
    "exclude_subjects": ["文档", "屏幕", "宠物"]  // 按需增减主体类型
  }
}
```

推送过多/过少时，日志会提示当前候选池数量与调整建议。

### Q: 评分后 NAS 上照片路径变了，导入后找不到文件？

如果导入环境的照片路径与导出环境不同，可以在导入前用 `sed` 替换路径：

```bash
# 替换路径前缀
sed 's|/path/to/photos|/path/to/photos|g' results.jsonl > results_fixed.jsonl
python score.py import results_fixed.jsonl
```

### Q: TensorFlow/PyTorch 相关报错？

本项目的 AI 评分完全通过 Ollama API 调用，不需要 TensorFlow 或 PyTorch。错误可能是其他依赖冲突。只需 `pip install Pillow requests` 即可。

### Q: 内存不足怎么办？

```bash
# 减少 num_thread
config.json 中 ollama.num_thread 会自动检测，或手动设为较小的值（如 4）

# 减少图片尺寸
image_processing.max_side = 384
```
