"""
filter_rules.py — 规则过滤层
用传统图像处理（Pillow + numpy）毫秒级判断照片基础质量，
不合格的照片直接标记 rule_pass=0，不送入 VLM 推理，节省成本。

主要过滤：
1. NAS缩略图、系统缓存图片
2. 手机截图、录屏
3. 表情包、壁纸、图标
4. 动图（WEBP/APNG）
5. 过小尺寸图片（缩略图）
6. 低质量图片（模糊、过暗/过曝、色彩单一）
7. 无意义内容（文档/板书/PPT/票据、镜头遮挡/纯色、空场景）
   —— 由 content_filter 配置段控制，详见 get_content_filter_config()

另外提供语义层判定 is_low_value_photo()：
按 score.py 的 VLM 输出（主体/景别/回忆价值）判断照片
是否属于「没有日常回忆价值」的内容（物品局部特写、屏幕类画面等）。
"""

import os
import sys
import re
import struct
import numpy as np
from PIL import Image

# 统计类指标（亮度/色彩方差/模糊度）在此像素数下计算已足够，
# 同时避免高像素照片（4800万+）在 float64 运算时内存爆炸（>1GB）被 OOM 击杀
_ANALYSIS_MAX_PIXELS = 4_000_000
_ANALYSIS_SIDE = 2560

# ─── 配置加载 ────────────────────────────────────────────────────
from config_module import load_config, DEFAULT_CONFIG, DEFAULT_VIDEO_EXTENSIONS

def _get_filter_config():
    """从 config_module 获取过滤配置，支持热加载"""
    cfg = load_config(auto_create=False)
    fr = cfg.get("filter_rules", {})
    default_fr = DEFAULT_CONFIG.get("filter_rules", {})
    cf = cfg.get("content_filter", {})
    default_cf = DEFAULT_CONFIG.get("content_filter", {})
    video_exts = {str(e).lower() for e in DEFAULT_VIDEO_EXTENSIONS}
    for e in list(cfg.get("video_extensions") or []) + list(default_fr.get("video_extensions") or []):
        s = str(e).lower()
        if s:
            video_exts.add(s if s.startswith(".") else "." + s)

    return {
        "video_extensions": video_exts,
        "enabled": fr.get("enabled", default_fr.get("enabled", True)),
        "min_file_size": fr.get("min_file_size_kb", default_fr.get("min_file_size_kb", 50)) * 1024,
        "min_aspect_ratio": fr.get("min_aspect_ratio", default_fr.get("min_aspect_ratio", 0.20)),
        "max_aspect_ratio": fr.get("max_aspect_ratio", default_fr.get("max_aspect_ratio", 5.0)),
        "min_blur_score": fr.get("min_blur_score", default_fr.get("min_blur_score", 30)),
        "min_brightness": fr.get("min_brightness", default_fr.get("min_brightness", 0.03)),
        "max_brightness": fr.get("max_brightness", default_fr.get("max_brightness", 0.97)),
        "min_color_variance": fr.get("min_color_variance", default_fr.get("min_color_variance", 0.0005)),
        "min_dimension": fr.get("min_dimension", default_fr.get("min_dimension", 200)),
        "exclude_filename_patterns": fr.get("exclude_filename_patterns", default_fr.get("exclude_filename_patterns", [])),
        "exclude_filename_regex": fr.get("exclude_filename_regex", default_fr.get("exclude_filename_regex", [])),
        "exclude_aspect_ratios": fr.get("exclude_aspect_ratios", default_fr.get("exclude_aspect_ratios", [])),
        "exclude_resolutions": fr.get("exclude_resolutions", default_fr.get("exclude_resolutions", [])),
        "max_thumbnail_size": fr.get("max_thumbnail_size", default_fr.get("max_thumbnail_size", 300)),
        "detect_animated_webp": fr.get("detect_animated_webp", default_fr.get("detect_animated_webp", True)),
        "detect_animated_png": fr.get("detect_animated_png", default_fr.get("detect_animated_png", True)),
        "exclude_no_exif": fr.get("exclude_no_exif", default_fr.get("exclude_no_exif", False)),
        "exclude_software_tags": fr.get("exclude_software_tags", default_fr.get("exclude_software_tags", [])),
        # ── 无意义照片过滤（content_filter 段）──
        "content_enabled": cf.get("enabled", default_cf.get("enabled", True)),
        "reject_document_like": cf.get("reject_document_like", default_cf.get("reject_document_like", True)),
        "reject_blocked_lens": cf.get("reject_blocked_lens", default_cf.get("reject_blocked_lens", True)),
        "reject_empty_scene": cf.get("reject_empty_scene", default_cf.get("reject_empty_scene", False)),
    }


