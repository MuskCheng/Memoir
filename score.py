#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
照片 AI 评分系统 v1.0
整合 photo-analyzer 的工程化优点 + Memoir 的规则过滤层
- 集中式配置管理 (config.json)
- 文件哈希去重 + 断点续传
- 完善日志系统 (logging 模块)
- 优雅中断处理
- 进度预估
- 规则过滤层 (filter.py)
- VLM 评分 (Ollama qwen3.5:4b)
"""

import os
import sys
import json
import time
import base64
import hashlib
import sqlite3
import logging
import argparse
import signal
import subprocess
import io
import requests
from pathlib import Path
from datetime import datetime
from PIL import Image, ExifTags

# ─── Windows UTF-8 强制输出 ───────────────────────────────────────
if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

# ─── 配置加载 ────────────────────────────────────────────────────
from config_module import load_config, SCRIPT_DIR, CONFIG_FILE, get_db_schema_ddl, DEFAULT_CONFIG, \
    ensure_photo_scores_columns, \
    normalize_path as _normalize_path, convert_host_path as _convert_host_path, to_relative as _to_relative

CFG = load_config()

# ─── 默认视觉模型 ────────────────────────────────────────────────
# 2026-10 起默认模型由 7B 旧模型换成 qwen3.5:4b：
# 体积 4.7GB → 3.3~4.0GB，prompt token 1112 → 408，视觉理解能力同代更新。
# 真相源在 config_module.DEFAULT_CONFIG["ollama"]["model"]
DEFAULT_VISION_MODEL = DEFAULT_CONFIG.get("ollama", {}).get("model", "qwen3.5:4b")

# ─── 日志系统 ────────────────────────────────────────────────────
def setup_logging():
    """设置日志系统（如果已配置则跳过，避免重复 force=True 关闭 sys.stdout）"""
    root_logger = logging.getLogger()
    if root_logger.hasHandlers() and any(
        isinstance(h, logging.StreamHandler) for h in root_logger.handlers
    ):
        return logging.getLogger(__name__)
    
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

# ─── 导入规则过滤模块 ─────────────────────────────────────────
try:
    from filter import analyze_image_quality
    RULES_AVAILABLE = True
    log.info("✅ 规则过滤模块已加载")
except ImportError:
    RULES_AVAILABLE = False
    log.warning("⚠️ 规则过滤模块未找到，将跳过规则过滤")

# ─── 数据库管理 ─────────────────────────────────────────────────
class ScoreDB:
    """评分数据库管理类（支持哈希去重 + 断点续传）"""
    
    def __init__(self, db_path=None):
        self.db_path = db_path or CFG.get("paths", {}).get("score_db",
                                                          SCRIPT_DIR / "zectrix_scores.sqlite")
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        # WAL 模式：读写互不阻塞（WebUI 轮询统计不会卡死评分提交）
        # busy_timeout：偶发锁竞争时等待而非立刻报错
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=30000")
        self._init_tables()
        log.info(f"数据库已连接: {self.db_path}")
    
    def _init_tables(self):
        """初始化数据库表结构（含老库字段迁移）"""
        self.conn.executescript(get_db_schema_ddl())
        # 老库没有 vlm_subject/vlm_shot/vlm_memory 列时自动补齐（幂等）
        added = ensure_photo_scores_columns(self.conn)
        if added:
            log.info(f"数据库已升级，新增字段: {', '.join(added)}")
        self.conn.commit()
        log.info("数据库表已初始化")
    
    def file_hash(self, path):
        """计算文件哈希（路径+大小+mtime 的 MD5）"""
        try:
            stat = os.stat(path)
            key = f"{path}:{stat.st_size}:{stat.st_mtime}"
            return hashlib.md5(key.encode()).hexdigest()
        except OSError as e:
            log.error(f"计算哈希失败 {path}: {e}")
            return None
    
    def exists(self, file_hash):
        """检查文件哈希是否已存在"""
        row = self.conn.execute(
            "SELECT 1 FROM photo_scores WHERE file_hash = ?", (file_hash,)
        ).fetchone()
        return row is not None

    def find_duplicate(self, file_name, file_size):
        """按文件名+大小查找重复记录（跨平台迁移场景）"""
        row = self.conn.execute(
            "SELECT file_hash, file_path, vlm_done FROM photo_scores WHERE file_name = ? AND file_size = ?",
            (file_name, file_size)
        ).fetchone()
        return row

    def update_path(self, old_hash, new_hash, new_path):
        """更新记录的哈希和路径（合并重复记录）"""
        self.conn.execute(
            "UPDATE photo_scores SET file_hash = ?, file_path = ? WHERE file_hash = ?",
            (new_hash, new_path, old_hash)
        )

    def insert_pending(self, file_hash, file_path, file_name, file_size, mtime,
                      shoot_date=None, year=None, month=None, day=None):
        """插入待处理记录"""
        self.conn.execute(
            """INSERT OR IGNORE INTO photo_scores
               (file_hash, file_path, file_name, file_size, mtime,
                shoot_date, year, month, day, vlm_done)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)""",
            (file_hash, file_path, file_name, file_size, mtime,
             shoot_date, year, month, day)
        )

    def cleanup_orphans(self, photo_dir):
        """清理孤立记录：文件在磁盘上不存在的记录（含已评分）"""
        # 安全防护：照片目录不可达时（如 NAS 掉线/挂载未就绪）跳过清理，防止误删全部记录
        if not photo_dir or not os.path.isdir(photo_dir):
            log.warning(f"⚠️ 照片目录不可达，跳过孤立记录清理: {photo_dir}")
            return 0

        cursor = self.conn.execute(
            "SELECT file_hash, file_path, file_name FROM photo_scores"
        )
        orphans = []
        for row in cursor:
            fpath = row["file_path"]
            # 检查完整路径是否存在
            if os.path.exists(fpath):
                continue
            # 相对路径拼接 photo_dir 再检查
            if photo_dir and not os.path.isabs(fpath):
                full = os.path.normpath(os.path.join(photo_dir, fpath))
                if os.path.exists(full):
                    continue
            orphans.append(row["file_hash"])

        if orphans:
            self.conn.executemany(
                "DELETE FROM photo_scores WHERE file_hash = ?",
                [(h,) for h in orphans]
            )
            self.conn.commit()
            log.info(f"清理了 {len(orphans)} 条孤立记录（文件不存在）")
        return len(orphans)
    
    def update_rule_result(self, file_hash, rule_result):
        """更新规则过滤结果"""
        self.conn.execute(
            """UPDATE photo_scores SET 
                rule_pass = ?, rule_blur = ?, rule_bright = ?, 
                rule_ratio = ?, rule_size = ?, rule_color_var = ?, rule_reasons = ?
               WHERE file_hash = ?""",
            (
                rule_result.get("rule_pass", 0),
                rule_result.get("blur_score"),
                rule_result.get("brightness"),
                rule_result.get("aspect_ratio"),
                rule_result.get("file_size_kb"),
                rule_result.get("color_variance"),
                json.dumps(rule_result.get("reject_reasons", []), ensure_ascii=False),
                file_hash
            )
        )
    
    def update_vlm_result(self, file_hash, vlm_result):
        """更新 VLM 评分结果（含无意义照片过滤的语义字段）"""
        self.conn.execute(
            """UPDATE photo_scores SET
                vlm_done = 1, vlm_score = ?, vlm_desc = ?, vlm_tags = ?,
                vlm_scene = ?, vlm_highlights = ?, vlm_issues = ?,
                vlm_subject = ?, vlm_shot = ?, vlm_memory = ?,
                vlm_raw = ?, scored_at = ?
               WHERE file_hash = ?""",
            (
                vlm_result.get("score"),
                vlm_result.get("description", ""),
                json.dumps(vlm_result.get("tags", []), ensure_ascii=False),
                vlm_result.get("scene", ""),
                vlm_result.get("highlights", ""),
                vlm_result.get("issues", ""),
                vlm_result.get("subject", ""),
                vlm_result.get("shot", ""),
                vlm_result.get("memory", ""),
                json.dumps(vlm_result, ensure_ascii=False),
                datetime.now().isoformat(),
                file_hash
            )
        )
        # 立即提交：单张评分耗时数十秒，逐条提交开销可忽略，
        # 且能让 WebUI 的已评分页与统计实时可见
        self.conn.commit()
    
    def mark_vlm_error(self, file_hash, error_msg):
        """标记 VLM 处理失败"""
        self.conn.execute(
            "UPDATE photo_scores SET vlm_error = ? WHERE file_hash = ?",
            (error_msg, file_hash)
        )
    
    def get_pending(self, limit=None):
        """获取待处理的记录（按入库顺序，保证断点续评顺序稳定）"""
        sql = "SELECT * FROM photo_scores WHERE vlm_done = 0 AND vlm_error IS NULL ORDER BY rowid"
        if limit:
            sql += " LIMIT ?"
            return self.conn.execute(sql, (int(limit),)).fetchall()
        return self.conn.execute(sql).fetchall()
    
    def get_completed(self):
        """获取已完成的记录"""
        return self.conn.execute(
            "SELECT * FROM photo_scores WHERE vlm_done = 1"
        ).fetchall()
    
    def get_stats(self):
        """获取统计信息"""
        stats = {}
        for row in self.conn.execute(
            "SELECT vlm_done, COUNT(*) as cnt FROM photo_scores GROUP BY vlm_done"
        ):
            stats["done" if row[0] == 1 else "pending"] = row[1]
        
        # 规则过滤统计
        rule_pass = self.conn.execute(
            "SELECT COUNT(*) FROM photo_scores WHERE rule_pass = 1"
        ).fetchone()[0]
        stats["rule_pass"] = rule_pass
        
        return stats
    
    def get_top_rated(self, limit=20):
        """获取评分最高的照片"""
        return self.conn.execute(
            "SELECT * FROM photo_scores WHERE vlm_done = 1 ORDER BY vlm_score DESC LIMIT ?",
            (limit,)
        ).fetchall()
    
    def search_by_scene(self, scene):
        """按场景搜索"""
        return self.conn.execute(
            "SELECT * FROM photo_scores WHERE vlm_done = 1 AND vlm_scene LIKE ? ORDER BY vlm_score DESC",
            (f"%{scene}%",)
        ).fetchall()
    
    def commit(self):
        """提交事务"""
        self.conn.commit()
    
    def close(self):
        """关闭数据库连接"""
        self.conn.close()

# ─── 图片预处理 ──────────────────────────────────────────────────
# 非 JPEG 超大图硬上限：防止全量解码+缩放耗尽内存被 OOM 静默击杀
_MAX_DECODE_PIXELS = 100_000_000

def preprocess_image(img_path):
    """图片预处理（缩放 + 压缩，CPU 推理优化关键）"""
    max_side = CFG.get("image_processing", {}).get("max_side", 512)
    quality = CFG.get("image_processing", {}).get("jpeg_quality", 80)

    try:
        img = Image.open(img_path)
        # JPEG 在解码阶段直接降采样，高像素照片不再全量解码
        if img.format == "JPEG":
            img.draft("RGB", (max_side * 2, max_side * 2))
        # 非 JPEG 超大图：向上抛出，由主循环标记为失败并继续
        if img.width * img.height > _MAX_DECODE_PIXELS:
            raise ValueError(f"图片尺寸过大({img.width}x{img.height})，跳过 VLM 评分")

        # 转换色彩模式
        if img.mode not in ("RGB",):
            img = img.convert("RGB")

        # 等比缩放
        w, h = img.size
        if max(w, h) > max_side:
            ratio = max_side / max(w, h)
            new_w, new_h = int(w * ratio), int(h * ratio)
            img = img.resize((new_w, new_h), Image.LANCZOS)

        # 输出为 JPEG bytes
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=True)
        return buf.getvalue()

    except ValueError:
        raise
    except Exception as e:
        log.warning(f"图片预处理失败 {img_path}: {e}，使用原图")
        with open(img_path, "rb") as f:
            return f.read()

def encode_image(img_path):
    """将图片编码为 base64"""
    img_bytes = preprocess_image(img_path)
    return base64.b64encode(img_bytes).decode()

# ─── VLM 推理 ────────────────────────────────────────────────────
def call_vlm(img_path, retries=None):
    """调用 Ollama VLM 进行图片评分"""
    # 从 config_module 获取默认值
    default_ollama = DEFAULT_CONFIG.get("ollama", {})
    default_processing = DEFAULT_CONFIG.get("processing", {})
    
    # 重试配置从 processing 段获取
    processing_cfg = CFG.get("processing", {})
    max_retries = retries or processing_cfg.get("max_retries", default_processing.get("max_retries", 2))
    retry_delay = processing_cfg.get("retry_delay", default_processing.get("retry_delay", 3))
    
    # Ollama 配置
    ollama_cfg = CFG.get("ollama", {})
    ollama_url = ollama_cfg.get("base_url", default_ollama.get("base_url", "http://localhost:11434"))
    api_endpoint = ollama_cfg.get("api_endpoint", default_ollama.get("api_endpoint", "/api/generate"))
    model = ollama_cfg.get("model", default_ollama.get("model", DEFAULT_VISION_MODEL))
    timeout = ollama_cfg.get("timeout", default_ollama.get("timeout", 200))
    # 部分新模型（Qwen3.5 等）默认带"思考"模式，会在 JSON 前输出推理过程，
    # 导致解析失败/变慢。true = 显式关闭思考（需 Ollama 与该模型支持）
    disable_think = ollama_cfg.get("disable_think", True)
    
    # 构建 API 地址
    if api_endpoint.startswith("http://") or api_endpoint.startswith("https://"):
        url = api_endpoint
    elif api_endpoint.startswith("/"):
        url = ollama_url + api_endpoint
    else:
        url = ollama_url + "/" + api_endpoint
    
    # 构建提示词（不硬编码分数，引导模型自己判断）
    prompt = """请分析这张照片的质量和内容，按以下 JSON 格式输出（不要其他文字）：
{
  "score": 0~10之间的浮点数（照片质量分，考虑构图/光线/内容/情感价值，要求严格评分，不要全给高分，普通照片4~6分，好照片6~8分，精品8~10分）,
  "description": "15字内简洁描述照片内容",
  "tags": ["3-5个相关标签"],
  "scene": "人像/风景/美食/宠物/建筑/文档/夜景/其他（只选一个最合适的）",
  "highlights": "照片亮点（20字内）",
  "issues": "不足或问题（若无则填"无"）",
  "subject": "画面主体类型，只能是：人物/宠物/风景/建筑/物品/美食/文档/屏幕/其他（只选一个最合适的）",
  "shot": "景别，只能是：全景/中景/特写（画面是否包含完整主体；只有物体或人物的一小部分局部算特写）",
  "memory": "这张照片作为日常回忆的价值，只能是：高/中/低（截图、文档、无意义的局部特写、空场景算低）"
}"""
    
    img_b64 = encode_image(img_path)
    
    # 判断使用哪个 API 格式
    # /api/generate (Ollama 原生): 兼容性好，支持多模态，可传 think 参数
    # /v1/chat/completions (OpenAI 兼容): 个别模型返回空 content，且不支持 think
    use_ollama_gen = "/api/generate" in url
    
    for attempt in range(1, max_retries + 1):
        try:
            if use_ollama_gen:
                # ── Ollama 原生 /api/generate ──────────────────────
                payload = {
                    "model": model,
                    "prompt": prompt,
                    "images": [img_b64],
                    "stream": False,
                    "options": {
                        "temperature": ollama_cfg.get("temperature", default_ollama.get("temperature", 0.1)),
                        "num_predict": ollama_cfg.get("num_predict", default_ollama.get("num_predict", 320)),
                        "num_ctx": ollama_cfg.get("num_ctx", default_ollama.get("num_ctx", 4096)),
                        "num_thread": ollama_cfg.get("num_thread", default_ollama.get("num_thread", 0)),
                        "repeat_penalty": ollama_cfg.get("repeat_penalty", default_ollama.get("repeat_penalty", 1.1)),
                    },
                }
                # 关闭"思考"输出（Qwen3.5 等默认会先思考再答题，JSON 会被推理文字污染）
                if disable_think:
                    payload["think"] = False
            else:
                # ── OpenAI 兼容 /v1/chat/completions ─────────────────
                payload = {
                    "model": model,
                    "messages": [
                        {"role": "user", "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"}}
                        ]}
                    ],
                    "stream": False,
                    "options": {
                        "temperature": ollama_cfg.get("temperature", default_ollama.get("temperature", 0.1)),
                        "num_predict": ollama_cfg.get("num_predict", default_ollama.get("num_predict", 320)),
                        "num_ctx": ollama_cfg.get("num_ctx", default_ollama.get("num_ctx", 4096)),
                        "num_thread": ollama_cfg.get("num_thread", default_ollama.get("num_thread", 0)),
                        "repeat_penalty": ollama_cfg.get("repeat_penalty", default_ollama.get("repeat_penalty", 1.1)),
                    },
                }
                if disable_think:
                    payload.setdefault("chat_template_kwargs", {})["enable_thinking"] = False
            
            resp = requests.post(url, json=payload, timeout=timeout, verify=True)

            # 兼容性兜底：老版本 Ollama 不认识 think 字段时会返回 4xx，
            # 自动去掉该参数重试一次，避免整库评分失败
            if resp.status_code >= 400 and disable_think and "think" in resp.text:
                payload.pop("think", None)
                resp = requests.post(url, json=payload, timeout=timeout, verify=True)

            resp.raise_for_status()
            d = resp.json()
            
            if use_ollama_gen:
                raw = d.get("response", "")
            else:
                raw = d.get("message", {}).get("content", "")
            
            result = parse_json_response(raw)
            if result:
                return result
            raise ValueError(f"JSON 解析失败: {raw[:150]}")
        except Exception as e:
            if attempt < max_retries:
                log.warning(f"  重试 {attempt}/{max_retries}: {e}")
                time.sleep(retry_delay)
            else:
                raise

def parse_json_response(raw):
    """解析 VLM 返回的 JSON（兼容 markdown 代码块）"""
    text = raw.strip()
    if text.startswith("```"):
        lines = [l for l in text.split("\n") if not l.strip().startswith("```")]
        text = "\n".join(lines).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end != -1:
        try:
            return json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            pass
    return None

# ─── 磁盘扫描（原 build_index.py，索引构建唯一实现） ───────────

def get_photo_info(image_path):
    """
    判断是否为有效照片，提取拍摄日期。
    放宽策略：只要 Pillow 能打开就收录，日期优先 EXIF，其次文件修改时间。
    """
    try:
        img = Image.open(image_path)
        img.verify()  # 确认不是损坏文件

        # 重新打开（verify 后需要重新打开才能读 EXIF）
        img = Image.open(image_path)

        shoot_date = None

        # 先尝试从 EXIF 获取日期
        try:
            exif = img.getexif()
            for tag_id, value in exif.items():
                tag_name = ExifTags.TAGS.get(tag_id, tag_id)
                if tag_name in ('DateTimeOriginal', 'DateTime') and isinstance(value, str):
                    if len(value) >= 10:
                        shoot_date = value[:10].replace(':', '-')
                        break
        except Exception:
            pass

        # EXIF 无日期则用文件修改时间
        if not shoot_date:
            timestamp = os.path.getmtime(image_path)
            shoot_date = time.strftime('%Y-%m-%d', time.localtime(timestamp))

        return True, shoot_date
    except Exception:
        return False, None


def disk_scan(photo_dir, extensions=None):
    """扫描目录，返回所有真实照片的 "日期|路径" 记录列表"""
    if extensions is None:
        extensions = set(CFG.get("photo_extensions", DEFAULT_CONFIG.get("photo_extensions", [])))
    if not extensions:
        extensions = {'.jpg', '.jpeg', '.png', '.webp', '.heic', '.bmp', '.tiff'}

    exclude_dirs = set(CFG.get("exclude_dirs", DEFAULT_CONFIG.get("exclude_dirs", [])))
    progress_interval = CFG.get("processing", {}).get("progress_interval", 2000)

    if not os.path.isdir(photo_dir):
        log.error(f"目录不存在: {photo_dir}")
        sys.exit(1)

    valid_records = []
    processed_count = 0

    log.info(f"开始扫描: {photo_dir}")

    root = photo_dir
    try:
        for root, dirs, files in os.walk(photo_dir):
            # 排除系统目录
            dirs[:] = [d for d in dirs if d not in exclude_dirs]

            for file in files:
                ext = os.path.splitext(file)[1].lower()
                if ext not in extensions:
                    continue

                processed_count += 1
                full_path = os.path.join(root, file)

                try:
                    is_real, p_date = get_photo_info(full_path)
                except Exception:
                    continue

                if is_real and p_date:
                    valid_records.append(f"{p_date}|{full_path.replace(os.sep, '/')}")

                if processed_count % progress_interval == 0:
                    log.info(f"已处理 {processed_count} 张，收录 {len(valid_records)} 张真实照片...")
    except PermissionError:
        log.warning(f"无权限访问目录: {root}，跳过")
    except OSError as e:
        log.warning(f"遍历目录出错: {e}，跳过")

    log.info(f"扫描完成: 共处理 {processed_count} 张，收录 {len(valid_records)} 张")
    return valid_records


# ─── 文件扫描 ─────────────────────────────────────────────────────
# 路径工具函数（_normalize_path/_convert_host_path/_to_relative）
# 已统一移至 config_module，此处直接导入使用

def scan_photos(index_file, db: ScoreDB):
    """扫描索引文件，发现新照片"""
    if not os.path.exists(index_file):
        log.error(f"索引文件不存在: {index_file}")
        return 0

    extensions = set(CFG.get("photo_extensions", [".jpg", ".jpeg", ".png"]))
    photo_dir = CFG.get("paths", {}).get("photo_dir", "/photos")
    new_count = 0
    skip_count = 0

    log.info(f"开始扫描索引: {index_file}")

    with open(index_file, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue

            parts = line.split("|")
            if len(parts) < 2:
                continue

            shoot_date = parts[0].strip()
            original_path = parts[1].strip()

            # 转换宿主机路径为容器内路径
            file_path = _convert_host_path(original_path)

            # 标准化路径格式（与 push.py 保持一致）
            file_path = _normalize_path(file_path)

            # 标准化路径（统一分隔符，解决跨平台兼容问题）
            file_path = os.path.normpath(file_path)

            # 相对路径拼接 photo_dir（索引可能是相对路径）
            if not os.path.isabs(file_path):
                file_path = os.path.normpath(os.path.join(photo_dir, file_path))

            # 记录路径转换日志（仅在路径发生变化时）
            if file_path != original_path:
                log.debug(f"路径转换: {original_path} -> {file_path}")

            if not os.path.exists(file_path):
                continue

            try:
                file_hash = db.file_hash(file_path)
                if not file_hash:
                    continue

                if db.exists(file_hash):
                    skip_count += 1
                    continue

                stat = os.stat(file_path)
                file_name = os.path.basename(file_path)

                # 解析日期
                year, month, day = None, None, None
                if shoot_date and len(shoot_date) >= 10:
                    try:
                        dt = datetime.strptime(shoot_date, "%Y-%m-%d")
                        year, month, day = dt.year, dt.month, dt.day
                    except ValueError:
                        pass

                # 去重：检查是否存在同名同大小的记录（跨平台迁移场景）
                db_path = _to_relative(file_path, photo_dir)
                dup = db.find_duplicate(file_name, stat.st_size)
                if dup:
                    # 合并：更新路径和哈希，保留已有评分
                    db.update_path(dup["file_hash"], file_hash, db_path)
                    log.debug(f"合并重复记录: {file_name}")
                else:
                    db.insert_pending(file_hash, db_path, file_name, stat.st_size,
                                    stat.st_mtime, shoot_date, year, month, day)
                new_count += 1

            except (OSError, PermissionError) as e:
                log.warning(f"无法访问 {file_path}: {e}")
    
    db.commit()
    log.info(f"扫描完成: 新增 {new_count}, 跳过 {skip_count}")
    return new_count

# ─── 主处理流程 ──────────────────────────────────────────────────
_interrupted = False

def signal_handler(sig, frame):
    """优雅中断处理"""
    global _interrupted
    _interrupted = True
    log.info("收到中断信号，处理完当前照片后退出...")

signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)
# Windows：WebUI「停止任务」通过新进程组发送 CTRL_BREAK（映射为 SIGBREAK），
# 实现与 Ctrl+C 相同的优雅中断（保存断点、处理完当前照片后退出）
if hasattr(signal, "SIGBREAK"):
    signal.signal(signal.SIGBREAK, signal_handler)

def process_pending(db: ScoreDB, limit=None):
    """处理待评分的照片"""
    global _interrupted
    
    pending = db.get_pending(limit=limit)
    total = len(pending)
    
    if total == 0:
        log.info("没有待处理的照片")
        return 0
    
    # 从 config_module 获取默认值
    default_ollama = DEFAULT_CONFIG.get("ollama", {})
    default_image_processing = DEFAULT_CONFIG.get("image_processing", {})
    
    log.info(f"开始处理 {total} 张照片")
    log.info(f"  CPU线程: {CFG.get('ollama', {}).get('num_thread', default_ollama.get('num_thread', 0))}  "
             f"图片缩放: {CFG.get('image_processing', {}).get('max_side', default_image_processing.get('max_side', 512))}px  "
             f"超时: {CFG.get('ollama', {}).get('timeout', default_ollama.get('timeout', 200))}s")
    
    success = 0
    errors = 0
    start_time = time.time()
    times = []
    
    for i, row in enumerate(pending):
        if _interrupted:
            log.info(f"中断退出，已处理 {i}/{total}")
            print(f"\n⏹️ 中断退出 已处理 {i}/{total}", flush=True)
            break
        
        path = row["file_path"]
        # DB 中存储的是相对于 photo_dir 的路径（跨平台统一格式），
        # 打开文件前必须拼回完整路径，否则按进程 CWD 解析会找不到文件
        if path and not os.path.isabs(path):
            path = os.path.normpath(os.path.join(
                CFG.get("paths", {}).get("photo_dir", ""), path))
        fhash = row["file_hash"]
        fname = row["file_name"]
        
        log.info(f"[{i+1}/{total}] {fname}")
        t0 = time.time()
        
        try:
            # 步骤1: 规则过滤（如果启用）
            if RULES_AVAILABLE and CFG.get("filter_rules", {}).get("enabled", True):
                rule_result = analyze_image_quality(path)
                db.update_rule_result(fhash, rule_result)
                
                if not rule_result.get("rule_pass", 0):
                    log.info(f"  ⏭️ 规则过滤未通过: {rule_result.get('reject_reasons', [])}")
                    # 仍然调用 VLM，但标记为规则未通过
            
            # 步骤2: VLM 评分
            vlm_result = call_vlm(path)
            elapsed = time.time() - t0
            times.append(elapsed)
            
            db.update_vlm_result(fhash, vlm_result)
            score = vlm_result.get("score", "?")
            desc = vlm_result.get("description", "")[:25]
            semantic = []
            if vlm_result.get("subject"):
                semantic.append(f"主体:{vlm_result['subject']}")
            if vlm_result.get("shot"):
                semantic.append(f"景别:{vlm_result['shot']}")
            if vlm_result.get("memory"):
                semantic.append(f"回忆:{vlm_result['memory']}")
            sem_str = f" | {' '.join(semantic)}" if semantic else ""
            log.info(f"  ✅ {score}/10 | {desc}{sem_str} | {elapsed:.1f}s")
            success += 1
            
        except Exception as e:
            elapsed = time.time() - t0
            times.append(elapsed)
            db.mark_vlm_error(fhash, str(e))
            log.error(f"  ❌ {e} | {elapsed:.1f}s")
            errors += 1
        
        # 批量提交
        default_processing = DEFAULT_CONFIG.get("processing", {})
        if (i + 1) % CFG.get("processing", {}).get("batch_save_interval", default_processing.get("batch_save_interval", 10)) == 0:
            # 提交失败不允许炸掉整个任务（WAL+逐张提交下极少发生）
            try:
                db.commit()
            except sqlite3.OperationalError as e:
                log.warning(f"  ⚠️ 批量提交失败（已逐张提交兜底）: {e}")
            if times and CFG.get("processing", {}).get("enable_progress_estimate", default_processing.get("enable_progress_estimate", True)):
                avg = sum(times) / len(times)
                remaining = (total - i - 1) * avg
                log.info(f"  📊 平均 {avg:.1f}s/张, 预计剩余 {remaining/60:.0f}分钟")
    
    db.commit()
    elapsed = time.time() - start_time
    avg_time = sum(times) / len(times) if times else 0
    
    log.info(f"\n{'='*50}")
    log.info(f"处理完成!")
    log.info(f"  成功: {success}  失败: {errors}")
    log.info(f"  总耗时: {elapsed/60:.1f} 分钟")
    log.info(f"  平均: {avg_time:.1f} 秒/张")
    log.info(f"{'='*50}")
    return success

# ─── 查询功能 ────────────────────────────────────────────────────
def show_stats(db: ScoreDB):
    """显示统计信息"""
    stats = db.get_stats()
    total = sum(stats.values())
    
    print(f"\n{'='*50}")
    print(f"  📊 照片评分统计")
    print(f"{'='*50}")
    print(f"  总计索引:   {total}")
    print(f"  已完成评分: {stats.get('done', 0)}")
    print(f"  待处理:     {stats.get('pending', 0)}")
    print(f"  规则通过:   {stats.get('rule_pass', 0)}")
    print(f"{'='*50}\n")

def show_top(db: ScoreDB, limit=20):
    """显示评分最高的照片"""
    rows = db.get_top_rated(limit)
    if not rows:
        print("暂无已完成的照片")
        return
    
    print(f"\n🏆 评分最高的 {len(rows)} 张:\n")
    for i, row in enumerate(rows, 1):
        tags = json.loads(row["vlm_tags"]) if row["vlm_tags"] else []
        tag_str = " ".join(f"#{t}" for t in tags[:5])
        print(f"  {i}. [{row['vlm_score']}/10] {row['file_name']}")
        print(f"     {row['vlm_desc']}")
        print(f"     {tag_str}  场景:{row['vlm_scene']}")
        print()

def search_by_scene(db: ScoreDB, scene):
    """按场景搜索"""
    rows = db.search_by_scene(scene)
    if not rows:
        print(f"没有找到「{scene}」的照片")
        return
    
    print(f"\n🔍 「{scene}」共 {len(rows)} 张:\n")
    for row in rows[:20]:
        print(f"  [{row['vlm_score']}/10] {row['file_name']} — {row['vlm_desc']}")

# ─── 导出功能（JSONL） ──────────────────────────────────────────
def export_done_photos(db: ScoreDB, output_path=None):
    """将已完成的评分结果导出为 JSONL 文件"""
    rows = db.conn.execute(
        "SELECT * FROM photo_scores WHERE vlm_done = 1 ORDER BY scored_at"
    ).fetchall()
    
    if not rows:
        log.info("没有可导出的结果")
        return 0
    
    if not output_path:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_path = SCRIPT_DIR / f"export_{timestamp}.jsonl"
    
    count = 0
    with open(output_path, "w", encoding="utf-8") as f:
        for row in rows:
            tags = json.loads(row["vlm_tags"]) if row["vlm_tags"] else []
            record = {
                "file_path": row["file_path"],
                "file_name": row["file_name"],
                "file_size": row["file_size"],
                "mtime": row["mtime"],
                "scored_at": row["scored_at"],
                "d": row["vlm_desc"],
                "t": tags,
                "s": row["vlm_scene"],
                "q": row["vlm_score"],
                "h": row["vlm_highlights"],
                "i": row["vlm_issues"],
                "subj": row["vlm_subject"] if "vlm_subject" in row.keys() else "",
                "shot": row["vlm_shot"] if "vlm_shot" in row.keys() else "",
                "mem": row["vlm_memory"] if "vlm_memory" in row.keys() else "",
            }
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
            count += 1
    
    file_size = os.path.getsize(output_path) / 1024
    log.info(f"✅ 已导出 {count} 条 → {output_path} ({file_size:.1f} KB)")
    return count


# ─── 导入功能（JSONL） ──────────────────────────────────────────
def import_results(jsonl_path, db: ScoreDB):
    """从 JSONL 文件导入评分结果到数据库"""
    if not os.path.exists(jsonl_path):
        log.error(f"文件不存在: {jsonl_path}")
        return 0
    
    imported = 0
    skipped = 0
    
    log.info(f"开始导入: {jsonl_path}")
    
    with open(jsonl_path, "r", encoding="utf-8") as f:
        for line_num, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                log.warning(f"第 {line_num} 行 JSON 解析失败，跳过")
                continue
            
            file_path = record.get("file_path", "")
            file_name = record.get("file_name", "")
            file_size = record.get("file_size", 0)
            mtime = record.get("mtime", 0)
            scored_at = record.get("scored_at", datetime.now().isoformat())
            
            # 计算哈希
            fhash = hashlib.md5(f"{file_path}:{file_size}:{mtime}".encode()).hexdigest()
            
            if db.exists(fhash):
                skipped += 1
                continue
            
            # 构建 VLM 结果
            vlm_result = {
                "score": record.get("q", 0),
                "description": record.get("d", ""),
                "tags": record.get("t", []),
                "scene": record.get("s", ""),
                "highlights": record.get("h", ""),
                "issues": record.get("i", ""),
                "subject": record.get("subj", ""),
                "shot": record.get("shot", ""),
                "memory": record.get("mem", ""),
            }
            
            # 插入记录
            db.insert_pending(fhash, file_path, file_name, file_size, mtime)
            db.update_vlm_result(fhash, vlm_result)
            imported += 1
            
            if imported % 1000 == 0:
                db.commit()
                log.info(f"  已导入 {imported} 条...")
    
    db.commit()
    log.info(f"导入完成: 新增 {imported}, 跳过 {skipped}")
    return imported

# ─── CLI 入口 ────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="照片 AI 评分系统 v2.0")
    sub = parser.add_subparsers(dest="command")
    
    # 扫描命令
    p_scan = sub.add_parser("scan", help="扫描索引文件，发现新照片")
    p_scan.add_argument("--index", help="索引文件路径")
    
    # 处理命令
    p_run = sub.add_parser("run", help="处理待评分照片")
    p_run.add_argument("--limit", type=int, help="限制处理数量")

    # 索引构建命令
    p_index = sub.add_parser("index", help="扫描照片目录，生成索引文件")
    p_index.add_argument("photo_dir", nargs="?", help="照片目录路径（默认使用配置文件中的路径）")
    p_index.add_argument("-o", "--output", help="输出索引文件路径（默认使用配置文件中的路径）")
    
    # 自动命令（扫描+处理）
    p_auto = sub.add_parser("auto", help="扫描+处理")
    p_auto.add_argument("--index", help="索引文件路径")
    p_auto.add_argument("--limit", type=int, help="限制处理数量")
    p_auto.add_argument("--build-index", action="store_true", help="先建立/更新索引，再评分")
    p_auto.add_argument("--push", action="store_true", help="评分完成后自动选片推送")
    push_target = p_auto.add_mutually_exclusive_group()
    push_target.add_argument("--device", default="", help="只推送到指定单台设备")
    push_target.add_argument("--all", action="store_true", help="推送到全部已配置设备（不指定 --device 时默认如此）")
    
    # 重试命令
    sub.add_parser("retry", help="重试失败的照片")

    # 重新评分命令（新增语义字段后，让老照片重新走一遍 VLM）
    p_rescore = sub.add_parser("rescore", help="重新评分（补齐/刷新主体·景别·回忆价值等语义字段）")
    p_rescore.add_argument("--all", action="store_true",
                           help="全库重新评分；默认只处理缺少语义字段的老照片")
    p_rescore.add_argument("--limit", type=int, help="限制本次处理数量")
    p_rescore.add_argument("--dry-run", action="store_true",
                           help="只统计会重评多少张，不实际执行")
    
    # 统计命令
    sub.add_parser("stats", help="查看统计")

    # 清理命令
    sub.add_parser("cleanup", help="清理孤立记录（文件不存在且未评分）")
    
    # 高分照片命令
    p_top = sub.add_parser("top", help="查看高分照片")
    p_top.add_argument("--limit", type=int, default=20)
    
    # 搜索命令
    p_search = sub.add_parser("search", help="按场景搜索")
    p_search.add_argument("scene", help="场景关键词")
    
    # 导出命令（JSONL）
    p_export = sub.add_parser("export", help="导出已完成的结果为 JSONL")
    p_export.add_argument("-o", "--output", help="输出文件路径")
    
    # 导入命令（JSONL）
    p_import = sub.add_parser("import", help="从 JSONL 文件导入结果")
    p_import.add_argument("file", help="JSONL 文件路径")
    
    args = parser.parse_args()
    
    if not args.command:
        parser.print_help()
        return
    
    # 初始化数据库
    db = ScoreDB()
    
    try:
        if args.command == "index":
            # 索引构建：无需数据库
            photo_dir = args.photo_dir or CFG.get("paths", {}).get("photo_dir", "")
            if not photo_dir:
                log.error("未指定照片目录，请通过命令行参数或配置文件指定")
                sys.exit(1)
            output_file = args.output or CFG.get("paths", {}).get("index_file", "")
            records = disk_scan(str(photo_dir))
            if output_file:
                out_dir = os.path.dirname(output_file)
                if out_dir:
                    os.makedirs(out_dir, exist_ok=True)
                with open(output_file, "w", encoding="utf-8") as f:
                    f.write("\n".join(records) + "\n")
                log.info(f"索引已写入: {output_file}（共 {len(records)} 条）")
            else:
                print("\n".join(records))
            # 同步清理评分库：已被删除照片的记录（含已评分）一并移除，
            # 保证「已评分照片」库与磁盘内容一致
            try:
                removed = db.cleanup_orphans(str(photo_dir))
                if removed > 0:
                    log.info(f"已同步移除 {removed} 条已删除照片的评分记录")
            except Exception as e:
                log.warning(f"同步清理评分库失败: {e}")
            return
        elif args.command == "scan":
            index_file = args.index or CFG.get("paths", {}).get("index_file")
            scan_photos(index_file, db)
        elif args.command == "run":
            process_pending(db, limit=args.limit)
        elif args.command == "auto":
            index_file = args.index or CFG.get("paths", {}).get("index_file")
            
            # 可选：先建立/更新索引（扫描磁盘，生成索引文件）
            if args.build_index:
                photo_dir = CFG.get("paths", {}).get("photo_dir", "")
                log.info(f"先建立索引: {photo_dir}")
                try:
                    records = disk_scan(str(photo_dir))
                except Exception as e:
                    log.error(f"建立索引失败: {e}")
                    records = []
                if records and index_file:
                    os.makedirs(os.path.dirname(index_file), exist_ok=True)
                    with open(index_file, "w", encoding="utf-8") as f:
                        f.write("\n".join(records) + "\n")
                    log.info(f"索引完成: {len(records)} 张")
                elif not records:
                    log.warning("索引完成: 0 张 (目录中无有效图片)")
            
            scan_photos(index_file, db)
            # 自动清理孤立记录（文件不存在的记录，含已评分）
            photo_dir = CFG.get("paths", {}).get("photo_dir", "/photos")
            removed = db.cleanup_orphans(photo_dir)
            if removed > 0:
                log.info(f"已清理 {removed} 条孤立记录")
            process_pending(db, limit=args.limit)

            # 评分完成后自动选片推送
            if args.push:
                log.info("=" * 50)
                log.info("评分完成，开始选片推送...")
                push_cmd = [sys.executable, "push.py", "push"]
                if args.all:
                    push_cmd.append("--all")
                elif args.device:
                    push_cmd.extend(["--device", args.device])
                result = subprocess.run(push_cmd, capture_output=False)
                if result.returncode != 0:
                    log.error("推送失败")
                else:
                    log.info("推送完成")
        elif args.command == "retry":
            # 重置失败记录
            db.conn.execute("UPDATE photo_scores SET vlm_error = NULL WHERE vlm_error IS NOT NULL")
            db.commit()
            log.info("已重置失败记录")
            process_pending(db)
        elif args.command == "rescore":
            # 重新评分：默认只补评缺少语义字段（subject/shot/memory）的老照片，
            # --all 则全库重来（VLM 输出和规则过滤都会刷新）
            if args.all:
                log.info("模式: 全库重新评分（已评分的照片会全部重新走一遍规则过滤 + VLM）")
                db.conn.execute("UPDATE photo_scores SET vlm_done = 0, vlm_error = NULL")
            else:
                log.info("模式: 只补评缺少语义字段的照片（保留原评分，仅刷新语义判定）")
                db.conn.execute(
                    """UPDATE photo_scores SET vlm_done = 0, vlm_error = NULL
                       WHERE vlm_done = 1
                         AND (vlm_subject IS NULL OR vlm_subject = ''
                              OR vlm_shot IS NULL OR vlm_shot = ''
                              OR vlm_memory IS NULL OR vlm_memory = '')""")
            db.commit()
            pending_count = len(db.get_pending())
            log.info(f"待重新评分: {pending_count} 张")
            if args.dry_run:
                log.info("--dry-run：仅统计，不执行")
                show_stats(db)
            else:
                if pending_count == 0:
                    log.info("没有需要重新评分的照片")
                else:
                    process_pending(db, limit=args.limit)
                    show_stats(db)
        elif args.command == "cleanup":
            photo_dir = CFG.get("paths", {}).get("photo_dir", "/photos")
            removed = db.cleanup_orphans(photo_dir)
            log.info(f"清理完成，移除 {removed} 条孤立记录")
            show_stats(db)
        elif args.command == "stats":
            show_stats(db)
        elif args.command == "top":
            show_top(db, args.limit)
        elif args.command == "search":
            search_by_scene(db, args.scene)
        elif args.command == "export":
            export_done_photos(db, args.output)
        elif args.command == "import":
            import_results(args.file, db)
    finally:
        db.close()

if __name__ == "__main__":
    main()
