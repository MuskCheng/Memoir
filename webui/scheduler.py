#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Memoir 定时任务调度引擎
基于 APScheduler，支持 cron、间隔、一次性任务
任务定义持久化到 JSON 文件
"""

import os
import sys
import json
import re
import sqlite3
import signal
import subprocess
import logging
import time
import threading
from pathlib import Path
from datetime import datetime, timezone

try:
    import psutil
except ImportError:
    psutil = None  # 暂停功能依赖 psutil；缺失时优雅降级并后台自动安装


def ensure_psutil_async():
    """psutil 缺失时后台静默安装（暂停功能依赖），装好后自动生效，不阻塞启动"""
    global psutil
    if psutil is not None:
        return

    def _install():
        global psutil
        try:
            log.info("📦 [暂停功能] psutil 未安装，后台自动安装中…")
            r = subprocess.run(
                [sys.executable, "-m", "pip", "install", "--user", "psutil>=5.9.0"],
                capture_output=True, text=True, timeout=180,
                encoding="utf-8", errors="replace",
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            )
            if r.returncode == 0:
                import importlib
                psutil = importlib.import_module("psutil")
                log.info("✅ [暂停功能] psutil 安装完成，暂停/恢复已可用")
            else:
                log.warning("⚠️ [暂停功能] psutil 自动安装失败，请手动执行: pip install psutil")
        except Exception as e:
            log.warning(f"⚠️ [暂停功能] psutil 自动安装失败: {e}（可手动执行: pip install psutil）")

    threading.Thread(target=_install, daemon=True).start()

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from apscheduler.triggers.date import DateTrigger

# ─── 路径 ──────────────────────────────────────────────────────
SCRIPT_DIR = Path(__file__).resolve().parent.parent
TASKS_FILE = Path(os.environ.get("DATA_DIR", SCRIPT_DIR / "data")) / "scheduled_tasks.json"

log = logging.getLogger("scheduler")

PYTHON_EXE = sys.executable

# ─── 长任务与并发互斥 ──────────────────────────────────────────
# 评分类任务可能持续数十小时，绝不能套用短超时（此前 600s 硬超时
# 会把进行中的评分强杀，表现为"跑一段时间就自动停止"）
LONG_ACTIONS = {"score_trial", "score_auto", "score_full", "score_run", "retry", "rescore", "rescan", "build_index", "export"}

# 依赖 Ollama 模型的动作：模型未就绪时跳过本次调度（启动时会自动拉取模型）
_MODEL_ACTIONS = {"score_auto", "score_full", "score_run", "retry", "rescore", "rescan"}
QUICK_TIMEOUT = 600  # 快速操作超时（秒）

# 全局互斥：同一时间只允许一个任务写入 SQLite（评分库不支持多写者并发）
_task_lock = threading.Lock()
_busy_checker = None  # 由 app.py 注入，用于检查手动任务是否正在运行


def set_busy_checker(fn):
    """注册手动任务运行状态检查回调（app.py 初始化时调用）"""
    global _busy_checker
    _busy_checker = fn


def is_scheduler_busy():
    """是否有定时任务正在执行"""
    return _task_lock.locked()

# ─── 任务定义 ──────────────────────────────────────────────────
ACTION_MAP = {
    "score_trial": [PYTHON_EXE, "score.py", "auto", "--limit", "10"],
    "score_auto": [PYTHON_EXE, "score.py", "auto"],
    "score_full": [PYTHON_EXE, "score.py", "auto", "--build-index", "--push"],
    "score_run": [PYTHON_EXE, "score.py", "run"],
    "score_stats": [PYTHON_EXE, "score.py", "stats"],
    "push_select": [PYTHON_EXE, "push.py", "select"],
    "push_push": [PYTHON_EXE, "push.py", "push"],
    "retry": [PYTHON_EXE, "score.py", "retry"],
    "rescore": [PYTHON_EXE, "score.py", "rescore"],
    "rescan": [PYTHON_EXE, "score.py", "rescan"],
    "export": None,  # 动态构建路径，见 app.py ProcessManager.start()
    "build_index": None,  # 动态构建，见 app.py ProcessManager.start()
}

ACTION_LABELS = {
    "score_trial": "AI评分（试跑10张）",
    "score_auto": "AI评分（全量）",
    "score_full": "建索引+AI评分（一键全流程）",
    "score_run": "增量评分（处理新增照片）",
    "score_stats": "查看统计",
    "push_select": "选片预览",
    "push_push": "选片并推送",
    "retry": "重试失败照片",
    "rescore": "补评语义字段（主体/景别/回忆价值）",
    "rescan": "一键重新扫描（全库重评·当前模型·三阶段流水线）",
    "export": "导出评分结果",
    "build_index": "建立索引",
}

ACTION_ICONS = {
    "score_auto": "🤖",
    "score_trial": "🧪",
    "score_full": "⚡",
    "score_run": "⏳",
    "score_stats": "📊",
    "push_select": "🎯",
    "push_push": "📡",
    "retry": "🔄",
    "rescore": "♻️",
    "rescan": "🔁",
    "export": "📤",
    "build_index": "📑",
}

# ─── 后台进程管理器（实时进度，手动/定时任务共用） ─────────────

class ProcessManager:
    """管理长时间运行的后台进程：实时进度解析、暂停/恢复/停止"""

    def __init__(self, db_path=None):
        self._lock = threading.Lock()
        self._start_lock = threading.Lock()
        self.db_path = db_path
        self.process = None
        self.running = False
        self.paused = False
        self.stopped_by_user = False
        self.returncode = None
        self.reset()

    def reset(self):
        """重置状态（如有旧进程则终止）"""
        if self.process and self.running:
            try:
                self.process.terminate()
                self.process.wait(timeout=5)
            except Exception:
                try:
                    self.process.kill()
                except Exception:
                    pass
        self.process = None
        self.running = False
        self.paused = False
        self.stopped_by_user = False
        self.returncode = None
        self.action = ""
        self.label = ""
        self.start_time = 0
        self.stdout_lines = []
        self.stderr_lines = []
        self.progress = {
            # 解析日志得到的进度
            "current": 0,
            "total": 0,
            "avg_time": 0,
            "elapsed_min": 0,
            "remaining_min": 0,
            "success": 0,
            "errors": 0,
            "percent": 0,
            "status_text": "空闲",
            "last_photo": "",
            "interrupted": False,
            # v1.5.8 三阶段流水线进度（预检/分类/深评）
            "stages": {
                "prescan_pass": 0, "prescan_excluded": 0,
                "class_landscape": 0, "class_portrait": 0,
                "class_other": 0, "class_uncertain": 0,
                "deep_done": 0, "deep_failed": 0,
            },
        }

    def _parse_progress(self, line):
        """从日志行解析进度"""
        p = self.progress.copy()

        # 任何非空行都表示进程在运行，更新状态文本
        line_stripped = line.strip()
        if line_stripped:
            if p["status_text"] in ("空闲", "启动中...", "⏸️ 已暂停（系统资源已让出）", "▶️ 已恢复运行"):
                p["status_text"] = line_stripped[:40]

        # 匹配: [1/5000] IMG_0001.jpg  (score.py)
        m = re.search(r'\[(\d+)/(\d+)\]', line)
        if m:
            p["current"] = int(m.group(1))
            p["total"] = int(m.group(2))
            if p["total"] > 0:
                p["percent"] = round(p["current"] / p["total"] * 100, 1)

        # 匹配: ⏳ 已处理 2000 张 (build_index.py)
        m = re.search(r'⏳\s*已处理\s*(\d+)\s*张', line)
        if m:
            p["current"] = int(m.group(1))
            p["status_text"] = f"索引中 ({p['current']} 张)"

        # 匹配: ⏹️ 中断退出 已处理 1500/5000 (score.py 中断)
        m = re.search(r'⏹️\s*中断退出\s*已处理\s*(\d+)/(\d+)', line)
        if m:
            p["current"] = int(m.group(1))
            p["total"] = int(m.group(2))
            p["percent"] = round(p["current"] / p["total"] * 100, 1) if p["total"] > 0 else 0
            p["interrupted"] = True
            p["status_text"] = f"⏹️ 中断于 {p['current']}/{p['total']}"

        # 匹配: 📄 索引已写入: ...（共 N 条）  (build_index.py 完成)
        m = re.search(r'共\s*(\d+)\s*条\)', line)
        if m:
            p["total"] = int(m.group(1))
            p["current"] = p["total"]
            p["percent"] = 100
            p["status_text"] = f"✅ 索引完成 ({p['total']} 张)"

        # 匹配: ✅ 7.5/10 | 描述 | 55.2s
        # 或:   ✅ 7.5/10 | 描述 | 四维 ... | 55.2s  (score.py 评分)
        m = re.search(
            r'✅\s+[\d.]+/10\s*\|\s*([^|]+?)\s*\|.*?(\d+(?:\.\d+)?)s\s*$',
            line.strip())
        if m:
            p["success"] += 1
            p["last_photo"] = m.group(1).strip()[:20]
            elapsed = float(m.group(2))

        # 匹配: ❌ 错误 | 55.2s
        if "❌" in line:
            p["errors"] += 1

        # 匹配: 📊 平均 55.1s/张, 预计剩余 458分钟
        m = re.search(r'平均\s+([\d.]+)s/张.*?剩余\s+([\d.]+)分钟', line)
        if m:
            p["avg_time"] = float(m.group(1))
            p["remaining_min"] = float(m.group(2))

        # 匹配: 📈 预检 通过X/排除Y | 分类 景A/人B/其他C/不确定D | 深评 完成E/失败F | ...
        m = re.search(
            r'📈\s*预检\s*通过(\d+)/排除(\d+).*?分类\s*景(\d+)/人(\d+)/其他(\d+)/不确定(\d+).*?深评\s*完成(\d+)/失败(\d+)',
            line)
        if m:
            p["stages"] = {
                "prescan_pass": int(m.group(1)),
                "prescan_excluded": int(m.group(2)),
                "class_landscape": int(m.group(3)),
                "class_portrait": int(m.group(4)),
                "class_other": int(m.group(5)),
                "class_uncertain": int(m.group(6)),
                "deep_done": int(m.group(7)),
                "deep_failed": int(m.group(8)),
            }

        # 计算已用时间
        if self.start_time > 0:
            p["elapsed_min"] = round((time.time() - self.start_time) / 60, 1)

        # 状态文本
        if p["total"] > 0 and p["current"] > 0:
            p["status_text"] = f"处理中 ({p['current']}/{p['total']})"

        return p

    def start(self, action, cmd, label=None):
        """启动后台进程（串行化检查与启动，避免并发重复启动）"""
        with self._start_lock:
            return self._start_locked(action, cmd, label=label)

    def _start_locked(self, action, cmd, label=None):
        """启动后台进程（同步创建 Popen，后台线程读取输出解析进度）"""
        if self.running or (self.process and self.process.poll() is None):
            return {"success": False, "error": "已有任务正在运行"}
        self.reset()
        self.action = action
        self.label = label or ACTION_LABELS.get(action, action)
        self.start_time = time.time()

        # 动态构建命令（如 build_index/export 需从配置读取路径）
        if cmd is None and action == "build_index":
            try:
                from config_module import load_config as _load_cfg
                cfg = _load_cfg(auto_create=False)
                photo_dir = cfg.get("paths", {}).get("photo_dir", "")
                index_file = cfg.get("paths", {}).get("index_file", "")
                cmd = [sys.executable, "score.py", "index", photo_dir, "-o", index_file]
            except Exception as e:
                log.error(f"构建 build_index 命令失败: {e}")
                return {"success": False, "error": str(e)}
        elif cmd is None and action == "export":
            export_file = str(SCRIPT_DIR / "data" / "export.jsonl")
            cmd = [sys.executable, "score.py", "export", "-o", export_file]

        # build_index 的输出走 stderr（进度信息），合并到 stdout 实时显示
        _merge_stderr = action == "build_index"

        # Windows 下创建新进程组：停止时可定向发送 CTRL_BREAK，不影响 Web 服务自身
        popen_kwargs = {}
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(SCRIPT_DIR),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT if _merge_stderr else subprocess.PIPE,
                text=True,
                encoding="utf-8",
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                bufsize=1,
                **popen_kwargs,
            )
        except Exception as e:
            return {"success": False, "error": str(e)}

        self.process = proc
        self.running = True
        with self._lock:
            self.progress["status_text"] = "启动中..."

        thread = threading.Thread(target=self._read_output, args=(proc,), daemon=True)
        thread.start()
        return {"success": True, "message": f"{self.label} 已启动"}

    def _read_output(self, proc):
        """后台线程：实时读取子进程输出并解析进度"""
        try:
            for line in iter(proc.stdout.readline, ""):
                with self._lock:
                    self.stdout_lines.append(line)
                    self.progress = self._parse_progress(line)
                    if len(self.stdout_lines) > 5000:
                        self.stdout_lines = self.stdout_lines[-1000:]
                        self.stderr_lines = self.stderr_lines[-200:]

            proc.wait()
            with self._lock:
                # 读 stderr（仅当 stderr 未合并到 stdout 时）
                if proc.stderr:
                    for line in iter(proc.stderr.readline, ""):
                        self.stderr_lines.append(line)
                self.returncode = proc.returncode
                cur, tot = self.progress.get("current", 0), self.progress.get("total", 0)
                if self.stopped_by_user:
                    self.progress["status_text"] = \
                        f"⏹️ 已手动停止 ({cur}/{tot})" if tot else "⏹️ 已手动停止"
                elif self.progress.get("interrupted"):
                    self.progress["status_text"] = f"⏹️ 中断于 {self.progress['current']}/{self.progress['total']}"
                elif proc.returncode == 0:
                    self.progress["status_text"] = "✅ 已完成"
                    self.progress["percent"] = 100
                else:
                    self.progress["status_text"] = f"❌ 异常退出(code={proc.returncode})"
                self.running = False
                self.paused = False
                self.process = None
        except Exception as e:
            with self._lock:
                self.progress["status_text"] = f"❌ {e}"
                self.running = False
                self.paused = False
                self.process = None

    def wait(self, timeout=None):
        """等待当前进程结束，返回 returncode；超时终止后返回 None"""
        proc = self.process
        if proc is None:
            return self.returncode if self.returncode is not None else -1
        timed_out = False
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            self.stop()
            try:
                rc = proc.wait(timeout=10)
            except Exception:
                rc = proc.poll()
                if rc is None:
                    rc = -1
        self.returncode = rc
        return None if timed_out else rc

    def stop(self):
        """停止任务：优先发送优雅中断信号（保存断点），超时后强杀进程树"""
        with self._lock:
            self.stopped_by_user = True
            if not (self.process and self.running):
                return False
            proc = self.process
        try:
            if sys.platform == "win32":
                # CREATE_NEW_PROCESS_GROUP 保证信号只发给子任务进程组；
                # CTRL_C_EVENT 对新进程组默认被禁用，故用 CTRL_BREAK（score.py 已注册 SIGBREAK 优雅处理）
                proc.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                proc.terminate()  # SIGTERM → score.py 优雅中断
        except Exception:
            pass
        threading.Thread(target=self._force_kill_after, args=(proc,), daemon=True).start()
        with self._lock:
            self.paused = False
            self.progress["status_text"] = "⏹️ 正在停止..."
        return True

    def _force_kill_after(self, proc, grace=12):
        """优雅停止宽限期结束后强制杀死整个进程树"""
        try:
            proc.wait(timeout=grace)
            return
        except Exception:
            pass
        try:
            if psutil is not None:
                parent = psutil.Process(proc.pid)
                for child in parent.children(recursive=True):
                    try:
                        child.kill()
                    except psutil.Error:
                        pass
            proc.kill()
        except Exception:
            pass

    def _suspend_tree(self, suspend):
        """挂起/恢复整个进程树"""
        if psutil is None:
            return False, "缺少 psutil，已触发后台自动安装，约半分钟后重试即可（急用可「停止」让出资源）"
        proc = self.process
        if not (proc and self.running):
            return False, "没有运行中的任务"
        try:
            parent = psutil.Process(proc.pid)
            for p in [parent] + parent.children(recursive=True):
                p.suspend() if suspend else p.resume()
            return True, ("已暂停" if suspend else "已继续")
        except psutil.NoSuchProcess:
            return False, "进程已退出"
        except Exception as e:
            return False, str(e)

    def pause(self):
        """暂停（挂起）子进程树，让出 CPU/GPU 资源；评分断点不受影响"""
        ok, msg = self._suspend_tree(True)
        if ok:
            with self._lock:
                self.paused = True
                self.progress["status_text"] = "⏸️ 已暂停（系统资源已让出）"
        return {"success": ok, "message": msg}

    def resume(self):
        """恢复已暂停的子进程树"""
        ok, msg = self._suspend_tree(False)
        if ok:
            with self._lock:
                self.paused = False
                self.progress["status_text"] = "▶️ 已恢复运行"
        return {"success": ok, "message": msg}

    def get_status(self):
        """获取当前进度"""
        with self._lock:
            return {
                "running": self.running,
                "paused": self.paused,
                "action": self.action,
                "label": self.label,
                "start_time": self.start_time,
                **self.progress,
            }

    def get_pending_count(self):
        """查询数据库中待处理的照片数量（断点续评用）"""
        if not self.db_path:
            return 0
        try:
            conn = sqlite3.connect(str(self.db_path))
            cur = conn.cursor()
            cur.execute(
                "SELECT COUNT(*) FROM photo_scores WHERE vlm_done = 0 "
                "AND (vlm_error IS NULL OR vlm_error = '') "
                "AND COALESCE(pipeline_status, '') NOT IN ('rule_failed', 'classified_other')"
            )
            count = cur.fetchone()[0]
            conn.close()
            return count
        except Exception:
            return 0

    def get_output(self, lines=50):
        """获取最近的输出行"""
        with self._lock:
            return "".join(self.stdout_lines[-lines:])

    def recent_output_lines(self, n=3):
        """最近 n 行非空输出（写日志用）"""
        with self._lock:
            tail = [l.strip() for l in self.stdout_lines[-(n + 5):] if l.strip()]
            return tail[-n:]


# 定时任务专用实例：_exec_action 使用；app.py 据此暴露进度/暂停/停止接口
scheduled_process_mgr = ProcessManager()


# ─── 任务存储 ──────────────────────────────────────────────────

def load_tasks():
    """从 JSON 文件加载任务定义"""
    if not TASKS_FILE.exists():
        return []
    try:
        with open(TASKS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, list):
                return data
            return []
    except (json.JSONDecodeError, Exception) as e:
        log.warning(f"加载任务失败: {e}")
        return []

def save_tasks(tasks):
    """保存任务定义到 JSON 文件"""
    TASKS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(TASKS_FILE, "w", encoding="utf-8") as f:
        json.dump(tasks, f, ensure_ascii=False, indent=2)

# ─── 任务执行 ──────────────────────────────────────────────────

def _update_task_last_run(task_id):
    """更新任务的 last_run 字段"""
    tasks = load_tasks()
    for t in tasks:
        if t.get("id") == task_id:
            t["last_run"] = datetime.now().isoformat()
            save_tasks(tasks)
            log.debug(f"  已更新任务 {task_id} 的 last_run")
            return

def _model_ready():
    """检查 Ollama 与配置的模型是否就绪。

    返回 (是否就绪, 说明)。检查本身异常时返回 (True, "") —— 宁可让任务照常
    执行，也不因为一次检查失败就阻断正常的定时评分。
    """
    try:
        from webui.health import check_ollama as _check_ollama
        from config_module import load_config as _load_cfg
        cfg = _load_cfg(auto_create=False)
        st = _check_ollama(cfg)
        if not st.get("running"):
            return False, "Ollama 未连接"
        if not st.get("model_loaded"):
            model = cfg.get("ollama", {}).get("model", "")
            return False, f"模型未安装（{model}）"
        return True, ""
    except Exception as e:
        log.debug(f"  ℹ️ 模型就绪检查跳过: {e}")
        return True, ""


def _exec_action(action_id, device="", task_id=None):
    """执行操作，支持设备参数（进程托管：实时进度可监控、支持暂停/停止）"""
    cmd = ACTION_MAP.get(action_id)
    
    # 动态构建命令（build_index/export 需从配置读取路径）
    if cmd is None and action_id == "build_index":
        try:
            from config_module import load_config as _load_cfg
            cfg = _load_cfg(auto_create=False)
            photo_dir = cfg.get("paths", {}).get("photo_dir", "")
            index_file = cfg.get("paths", {}).get("index_file", "")
            cmd = [PYTHON_EXE, "score.py", "index", photo_dir, "-o", index_file]
        except Exception as e:
            log.error(f"构建 build_index 命令失败: {e}")
            return False
    elif cmd is None and action_id == "export":
        export_file = str(SCRIPT_DIR / "data" / "export.jsonl")
        cmd = [PYTHON_EXE, "score.py", "export", "-o", export_file]
    
    if not cmd:
        log.error(f"未知操作: {action_id}")
        return False
    
    # push 任务追加设备参数：空 / __all__ = 全部设备
    if action_id == "push_push":
        if device and device != "__all__":
            cmd = list(cmd) + ["--device", device]
        else:
            cmd = list(cmd) + ["--all"]
    
    label = ACTION_LABELS.get(action_id, action_id)
    log.info(f"🔄 [定时任务] 执行: {label}" + (f" -> {device}" if device else ""))

    # 模型未就绪时跳过评分类任务：避免 Ollama 逐张报错刷满日志。
    # 系统启动时会自动拉取所需模型，等拉取完成后下次调度即可成功。
    if action_id in _MODEL_ACTIONS:
        ready, why = _model_ready()
        if not ready:
            log.warning(f"⏭️ [定时任务] {why}，跳过本次: {label}")
            return False

    # 互斥检查：手动任务或其他定时任务正在运行时跳过本次触发
    if _busy_checker and _busy_checker():
        log.warning(f"⏭️ [定时任务] 手动任务正在运行，跳过本次: {label}")
        return False
    if not _task_lock.acquire(blocking=False):
        log.warning(f"⏭️ [定时任务] 上一次定时任务尚未结束，跳过本次: {label}")
        return False

    # 已实际触发执行，立即记录触发时间（无论后续成功失败）
    # 此前只在成功时记录，长任务被超时/中断杀死后 UI 永远显示"从未执行"
    if task_id:
        _update_task_last_run(task_id)

    try:
        # 评分类长任务不设超时；快速操作保留 10 分钟保护
        timeout = None if action_id in LONG_ACTIONS else QUICK_TIMEOUT

        start_res = scheduled_process_mgr.start(action_id, cmd, label=label)
        if not start_res.get("success"):
            log.error(f"❌ [定时任务] {label} 启动失败: {start_res.get('error')}")
            return False

        rc = scheduled_process_mgr.wait(timeout=timeout)
        mgr = scheduled_process_mgr

        # 超时被终止
        if rc is None:
            log.error(f"⏰ [定时任务] {label} 超时（{QUICK_TIMEOUT}秒）")
            return False

        if rc == 0:
            log.info(f"✅ [定时任务] {label} 成功")
            for line in mgr.recent_output_lines(3):
                log.info(f"  {line}")
            return True
        else:
            if mgr.stopped_by_user:
                log.warning(f"⏹️ [定时任务] {label} 被手动停止")
            else:
                log.error(f"❌ [定时任务] {label} 失败 (code={rc})")
                for line in mgr.recent_output_lines(2)[-1:]:
                    log.error(f"  {line[:200]}")
            return False
    except Exception as e:
        log.error(f"💥 [定时任务] {label} 异常: {e}")
        return False
    finally:
        _task_lock.release()


# ─── 调度器管理 ────────────────────────────────────────────────

class TaskScheduler:
    """定时任务调度器"""
    
    def __init__(self):
        self.scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
        self.running = False
    
    def set_busy_checker(self, fn):
        """注册手动任务运行状态检查回调（委托模块级实现）"""
        set_busy_checker(fn)
    
    def is_busy(self):
        """是否有定时任务正在执行"""
        return is_scheduler_busy()
    
    def _make_job_id(self, task):
        """生成 APScheduler job ID"""
        return f"task_{task['id']}"
    
    def _get_trigger(self, task):
        """根据任务类型创建 trigger"""
        ttype = task.get("schedule_type", "cron")
        
        if ttype == "cron":
            expr = task.get("cron", "0 6 * * *")
            try:
                parts = expr.strip().split()
                if len(parts) != 5:
                    raise ValueError(f"cron 表达式需要有5段, 实际: {len(parts)}")
                return CronTrigger(
                    minute=parts[0], hour=parts[1],
                    day=parts[2], month=parts[3], day_of_week=parts[4]
                )
            except Exception as e:
                log.error(f"cron 表达式错误 '{expr}': {e}")
                return IntervalTrigger(hours=24)
        
        elif ttype == "interval":
            seconds = task.get("interval_seconds", 86400)
            return IntervalTrigger(seconds=seconds)
        
        elif ttype == "once":
            run_at = task.get("run_at")
            if run_at:
                try:
                    dt = datetime.fromisoformat(run_at)
                    return DateTrigger(run_date=dt)
                except:
                    pass
            return IntervalTrigger(hours=24)
        
        return IntervalTrigger(hours=24)
    
    def add_task(self, task):
        """注册单个任务到调度器"""
        if not task.get("enabled", False):
            return
        
        job_id = self._make_job_id(task)
        action = task.get("action", "score_stats")
        name = task.get("name", "未命名任务")
        device = task.get("device", "")
        task_id = task.get("id", "")
        
        def job_wrapper(action_id=action, dev=device, tid=task_id):
            """执行定时任务并记录触发时间"""
            _exec_action(action_id, dev, tid)
        
        try:
            trigger = self._get_trigger(task)
            self.scheduler.add_job(
                job_wrapper,
                trigger=trigger,
                id=job_id,
                name=name,
                replace_existing=True,
                misfire_grace_time=300,
            )
            log.info(f"  📋 已注册: {name} ({action})" + (f" -> {device}" if device else ""))
        except Exception as e:
            log.error(f"  ❌ 注册任务失败 {name}: {e}")
    
    def remove_task(self, task_id):
        """从调度器移除任务"""
        job_id = f"task_{task_id}"
        try:
            self.scheduler.remove_job(job_id)
            log.info(f"  已移除任务: {job_id}")
        except:
            pass
    
    def reload_all(self):
        """重新加载所有任务"""
        tasks = load_tasks()
        
        # 移除所有旧任务
        self.scheduler.remove_all_jobs()
        
        # 注册所有启用的任务
        count = 0
        for task in tasks:
            if task.get("enabled", False):
                self.add_task(task)
                count += 1
        
        log.info(f"定时任务已加载: {count} 个活动任务 / {len(tasks)} 个总任务")
        return len(tasks), count
    
    def start(self):
        """启动调度器"""
        if self.running:
            return
        self.scheduler.start()
        self.running = True
        count = self.reload_all()
        log.info("⏰ 定时任务调度器已启动")
    
    def shutdown(self):
        """关闭调度器"""
        if self.running:
            self.scheduler.shutdown(wait=False)
            self.running = False
            log.info("⏰ 定时任务调度器已关闭")


# ─── 辅助函数 ──────────────────────────────────────────────────

def compute_next_run(task):
    """计算任务的下一运行时间（不依赖 APScheduler，用于 UI 显示）"""
    if not task.get("enabled", False):
        return None

    from datetime import datetime, timedelta

    now = datetime.now()

    ttype = task.get("schedule_type", "cron")

    if ttype == "cron":
        expr = task.get("cron", "0 6 * * *")
        try:
            from croniter import croniter
            cron = croniter(expr, now)
            return cron.get_next(datetime).isoformat()
        except ImportError:
            # croniter 不可用时回退到简易估算
            return (now + timedelta(hours=1)).isoformat()
        except Exception:
            return (now + timedelta(hours=1)).isoformat()
    
    elif ttype == "interval":
        seconds = task.get("interval_seconds", 86400)
        last_run = task.get("last_run")
        if last_run:
            try:
                base_time = datetime.fromisoformat(last_run)
            except:
                base_time = now
        else:
            try:
                base_time = datetime.fromisoformat(task.get("created_at", now.isoformat()))
            except:
                base_time = now
        next_time = base_time + timedelta(seconds=seconds)
        while next_time <= now:
            next_time += timedelta(seconds=seconds)
        return next_time.isoformat()
    
    elif ttype == "once":
        return task.get("run_at")
    
    return None
