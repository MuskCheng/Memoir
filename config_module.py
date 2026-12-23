#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
config_module — Memoir 统一配置模块

所有脚本（score.py, push.py, filter.py, build_index.py, webui/*）的
唯一配置加载入口。消除重复代码，确保行为一致。

设计原则：
- 仅依赖 Python 标准库，不导入项目内其他模块
- 支持环境变量覆盖（Docker 部署友好）
- 自动检测 CPU 线程数
- 提供数据库 canonical DDL
"""

import os
import sys
import json
import copy
import hashlib
from pathlib import Path

# ─── 路径 ───────────────────────────────────────────────
SCRIPT_DIR = Path(__file__).resolve().parent
VERSION_FILE = SCRIPT_DIR / "VERSION"

# 配置文件路径：Docker 环境下存放在 DATA_DIR（持久化卷），本地开发存放在项目目录
_data_dir = os.environ.get("DATA_DIR")
if _data_dir and Path(_data_dir).is_dir():
    CONFIG_FILE = Path(_data_dir) / "config.json"
else:
    CONFIG_FILE = SCRIPT_DIR / "config.json"


def get_version():
    """从 VERSION 文件读取版本号"""
    try:
        with open(VERSION_FILE, "r", encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return "1.0"


# ─── 路径工具（score.py / push.py 共用，唯一实现） ─────────────

def normalize_path(path):
    """标准化路径为正斜杠格式（统一分隔符）"""
    return path.replace('\\', '/')


def get_data_dir():
    """运行时数据目录（Docker 下由 DATA_DIR 指定，本地默认项目下 data/）。"""
    data_dir = os.environ.get("DATA_DIR")
    if data_dir:
        return Path(data_dir)
    return SCRIPT_DIR / "data"


def pushed_cache_dir():
    """已推送处理后图片的缓存目录（供面板「今日推送」展示实际发送的裁切范围）。"""
    return get_data_dir() / "pushed_cache"


def pushed_cache_file(rel_path):
    """按照片相对路径返回推送图片缓存文件路径（md5 命名，避免路径穿越）。"""
    rel = normalize_path(str(rel_path or "").strip()).lstrip("/")
    digest = hashlib.md5(rel.encode("utf-8")).hexdigest()
    return pushed_cache_dir() / (digest + ".jpg")


def convert_host_path(file_path):
    """将宿主机路径转换为容器内路径（Docker 环境）

    Windows 盘符路径 D:/photos/xxx → $PHOTO_DIR/xxx
    """
    import re
    m = re.match(r'^([A-Za-z]):[/\\](.+)$', file_path)
    if m:
        # 本地 Windows 运行且原路径可直接访问时保留绝对路径；
        # 只有跨环境（如 Docker/Linux 读取 Windows 生成的索引）才映射到 /photos
        if os.path.exists(file_path) or os.path.exists(file_path.replace('\\', '/')):
            return file_path
        relative_path = m.group(2).replace('\\', '/')
        container_photo_dir = os.environ.get("PHOTO_DIR", "/photos")
        return f"{container_photo_dir}/{relative_path}"
    return file_path


def to_relative(file_path, photo_dir):
    """将绝对路径转换为相对于 photo_dir 的相对路径。

    确保不同环境（Windows/NAS）下同一张照片产生相同的相对路径。
    - NAS:  /photos/work/vacation/img.jpg → work/vacation/img.jpg
    - Win:  Z:/home/work/vacation/img.jpg → work/vacation/img.jpg
    """
    import re
    norm = normalize_path(file_path)
    photo = normalize_path(photo_dir).rstrip('/')

    # 1. 直接前缀: /photos/vacation/img.jpg
    if norm.startswith(photo + '/'):
        return norm[len(photo) + 1:]

    # 2. Windows 盘符: Z:/home/vacation/img.jpg
    m = re.match(r'^[A-Za-z]:/(.+)$', norm)
    if m:
        after_drive = m.group(1)
        # 优先匹配 photo_dir basename（如 /photos → photos）
        photo_base = photo.rsplit('/', 1)[-1] if '/' in photo else photo
        if after_drive.startswith(photo_base + '/'):
            return after_drive[len(photo_base) + 1:]
        # 去掉第一级目录（Windows 照片目录的 basename，如 home）
        parts = after_drive.split('/', 1)
        if len(parts) > 1:
            return parts[1]
        return after_drive

    # 3. 兜底: 返回原路径
    return norm

# ─── 数据库 Canonical DDL ──────────────────────────────────────
# photo_scores 表的唯一建表语句，score.py 和 health.py 共享
DB_SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS photo_scores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_hash TEXT UNIQUE,
    file_path TEXT NOT NULL,
    file_name TEXT,
    file_size INTEGER,
    mtime REAL,
    shoot_date TEXT,
    year INTEGER,
    month INTEGER,
    day INTEGER,

    -- 规则过滤结果
    rule_pass INTEGER DEFAULT 0,
    rule_blur REAL,
    rule_bright REAL,
    rule_ratio REAL,
    rule_size INTEGER,
    rule_color_var REAL,
    rule_reasons TEXT,

    -- VLM 评分结果
    vlm_done INTEGER DEFAULT 0,
    vlm_score REAL,
    vlm_desc TEXT,
    vlm_tags TEXT,
    vlm_scene TEXT,
    vlm_highlights TEXT,
    vlm_issues TEXT,
    vlm_raw TEXT,
    vlm_error TEXT,
    scored_at TEXT,

    -- 无意义照片过滤（v1.3.5）：AI 语义判定结果
    vlm_subject TEXT,
    vlm_shot TEXT,
    vlm_memory TEXT,

    -- v1.5.8 三阶段流水线：预检 → 轻量分类 → 深度评分
    prescan_done INTEGER DEFAULT 0,
    prescan_category TEXT,
    pipeline_status TEXT,
    vlm_class TEXT,
    vlm_class_reason TEXT,
    vlm_final_class TEXT,
    vlm_class_model TEXT,
    vlm_class_at TEXT,
    vlm_emotion REAL,
    vlm_content REAL,
    vlm_composition REAL,
    vlm_lighting REAL,
    vlm_model TEXT,
    vlm_severe INTEGER DEFAULT 0,
    -- v1.5.9 智能裁切：VLM 主体位置（JSON，归一化 x/y 0-1）
    vlm_subject_pos TEXT,
    rescan_run_id TEXT,
    rescan_at TEXT,

    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS rescan_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    run_id TEXT,
    model TEXT,
    status TEXT,
    started_at TEXT,
    updated_at TEXT,
    total INTEGER DEFAULT 0,
    processed INTEGER DEFAULT 0,
    failed INTEGER DEFAULT 0,
    counters TEXT
);

CREATE INDEX IF NOT EXISTS idx_file_hash ON photo_scores(file_hash);
CREATE INDEX IF NOT EXISTS idx_vlm_done ON photo_scores(vlm_done);
CREATE INDEX IF NOT EXISTS idx_vlm_score ON photo_scores(vlm_score);
CREATE INDEX IF NOT EXISTS idx_year ON photo_scores(year);
CREATE INDEX IF NOT EXISTS idx_shot_date ON photo_scores(shoot_date);
"""

# ─── photo_scores 扩展列（无意义照片过滤，需兼容老库）────────────
# 老库用 CREATE TABLE IF NOT EXISTS 不会补列，由
# ensure_photo_scores_columns() 读取 PRAGMA 后幂等 ALTER
EXTRA_SCORE_COLUMNS = (
    ("vlm_subject", "TEXT"),   # AI 判定主体：人物/宠物/风景/建筑/物品/美食/文档/屏幕/其他
    ("vlm_shot", "TEXT"),      # AI 判定景别：全景/中景/特写
    ("vlm_memory", "TEXT"),    # AI 判定回忆价值：高/中/低
    # v1.5.8 三阶段流水线
    ("prescan_done", "INTEGER DEFAULT 0"),
    ("prescan_category", "TEXT"),
    ("pipeline_status", "TEXT"),
    ("vlm_class", "TEXT"),             # landscape/portrait/other/uncertain
    ("vlm_class_reason", "TEXT"),
    ("vlm_final_class", "TEXT"),       # 深度评分后的最终分类
    ("vlm_class_model", "TEXT"),       # 分类所用模型
    ("vlm_class_at", "TEXT"),          # 分类时间
    ("vlm_emotion", "REAL"),           # 情绪价值 0-10
    ("vlm_content", "REAL"),           # 内容 0-10
    ("vlm_composition", "REAL"),       # 构图 0-10
    ("vlm_lighting", "REAL"),          # 光影 0-10
    ("vlm_model", "TEXT"),             # 深度评分所用模型
    ("vlm_severe", "INTEGER DEFAULT 0"),
    ("rescan_run_id", "TEXT"),         # 全库重评断点标记
    ("rescan_at", "TEXT"),
    # v1.5.9 智能裁切：VLM 主体位置（JSON {"x":0..1,"y":0..1}）
    ("vlm_subject_pos", "TEXT"),
)

# ─── 场景 / 分类枚举与归一化（score.py / push.py / WebUI 共用）───────
SCENE_ENUM = ("landscape", "portrait", "food", "pet",
              "architecture", "night", "document", "other")
CLASSIFICATION_ENUM = ("landscape", "portrait", "other", "uncertain")

_SCENE_ALIASES = {
    "landscape": "landscape", "风景": "landscape", "风光": "landscape",
    "自然": "landscape", "scenery": "landscape",
    "portrait": "portrait", "人像": "portrait", "人物": "portrait",
    "people": "portrait", "人": "portrait",
    "food": "food", "美食": "food", "食物": "food", "餐饮": "food",
    "pet": "pet", "宠物": "pet", "动物": "pet", "猫": "pet", "狗": "pet",
    "architecture": "architecture", "建筑": "architecture", "城市": "architecture",
    "night": "night", "夜景": "night", "夜晚": "night", "夜间": "night",
    "document": "document", "文档": "document", "资料": "document",
    "屏幕": "document", "other": "other", "其他": "other", "其它": "other",
}

_CLASS_ALIASES = {
    "landscape": "landscape", "风景": "landscape", "风光": "landscape",
    "自然": "landscape", "scenery": "landscape",
    "portrait": "portrait", "人像": "portrait", "人物": "portrait",
    "people": "portrait", "subject": "portrait",
    "other": "other", "其他": "other", "其它": "other",
    "物品": "other", "美食": "other", "宠物": "other", "建筑": "other",
    "不确定": "uncertain", "uncertain": "uncertain", "unknown": "uncertain",
    "无法判断": "uncertain", "待定": "uncertain", "maybe": "uncertain",
}

SCENE_ZH_NAMES = {
    "landscape": "风景", "portrait": "人物", "food": "美食", "pet": "宠物",
    "architecture": "建筑", "night": "夜景", "document": "文档", "other": "其他",
}
SCENE_EN_BY_ZH = {
    "风景": "landscape", "风光": "landscape",
    "人物": "portrait", "人像": "portrait",
    "美食": "food", "食物": "food",
    "宠物": "pet", "动物": "pet",
    "建筑": "architecture",
    "夜景": "night", "夜晚": "night", "夜间": "night",
    "文档": "document", "资料": "document", "屏幕": "document",
    "其他": "other", "其它": "other",
}


def normalize_scene(value, default="other"):
    """归一化场景为英文枚举（兼容旧中文值）。"""
    if value is None:
        return default
    text = str(value).strip()
    if not text:
        return default
    low = text.lower()
    if low in _SCENE_ALIASES:
        return _SCENE_ALIASES[low]
    if text in _SCENE_ALIASES:
        return _SCENE_ALIASES[text]
    for key, enum_val in _SCENE_ALIASES.items():
        if key in text or (len(key) > 2 and key in low):
            return enum_val
    return default


def normalize_classification(value, default="uncertain"):
    """归一化三阶段分类结果为 landscape/portrait/other/uncertain。"""
    if value is None:
        return default
    text = str(value).strip()
    if not text:
        return default
    low = text.lower()
    if low in _CLASS_ALIASES:
        return _CLASS_ALIASES[low]
    if text in _CLASS_ALIASES:
        return _CLASS_ALIASES[text]
    for key, enum_val in _CLASS_ALIASES.items():
        if key in text or (len(key) > 2 and key in low):
            return enum_val
    return default


# ─── 视频扩展名（完全忽略，不进入扫描/评分/统计）─────────────────
DEFAULT_VIDEO_EXTENSIONS = [
    ".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".3gp", ".flv",
    ".wmv", ".mts", ".ts", ".m2ts", ".mpg", ".mpeg", ".asf", ".rm",
    ".rmvb", ".vob", ".ogv", ".f4v",
]


def get_video_extensions():
    """读取视频扩展名集合（始终包含内置已知视频格式）"""
    exts = {e.lower() if str(e).startswith(".") else "." + str(e).lower()
            for e in DEFAULT_VIDEO_EXTENSIONS}
    try:
        cfg = load_config(auto_create=False)
        for e in cfg.get("video_extensions", []) or []:
            if e:
                s = str(e).lower()
                exts.add(s if s.startswith(".") else "." + s)
    except Exception:
        pass
    return exts


def get_image_extensions():
    """仅配置的图片扩展名，且强制剔除视频扩展名。"""
    try:
        cfg = load_config(auto_create=False)
        raw = cfg.get("photo_extensions") or DEFAULT_CONFIG.get("photo_extensions")
    except Exception:
        raw = DEFAULT_CONFIG.get("photo_extensions")
    video = get_video_extensions()
    out = set()
    for e in raw or []:
        if not e:
            continue
        s = str(e).lower()
        if not s.startswith("."):
            s = "." + s
        if s not in video:
            out.add(s)
    return out


def is_video_file(path):
    """按扩展名判断是否为视频文件。"""
    ext = os.path.splitext(str(path or ""))[1].lower()
    return ext in get_video_extensions()


def is_supported_image_file(path, extensions=None):
    """是否属于配置允许的图片文件（视频一律返回 False）。"""
    ext = os.path.splitext(str(path or ""))[1].lower()
    if ext in get_video_extensions():
        return False
    exts = extensions if extensions is not None else get_image_extensions()
    norm = {str(e).lower() if str(e).startswith(".") else "." + str(e).lower()
            for e in exts if e}
    return ext in norm


def ensure_photo_scores_columns(conn):
    """为已存在的 photo_scores 表补齐新增列（幂等，老库升级用）"""
    added = []
    try:
        rows = conn.execute("PRAGMA table_info(photo_scores)").fetchall()
    except Exception:
        return added

    if not rows:
        # 表还没有建出来，交给 DB_SCHEMA_DDL 处理
        return added

    existing = {r[1] for r in rows}
    for name, col_type in EXTRA_SCORE_COLUMNS:
        if name not in existing:
            try:
                conn.execute(
                    f"ALTER TABLE photo_scores ADD COLUMN {name} {col_type}")
                added.append(name)
            except Exception as e:
                print(f"新增列 {name} 失败: {e}", file=sys.stderr)

    if added:
        try:
            conn.commit()
        except Exception:
            pass
    return added

# 极趣云设备列表默认接口地址
DEFAULT_API_BASE = "https://cloud.zectrix.com/open/v1/devices"

# ─── 默认配置 ──────────────────────────────────────────────────
DEFAULT_CONFIG = {
    "project_name": "记忆相册",
    "version": get_version(),
    "paths": {
        "photo_dir": "/photos",
        "project_dir": "/data",
        "index_file": "/data/zectrix_photo_index.txt",
        "score_db": "/data/zectrix_scores.sqlite",
        "shown_file": "/data/zectrix_shown.txt",
        "font_file": "/app/ark-pixel-12px-monospaced-zh_cn.ttf",
        "output_file": "/data/zectrix_today.jpg",
    },
    "ollama": {
        "base_url": "http://localhost:11434",
        "api_endpoint": "/api/generate",
        "model": "qwen3.5:4b",
        "timeout": 200,
        # 深度评分温度：默认低温度以保证评分稳定可复现（0.1~0.2 可调）
        "temperature": 0.15,
        "num_predict": 320,
        "num_ctx": 2048,
        # 关闭"思考"输出：Qwen3.5 等模型默认先输出推理再给答案，会污染 JSON。
        # 老版本 Ollama 不认识该字段时会自动去掉重试（见 score.py）
        "disable_think": True,
        "num_thread": 0,
        "repeat_penalty": 1.1,
    },
    # v1.5.8 轻量 AI 分类：与深度评分共用同一个已配置模型，仅缩小输入/输出预算
    "classification": {
        "max_side": 320,
        "temperature": 0,
        "num_predict": 96,
        "disable_think": True,
    },
    "image_processing": {
        "max_side": 512,
        "output_width": 400,
        "output_height": 300,
        "jpeg_quality": 80,
        "watermark_enabled": True,
        "watermark_font_size": 12,
        "watermark_position": "bottom_right",
        "watermark_text_format": "{year}年{month}月{day}日",
        # 选片推送前按 EXIF Orientation 旋转到正确方向（竖拍照片必须）
        "exif_auto_rotate": True,
        # v1.5.9 智能裁切：人脸/主体锚点优先，关闭时回退原居中裁切
        "smart_crop": True,
        "smart_crop_face_model": "models/face_detection_yunet_2023mar.onnx",
        "smart_crop_detect_max_side": 512,
        "smart_crop_min_face_score": 0.6,
        "smart_crop_headroom_ratio": 0.5,
        "smart_crop_headroom_min_ratio": 0.10,
        "smart_crop_face_margin": 0.18,
        "smart_crop_vertical_bias": 0.25,
        "smart_crop_vlm_strength": 0.5,
        "smart_crop_watermark_avoid": True,
    },
    "filter_rules": {
        "enabled": True,
        "min_file_size_kb": 50,
        "min_aspect_ratio": 0.20,
        "max_aspect_ratio": 5.0,
        "min_blur_score": 30,
        "min_brightness": 0.03,
        "max_brightness": 0.97,
        "min_color_variance": 0.0005,
        "min_dimension": 200,
        "exclude_filename_patterns": [
            "screenshot", "截图", "screen_capture", "screen-recording", "录屏",
            "thumb", "thumbnail", "缩略图", "cache", "壁纸", "wallpaper",
            "emoji", "表情", "sticker", "贴纸", "icon", "图标", "logo",
            "qrcode", "二维码", "barcode", "条形码",
            # 文档/资料类（拍下来存证，不是日常回忆）
            "屏幕截图", "截屏", "翻拍", "扫描件", "扫描", "文档",
            "小票", "发票", "收据", "票据", "合同", "证件",
            "白板", "板书", "幻灯片", "投影", "课件",
            "地图", "导航截图", "图表", "流程图", "代码截图",
            "游戏截图", "名片", "身份证"
        ],
        "exclude_filename_regex": [
            "^Screenshot_", "^screen_", "^PANO_",
            "^PXL_", "^MVIMG_", "^IMG_\\d{8}_\\d{6}_COVER", "^received_", "^STK_", "^VID_",
            "^DCIM_", "^Photo_", "^PhotoGrid_", "^Collage_", "^InShot_",
            "^VSCO_", "^Snapseed_", "^PicsArt_", "^BeautyPlus_", "^Meitu_",
            "^B612_", "^SNOW_", "^LINE_", "^WeChat_", "^wx_camera_",
            "^mmexport_", "^microMsg.", "^QQ_Image_", "^QQ图片", "^weibo_",
            "^微博", "^抖音", "^TikTok_", "^快手", "^Kuaishou_", "^小红书_",
            "^XHS_",
            # 各类 App 截图 / 录屏 / 文档类命名的常见前缀
            "^屏幕截图", "^截图", "^微信截图", "^QQ截图", "^支付宝截图",
            "^淘宝截图", "^京东截图", "^美团截图", "^钉钉截图", "^飞书截图",
            "^Screen Shot", "^ScreenShot", "^screenrecord", "^录屏",
            "^Scan_", "^扫描", "^文档", "^发票", "^小票", "^收据",
            "^Slide", "^PPT_", "^课件", "^Project_",
            "^高德地图", "^百度地图", "^路线", "^图表",
            "^Game_", "^Steam_", "^Nintendo"
        ],
        # 极窄长的现代手机屏幕比例（含横屏倒数）；仍需 PNG/文件名/软件标签等辅助证据
        "exclude_aspect_ratios": [
            "9:16", "16:9", "9:18", "18:9",
            "9:19.5", "19.5:9", "9:20", "20:9", "9:21", "21:9"
        ],
        "exclude_resolutions": [
            "1080x1920", "1920x1080", "1440x2560", "2560x1440",
            "1080x2340", "2340x1080", "1080x2400", "2400x1080",
            # 常见 iPhone / Android 手机屏幕分辨率（横竖版本）
            "1170x2532", "2532x1170", "1284x2778", "2778x1284",
            "1290x2796", "2796x1290", "1320x2868", "2868x1320",
            "750x1334", "1334x750", "1125x2436", "2436x1125",
            "1242x2688", "2688x1242", "1080x2412", "2412x1080",
            "1260x2800", "2800x1260", "1440x3200", "3200x1440",
            "1640x2360", "2360x1640",
            # 常见显示器/笔记本分辨率（屏幕截图的强特征）
            "1280x720", "720x1280", "1366x768", "768x1366",
            "2560x1080", "1080x2560", "2048x1152", "1152x2048",
            "3840x2160", "2160x3840"
        ],
        "max_thumbnail_size": 300,
        "detect_animated_webp": True,
        "detect_animated_png": True,
        "exclude_no_exif": False,
        "exclude_software_tags": [
            "Screenshot", "Screen Capture", "Screen Recording",
            "Adobe Photoshop", "GIMP", "Inkscape", "Canva", "Figma",
            "Sketch", "Illustrator", "CorelDRAW", "Paint.NET"
        ]
    },
    "content_filter": {
        "enabled": True,
        # 选片时排除被判定为无意义的照片（关掉后只记录，不影响推送）
        "apply_to_push": True,
        # ── 规则层（零成本，filter.py 画面特征判定）──
        "reject_document_like": True,     # 文档/书页/票据/板书/PPT/笔记（文字密度高、近黑白）
        "reject_blocked_lens": True,      # 镜头被遮挡、大面积纯色/空墙/空桌
        "reject_empty_scene": False,      # 空场景弱判（误杀风险略高，默认关闭）
        # ── 语义层（AI 判定，主体/景别/回忆价值，见 score.py 提示词）──
        "ai_enabled": True,
        "exclude_subjects": ["文档", "屏幕"],         # 这些主体一律排除（截图/翻拍屏幕/书页票据）
        "exclude_detail_subjects": ["物品", "美食"],  # 这些主体只保留全景/中景，排除局部特写
        "exclude_low_memory": False,                 # AI 判定「回忆价值=低」也排除（较激进，默认关）
    },
    "scoring": {
        "min_score_threshold": 0,
        "decay_factor": 0.15,
        "year_bonus_enabled": True,
        # 年份公平奖励封顶：避免老旧普通照片压过近期高分照片
        "year_bonus_per_year": 0.1,
        "year_bonus_cap": 1.25,
        # 深度评分四维权重（程序计算加权总分，忽略模型自报 score）
        "dimension_weights": {
            "emotion": 0.35,
            "content": 0.30,
            "composition": 0.20,
            "lighting": 0.15,
        },
        # 严重问题惩罚/排除（模糊/过曝/遮挡/无主体等）
        "severe_issue_penalty": 1.5,
        "exclude_severe_issues": False,
        "severe_issue_keywords": [
            "模糊", "失焦", "过曝", "曝光过度", "过亮", "遮挡", "无主体",
            "没有主体", "死黑", "黑屏", "严重噪点", "拍摄失误", "构图失衡",
            "糊了", "高光溢出"
        ],
        "scene_weights": {
            "landscape": 1.0, "portrait": 1.0, "food": 0.9, "pet": 0.9,
            "architecture": 0.95, "night": 0.85, "document": 0.3, "other": 0.7,
        },
    },
    "devices": [
        {
            "name": "我的 Note4",
            "device_mac": "",
            "api_key": "",
            "dither": True,
            "page_id": 1,
            "api_base": DEFAULT_API_BASE,
            "bit_depth": 1
        }
    ],
    "push_settings": {
        "device_mac": "",
        "api_key": "",
        "api_base": DEFAULT_API_BASE,
        "page_id": 1,
        "dither": True,
        "cleanup_old_images": True,
        # 一次推送多台设备时的选片方式：same=所有设备同一张，distinct=各选一张互不重复
        "multi_device_mode": "same",
    },
    "logging": {
        "level": "INFO",
        "file": "photopush.log",
        "format": "%(asctime)s [%(levelname)s] %(message)s",
    },
    "processing": {
        "batch_save_interval": 10,
        "max_retries": 2,
        "retry_delay": 3,
        "enable_progress_estimate": True,
    },
    "photo_extensions": [".jpg", ".jpeg", ".png", ".webp", ".heic", ".bmp", ".tiff"],
    # 视频文件一律忽略（即使被误写进 photo_extensions 也不会处理）
    "video_extensions": list(DEFAULT_VIDEO_EXTENSIONS),
    "exclude_dirs": ["@eaDir", "#recycle", ".thumbnails", ".DS_Store", "@__thumb"],
}


def load_config(config_file=None, auto_create=True):
    """
    加载配置文件，支持环境变量覆盖。

    首次运行时如果 config.json 不存在，会自动从 DEFAULT_CONFIG 生成。

    Args:
        config_file: 配置文件路径，默认使用 SCRIPT_DIR/config.json
        auto_create: 为 True 时配置文件不存在则自动创建；为 False 时返回默认配置

    Returns:
        dict: 合并后的配置字典
    """
    cfg_file = Path(config_file) if config_file else CONFIG_FILE

    # 如果路径是目录，删除它并重新创建文件
    if cfg_file.exists() and cfg_file.is_dir():
        import shutil
        shutil.rmtree(cfg_file)
        print(f"已删除目录: {cfg_file}（将重新创建为配置文件）", file=sys.stderr)

    if not cfg_file.exists():
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        _apply_migrations(cfg)
        _apply_env_overrides(cfg)
        _fix_docker_paths(cfg)
        if auto_create:
            save_config(cfg, cfg_file)
            print(f"已自动生成配置文件: {cfg_file}", file=sys.stderr)
        # num_thread 以 0（自动）写入文件，线程检测仅在内存中生效，
        # 保证后续 CPU_THREADS 环境变量与硬件变化仍能生效
        _auto_detect(cfg)
        return cfg

    try:
        with open(cfg_file, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except json.JSONDecodeError as e:
        raise ValueError(f"配置文件 {cfg_file} 格式错误，无法解析 JSON: {e}")

    # ── 迁移 / 环境变量覆盖 / 路径修正 / 自动检测 ──────────
    # 注意顺序：env 覆盖必须在 _auto_detect 之前，否则 num_thread
    # 被自动检测填充后 CPU_THREADS 将永远无法生效
    _apply_migrations(cfg)
    _apply_env_overrides(cfg)
    _fix_docker_paths(cfg)
    _auto_detect(cfg)

    # ── 强制使用 VERSION 文件的版本 ─────────────────────
    cfg["version"] = get_version()

    return cfg


def _can_env_override(cfg, section, key):
    """判断配置项是否允许被环境变量覆盖

    值为空或仍等于 DEFAULT_CONFIG 默认值时视为"用户未修改"，
    允许环境变量覆盖；用户在 Web UI 中手动修改过的值优先级最高。
    """
    default_val = DEFAULT_CONFIG.get(section, {}).get(key)
    cur = cfg.get(section, {}).get(key)
    return cur is None or cur == "" or cur == default_val


def _apply_env_overrides(cfg):
    """应用环境变量覆盖（Docker 部署友好）

    优先级：Web UI 中用户手动修改的值 > 环境变量 > 默认值。
    配置值等于默认值时视为未修改，可被环境变量覆盖。

    注意：首次生成的配置文件会将环境变量值固化保存，此后再修改
    环境变量不会覆盖已固化的值（可在 Web UI 中修改，或删除
    config.json 重新生成）。
    """
    env = os.environ

    # Ollama
    if env.get("OLLAMA_BASE_URL") and _can_env_override(cfg, "ollama", "base_url"):
        cfg.setdefault("ollama", {})["base_url"] = env["OLLAMA_BASE_URL"]
    if env.get("OLLAMA_API_ENDPOINT") and _can_env_override(cfg, "ollama", "api_endpoint"):
        cfg.setdefault("ollama", {})["api_endpoint"] = env["OLLAMA_API_ENDPOINT"]
    if env.get("OLLAMA_MODEL") and _can_env_override(cfg, "ollama", "model"):
        cfg.setdefault("ollama", {})["model"] = env["OLLAMA_MODEL"]
    if env.get("OLLAMA_TIMEOUT") and _can_env_override(cfg, "ollama", "timeout"):
        cfg.setdefault("ollama", {})["timeout"] = int(env["OLLAMA_TIMEOUT"])
    if env.get("CPU_THREADS") and _can_env_override(cfg, "ollama", "num_thread"):
        cfg.setdefault("ollama", {})["num_thread"] = int(env["CPU_THREADS"])

    # 路径
    data_dir = env.get("DATA_DIR")
    if data_dir and _can_env_override(cfg, "paths", "project_dir"):
        cfg.setdefault("paths", {})["project_dir"] = data_dir
        cfg.setdefault("paths", {}).update({
            "index_file": f"{data_dir}/zectrix_photo_index.txt",
            "score_db": f"{data_dir}/zectrix_scores.sqlite",
            "shown_file": f"{data_dir}/zectrix_shown.txt",
            "output_file": f"{data_dir}/zectrix_today.jpg",
        })
    if env.get("PHOTO_DIR") and _can_env_override(cfg, "paths", "photo_dir"):
        cfg.setdefault("paths", {})["photo_dir"] = env["PHOTO_DIR"]

    # 推送（同时更新 devices[0] 和 push_settings，确保兼容）
    if env.get("API_KEY") and _can_env_override(cfg, "push_settings", "api_key"):
        cfg.setdefault("push_settings", {})["api_key"] = env["API_KEY"]
        devices = cfg.get("devices") or []
        if devices and isinstance(devices[0], dict):
            devices[0]["api_key"] = env["API_KEY"]
    if env.get("DEVICE_MAC") and _can_env_override(cfg, "push_settings", "device_mac"):
        cfg.setdefault("push_settings", {})["device_mac"] = env["DEVICE_MAC"]
        devices = cfg.get("devices") or []
        if devices and isinstance(devices[0], dict):
            devices[0]["device_mac"] = env["DEVICE_MAC"]

    # 日志
    if env.get("LOG_LEVEL") and _can_env_override(cfg, "logging", "level"):
        cfg.setdefault("logging", {})["level"] = env["LOG_LEVEL"]

    # 规则过滤（布尔值无"空"状态：等于默认值即视为未修改）
    if env.get("FILTER_ENABLED") and _can_env_override(cfg, "filter_rules", "enabled"):
        val = env["FILTER_ENABLED"].lower()
        cfg.setdefault("filter_rules", {})["enabled"] = val in ("true", "1", "yes")

    # 图片处理（同上，布尔值）
    if env.get("EXIF_AUTO_ROTATE") and _can_env_override(cfg, "image_processing", "exif_auto_rotate"):
        val = env["EXIF_AUTO_ROTATE"].lower()
        cfg.setdefault("image_processing", {})["exif_auto_rotate"] = val in ("true", "1", "yes")

    # 无意义照片过滤（同上，布尔值；总开关）
    if env.get("CONTENT_FILTER_ENABLED") and _can_env_override(cfg, "content_filter", "enabled"):
        val = env["CONTENT_FILTER_ENABLED"].lower()
        cfg.setdefault("content_filter", {})["enabled"] = val in ("true", "1", "yes")


MULTI_DEVICE_MODES = ("same", "distinct")


def normalize_multi_device_mode(value):
    """归一化多设备推送方式：仅 same / distinct，其余（含缺失/空/非法）回退 same"""
    if isinstance(value, str):
        v = value.strip().lower()
        if v in MULTI_DEVICE_MODES:
            return v
    return "same"


def sync_push_settings(cfg):
    """把第一台设备 devices[0] 同步镜像到 push_settings（旧版单设备兼容）

    push_settings 中的 cleanup_old_images、multi_device_mode 等非设备字段保持不变。
    """
    devices = cfg.get("devices") or []
    if not devices:
        return cfg
    d = devices[0]
    ps = cfg.setdefault("push_settings", {})
    ps["device_mac"] = d.get("device_mac", "") or ""
    ps["api_key"] = d.get("api_key", "") or ""
    ps["api_base"] = d.get("api_base", "") or DEFAULT_API_BASE
    ps["page_id"] = d.get("page_id", 1)
    ps["dither"] = bool(d.get("dither", True))
    ps.setdefault("cleanup_old_images", True)
    ps["multi_device_mode"] = normalize_multi_device_mode(ps.get("multi_device_mode"))
    return cfg


def _is_placeholder_device(d):
    """判断设备项是否只是默认占位（没有 MAC 也没有 API Key）"""
    if not isinstance(d, dict):
        return False
    return not (str(d.get("device_mac", "") or "").strip()
                or str(d.get("api_key", "") or "").strip())


def _normalize_bit_depth(value):
    """归一化设备位深：仅 1（黑白）或 4（16 灰阶），其余一律回退 1"""
    if value is None or isinstance(value, bool):
        return 1
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return 1
        try:
            value = int(value)
        except ValueError:
            return 1
    elif not isinstance(value, int):
        return 1
    return 4 if value == 4 else 1


def _migrate_devices(cfg):
    """统一设备数据模型：旧配置仅 push_settings 有值时迁移到 devices[0]"""
    devices = cfg.get("devices")
    if not isinstance(devices, list):
        devices = []
    devices = [d for d in devices if isinstance(d, dict)]
    ps = cfg.get("push_settings")
    if not isinstance(ps, dict):
        ps = {}

    api_base_default = DEFAULT_API_BASE
    ps_has_values = bool(
        str(ps.get("device_mac", "") or "").strip()
        or str(ps.get("api_key", "") or "").strip()
        or (str(ps.get("api_base", "") or "").strip()
            not in ("", api_base_default, api_base_default.rstrip("/")))
        or str(ps.get("page_id", 1)) not in ("", "1")
        or ps.get("dither") is False
    )

    legacy_only = (not devices) or (
        len(devices) == 1 and _is_placeholder_device(devices[0])
    )
    if legacy_only and ps_has_values:
        placeholder_name = "我的 Note4"
        if devices and str(devices[0].get("name", "")).strip():
            placeholder_name = devices[0]["name"]
        placeholder_bit_depth = (
            _normalize_bit_depth(devices[0].get("bit_depth")) if devices else 1
        )
        page_id = ps.get("page_id", 1)
        if page_id in (None, ""):
            page_id = 1
        devices = [{
            "name": placeholder_name,
            "device_mac": ps.get("device_mac", "") or "",
            "api_key": ps.get("api_key", "") or "",
            "api_base": ps.get("api_base", "") or api_base_default,
            "page_id": page_id,
            "dither": bool(ps.get("dither", True)),
            "bit_depth": placeholder_bit_depth,
        }]
    elif not devices:
        devices = [{
            "name": "我的 Note4",
            "device_mac": "",
            "api_key": "",
            "api_base": ps.get("api_base", "") or api_base_default,
            "page_id": ps.get("page_id", 1) if ps.get("page_id", 1) not in (None, "") else 1,
            "dither": bool(ps.get("dither", True)),
            "bit_depth": 1,
        }]

    # 补齐每个设备的必需字段（不重命名字段）
    for i, d in enumerate(devices):
        if not str(d.get("name", "") or "").strip():
            d["name"] = "我的 Note4" if i == 0 else f"设备{i + 1}"
        if "device_mac" not in d or d.get("device_mac") is None:
            d["device_mac"] = ""
        if "api_key" not in d or d.get("api_key") is None:
            d["api_key"] = ""
        if not str(d.get("api_base", "") or "").strip():
            d["api_base"] = api_base_default
        if d.get("page_id") in (None, ""):
            d["page_id"] = 1
        if "dither" not in d or d.get("dither") is None:
            d["dither"] = True
        # 位深：1=黑白（默认），4=16 灰阶；缺失/非法值统一回退 1
        d["bit_depth"] = _normalize_bit_depth(d.get("bit_depth"))

    cfg["devices"] = devices
    cfg["push_settings"] = ps
    return cfg


def _apply_migrations(cfg):
    """旧版本配置自动迁移（幂等，每次加载配置时执行）"""
    # Ollama 原生端点应为 /api/generate，旧版误设为 /v1/chat/completions 时自动修正
    ollama_ep = cfg.get("ollama", {}).get("api_endpoint", "")
    if ollama_ep == "/v1/chat/completions" and not os.environ.get("OLLAMA_API_ENDPOINT"):
        cfg.setdefault("ollama", {})["api_endpoint"] = "/api/generate"

    # 设备模型迁移：devices 为唯一来源，兼容旧 push_settings
    _migrate_devices(cfg)

    # 极趣云 API 地址迁移：api.zectrix.com → cloud.zectrix.com
    _OLD_API = "api.zectrix.com"
    _NEW_API = "cloud.zectrix.com"
    ps = cfg.get("push_settings", {})
    if _OLD_API in str(ps.get("api_base", "") or ""):
        ps["api_base"] = ps["api_base"].replace(_OLD_API, _NEW_API)
    for d in cfg.get("devices", []):
        if _OLD_API in str(d.get("api_base", "") or ""):
            d["api_base"] = d["api_base"].replace(_OLD_API, _NEW_API)

    # 迁移：移除误伤真实相机照片的排除正则
    # IMG_YYYYMMDD_HHMMSS(_BURST) 是小米/三星/谷歌相机的默认命名，不是截图
    _BAD_REGEXES = {"^IMG_\\d{8}_\\d{6}", "^IMG_\\d{8}_\\d{6}_BURST"}
    fr = cfg.get("filter_rules")
    if not isinstance(fr, dict):
        fr = {}
        cfg["filter_rules"] = fr
    regexes = fr.get("exclude_filename_regex")
    if isinstance(regexes, list):
        cleaned = [r for r in regexes if r not in _BAD_REGEXES]
        if len(cleaned) != len(regexes):
            fr["exclude_filename_regex"] = cleaned

    # 迁移 v1.5.8 返工：补齐常见手机截图分辨率与极窄长屏幕比例。
    # 老配置可能只有旧列表；并集追加缺失默认值，保留用户已有自定义项不覆盖。
    default_fr = DEFAULT_CONFIG.get("filter_rules", {})
    for key in ("exclude_aspect_ratios", "exclude_resolutions"):
        default_vals = list(default_fr.get(key) or [])
        cur_vals = fr.get(key)
        if not isinstance(cur_vals, list):
            fr[key] = default_vals
        else:
            merged = list(cur_vals)
            for item in default_vals:
                if item not in merged:
                    merged.append(item)
            fr[key] = merged

    # 迁移：默认视觉模型升级（v1.3.5）
    # 默认模型从 7B 的 qwen2.5vl:7b 换成 qwen3.5:4b（更小更快、同代更新的视觉理解）。
    # 只改"仍留着旧默认值"的配置；用户自己指定过其他模型的一律不动。
    # 需要固定用回旧模型时，用环境变量 OLLAMA_MODEL 指定（环境变量优先级更高，
    # 且迁移后的值等于新默认值，不会被后续迁移再次覆盖）。
    _old_model = cfg.get("ollama", {}).get("model", "")
    _new_model = DEFAULT_CONFIG.get("ollama", {}).get("model", "qwen3.5:4b")
    if _old_model == "qwen2.5vl:7b" and _new_model != _old_model:
        cfg.setdefault("ollama", {})["model"] = _new_model
        cfg.setdefault("ollama", {}).setdefault("disable_think", True)

    # 迁移：补齐「无意义照片过滤」配置段（v1.3.5 新增）
    # 这是全新的整段配置，老 config.json 里根本没有，直接合入默认值；
    # 用户已改过的键保留（setdefault），后续新增开关也能自动拿到默认
    _default_cf = DEFAULT_CONFIG.get("content_filter", {})
    cf = cfg.get("content_filter")
    if not isinstance(cf, dict) or not cf:
        cfg["content_filter"] = copy.deepcopy(_default_cf)
    else:
        for key, value in _default_cf.items():
            if key not in cf:
                cf[key] = copy.deepcopy(value)

    # 迁移 v1.5.8：轻量分类配置段 + 评分维度/年份封顶/严重问题惩罚默认值
    _default_cls = DEFAULT_CONFIG.get("classification", {})
    cls_cfg = cfg.get("classification")
    if not isinstance(cls_cfg, dict) or not cls_cfg:
        cfg["classification"] = copy.deepcopy(_default_cls)
    else:
        for key, value in _default_cls.items():
            if key not in cls_cfg:
                cls_cfg[key] = copy.deepcopy(value)

    scoring_cfg = cfg.get("scoring")
    if not isinstance(scoring_cfg, dict):
        scoring_cfg = {}
        cfg["scoring"] = scoring_cfg
    for key, value in DEFAULT_CONFIG.get("scoring", {}).items():
        if key not in scoring_cfg:
            scoring_cfg[key] = copy.deepcopy(value)
        elif isinstance(value, dict) and isinstance(scoring_cfg.get(key), dict):
            for sub_key, sub_val in value.items():
                if sub_key not in scoring_cfg[key]:
                    scoring_cfg[key][sub_key] = copy.deepcopy(sub_val)

    # 深度评分温度默认值调整：仅当仍是旧默认 0.7 时迁移为 0.15
    ollama_cfg = cfg.setdefault("ollama", {})
    if ollama_cfg.get("temperature") == 0.7:
        ollama_cfg["temperature"] = DEFAULT_CONFIG.get("ollama", {}).get("temperature", 0.15)

    # v1.5.9：智能裁切参数补齐（保留用户已有配置，不覆盖；幂等）
    _default_ip = DEFAULT_CONFIG.get("image_processing", {})
    ip_cfg = cfg.get("image_processing")
    if not isinstance(ip_cfg, dict):
        ip_cfg = {}
        cfg["image_processing"] = ip_cfg
    for key, value in _default_ip.items():
        if key not in ip_cfg:
            ip_cfg[key] = copy.deepcopy(value)

    # 视频忽略扩展名列表（老配置缺少时补齐）
    if not isinstance(cfg.get("video_extensions"), list) or not cfg.get("video_extensions"):
        cfg["video_extensions"] = list(DEFAULT_VIDEO_EXTENSIONS)

    # 项目中文名统一为「记忆相册」（project_name 非用户可配置项，迁移旧名称）
    cfg["project_name"] = "记忆相册"

    # 多设备推送方式归一化（缺失/旧配置/非法值统一回退 same，幂等）
    ps = cfg.setdefault("push_settings", {})
    if not isinstance(ps, dict):
        ps = {}
        cfg["push_settings"] = ps
    ps["multi_device_mode"] = normalize_multi_device_mode(ps.get("multi_device_mode"))

    # 第一台设备镜像回 push_settings，确保旧字段与 devices 保持一致
    sync_push_settings(cfg)


def _auto_detect(cfg):
    """自动检测系统参数"""
    # CPU 线程数：0 表示自动检测
    threads = cfg.get("ollama", {}).get("num_thread", 0)
    if threads is None or threads == 0:
        detected = os.cpu_count() or 4
        auto_threads = max(2, detected - 2) if detected > 4 else detected
        cfg.setdefault("ollama", {})["num_thread"] = auto_threads


def _is_in_docker():
    """检测是否在 Docker 容器中运行"""
    if os.path.exists("/.dockerenv"):
        return True
    try:
        with open("/proc/1/cgroup", "r", encoding="utf-8") as f:
            content = f.read()
            if "docker" in content or "containerd" in content:
                return True
    except (OSError, IOError):
        pass
    return False


def _fix_docker_paths(cfg):
    """非 Docker 环境下，将 Docker 风格路径自动修正为本地路径

    仅匹配 Docker 默认路径前缀（/data、/photos、/app/），
    避免误改用户自定义路径；/data/ 下的自定义文件名会保留。
    """
    if _is_in_docker():
        return

    data_dir = str(SCRIPT_DIR / "data")
    paths = cfg.get("paths", {})

    if paths.get("project_dir") == "/data":
        paths["project_dir"] = data_dir

    for key in ("index_file", "score_db", "shown_file", "output_file"):
        current = str(paths.get(key, ""))
        if current.startswith("/data/") and len(current) > len("/data/"):
            paths[key] = f"{data_dir}/{current.split('/')[-1]}"

    font = str(paths.get("font_file", ""))
    if font.startswith("/app/") and len(font) > len("/app/"):
        paths["font_file"] = str(SCRIPT_DIR / font.split("/")[-1])

    # photo_dir: Docker 默认 /photos，本地不存在时尝试常见目录
    photo_dir = str(paths.get("photo_dir", "")).rstrip("/")
    if photo_dir == "/photos" and not Path("/photos").exists():
        candidates = [
            str(SCRIPT_DIR / "photos"),
            str(Path.home() / "Pictures"),
            str(Path.home() / "photos"),
        ]
        for c in candidates:
            if Path(c).exists():
                paths["photo_dir"] = c
                break

    cfg["paths"] = paths


def get_db_schema_ddl():
    """返回 photo_scores 表的 canonical DDL"""
    return DB_SCHEMA_DDL


def save_config(cfg, config_file=None):
    """保存配置到 JSON 文件"""
    cfg_file = Path(config_file) if config_file else CONFIG_FILE
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    # 确保保存时使用 VERSION 文件的版本号
    cfg["version"] = get_version()
    with open(cfg_file, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    return cfg_file
