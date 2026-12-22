#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""智能裁切模块（v1.5.9）

在不改变电子墨水屏输出尺寸（默认 400x300，4:3）与缩放/编码流程的前提下，
根据主体锚点移动裁切窗（不改变裁切窗大小），尽量保证人脸完整、突出主体：

1. 人脸检测（OpenCV YuNet ONNX 优先，模型缺失/加载失败时回退 Haar 级联）
2. VLM 主体位置兜底（深度评分顺手输出的归一化坐标 {x, y}）
3. 构图偏置兜底（竖图无人脸时略上移，保留上半部）
4. 原居中裁切（配置关闭或任何异常时由 push.process_image 回退）

本模块只在内存中处理临时缩略图与人脸框坐标，不保存任何人脸特征或身份信息。
"""

import json
import logging
import math
from pathlib import Path

from config_module import DEFAULT_CONFIG, SCRIPT_DIR

log = logging.getLogger(__name__)

# 人脸模型路径（随仓库提交；缺失时自动回退 OpenCV 自带 Haar 级联）
FACE_MODEL_RELATIVE = "models/face_detection_yunet_2023mar.onnx"
FACE_MODEL_PATH = SCRIPT_DIR / FACE_MODEL_RELATIVE
MODEL_PATH = FACE_MODEL_PATH  # 兼容别名

# 3x3 宫格别名 -> 归一化中心坐标
_GRID_ALIASES = {
    "top-left": (1.0 / 6, 1.0 / 6), "top_left": (1.0 / 6, 1.0 / 6),
    "topleft": (1.0 / 6, 1.0 / 6), "upper-left": (1.0 / 6, 1.0 / 6),
    "左上": (1.0 / 6, 1.0 / 6), "左上角": (1.0 / 6, 1.0 / 6),
    "top-center": (0.5, 1.0 / 6), "top_center": (0.5, 1.0 / 6),
    "top-middle": (0.5, 1.0 / 6), "top": (0.5, 1.0 / 6),
    "上中": (0.5, 1.0 / 6), "中上": (0.5, 1.0 / 6), "上方": (0.5, 1.0 / 6),
    "top-right": (5.0 / 6, 1.0 / 6), "top_right": (5.0 / 6, 1.0 / 6),
    "topright": (5.0 / 6, 1.0 / 6), "upper-right": (5.0 / 6, 1.0 / 6),
    "右上": (5.0 / 6, 1.0 / 6), "右上角": (5.0 / 6, 1.0 / 6),
    "middle-left": (1.0 / 6, 0.5), "middle_left": (1.0 / 6, 0.5),
    "center-left": (1.0 / 6, 0.5), "left": (1.0 / 6, 0.5),
    "左中": (1.0 / 6, 0.5), "中左": (1.0 / 6, 0.5), "左侧": (1.0 / 6, 0.5),
    "center": (0.5, 0.5), "middle": (0.5, 0.5), "centre": (0.5, 0.5),
    "中": (0.5, 0.5), "中间": (0.5, 0.5), "居中": (0.5, 0.5), "中心": (0.5, 0.5),
    "middle-right": (5.0 / 6, 0.5), "middle_right": (5.0 / 6, 0.5),
    "center-right": (5.0 / 6, 0.5), "right": (5.0 / 6, 0.5),
    "右中": (5.0 / 6, 0.5), "中右": (5.0 / 6, 0.5), "右侧": (5.0 / 6, 0.5),
    "bottom-left": (1.0 / 6, 5.0 / 6), "bottom_left": (1.0 / 6, 5.0 / 6),
    "bottomleft": (1.0 / 6, 5.0 / 6), "lower-left": (1.0 / 6, 5.0 / 6),
    "左下": (1.0 / 6, 5.0 / 6), "左下角": (1.0 / 6, 5.0 / 6),
    "bottom-center": (0.5, 5.0 / 6), "bottom_center": (0.5, 5.0 / 6),
    "bottom-middle": (0.5, 5.0 / 6), "bottom": (0.5, 5.0 / 6),
    "下中": (0.5, 5.0 / 6), "中下": (0.5, 5.0 / 6), "下方": (0.5, 5.0 / 6),
    "bottom-right": (5.0 / 6, 5.0 / 6), "bottom_right": (5.0 / 6, 5.0 / 6),
    "bottomright": (5.0 / 6, 5.0 / 6), "lower-right": (5.0 / 6, 5.0 / 6),
    "右下": (5.0 / 6, 5.0 / 6), "右下角": (5.0 / 6, 5.0 / 6),
}


# ─── 配置解析 ────────────────────────────────────────────────────
def _default_image_processing():
    return DEFAULT_CONFIG.get("image_processing", {}) or {}


def _resolve_ip_cfg(cfg):
    """兼容传入完整配置或 image_processing 子配置"""
    if not isinstance(cfg, dict):
        return {}
    ip = cfg.get("image_processing")
    if isinstance(ip, dict):
        return ip
    return cfg


def _cfg_value(cfg, key, default=None):
    ip = _resolve_ip_cfg(cfg)
    if key in ip and ip.get(key) is not None:
        return ip[key]
    defaults = _default_image_processing()
    if key in defaults and defaults.get(key) is not None:
        return defaults[key]
    return default


def _as_bool(value, default=False):
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off", ""):
            return False
    return bool(value)


def _as_float(value, default):
    try:
        if isinstance(value, bool):
            return float(default)
        val = float(value)
        if not math.isfinite(val):
            return float(default)
        return val
    except (TypeError, ValueError):
        return float(default)


def _cfg_float(cfg, key, default):
    return _as_float(_cfg_value(cfg, key, default), default)


def _cfg_bool(cfg, key, default):
    return _as_bool(_cfg_value(cfg, key, default), default)


def _resolve_model_path(cfg):
    raw = _cfg_value(cfg, "smart_crop_face_model", FACE_MODEL_RELATIVE)
    if not raw:
        return None
    try:
        path = Path(str(raw))
        if not path.is_absolute():
            path = SCRIPT_DIR / path
        return path
    except Exception:
        return None


# ─── VLM 主体位置解析 ─────────────────────────────────────────────
def _clamp01(value):
    try:
        if isinstance(value, bool):
            return None
        val = float(value)
        if not math.isfinite(val):
            return None
        return max(0.0, min(1.0, val))
    except (TypeError, ValueError):
        return None


def parse_subject_pos(value):
    """解析 VLM 主体位置，支持 {"x":0..1,"y":0..1} 或 3x3 宫格枚举。

    解析失败/缺失返回 None（调用方忽略该锚点，不影响评分与选片）。
    """
    if value is None:
        return None
    if isinstance(value, dict):
        if "subject_pos" in value and len(value) == 1:
            return parse_subject_pos(value.get("subject_pos"))
        if "x" in value and "y" in value:
            x = _clamp01(value.get("x"))
            y = _clamp01(value.get("y"))
            if x is not None and y is not None:
                return {"x": round(x, 4), "y": round(y, 4)}
        for key in ("grid", "position", "zone", "cell", "region"):
            if key in value:
                parsed = parse_subject_pos(value.get(key))
                if parsed:
                    return parsed
        return None
    if isinstance(value, (list, tuple)):
        if len(value) >= 2:
            x = _clamp01(value[0])
            y = _clamp01(value[1])
            if x is not None and y is not None:
                return {"x": round(x, 4), "y": round(y, 4)}
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        low = text.lower()
        if low in ("none", "null", "unknown", "n/a", "未知", "无"):
            return None
        if low in _GRID_ALIASES:
            x, y = _GRID_ALIASES[low]
            return {"x": round(x, 4), "y": round(y, 4)}
        # 去掉常见分隔/包装后按坐标解析
        if text.startswith("{") or text.startswith("["):
            try:
                return parse_subject_pos(json.loads(text))
            except Exception:
                return None
        cleaned = text.replace("，", ",").replace("；", ",").replace(";", ",")
        cleaned = cleaned.replace("(", "").replace(")", "").replace("（", "").replace("）", "")
        parts = [p.strip() for p in cleaned.replace(" ", ",").split(",") if p.strip()]
        if len(parts) >= 2:
            x = _clamp01(parts[0].rstrip("%"))
            y = _clamp01(parts[1].rstrip("%"))
            if x is not None and y is not None:
                return {"x": round(x, 4), "y": round(y, 4)}
        return None
    return None


# ─── 人脸框与检测 ─────────────────────────────────────────────────
def normalize_faces(faces):
    """把人脸框统一为 dict 并按照面积（越大越靠前）降序排序。"""
    out = []
    for f in faces or []:
        try:
            if isinstance(f, dict):
                x = float(f.get("x", f.get("left", 0)))
                y = float(f.get("y", f.get("top", 0)))
                w = float(f.get("w", f.get("width", 0)))
                h = float(f.get("h", f.get("height", 0)))
                score = float(f.get("score", f.get("confidence", 0.0)) or 0.0)
            else:
                seq = list(f)
                x, y, w, h = (float(seq[0]), float(seq[1]), float(seq[2]), float(seq[3]))
                score = float(seq[4]) if len(seq) > 4 else 0.0
            if w <= 0 or h <= 0:
                continue
            out.append({"x": x, "y": y, "w": w, "h": h, "score": score})
        except (TypeError, ValueError, IndexError):
            continue
    out.sort(key=lambda item: (-(item["w"] * item["h"]), -item["score"],
                               item["y"], item["x"]))
    return out


def _import_cv2():
    import cv2  # 延迟导入：缺少 OpenCV 时由调用方捕获并回退居中裁切
    return cv2


def _detect_yunet(cv2, bgr, tw, th, model_path, cfg):
    if not model_path or not Path(model_path).is_file():
        return None
    try:
        threshold = _cfg_float(cfg, "smart_crop_min_face_score", 0.6)
        threshold = max(0.05, min(0.95, threshold))
        detector = cv2.FaceDetectorYN.create(
            str(model_path), "", (tw, th), threshold, 0.3, 5000)
        detector.setInputSize((tw, th))
        _retval, detections = detector.detect(bgr)
        faces = []
        if detections is not None:
            for row in detections:
                if len(row) < 5:
                    continue
                x, y, w, h = float(row[0]), float(row[1]), float(row[2]), float(row[3])
                if w <= 0 or h <= 0:
                    continue
                score = float(row[14]) if len(row) > 14 else threshold
                faces.append({"x": x, "y": y, "w": w, "h": h, "score": score})
        return faces
    except Exception as e:
        log.debug(f"YuNet 人脸检测失败，回退 Haar 级联: {e}")
        return None


def _detect_haar(cv2, bgr, tw, th):
    try:
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        faces = []
        min_side = max(18, int(min(tw, th) * 0.04))
        cascades = []
        try:
            base = cv2.data.haarcascades
            cascades.append(base + "haarcascade_frontalface_default.xml")
        except Exception:
            base = ""
        cascade = None
        if cascades:
            try:
                cascade = cv2.CascadeClassifier(cascades[0])
                if cascade.empty():
                    cascade = None
            except Exception:
                cascade = None
        rects = []
        if cascade is not None:
            rects = cascade.detectMultiScale(
                gray, scaleFactor=1.1, minNeighbors=5,
                minSize=(min_side, min_side))
        if len(rects) == 0 and base:
            # 可选侧脸级联：正脸检测不到时再尝试
            try:
                profile_path = base + "haarcascade_profileface.xml"
                profile = cv2.CascadeClassifier(profile_path)
                if not profile.empty():
                    rects = profile.detectMultiScale(
                        gray, scaleFactor=1.1, minNeighbors=5,
                        minSize=(min_side, min_side))
            except Exception:
                rects = []
        for rect in rects:
            x, y, w, h = [float(v) for v in rect[:4]]
            if w > 0 and h > 0:
                faces.append({"x": x, "y": y, "w": w, "h": h, "score": 0.5})
        return faces
    except Exception as e:
        log.debug(f"Haar 人脸检测失败: {e}")
        return []


def detect_faces(img, cfg=None):
    """在长边约 512px 的缩略图上检测人脸，并映射回原图坐标。

    返回按面积降序排列的人脸框列表：[{x, y, w, h, score}, ...]。
    OpenCV 不可用等异常向上抛出，由 process_image 统一回退原居中裁切。
    """
    if img is None:
        return []
    cv2 = _import_cv2()
    try:
        import numpy as np
    except Exception:
        raise
    from PIL import Image

    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    img_w, img_h = img.size
    if img_w < 1 or img_h < 1:
        return []

    max_side = int(round(_cfg_float(cfg, "smart_crop_detect_max_side", 512)))
    max_side = max(64, max_side)
    scale = min(1.0, float(max_side) / float(max(img_w, img_h)))
    tw = max(1, int(round(img_w * scale)))
    th = max(1, int(round(img_h * scale)))

    rgb = img.convert("RGB")
    if scale < 1.0:
        rgb_thumb = rgb.resize((tw, th), Image.BILINEAR)
    else:
        rgb_thumb = rgb
    arr = np.asarray(rgb_thumb)
    bgr = np.ascontiguousarray(arr[:, :, ::-1])

    model_path = _resolve_model_path(cfg)
    raw_faces = _detect_yunet(cv2, bgr, tw, th, model_path, cfg)
    if raw_faces is None:
        if model_path is None or not Path(model_path).is_file():
            log.debug(f"人脸模型不存在，回退 Haar 级联: {model_path}")
        raw_faces = _detect_haar(cv2, bgr, tw, th)

    if not raw_faces:
        return []

    inv = (1.0 / scale) if scale > 0 else 1.0
    mapped = []
    for f in raw_faces:
        x = int(round(f["x"] * inv))
        y = int(round(f["y"] * inv))
        w = max(1, int(round(f["w"] * inv)))
        h = max(1, int(round(f["h"] * inv)))
        x = max(0, min(img_w - 1, x))
        y = max(0, min(img_h - 1, y))
        w = max(1, min(w, img_w - x))
        h = max(1, min(h, img_h - y))
        mapped.append({"x": x, "y": y, "w": w, "h": h, "score": f.get("score", 0.0)})
    return normalize_faces(mapped)


# ─── 裁切窗计算 ───────────────────────────────────────────────────
def _clamp(value, low, high):
    if high < low:
        high = low
    return max(low, min(high, value))


def _int_clamp(value, low, high):
    return int(_clamp(int(round(value)), low, high))


def _desired_headroom(face, crop_h, cfg):
    ratio = max(0.0, _cfg_float(cfg, "smart_crop_headroom_ratio", 0.5))
    min_ratio = max(0.0, _cfg_float(cfg, "smart_crop_headroom_min_ratio", 0.10))
    fit = max(0.0, float(crop_h) - float(face["h"]))
    desired = max(ratio * float(face["h"]), min_ratio * float(crop_h))
    return min(desired, fit)


def _contained_faces(faces, start, size, axis):
    contained = []
    for f in faces:
        pos = f["x"] if axis == "x" else f["y"]
        dim = f["w"] if axis == "x" else f["h"]
        if pos >= start - 1e-6 and pos + dim <= start + size + 1e-6:
            contained.append(f)
    return contained


def _union_center(faces, axis):
    if not faces:
        return 0.0
    pos_key = "x" if axis == "x" else "y"
    size_key = "w" if axis == "x" else "h"
    lo = min(f[pos_key] for f in faces)
    hi = max(f[pos_key] + f[size_key] for f in faces)
    return (lo + hi) / 2.0


def _choose_horizontal(img_w, new_w, faces, cfg):
    max_left = img_w - new_w
    if max_left <= 0:
        return 0, []
    primary = faces[0]
    primary_c = primary["x"] + primary["w"] / 2.0
    if primary["w"] > new_w:
        # 脸比裁切窗还宽：只能以最大脸中心定位
        left = _int_clamp(primary_c - new_w / 2.0, 0, max_left)
        return left, _contained_faces(faces, left, new_w, "x")

    margin_ratio = max(0.0, min(0.5, _cfg_float(cfg, "smart_crop_face_margin", 0.18)))
    pad = margin_ratio * new_w
    effective_pad = min(pad, max(0.0, (new_w - primary["w"]) / 2.0))

    candidates = set()

    def add(val):
        candidates.add(_int_clamp(val, 0, max_left))

    add(max_left / 2.0)
    face_list = faces[:8]
    for f in face_list:
        cx = f["x"] + f["w"] / 2.0
        add(cx - new_w / 2.0)
        add(f["x"] - pad)
        add(f["x"] + f["w"] + pad - new_w)

    # 多人组合：枚举相邻/成对并对齐联合框，尽量同时容纳更多主要人脸
    ordered = sorted(face_list, key=lambda f: f["x"])
    n = len(ordered)
    for i in range(n):
        for j in range(i, n):
            group = ordered[i:j + 1]
            lo = min(f["x"] for f in group)
            hi = max(f["x"] + f["w"] for f in group)
            center = (lo + hi) / 2.0
            add(center - new_w / 2.0)
            add(lo - pad)
            add(hi + pad - new_w)

    best_score = None
    best_left = _int_clamp(max_left / 2.0, 0, max_left)
    best_contained = []
    win_center = None
    for left in sorted(candidates):
        contained = _contained_faces(faces, left, new_w, "x")
        primary_contained = any(f is primary for f in contained)
        total_area = sum(f["w"] * f["h"] for f in contained)
        win_center = left + new_w / 2.0
        margin_left = primary["x"] - left
        margin_right = left + new_w - (primary["x"] + primary["w"])
        safe = 1 if (margin_left >= effective_pad - 1e-6 and
                     margin_right >= effective_pad - 1e-6) else 0
        union_c = _union_center(contained, "x") if contained else primary_c
        score = (
            1 if primary_contained else 0,
            round(total_area, 4),
            safe,
            -round(abs(union_c - win_center), 4),
            -round(abs(primary_c - win_center), 4),
        )
        if best_score is None or score > best_score:
            best_score = score
            best_left = left
            best_contained = contained
    return int(best_left), best_contained


def _choose_vertical(img_h, new_h, faces, cfg):
    max_top = img_h - new_h
    if max_top <= 0:
        return 0, []
    primary = faces[0]
    primary_c = primary["y"] + primary["h"] / 2.0
    if primary["h"] >= new_h:
        # 脸高接近/超过裁切窗：优先尽量完整保留人脸（居中人脸）
        top = _int_clamp(primary_c - new_h / 2.0, 0, max_top)
        return top, _contained_faces(faces, top, new_h, "y")

    desired_primary = _desired_headroom(primary, new_h, cfg)
    candidates = set()

    def add(val):
        candidates.add(_int_clamp(val, 0, max_top))

    add(max_top / 2.0)
    add(primary["y"] - desired_primary)
    face_list = faces[:8]
    for f in face_list:
        d = _desired_headroom(f, new_h, cfg)
        add(f["y"] - d)
        add(f["y"] + f["h"] / 2.0 - new_h / 2.0)

    ordered = sorted(face_list, key=lambda f: f["y"])
    n = len(ordered)
    for i in range(n):
        for j in range(i, n):
            group = ordered[i:j + 1]
            lo = min(f["y"] for f in group)
            hi = max(f["y"] + f["h"] for f in group)
            span = hi - lo
            if span <= new_h:
                pad = min(0.12 * new_h, max(0.0, (new_h - span) / 2.0))
                add(lo - pad)
                add((lo + hi) / 2.0 - new_h / 2.0)

    best_score = None
    best_top = _int_clamp(max_top / 2.0, 0, max_top)
    best_contained = []
    for top in sorted(candidates):
        contained = _contained_faces(faces, top, new_h, "y")
        primary_contained = any(f is primary for f in contained)
        total_area = sum(f["w"] * f["h"] for f in contained)
        headroom = primary["y"] - top
        headroom_diff = abs(headroom - desired_primary)
        union_c = _union_center(contained, "y") if contained else primary_c
        win_c = top + new_h / 2.0
        score = (
            1 if primary_contained else 0,
            round(total_area, 4),
            -round(headroom_diff, 4),
            -round(abs(union_c - win_c), 4),
            -round(abs(primary_c - win_c), 4),
        )
        if best_score is None or score > best_score:
            best_score = score
            best_top = top
            best_contained = contained
    return int(best_top), best_contained


def _vlm_mild_start(base_start, max_start, axis_size, crop_size, coord, strength):
    desired = coord * axis_size - crop_size / 2.0
    strength = max(0.0, min(1.0, strength))
    target = base_start + strength * (desired - base_start)
    return _int_clamp(target, 0, max_start)


def compute_crop_plan(img_w, img_h, out_w, out_h, faces=None,
                      vlm_subject_pos=None, cfg=None):
    """纯几何计算裁切窗（不读取图片/不做检测），返回裁切坐标与诊断信息。"""
    img_w = int(img_w)
    img_h = int(img_h)
    out_w = int(out_w)
    out_h = int(out_h)
    if img_w < 1 or img_h < 1 or out_w < 1 or out_h < 1:
        raise ValueError("无效的图片/输出尺寸")

    faces = normalize_faces(faces)
    pos = parse_subject_pos(vlm_subject_pos)
    target_ratio = float(out_w) / float(out_h)
    img_ratio = float(img_w) / float(img_h)

    plan = {
        "left": 0,
        "top": 0,
        "width": img_w,
        "height": img_h,
        "source": "fallback",
        "faces": faces,
        "primary_face": faces[0] if faces else None,
        "used_faces": [],
        "vlm_subject_pos": pos,
    }

    if img_ratio > target_ratio:
        # 宽图：裁切左右，高度不变
        new_w = max(1, min(img_w, int(img_h * target_ratio)))
        new_h = img_h
        if faces:
            source = "face"
            left, used = _choose_horizontal(img_w, new_w, faces, cfg)
        elif pos:
            source = "vlm"
            base_left = (img_w - new_w) // 2
            strength = _cfg_float(cfg, "smart_crop_vlm_strength", 0.5)
            left = _vlm_mild_start(base_left, img_w - new_w, img_w, new_w,
                                   pos["x"], strength)
            used = []
        else:
            source = "center"
            left = (img_w - new_w) // 2
            used = []
        plan.update({
            "left": int(_clamp(left, 0, img_w - new_w)),
            "top": 0,
            "width": int(new_w),
            "height": int(new_h),
            "source": source,
            "used_faces": used,
        })
        return plan

    if img_ratio < target_ratio:
        # 竖图/方图：裁切上下，宽度不变
        new_w = img_w
        new_h = max(1, min(img_h, int(img_w / target_ratio)))
        max_top = img_h - new_h
        if faces:
            source = "face"
            top, used = _choose_vertical(img_h, new_h, faces, cfg)
        elif pos:
            source = "vlm"
            base_top = (img_h - new_h) // 2
            strength = _cfg_float(cfg, "smart_crop_vlm_strength", 0.5)
            top = _vlm_mild_start(base_top, max_top, img_h, new_h,
                                  pos["y"], strength)
            used = []
        else:
            base_top = max_top / 2.0
            if img_ratio < 1.0:
                source = "fallback"
                bias = _cfg_float(cfg, "smart_crop_vertical_bias", 0.25)
                bias = max(0.0, min(0.5, bias))
                # 无人脸竖图：裁切窗略上移，保留头部与上半身，优先裁掉底部
                top = _int_clamp(base_top - bias * max_top, 0, max_top)
            else:
                # 方图（及非竖图）：保持居中
                source = "center"
                top = _int_clamp(base_top, 0, max_top)
            used = []
        plan.update({
            "left": 0,
            "top": int(_clamp(top, 0, max_top)),
            "width": int(new_w),
            "height": int(new_h),
            "source": source,
            "used_faces": used,
        })
        return plan

    # 比例已一致：无需裁切
    if faces:
        plan["source"] = "face"
        plan["used_faces"] = faces
    elif pos:
        plan["source"] = "vlm"
    else:
        plan["source"] = "center"
    plan.update({"left": 0, "top": 0, "width": img_w, "height": img_h})
    return plan


def plan_smart_crop(img, out_w, out_h, vlm_subject_pos=None, cfg=None, faces=None):
    """对已转正的 PIL 图片计算智能裁切方案（检测 + 定位）。"""
    img_w, img_h = img.size
    if faces is None:
        faces = detect_faces(img, cfg=cfg)
    else:
        faces = normalize_faces(faces)
    plan = compute_crop_plan(
        img_w, img_h, out_w, out_h,
        faces=faces, vlm_subject_pos=vlm_subject_pos, cfg=cfg)
    return plan


# ─── 水印避让 ────────────────────────────────────────────────────
def map_faces_to_output(faces, crop_box, out_w, out_h):
    """把原图坐标系的人脸框映射到裁切缩放后的输出坐标系。"""
    if isinstance(crop_box, dict):
        left = float(crop_box.get("left", 0))
        top = float(crop_box.get("top", 0))
        crop_w = float(crop_box.get("width", 0) or crop_box.get("w", 0))
        crop_h = float(crop_box.get("height", 0) or crop_box.get("h", 0))
    else:
        left, top, crop_w, crop_h = [float(v) for v in crop_box[:4]]
    if crop_w <= 0 or crop_h <= 0:
        return []
    sx = float(out_w) / crop_w
    sy = float(out_h) / crop_h
    out = []
    for f in normalize_faces(faces):
        out.append({
            "x": (f["x"] - left) * sx,
            "y": (f["y"] - top) * sy,
            "w": f["w"] * sx,
            "h": f["h"] * sy,
            "score": f.get("score", 0.0),
        })
    return out


def _overlap_area(a, b):
    x0 = max(a[0], b[0])
    y0 = max(a[1], b[1])
    x1 = min(a[2], b[2])
    y1 = min(a[3], b[3])
    if x1 <= x0 or y1 <= y0:
        return 0.0
    return (x1 - x0) * (y1 - y0)


def watermark_box(img_w, img_h, text_width, text_height, position="br",
                  margin=10, padding=4):
    """计算水印（含背景 padding）在输出图上的矩形 [x0, y0, x1, y1]。"""
    pos = normalize_watermark_position(position)
    if pos == "bl":
        x = margin
        y = img_h - text_height - margin
    elif pos == "tr":
        x = img_w - text_width - margin
        y = margin
    elif pos == "tl":
        x = margin
        y = margin
    else:
        pos = "br"
        x = img_w - text_width - margin
        y = img_h - text_height - margin
    return [x - padding, y - padding,
            x + text_width + padding, y + text_height + padding]


def normalize_watermark_position(position):
    text = str(position or "br").strip().lower().replace("-", "_")
    mapping = {
        "br": "br", "bottom_right": "br", "right_bottom": "br",
        "bl": "bl", "bottom_left": "bl", "left_bottom": "bl",
        "tr": "tr", "top_right": "tr", "right_top": "tr",
        "tl": "tl", "top_left": "tl", "left_top": "tl",
    }
    return mapping.get(text, "br")


def choose_watermark_position(out_w, out_h, faces_out, text_width, text_height,
                              cfg=None, margin=10, padding=4):
    """根据映射到输出坐标系的人脸框选择水印位置。

    默认右下；冲突时依次尝试左下、右上；仍冲突则选重叠面积最小的角
    （并列时优先右下）。无水印/无人脸/关闭避让时固定返回右下。
    """
    if not _cfg_bool(cfg, "smart_crop_watermark_avoid", True):
        return "br"
    faces = normalize_faces(faces_out)
    if not faces:
        return "br"
    face_rects = [[f["x"], f["y"], f["x"] + f["w"], f["y"] + f["h"]] for f in faces]

    def conflicts(pos):
        rect = watermark_box(out_w, out_h, text_width, text_height, pos,
                             margin=margin, padding=padding)
        return sum(_overlap_area(rect, fr) for fr in face_rects)

    for pos in ("br", "bl", "tr"):
        if conflicts(pos) <= 0:
            return pos
    # 三个角都冲突：选冲突面积最小的角（并列按 br/bl/tr/tl 顺序）
    candidates = ("br", "bl", "tr", "tl")
    best_pos = "br"
    best_overlap = None
    for pos in candidates:
        area = conflicts(pos)
        if best_overlap is None or area < best_overlap:
            best_overlap = area
            best_pos = pos
    return best_pos