def _check_filename_patterns(filename: str, patterns: list) -> bool:
    """检查文件名是否包含指定模式（不区分大小写）"""
    filename_lower = filename.lower()
    for pattern in patterns:
        if pattern.lower() in filename_lower:
            return True
    return False


def _check_filename_regex(filename: str, patterns: list) -> bool:
    """检查文件名是否匹配正则表达式"""
    for pattern in patterns:
        try:
            if re.match(pattern, filename, re.IGNORECASE):
                return True
        except re.error:
            continue
    return False


def _check_aspect_ratio_in_list(aspect_ratio: float, exclude_list: list) -> bool:
    """检查宽高比是否在排除列表中"""
    for ratio_str in exclude_list:
        try:
            w, h = ratio_str.split(":")
            ratio = float(w) / float(h)
            # 允许5%的误差
            if abs(aspect_ratio - ratio) / ratio < 0.05:
                return True
        except (ValueError, ZeroDivisionError):
            continue
    return False


def _check_resolution_in_list(width: int, height: int, exclude_list: list) -> bool:
    """检查分辨率是否在排除列表中"""
    resolution = f"{width}x{height}"
    return resolution in exclude_list


def _is_animated_webp(img_path: str) -> bool:
    """检测WEBP是否为动图"""
    try:
        with open(img_path, 'rb') as f:
            # 读取WEBP文件头
            header = f.read(12)
            if len(header) < 12:
                return False
            
            # 检查WEBP签名
            if header[0:4] != b'RIFF' or header[8:12] != b'WEBP':
                return False
            
            # 检查是否有ANIM块（动图标志）
            f.seek(12)
            while True:
                chunk_header = f.read(8)
                if len(chunk_header) < 8:
                    break
                
                chunk_type = chunk_header[0:4]
                chunk_size = struct.unpack('<I', chunk_header[4:8])[0]
                
                if chunk_type == b'ANIM':
                    return True
                
                current_pos = f.tell()
                chunk_total = chunk_size + (1 if chunk_size % 2 == 1 else 0)
                f.seek(min(chunk_total, os.path.getsize(img_path) - current_pos), 1)
            
            return False
    except Exception:
        return False


def _is_animated_png(img_path: str) -> bool:
    """检测PNG是否为动图（APNG）"""
    try:
        with open(img_path, 'rb') as f:
            # 读取PNG文件头
            header = f.read(8)
            if len(header) < 8:
                return False
            
            # 检查PNG签名
            if header != b'\x89PNG\r\n\x1a\n':
                return False
            
            # 查找acTL块（动画控制块）
            while True:
                chunk_header = f.read(8)
                if len(chunk_header) < 8:
                    break
                
                chunk_length = struct.unpack('>I', chunk_header[0:4])[0]
                chunk_type = chunk_header[4:8]
                
                if chunk_type == b'acTL':
                    return True
                
                current_pos = f.tell()
                chunk_total = chunk_length + 4
                f.seek(min(chunk_total, os.path.getsize(img_path) - current_pos), 1)
            
            return False
    except Exception:
        return False


def _check_exif_software(img_path: str, exclude_tags: list) -> bool:
    """检查EXIF中的Software标签是否在排除列表中"""
    return bool(_get_exif_software(img_path, exclude_tags))


def _get_exif_software(img_path: str, exclude_tags: list):
    """返回命中的 EXIF Software 值（未命中返回 None）"""
    try:
        from PIL import ExifTags
        img = Image.open(img_path)
        exif = img.getexif()
        for tag_id, value in exif.items():
            tag_name = ExifTags.TAGS.get(tag_id, tag_id)
            if tag_name == 'Software' and isinstance(value, str):
                for tag in exclude_tags or []:
                    if str(tag).lower() in value.lower():
                        return value
        return None
    except Exception:
        return None


def _has_camera_exif(img) -> bool:
    """判断图片是否带有相机厂商/机型 EXIF（用于降低截图误判）"""
    try:
        from PIL import ExifTags
        exif = img.getexif()
        tags = {ExifTags.TAGS.get(tag_id, tag_id) for tag_id in exif.keys()}
        return bool(tags & {"Make", "Model"})
    except Exception:
        return False


