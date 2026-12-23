#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
记忆相册（Memoir）Web 管理后台
Flask 应用，提供 Docker 部署的管理界面
"""

import os
import sys

# ─── Windows UTF-8 强制输出 ─────────────────────────────────────
if sys.platform == "win32":
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

import json
import subprocess
import sqlite3
import threading
import re
import time
from pathlib import Path
from datetime import datetime

# 确保项目根目录在 Python 路径中
_project_root = Path(__file__).resolve().parent.parent
if str(_project_root) not in sys.path:
    sys.path.insert(0, str(_project_root))

import requests
from flask import Flask, render_template, request, jsonify

from webui.scheduler import (
    load_tasks, save_tasks, TaskScheduler,
    ACTION_MAP, ACTION_LABELS, ACTION_ICONS, compute_next_run, TASKS_FILE,
    ProcessManager, scheduled_process_mgr, ensure_psutil_async
)  # fmt: skip
from webui.health import run_health_check, warmup_model
from config_module import (
    load_config as _load_config_full, SCRIPT_DIR, CONFIG_FILE, save_config as _save_config,
    DEFAULT_API_BASE, sync_push_settings, normalize_multi_device_mode,
)

# ─── 路径 ──────────────────────────────────────────────────────
DB_PATH = Path(os.environ.get("DATA_DIR", SCRIPT_DIR / "data")) / "zectrix_scores.sqlite"

app = Flask(__name__)

# ─── 日志配置 ──────────────────────────────────────────────────
import logging
from logging.handlers import RotatingFileHandler

# 配置根日志：写入 photopush.log，过滤 werkzeug HTTP 访问日志
_log_file = SCRIPT_DIR / "photopush.log"
_root_logger = logging.getLogger()
_root_logger.setLevel(logging.INFO)

# 文件日志（不重复添加）
if not any(isinstance(h, RotatingFileHandler) for h in _root_logger.handlers):
    _file_handler = RotatingFileHandler(_log_file, maxBytes=5*1024*1024, backupCount=1, encoding="utf-8")
    _file_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    _file_handler.setLevel(logging.INFO)
    _root_logger.addHandler(_file_handler)

# 控制台日志
if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, RotatingFileHandler)
           for h in _root_logger.handlers):
    _console_handler = logging.StreamHandler(sys.stdout)
    _console_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    _console_handler.setLevel(logging.INFO)
    _root_logger.addHandler(_console_handler)

# 禁止 Werkzeug 输出 HTTP 访问日志（INFO 级别的请求日志）
logging.getLogger("werkzeug").setLevel(logging.WARNING)

# 添加过滤器，拦截 Werkzeug 的噪声日志
class _WerkzeugFilter(logging.Filter):
    """Werkzeug 日志过滤器。

    拦截两类无排查价值的噪声，避免刷满 photopush.log：
    1. INFO 级请求访问日志（原有行为，日志页有自己的接口日志）
    2. "Bad request version / syntax" 400 错误 —— 非 HTTP 流量打到 5000 端口：
       用 https:// 访问、反向代理后端误配成 https、端口扫描等。
       报错里那串乱码就是 TLS ClientHello / 二进制探测数据，与本服务无关。

    真正的 500、404、参数错误等仍然照常记录。
    """
    _NOISE = ("Bad request version", "Bad request syntax")
    _dropped = 0

    def filter(self, record):
        if record.levelno < logging.WARNING:
            return False

        msg = record.getMessage()
        if any(k in msg for k in self._NOISE):
            type(self)._dropped += 1
            # 每 50 次留一条汇总，既知道"还在被探测"，又不至于刷屏
            if type(self)._dropped % 50 == 0:
                logging.getLogger(__name__).info(
                    f"已忽略 {type(self)._dropped} 次非 HTTP 端口探测"
                    f"（https/扫描打到 5000），属正常噪声")
            return False
        return True

logging.getLogger("werkzeug").addFilter(_WerkzeugFilter())

# ─── 定时任务调度器（模块级别初始化，确保 API 路由可访问） ────
scheduler = TaskScheduler()

# ─── 禁止浏览器缓存所有响应 ──────────────────────────────────
@app.after_request
def _add_no_cache(response):
    """所有响应添加 no-cache 头，确保页面和 API 都不被浏览器缓存"""
    response.headers.update({
        "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
        "Pragma": "no-cache",
        "Expires": "0",
    })
    return response

# ─── 进程管理器 ──────────────────────────────────────────────

def load_config():
    """WebUI 专用的轻量配置加载（不触发 sys.exit）"""
    # 如果配置文件是目录，删除它
    if CONFIG_FILE.exists() and CONFIG_FILE.is_dir():
        import shutil
        shutil.rmtree(CONFIG_FILE)
        print(f"已删除目录: {CONFIG_FILE}（将重新创建为配置文件）")

    try:
        return _load_config_full(auto_create=False)
    except Exception:
        if CONFIG_FILE.exists():
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        # 配置文件不存在时返回默认配置
        from config_module import DEFAULT_CONFIG
        import copy
        return copy.deepcopy(DEFAULT_CONFIG)

def _empty_stages():
    return {
        "total": 0, "prescan_done": 0, "prescan_pass": 0, "prescan_excluded": 0,
        "class_landscape": 0, "class_portrait": 0, "class_other": 0,
        "class_uncertain": 0, "deep_done": 0, "deep_failed": 0, "deep_pending": 0,
    }


def get_db_stats():
    base = {"total": 0, "done": 0, "pending": 0, "error": 0,
            "completion_total": 0, "completion_rate": 0.0,
            "stages": _empty_stages()}
    if not DB_PATH.exists():
        return base
    stats = {"total": 0, "done": 0, "pending": 0, "error": 0,
             "completion_total": 0, "completion_rate": 0.0}
    stages = _empty_stages()
    try:
        conn = sqlite3.connect(str(DB_PATH), timeout=10)
        try:
            cur = conn.cursor()
            cur.execute("SELECT vlm_done, COUNT(*) FROM photo_scores GROUP BY vlm_done")
            rows = cur.fetchall()
            for done, cnt in rows:
                stats["total"] += cnt
                if done == 1:
                    stats["done"] = cnt
                elif done == 0:
                    stats["pending"] = cnt
            # 统计错误（重评失败但保留旧结果的也算失败记录）
            cur.execute("SELECT COUNT(*) FROM photo_scores WHERE vlm_error IS NOT NULL AND vlm_error != ''")
            stats["error"] = cur.fetchone()[0]

            cols = {r[1] for r in cur.execute("PRAGMA table_info(photo_scores)").fetchall()}
            stages["total"] = stats["total"]
            if {"prescan_done", "pipeline_status", "vlm_class"} <= cols:
                cur.execute(
                    """SELECT
                        SUM(CASE WHEN prescan_done = 1 THEN 1 ELSE 0 END),
                        SUM(CASE WHEN prescan_done = 1 AND rule_pass = 1 THEN 1 ELSE 0 END),
                        SUM(CASE WHEN pipeline_status = 'rule_failed'
                                  OR (prescan_done = 1 AND COALESCE(rule_pass, 0) = 0) THEN 1 ELSE 0 END),
                        SUM(CASE WHEN vlm_class = 'landscape' THEN 1 ELSE 0 END),
                        SUM(CASE WHEN vlm_class = 'portrait' THEN 1 ELSE 0 END),
                        SUM(CASE WHEN vlm_class = 'other' THEN 1 ELSE 0 END),
                        SUM(CASE WHEN vlm_class = 'uncertain' THEN 1 ELSE 0 END),
                        SUM(CASE WHEN vlm_done = 1 THEN 1 ELSE 0 END),
                        SUM(CASE WHEN vlm_error IS NOT NULL AND vlm_error != '' THEN 1 ELSE 0 END),
                        SUM(CASE WHEN vlm_done = 0
                                  AND (vlm_error IS NULL OR vlm_error = '')
                                  AND COALESCE(pipeline_status, '') NOT IN ('rule_failed', 'classified_other')
                                 THEN 1 ELSE 0 END)
                       FROM photo_scores"""
                )
                row = cur.fetchone()
                keys = ["prescan_done", "prescan_pass", "prescan_excluded",
                        "class_landscape", "class_portrait", "class_other", "class_uncertain",
                        "deep_done", "deep_failed", "deep_pending"]
                if row:
                    for k, v in zip(keys, row):
                        stages[k] = int(v or 0)
                # 顶部「待处理」与阶段 deep_pending / ProcessManager 口径一致：
                # 只统计仍可继续处理的照片，预检排除与分类 other 不计入
                stats["pending"] = stages["deep_pending"]
                # 完成率分母排除已终止记录（预检排除 + 分类 other）
                terminal = stages["prescan_excluded"] + stages["class_other"]
                completion_total = max(0, stats["total"] - terminal)
                stats["completion_total"] = completion_total
                if stats["total"] == 0:
                    stats["completion_rate"] = 0.0
                elif completion_total == 0:
                    stats["completion_rate"] = 100.0
                else:
                    stats["completion_rate"] = min(100.0, round(
                        stats["done"] * 100.0 / completion_total, 1))
            else:
                # 老库尚未迁移：尽力从旧字段推导阶段计数
                cur.execute("SELECT COUNT(*) FROM photo_scores WHERE rule_pass = 1")
                stages["prescan_pass"] = int(cur.fetchone()[0] or 0)
                stages["prescan_done"] = stats["done"]
                stages["deep_done"] = stats["done"]
                stages["deep_failed"] = stats["error"]
                cur.execute("SELECT COUNT(*) FROM photo_scores WHERE vlm_done = 0 AND (vlm_error IS NULL OR vlm_error = '')")
                stages["deep_pending"] = int(cur.fetchone()[0] or 0)
                stats["completion_total"] = stats["total"]
                if stats["total"] == 0:
                    stats["completion_rate"] = 0.0
                else:
                    stats["completion_rate"] = round(
                        stats["done"] * 100.0 / stats["total"], 1)
        finally:
            conn.close()
        stats.update(stages)
        stats["stages"] = stages
        return stats
    except Exception:
        return base

def get_index_count():
    """读取索引文件行数（照片总数，不依赖数据库）"""
    cfg = load_config()
    idx = cfg.get("paths", {}).get("index_file", "")
    if not idx or not Path(idx).exists():
        return 0
    try:
        with open(idx, "r", encoding="utf-8") as f:
            return sum(1 for line in f if line.strip())
    except Exception:
        return 0

def _subprocess_env():
    """构造子进程环境变量。

    Windows 的 C 运行时不识别 IANA 时区名（例如环境里带 TZ=Asia/Shanghai 时，
    子进程会退化为 UTC，导致 push_history 时间比 WebUI 本地时间早 8 小时）。
    Linux/Docker 下保留 TZ 原样生效；Windows 下交给系统本地时区。
    """
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    if sys.platform == "win32":
        env.pop("TZ", None)
    return env


def run_command(cmd):
    """在 Memoir 目录执行命令，返回输出"""
    try:
        result = subprocess.run(
            cmd,
            cwd=str(SCRIPT_DIR),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=600,
            env=_subprocess_env()
        )
        return {
            "success": result.returncode == 0,
            "stdout": result.stdout[-5000:],  # 只保留最后5000字符
            "stderr": result.stderr[-2000:],
            "returncode": result.returncode
        }
    except subprocess.TimeoutExpired:
        return {"success": False, "stdout": "", "stderr": "执行超时（>600秒）", "returncode": -1}
    except Exception as e:
        return {"success": False, "stdout": "", "stderr": str(e), "returncode": -1}

def get_ollama_models():
    """获取 Ollama 可用模型列表"""
    cfg = load_config()
    # Docker 环境优先使用环境变量
    base_url = os.environ.get("OLLAMA_BASE_URL") or cfg.get("ollama", {}).get("base_url", "http://localhost:11434")
    try:
        resp = requests.get(f"{base_url}/api/tags", timeout=5)
        if resp.status_code == 200:
            models = resp.json().get("models", [])
            return [m["name"] for m in models]
        return []
    except Exception:
        return []

# ─── Ollama 启动检查 + 模型预热 ────────────────────────────────
def check_ollama():
    """检查 Ollama 是否运行，返回状态信息"""
    cfg = load_config()
    # Docker 环境优先使用环境变量，否则用配置文件
    base_url = os.environ.get("OLLAMA_BASE_URL") or cfg.get("ollama", {}).get("base_url", "http://localhost:11434")
    model = cfg.get("ollama", {}).get("model", "qwen3.5:4b")
    
    status = {"running": False, "model_loaded": False, "error": None, "warmup": False}
    
    try:
        resp = requests.get(f"{base_url}/api/tags", timeout=5)
        if resp.status_code == 200:
            status["running"] = True
            models = [m["name"] for m in resp.json().get("models", [])]
            status["models"] = models
            if model in models:
                status["model_loaded"] = True
            return status
        return status
    except requests.exceptions.ConnectionError:
        status["error"] = "无法连接 Ollama"
        return status
    except Exception as e:
        status["error"] = str(e)
        return status


def warmup_ollama(verbose=True):
    """轻量预热 Ollama 模型（只加载模型 + 生成 1 个 token，避免占满 CPU）

    旧实现没有 num_predict/think 限制，思考型模型会持续生成推理内容，
    在纯 CPU NAS 上表现为启动后 Ollama CPU 长时间 99%。这里显式限制为
    1 token、关闭 thinking，并缩短 keep_alive。
    """
    cfg = load_config()
    # Docker 环境优先使用环境变量
    base_url = os.environ.get("OLLAMA_BASE_URL") or cfg.get("ollama", {}).get("base_url", "http://localhost:11434")
    ollama_cfg = cfg.get("ollama", {}) or {}
    model = ollama_cfg.get("model", "qwen3.5:4b")

    options = {"num_predict": 1, "num_ctx": 512}
    try:
        num_thread = int(ollama_cfg.get("num_thread", 0) or 0)
    except (TypeError, ValueError):
        num_thread = 0
    if num_thread > 0:
        options["num_thread"] = num_thread

    payload = {
        "model": model,
        "prompt": "hi",
        "stream": False,
        "think": False,
        "keep_alive": "5m",
        "options": options,
    }

    def say(msg):
        if verbose:
            print(msg, end="", flush=True)

    say(f"  🚀 预热模型: {model} ...")
    try:
        resp = requests.post(f"{base_url}/api/generate", json=payload, timeout=20)
        # 老版本 Ollama 不认识 think 字段时会返回 4xx，去掉后重试一次
        if resp.status_code >= 400 and "think" in (resp.text or ""):
            payload.pop("think", None)
            resp = requests.post(f"{base_url}/api/generate", json=payload, timeout=20)
        if resp.status_code == 200:
            say(" ✅")
            return True
        say(f" ⚠️ (状态码: {resp.status_code})")
        return False
    except requests.Timeout:
        say(" ⏩ (已超时，不阻塞启动)")
        return False
    except Exception as e:
        say(f" ⚠️ ({e})")
        return False

# ─── 模型自动拉取（启动时自检，无需人工干预）────────────────────
# 推荐模型清单：配置页「推荐模型」区一键拉取用，体积为官方标注的近似值。
RECOMMENDED_MODELS = [
    {"name": "qwen3.5:4b", "size": "约 3.4GB", "desc": "质量与速度平衡，中文照片描述稳，本项目默认", "default": True},
    {"name": "gemma3:4b", "size": "约 3.3GB", "desc": "CPU 备选：描述自然、速度较快，图像内部固定缩放"},
    {"name": "qwen3-vl:4b", "size": "约 3.3GB", "desc": "识别精度更高，但思考型推理偏慢，追精度可试"},
    {"name": "minicpm-v4.6", "size": "约 1.6GB", "desc": "极致轻量，CPU 最快，质量略低"},
]

# 自定义模型名的格式约束（用户手填，须与 Ollama 仓库完全一致，含 :tag）
_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-/:@+]{0,199}$")

# Docker 部署时 webui 容器内没有 ollama 命令行，只能走 Ollama 的 HTTP
# API（/api/tags + /api/pull）。模型未安装时由后台线程自动拉取，失败按
# 退避策略重试；拉取进度通过 /api/stats 暴露给仪表盘实时显示。
_autopull_lock = threading.Lock()
_autopull_state = {
    "running": False,
    "model": "",
    "progress": 0,
    "message": "",
    "error": None,
    "started_at": None,
    "reason": "",
}

# 这些错误说明「模型名/仓库不对」，重试多少次都不会好，直接停下
_AUTOPULL_FATAL = ("not found", "does not exist", "manifest unknown",
                   "invalid model name", "could not find model")


class _AutopullFatal(Exception):
    """模型名无效等不可重试的错误"""


def _autopull_log(msg):
    """写入日志（会进 photopush.log，可直接在「日志」页查看）"""
    logging.getLogger("memoir.autopull").info(msg)


def _autopull_resolve(model=None):
    """解析 Ollama 地址与模型名（复用 load_config 的环境变量/迁移逻辑）"""
    cfg = load_config()
    base_url = os.environ.get("OLLAMA_BASE_URL") or cfg.get("ollama", {}).get("base_url", "http://localhost:11434")
    name = model or cfg.get("ollama", {}).get("model", "qwen3.5:4b")
    return base_url.rstrip("/"), (name or "").strip()


def _autopull_installed(base_url):
    """返回 Ollama 已安装的模型名列表；None 表示 Ollama 暂不可达"""
    try:
        resp = requests.get(f"{base_url}/api/tags", timeout=10)
        if resp.status_code != 200:
            return None
        return [m.get("name", "") for m in resp.json().get("models", [])]
    except Exception:
        return None


def _autopull_pull(base_url, model):
    """调用 /api/pull 拉取模型，流式读取进度写入 _autopull_state"""
    _autopull_log(f"  📦 开始拉取模型: {model}（首次需几分钟，期间可正常使用其它功能）")
    resp = requests.post(
        f"{base_url}/api/pull",
        json={"model": model, "stream": True},
        stream=True, timeout=(15, 600),
    )
    if resp.status_code != 200:
        body = (resp.text or "")[:300]
        if resp.status_code == 404 or any(k in body.lower() for k in _AUTOPULL_FATAL):
            raise _AutopullFatal(body or f"HTTP {resp.status_code}")
        raise RuntimeError(f"HTTP {resp.status_code}: {body}")

    last_pct, last_logged = 0, -1
    for raw in resp.iter_lines(decode_unicode=True):
        if not raw:
            continue
        try:
            chunk = json.loads(raw)
        except Exception:
            continue
        if chunk.get("error"):
            msg = str(chunk["error"])
            if any(k in msg.lower() for k in _AUTOPULL_FATAL):
                raise _AutopullFatal(msg)
            raise RuntimeError(msg)
        status = str(chunk.get("status", ""))
        total, done = chunk.get("total") or 0, chunk.get("completed") or 0
        if status == "success":
            pct = 100
        elif total > 0:
            pct = min(99, int(done * 100 / total))
        else:
            pct = last_pct
        last_pct = pct
        _autopull_state["progress"] = pct
        _autopull_state["message"] = status or "拉取中"
        # 每 20% 记一条日志，既看得到进度又不刷屏
        if pct >= last_logged + 20:
            last_logged = pct
            _autopull_log(f"  ⬇️ {model} {pct}% · {status}")
    _autopull_state["progress"] = 100


def _autopull_worker(model=None, reason="启动", retry_interval=300, max_attempts=0):
    """后台线程：确保模型已安装，未安装则自动拉取，失败定期重试。

    max_attempts=0 表示无限重试（启动时不希望因为 Ollama 还没起来而放弃）。
    """
    base_url, name = _autopull_resolve(model)
    with _autopull_lock:
        if _autopull_state["running"]:
            _autopull_log(f"  ⏩ 已有拉取任务在进行（{_autopull_state['model']}），跳过本次触发")
            return False
        _autopull_state.update({
            "running": True, "model": name, "progress": 0,
            "message": "检查模型安装状态", "error": None,
            "started_at": datetime.now().isoformat(), "reason": reason,
        })
    _autopull_log(f"  🔄 模型自检: {name}（触发: {reason}）")

    attempt, ok = 0, False
    try:
        while True:
            attempt += 1
            installed = _autopull_installed(base_url)

            # 1) 已安装 -> 完成
            if installed is not None and name in installed:
                ok = True
                _autopull_state.update({"progress": 100, "message": "模型已就绪", "error": None})
                _autopull_log(f"  ✅ 模型已就绪: {name}")
                break

            # 2) Ollama 还没起来 -> 等一会再试（前几次快一点，之后每 5 分钟）
            if installed is None:
                wait = 60 if attempt < 4 else retry_interval
                _autopull_state.update({"progress": 0, "message": "等待 Ollama 上线"})
                _autopull_log(f"  ⏳ Ollama 暂不可达，{wait}s 后重试（第 {attempt} 次）")
            else:
                # 3) 在线但没装 -> 拉取
                try:
                    _autopull_pull(base_url, name)
                    ok = True
                    _autopull_state.update({"progress": 100, "message": "模型已就绪", "error": None})
                    _autopull_log(f"  ✅ 模型拉取完成: {name}")
                    # 顺手预热，避免首次推理等待
                    try:
                        warmup_ollama()
                    except Exception:
                        pass
                    break
                except _AutopullFatal as e:
                    _autopull_state.update({"error": str(e), "message": "模型名无效，已停止自动拉取"})
                    _autopull_log(f"  ❌ 自动拉取中止: {e}；请检查配置中的模型名是否正确")
                    break
                except Exception as e:
                    _autopull_state.update({"error": str(e), "message": "拉取失败，稍后重试"})
                    _autopull_log(f"  ⚠️ 第 {attempt} 次拉取失败: {e}，{retry_interval}s 后重试")
                    wait = retry_interval

            if max_attempts and attempt >= max_attempts:
                break
            time.sleep(wait)
    finally:
        _autopull_state["running"] = False
    return ok


def start_autopull(model=None, reason="启动"):
    """启动后台拉取线程（幂等：已有任务在跑则直接返回 False）"""
    with _autopull_lock:
        if _autopull_state["running"]:
            _autopull_log(f"  ⏩ 已有拉取任务在进行（{_autopull_state['model']}），"
                          f"跳过本次触发（原因: {reason}）")
            return False
    threading.Thread(
        target=_autopull_worker,
        kwargs={"model": model, "reason": reason},
        name="memoir-autopull", daemon=True,
    ).start()
    return True

# ─── 进程管理器实例（手动任务；ProcessManager 类定义已迁移至 webui/scheduler.py） ───
process_mgr = ProcessManager(db_path=DB_PATH)

# ─── 关于页：版本检查 ─────────────────────────────────────────
APP_START_TIME = time.time()
GITHUB_REPO = "MuskCheng/Memoir"
_update_cache = {"ts": 0.0, "latest": None}

def _version_tuple(v):
    """'1.3.2' -> (1, 3, 2)，解析失败返回空元组"""
    try:
        parts = [x for x in re.split(r"[.\-]", str(v).strip()) if x.isdigit()]
        return tuple(int(x) for x in parts[:3])
    except Exception:
        return ()

def _check_latest_version():
    """查询 GitHub 最新 Release 版本号，返回 (latest|None, 检查时间戳)。

    结果缓存 10 分钟；网络不可用时返回 (None, ts)，不影响页面其余内容。
    """
    now = time.time()
    if now - _update_cache["ts"] < 600 and _update_cache["ts"] > 0:
        return _update_cache["latest"], _update_cache["ts"]
    latest = None
    try:
        resp = requests.get(
            f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest",
            timeout=3,
            headers={"Accept": "application/vnd.github+json"},
        )
        if resp.status_code == 200:
            tag = str(resp.json().get("tag_name", "")).lstrip("vV")
            if tag:
                latest = tag
    except Exception:
        pass
    _update_cache["ts"] = now
    _update_cache["latest"] = latest
    return latest, now

# ─── 页面路由 ──────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("index.html")

# ─── API 路由 ──────────────────────────────────────────────────

@app.route("/api/stats")
def api_stats():
    stats = get_db_stats()
    cfg = load_config()
    
    # 索引文件统计（独立于数据库，即使未评分也能显示）
    index_count = get_index_count()
    
    # 文件大小
    db_size = DB_PATH.stat().st_size if DB_PATH.exists() else 0
    
    # Ollama 状态
    o_status = check_ollama()
    
    return jsonify({
        "stats": stats,
        "stages": stats.get("stages", _empty_stages()),
        "db_size_kb": round(db_size / 1024, 1),
        "config": {
            "ollama_url": cfg.get("ollama", {}).get("base_url", ""),
            "ollama_model": cfg.get("ollama", {}).get("model", ""),
            "photo_dir": cfg.get("paths", {}).get("photo_dir", ""),
            "data_dir": cfg.get("paths", {}).get("project_dir", ""),
            "device_mac": cfg.get("push_settings", {}).get("device_mac", ""),
            "num_thread": cfg.get("ollama", {}).get("num_thread", 0),
            "cpu_count": os.cpu_count() or "?",
        },
        "ollama": {
            "running": o_status.get("running", False),
            "model_loaded": o_status.get("model_loaded", False),
            "has_models": len(o_status.get("models", [])) > 0,
            "model_count": len(o_status.get("models", [])),
            # /api/tags 返回的是「已安装」的模型，前端据此提示未拉取的模型
            "models": o_status.get("models", []),
        },
        # 后台自动拉取进度（首次启动或手动拉取时前端实时显示）
        "pull": {
            "running": _autopull_state["running"],
            "model": _autopull_state["model"],
            "progress": _autopull_state["progress"],
            "message": _autopull_state["message"],
        },
        "index_count": index_count,
        "server_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    })

@app.route("/api/about")
def api_about():
    """关于页信息：版本、更新状态、运行环境、数据概览"""
    import platform
    from config_module import get_version

    version = get_version()
    cfg = load_config()

    # 检查 GitHub 最新版本（10 分钟缓存，离线时优雅降级）
    latest, checked_at = _check_latest_version()
    up_to_date = None
    if latest:
        up_to_date = _version_tuple(version) >= _version_tuple(latest)

    uptime_sec = int(time.time() - APP_START_TIME)
    if uptime_sec >= 86400:
        uptime = f"{uptime_sec // 86400} 天 {uptime_sec % 86400 // 3600} 小时"
    elif uptime_sec >= 3600:
        uptime = f"{uptime_sec // 3600} 小时 {uptime_sec % 3600 // 60} 分钟"
    else:
        uptime = f"{max(uptime_sec // 60, 0)} 分钟"

    in_docker = Path("/.dockerenv").exists()

    return jsonify({
        "name": "记忆相册",
        "title": "记忆相册 — AI 照片筛选与推送系统",
        "description": "AI 驱动的照片筛选与推送系统：自动为 E-Ink 便利贴挑选一张"
                       "「值得放在桌面」的回忆照片。支持 AI 识图评分、规则过滤、"
                       "年份公平选片、定时任务与一键全流程。",
        "license": "MIT",
        "version": version,
        "update": {
            "latest": latest,
            "up_to_date": up_to_date,
            "checked_at": datetime.fromtimestamp(checked_at).strftime("%H:%M") if checked_at else None,
        },
        "environment": {
            "mode": "Docker" if in_docker else "本地进程",
            "python_version": platform.python_version(),
            "os": f"{platform.system()} {platform.release()}",
            "cpu_count": os.cpu_count() or "?",
            "uptime": uptime,
            "started_at": datetime.fromtimestamp(APP_START_TIME).strftime("%Y-%m-%d %H:%M:%S"),
        },
        "stats": get_db_stats(),
        "index_count": get_index_count(),
        "config_summary": {
            "photo_dir": cfg.get("paths", {}).get("photo_dir", ""),
            "ollama_model": cfg.get("ollama", {}).get("model", ""),
            "devices": len(cfg.get("devices", []) or []),
        },
        "links": [
            {"label": "GitHub 仓库", "url": "https://github.com/MuskCheng/Memoir"},
            {"label": "问题反馈", "url": "https://github.com/MuskCheng/Memoir/issues"},
        ],
    })

@app.route("/api/config", methods=["GET"])
def api_get_config():
    cfg = load_config()
    return jsonify(cfg)

@app.route("/api/config", methods=["PUT"])
def api_update_config():
    try:
        new_cfg = request.get_json()
        if not new_cfg:
            return jsonify({"success": False, "error": "无效的 JSON"}), 400

        # 以当前配置为基底，合并用户修改（避免覆盖环境变量修正过的值）
        cur_cfg = _load_config_full(auto_create=False)

        def _deep_merge(base, overlay):
            """将 overlay 深度合并到 base，overlay 优先"""
            for k, v in overlay.items():
                if k in base and isinstance(base[k], dict) and isinstance(v, dict):
                    _deep_merge(base[k], v)
                else:
                    base[k] = v
            return base

        cfg = _deep_merge(cur_cfg, new_cfg)

        # 兼容旧调用：仅当本次请求显式提交 push_settings 设备字段时，
        # 才把这些字段同步到第一台设备 devices[0]（旧版兼容）；多设备配置以 devices 为准。
        incoming_ps = new_cfg.get("push_settings")
        device_ps_keys = ("device_mac", "api_key", "api_base", "page_id", "dither")
        if isinstance(incoming_ps, dict) and any(k in incoming_ps for k in device_ps_keys):
            ps = cfg.get("push_settings", {})
            devices = cfg.get("devices", [])
            if devices and isinstance(devices[0], dict):
                devices[0]["device_mac"] = ps.get("device_mac", "")
                devices[0]["api_key"] = ps.get("api_key", "")
                devices[0]["api_base"] = ps.get("api_base", "") or DEFAULT_API_BASE
                devices[0]["page_id"] = ps.get("page_id", 1)
                if "dither" in ps:
                    devices[0]["dither"] = bool(ps.get("dither", True))
            elif ps:
                cfg["devices"] = [{
                    "name": "我的 Note4",
                    "device_mac": ps.get("device_mac", ""),
                    "api_key": ps.get("api_key", ""),
                    "api_base": ps.get("api_base", "") or DEFAULT_API_BASE,
                    "page_id": ps.get("page_id", 1),
                    "dither": bool(ps.get("dither", True)),
                }]

        # 归一化多设备推送方式（非法值回退 same），随后镜像第一台设备字段
        ps_cfg = cfg.setdefault("push_settings", {})
        if not isinstance(ps_cfg, dict):
            ps_cfg = {}
            cfg["push_settings"] = ps_cfg
        ps_cfg["multi_device_mode"] = normalize_multi_device_mode(
            ps_cfg.get("multi_device_mode"))

        # 保证 push_settings 始终镜像第一台设备 devices[0]（旧版兼容）
        sync_push_settings(cfg)

        _save_config(cfg)
        return jsonify({"success": True, "message": "配置已保存"})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/models")
def api_list_models():
    installed = get_ollama_models()
    cfg = load_config()
    current = cfg.get("ollama", {}).get("model", "")
    return jsonify({
        "models": installed,
        "current": current,
        # 推荐模型 + 是否已安装（配置页「推荐模型」区渲染用）
        "recommended": [
            dict(m, installed=m["name"] in installed) for m in RECOMMENDED_MODELS
        ],
        "pulling": _autopull_state["running"],
        "pull_info": {
            "model": _autopull_state["model"],
            "progress": _autopull_state["progress"],
            "message": _autopull_state["message"],
            "error": _autopull_state["error"],
        },
    })

@app.route("/api/models/pull", methods=["POST"])
def api_models_pull():
    """手动触发模型拉取（后台线程执行，立即返回；进度见配置页/仪表盘）

    body.model 可选：不传则拉取当前配置的模型；传了（推荐模型按钮 /
    自定义模型输入框）会先校验名称格式，避免把明显错误的输入发给 Ollama。
    """
    body = request.get_json(silent=True) or {}
    model = (body.get("model") or "").strip()
    if model and not _MODEL_NAME_RE.match(model):
        return jsonify({
            "success": False,
            "message": f"模型名称格式不正确：「{model}」，应形如 qwen3.5:4b "
                       f"（仅字母/数字/._-/:@+，不含空格）",
        }), 400
    model = model or None
    already = _autopull_state["running"]
    start_autopull(model=model, reason="手动")
    return jsonify({
        "success": True,
        "running": _autopull_state["running"],
        "model": model or load_config().get("ollama", {}).get("model", ""),
        "message": "拉取任务已在进行中" if already else "已开始拉取所选模型",
    })

def _load_device_cfg():
    """加载配置用于设备管理（已包含设备迁移与 push_settings 同步）"""
    cfg = _load_config_full(auto_create=False)
    if not isinstance(cfg.get("devices"), list):
        cfg["devices"] = []
    return cfg


def _device_page_id(value, default=None):
    """校验 page_id 为 1-5 的整数；返回 (page_id, error)"""
    if value is None or value == "":
        if default is not None:
            return default, None
        return None, "页面 ID 必须为 1-5 的整数"
    if isinstance(value, bool):
        return None, "页面 ID 必须为 1-5 的整数"
    try:
        page_id = int(str(value).strip())
    except (TypeError, ValueError):
        return None, "页面 ID 必须为 1-5 的整数"
    if page_id < 1 or page_id > 5:
        return None, "页面 ID 必须为 1-5 的整数"
    return page_id, None


_BIT_DEPTH_ERROR = "位深只能为 1（黑白）或 4（16 灰阶）"


def _parse_bit_depth(value, default=1):
    """校验设备位深：仅允许 1（黑白）或 4（16 灰阶）；返回 (bit_depth, error)"""
    if value is None:
        return default, None
    if isinstance(value, bool):
        return None, _BIT_DEPTH_ERROR
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return default, None
        try:
            value = int(value)
        except ValueError:
            return None, _BIT_DEPTH_ERROR
    elif not isinstance(value, int):
        return None, _BIT_DEPTH_ERROR
    if value not in (1, 4):
        return None, _BIT_DEPTH_ERROR
    return value, None


def _parse_dither(value, default=True):
    """归一化 dither 布尔值"""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no", "off", "")
    return bool(value)


def _normalize_api_base(value):
    """规范化 API 地址：去空白与尾部斜杠，空值回退默认地址"""
    base = str(value or "").strip()
    if not base:
        base = DEFAULT_API_BASE
    return base.rstrip("/")


def _device_task_refs(name):
    """返回引用了指定设备的定时任务名称列表（__all__ 为保留字，不算设备引用）"""
    if name == "__all__":
        return []
    refs = []
    for t in load_tasks():
        if isinstance(t, dict) and t.get("device") == name:
            refs.append(t.get("name") or t.get("id") or "未命名任务")
    return refs


def _rename_device_tasks(old_name, new_name):
    """设备改名时同步更新 scheduled_tasks.json 中的 device 字段"""
    if old_name == "__all__" or new_name == "__all__":
        return False
    tasks = load_tasks()
    changed = False
    for t in tasks:
        if isinstance(t, dict) and t.get("device") == old_name:
            t["device"] = new_name
            changed = True
    if changed:
        save_tasks(tasks)
        try:
            if scheduler.running:
                scheduler.reload_all()
        except Exception:
            pass
    return changed


def _device_json(cfg, message=None, **extra):
    """设备管理接口统一响应（基于当前配置）"""
    devices = cfg.get("devices", [])
    payload = {
        "success": True,
        "devices": [d.get("name", "未命名") for d in devices],
        "configs": devices,
        "push_mode": normalize_multi_device_mode(
            cfg.get("push_settings", {}).get("multi_device_mode")),
    }
    if message:
        payload["message"] = message
    payload.update(extra)
    return payload


@app.route("/api/devices", methods=["GET"])
def api_get_devices():
    """获取可用设备列表"""
    cfg = _load_device_cfg()
    return jsonify(_device_json(cfg))


@app.route("/api/devices", methods=["POST"])
def api_create_device():
    """创建设备"""
    body = request.get_json(silent=True) or {}
    name = str(body.get("name", "") or "").strip()
    if not name:
        return jsonify({"success": False, "error": "设备名称不能为空"}), 400
    if name == "__all__":
        return jsonify({"success": False, "error": "设备名称不能使用保留字 __all__"}), 400

    page_id, err = _device_page_id(body.get("page_id"), default=1)
    if err:
        return jsonify({"success": False, "error": err}), 400

    bit_depth, err = _parse_bit_depth(body.get("bit_depth"), default=1)
    if err:
        return jsonify({"success": False, "error": err}), 400

    cfg = _load_device_cfg()
    devices = cfg.get("devices", [])
    if any(d.get("name") == name for d in devices):
        return jsonify({"success": False, "error": f"设备名称已存在: {name}"}), 409

    device = {
        "name": name,
        "device_mac": str(body.get("device_mac", "") or "").strip(),
        "api_key": str(body.get("api_key", "") or "").strip(),
        "api_base": _normalize_api_base(body.get("api_base")),
        "page_id": page_id,
        "dither": _parse_dither(body.get("dither"), default=True),
        "bit_depth": bit_depth,
    }
    devices.append(device)
    cfg["devices"] = devices
    sync_push_settings(cfg)
    _save_config(cfg)
    return jsonify(_device_json(cfg, message="设备已添加", device=device))


@app.route("/api/devices/fetch-cloud", methods=["POST"])
def api_fetch_cloud_devices():
    """从极趣云拉取账号下的设备列表"""
    body = request.get_json(silent=True) or {}
    api_key = str(body.get("api_key", "") or "").strip()
    if not api_key:
        return jsonify({"success": False, "error": "请填写 API Key"}), 400
    api_base = _normalize_api_base(body.get("api_base"))

    try:
        resp = requests.get(api_base, headers={"X-API-Key": api_key}, timeout=10)
    except requests.exceptions.Timeout:
        return jsonify({"success": False, "error": "连接极趣云超时，请检查网络或 API 地址"}), 502
    except requests.exceptions.RequestException as e:
        return jsonify({"success": False, "error": f"无法连接极趣云：{e}"}), 502
    except Exception as e:
        return jsonify({"success": False, "error": f"请求极趣云失败：{e}"}), 502

    if resp.status_code in (401, 403):
        return jsonify({
            "success": False,
            "error": f"API Key 无效或无权限（HTTP {resp.status_code}）",
        }), 400
    if resp.status_code != 200:
        return jsonify({
            "success": False,
            "error": f"极趣云接口返回异常（HTTP {resp.status_code}）",
        }), 502

    try:
        payload = resp.json()
    except Exception:
        return jsonify({"success": False, "error": "极趣云返回的内容不是有效的 JSON"}), 502
    if not isinstance(payload, dict):
        return jsonify({"success": False, "error": "极趣云返回的数据格式不正确"}), 502

    code = payload.get("code")
    if code not in (0, "0"):
        msg = payload.get("message") or payload.get("msg") or ""
        err = f"极趣云返回错误：{msg}" if msg else f"极趣云返回错误（code={code}）"
        return jsonify({"success": False, "error": err}), 400

    raw_devices = payload.get("data")
    if not isinstance(raw_devices, list):
        raw_devices = []
    devices = []
    for item in raw_devices:
        if not isinstance(item, dict):
            continue
        devices.append({
            "device_id": item.get("deviceId", "") or item.get("device_id", "") or "",
            "alias": item.get("alias", "") or "",
            "board": item.get("board", "") or "",
        })
    return jsonify({"success": True, "devices": devices})


@app.route("/api/devices/<path:name>", methods=["PUT"])
def api_update_device(name):
    """更新设备（允许改名，并同步任务引用）"""
    cfg = _load_device_cfg()
    devices = cfg.get("devices", [])
    idx = next((i for i, d in enumerate(devices) if d.get("name") == name), None)
    if idx is None:
        return jsonify({"success": False, "error": f"设备不存在: {name}"}), 404

    body = request.get_json(silent=True) or {}
    old_name = devices[idx].get("name", "")
    new_name = str(body.get("name", old_name) or "").strip()
    if not new_name:
        return jsonify({"success": False, "error": "设备名称不能为空"}), 400
    if new_name == "__all__":
        return jsonify({"success": False, "error": "设备名称不能使用保留字 __all__"}), 400
    if new_name != old_name and any(
        i != idx and d.get("name") == new_name for i, d in enumerate(devices)
    ):
        return jsonify({"success": False, "error": f"设备名称已存在: {new_name}"}), 409

    if "page_id" in body:
        page_id, err = _device_page_id(body.get("page_id"))
        if err:
            return jsonify({"success": False, "error": err}), 400
    else:
        page_id = devices[idx].get("page_id", 1)

    if "bit_depth" in body:
        bit_depth, err = _parse_bit_depth(body.get("bit_depth"))
        if err:
            return jsonify({"success": False, "error": err}), 400
    else:
        bit_depth = devices[idx].get("bit_depth", 1)

    device = devices[idx]
    device["name"] = new_name
    if "device_mac" in body:
        device["device_mac"] = str(body.get("device_mac", "") or "").strip()
    if "api_key" in body:
        device["api_key"] = str(body.get("api_key", "") or "").strip()
    if "api_base" in body:
        device["api_base"] = _normalize_api_base(body.get("api_base"))
    device["page_id"] = page_id
    device["bit_depth"] = bit_depth
    if "dither" in body:
        device["dither"] = _parse_dither(body.get("dither"), default=True)

    if new_name != old_name:
        _rename_device_tasks(old_name, new_name)

    sync_push_settings(cfg)
    _save_config(cfg)
    return jsonify(_device_json(cfg, message="设备已更新", device=device))


@app.route("/api/devices/<path:name>", methods=["DELETE"])
def api_delete_device(name):
    """删除设备：被定时任务引用或仅剩最后一台时拒绝"""
    cfg = _load_device_cfg()
    devices = cfg.get("devices", [])
    idx = next((i for i, d in enumerate(devices) if d.get("name") == name), None)
    if idx is None:
        return jsonify({"success": False, "error": f"设备不存在: {name}"}), 404

    refs = _device_task_refs(name)
    if refs:
        return jsonify({
            "success": False,
            "error": f"设备被定时任务引用，无法删除：{'、'.join(refs)}",
            "tasks": refs,
        }), 409

    if len(devices) <= 1:
        return jsonify({"success": False, "error": "至少需要保留一台设备"}), 400

    removed = devices.pop(idx)
    cfg["devices"] = devices
    sync_push_settings(cfg)
    _save_config(cfg)
    return jsonify(_device_json(cfg, message="设备已删除", deleted=removed.get("name", name)))



@app.route("/api/action/<action>", methods=["POST"])
def api_run_action(action):
    """执行操作（长时间任务后台运行，支持实时进度）"""
    from push import get_device_config as _get_dev_cfg, get_device_list as _get_dev_list
    device_name = (request.get_json(silent=True) or {}).get("device", "")
    
    allowed_async = {
        "score_full": [sys.executable, "score.py", "auto", "--build-index", "--push"],
        "score_auto": [sys.executable, "score.py", "auto"],
        "score_run": [sys.executable, "score.py", "run"],
        "score_stats": [sys.executable, "score.py", "stats"],
        "score_top": [sys.executable, "score.py", "top", "--limit", "10"],
        "push_select": [sys.executable, "push.py", "select"],
        "push_push": [sys.executable, "push.py", "push"],
        "retry": [sys.executable, "score.py", "retry"],
        "rescore": [sys.executable, "score.py", "rescore"],
        "rescan": [sys.executable, "score.py", "rescan"],
        "build_index": None,  # 在 start() 中动态构建命令
    }
    
    # push 命令追加设备参数：空 / __all__ = 全部设备（按多设备推送方式）
    if action == "push_push":
        if device_name and device_name != "__all__":
            allowed_async[action] = [sys.executable, "push.py", "push", "--device", device_name]
        else:
            allowed_async[action] = [sys.executable, "push.py", "push", "--all"]
    if action == "score_full":
        if device_name == "__all__":
            allowed_async[action] = [sys.executable, "score.py", "auto", "--build-index", "--push", "--all"]
        elif device_name:
            allowed_async[action] = [sys.executable, "score.py", "auto", "--build-index", "--push", "--device", device_name]
    
    if action not in allowed_async:
        return jsonify({"success": False, "error": f"未知操作: {action}"}), 400

    from webui.scheduler import is_scheduler_busy
    task_actions = {
        "score_full", "score_auto", "score_run", "score_stats", "score_top",
        "push_select", "push_push", "retry", "rescore", "rescan", "build_index",
    }
    # 任何评分/推送/重评任务运行期间，拒绝并发的其他评分/推送/任务（含同步短操作）
    if action in task_actions and (process_mgr.running or is_scheduler_busy()):
        return jsonify({"success": False, "error": "已有任务正在运行，请等待或先停止"}), 409

    # 长时间操作（评分/重试/重评/全库重评）→ 后台异步执行
    if action in ("score_full", "score_auto", "score_run", "retry", "rescore", "rescan", "build_index"):
        result = process_mgr.start(action, allowed_async[action])
        status = 409 if (not result.get("success") and "已有任务" in str(result.get("error", ""))) else 200
        return jsonify(result), status
    
    # 短操作 → 同步执行
    result = run_command(allowed_async[action])
    return jsonify(result)

def _active_process_manager():
    """返回当前正在执行的进程管理器（定时任务优先），无则返回 None"""
    if scheduled_process_mgr.running:
        return scheduled_process_mgr
    if process_mgr.running:
        return process_mgr
    return None

@app.route("/api/action/stop", methods=["POST"])
def api_stop_action():
    """停止正在运行的任务（手动或定时）"""
    mgr = _active_process_manager()
    ok = mgr.stop() if mgr else False
    return jsonify({"success": ok, "message": "正在停止…" if ok else "没有运行中的任务"})

@app.route("/api/action/pause", methods=["POST"])
def api_pause_action():
    """暂停运行中的任务（挂起进程树，让出系统资源）"""
    mgr = _active_process_manager()
    if not mgr:
        return jsonify({"success": False, "error": "没有运行中的任务"})
    return jsonify(mgr.pause())

@app.route("/api/action/resume", methods=["POST"])
def api_resume_action():
    """恢复已暂停的任务"""
    mgr = _active_process_manager()
    if not mgr:
        return jsonify({"success": False, "error": "没有运行中的任务"})
    return jsonify(mgr.resume())

@app.route("/api/progress")
def api_get_progress():
    """获取实时进度（定时任务执行时同样可监控，source 标识来源）"""
    sched_status = scheduled_process_mgr.get_status()
    if sched_status.get("running"):
        sched_status["source"] = "scheduled"
        return jsonify(sched_status)
    status = process_mgr.get_status()
    status["source"] = "manual"
    return jsonify(status)

@app.route("/api/pending-count")
def api_get_pending_count():
    """获取待处理照片数量（断点续评用）"""
    return jsonify({"pending": process_mgr.get_pending_count()})

@app.route("/api/progress/output")
def api_get_progress_output():
    """获取实时输出"""
    lines = request.args.get("lines", 50, type=int)
    output = process_mgr.get_output(lines)
    return jsonify({"output": output, "running": process_mgr.running})

@app.route("/api/logs")
def api_get_logs():
    log_file = SCRIPT_DIR / "photopush.log"
    lines = []
    if log_file.exists():
        with open(log_file, "r", encoding="utf-8", errors="replace") as f:
            all_lines = f.readlines()
            lines = all_lines[-200:]  # 取最后200行
            lines.reverse()           # 倒序：最新在前
    return jsonify({"logs": "".join(lines), "total_lines": len(lines)})

# ─── 定时任务 API ──────────────────────────────────────────────

@app.route("/api/tasks", methods=["GET"])
def api_list_tasks():
    """获取所有定时任务"""
    tasks = load_tasks()
    # 为前端增加 next_run 等额外字段
    for task in tasks:
        task["next_run"] = compute_next_run(task)
        task["action_label"] = ACTION_LABELS.get(task.get("action", ""), "未知操作")
        task["action_icon"] = ACTION_ICONS.get(task.get("action", ""), "🔧")
    return jsonify({"tasks": tasks, "available_actions": [
        {"id": k, "label": ACTION_LABELS.get(k, k), "icon": ACTION_ICONS.get(k, "🔧")}
        for k in ACTION_MAP
    ]})

@app.route("/api/tasks", methods=["POST"])
def api_create_task():
    """创建定时任务"""
    try:
        data = request.get_json()
        if not data:
            return jsonify({"success": False, "error": "无效的请求数据"}), 400
        
        tasks = load_tasks()
        
        # 生成 ID
        import uuid
        task_id = data.get("id") or f"task_{uuid.uuid4().hex[:8]}"
        
        # 检查 ID 唯一性
        if any(t["id"] == task_id for t in tasks):
            return jsonify({"success": False, "error": f"任务ID已存在: {task_id}"}), 400
        
        task = {
            "id": task_id,
            "name": data.get("name", "未命名任务"),
            "description": data.get("description", ""),
            "action": data.get("action", "score_stats"),
            "schedule_type": data.get("schedule_type", "cron"),
            "cron": data.get("cron", "0 6 * * *"),
            "interval_seconds": int(data.get("interval_seconds", 86400)),
            "run_at": data.get("run_at", ""),
            "device": data.get("device", ""),
            "enabled": data.get("enabled", True),
            "created_at": datetime.now().isoformat(),
            "last_run": None,
        }
        
        tasks.append(task)
        save_tasks(tasks)
        
        # 重新加载调度器
        if task["enabled"]:
            scheduler.add_task(task)
        
        return jsonify({"success": True, "message": "任务已创建", "task": task})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/tasks/<task_id>", methods=["PUT"])
def api_update_task(task_id):
    """更新定时任务"""
    try:
        data = request.get_json()
        tasks = load_tasks()
        
        found = False
        for i, t in enumerate(tasks):
            if t["id"] == task_id:
                # 更新字段
                for key in ["name", "description", "action", "schedule_type",
                           "cron", "interval_seconds", "run_at", "device", "enabled"]:
                    if key in data:
                        t[key] = data[key]
                found = True
                break
        
        if not found:
            return jsonify({"success": False, "error": "任务不存在"}), 404
        
        save_tasks(tasks)
        
        # 重新加载调度器
        scheduler.reload_all()
        
        return jsonify({"success": True, "message": "任务已更新"})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/tasks/<task_id>", methods=["DELETE"])
def api_delete_task(task_id):
    """删除定时任务"""
    tasks = load_tasks()
    before = len(tasks)
    tasks = [t for t in tasks if t["id"] != task_id]
    
    if len(tasks) == before:
        return jsonify({"success": False, "error": "任务不存在"}), 404
    
    save_tasks(tasks)
    scheduler.reload_all()
    
    return jsonify({"success": True, "message": "任务已删除"})

@app.route("/api/tasks/<task_id>/toggle", methods=["POST"])
def api_toggle_task(task_id):
    """启用/禁用定时任务"""
    tasks = load_tasks()
    for t in tasks:
        if t["id"] == task_id:
            t["enabled"] = not t.get("enabled", True)
            save_tasks(tasks)
            scheduler.reload_all()
            return jsonify({
                "success": True,
                "enabled": t["enabled"],
                "message": "已启用" if t["enabled"] else "已禁用"
            })
    
    return jsonify({"success": False, "error": "任务不存在"}), 404

# ─── 已评分照片 API ────────────────────────────────────────────

@app.route("/api/scored-photos")
def api_scored_photos():
    """已评分照片列表，支持排序和筛选"""
    from config_module import normalize_scene
    cfg = load_config()
    db_path = Path(cfg.get("paths", {}).get("score_db", ""))
    
    if not db_path.exists():
        return jsonify({"photos": [], "total": 0, "scenes": [], "years": []})
    
    try:
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        
        # ── 参数 ────────────────────────────────────────────
        sort = request.args.get("sort", "scored_at_desc")
        min_score = request.args.get("min_score", type=float)
        max_score = request.args.get("max_score", type=float)
        scene = request.args.get("scene", "")
        year = request.args.get("year", "").strip()
        if not re.match(r"^\d{4}$", year or ""):
            year = ""
        search = request.args.get("search", "").strip()
        limit = min(request.args.get("limit", 50, type=int), 200)
        offset = request.args.get("offset", 0, type=int)

        # ── WHERE 条件 ─────────────────────────────────────
        where = ["vlm_done = 1"]
        params = []
        if min_score is not None:
            where.append("vlm_score >= ?")
            params.append(min_score)
        if max_score is not None:
            where.append("vlm_score <= ?")
            params.append(max_score)
        if scene:
            # 英文枚举筛选同时兼容老数据中文场景值
            scene_aliases = {
                "landscape": ["风景", "风光", "自然"], "portrait": ["人物", "人像"],
                "food": ["美食", "食物"], "pet": ["宠物", "动物"],
                "architecture": ["建筑"], "night": ["夜景", "夜晚", "夜间"],
                "document": ["文档", "资料", "屏幕"], "other": ["其他", "其它"],
            }
            norm_scene = normalize_scene(scene, default=scene)
            vals = [norm_scene, scene] + scene_aliases.get(norm_scene, [])
            vals = list(dict.fromkeys(vals))
            where.append("vlm_scene IN (" + ",".join(["?"] * len(vals)) + ")")
            params.extend(vals)
        if year:
            where.append("substr(shoot_date, 1, 4) = ?")
            params.append(year)
        if search:
            where.append("(file_name LIKE ? OR vlm_desc LIKE ? OR vlm_tags LIKE ?)")
            kw = f"%{search}%"
            params.extend([kw, kw, kw])
        
        where_sql = " AND ".join(where)
        
        # ── ORDER BY ────────────────────────────────────────
        sort_map = {
            "score_desc": "vlm_score DESC",
            "score_asc": "vlm_score ASC",
            "date_desc": "CASE WHEN shoot_date IS NULL THEN 1 ELSE 0 END, shoot_date DESC",
            "date_asc": "CASE WHEN shoot_date IS NULL THEN 1 ELSE 0 END, shoot_date ASC",
            "scored_at_desc": "CASE WHEN scored_at IS NULL THEN 1 ELSE 0 END, scored_at DESC",
            "scored_at_asc": "CASE WHEN scored_at IS NULL THEN 1 ELSE 0 END, scored_at ASC",
        }
        order_by = sort_map.get(sort, "scored_at DESC")
        
        # ── 查询总数 ────────────────────────────────────────
        try:
            total = conn.execute(
                f"SELECT COUNT(*) FROM photo_scores WHERE {where_sql}", params
            ).fetchone()[0]

            # ── 查询数据 ────────────────────────────────────────
            rows = conn.execute(
                f"SELECT * FROM photo_scores WHERE {where_sql} ORDER BY {order_by} LIMIT ? OFFSET ?",
                params + [limit, offset]
            ).fetchall()

            # ── 可用场景列表（归一化为英文枚举，供前端显示中文） ──
            scenes_raw = conn.execute(
                "SELECT DISTINCT vlm_scene FROM photo_scores WHERE vlm_done = 1 AND vlm_scene IS NOT NULL AND vlm_scene != '' ORDER BY vlm_scene"
            ).fetchall()

            # ── 可用拍摄年份列表（供前端年份筛选使用） ────────────
            years_raw = conn.execute(
                "SELECT DISTINCT substr(shoot_date, 1, 4) AS y FROM photo_scores "
                "WHERE vlm_done = 1 AND shoot_date IS NOT NULL AND length(shoot_date) >= 4 "
                "AND substr(shoot_date, 1, 4) GLOB '[0-9][0-9][0-9][0-9]' ORDER BY y DESC"
            ).fetchall()
        finally:
            conn.close()
        scenes = sorted({normalize_scene(r[0], default="other") for r in scenes_raw if r[0]})
        years = [r[0] for r in years_raw]
        
        photos = []
        for r in rows:
            keys = set(r.keys())
            def _col(name, default=""):
                return r[name] if name in keys and r[name] is not None else default
            raw_scene = _col("vlm_scene", "")
            photos.append({
                "file_hash": r["file_hash"],
                "file_name": r["file_name"],
                "file_path": r["file_path"],
                "score": r["vlm_score"],
                "scene": normalize_scene(raw_scene, default="") if raw_scene else "",
                "scene_raw": raw_scene,
                "description": r["vlm_desc"] or "",
                "tags": r["vlm_tags"] or "",
                "highlights": _col("vlm_highlights", ""),
                "issues": _col("vlm_issues", ""),
                "shoot_date": r["shoot_date"] or "",
                "scored_at": r["scored_at"] or "",
                # v1.5.8 新字段（老记录缺失时为 None/空，前端优雅降级）
                "classification": _col("vlm_final_class", "") or _col("vlm_class", ""),
                "pre_classification": _col("vlm_class", ""),
                "class_reason": _col("vlm_class_reason", ""),
                "emotion": r["vlm_emotion"] if "vlm_emotion" in keys else None,
                "content": r["vlm_content"] if "vlm_content" in keys else None,
                "composition": r["vlm_composition"] if "vlm_composition" in keys else None,
                "lighting": r["vlm_lighting"] if "vlm_lighting" in keys else None,
                "subject": _col("vlm_subject", ""),
                "shot": _col("vlm_shot", ""),
                "memory": _col("vlm_memory", ""),
                "model": _col("vlm_model", ""),
                "class_model": _col("vlm_class_model", ""),
                "class_at": _col("vlm_class_at", ""),
                "severe": bool(_col("vlm_severe", 0)),
            })
        
        return jsonify({"photos": photos, "total": total, "scenes": scenes, "years": years})
    except Exception as e:
        return jsonify({"photos": [], "total": 0, "scenes": [], "years": [], "error": str(e)}), 500

@app.route("/api/photo/thumb")
def api_photo_thumb():
    """按文件哈希返回照片缩略图。

    仅允许数据库中已登记的路径（防路径穿越），缩略图实时生成并缓存 24h。
    """
    from io import BytesIO
    fhash = (request.args.get("hash") or "").strip()
    if not fhash:
        return ("missing hash", 400)

    # 可选尺寸参数：默认 320（保持旧行为），安全夹紧到 160..1024
    raw_size = (request.args.get("size") or "").strip()
    try:
        thumb_size = int(raw_size) if raw_size else 320
    except (TypeError, ValueError):
        thumb_size = 320
    if thumb_size < 160:
        thumb_size = 160
    elif thumb_size > 1024:
        thumb_size = 1024

    cfg = load_config()
    db_path = Path(cfg.get("paths", {}).get("score_db", ""))
    if not db_path.exists():
        return ("db not found", 404)

    conn = sqlite3.connect(str(db_path), timeout=10)
    try:
        row = conn.execute(
            "SELECT file_path FROM photo_scores WHERE file_hash = ?", (fhash,)
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return ("not found", 404)

    # 相对路径拼接 photo_dir（与评分流程保持一致）
    path = row[0]
    if path and not os.path.isabs(path):
        path = os.path.normpath(os.path.join(cfg.get("paths", {}).get("photo_dir", ""), path))
    if not os.path.isfile(path):
        return ("file missing", 404)

    try:
        from PIL import Image
        from orientation import exif_transpose
        img = Image.open(path)
        # 与推送流程一致：按 EXIF 方向转正后再出缩略图，竖拍照片不倒置
        img, _, _ = exif_transpose(img, logger=app.logger, label=os.path.basename(path))
        img = img.convert("RGB")
        img.thumbnail((thumb_size, thumb_size))
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=75, optimize=True)
    except Exception:
        return ("thumbnail error", 500)

    resp = app.response_class(buf.getvalue(), mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "public, max-age=86400"
    return resp

@app.route("/api/today-push/thumb")
def api_today_push_thumb():
    """返回照片实际推送到设备的处理画面（裁切 / 缩放 / 水印后），供「今日推送」确认取景范围。

    优先读取 push.py 推送时缓存的 DATA_DIR/pushed_cache/<md5(rel_path)>.jpg（即实际发送的图片）；
    旧历史记录没有缓存时，按当前智能裁切规则即时生成同样的 4:3 取景画面（不含水印）作为兜底。
    """
    from io import BytesIO
    from config_module import normalize_path as _norm, pushed_cache_file

    rel = _norm(str(request.args.get("rel_path") or "").strip())
    if not rel:
        return ("missing rel_path", 400)
    if rel.startswith("/") or ".." in rel.split("/") or ":" in rel:
        return ("bad rel_path", 400)
    rel = rel.lstrip("/")

    cache = pushed_cache_file(rel)
    if cache.is_file():
        try:
            data = cache.read_bytes()
        except Exception:
            data = b""
        if data:
            resp = app.response_class(data, mimetype="image/jpeg")
            resp.headers["Cache-Control"] = "public, max-age=86400"
            return resp

    cfg = load_config()
    photo_dir = cfg.get("paths", {}).get("photo_dir", "")
    if not photo_dir:
        return ("photo dir missing", 404)
    abs_path = os.path.normpath(os.path.join(photo_dir, rel))
    try:
        root = os.path.realpath(photo_dir)
        real = os.path.realpath(abs_path)
        if os.path.commonpath([root, real]) != root or not os.path.isfile(real):
            return ("file missing", 404)
    except Exception:
        return ("file missing", 404)

    try:
        from PIL import Image
        from orientation import exif_transpose
        ip = cfg.get("image_processing", {}) or {}
        out_w = int(ip.get("output_width", 400) or 400)
        out_h = int(ip.get("output_height", 300) or 300)
        img = Image.open(real)
        img, _, _ = exif_transpose(img, logger=app.logger, label=os.path.basename(real))
        if img.mode not in ("RGB",):
            img = img.convert("RGB")

        img_w, img_h = img.size
        target_ratio = float(out_w) / float(out_h)
        left, top = 0, 0
        new_w, new_h = img_w, img_h
        try:
            import smart_crop
            enabled = ip.get("smart_crop", True)
            if isinstance(enabled, str):
                enabled = enabled.strip().lower() not in ("0", "false", "no", "off", "")
            if enabled:
                faces = smart_crop.detect_faces(img, cfg=ip)
                pos = None
                try:
                    db_path = Path(cfg.get("paths", {}).get("score_db", ""))
                    if db_path.exists():
                        conn = sqlite3.connect(str(db_path), timeout=5)
                        try:
                            row = conn.execute(
                                "SELECT vlm_subject_pos FROM photo_scores "
                                "WHERE (file_path = ? OR file_name = ?) "
                                "AND vlm_subject_pos IS NOT NULL AND vlm_subject_pos != '' LIMIT 1",
                                (rel, os.path.basename(rel))).fetchone()
                        finally:
                            conn.close()
                        if row and row[0]:
                            pos = smart_crop.parse_subject_pos(row[0])
                except Exception:
                    pos = None
                plan = smart_crop.compute_crop_plan(
                    img_w, img_h, out_w, out_h,
                    faces=faces, vlm_subject_pos=pos, cfg=ip)
                left, top = int(plan["left"]), int(plan["top"])
                new_w, new_h = int(plan["width"]), int(plan["height"])
            else:
                if img_w / img_h > target_ratio:
                    new_w = int(img_h * target_ratio)
                    left = (img_w - new_w) // 2
                elif img_w / img_h < target_ratio:
                    new_h = int(img_w / target_ratio)
                    top = (img_h - new_h) // 2
        except Exception:
            if img_w / img_h > target_ratio:
                new_w = int(img_h * target_ratio)
                left = (img_w - new_w) // 2
            elif img_w / img_h < target_ratio:
                new_h = int(img_w / target_ratio)
                top = (img_h - new_h) // 2

        img = img.crop((left, top, left + new_w, top + new_h)).resize(
            (out_w, out_h), Image.LANCZOS)
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=80, optimize=True)
    except Exception:
        return ("thumbnail error", 500)

    resp = app.response_class(buf.getvalue(), mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "public, max-age=86400"
    return resp

@app.route("/api/today-push")
def api_today_push():
    """指定日期（默认今日）推送的照片及其 AI 识别信息（供面板"今日推送"卡片展示）。

    数据源：data/push_history.json（push.py 推送后写入，含失败记录），
    再按相对路径/文件名反查 photo_scores 表补全评分、场景、描述、标签。
    可选参数 date=YYYY-MM-DD 回看历史日期；响应附带可用日期列表 dates。
    """
    from config_module import normalize_path as _norm, to_relative as _to_rel

    cfg = load_config()
    photo_dir = cfg.get("paths", {}).get("photo_dir", "")
    db_path = Path(cfg.get("paths", {}).get("score_db", ""))
    today = datetime.now().strftime("%Y-%m-%d")

    date_arg = (request.args.get("date") or "").strip()
    if not date_arg:
        target_date = today
    elif re.match(r"^\d{4}-\d{2}-\d{2}$", date_arg):
        target_date = date_arg
    else:
        return jsonify({"date": today, "today": today, "dates": [], "items": [],
                        "error": "日期格式应为 YYYY-MM-DD"}), 400

    hist_file = Path(os.environ.get("DATA_DIR", SCRIPT_DIR / "data")) / "push_history.json"
    todays = []
    dates = []
    if hist_file.exists():
        try:
            entries = json.loads(hist_file.read_text(encoding="utf-8"))
            if isinstance(entries, list):
                todays = [e for e in entries
                          if isinstance(e, dict) and str(e.get("ts", "")).startswith(target_date)]
                date_set = set()
                for e in entries:
                    if not isinstance(e, dict):
                        continue
                    ts = str(e.get("ts", ""))[:10]
                    if re.match(r"^\d{4}-\d{2}-\d{2}$", ts):
                        date_set.add(ts)
                dates = sorted(date_set, reverse=True)[:30]
        except Exception as e:
            return jsonify({"date": target_date, "today": today, "dates": [], "items": [],
                            "error": f"推送历史读取失败: {e}"}), 500

    # 反查评分库：相对路径索引 + 文件名兜底（与 push.py 的匹配策略一致）
    by_rel, by_name = {}, {}
    if db_path.exists() and todays:
        try:
            conn = sqlite3.connect(str(db_path), timeout=10)
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    "SELECT file_hash, file_name, file_path, vlm_score, vlm_scene, "
                    "vlm_desc, vlm_tags, vlm_highlights, shoot_date "
                    "FROM photo_scores WHERE vlm_done = 1"
                ).fetchall()
            finally:
                conn.close()
            for r in rows:
                rel = _norm(_to_rel(r["file_path"] or "", photo_dir))
                by_rel.setdefault(rel, r)
                if r["file_name"]:
                    by_name.setdefault(r["file_name"], r)
        except Exception as e:
            app.logger.error(f"/api/today-push 查询评分库失败: {e}")

    items = []
    # 最新在前：按时间戳倒序（同一秒内保持后写入的在前）
    ordered = sorted(reversed(todays), key=lambda x: str(x.get("ts", "")), reverse=True)
    for e in ordered:
        rel = _norm(e.get("rel_path") or "")
        row = by_rel.get(rel) or by_name.get(os.path.basename(rel))
        items.append({
            "ts": e.get("ts", ""),
            "device": e.get("device", ""),
            "shoot_date": e.get("shoot_date") or ((row["shoot_date"] if row else "") or ""),
            "matched": bool(row),
            "file_hash": row["file_hash"] if row else "",
            "file_name": row["file_name"] if row else os.path.basename(rel),
            "score": row["vlm_score"] if row else None,
            "scene": ((row["vlm_scene"] if row else "") or ""),
            "description": ((row["vlm_desc"] if row else "") or ""),
            "tags": ((row["vlm_tags"] if row else "") or ""),
            "highlights": ((row["vlm_highlights"] if row else "") or ""),
            "mode": str(e.get("mode", "") or ""),
            "batch_id": str(e.get("batch_id", "") or ""),
            "rel_path": rel,
            "success": bool(e.get("success", True)),
            "error": str(e.get("error", "") or ""),
        })

    return jsonify({"date": target_date, "today": today, "dates": dates, "items": items})

@app.route("/api/push/retry", methods=["POST"])
def api_push_retry():
    """重试一条失败的推送：把指定照片重新推送到指定设备（同步等待结果）"""
    if _active_process_manager() is not None:
        return jsonify({"success": False, "error": "有任务正在运行，请稍后再重试"}), 409

    data = request.get_json(silent=True) or {}
    device = str(data.get("device") or "").strip()
    rel_path = str(data.get("rel_path") or "").strip()
    if not device or not rel_path:
        return jsonify({"success": False, "error": "缺少设备或照片路径"}), 400

    cmd = [sys.executable, "push.py", "push-photo", "--device", device, "--rel-path", rel_path]
    try:
        result = subprocess.run(
            cmd, cwd=str(SCRIPT_DIR), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=90,
            env=_subprocess_env(),
        )
    except subprocess.TimeoutExpired:
        return jsonify({"success": False, "error": "重试超时，请查看日志"}), 504
    except Exception as e:
        return jsonify({"success": False, "error": f"重试失败: {e}"}), 500

    if result.returncode == 0:
        return jsonify({"success": True, "message": "已重新推送"})

    tail = (result.stderr or result.stdout or "").strip().splitlines()
    detail = tail[-1][-200:] if tail else ""
    app.logger.error(f"推送重试失败: device={device} rel_path={rel_path} detail={detail}")
    return jsonify({
        "success": False,
        "error": "重试失败，请查看日志",
        "detail": detail,
    })


# ─── 健康检查 API ──────────────────────────────────────────────

@app.route("/api/health")
def api_health():
    """完整健康检查 + 环境信息"""
    results, cfg = run_health_check(auto_fix=False)
    return jsonify({"success": True, "data": results})

@app.route("/api/health/fix", methods=["POST"])
def api_health_fix():
    """运行自动修复（安装依赖、启动 Ollama、拉模型、创建目录）"""
    results, cfg = run_health_check(auto_fix=True)
    return jsonify({"success": True, "data": results})

@app.route("/api/health/pull-model", methods=["POST"])
def api_pull_model():
    """拉取 Ollama 模型（兼容旧路径 /api/health/pull-model）

    原先走 health.try_pull_model 依赖 ollama 命令行，而 webui 容器内没有该
    命令，必然失败；改为统一走 HTTP API 的后台拉取，与启动自检同一套逻辑。
    """
    cfg = load_config()
    started = start_autopull(reason="健康检查")
    if not started and not _autopull_state["running"]:
        # 连启动都失败（极少见），退回同步拉取路径
        from webui.health import try_pull_model
        return jsonify({"success": try_pull_model(cfg)})
    return jsonify({"success": True, "running": _autopull_state["running"],
                    "message": "拉取任务已在进行中" if not started else "已开始后台拉取"})

@app.route("/api/health/restart-ollama", methods=["POST"])
def api_restart_ollama():
    """尝试重启 Ollama"""
    from webui.health import try_start_ollama, check_ollama
    cfg = load_config()
    try_start_ollama(cfg)
    ostatus = check_ollama(cfg)
    return jsonify({
        "success": ostatus["running"],
        "running": ostatus["running"],
        "error": ostatus.get("error", ""),
    })

# ─── 初始化引导 API ──────────────────────────────────────────

def _is_docker_default_path(path):
    """判断路径是否仍为 Docker 默认值（未初始化）"""
    if not path:
        return True
    # 仅检查完全为空或明显是占位符的路径
    # /photos 是 Docker 挂载的有效路径，不应视为未初始化
    placeholder_patterns = ["", "/app/", "/mnt/"]
    return any(path == p or path.startswith(p) for p in placeholder_patterns if p)

@app.route("/api/setup/status")
def api_setup_status():
    """检查系统是否需要初始化引导，返回环境变量和当前配置状态"""
    cfg = load_config()
    paths = cfg.get("paths", {})
    photo_dir = paths.get("photo_dir", "")
    index_file = paths.get("index_file", "")

    need_setup = False
    reasons = []

    # 1. 检查 photo_dir 是否已配置
    if _is_docker_default_path(photo_dir):
        need_setup = True
        reasons.append("照片目录未配置")

    # 2. 检查是否有定时任务
    from webui.scheduler import load_tasks
    tasks = load_tasks()
    if not tasks:
        need_setup = True
        reasons.append("定时任务未配置")

    # 索引文件不存在不算初始化未完成，用户可以在主界面手动建立索引
    index_ok = index_file and Path(index_file).exists() and Path(index_file).stat().st_size > 0

    # 检测环境变量
    env_config = {
        "photo_dir": os.environ.get("PHOTO_DIR", ""),
        "ollama_url": os.environ.get("OLLAMA_BASE_URL", ""),
        "ollama_model": os.environ.get("OLLAMA_MODEL", ""),
        "api_key": os.environ.get("API_KEY", ""),
        "device_mac": os.environ.get("DEVICE_MAC", ""),
        "data_dir": os.environ.get("DATA_DIR", ""),
    }

    # 检测可用的照片目录
    detected_photo_dir = ""
    if env_config["photo_dir"]:
        detected_photo_dir = env_config["photo_dir"]
    else:
        # 自动检测常见照片目录
        from webui.health import check_photo_dir
        pd_result = check_photo_dir(cfg)
        if pd_result["exists"]:
            detected_photo_dir = pd_result["path"]

    # 检测 Ollama 状态
    ollama_status = check_ollama()

    return jsonify({
        "need_setup": need_setup,
        "reasons": reasons,
        "photo_dir": photo_dir,
        "detected_photo_dir": detected_photo_dir,
        "index_ok": index_ok,
        "tasks_count": len(tasks),
        "env_config": env_config,
        "ollama_running": ollama_status.get("running", False),
        "ollama_models": ollama_status.get("models", []),
    })

@app.route("/api/setup/apply", methods=["POST"])
def api_setup_apply():
    """执行初始化：保存配置、建立索引、创建默认定时任务"""
    results = {"photo_dir": "", "ollama": False, "push": False, "index": False, "tasks": [], "errors": []}

    try:
        data = request.get_json() or {}
        photo_dir = data.get("photo_dir", "")

        # 自动检测照片目录
        if not photo_dir:
            from webui.health import check_photo_dir
            pd_result = check_photo_dir(load_config())
            if pd_result["exists"]:
                photo_dir = pd_result["path"]
            else:
                photo_dir = os.environ.get("USERPROFILE", "") + "\\Pictures"

        # Docker 环境：将用户输入的路径映射到容器内挂载点 /photos
        if Path("/photos").exists() and not photo_dir.startswith("/photos"):
            photo_dir = "/photos"
            print(f"  🐳 Docker 环境: 使用容器内挂载路径 /photos")

        # 加载当前配置
        cfg = load_config()

        # 1. 保存照片目录配置
        cfg.setdefault("paths", {})["photo_dir"] = photo_dir
        cfg["paths"]["project_dir"] = str(SCRIPT_DIR / "data")
        cfg["paths"]["index_file"] = str(SCRIPT_DIR / "data" / "zectrix_photo_index.txt")
        cfg["paths"]["score_db"] = str(SCRIPT_DIR / "data" / "zectrix_scores.sqlite")
        results["photo_dir"] = photo_dir
        print(f"  ✅ 照片目录: {photo_dir}")

        # 2. 保存 Ollama 配置
        ollama_url = data.get("ollama_url", "")
        ollama_model = data.get("ollama_model", "")
        if ollama_url:
            cfg.setdefault("ollama", {})["base_url"] = ollama_url
            print(f"  ✅ Ollama 地址: {ollama_url}")
        if ollama_model:
            cfg.setdefault("ollama", {})["model"] = ollama_model
            print(f"  ✅ AI 模型: {ollama_model}")
        results["ollama"] = bool(ollama_url or ollama_model)

        # 3. 保存推送配置
        device_mac = data.get("device_mac", "")
        api_key = data.get("api_key", "")
        if device_mac or api_key:
            cfg.setdefault("push_settings", {})
            if device_mac:
                cfg["push_settings"]["device_mac"] = device_mac
            if api_key:
                cfg["push_settings"]["api_key"] = api_key

            # 同步到 devices[0]
            devices = cfg.get("devices", [])
            if devices:
                if device_mac:
                    devices[0]["device_mac"] = device_mac
                if api_key:
                    devices[0]["api_key"] = api_key
            else:
                cfg["devices"] = [{
                    "name": "我的 Note4",
                    "device_mac": device_mac,
                    "api_key": api_key,
                    "dither": True,
                    "page_id": 1,
                    "api_base": DEFAULT_API_BASE
                }]
            sync_push_settings(cfg)
            results["push"] = True
            print(f"  ✅ 推送配置已保存")

        # 应用环境变量覆盖
        from config_module import _apply_env_overrides
        _apply_env_overrides(cfg)

        # 保存配置
        _save_config(cfg)

        # 4. 建立索引（如果勾选）
        if data.get("build_index", True):
            from webui.health import ensure_index
            index_ok = ensure_index(cfg)
            results["index"] = index_ok

        # 5. 创建默认定时任务
        if data.get("create_tasks", True):
            import uuid
            from webui.scheduler import load_tasks, save_tasks
            tasks = load_tasks()

            # 检查是否已存在同名任务
            existing_names = {t.get("name") for t in tasks}
            default_tasks = []

            if "增量评分" not in existing_names and "每日增量评分" not in existing_names:
                default_tasks.append({
                    "id": f"task_{uuid.uuid4().hex[:8]}",
                    "name": "增量评分",
                    "action": "score_auto",
                    "schedule_type": "interval",
                    "interval_seconds": 1800,
                    "enabled": True,
                    "description": "每30分钟：增量建索引 + AI评分（上一轮未结束自动跳过）",
                    "created_at": datetime.now().isoformat(),
                    "last_run": None,
                })

            if "每日推送" not in existing_names:
                default_tasks.append({
                    "id": f"task_{uuid.uuid4().hex[:8]}",
                    "name": "每日推送",
                    "action": "push_push",
                    "schedule_type": "cron",
                    "cron": "0 8 * * *",
                    "enabled": True,
                    "description": "每天早上8点：选片推送至 Note4",
                    "created_at": datetime.now().isoformat(),
                    "last_run": None,
                })

            if "同步索引" not in existing_names and not any(t.get("action") == "build_index" for t in tasks):
                default_tasks.append({
                    "id": f"task_{uuid.uuid4().hex[:8]}",
                    "name": "同步索引",
                    "action": "build_index",
                    "schedule_type": "interval",
                    "interval_seconds": 3600,
                    "enabled": True,
                    "description": "每小时：重新扫描照片目录，同步索引与评分库（自动移除已删除照片）",
                    "created_at": datetime.now().isoformat(),
                    "last_run": None,
                })

            if default_tasks:
                tasks.extend(default_tasks)
                save_tasks(tasks)
                if scheduler.running:
                    scheduler.reload_all()
                results["tasks"] = [t["name"] for t in default_tasks]
                print(f"  ✅ 已创建 {len(default_tasks)} 个定时任务")

        return jsonify({"success": True, "results": results})

    except Exception as e:
        print(f"❌ 初始化失败: {e}")
        return jsonify({"success": False, "error": str(e)}), 500

# ─── 启动 ──────────────────────────────────────────────────────

def migrate_legacy_default_tasks():
    """v1.3.2 迁移：旧版默认任务「每日增量评分」（每天3点）改为每30分钟一次。

    仅匹配未改动过的原始默认签名（cron=0 3 * * *）；
    用户已手动调整过频率或改名的任务保持原样。
    """
    from webui.scheduler import load_tasks, save_tasks
    tasks = load_tasks()
    changed = False
    for t in tasks:
        if (t.get("name") == "每日增量评分"
                and t.get("action") == "score_full"
                and t.get("schedule_type") == "cron"
                and t.get("cron") == "0 3 * * *"):
            t["name"] = "增量评分"
            t["action"] = "score_auto"
            t["schedule_type"] = "interval"
            t["interval_seconds"] = 1800
            t.pop("cron", None)
            t["description"] = "每30分钟：增量建索引 + AI评分（上一轮未结束自动跳过）"
            changed = True
    if changed:
        save_tasks(tasks)
    return changed


def ensure_hourly_index_task():
    """确保存在「同步索引」定时任务：每小时重新扫描照片目录，
    同步索引与评分库（自动移除已删除照片的记录），防止推送时查无此项。

    已有任意 build_index 任务（含禁用状态）时不重复创建；
    若需永久移除请用「禁用」而非删除（删除后下次启动会自动补建）。
    """
    from webui.scheduler import load_tasks, save_tasks
    tasks = load_tasks()
    if any(t.get("action") == "build_index" for t in tasks):
        return False

    import uuid
    tasks.append({
        "id": f"task_{uuid.uuid4().hex[:8]}",
        "name": "同步索引",
        "action": "build_index",
        "schedule_type": "interval",
        "interval_seconds": 3600,
        "enabled": True,
        "description": "每小时：重新扫描照片目录，同步索引与评分库（自动移除已删除照片）",
        "created_at": datetime.now().isoformat(),
        "last_run": None,
    })
    save_tasks(tasks)
    return True


if __name__ == "__main__":
    # 如果配置文件是目录，删除它
    if CONFIG_FILE.exists() and CONFIG_FILE.is_dir():
        import shutil
        shutil.rmtree(CONFIG_FILE)
        print(f"  🗑️ 已删除目录: {CONFIG_FILE}")

    # 自动创建配置文件（如果不存在）
    if not CONFIG_FILE.exists():
        print("  📝 首次启动，自动创建配置文件...")
        _load_config_full(auto_create=True)
        print(f"   配置文件已创建: {CONFIG_FILE}")

    # 启动时同步配置：环境变量覆盖 + 自动迁移，修正旧配置中的过时值
    try:
        _cfg = _load_config_full(auto_create=False)
        _save_config(_cfg)
    except Exception:
        pass

    # 自动创建默认定时任务（如果不存在）
    if not TASKS_FILE.exists():
        print("  📋 首次启动，自动创建默认定时任务...")
        import uuid
        from webui.scheduler import save_tasks
        default_tasks = [
            {
                "id": f"task_{uuid.uuid4().hex[:8]}",
                "name": "每日增量评分",
                "action": "score_auto",
                "schedule_type": "cron",
                "cron": "0 3 * * *",
                "enabled": True,
                "description": "每天凌晨3点：增量建索引 + AI评分",
                "created_at": datetime.now().isoformat(),
                "last_run": None,
            },
            {
                "id": f"task_{uuid.uuid4().hex[:8]}",
                "name": "每日推送",
                "action": "push_push",
                "schedule_type": "cron",
                "cron": "0 8 * * *",
                "enabled": True,
                "description": "每天早上8点：选片推送至 Note4",
                "created_at": datetime.now().isoformat(),
                "last_run": None,
            },
        ]
        save_tasks(default_tasks)
        print(f"   已创建 {len(default_tasks)} 个定时任务")

    # 启动调度器（BackgroundScheduler 需在 __main__ 中启动）
    # 迁移旧版默认定时任务（每日3点 -> 每30分钟），需在调度器加载任务前执行
    try:
        if migrate_legacy_default_tasks():
            print("  🔄 已迁移默认定时任务: 每日增量评分 -> 增量评分（每30分钟）")
    except Exception as e:
        print(f"  ⚠️ 定时任务迁移失败: {e}")

    # 确保存在每小时同步索引任务（照片增删后自动同步索引与评分库）
    try:
        if ensure_hourly_index_task():
            print("  ✅ 已创建定时任务: 同步索引（每小时）")
    except Exception as e:
        print(f"  ⚠️ 创建同步索引任务失败: {e}")

    # 定时任务与手动任务互斥：调度器触发前检查手动任务状态
    scheduler.set_busy_checker(lambda: process_mgr.running)
    scheduler.start()

    # 暂停功能依赖 psutil：缺失时后台自动安装（不阻塞启动）
    ensure_psutil_async()

    port = int(os.environ.get("WEBUI_PORT", 5000))
    host = os.environ.get("WEBUI_HOST", "0.0.0.0")
    print(f"🌐 记忆相册 Web 管理后台启动: http://0.0.0.0:{port}")
    print(f"   配置文件: {CONFIG_FILE}")
    print(f"   数据库: {DB_PATH}")
    print(f"   定时任务: {TASKS_FILE}")

    # 检查 Ollama 连接 + 模型可用性（缺失则后台自动拉取，无需人工干预）
    print("  🔍 检查 Ollama ...", end=" ", flush=True)
    ostatus = check_ollama()
    _model_now = _autopull_resolve()[1]
    if ostatus["running"]:
        print("✅")
        if ostatus.get("model_loaded"):
            print(f"  📦 模型已就绪: {_model_now}")
            # 轻量预热放到后台线程，不阻塞 Web 启动
            threading.Thread(target=lambda: warmup_ollama(verbose=False), daemon=True).start()
        else:
            print(f"  📦 模型未安装，已在后台自动拉取: {_model_now}")
            print("     （拉取需几分钟，进度见仪表盘「Ollama 状态」卡片）")
            start_autopull(reason="启动")
    else:
        print(f"❌ ({ostatus.get('error', '未知错误')})")
        print("  ⚠️ 请确保 Ollama 已启动: ollama serve")
        # Ollama 可能还没就绪，后台线程会持续重试直到模型可用
        start_autopull(reason="启动")

    app.run(host=host, port=port, debug=False)
