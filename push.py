#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
记忆相册 · ZecTrix Note4 推送系统 v1.0
整合 photo-analyzer 的工程化优点：
- 集中式配置管理 (config.json)
- 完善日志系统 (logging 模块)
- 保留年份公平权重选片逻辑
- 保留水印功能
- 与优化后的 score_photos.py 共享数据库
"""

import os
import sys
import json
import time
import uuid
import requests
import sqlite3
import logging
import argparse
import io
from pathlib import Path
from datetime import datetime, timedelta
from PIL import Image, ImageDraw, ImageFont

from orientation import exif_transpose
from filter import get_content_filter_config, is_low_value_photo
try:
    import smart_crop
except Exception:  # 缺少 OpenCV 等依赖时由 process_image 静默回退居中裁切
    smart_crop = None

# ─── Windows UTF-8 强制输出 ───────────────────────────────────────
if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

# ─── 配置加载 ────────────────────────────────────────────────────
from config_module import load_config, SCRIPT_DIR, CONFIG_FILE, DEFAULT_CONFIG, \
    normalize_path as _normalize_path, convert_host_path as _convert_host_path, to_relative as _to_relative, \
    pushed_cache_file, pushed_cache_dir, \
    normalize_multi_device_mode, normalize_scene, normalize_classification

CFG = load_config()

# ─── 日志系统 ────────────────────────────────────────────────────
def setup_logging():
    log_file = CFG.get("logging", {}).get("file", "photopush.log")
    log_level = CFG.get("logging", {}).get("level", "INFO")
    log_format = CFG.get("logging", {}).get("format", "%(asctime)s [%(levelname)s] %(message)s")
    
    log_file_path = SCRIPT_DIR / log_file
    
    logging.basicConfig(
        level=getattr(logging, log_level),
        format=log_format,
        handlers=[
            logging.FileHandler(log_file_path, encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
        force=True
    )
    return logging.getLogger(__name__)

log = setup_logging()

# ─── 配置常量（从 config.json 读取）────────────────────────────
# 路径配置
PHOTO_DIR = CFG.get("paths", {}).get("photo_dir", "")
PROJECT_DIR = CFG.get("paths", {}).get("project_dir", "")
INDEX_FILE = CFG.get("paths", {}).get("index_file", "")
SCORE_DB = CFG.get("paths", {}).get("score_db", SCRIPT_DIR / "zectrix_scores.sqlite")
SHOWN_FILE = CFG.get("paths", {}).get("shown_file", SCRIPT_DIR / "zectrix_shown.txt")
FONT_FILE = CFG.get("paths", {}).get("font_file", SCRIPT_DIR / "ark-pixel-12px-monospaced-zh_cn.ttf")
OUTPUT_FILE = CFG.get("paths", {}).get("output_file", SCRIPT_DIR / "zectrix_today.jpg")

# 推送配置（设备列表从 config 获取）
# 为保持向后兼容，push_settings 作为旧版单设备配置兜底
_DEFAULT_DEVICE = CFG.get("devices") or []
if not _DEFAULT_DEVICE:
    # 从旧 push_settings 构建设备
    ps = CFG.get("push_settings", {})
    _DEFAULT_DEVICE = [{
        "name": "我的 Note4",
        "device_mac": ps.get("device_mac", ""),
        "api_key": ps.get("api_key", ""),
        "api_base": ps.get("api_base", "https://cloud.zectrix.com/open/v1/devices"),
        "page_id": ps.get("page_id", 1),
        "dither": ps.get("dither", True),
    }]

CLEANUP_OLD = CFG.get("push_settings", {}).get("cleanup_old_images", True)

def _get_devices():
    devices = CFG.get("devices", _DEFAULT_DEVICE)
    if devices is None:
        devices = _DEFAULT_DEVICE
    return devices or []

def get_device_config(name=None):
    """获取设备配置。

    传入名称时先按 name 精确匹配，找不到再按 device_mac（大小写不敏感）匹配；
    都找不到返回 None。name 为空时返回设备列表第一台（旧版单设备内部兜底）。
    """
    devices = _get_devices()
    if not devices:
        return None
    if not name:
        return devices[0]

    for d in devices:
        if d.get("name") == name:
            return d

    query = str(name).strip().lower()
    if query:
        for d in devices:
            mac = str(d.get("device_mac", "") or "").strip().lower()
            if mac and mac == query:
                return d
    return None

def _runtime_config_file():
    """运行时配置路径：优先 DATA_DIR 下的 config.json（测试/临时目录可独立）"""
    env_data = os.environ.get("DATA_DIR")
    if env_data:
        candidate = Path(env_data) / "config.json"
        if candidate.exists():
            return candidate
    return CONFIG_FILE


def get_multi_device_mode():
    """运行时读取多设备推送方式（不做导入期常量缓存，非法值回退 same）"""
    try:
        cfg = load_config(_runtime_config_file())
    except Exception as e:
        log.warning(f"读取推送方式配置失败，回退 same: {e}")
        cfg = CFG
    ps = (cfg or {}).get("push_settings") or {}
    return normalize_multi_device_mode(ps.get("multi_device_mode"))


def get_device_list():
    """获取所有设备名称列表"""
    return [d.get("name", "未命名") for d in _get_devices()]

# 评分配置：只要存在评分数据就按评分加权选片（分数差距必须实际影响概率）
USE_SCORE_RANKING = True
SCORE_MIN_THRESHOLD = CFG.get("scoring", {}).get("min_score_threshold", 0)
SCORE_DECAY_FACTOR = CFG.get("scoring", {}).get("decay_factor", 0.15)


def _scoring_section():
    default_scoring = DEFAULT_CONFIG.get("scoring", {})
    try:
        cfg = load_config(auto_create=False)
    except Exception:
        cfg = CFG
    scoring = (cfg or {}).get("scoring")
    if not isinstance(scoring, dict):
        scoring = CFG.get("scoring", {}) or {}
    merged = dict(default_scoring)
    merged.update(scoring)
    return merged

# ─── 水印配置 ────────────────────────────────────────────────────
WATERMARK_ENABLED = CFG.get("image_processing", {}).get("watermark_enabled", True)
WATERMARK_FONT_SIZE = CFG.get("image_processing", {}).get("watermark_font_size", 12)
WATERMARK_POSITION = CFG.get("image_processing", {}).get("watermark_position", "bottom_right")
WATERMARK_TEXT_FORMAT = CFG.get("image_processing", {}).get("watermark_text_format", "{year}年{month}月{day}日")

# ─── 方向修正开关 ────────────────────────────────────────────────
# 关闭后仅记录方向，仍按原始像素裁切（不推荐，见 orientation.py 说明）
EXIF_AUTO_ROTATE = CFG.get("image_processing", {}).get("exif_auto_rotate", True)

# ─── 加载评分数据 ────────────────────────────────────────────────
def load_score_db():
    """从 SQLite 加载评分数据到内存字典"""
    if not os.path.exists(SCORE_DB):
        log.warning(f"评分数据库不存在: {SCORE_DB}")
        return {}
    
    try:
        conn = sqlite3.connect(SCORE_DB)
        conn.row_factory = sqlite3.Row
        # 老库缺列时用 SELECT * 自动兼容（字段缺失按旧行为处理）
        rows = conn.execute(
            "SELECT * FROM photo_scores WHERE vlm_done = 1"
        ).fetchall()
        conn.close()

        score_map = {}
        name_map = {}
        for row in rows:
            keys = set(row.keys())
            def _col(name, default=""):
                return row[name] if name in keys and row[name] is not None else default
            rel_path = _to_relative(row["file_path"], PHOTO_DIR)
            pre_class = _col("vlm_class", "")
            final_class = _col("vlm_final_class", "")
            raw_subject_pos = _col("vlm_subject_pos", "")
            parsed_subject_pos = None
            if raw_subject_pos and smart_crop is not None:
                try:
                    parsed_subject_pos = smart_crop.parse_subject_pos(raw_subject_pos)
                except Exception:
                    parsed_subject_pos = None
            entry = {
                "score": row["vlm_score"],
                "scene": row["vlm_scene"],
                "scene_norm": normalize_scene(row["vlm_scene"], default="other") if row["vlm_scene"] else "",
                "rule_pass": row["rule_pass"],
                "subject": _col("vlm_subject", ""),
                "shot": _col("vlm_shot", ""),
                "memory": _col("vlm_memory", ""),
                "vlm_subject_pos": parsed_subject_pos,
                "prescan_done": _col("prescan_done", 0),
                "prescan_category": _col("prescan_category", ""),
                "pre_class": pre_class,
                "final_class": final_class,
                "classification": final_class or pre_class,
                "has_classification": bool(pre_class or final_class),
                "issues": _col("vlm_issues", ""),
                "severe": _col("vlm_severe", 0),
                "emotion": row["vlm_emotion"] if "vlm_emotion" in keys else None,
                "content": row["vlm_content"] if "vlm_content" in keys else None,
                "composition": row["vlm_composition"] if "vlm_composition" in keys else None,
                "lighting": row["vlm_lighting"] if "vlm_lighting" in keys else None,
                "model": _col("vlm_model", ""),
            }
            score_map[rel_path] = entry
            # 文件名索引（跨平台兜底：目录结构不同时用文件名匹配）
            fname = os.path.basename(rel_path)
            if fname not in name_map:
                name_map[fname] = entry

        log.info(f"已加载 {len(score_map)} 条评分数据（{len(name_map)} 个唯一文件名）")
        return {"by_path": score_map, "by_name": name_map}
    except Exception as e:
        log.error(f"加载评分数据库失败: {e}")
        return {}

# ─── 计算加权分数 ────────────────────────────────────────────────
def get_weighted_score(score_entry, file_path, shown_set):
    """计算加权选中概率（评分 + 年份公平 + 去重）"""
    if not score_entry:
        return 0  # 无评分的照片不应被选中
    
    base_score = score_entry.get("score", 5.0)
    try:
        base_score = max(0.0, min(10.0, float(base_score)))
    except (TypeError, ValueError):
        base_score = 5.0

    # 评分权重：归一化后用平方放大分差，让高分照片显著更可能被选中
    # （例如 9 分权重 0.81，5 分权重 0.25，明显拉开差距）
    score_weight = (base_score / 10.0) ** 2
    
    # 去重惩罚
    decay = 1.0
    if file_path in shown_set:
        decay = SCORE_DECAY_FACTOR

    # 场景权重（对齐英文枚举，兼容旧中文场景值）
    scene_weight = 1.0
    scene_weights = _scoring_section().get("scene_weights", {}) or {}
    raw_scene = score_entry.get("scene")
    norm_scene = score_entry.get("scene_norm") or (normalize_scene(raw_scene, default="") if raw_scene else "")
    if norm_scene:
        try:
            scene_weight = float(scene_weights.get(norm_scene, 1.0))
        except (TypeError, ValueError):
            scene_weight = 1.0
        scene_weight = max(0.0, scene_weight)

    # 年份公平奖励（在 pick_by_weighted_scores 中处理）
    return score_weight * decay * scene_weight

# ─── 无意义照片排除（见 filter.is_low_value_photo）────────────────
CONTENT_FILTER_CFG = get_content_filter_config()

def is_excluded(score_entry, rel_path):
    """判断一张已评分照片是否应被排除在推送之外。

    两层判定：
      1. 规则层：rule_pass=0（截图/文档/遮挡/低质量等，见 filter.py）
      2. 语义层：AI 判定的主体/景别/回忆价值无意义（见 config content_filter 段）

    返回 (是否排除, 原因)。语义信息缺失时（老数据）语义层一律放行。

    新三阶段规则：
      - 预检失败（rule_pass=0）永不入选（老数据 rule_pass 为空则放行）
      - 分类 other 永不入选；uncertain 需深评最终分类为 landscape/portrait
      - 老的未重评记录（无分类字段）继续可用
    """
    scoring = _scoring_section()

    # 规则层：预检未通过一律排除
    rule_pass = score_entry.get("rule_pass")
    if rule_pass == 0:
        return True, "预检未通过（截图/文档/遮挡/低质量/视频等）"

    # 分类闸门（新流水线记录）
    if score_entry.get("has_classification") or score_entry.get("pre_class") or score_entry.get("final_class"):
        pre_cls = score_entry.get("pre_class") or ""
        final_cls = score_entry.get("final_class") or ""
        if pre_cls:
            pre_cls = normalize_classification(pre_cls, default="uncertain")
        if final_cls:
            final_cls = normalize_classification(final_cls, default="uncertain")
        if pre_cls == "other" or final_cls == "other":
            return True, "AI 分类为其他（非风景/人像）"
        if final_cls in ("landscape", "portrait"):
            pass
        elif not final_cls and pre_cls in ("landscape", "portrait"):
            pass
        else:
            return True, "分类不确定且深度结果非风景/人像"

    # 严重问题排除（可选配置；默认按加权分已扣罚）
    if scoring.get("exclude_severe_issues", False):
        severe = score_entry.get("severe")
        if not severe:
            keywords = scoring.get("severe_issue_keywords", []) or []
            issues = str(score_entry.get("issues", "") or "").lower()
            if issues and issues not in ("无", "none"):
                severe = any(str(k).lower() in issues for k in keywords if str(k).strip())
        if severe:
            return True, "存在严重问题（模糊/过曝/遮挡/无主体等）"

    # 最低分阈值
    try:
        threshold = float(scoring.get("min_score_threshold", 0) or 0)
    except (TypeError, ValueError):
        threshold = 0.0
    if threshold > 0:
        score = score_entry.get("score")
        if score is None:
            return True, f"无评分（低于阈值 {threshold}）"
        try:
            if float(score) < threshold:
                return True, f"评分 {score} 低于阈值 {threshold}"
        except (TypeError, ValueError):
            return True, f"评分无效（低于阈值 {threshold}）"

    # 语义层判定（content_filter 开关控制）
    if not CONTENT_FILTER_CFG.get("enabled", True):
        return False, ""
    low_value, reason = is_low_value_photo(
        subject=score_entry.get("subject", ""),
        shot=score_entry.get("shot", ""),
        memory=score_entry.get("memory", ""),
        cfg=CONTENT_FILTER_CFG,
    )
    if low_value:
        return True, reason

    return False, ""

# ─── 年份公平 + 分数加权选片 ───────────────────────────────────
def pick_by_weighted_scores(candidates_by_year, shown_set, score_map, exclude_paths=None):
    """年份公平 + 分数加重的轮盘赌选片，返回 (file_path, shoot_date) 或 None"""
    if not candidates_by_year:
        return None

    exclude_rel = {_normalize_path(p) for p in (exclude_paths or ()) if p}

    # 收集所有候选照片，计算加权分数
    all_candidates = []
    total_photos = 0
    matched_by_path = 0
    matched_by_name = 0
    excluded_count = 0
    path_map = score_map.get("by_path", score_map) if isinstance(score_map, dict) and "by_path" in score_map else score_map
    name_map = score_map.get("by_name", {}) if isinstance(score_map, dict) else {}
    for year, photos in candidates_by_year.items():
        for photo_path, shoot_date in photos:
            total_photos += 1
            # 使用相对路径匹配评分数据（解决跨平台路径不一致问题）
            rel_path = _to_relative(photo_path, PHOTO_DIR)
            if exclude_rel and _normalize_path(rel_path) in exclude_rel:
                continue
            score_entry = path_map.get(rel_path)
            if not score_entry:
                # 兜底：用文件名匹配（目录结构不同时）
                fname = os.path.basename(rel_path)
                score_entry = name_map.get(fname)
                if score_entry:
                    matched_by_name += 1
                else:
                    continue
            else:
                matched_by_path += 1

            # 无意义照片过滤：截图/文档/物品局部特写等不进候选池
            excluded, reason = is_excluded(score_entry, rel_path)
            if excluded:
                excluded_count += 1
                log.debug(f"排除: {os.path.basename(rel_path)} — {reason}")
                continue

            weight = get_weighted_score(score_entry, rel_path, shown_set)

            # 年份公平：给历史年份更高权重，但封顶（不能让低分老照片压过高分新照片）
            scoring = _scoring_section()
            year_bonus = 1.0
            if scoring.get("year_bonus_enabled", True):
                current_year = datetime.now().year
                try:
                    per_year = float(scoring.get("year_bonus_per_year", 0.1))
                except (TypeError, ValueError):
                    per_year = 0.1
                try:
                    bonus_cap = float(scoring.get("year_bonus_cap", 1.25))
                except (TypeError, ValueError):
                    bonus_cap = 1.25
                bonus_cap = max(1.0, bonus_cap)
                if isinstance(year, int) and year < current_year:
                    year_bonus = min(bonus_cap, 1.0 + (current_year - year) * per_year)

            final_weight = weight * year_bonus
            all_candidates.append((photo_path, shoot_date, final_weight))

    matched_photos = matched_by_path + matched_by_name
    log.info(f"评分匹配: {matched_photos}/{total_photos} (路径:{matched_by_path} 文件名:{matched_by_name})")
    if excluded_count:
        log.info(f"🧹 无意义照片排除: {excluded_count} 张（截图/文档/局部特写等，可用 content_filter 配置调整）")

    # 路径匹配诊断：当完全无匹配时输出示例路径
    if matched_photos == 0 and total_photos > 0 and path_map:
        sample_idx = []
        for photos in candidates_by_year.values():
            for p, _ in photos[:2]:
                sample_idx.append(f"  {p} -> {_to_relative(p, PHOTO_DIR)}")
            if len(sample_idx) >= 3:
                break
        sample_db = [f"  {k}" for k in list(path_map.keys())[:3]]
        log.error(f"photo_dir={PHOTO_DIR}")
        log.error(f"索引相对路径示例:\n" + "\n".join(sample_idx))
        log.error(f"数据库相对路径示例:\n" + "\n".join(sample_db))

    if not all_candidates:
        log.error("候选池为空：可能 content_filter 把照片全部排除了，"
                  "可在配置中调大容忍范围或关闭 content_filter")
        return None

    if len(all_candidates) < 20:
        log.warning(f"⚠️ 可推送候选仅剩 {len(all_candidates)} 张，过滤可能过于激进；"
                    f"可在 config.json 的 content_filter 段放宽或关闭")

    # 轮盘赌选择
    total_weight = sum(w for _, _, w in all_candidates)
    if total_weight <= 0:
        # 所有权重为0，随机选择
        import random
        item = random.choice(all_candidates)
        return item[0], item[1]

    import random
    r = random.uniform(0, total_weight)
    cumulative = 0
    for photo_path, shoot_date, weight in all_candidates:
        cumulative += weight
        if cumulative >= r:
            return photo_path, shoot_date

    # 兜底：返回最后一个
    last = all_candidates[-1]
    return last[0], last[1]

# ─── 加载索引文件 ────────────────────────────────────────────────
# 路径工具函数（_normalize_path/_convert_host_path/_to_relative）
# 已统一移至 config_module，此处直接导入使用

def load_index(index_file):
    """加载索引文件，按年份分组，返回 {year: [(file_path, shoot_date), ...]}"""
    if not os.path.exists(index_file):
        log.error(f"索引文件不存在: {index_file}")
        return {}

    candidates_by_year = {}

    with open(index_file, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue

            parts = line.split("|")
            if len(parts) < 2:
                continue

            shoot_date = parts[0].strip()
            file_path = parts[1].strip()

            # 转换宿主机路径为容器内路径
            file_path = _convert_host_path(file_path)
            # 标准化路径格式
            file_path = _normalize_path(file_path)

            # 相对路径拼接 PHOTO_DIR（索引可能是相对路径）
            if not os.path.isabs(file_path):
                file_path = _normalize_path(os.path.join(PHOTO_DIR, file_path))

            if not os.path.exists(file_path):
                continue

            # 解析年份
            year = None
            if shoot_date and len(shoot_date) >= 4:
                try:
                    year = int(shoot_date[:4])
                except ValueError:
                    pass

            if year:
                if year not in candidates_by_year:
                    candidates_by_year[year] = []
                candidates_by_year[year].append((file_path, shoot_date))

    log.info(f"索引加载完成: {sum(len(v) for v in candidates_by_year.values())} 张照片，{len(candidates_by_year)} 个年份")
    return candidates_by_year

# ─── 加载已推送记录 ─────────────────────────────────────────────
def load_shown_set(shown_file):
    """加载已推送照片集合"""
    shown_set = set()
    if os.path.exists(shown_file):
        with open(shown_file, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    shown_set.add(line)
    return shown_set

def save_shown_set(shown_file, shown_set):
    """保存已推送照片集合"""
    with open(shown_file, "w", encoding="utf-8") as f:
        for path in shown_set:
            f.write(path + "\n")

# ─── 推送历史记录（供 WebUI 展示今日推送）────────────────────────
PUSH_HISTORY_KEEP_DAYS = 30

def _push_history_file():
    """推送历史文件路径（与调度任务文件同目录，支持 DATA_DIR 覆盖）"""
    data_dir = Path(os.environ.get("DATA_DIR", SCRIPT_DIR / "data"))
    return data_dir / "push_history.json"

def cache_pushed_image(rel_path, output_path=None):
    """把本次实际推送的处理后图片（裁切/缩放/水印后）缓存到 DATA_DIR/pushed_cache。

    面板「今日推送」通过 /api/today-push/thumb 展示该缓存，所见即实际发送到设备的画面。
    缓存失败只记录警告，不影响推送流程。
    """
    try:
        rel = _normalize_path(str(rel_path or "").strip()).lstrip("/")
        if not rel:
            return None
        src = output_path or OUTPUT_FILE
        if not os.path.isfile(src):
            return None
        target = pushed_cache_file(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".jpg.tmp")
        with open(src, "rb") as f:
            data = f.read()
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, target)
        return str(target)
    except Exception as e:
        log.warning(f"缓存推送图片失败（不影响推送）: {e}")
        return None


def cleanup_pushed_cache(max_age_days=PUSH_HISTORY_KEEP_DAYS + 1):
    """清理超过保留期的推送图片缓存（仅限本程序创建的 pushed_cache/*.jpg）。"""
    try:
        cache_dir = pushed_cache_dir()
        if not cache_dir.is_dir():
            return
        cutoff = datetime.now().timestamp() - max_age_days * 86400
        for item in cache_dir.glob("*.jpg"):
            try:
                if item.stat().st_mtime < cutoff:
                    item.unlink()
            except OSError:
                continue
    except Exception as e:
        log.debug(f"清理推送图片缓存失败: {e}")


def record_push_history(rel_path, shoot_date="", device_name="", success=True,
                        mode="single", batch_id="", error=""):
    """追加一条推送记录（原子写，仅保留最近 N 天）

    mode: single（单设备）/ same（多设备同图）/ distinct（多设备各不同图）
    batch_id: 同一次 push 命令启动产生的所有设备记录共享
    success: False 表示推送失败（供 WebUI 今日推送展示失败并重试），失败记录不写入 shown
    error: 失败原因（success=False 时展示在 WebUI）
    """
    try:
        history_file = _push_history_file()
        history_file.parent.mkdir(parents=True, exist_ok=True)

        entries = []
        if history_file.exists():
            try:
                with open(history_file, "r", encoding="utf-8") as f:
                    entries = json.load(f)
                if not isinstance(entries, list):
                    entries = []
            except Exception:
                entries = []

        entries.append({
            "ts": datetime.now().isoformat(timespec="seconds"),
            "device": device_name or "",
            "rel_path": rel_path,
            "shoot_date": shoot_date or "",
            "success": bool(success),
            "mode": mode or "single",
            "batch_id": batch_id or "",
            "error": "" if success else (error or "推送失败"),
        })

        cutoff = (datetime.now() - timedelta(days=PUSH_HISTORY_KEEP_DAYS)).isoformat()
        entries = [e for e in entries if isinstance(e, dict) and e.get("ts", "") >= cutoff]

        tmp = history_file.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(entries, f, ensure_ascii=False, indent=2)
        os.replace(tmp, history_file)
        cleanup_pushed_cache()
        log.info(f"已记录推送历史: {rel_path}")
    except Exception as e:
        log.warning(f"记录推送历史失败（不影响推送流程）: {e}")

# ─── 图片处理 ────────────────────────────────────────────────────
def _watermark_metrics(img, shoot_date):
    """解析日期/字体并返回 (文本, 字体, 宽, 高)；无法生成时返回 None。"""
    year, month, day = None, None, None
    if shoot_date and len(shoot_date) >= 10:
        try:
            dt = datetime.strptime(shoot_date, "%Y-%m-%d")
            year, month, day = dt.year, dt.month, dt.day
        except ValueError:
            pass
    if not year:
        return None
    watermark_text = WATERMARK_TEXT_FORMAT.format(year=year, month=month, day=day)
    try:
        font = ImageFont.truetype(FONT_FILE, WATERMARK_FONT_SIZE)
    except Exception:
        font = ImageFont.load_default()
    draw = ImageDraw.Draw(img)
    bbox = draw.textbbox((0, 0), watermark_text, font=font)
    text_width = bbox[2] - bbox[0]
    text_height = bbox[3] - bbox[1]
    return watermark_text, font, text_width, text_height


def add_watermark(img, shoot_date, position="br", cfg=None, faces_out=None):
    """添加水印（默认右下角黑色小铭牌，白字显示日期）。

    position: "br"(默认) / "bl" / "tr" / "tl" 或 bottom_right 等别名。
    faces_out: 映射到输出坐标系的人脸框；提供且默认右下角与脸框重叠时，
               依次尝试左下角、右上角，仍冲突则选重叠面积最小的角。
    """
    if not WATERMARK_ENABLED:
        return img

    try:
        metrics = _watermark_metrics(img, shoot_date)
        if not metrics:
            return img
        watermark_text, font, text_width, text_height = metrics

        pos = str(position or "br").strip().lower()
        if smart_crop is not None:
            pos = smart_crop.normalize_watermark_position(pos)
            if faces_out and pos == "br":
                try:
                    pos = smart_crop.choose_watermark_position(
                        img.width, img.height, faces_out,
                        text_width, text_height, cfg=cfg or CFG)
                except Exception as e:
                    log.debug(f"水印避让计算失败，保留右下角: {e}")
                    pos = "br"
        elif pos not in ("br", "bl", "tr", "tl"):
            pos = "br"

        draw = ImageDraw.Draw(img)
        margin = 10
        padding = 4
        if pos == "bl":
            x = margin
            y = img.height - text_height - margin
        elif pos == "tr":
            x = img.width - text_width - margin
            y = margin
        elif pos == "tl":
            x = margin
            y = margin
        else:
            x = img.width - text_width - margin
            y = img.height - text_height - margin

        draw.rectangle(
            [x - padding, y - padding, x + text_width + padding, y + text_height + padding],
            fill=(0, 0, 0)
        )
        draw.text((x, y), watermark_text, font=font, fill=(255, 255, 255))
        return img
    except Exception as e:
        log.warning(f"添加水印失败: {e}")
        return img


def load_vlm_subject_pos(img_path):
    """从评分库读取指定照片的 VLM 主体位置（归一化 {x, y}），没有/失败返回 None。"""
    if smart_crop is None:
        return None
    try:
        if not isinstance(SCORE_DB, (str, os.PathLike)) or not os.path.exists(SCORE_DB):
            return None
        conn = sqlite3.connect(SCORE_DB)
        try:
            rows = conn.execute(
                "SELECT file_path, file_name, vlm_subject_pos FROM photo_scores "
                "WHERE vlm_subject_pos IS NOT NULL AND vlm_subject_pos != ''"
            ).fetchall()
        finally:
            conn.close()
        target_rel = _normalize_path(_to_relative(img_path, PHOTO_DIR))
        target_name = os.path.basename(str(img_path))
        for file_path, file_name, raw_pos in rows:
            rel = _normalize_path(_to_relative(file_path or "", PHOTO_DIR))
            if rel == target_rel or (file_name and file_name == target_name):
                parsed = smart_crop.parse_subject_pos(raw_pos)
                if parsed:
                    return parsed
    except Exception as e:
        log.debug(f"读取 VLM 主体位置失败: {e}")
    return None

MAX_IMAGE_SIZE = 50 * 1024 * 1024

def _smart_crop_flag(cfg):
    """读取 image_processing.smart_crop（默认开启，字符串布尔也兼容）。"""
    raw = (cfg.get("image_processing", {}) or {}).get(
        "smart_crop", DEFAULT_CONFIG.get("image_processing", {}).get("smart_crop", True))
    if isinstance(raw, str):
        return raw.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(raw)


def _center_crop_box(img_w, img_h, out_w, out_h):
    """原居中裁切逻辑（智能裁切关闭或异常时的回退）。"""
    target_ratio = float(out_w) / float(out_h)
    img_ratio = float(img_w) / float(img_h)
    if img_ratio > target_ratio:
        new_w = int(img_h * target_ratio)
        return (img_w - new_w) // 2, 0, new_w, img_h
    if img_ratio < target_ratio:
        new_h = int(img_w / target_ratio)
        return 0, (img_h - new_h) // 2, img_w, new_h
    return 0, 0, img_w, img_h


def process_image(img_path, output_path, shoot_date, cfg=None):
    """处理图片：方向修正 + 智能裁切（保人脸/主体，异常回退居中）+ 缩放 + 水印"""
    if cfg is None:
        cfg = CFG
    try:
        file_size = os.path.getsize(img_path)
        if file_size > MAX_IMAGE_SIZE:
            log.error(f"图片文件过大 ({file_size / 1024 / 1024:.1f}MB)，跳过: {img_path}")
            return False
        img = Image.open(img_path)

        # 方向检查：竖拍/倒置的照片先按 EXIF Orientation 旋转到正确方向，
        # 否则下面的裁切会按错误的长宽比裁掉主体
        auto_rotate = cfg.get("image_processing", {}).get("exif_auto_rotate", EXIF_AUTO_ROTATE)
        img, _, _ = exif_transpose(
            img, enabled=auto_rotate, logger=log,
            label=os.path.basename(img_path)
        )

        # 转换色彩模式
        if img.mode not in ("RGB",):
            img = img.convert("RGB")

        # 从配置读取 EPD 输出分辨率
        img_proc = cfg.get("image_processing", {}) or {}
        out_w = img_proc.get("output_width", 400)
        out_h = img_proc.get("output_height", 300)

        img_w, img_h = img.size
        faces = []
        plan = None
        if _smart_crop_flag(cfg) and smart_crop is not None:
            try:
                faces = smart_crop.detect_faces(img, cfg=img_proc)
                vlm_pos = load_vlm_subject_pos(img_path)
                plan = smart_crop.compute_crop_plan(
                    img_w, img_h, out_w, out_h,
                    faces=faces, vlm_subject_pos=vlm_pos, cfg=img_proc)
            except Exception as e:
                log.warning(f"智能裁切失败，回退居中裁切 {os.path.basename(img_path)}: {e}")
                plan = None

        if plan is not None:
            left = int(plan["left"])
            top = int(plan["top"])
            new_w = int(plan["width"])
            new_h = int(plan["height"])
            crop_source = plan.get("source", "center")
        else:
            left, top, new_w, new_h = _center_crop_box(img_w, img_h, out_w, out_h)
            crop_source = "center"

        img = img.crop((left, top, left + new_w, top + new_h))

        # 缩放到目标尺寸
        img = img.resize((out_w, out_h), Image.LANCZOS)

        # 水印避让人脸：默认右下，冲突时移动；无人脸/未开启时保持右下
        wm_pos = "br"
        if smart_crop is not None and faces:
            try:
                metrics = _watermark_metrics(img, shoot_date)
                if metrics:
                    _, _, tw, th = metrics
                    faces_out = smart_crop.map_faces_to_output(
                        faces, (left, top, new_w, new_h), out_w, out_h)
                    wm_pos = smart_crop.choose_watermark_position(
                        out_w, out_h, faces_out, tw, th, cfg=img_proc)
            except Exception as e:
                log.debug(f"水印避让计算失败，保留右下角: {e}")
                wm_pos = "br"

        # 添加水印
        img = add_watermark(img, shoot_date, position=wm_pos)

        # 保存（使用配置的 JPEG 质量）
        jpeg_q = img_proc.get("jpeg_quality", 80)
        img.save(output_path, "JPEG", quality=jpeg_q)

        if smart_crop is not None:
            log.info(
                f"裁切[{crop_source}] 源图 {img_w}x{img_h} 裁切框 ({left},{top},{new_w},{new_h}) "
                f"人脸 {len(faces)} 个 水印 {wm_pos}: {os.path.basename(img_path)}"
            )
        log.info(f"图片处理完成: {output_path}")
        return True
    except Exception as e:
        log.error(f"图片处理失败 {img_path}: {e}")
        return False

# ─── 推送功能 ────────────────────────────────────────────────────
def push_to_device(img_path, device_config=None):
    """推送图片到指定设备"""
    if device_config is None:
        device_config = get_device_config()
    if not device_config:
        log.error("没有可用设备配置")
        return False
    
    api_key = device_config.get("api_key", "")
    device_mac = device_config.get("device_mac", "")
    api_base = (device_config.get("api_base") or "https://cloud.zectrix.com/open/v1/devices").rstrip("/")
    page_id = device_config.get("page_id", 1)
    dither = device_config.get("dither", True)

    # 位深：1=1 位黑白（默认，不发送 bitDepth 字段保持旧请求不变）；
    # 4=4 位 16 灰阶（需要设备固件 ≥3.7.9）。解析失败按默认 1 处理。
    raw_bit_depth = device_config.get("bit_depth", 1)
    if isinstance(raw_bit_depth, bool) or raw_bit_depth in (None, ""):
        bit_depth = 1
    else:
        try:
            bit_depth = int(raw_bit_depth)
        except (TypeError, ValueError):
            bit_depth = 1
    if bit_depth not in (1, 4):
        bit_depth = 1
    
    if not api_key or not device_mac:
        log.error(f"设备 '{device_config.get('name', '?')}' 的 API_KEY 或 DEVICE_MAC 未配置")
        return False
    
    url = f"{api_base}/{device_mac}/display/image"

    safe_img_path = os.path.realpath(img_path)
    if not os.path.isfile(safe_img_path):
        log.error(f"文件不存在或路径无效: {img_path}")
        return False

    resp = None
    try:
        with open(safe_img_path, "rb") as f:
            files = {"images": f}
            data = {
                "pageId": page_id,
                "dither": "true" if dither else "false"
            }
            if bit_depth == 4:
                data["bitDepth"] = "4"
            headers = {"X-API-Key": api_key}

            masked_key = f"{api_key[:4]}...{api_key[-4:]}" if len(api_key) > 8 else "****"
            log.debug(f"请求头 X-API-Key: {masked_key}")

            resp = requests.post(url, files=files, data=data, headers=headers, timeout=30)
            resp.raise_for_status()

            log.info(f"推送到 '{device_config.get('name', '?')}' 成功")
            return True
    except requests.HTTPError as e:
        err_resp = getattr(e, "response", None) or resp
        status = getattr(err_resp, "status_code", None)
        body = ""
        if err_resp is not None:
            try:
                body = (err_resp.text or "")[:300]
            except Exception:
                body = ""
        log.error(
            f"推送到 '{device_config.get('name', '?')}' 失败: "
            f"HTTP {status} 响应: {body}"
        )
        return False
    except Exception as e:
        log.error(f"推送到 '{device_config.get('name', '?')}' 失败: {e}")
        return False

def cleanup_old_images(project_dir):
    """清理旧的推送图片"""
    if not CLEANUP_OLD or not project_dir:
        return
    
    try:
        for f in os.listdir(project_dir):
            if f.endswith(".jpg") and f != "zectrix_today.jpg":
                os.remove(os.path.join(project_dir, f))
        log.info("旧图片清理完成")
    except Exception as e:
        log.warning(f"清理旧图片失败: {e}")

# ─── 主流程 ──────────────────────────────────────────────────────
def _select_photo(exclude_paths=None):
    """按配置选择一张照片（跳过 exclude_paths 中的相对路径），返回 (photo, shoot_date, shown_set)"""
    exclude_rel = {_normalize_path(p) for p in (exclude_paths or ()) if p}
    log.info("开始选片流程")

    # 1. 加载索引
    candidates_by_year = load_index(INDEX_FILE)
    if not candidates_by_year:
        log.error("没有可用的照片索引")
        return None

    # 2. 加载已推送记录（统一转为相对路径，确保跨平台兼容）
    shown_set = load_shown_set(SHOWN_FILE)
    shown_set = {_to_relative(p, PHOTO_DIR) for p in shown_set}

    # 每年1月1日重置
    import time as _time
    _now_year = _time.localtime().tm_year
    if os.path.exists(SHOWN_FILE):
        _mtime_year = _time.localtime(os.path.getmtime(SHOWN_FILE)).tm_year
        if _mtime_year < _now_year:
            log.info(f"📅 新年重置: {_mtime_year} → {_now_year}")
            shown_set.clear()
            save_shown_set(SHOWN_FILE, shown_set)

    # 3. 加载评分数据（如果启用）
    score_map = {}
    if USE_SCORE_RANKING:
        score_map = load_score_db()

    # 4. 选片
    selected_photo = None
    shoot_date = None

    has_scores = isinstance(score_map, dict) and (score_map.get("by_path") or score_map.get("by_name"))
    if has_scores and USE_SCORE_RANKING:
        # 使用评分加权选片（同时排除本批次已选照片）
        log.info("使用评分加权选片")
        result = pick_by_weighted_scores(
            candidates_by_year, shown_set, score_map, exclude_paths=exclude_rel)
        if result:
            selected_photo, shoot_date = result
    else:
        # 降级：随机选择（仅从已评分照片）
        log.info("降级：仅从已评分照片中随机选择")
        import random
        path_map = score_map.get("by_path", score_map) if isinstance(score_map, dict) and "by_path" in score_map else score_map
        name_map = score_map.get("by_name", {}) if isinstance(score_map, dict) else {}
        scored_photos = []
        excluded = 0
        for photos in candidates_by_year.values():
            for p, sd in photos:
                rel = _normalize_path(_to_relative(p, PHOTO_DIR))
                if exclude_rel and rel in exclude_rel:
                    continue
                entry = path_map.get(rel) or path_map.get(_to_relative(p, PHOTO_DIR)) or name_map.get(os.path.basename(p))
                if not entry:
                    continue
                # 降级路径同样过滤无意义照片
                is_excl, _ = is_excluded(entry, _to_relative(p, PHOTO_DIR))
                if is_excl:
                    excluded += 1
                    continue
                scored_photos.append((p, sd))
        if excluded:
            log.info(f"🧹 无意义照片排除: {excluded} 张")
        if scored_photos:
            selected_photo, shoot_date = random.choice(scored_photos)
        else:
            log.error("候选池为空：可能 content_filter 把照片全部排除了，"
                      "可在配置中调大容忍范围或关闭 content_filter")

    if not selected_photo:
        log.error("选片失败")
        return None

    log.info(f"选中照片: {os.path.basename(selected_photo)}")
    return selected_photo, shoot_date, shown_set


def mark_photo_shown(rel_path):
    """把一张已成功推送的照片写入 shown 记录"""
    rel = _normalize_path(str(rel_path or "").strip())
    if not rel:
        return
    shown_set = load_shown_set(SHOWN_FILE)
    shown_set = {_normalize_path(_to_relative(p, PHOTO_DIR)) for p in shown_set}
    shown_set.add(rel)
    save_shown_set(SHOWN_FILE, shown_set)


def get_history_image(output_path=None, mark_shown=True, exclude_paths=None):
    """主选片流程。

    output_path: 处理输出路径，默认 OUTPUT_FILE
    mark_shown: 选片处理后是否立即写入 shown 记录（多设备 distinct 需推送成功后再写）
    exclude_paths: 本次批次已选中的相对路径集合，避免重复选片
    """
    log.info("=" * 50)
    target_output = output_path or OUTPUT_FILE
    selected = _select_photo(exclude_paths=exclude_paths)
    if not selected:
        return None
    selected_photo, shoot_date, shown_set = selected

    # 5. 处理图片
    if not process_image(selected_photo, target_output, shoot_date):
        return None

    rel_path = _to_relative(selected_photo, PHOTO_DIR)
    # 缓存本次实际发送的处理后图片（面板今日推送用于确认实际裁切范围）
    cache_pushed_image(rel_path, target_output)
    # 6. 更新已推送记录（保存相对路径，确保跨平台兼容）
    if mark_shown:
        shown_set.add(rel_path)
        save_shown_set(SHOWN_FILE, shown_set)

    log.info("=" * 50)
    return target_output, rel_path, shoot_date


def resolve_target_devices(device_name="", select_all=False):
    """解析并校验目标设备（选片前调用，失败不消耗 shown 记录）。

    返回 (devices, error_message)。任一台设备缺少 MAC / API Key 都整体报错。
    """
    devices = _get_devices()
    if not devices:
        return None, "没有可用的设备配置"

    if select_all:
        targets = list(devices)
        missing = []
        for d in targets:
            if (not str(d.get("device_mac", "") or "").strip()
                    or not str(d.get("api_key", "") or "").strip()):
                missing.append(str(d.get("name", "") or "未命名设备"))
        if missing:
            return None, ("以下设备缺少设备 MAC 或 API Key，已取消整批推送："
                          + "、".join(missing))
        return targets, None

    if device_name:
        target = get_device_config(device_name)
        if not target:
            return None, f"未找到设备: {device_name}"
    else:
        target = get_device_config()
        if not target:
            return None, "没有可用的设备配置"

    if (not str(target.get("device_mac", "") or "").strip()
            or not str(target.get("api_key", "") or "").strip()):
        return None, (f"设备 '{target.get('name', '?')}' 缺少设备 MAC 或 API Key，"
                      "无法推送")
    return [target], None


def _log_push_summary(mode, batch_id, results):
    ok_count = sum(1 for r in results if r.get("success"))
    log.info(f"多设备推送结果（方式: {mode}，批次: {batch_id}）："
             f"成功 {ok_count}/{len(results)}")
    for r in results:
        status = "✅ 成功" if r.get("success") else "❌ 失败"
        detail = r.get("error") or r.get("rel_path") or ""
        log.info(f"  {status} | {r.get('device', '')} | {detail}")


def push_multi_device(targets, mode, batch_id):
    """一次推送多台设备：same=同一张照片，distinct=各选一张互不重复照片。

    仅成功推送的设备写历史；失败/跳过不污染 shown 记录。返回是否全部成功。
    """
    results = []
    overall_ok = True

    if mode == "same":
        selected = get_history_image(mark_shown=False)
        if not selected:
            log.error("选片失败，取消本批多设备推送")
            return False
        output_file, rel_path, shoot_date = selected
        any_success = False
        for device in targets:
            name = device.get("name", "")
            ok = push_to_device(output_file, device)
            if ok:
                any_success = True
                record_push_history(rel_path, shoot_date, name, True,
                                    mode="same", batch_id=batch_id)
            else:
                overall_ok = False
                record_push_history(rel_path, shoot_date, name, False,
                                    mode="same", batch_id=batch_id, error="推送失败")
                log.error(f"设备 '{name}' 推送失败，已记录失败状态（不标记为已展示）")
            results.append({
                "device": name,
                "success": ok,
                "rel_path": rel_path,
                "error": "" if ok else "推送失败",
            })
        if any_success:
            mark_photo_shown(rel_path)
        else:
            overall_ok = False
    else:
        # distinct：每台设备依次选一张本批次未出现的照片
        used_paths = set()
        for device in targets:
            name = device.get("name", "")
            selected = get_history_image(mark_shown=False, exclude_paths=used_paths)
            if not selected:
                overall_ok = False
                msg = "候选照片不足或选片失败，已跳过（本批次已选照片不重复）"
                log.error(f"设备 '{name}' {msg}")
                results.append({
                    "device": name,
                    "success": False,
                    "rel_path": "",
                    "error": msg,
                })
                continue
            output_file, rel_path, shoot_date = selected
            used_paths.add(_normalize_path(rel_path))
            ok = push_to_device(output_file, device)
            if ok:
                mark_photo_shown(rel_path)
                record_push_history(rel_path, shoot_date, name, True,
                                    mode="distinct", batch_id=batch_id)
            else:
                overall_ok = False
                record_push_history(rel_path, shoot_date, name, False,
                                    mode="distinct", batch_id=batch_id, error="推送失败")
                log.error(f"设备 '{name}' 推送失败，已记录失败状态（不标记为已展示）")
            results.append({
                "device": name,
                "success": ok,
                "rel_path": rel_path,
                "error": "" if ok else "推送失败",
            })

    _log_push_summary(mode, batch_id, results)
    return overall_ok

def _find_shoot_date_for_rel(rel_path):
    """按相对路径从索引文件反查拍摄日期（重试推送水印用），找不到返回空串"""
    try:
        target = _normalize_path(rel_path)
        with open(INDEX_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or "|" not in line:
                    continue
                shoot_date, raw_path = line.split("|", 1)
                file_path = _normalize_path(_convert_host_path(raw_path.strip()))
                if not os.path.isabs(file_path):
                    file_path = _normalize_path(os.path.join(PHOTO_DIR, file_path))
                if _normalize_path(_to_relative(file_path, PHOTO_DIR)) == target:
                    return shoot_date.strip()
    except Exception as e:
        log.debug(f"索引查找拍摄日期失败: {e}")
    return ""


def push_specific_photo(rel_path, device_name):
    """把指定照片重推到指定设备（今日推送失败记录的重试入口）。

    成功：写入 shown 记录并记一条成功历史（新批次）；
    失败：记一条 success=False 历史（供前端继续重试），不标记为已展示。
    """
    batch_id = f"{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:10]}"
    targets, err = resolve_target_devices(device_name, select_all=False)
    if err:
        log.error(err)
        return False
    device_cfg = targets[0]
    name = device_cfg.get("name", "")

    rel = _normalize_path(str(rel_path or "").strip()).lstrip("/")
    if not rel:
        log.error("重试推送失败：缺少照片相对路径")
        return False

    abs_path = _normalize_path(os.path.join(PHOTO_DIR, rel))
    try:
        photo_root = os.path.realpath(PHOTO_DIR)
        real_path = os.path.realpath(abs_path)
        if os.path.commonpath([photo_root, real_path]) != photo_root:
            log.error(f"重试推送失败：照片不在照片目录内: {rel}")
            return False
    except Exception:
        log.error(f"重试推送失败：无法校验照片路径: {rel}")
        return False

    if not os.path.isfile(real_path):
        log.error(f"重试推送失败：照片文件不存在: {abs_path}")
        return False

    shoot_date = _find_shoot_date_for_rel(rel)
    log.info(f"重试推送: {rel} -> {name}（批次 {batch_id}）")
    if not process_image(real_path, OUTPUT_FILE, shoot_date):
        record_push_history(rel, shoot_date, name, False, mode="single",
                            batch_id=batch_id, error="图片处理失败")
        return False

    cache_pushed_image(rel, OUTPUT_FILE)
    ok = push_to_device(OUTPUT_FILE, device_cfg)
    if ok:
        mark_photo_shown(rel)
        record_push_history(rel, shoot_date, name, True, mode="single", batch_id=batch_id)
        log.info(f"重试推送成功: {rel} -> {name}")
    else:
        record_push_history(rel, shoot_date, name, False, mode="single",
                            batch_id=batch_id, error="推送失败")
        log.error(f"重试推送失败: {rel} -> {name}")
    return ok


# ─── CLI 入口 ────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="记忆相册 · ZecTrix Note4 推送系统 v2.0")
    sub = parser.add_subparsers(dest="command")
    
    # 选片并推送（可选指定设备，或 --all 推送到全部设备）
    p = sub.add_parser("push", help="选片并推送到设备")
    target_group = p.add_mutually_exclusive_group()
    target_group.add_argument("--device", default="", help="只推送到指定单台设备（名称或 MAC）")
    target_group.add_argument("--all", action="store_true",
                              help="推送到全部已配置设备（按多设备推送方式分发；不指定 --device 时默认如此）")
    
    # 重试推送指定照片到指定设备（供 WebUI 失败重试）
    ph = sub.add_parser("push-photo", help="重推指定照片到指定设备（失败重试）")
    ph.add_argument("--device", required=True, help="设备名称或 MAC")
    ph.add_argument("--rel-path", required=True, help="照片相对路径（推送历史中的 rel_path）")

    # 仅选片（不推送）
    sub.add_parser("select", help="仅选片（不推送）")
    
    # 查看配置
    sub.add_parser("config", help="查看当前配置")
    
    args = parser.parse_args()
    
    if not args.command:
        parser.print_help()
        return

    if args.command == "push-photo":
        ok = push_specific_photo(args.rel_path, args.device)
        sys.exit(0 if ok else 1)

    if args.command == "push":
        batch_id = f"{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:10]}"

        # 不指定 --device（或显式 --all）时推送到全部已配置设备
        if args.all or not args.device:
            targets, err = resolve_target_devices(select_all=True)
            if err:
                log.error(err)
                sys.exit(1)
            mode = get_multi_device_mode()
            if mode not in ("same", "distinct"):
                mode = "same"
            log.info(f"📡 推送到全部设备（{len(targets)} 台），方式: "
                     f"{'相同照片' if mode == 'same' else '不同照片'}，批次: {batch_id}")
            ok = push_multi_device(targets, mode, batch_id)
            sys.exit(0 if ok else 1)

        # 单台设备：先解析并校验设备，避免设备无效时仍消耗选片记录
        targets, err = resolve_target_devices(args.device, select_all=False)
        if err:
            log.error(err)
            sys.exit(1)
        device_cfg = targets[0]

        # 单台设备同样先选片但不立即写 shown，推送成功后再标记已展示
        result = get_history_image(mark_shown=False)
        if result:
            output_file, photo_rel, photo_date = result
            log.info(f"选片成功: {output_file}")
            # 推送
            if push_to_device(output_file, device_cfg):
                mark_photo_shown(photo_rel)
                record_push_history(photo_rel, photo_date, device_cfg.get("name", ""),
                                    True, mode="single", batch_id=batch_id)
            else:
                record_push_history(photo_rel, photo_date, device_cfg.get("name", ""),
                                    False, mode="single", batch_id=batch_id, error="推送失败")
                log.error("推送失败，已记录失败状态（不标记为已展示）")
                sys.exit(1)
        else:
            log.error("选片失败")
            sys.exit(1)
    
    elif args.command == "select":
        result = get_history_image()
        if result:
            log.info(f"选片成功: {result[0]}")
        else:
            log.error("选片失败")
            sys.exit(1)
    
    elif args.command == "config":
        print(json.dumps(CFG, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