def _is_software_screenshot(value: str) -> bool:
    if not value:
        return False
    low = str(value).lower()
    return any(k in low for k in ("screenshot", "screen capture", "screen recording", "截图", "截屏"))


def get_laplacian_variance(img_rgb: Image.Image) -> float:
    """
    用 Laplacian 算子评估图像清晰度。
    返回方差值，越高表示越清晰。
    """
    try:
        import cv2
        arr = np.array(img_rgb.convert("L"))
        return float(cv2.Laplacian(arr, cv2.CV_64F).var())
    except ImportError:
        # 没有 OpenCV 时用 Pillow 近似评估（通过高通滤波）
        arr = np.array(img_rgb.convert("L")).astype(float)
        # 简单的高通滤波：减去模糊版本
        from PIL import ImageFilter
        blurred = np.array(img_rgb.convert("L").filter(ImageFilter.BLUR)).astype(float)
        diff = arr - blurred
        return float(np.var(diff))


def get_brightness(img_rgb: Image.Image) -> float:
    """
    返回图像平均亮度，0.0（纯黑）~ 1.0（纯白）。
    使用感知亮度公式：0.299*R + 0.587*G + 0.114*B
    """
    arr = np.array(img_rgb)
    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    brightness = 0.299 * r + 0.587 * g + 0.114 * b
    return float(np.mean(brightness) / 255.0)


def get_color_variance(img_rgb: Image.Image) -> float:
    """
    返回 RGB 三个通道的方差均值，方差越小说明色彩越单一（可能是纯色图/渐变图）。
    """
    arr = np.array(img_rgb).astype(float) / 255.0
    variances = [float(np.var(arr[:, :, c])) for c in range(3)]
    return float(np.mean(variances))


# ─── 无意义内容特征（content_filter 规则层）────────────────────────

def get_text_density(img_rgb: Image.Image) -> float:
    """平均梯度幅值（相邻像素灰度差的均值），越高说明画面细节/边缘越密集。

    书页、票据、板书、PPT、图表这类「文字类画面」边缘密度远高于普通照片；
    配合「近黑白占比 + 低饱和度」可以把它和纹理丰富的风景照区分开。
    """
    arr = np.asarray(img_rgb.convert("L"), dtype=np.float32)
    if arr.shape[0] < 2 or arr.shape[1] < 2:
        return 0.0
    gx = np.abs(np.diff(arr, axis=1)).mean()
    gy = np.abs(np.diff(arr, axis=0)).mean()
    return float((gx + gy) / 2.0)


def get_binary_ratio(img_rgb: Image.Image) -> float:
    """接近纯黑/纯白的像素占比（0~1）。

    白纸黑字的书页、板书、打印文档、截图通常 > 0.6；
    普通照片（即使有过曝天空/欠暗部）也明显低于这个水平。
    """
    gray = np.asarray(img_rgb.convert("L"), dtype=np.float32) / 255.0
    near_white = float(np.mean(gray > 0.90))
    near_black = float(np.mean(gray < 0.12))
    return float(near_white + near_black)


def get_saturation(img_rgb: Image.Image) -> float:
    """平均饱和度（0~1）。文档/板书/黑白打印/证件类接近 0。

    只统计亮度足够的像素：纯黑/接近纯黑的像素算饱和度没有意义
    （暗部噪点会把饱和度虚抬上去，导致黑板、夜景被误判成彩色）。
    """
    arr = np.asarray(img_rgb, dtype=np.float32) / 255.0
    mx = arr.max(axis=2)
    mn = arr.min(axis=2)
    sat = (mx - mn) / np.maximum(mx, 1e-6)   # 纯黑像素饱和度无意义，分母保护
    mask = mx > 0.15                          # 只保留够亮的像素
    if not mask.any():
        return 0.0
    return float(sat[mask].mean())


def get_flat_area_ratio(img_rgb: Image.Image, levels: int = 16) -> float:
    """画面最大单色块占比（0~1）。

    量化到 16×16×16 色阶后统计众数占比：镜头被遮挡（手指/裤兜/相机包内误触）、
    空墙、空桌、纯色图、糊掉的背景都会得到很高的值。
    """
    arr = np.asarray(img_rgb, dtype=np.uint8)
    q = (arr // (256 // levels)).astype(np.int32)
    idx = (q[:, :, 0] * levels + q[:, :, 1]) * levels + q[:, :, 2]
    counts = np.bincount(idx.ravel(), minlength=levels ** 3)
    return float(counts.max() / idx.size)


def _as_list(value) -> list:
    """配置值统一转成字符串列表（兼容 None / 单个字符串）"""
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple, set)):
        return [str(v).strip() for v in value if str(v).strip()]
    return [str(value).strip()]


