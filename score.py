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
import uuid
import requests
from pathlib import Path
from datetime import datetime
from PIL import Image, ExifTags

from orientation import exif_transpose
from smart_crop import parse_subject_pos

# ─── Windows UTF-8 强制输出 ───────────────────────────────────────
if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

# ─── 配置加载 ────────────────────────────────────────────────────
from config_module import load_config, SCRIPT_DIR, CONFIG_FILE, get_db_schema_ddl, DEFAULT_CONFIG, \
    ensure_photo_scores_columns, \
    normalize_path as _normalize_path, convert_host_path as _convert_host_path, to_relative as _to_relative, \
    normalize_scene, normalize_classification, get_image_extensions, is_supported_image_file, \
    is_video_file, DEFAULT_VIDEO_EXTENSIONS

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
                shoot_date, year, month, day, vlm_done, prescan_done,
                pipeline_status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 'pending')""",
            (file_hash, file_path, file_name, file_size, mtime,
             shoot_date, year, month, day)
        )

    def cleanup_video_records(self):
        """删除评分库中任何视频文件记录（历史遗留/配置错误），返回删除数量"""
        video_exts = _all_video_extensions()
        try:
            rows = self.conn.execute(
                "SELECT file_hash, file_name, file_path FROM photo_scores").fetchall()
            victims = []
            for row in rows:
                ext = os.path.splitext(row["file_name"] or row["file_path"] or "")[1].lower()
                if ext in video_exts:
                    victims.append(row["file_hash"])
            if victims:
                self.conn.executemany(
                    "DELETE FROM photo_scores WHERE file_hash = ?", [(h,) for h in victims])
                self.conn.commit()
                log.info(f"清理了 {len(victims)} 条视频文件记录（视频已忽略）")
            return len(victims)
        except Exception:
            return 0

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
    
    def update_rule_result(self, file_hash, rule_result, pipeline_status=None):
        """更新规则过滤结果（阶段一预检，幂等）"""
        status = pipeline_status or (
            "prescan_passed" if rule_result.get("rule_pass") else "rule_failed")
        self.conn.execute(
            """UPDATE photo_scores SET 
                rule_pass = ?, rule_blur = ?, rule_bright = ?, 
                rule_ratio = ?, rule_size = ?, rule_color_var = ?, rule_reasons = ?,
                prescan_done = 1, prescan_category = ?, pipeline_status = ?
               WHERE file_hash = ?""",
            (
                rule_result.get("rule_pass", 0),
                rule_result.get("blur_score"),
                rule_result.get("brightness"),
                rule_result.get("aspect_ratio"),
                rule_result.get("file_size_kb"),
                rule_result.get("color_variance"),
                json.dumps(rule_result.get("reject_reasons", []), ensure_ascii=False),
                rule_result.get("filter_category", "photo"),
                status,
                file_hash
            )
        )
        self.conn.commit()

    def clear_classification_fields(self):
        return (
            "vlm_class = NULL, vlm_class_reason = NULL, vlm_final_class = NULL, "
            "vlm_class_model = NULL, vlm_class_at = NULL"
        )

    def clear_deep_fields(self):
        return (
            "vlm_done = 0, vlm_score = NULL, vlm_desc = NULL, vlm_tags = NULL, "
            "vlm_scene = NULL, vlm_highlights = NULL, vlm_issues = NULL, "
            "vlm_subject = NULL, vlm_shot = NULL, vlm_memory = NULL, "
            "vlm_emotion = NULL, vlm_content = NULL, vlm_composition = NULL, "
            "vlm_lighting = NULL, vlm_model = NULL, vlm_severe = 0, "
            "vlm_subject_pos = NULL, scored_at = NULL"
        )

    def mark_prescan_failed(self, file_hash, rule_result):
        """预检未通过：终止流水线，清除可能残留的旧评分/分类（重评覆盖旧结果）"""
        self.update_rule_result(file_hash, rule_result, pipeline_status="rule_failed")
        self.conn.execute(
            f"""UPDATE photo_scores SET {self.clear_deep_fields()},
                {self.clear_classification_fields()}, vlm_error = NULL
                WHERE file_hash = ?""",
            (file_hash,)
        )
        self.conn.commit()

    def update_classification(self, file_hash, classification, reason, model, at=None):
        """保存轻量 AI 分类结果；other 终止并清除旧深评结果"""
        at = at or datetime.now().isoformat()
        cls = normalize_classification(classification)
        final_cls = cls if cls in ("landscape", "portrait", "other") else None
        status = "classified_other" if cls == "other" else f"classified_{cls}"
        if cls == "other":
            self.conn.execute(
                f"""UPDATE photo_scores SET
                    {self.clear_deep_fields()},
                    vlm_class = ?, vlm_class_reason = ?, vlm_final_class = ?,
                    vlm_class_model = ?, vlm_class_at = ?,
                    pipeline_status = ?, vlm_error = NULL
                    WHERE file_hash = ?""",
                (cls, reason or "", final_cls, model or "", at, status, file_hash)
            )
        else:
            self.conn.execute(
                """UPDATE photo_scores SET
                    vlm_class = ?, vlm_class_reason = ?, vlm_final_class = ?,
                    vlm_class_model = ?, vlm_class_at = ?,
                    pipeline_status = ?, vlm_error = NULL
                   WHERE file_hash = ?""",
                (cls, reason or "", final_cls, model or "", at, status, file_hash)
            )
        self.conn.commit()

    def update_deep_result(self, file_hash, vlm_result, model=None):
        """保存深度评分结果（含四维分、英文场景、最终分类与模型/时间）"""
        now = datetime.now().isoformat()
        scene = normalize_scene(vlm_result.get("scene", ""), default="other")
        final_cls = vlm_result.get("final_classification") or vlm_result.get("classification")
        if final_cls:
            final_cls = normalize_classification(final_cls)
        subject_pos = vlm_result.get("subject_pos")
        if subject_pos is None:
            subject_pos = vlm_result.get("vlm_subject_pos")
        subject_pos = parse_subject_pos(subject_pos)
        subject_pos_json = (json.dumps(subject_pos, ensure_ascii=False)
                            if subject_pos else None)
        self.conn.execute(
            """UPDATE photo_scores SET
                vlm_done = 1, vlm_score = ?, vlm_desc = ?, vlm_tags = ?,
                vlm_scene = ?, vlm_highlights = ?, vlm_issues = ?,
                vlm_subject = ?, vlm_shot = ?, vlm_memory = ?,
                vlm_emotion = ?, vlm_content = ?, vlm_composition = ?,
                vlm_lighting = ?, vlm_final_class = ?, vlm_model = ?,
                vlm_severe = ?, vlm_subject_pos = ?,
                pipeline_status = 'deep_done', vlm_error = NULL,
                vlm_raw = ?, scored_at = ?
               WHERE file_hash = ?""",
            (
                vlm_result.get("score"),
                vlm_result.get("description", ""),
                json.dumps(vlm_result.get("tags", []), ensure_ascii=False),
                scene,
                vlm_result.get("highlights", ""),
                vlm_result.get("issues", ""),
                vlm_result.get("subject", ""),
                vlm_result.get("shot", ""),
                vlm_result.get("memory", ""),
                vlm_result.get("emotion"),
                vlm_result.get("content"),
                vlm_result.get("composition"),
                vlm_result.get("lighting"),
                final_cls,
                model or "",
                1 if vlm_result.get("severe_issue") else 0,
                subject_pos_json,
                json.dumps(vlm_result, ensure_ascii=False),
                now,
                file_hash
            )
        )
        # 立即提交：单张评分耗时数十秒，逐条提交开销可忽略，
        # 且能让 WebUI 的已评分页与统计实时可见
        self.conn.commit()
    
    def update_vlm_result(self, file_hash, vlm_result, model=None):
        """兼容旧调用：规范化后按深度评分结果保存"""
        normalized = normalize_deep_result(vlm_result, prior_class=vlm_result.get("final_classification"))
        self.update_deep_result(file_hash, normalized, model=model)

    def mark_vlm_error(self, file_hash, error_msg, is_rescan=False):
        """标记处理失败；重评失败时保留已有旧结果可用，等待下次重试"""
        if is_rescan:
            self.conn.execute(
                "UPDATE photo_scores SET vlm_error = ?, pipeline_status = 'failed' WHERE file_hash = ?",
                (error_msg, file_hash)
            )
        else:
            self.conn.execute(
                "UPDATE photo_scores SET vlm_error = ?, pipeline_status = 'failed' WHERE file_hash = ?",
                (error_msg, file_hash)
            )
        self.conn.commit()
    
    def get_pending(self, limit=None):
        """获取待处理的记录（按入库顺序，保证断点续评顺序稳定）"""
        sql = (
            "SELECT * FROM photo_scores WHERE vlm_done = 0 "
            "AND (vlm_error IS NULL OR vlm_error = '') "
            "AND COALESCE(pipeline_status, '') NOT IN ('rule_failed', 'classified_other') "
            "ORDER BY rowid"
        )
        if limit:
            sql += " LIMIT ?"
            return self.conn.execute(sql, (int(limit),)).fetchall()
        return self.conn.execute(sql).fetchall()

    def get_all_rows(self):
        """获取全库记录（全库重评用）"""
        return self.conn.execute("SELECT * FROM photo_scores ORDER BY rowid").fetchall()

    def get_rescan_targets(self, run_id):
        """获取当前重评 run 尚未处理的行（中断恢复时跳过已完成项）"""
        return self.conn.execute(
            "SELECT * FROM photo_scores WHERE rescan_run_id IS NULL OR rescan_run_id != ? ORDER BY rowid",
            (run_id,)
        ).fetchall()

    def count_run_counters(self, run_id):
        """从数据库回算某次重评 run 已标记记录的阶段计数（重试成功后修正失败计数）"""
        counters = _new_counters()
        try:
            row = self.conn.execute(
                """SELECT
                    SUM(CASE WHEN prescan_done = 1 AND rule_pass = 1 THEN 1 ELSE 0 END),
                    SUM(CASE WHEN pipeline_status = 'rule_failed'
                              OR (prescan_done = 1 AND COALESCE(rule_pass, 0) = 0) THEN 1 ELSE 0 END),
                    SUM(CASE WHEN vlm_class = 'landscape' THEN 1 ELSE 0 END),
                    SUM(CASE WHEN vlm_class = 'portrait' THEN 1 ELSE 0 END),
                    SUM(CASE WHEN vlm_class = 'other' THEN 1 ELSE 0 END),
                    SUM(CASE WHEN vlm_class = 'uncertain' THEN 1 ELSE 0 END),
                    SUM(CASE WHEN vlm_done = 1 THEN 1 ELSE 0 END)
                   FROM photo_scores WHERE rescan_run_id = ?""",
                (run_id,)
            ).fetchone()
            if row:
                keys = ["prescan_pass", "prescan_excluded", "class_landscape",
                        "class_portrait", "class_other", "class_uncertain", "deep_done"]
                for k, v in zip(keys, row):
                    counters[k] = int(v or 0)
        except Exception:
            pass
        return counters

    def mark_rescan_done(self, file_hash, run_id):
        self.conn.execute(
            "UPDATE photo_scores SET rescan_run_id = ?, rescan_at = ? WHERE file_hash = ?",
            (run_id, datetime.now().isoformat(), file_hash)
        )
        self.conn.commit()

    def reset_rescan_marks(self):
        self.conn.execute("UPDATE photo_scores SET rescan_run_id = NULL, rescan_at = NULL")
        self.conn.commit()

    def get_rescan_state(self):
        try:
            row = self.conn.execute("SELECT * FROM rescan_state WHERE id = 1").fetchone()
            return dict(row) if row else None
        except Exception:
            return None

    def save_rescan_state(self, run_id, model, status, total=0, processed=0,
                          failed=0, counters=None, started_at=None):
        now = datetime.now().isoformat()
        existing = self.get_rescan_state() or {}
        self.conn.execute(
            """INSERT INTO rescan_state
               (id, run_id, model, status, started_at, updated_at, total, processed, failed, counters)
               VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET
                 run_id=excluded.run_id, model=excluded.model, status=excluded.status,
                 started_at=excluded.started_at, updated_at=excluded.updated_at,
                 total=excluded.total, processed=excluded.processed, failed=excluded.failed,
                 counters=excluded.counters""",
            (run_id, model or "", status, started_at or existing.get("started_at") or now,
             now, int(total or 0), int(processed or 0), int(failed or 0),
             json.dumps(counters or {}, ensure_ascii=False))
        )
        self.conn.commit()
    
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

    def get_stage_stats(self):
        """三阶段流水线统计（预检/分类/深评/失败）"""
        s = {
            "total": 0,
            "prescan_done": 0,
            "prescan_pass": 0,
            "prescan_excluded": 0,
            "class_landscape": 0,
            "class_portrait": 0,
            "class_other": 0,
            "class_uncertain": 0,
            "deep_done": 0,
            "deep_failed": 0,
            "deep_pending": 0,
        }
        try:
            row = self.conn.execute(
                """SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN prescan_done = 1 THEN 1 ELSE 0 END) AS prescan_done,
                    SUM(CASE WHEN prescan_done = 1 AND rule_pass = 1 THEN 1 ELSE 0 END) AS prescan_pass,
                    SUM(CASE WHEN pipeline_status = 'rule_failed'
                              OR (prescan_done = 1 AND COALESCE(rule_pass, 0) = 0) THEN 1 ELSE 0 END) AS prescan_excluded,
                    SUM(CASE WHEN vlm_class = 'landscape' THEN 1 ELSE 0 END) AS class_landscape,
                    SUM(CASE WHEN vlm_class = 'portrait' THEN 1 ELSE 0 END) AS class_portrait,
                    SUM(CASE WHEN vlm_class = 'other' THEN 1 ELSE 0 END) AS class_other,
                    SUM(CASE WHEN vlm_class = 'uncertain' THEN 1 ELSE 0 END) AS class_uncertain,
                    SUM(CASE WHEN vlm_done = 1 THEN 1 ELSE 0 END) AS deep_done,
                    SUM(CASE WHEN vlm_error IS NOT NULL AND vlm_error != '' THEN 1 ELSE 0 END) AS deep_failed,
                    SUM(CASE WHEN vlm_done = 0
                              AND (vlm_error IS NULL OR vlm_error = '')
                              AND COALESCE(pipeline_status, '') NOT IN ('rule_failed', 'classified_other')
                             THEN 1 ELSE 0 END) AS deep_pending
                   FROM photo_scores"""
            ).fetchone()
            if row:
                for key in s:
                    s[key] = int(row[key] or 0)
        except Exception:
            pass
        return s
    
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

def preprocess_image(img_path, max_side=None, quality=None):
    """图片预处理（EXIF 方向修正 + 缩放 + 压缩，CPU 推理优化关键）"""
    ip_cfg = CFG.get("image_processing", {})
    if max_side is None:
        max_side = ip_cfg.get("max_side", 512)
    if quality is None:
        quality = ip_cfg.get("jpeg_quality", 80)
    auto_rotate = ip_cfg.get("exif_auto_rotate", True)

    try:
        img = Image.open(img_path)
        # JPEG 在解码阶段直接降采样，高像素照片不再全量解码
        if img.format == "JPEG":
            img.draft("RGB", (max_side * 2, max_side * 2))
        # 非 JPEG 超大图：向上抛出，由主循环标记为失败并继续
        if img.width * img.height > _MAX_DECODE_PIXELS:
            raise ValueError(f"图片尺寸过大({img.width}x{img.height})，跳过 VLM 评分")

        # 先按 EXIF Orientation 摆正，再缩放编码；保证竖拍照片正确送入模型
        try:
            img, _orientation, _rotated = exif_transpose(
                img, enabled=auto_rotate, logger=log, label=os.path.basename(img_path))
        except Exception as e:
            log.warning(f"EXIF 方向处理失败 {img_path}: {e}")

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

def encode_image(img_path, max_side=None):
    """将图片编码为 base64"""
    img_bytes = preprocess_image(img_path, max_side=max_side)
    return base64.b64encode(img_bytes).decode()

# ─── VLM 推理 ────────────────────────────────────────────────────
CLASSIFY_PROMPT = """只做照片粗分类，不要评分。严格只输出一行 JSON，不要解释：
{"classification":"landscape|portrait|other|uncertain","reason":"不超过12字的理由"}
判定口径：
- 人物 + 风景按主体与画面比例判断：人物是点缀/环境为主 -> landscape；人物占主要画面 -> portrait
- 宠物 + 人物 -> portrait；只有宠物 -> other
- 风景/自然/城市远景 -> landscape；清晰人像/人物生活照 -> portrait
- 美食/建筑特写/文档/截图/物品/杂乱无意义画面 -> other
- 实在无法判断 -> uncertain"""

DEEP_PROMPT = """请严格分析这张照片，按四个维度分别打分并输出 JSON（不要其他文字）：
{
  "emotion": 0~10（情绪价值：0-3无感，4-6有生活气息，7-8有情绪感染力/回忆感，9-10强烈情感共鸣）,
  "content": 0~10（内容：0-3信息少或无意义，4-6普通日常，7-8主题明确有故事，9-10内容独特丰富）,
  "composition": 0~10（构图：0-3杂乱失衡，4-6基本合格，7-8主体突出层次好，9-10构图出色）,
  "lighting": 0~10（光影：0-3昏暗/过曝/光线差，4-6平淡可用，7-8光线柔和有层次，9-10光影出色氛围强）,
  "description": "15字内简洁描述照片内容",
  "tags": ["3-5个相关标签"],
  "scene": "只能是 landscape/portrait/food/pet/architecture/night/document/other 之一",
  "classification": "最终分类，只能是 landscape/portrait/other 之一",
  "highlights": "照片亮点（20字内）",
  "issues": "不足或问题（若无则填「无」；模糊/过曝/遮挡/无主体等严重问题请明确写出）",
  "subject": "画面主体类型，只能是：人物/宠物/风景/建筑/物品/美食/文档/屏幕/其他",
  "shot": "景别，只能是：全景/中景/特写",
  "memory": "日常回忆价值，只能是：高/中/低（截图、文档、无意义局部特写、空场景算低）",
  "subject_pos": {"x": 0.0~1.0（主体中心横向位置，0=最左，0.5=居中，1=最右）, "y": 0.0~1.0（主体中心纵向位置，0=最上，0.5=居中，1=最下）}
}
要求严格评分，普通照片4~6分，好照片7~8分，精品9~10分，不要全给高分。"""


def _ollama_settings():
    """返回当前 Ollama 通用配置与地址/模型信息"""
    default_ollama = DEFAULT_CONFIG.get("ollama", {})
    ollama_cfg = CFG.get("ollama", {})
    base_url = ollama_cfg.get("base_url", default_ollama.get("base_url", "http://localhost:11434"))
    api_endpoint = ollama_cfg.get("api_endpoint", default_ollama.get("api_endpoint", "/api/generate"))
    if api_endpoint.startswith("http://") or api_endpoint.startswith("https://"):
        url = api_endpoint
    elif api_endpoint.startswith("/"):
        url = base_url + api_endpoint
    else:
        url = base_url + "/" + api_endpoint
    model = ollama_cfg.get("model", default_ollama.get("model", DEFAULT_VISION_MODEL))
    timeout = ollama_cfg.get("timeout", default_ollama.get("timeout", 200))
    return ollama_cfg, default_ollama, url, model, timeout


def _call_ollama_json(img_path, prompt, temperature, num_predict, disable_think,
                      max_side=None, retries=None, purpose="vlm"):
    """调用 Ollama 返回解析后的 JSON（分类与深评共用同一模型）"""
    if is_video_file(img_path):
        raise ValueError(f"视频文件已忽略: {img_path}")
    processing_cfg = CFG.get("processing", {})
    default_processing = DEFAULT_CONFIG.get("processing", {})
    max_retries = retries or processing_cfg.get("max_retries", default_processing.get("max_retries", 2))
    retry_delay = processing_cfg.get("retry_delay", default_processing.get("retry_delay", 3))

    ollama_cfg, default_ollama, url, model, timeout = _ollama_settings()
    img_b64 = encode_image(img_path, max_side=max_side)
    use_ollama_gen = "/api/generate" in url
    options = {
        "temperature": temperature,
        "num_predict": int(num_predict),
        "num_ctx": ollama_cfg.get("num_ctx", default_ollama.get("num_ctx", 4096)),
        "num_thread": ollama_cfg.get("num_thread", default_ollama.get("num_thread", 0)),
        "repeat_penalty": ollama_cfg.get("repeat_penalty", default_ollama.get("repeat_penalty", 1.1)),
    }

    for attempt in range(1, max_retries + 1):
        try:
            if use_ollama_gen:
                payload = {
                    "model": model,
                    "prompt": prompt,
                    "images": [img_b64],
                    "stream": False,
                    "options": options,
                }
                if disable_think:
                    payload["think"] = False
            else:
                payload = {
                    "model": model,
                    "messages": [{
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"}},
                        ],
                    }],
                    "stream": False,
                    "options": options,
                }
                if disable_think:
                    payload.setdefault("chat_template_kwargs", {})["enable_thinking"] = False

            resp = requests.post(url, json=payload, timeout=timeout, verify=True)
            # 兼容性兜底：老版本 Ollama 不认识 think 字段时自动去掉重试
            if resp.status_code >= 400 and disable_think and "think" in resp.text:
                payload.pop("think", None)
                if "chat_template_kwargs" in payload:
                    payload.pop("chat_template_kwargs", None)
                resp = requests.post(url, json=payload, timeout=timeout, verify=True)

            resp.raise_for_status()
            d = resp.json()
            raw = d.get("response", "") if use_ollama_gen else d.get("message", {}).get("content", "")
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


def call_classify_vlm(img_path, retries=None):
    """阶段二：轻量 AI 分类（同模型、更小图片、低 num_predict、temperature=0）"""
    default_cls = DEFAULT_CONFIG.get("classification", {})
    cls_cfg = CFG.get("classification", {})
    max_side = cls_cfg.get("max_side", default_cls.get("max_side", 320))
    temperature = cls_cfg.get("temperature", default_cls.get("temperature", 0))
    num_predict = cls_cfg.get("num_predict", default_cls.get("num_predict", 96))
    disable_think = cls_cfg.get("disable_think", default_cls.get("disable_think", True))

    result = _call_ollama_json(
        img_path, CLASSIFY_PROMPT, temperature=temperature, num_predict=num_predict,
        disable_think=disable_think, max_side=max_side, retries=retries, purpose="classification")
    cls = normalize_classification(
        result.get("classification") or result.get("class") or result.get("result"), default="uncertain")
    reason = str(result.get("reason") or "").strip()[:60]
    return {"classification": cls, "reason": reason}


def call_vlm(img_path, retries=None):
    """阶段三：深度评分 VLM（输出四维分与结构化描述）"""
    default_ollama = DEFAULT_CONFIG.get("ollama", {})
    ollama_cfg = CFG.get("ollama", {})
    temperature = ollama_cfg.get("temperature", default_ollama.get("temperature", 0.15))
    num_predict = ollama_cfg.get("num_predict", default_ollama.get("num_predict", 320))
    disable_think = ollama_cfg.get("disable_think", default_ollama.get("disable_think", True))
    max_side = CFG.get("image_processing", {}).get("max_side", 512)
    return _call_ollama_json(
        img_path, DEEP_PROMPT, temperature=temperature, num_predict=num_predict,
        disable_think=disable_think, max_side=max_side, retries=retries, purpose="deep")


def _clamp_score(value):
    try:
        val = float(value)
    except (TypeError, ValueError):
        return 0.0
    if val != val:  # NaN
        return 0.0
    return max(0.0, min(10.0, val))


def _dimension_weights():
    default_scoring = DEFAULT_CONFIG.get("scoring", {})
    scoring_cfg = CFG.get("scoring", {})
    defaults = default_scoring.get("dimension_weights", {
        "emotion": 0.35, "content": 0.30, "composition": 0.20, "lighting": 0.15})
    weights = scoring_cfg.get("dimension_weights")
    if not isinstance(weights, dict):
        weights = {}
    out = {}
    for key in ("emotion", "content", "composition", "lighting"):
        try:
            out[key] = max(0.0, float(weights.get(key, defaults.get(key, 0.0))))
        except (TypeError, ValueError):
            out[key] = float(defaults.get(key, 0.0))
    if sum(out.values()) <= 0:
        out = {"emotion": 0.35, "content": 0.30, "composition": 0.20, "lighting": 0.15}
    return out


def detect_severe_issue(issues_text):
    """根据 issues 判断是否存在严重问题（模糊/过曝/遮挡/无主体等）"""
    text = str(issues_text or "").strip()
    if not text or text in ("无", "没有", "none", "None", "无。", "正常"):
        return False
    scoring_cfg = CFG.get("scoring", {})
    default_scoring = DEFAULT_CONFIG.get("scoring", {})
    keywords = scoring_cfg.get("severe_issue_keywords", default_scoring.get("severe_issue_keywords", []))
    low = text.lower()
    for kw in keywords or []:
        kw_s = str(kw).strip().lower()
        if kw_s and kw_s in low:
            return True
    return False


def normalize_deep_result(raw_result, prior_class=None):
    """把模型深度评分结果整理成持久化结构：程序计算加权总分并归一化场景/分类"""
    result = dict(raw_result or {})
    dims = {}
    for key in ("emotion", "content", "composition", "lighting"):
        dims[key] = _clamp_score(result.get(key, 0))
        result[key] = dims[key]

    weights = _dimension_weights()
    total_w = sum(weights.values()) or 1.0
    weighted = sum(dims[k] * weights[k] for k in dims) / total_w
    severe = detect_severe_issue(result.get("issues", ""))
    if severe:
        scoring_cfg = CFG.get("scoring", {})
        default_scoring = DEFAULT_CONFIG.get("scoring", {})
        try:
            penalty = float(scoring_cfg.get("severe_issue_penalty",
                                            default_scoring.get("severe_issue_penalty", 1.5)))
        except (TypeError, ValueError):
            penalty = 1.5
        weighted = max(0.0, weighted - max(0.0, penalty))
    result["weighted_score_before_penalty"] = round(
        sum(dims[k] * weights[k] for k in dims) / total_w, 3)
    result["score"] = round(max(0.0, min(10.0, weighted)), 2)
    result["emotion"] = round(dims["emotion"], 2)
    result["content"] = round(dims["content"], 2)
    result["composition"] = round(dims["composition"], 2)
    result["lighting"] = round(dims["lighting"], 2)
    result["severe_issue"] = severe

    scene_raw = result.get("scene", "")
    result["scene"] = normalize_scene(scene_raw, default="other")

    deep_cls_raw = result.get("classification") or result.get("final_classification")
    deep_cls = None
    if deep_cls_raw:
        deep_cls = normalize_classification(deep_cls_raw, default="uncertain")
    prior = normalize_classification(prior_class, default="uncertain") if prior_class else None
    if deep_cls in ("landscape", "portrait"):
        final_cls = deep_cls
    elif deep_cls == "other":
        # 深评明确判为其他时以深评最终分类为准（不进入候选池）
        final_cls = "other"
    elif prior in ("landscape", "portrait"):
        final_cls = prior
    else:
        final_cls = deep_cls or ("other" if deep_cls is None and prior == "other" else "uncertain")
    result["final_classification"] = final_cls
    # v1.5.9：解析 VLM 主体位置（归一化 x/y）；失败/缺失时忽略，不影响评分与分类
    subject_pos = parse_subject_pos(
        result.get("subject_pos")
        if result.get("subject_pos") is not None
        else result.get("vlm_subject_pos"))
    result["subject_pos"] = subject_pos
    result["vlm_subject_pos"] = subject_pos
    return result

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

def _allowed_image_extensions():
    """配置的图片扩展名，强制剔除一切视频扩展名"""
    raw = CFG.get("photo_extensions", DEFAULT_CONFIG.get("photo_extensions", []))
    video = {str(e).lower() if str(e).startswith(".") else "." + str(e).lower()
             for e in list(DEFAULT_VIDEO_EXTENSIONS) + list(CFG.get("video_extensions") or []) if e}
    exts = set()
    for e in raw or []:
        if not e:
            continue
        s = str(e).lower()
        if not s.startswith("."):
            s = "." + s
        if s not in video:
            exts.add(s)
    if not exts:
        exts = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".bmp", ".tiff"}
    return exts


def _all_video_extensions():
    return {str(e).lower() if str(e).startswith(".") else "." + str(e).lower()
            for e in list(DEFAULT_VIDEO_EXTENSIONS) + list(CFG.get("video_extensions") or []) if e}


def get_photo_info(image_path):
    """
    判断是否为有效照片，提取拍摄日期。
    放宽策略：只要 Pillow 能打开就收录，日期优先 EXIF，其次文件修改时间。
    视频文件直接返回 False，绝不交给 Pillow 打开。
    """
    if is_video_file(image_path):
        return False, None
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
    """扫描目录，返回所有真实照片的 "日期|路径" 记录列表（视频一律忽略）"""
    video_exts = _all_video_extensions()
    if extensions is None:
        extensions = _allowed_image_extensions()
    else:
        extensions = {str(e).lower() if str(e).startswith(".") else "." + str(e).lower()
                      for e in extensions if e}
    extensions = {e for e in extensions if e not in video_exts}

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
                if not ext or ext not in extensions or ext in video_exts:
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

    extensions = _allowed_image_extensions()
    video_exts = _all_video_extensions()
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

            ext = os.path.splitext(file_path)[1].lower()
            if ext in video_exts or ext not in extensions:
                # 视频/非图片文件：完全忽略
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

def _resolve_row_path(row_or_path):
    """把数据库中的相对路径解析成可打开的完整路径"""
    if isinstance(row_or_path, str):
        path = row_or_path
    else:
        path = row_or_path["file_path"]
    if path and not os.path.isabs(path):
        path = os.path.normpath(os.path.join(
            CFG.get("paths", {}).get("photo_dir", ""), path))
    return path


def _new_counters():
    return {
        "prescan_pass": 0, "prescan_excluded": 0,
        "class_landscape": 0, "class_portrait": 0,
        "class_other": 0, "class_uncertain": 0,
        "deep_done": 0, "deep_failed": 0,
    }


def _log_stage_progress(counters, done=None, total=None):
    parts = [
        f"预检 通过{counters.get('prescan_pass', 0)}/排除{counters.get('prescan_excluded', 0)}",
        (f"分类 景{counters.get('class_landscape', 0)}"
         f"/人{counters.get('class_portrait', 0)}"
         f"/其他{counters.get('class_other', 0)}"
         f"/不确定{counters.get('class_uncertain', 0)}"),
        f"深评 完成{counters.get('deep_done', 0)}/失败{counters.get('deep_failed', 0)}",
    ]
    line = "  📈 " + " | ".join(parts)
    if total is not None:
        if done is not None:
            line += f" | 进度 {done}/{total}"
        else:
            line += f" | 总计 {total}"
    log.info(line)


def _update_counters(counters, outcome):
    status = outcome.get("status")
    if status == "excluded":
        counters["prescan_excluded"] = counters.get("prescan_excluded", 0) + 1
    elif status == "terminated_other":
        counters["prescan_pass"] = counters.get("prescan_pass", 0) + 1
        counters["class_other"] = counters.get("class_other", 0) + 1
    elif status == "done":
        counters["prescan_pass"] = counters.get("prescan_pass", 0) + 1
        cls = outcome.get("classification") or "uncertain"
        key = f"class_{cls}" if cls in ("landscape", "portrait", "other", "uncertain") else "class_uncertain"
        counters[key] = counters.get(key, 0) + 1
        counters["deep_done"] = counters.get("deep_done", 0) + 1
    elif status == "failed":
        counters["deep_failed"] = counters.get("deep_failed", 0) + 1


def process_photo(db: ScoreDB, row, run_id=None):
    """三阶段单张流水线（新照片评分与全库重评共用唯一实现）

    阶段一：规则预检（失败即终止，不调用任何 AI）
    阶段二：轻量 AI 分类（other 即终止，不深度评分）
    阶段三：深度评分（四维分 + 程序加权总分）
    返回 dict: {"status": done/terminated_other/excluded/failed, ...}
    """
    fhash = row["file_hash"]
    fname = row["file_name"]
    path = _resolve_row_path(row)
    t0 = time.time()

    if is_video_file(path):
        # 防御性兜底：视频不应出现在库中；若存在则直接终止并标记排除，绝不打开
        db.mark_prescan_failed(fhash, {
            "rule_pass": 0, "filter_category": "video",
            "reject_reasons": ["视频文件（已忽略）"],
        })
        log.info(f"  ⏭️ 忽略视频文件: {fname}")
        return {"status": "excluded", "stage": "prescan", "reason": "视频文件已忽略"}

    # ── 阶段一：规则预检（零 AI）──────────────────────────────
    try:
        rules_enabled = bool(CFG.get("filter_rules", {}).get("enabled", True)) and RULES_AVAILABLE
        if rules_enabled:
            rule_result = analyze_image_quality(path)
            if rule_result.get("filter_category") == "video":
                db.mark_prescan_failed(fhash, rule_result)
                log.info(f"  ⏭️ 预检排除[视频] {fname}")
                return {"status": "excluded", "stage": "prescan", "reason": "视频文件已忽略"}
            if not rule_result.get("rule_pass", 0):
                db.mark_prescan_failed(fhash, rule_result)
                reasons = rule_result.get("reject_reasons", [])
                log.info(f"  ⏭️ 预检排除[{rule_result.get('filter_category', 'rule')}] "
                         f"{fname}: {'; '.join(map(str, reasons))}")
                return {"status": "excluded", "stage": "prescan", "reasons": reasons,
                        "reason": "; ".join(map(str, reasons))}
            db.update_rule_result(fhash, rule_result)
        else:
            rule_result = {
                "rule_pass": 1,
                "blur_score": None,
                "brightness": None,
                "aspect_ratio": None,
                "file_size_kb": None,
                "color_variance": None,
                "reject_reasons": [],
                "filter_category": "disabled",
            }
            db.update_rule_result(fhash, rule_result)
    except Exception as e:
        elapsed = time.time() - t0
        db.mark_vlm_error(fhash, str(e), is_rescan=bool(run_id))
        log.error(f"  ❌ 预检异常 {fname}: {e} | {elapsed:.1f}s")
        return {"status": "failed", "stage": "prescan", "error": str(e)}

    # ── 阶段二：轻量 AI 分类 ─────────────────────────────────
    try:
        cls_result = call_classify_vlm(path)
        cls = cls_result.get("classification", "uncertain")
        reason = cls_result.get("reason", "")
        _ollama_cfg, _default_ollama, _url, model, _timeout = _ollama_settings()
        db.update_classification(fhash, cls, reason, model)
        log.info(f"  🏷️ 分类: {cls} | {reason or '无理由'} | 模型 {model}")
    except Exception as e:
        elapsed = time.time() - t0
        db.mark_vlm_error(fhash, str(e), is_rescan=bool(run_id))
        log.error(f"  ❌ 分类失败 {fname}: {e} | {elapsed:.1f}s")
        return {"status": "failed", "stage": "classification", "error": str(e)}

    if cls == "other":
        log.info(f"  ⏹️ 分类 other，终止后续深度评分: {fname}")
        return {"status": "terminated_other", "stage": "classification",
                "classification": "other", "reason": reason}

    # ── 阶段三：深度评分 ─────────────────────────────────────
    try:
        raw_result = call_vlm(path)
        vlm_result = normalize_deep_result(raw_result, prior_class=cls)
        _ollama_cfg, _default_ollama, _url, model, _timeout = _ollama_settings()
        db.update_deep_result(fhash, vlm_result, model=model)
        elapsed = time.time() - t0
        score = vlm_result.get("score", "?")
        desc = str(vlm_result.get("description", ""))[:25]
        semantic = []
        if vlm_result.get("subject"):
            semantic.append(f"主体:{vlm_result['subject']}")
        if vlm_result.get("shot"):
            semantic.append(f"景别:{vlm_result['shot']}")
        if vlm_result.get("memory"):
            semantic.append(f"回忆:{vlm_result['memory']}")
        sem_str = f" | {' '.join(semantic)}" if semantic else ""
        severe_str = " | ⚠️严重问题" if vlm_result.get("severe_issue") else ""
        log.info(f"  ✅ {score}/10 | {desc}{sem_str}{severe_str} | "
                 f"四维 情绪{vlm_result['emotion']}/内容{vlm_result['content']}"
                 f"/构图{vlm_result['composition']}/光影{vlm_result['lighting']} | {elapsed:.1f}s")
        return {"status": "done", "stage": "deep", "score": score,
                "classification": vlm_result.get("final_classification") or cls,
                "vlm_result": vlm_result, "elapsed": elapsed}
    except Exception as e:
        elapsed = time.time() - t0
        db.mark_vlm_error(fhash, str(e), is_rescan=bool(run_id))
        log.error(f"  ❌ 深评失败 {fname}: {e} | {elapsed:.1f}s")
        return {"status": "failed", "stage": "deep", "error": str(e)}


def process_pending(db: ScoreDB, limit=None):
    """处理待评分的照片（三阶段流水线）"""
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
    counters = _new_counters()
    
    for i, row in enumerate(pending):
        if _interrupted:
            log.info(f"中断退出，已处理 {i}/{total}")
            print(f"\n⏹️ 中断退出 已处理 {i}/{total}", flush=True)
            break
        
        fname = row["file_name"]
        log.info(f"[{i+1}/{total}] {fname}")
        outcome = process_photo(db, row)
        _update_counters(counters, outcome)
        if outcome.get("status") == "done":
            success += 1
            times.append(outcome.get("elapsed", 0))
        elif outcome.get("status") == "failed":
            errors += 1
            times.append(0)
        _log_stage_progress(counters, done=i + 1, total=total)
        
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


def rescan_library(db: ScoreDB, dry_run=False):
    """一键全库重评：同步索引（新增/清理删除）→ 当前模型重跑三阶段所有照片。

    - 可中断/恢复：run_id 断点持久化，已完成记录不重复处理
    - 单张失败不终止批次，记录错误供重试
    - 重评过程中旧结果保留可用，直到被新结果覆盖
    - 不写 push_history / shown / 不触发推送
    """
    global _interrupted
    photo_dir = CFG.get("paths", {}).get("photo_dir", "")
    index_file = CFG.get("paths", {}).get("index_file") or os.path.join(
        os.path.dirname(db.db_path) or ".", "zectrix_photo_index.txt")
    ollama_cfg, default_ollama, _url, model, _timeout = _ollama_settings()
    model = ollama_cfg.get("model", default_ollama.get("model", DEFAULT_VISION_MODEL))

    log.info(f"开始全库重评（当前模型: {model}）")
    if not photo_dir or not os.path.isdir(photo_dir):
        log.error(f"照片目录不存在或不可达: {photo_dir}")
        return {"status": "error", "error": "photo_dir_unavailable", "total": 0,
                "processed": 0, "failed": 0}

    # ── 同步索引：重新扫描目录（新增/删除），视频一律忽略 ──
    try:
        records = disk_scan(str(photo_dir))
        try:
            out_dir = os.path.dirname(index_file)
            if out_dir:
                os.makedirs(out_dir, exist_ok=True)
            with open(index_file, "w", encoding="utf-8") as f:
                f.write("\n".join(records) + ("\n" if records else ""))
            log.info(f"索引已同步: {index_file}（{len(records)} 张）")
        except Exception as e:
            log.warning(f"写入索引文件失败: {e}")
        if os.path.exists(index_file):
            scan_photos(index_file, db)
        removed = db.cleanup_orphans(str(photo_dir))
        if removed:
            log.info(f"已清理 {removed} 条已删除照片记录")
        db.cleanup_video_records()
    except Exception as e:
        log.warning(f"同步索引时出错（继续使用现有数据库记录）: {e}")

    # ── 续跑 / 新 run 判定 ────────────────────────────────
    state = db.get_rescan_state()
    resume = (state and state.get("model") == model and
              state.get("status") in ("running", "interrupted", "completed_with_errors") and
              state.get("run_id"))
    all_rows = db.get_all_rows()
    total_rows = len(all_rows)
    if resume:
        run_id = state["run_id"]
        try:
            counters = json.loads(state.get("counters") or "{}") or _new_counters()
        except Exception:
            counters = _new_counters()
        for k, v in _new_counters().items():
            counters.setdefault(k, v)
        targets = db.get_rescan_targets(run_id)
        log.info(f"检测到未完成重评，继续断点 run={run_id}（已处理 {state.get('processed', 0)}）")
    else:
        run_id = uuid.uuid4().hex[:12]
        counters = _new_counters()
        state = None
        if dry_run:
            # dry-run 不修改数据库断点标记
            targets = all_rows
        else:
            db.reset_rescan_marks()
            targets = all_rows
            log.info(f"新建全库重评 run={run_id}")

    if dry_run:
        log.info(f"--dry-run: 将处理 {len(targets)}/{total_rows} 张")
        return {"status": "dry_run", "total": len(targets), "all_total": total_rows,
                "run_id": run_id, "processed": 0, "failed": 0}

    if total_rows == 0:
        log.info("照片库为空，无需重评")
        db.save_rescan_state(run_id, model, "completed", 0, 0, 0, counters)
        return {"status": "completed", "run_id": run_id, "total": 0,
                "processed": 0, "failed": 0, "model": model}

    started_at = (state or {}).get("started_at") or datetime.now().isoformat()
    already_done = total_rows - len(targets)
    failed = int((state or {}).get("failed", 0) or 0) if resume else 0
    processed = already_done
    session_failed = 0
    success = 0
    errors = 0
    start_time = time.time()
    total_targets = len(targets)

    db.save_rescan_state(run_id, model, "running", total_rows, processed, failed,
                         counters, started_at)
    log.info(f"待重评: {total_targets} 张（全库 {total_rows} 张）")
    print(f"共 {total_rows} 条待处理", flush=True)

    interrupted = False
    for idx, row in enumerate(targets):
        if _interrupted:
            interrupted = True
            break
        fname = row["file_name"]
        log.info(f"[{idx+1}/{total_targets}] {fname}")
        outcome = process_photo(db, row, run_id=run_id)
        _update_counters(counters, outcome)
        if outcome.get("status") == "failed":
            errors += 1
            session_failed += 1
            failed += 1
        else:
            success += 1
            processed += 1
            db.mark_rescan_done(row["file_hash"], run_id)
        _log_stage_progress(counters, done=processed, total=total_rows)
        db.save_rescan_state(run_id, model, "running", total_rows, processed, failed,
                             counters, started_at)
        db.commit()

        if idx and idx % 10 == 0 and session_failed == 0:
            elapsed = time.time() - start_time
            avg = elapsed / (idx + 1)
            log.info(f"  📊 平均 {avg:.1f}s/张, 预计剩余 {(total_targets - idx - 1) * avg / 60:.0f}分钟")

    db.commit()
    if interrupted:
        log.info(f"重评中断，已处理 {processed}/{total_rows}，可再次执行 rescan 从断点继续")
        print(f"\n⏹️ 中断退出 已处理 {processed}/{total_rows}", flush=True)
        db.save_rescan_state(run_id, model, "interrupted", total_rows, processed, failed,
                             counters, started_at)
        return {"status": "interrupted", "run_id": run_id, "total": total_rows,
                "processed": processed, "failed": failed, "model": model}

    remaining = len(db.get_rescan_targets(run_id))
    final_status = "completed" if remaining == 0 else "completed_with_errors"
    final_failed = remaining if remaining else 0
    counters = db.count_run_counters(run_id)
    counters["deep_failed"] = final_failed
    db.save_rescan_state(run_id, model, final_status, total_rows, processed, final_failed,
                         counters, started_at)
    log.info(f"\n{'='*50}")
    log.info(f"全库重评完成! run={run_id} 模型={model}")
    log.info(f"  已处理: {processed}/{total_rows}  本次成功: {success}  失败: {failed}")
    if remaining:
        log.info(f"  仍有 {remaining} 张失败待重试，再次执行 rescan 将重试失败项")
    log.info(f"{'='*50}")
    return {"status": final_status, "run_id": run_id, "total": total_rows,
            "processed": processed, "failed": final_failed, "remaining": remaining,
            "model": model}

# ─── 查询功能 ────────────────────────────────────────────────────
def show_stats(db: ScoreDB):
    """显示统计信息"""
    stats = db.get_stats()
    stage = db.get_stage_stats()
    total = sum(v for k, v in stats.items() if k in ("done", "pending"))
    
    print(f"\n{'='*50}")
    print(f"  📊 照片评分统计")
    print(f"{'='*50}")
    print(f"  总计索引:   {total}")
    print(f"  已完成评分: {stats.get('done', 0)}")
    print(f"  待处理:     {stats.get('pending', 0)}")
    print(f"  规则通过:   {stats.get('rule_pass', 0)}")
    print(f"  预检通过/排除: {stage.get('prescan_pass', 0)} / {stage.get('prescan_excluded', 0)}")
    print(f"  分类 景/人/其他/不确定: {stage.get('class_landscape', 0)} / "
          f"{stage.get('class_portrait', 0)} / {stage.get('class_other', 0)} / "
          f"{stage.get('class_uncertain', 0)}")
    print(f"  深度评分 完成/失败/待处理: {stage.get('deep_done', 0)} / "
          f"{stage.get('deep_failed', 0)} / {stage.get('deep_pending', 0)}")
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

    # 一键全库重评（三阶段流水线，当前模型）
    p_rescan = sub.add_parser("rescan", help="一键全库重评：同步索引并用当前模型重跑全部照片")
    p_rescan.add_argument("--dry-run", action="store_true", help="只统计待重评数量，不实际执行")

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
                db.cleanup_video_records()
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
            db.cleanup_video_records()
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
        elif args.command == "rescan":
            rescan_library(db, dry_run=args.dry_run)
        elif args.command == "rescore":
            # 重新评分：默认只补评缺少语义字段（subject/shot/memory）的老照片，
            # --all 则全库重来（VLM 输出和规则过滤都会刷新）
            if args.all:
                log.info("模式: 全库重新评分（已评分的照片会全部重新走一遍规则过滤 + VLM）")
                db.conn.execute(
                    "UPDATE photo_scores SET vlm_done = 0, vlm_error = NULL, "
                    "prescan_done = 0, pipeline_status = 'pending', "
                    "vlm_class = NULL, vlm_class_reason = NULL, vlm_final_class = NULL")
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
