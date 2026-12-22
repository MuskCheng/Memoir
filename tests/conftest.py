# -*- coding: utf-8 -*-
"""Shared helpers for Memoir v1.5.8 acceptance tests.

All tests run against temporary DATA_DIR / photo directories and a local mock
Ollama server.  Real config.json, data/ and photo directories are never touched.
"""

import base64
import copy
import hashlib
import io
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# ─── config / env helpers ─────────────────────────────────────────

def base_config(data_dir, photo_dir, ollama_url, model="mock-vlm:4b"):
    data_dir = Path(data_dir)
    photo_dir = Path(photo_dir)
    return {
        "version": "1.5.8",
        "paths": {
            "photo_dir": str(photo_dir),
            "project_dir": str(data_dir),
            "index_file": str(data_dir / "zectrix_photo_index.txt"),
            "score_db": str(data_dir / "zectrix_scores.sqlite"),
            "shown_file": str(data_dir / "zectrix_shown.txt"),
            "output_file": str(data_dir / "zectrix_today.jpg"),
            "font_file": str(ROOT / "ark-pixel-12px-monospaced-zh_cn.ttf"),
        },
        "ollama": {
            "base_url": ollama_url,
            "api_endpoint": "/api/generate",
            "model": model,
            "timeout": 30,
            "temperature": 0.15,
            "num_predict": 320,
            "num_ctx": 2048,
            "disable_think": True,
            "num_thread": 2,
            "repeat_penalty": 1.1,
        },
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
            "jpeg_quality": 85,
            "watermark_enabled": False,
            "exif_auto_rotate": True,
        },
        "processing": {
            "max_retries": 1,
            "retry_delay": 0,
            "batch_save_interval": 10,
            "progress_interval": 2000,
            "enable_progress_estimate": False,
        },
        "logging": {
            "file": str(data_dir / "test.log"),
            "level": "INFO",
            "format": "%(asctime)s [%(levelname)s] %(message)s",
        },
        "filter_rules": {"enabled": True},
        "content_filter": {"enabled": True},
        "scoring": {"min_score_threshold": 0},
        "photo_extensions": [".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff"],
        "video_extensions": [".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".3gp", ".flv", ".wmv", ".mts", ".ts"],
        "exclude_dirs": ["@eaDir", "#recycle", ".thumbnails", ".DS_Store", "@__thumb"],
        "push_settings": {
            "device_mac": "",
            "api_key": "",
            "multi_device_mode": "same",
            "cleanup_old_images": False,
        },
        "devices": [],
    }


def deep_merge(base, overlay):
    for k, v in (overlay or {}).items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            deep_merge(base[k], v)
        else:
            base[k] = copy.deepcopy(v)
    return base


def write_config(data_dir, photo_dir, ollama_url, model="mock-vlm:4b", overrides=None):
    data_dir = Path(data_dir)
    photo_dir = Path(photo_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    photo_dir.mkdir(parents=True, exist_ok=True)
    cfg = base_config(data_dir, photo_dir, ollama_url, model=model)
    if overrides:
        deep_merge(cfg, overrides)
    (data_dir / "config.json").write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg


def load_cfg(data_dir):
    return json.loads((Path(data_dir) / "config.json").read_text(encoding="utf-8"))


def save_cfg(data_dir, cfg):
    (Path(data_dir) / "config.json").write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def clean_env(data_dir, extra=None):
    env = os.environ.copy()
    for k in ("OLLAMA_BASE_URL", "OLLAMA_MODEL", "OLLAMA_API_ENDPOINT",
              "OLLAMA_TIMEOUT", "PHOTO_DIR", "FILTER_ENABLED", "API_KEY",
              "DEVICE_MAC", "CONTENT_FILTER_ENABLED", "CPU_THREADS",
              "EXIF_AUTO_ROTATE"):
        env.pop(k, None)
    env.update({
        "DATA_DIR": str(data_dir),
        "PYTHONPATH": str(ROOT),
        "PYTHONIOENCODING": "utf-8",
    })
    if extra:
        env.update({str(k): str(v) for k, v in extra.items()})
    return env


def run_python(code, data_dir, extra_env=None, timeout=120):
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT),
        env=clean_env(data_dir, extra_env),
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout,
    )


def run_cli(script, args, data_dir, extra_env=None, timeout=180):
    return subprocess.run(
        [sys.executable, str(ROOT / script), *[str(a) for a in args]],
        cwd=str(ROOT),
        env=clean_env(data_dir, extra_env),
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout,
    )