def get_content_filter_config() -> dict:
    """读取 content_filter 配置段（语义层判定 + 选片接入开关）"""
    cfg = load_config(auto_create=False)
    cf = cfg.get("content_filter", {})
    default_cf = DEFAULT_CONFIG.get("content_filter", {})

    return {
        "enabled": cf.get("enabled", default_cf.get("enabled", True)),
        "apply_to_push": cf.get("apply_to_push", default_cf.get("apply_to_push", True)),
        "ai_enabled": cf.get("ai_enabled", default_cf.get("ai_enabled", True)),
        "exclude_subjects": _as_list(cf.get("exclude_subjects",
                                            default_cf.get("exclude_subjects", []))),
        "exclude_detail_subjects": _as_list(cf.get("exclude_detail_subjects",
                                                   default_cf.get("exclude_detail_subjects", []))),
        "exclude_low_memory": cf.get("exclude_low_memory",
                                     default_cf.get("exclude_low_memory", False)),
    }


def _is_detail_shot(shot: str) -> bool:
    """景别是否为「局部特写」（兼容模型给出的微距/局部等近义说法）"""
    return any(k in shot for k in ("特写", "局部", "微距", "近景"))


def is_low_value_photo(subject: str = "", shot: str = "", memory: str = "", cfg: dict = None):
    """判断一张照片是否属于「没有日常回忆价值」的内容（语义层）。

    判定依据全部来自 score.py 的 VLM 输出：
      subject 主体类别：人物/宠物/风景/建筑/物品/美食/文档/屏幕/其他
      shot    景别：全景/中景/特写
      memory  回忆价值：高/中/低

    Returns:
        (is_low_value, reason)
    """
    if cfg is None:
        cfg = get_content_filter_config()

    if not cfg.get("enabled", True) or not cfg.get("ai_enabled", True):
        return False, ""

    subject = (subject or "").strip()
    shot = (shot or "").strip()
    memory = (memory or "").strip()

    # 没有任何语义信息（老数据/未评分）→ 一律放行，避免误杀历史照片
    if not any([subject, shot, memory]):
        return False, ""

    if subject and subject in cfg.get("exclude_subjects", []):
        return True, f"AI判定为「{subject}」类画面，不属于日常回忆"

    if (subject and subject in cfg.get("exclude_detail_subjects", [])
            and _is_detail_shot(shot)):
        return True, f"AI判定为「{subject}」的局部特写，缺少完整主体"

    if cfg.get("exclude_low_memory") and memory.startswith("低"):
        return True, f"AI判定回忆价值低（{memory}）"

    return False, ""