def parse_result(proc):
    for line in reversed((proc.stdout or "").splitlines()):
        if line.startswith("__RESULT__"):
            return json.loads(line[len("__RESULT__"):])
    raise AssertionError(
        f"No __RESULT__ marker.\nrc={proc.returncode}\nSTDOUT:\n{proc.stdout[-3000:]}\n"
        f"STDERR:\n{proc.stderr[-3000:]}")


def print_result(payload):
    print("__RESULT__" + json.dumps(payload, ensure_ascii=False))


# ─── mock Ollama ──────────────────────────────────────────────────

def deep_payload(emotion=8, content=7, composition=6, lighting=5,
                 scene="landscape", classification="landscape", issues="无",
                 subject="风景", shot="全景", memory="高", description="湖边日落",
                 **extra):
    data = {
        "emotion": emotion,
        "content": content,
        "composition": composition,
        "lighting": lighting,
        "score": 1.0,  # 故意给错的自评分，程序必须忽略它
        "description": description,
        "tags": ["测试", "风景", "回忆"],
        "scene": scene,
        "classification": classification,
        "highlights": "光线柔和",
        "issues": issues,
        "subject": subject,
        "shot": shot,
        "memory": memory,
    }
    data.update(extra)
    return data


class MockOllama:
    """In-process HTTP server implementing Ollama /api/generate + /api/tags."""

    def __init__(self, responder=None, model="mock-vlm:4b", delay=0.0):
        self.calls = []
        self._lock = threading.Lock()
        self.responder = responder or default_responder
        self.model = model
        self.delay = delay
        self.httpd = None
        self.thread = None

    @property
    def url(self):
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def __enter__(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                return

            def _json(self, code, obj):
                body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path.startswith("/api/tags"):
                    self._json(200, {"models": [{"name": outer.model}]})
                else:
                    self._json(200, {"status": "ok"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or 0)
                raw_body = self.rfile.read(length) if length else b"{}"
                try:
                    payload = json.loads(raw_body.decode("utf-8"))
                except Exception:
                    payload = {}
                prompt = payload.get("prompt", "") or ""
                images = payload.get("images") or []
                image_size = None
                if images:
                    try:
                        img_bytes = base64.b64decode(images[0])
                        with Image.open(io.BytesIO(img_bytes)) as im:
                            image_size = im.size
                            image_ratio = round(im.width / max(1, im.height), 3)
                    except Exception:
                        image_size = None
                        image_ratio = None
                else:
                    image_ratio = None
                if "只做照片粗分类" in prompt:
                    kind = "classify"
                elif "四维" in prompt or "emotion" in prompt:
                    kind = "deep"
                else:
                    kind = "other"
                rec = {
                    "kind": kind,
                    "image_size": image_size,
                    "image_ratio": image_ratio,
                    "model": payload.get("model"),
                    "options": payload.get("options") or {},
                    "think": payload.get("think"),
                    "has_think_key": "think" in payload,
                    "prompt": prompt,
                }
                with outer._lock:
                    outer.calls.append(rec)
                if outer.delay:
                    import time as _time
                    _time.sleep(outer.delay)
                try:
                    result = outer.responder(rec)
                except Exception as exc:  # pragma: no cover - debugging aid
                    result = {"error": str(exc)}
                if isinstance(result, tuple):
                    code, result = result
                else:
                    code = 200
                self._json(code, {"response": json.dumps(result, ensure_ascii=False),
                                  "done": True})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass

    def count(self, kind=None):
        with self._lock:
            if kind is None:
                return len(self.calls)
            return sum(1 for c in self.calls if c["kind"] == kind)


def default_responder(rec):
    if rec["kind"] == "classify":
        return {"classification": "landscape", "reason": "环境开阔"}
    if rec["kind"] == "deep":
        return deep_payload()
    return {}


# ─── synthetic photos ────────────────────────────────────────────

def make_photo(path, size=(800, 600), seed=1, format="JPEG", exif_orientation=None,
               filename_safe=True):
    """Create a colorful textured image that reliably passes filter.py."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    w, h = size
    rng = np.random.default_rng(seed)
    x = np.linspace(0, 1, w, dtype=np.float32)[None, :]
    y = np.linspace(0, 1, h, dtype=np.float32)[:, None]
    r = 90 + 110 * np.sin(6.0 * x + seed) * np.cos(3.0 * y) + 20 * x
    g = 100 + 100 * np.cos(5.0 * y + seed * 0.7) * np.sin(4.0 * x) + 15 * y
    b = 110 + 90 * np.sin(7.0 * (x + y) + seed) + 20 * (1 - y)
    r = r + rng.normal(0, 14, (h, w))
    g = g + rng.normal(0, 14, (h, w))
    b = b + rng.normal(0, 14, (h, w))
    arr = np.clip(np.stack([r, g, b], axis=2), 0, 255).astype(np.uint8)
    img = Image.fromarray(arr, mode="RGB")
    draw = ImageDraw.Draw(img)
    # some hard edges so text_density / blur metrics are healthy
    for i in range(0, w, 93):
        draw.line([(i, 0), (i, h)], fill=(240, 230, 200), width=2)
    for j in range(0, h, 71):
        draw.line([(0, j), (w, j)], fill=(30, 40, 80), width=2)
    exif = None
    if exif_orientation:
        exif = Image.Exif()
        exif[274] = exif_orientation  # Orientation
    kwargs = {"quality": 92, "optimize": False}
    if exif is not None:
        kwargs["exif"] = exif
    img.save(path, format=format, **kwargs)
    return path


def make_black_photo(path, size=(800, 600)):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, (0, 0, 0))
    img.save(path, format="JPEG", quality=90)
    return path


def make_screenshot(path, size=(1080, 1920)):
    """PNG screenshot fixture that should be rejected deterministically."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, (245, 245, 245))
    d = ImageDraw.Draw(img)
    for y in range(40, size[1], 60):
        d.rectangle([60, y, size[0] - 80, y + 24], fill=(40, 80, 160))
    img.save(path, format="PNG")
    return path


def file_hash_for(path):
    st = os.stat(path)
    return hashlib.md5(f"{path}:{st.st_size}:{st.st_mtime}".encode()).hexdigest()


def db_rows(db_path):
    import sqlite3
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM photo_scores ORDER BY rowid").fetchall()]
    finally:
        conn.close()


OLD_PHOTO_SCORES_DDL = """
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
    rule_pass INTEGER DEFAULT 0,
    rule_blur REAL,
    rule_bright REAL,
    rule_ratio REAL,
    rule_size INTEGER,
    rule_color_var REAL,
    rule_reasons TEXT,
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
    vlm_subject TEXT,
    vlm_shot TEXT,
    vlm_memory TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""


def init_db(db_path, old_schema=False):
    """Create photo_scores schema (new canonical or legacy v1.5.7 style)."""
    import sqlite3
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if old_schema:
        ddl = OLD_PHOTO_SCORES_DDL
    else:
        from config_module import get_db_schema_ddl
        ddl = get_db_schema_ddl()
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(ddl)
        conn.commit()
    finally:
        conn.close()


def insert_score_row(db_path, **fields):
    """Insert an arbitrary photo_scores row using whatever columns exist."""
    import sqlite3
    conn = sqlite3.connect(str(db_path))
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(photo_scores)").fetchall()]
        data = {k: v for k, v in fields.items() if k in cols}
        names = ", ".join(data.keys())
        marks = ", ".join(["?"] * len(data))
        conn.execute(f"INSERT INTO photo_scores ({names}) VALUES ({marks})",
                     list(data.values()))
        conn.commit()
    finally:
        conn.close()


@pytest.fixture
def env_factory(tmp_path):
    """Return helper creating temp data/photo dirs + config + mock server."""
    created = []

    def _make(overrides=None, model="mock-vlm:4b", responder=None):
        # 同一测试内多次调用 env_factory 时必须相互隔离（独立数据库/目录）
        base = tmp_path / f"env{len(created)}"
        data_dir = base / "data"
        photo_dir = base / "photos"
        server = MockOllama(responder=responder, model=model)
        server.__enter__()
        cfg = write_config(data_dir, photo_dir, server.url, model=model, overrides=overrides)
        return {
            "tmp": tmp_path,
            "data_dir": data_dir,
            "photo_dir": photo_dir,
            "config": cfg,
            "server": server,
            "db_path": Path(cfg["paths"]["score_db"]),
            "index_file": Path(cfg["paths"]["index_file"]),
        }

    def make(**kwargs):
        env = _make(**kwargs)
        created.append(env["server"])
        return env

    yield make
    for srv in created:
        try:
            srv.__exit__(None, None, None)
        except Exception:
            pass