def analyze_image_quality(img_path: str) -> dict:
    """
    主入口：对单张照片执行规则检测。
    （每次调用重新读取 config.json，配置修改后立即生效）

    返回 dict:
    {
        "rule_pass": True/False,        # 是否通过所有硬性过滤
        "rule_enabled": True/False,     # 规则过滤是否启用
        "file_size": int,               # 文件大小（字节）
        "width": int, "height": int,    # 图片尺寸
        "aspect_ratio": float,          # 宽/高比
        "blur_score": float,            # Laplacian 方差（越高越清晰）
        "brightness": float,            # 平均亮度 0.0~1.0
        "color_variance": float,        # 色彩方差
        "text_density": float,          # 平均梯度幅值（文字/纹理密集度）
        "binary_ratio": float,          # 近黑白像素占比（文档/板书特征）
        "saturation": float,            # 平均饱和度（文档类接近 0）
        "flat_area_ratio": float,       # 最大单色块占比（遮挡/空场景）
        "reject_reasons": list[str],    # 所有不通过原因列表
        "filter_category": str,         # 过滤类别：photo/screenshot/thumbnail/animated/document/blocked/...
    }
    """
    # 从 config_module 读取最新配置
    t = _get_filter_config()
    
    # 如果规则过滤未启用，直接返回通过
    if not t["enabled"]:
        return {
            "rule_pass": True,
            "rule_enabled": False,
            "file_size": None,
            "width": None,
            "height": None,
            "aspect_ratio": None,
            "blur_score": None,
            "brightness": None,
            "color_variance": None,
            "text_density": None,
            "binary_ratio": None,
            "saturation": None,
            "flat_area_ratio": None,
            "reject_reasons": [],
            "filter_category": "unknown",
        }
    
    MIN_FILE_SIZE = t["min_file_size"]
    MIN_ASPECT_RATIO = t["min_aspect_ratio"]
    MAX_ASPECT_RATIO = t["max_aspect_ratio"]
    MIN_BRIGHTNESS = t["min_brightness"]
    MAX_BRIGHTNESS = t["max_brightness"]
    MIN_COLOR_VARIANCE = t["min_color_variance"]
    MIN_BLUR_SCORE = t["min_blur_score"]
    MIN_DIMENSION = t["min_dimension"]
    MAX_THUMBNAIL_SIZE = t["max_thumbnail_size"]

    reject_reasons = []
    filter_category = "photo"  # 默认为照片

    # 1. 文件存在检查
    try:
        file_size = os.path.getsize(img_path)
    except OSError:
        return {
            "rule_pass": False,
            "rule_enabled": True,
            "reject_reasons": ["文件不存在或无法访问"],
            **{k: None for k in ["file_size", "width", "height",
                                  "aspect_ratio", "blur_score",
                                  "brightness", "color_variance",
                                  "text_density", "binary_ratio",
                                  "saturation", "flat_area_ratio"]},
            "filter_category": "not_found",
        }
    filename = os.path.basename(img_path)

    # 视频文件完全忽略：绝不交给 Pillow 打开
    ext_early = os.path.splitext(filename)[1].lower()
    if ext_early in t.get("video_extensions", ()):
        return {
            "rule_pass": False,
            "rule_enabled": True,
            "file_size": file_size,
            "width": None,
            "height": None,
            "aspect_ratio": None,
            "blur_score": None,
            "brightness": None,
            "color_variance": None,
            "text_density": None,
            "binary_ratio": None,
            "saturation": None,
            "flat_area_ratio": None,
            "reject_reasons": ["视频文件（已忽略）"],
            "filter_category": "video",
        }
    
    # 2. 文件大小检查
    if file_size < MIN_FILE_SIZE:
        reject_reasons.append(f"文件过小({file_size // 1024}KB < {MIN_FILE_SIZE // 1024}KB)")

    # 3. 文件名模式过滤（截图、缩略图、表情包等）
    if _check_filename_patterns(filename, t["exclude_filename_patterns"]):
        reject_reasons.append(f"文件名包含排除模式")
        filter_category = "screenshot"
    
    if _check_filename_regex(filename, t["exclude_filename_regex"]):
        reject_reasons.append(f"文件名匹配排除规则")
        filter_category = "screenshot"

    # 4. 动图检测
    ext = os.path.splitext(filename)[1].lower()
    if t["detect_animated_webp"] and ext == ".webp":
        if _is_animated_webp(img_path):
            reject_reasons.append("WEBP动图")
            filter_category = "animated"
    
    if t["detect_animated_png"] and ext == ".png":
        if _is_animated_png(img_path):
            reject_reasons.append("APNG动图")
            filter_category = "animated"

    # 5. 读取图片（大图降采样，防止高像素照片内存溢出被 OOM 击杀）
    try:
        img = Image.open(img_path)
        img.verify()        # 验证文件完整性
        img = Image.open(img_path)  # verify 后需重新打开
        img_format = (img.format or "").upper()
        has_camera_exif = _has_camera_exif(img)
        width, height = img.size    # 原始尺寸（用于截图/缩略图/宽高比判断）
        # JPEG 在解码阶段直接降采样，几乎不占额外内存
        if img.format == "JPEG" and width * height > _ANALYSIS_MAX_PIXELS:
            img.draft("RGB", (_ANALYSIS_SIDE, _ANALYSIS_SIDE))
        img_rgb = img.convert("RGB")
        # 非 JPEG 大图：解码后缩到统计足够的小图再算指标
        if img_rgb.width * img_rgb.height > _ANALYSIS_MAX_PIXELS:
            scale = (_ANALYSIS_MAX_PIXELS / (img_rgb.width * img_rgb.height)) ** 0.5
            img_rgb = img_rgb.resize(
                (max(1, int(img_rgb.width * scale)), max(1, int(img_rgb.height * scale))),
                Image.BILINEAR)
    except Exception as e:
        return {
            "rule_pass": False,
            "rule_enabled": True,
            "reject_reasons": [f"图片读取失败: {e}"] + reject_reasons,
            "file_size": file_size,
            **{k: None for k in ["width", "height", "aspect_ratio",
                                  "blur_score", "brightness", "color_variance",
                                  "text_density", "binary_ratio",
                                  "saturation", "flat_area_ratio"]},
            "filter_category": filter_category,
        }

    aspect_ratio = width / height

    # 6. 尺寸检查（缩略图过滤）
    if width < MIN_DIMENSION or height < MIN_DIMENSION:
        reject_reasons.append(f"尺寸过小({width}x{height} < {MIN_DIMENSION}x{MIN_DIMENSION})")
        filter_category = "thumbnail"
    
    # 检查是否为缩略图（宽高都小于阈值）
    if width < MAX_THUMBNAIL_SIZE and height < MAX_THUMBNAIL_SIZE:
        reject_reasons.append(f"疑似缩略图({width}x{height})")
        filter_category = "thumbnail"

    # 7. 宽高比检查
    if aspect_ratio < MIN_ASPECT_RATIO:
        reject_reasons.append(f"宽高比异常({aspect_ratio:.2f} < {MIN_ASPECT_RATIO})")
    if aspect_ratio > MAX_ASPECT_RATIO:
        reject_reasons.append(f"宽高比异常({aspect_ratio:.2f} > {MAX_ASPECT_RATIO})")
    
    # 8. EXIF软件标签检查（先于截图判定，供截图辅助信号使用）
    software_hit_value = None
    if t["exclude_software_tags"]:
        software_hit_value = _get_exif_software(img_path, t["exclude_software_tags"])
        if software_hit_value:
            reject_reasons.append("EXIF软件标签匹配")
            filter_category = "edited"

    # 8b. 手机截图判定：9:16 / 16:9 等宽高比也可能是正常拍摄/裁切比例，
    # 单独出现时绝不直接判截图；必须配合截图文件名、截图软件标签，
    # 或「PNG 且无相机厂商/机型 EXIF」等额外证据，避免误杀相机照片。
    filename_screenshot = filter_category == "screenshot"
    explicit_screenshot_signal = (
        filename_screenshot or _is_software_screenshot(software_hit_value)
    )
    png_no_camera = img_format == "PNG" and not has_camera_exif
    screenshot_aux = explicit_screenshot_signal or png_no_camera
    aspect_hit = _check_aspect_ratio_in_list(aspect_ratio, t["exclude_aspect_ratios"])
    resolution_hit = _check_resolution_in_list(width, height, t["exclude_resolutions"])
    screenshot_detected = False
    if aspect_hit and screenshot_aux:
        reject_reasons.append(f"疑似截图宽高比({aspect_ratio:.2f})")
        filter_category = "screenshot"
        screenshot_detected = True
    if resolution_hit and screenshot_aux:
        reject_reasons.append(f"疑似截图分辨率({width}x{height})")
        filter_category = "screenshot"
        screenshot_detected = True
    if resolution_hit and not screenshot_aux and not has_camera_exif:
        # 精确命中常见屏幕分辨率且无相机厂商/机型 EXIF：作为截图强特征
        reject_reasons.append(f"疑似截图分辨率({width}x{height})")
        filter_category = "screenshot"
        screenshot_detected = True

    # 9. 亮度检测
    brightness = get_brightness(img_rgb)
    if brightness < MIN_BRIGHTNESS:
        reject_reasons.append(f"亮度过低({brightness:.2f} < {MIN_BRIGHTNESS})")
    if brightness > MAX_BRIGHTNESS:
        reject_reasons.append(f"亮度过高({brightness:.2f} > {MAX_BRIGHTNESS})")

    # 10. 色彩方差检测
    color_variance = get_color_variance(img_rgb)
    if color_variance < MIN_COLOR_VARIANCE:
        reject_reasons.append(f"色彩过于单一({color_variance:.5f} < {MIN_COLOR_VARIANCE})")

    # 11. 模糊检测（硬性排除严重模糊）
    blur_score = get_laplacian_variance(img_rgb)
    if blur_score < MIN_BLUR_SCORE:
        reject_reasons.append(f"画面模糊({blur_score:.1f} < {MIN_BLUR_SCORE})")

    # 12. 无意义内容特征（content_filter 规则层）
    text_density = get_text_density(img_rgb)
    binary_ratio = get_binary_ratio(img_rgb)
    saturation = get_saturation(img_rgb)
    flat_area_ratio = get_flat_area_ratio(img_rgb)

    # 12a. 文档/资料类画面：书页、票据、板书、PPT、打印件、证件
    #      三个条件同时满足才判（高黑白占比 + 低饱和 + 有文字密度），
    #      避免误伤黑白老照片、雪景、高反差风景
    if t["content_enabled"] and t["reject_document_like"]:
        if (binary_ratio >= 0.70 and saturation <= 0.10 and text_density >= 3.0):
            reject_reasons.append(
                f"疑似文档/资料类画面(黑白占比{binary_ratio:.2f}, "
                f"饱和度{saturation:.2f}, 文字密度{text_density:.1f})")
            filter_category = "document"

    # 12b. 镜头被遮挡 / 大面积纯色：手指、裤兜、相机包内误触、空墙
    #      额外要求文字密度极低，避免把"纯色背景+清晰主体"的照片误判
    if t["content_enabled"] and t["reject_blocked_lens"]:
        if flat_area_ratio >= 0.72 and text_density < 3.0:
            reject_reasons.append(f"画面几乎纯色/疑似遮挡(单色占比{flat_area_ratio:.2f})")
            filter_category = "blocked"

    # 12c. 空场景弱判（风险略高，默认关闭）
    #      画面单调 + 几乎无边缘/细节 + 不够清晰，才算空场景
    if t["content_enabled"] and t["reject_empty_scene"]:
        if flat_area_ratio >= 0.45 and text_density < 1.5 and blur_score < 60:
            reject_reasons.append(f"疑似空场景/无主体(单色占比{flat_area_ratio:.2f})")
            filter_category = "empty"

    # 截图判定优先于文档/遮挡等次级画面特征，保证 prescan_category 稳定为 screenshot
    if screenshot_detected:
        filter_category = "screenshot"

    rule_pass = len(reject_reasons) == 0

    return {
        "rule_pass": rule_pass,
        "rule_enabled": True,
        "file_size": file_size,
        "width": width,
        "height": height,
        "aspect_ratio": aspect_ratio,
        "blur_score": blur_score,
        "brightness": brightness,
        "color_variance": color_variance,
        "text_density": text_density,
        "binary_ratio": binary_ratio,
        "saturation": saturation,
        "flat_area_ratio": flat_area_ratio,
        "reject_reasons": reject_reasons,
        "filter_category": filter_category,
    }


def batch_filter(img_paths: list[str]) -> list[tuple[str, dict]]:
    """
    批量处理一组照片路径，返回 [(path, result), ...]。
    适合在 score_photos.py 中批量预检。
    """
    results = []
    for path in img_paths:
        results.append((path, analyze_image_quality(path)))
    return results


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("用法: python filter_rules.py <图片路径>")
        sys.exit(1)

    path = sys.argv[1]
    result = analyze_image_quality(path)

    print(f"图片: {path}")
    print(f"规则过滤: {'启用' if result['rule_enabled'] else '禁用'}")
    print(f"规则通过: {'✅' if result['rule_pass'] else '❌'}")
    print(f"过滤类别: {result.get('filter_category', 'unknown')}")
    if result["reject_reasons"]:
        for r in result["reject_reasons"]:
            print(f"  不通过原因: {r}")
    if result["rule_enabled"] and result["file_size"]:
        print(f"  文件大小: {result['file_size'] // 1024}KB")
        if result["width"]:
            print(f"  尺寸: {result['width']}x{result['height']}")
            print(f"  宽高比: {result['aspect_ratio']:.2f}")
        if result["blur_score"]:
            print(f"  模糊分: {result['blur_score']:.1f}")
        if result["brightness"] is not None:
            print(f"  亮度: {result['brightness']:.3f}")
        if result["color_variance"] is not None:
            print(f"  色彩方差: {result['color_variance']:.5f}")
        if result.get("text_density") is not None:
            print(f"  文字密度: {result['text_density']:.2f}  "
                  f"黑白占比: {result['binary_ratio']:.2f}  "
                  f"饱和度: {result['saturation']:.3f}  "
                  f"单色块占比: {result['flat_area_ratio']:.2f}")