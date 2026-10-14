#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
orientation — 照片方向检查与修正（EXIF Orientation）

手机/相机拍摄的照片会在 EXIF 中写入 Orientation（方向）标签：
像素数据本身可能是"横躺"的，必须按标签旋转才是人眼看到的方向。

如果选片后不修正方向就裁切 / 缩放推送：
- 竖拍照片（Orientation 5~8）被当成横图处理，居中裁切把主体切掉
- 倒置照片（Orientation 3）会上下颠倒地推送到便利贴

用法（旋转到正确方向）：
    img = Image.open(path)
    img, orientation, rotated = exif_transpose(img, label=os.path.basename(path))

用法（只检查，不旋转）：
    img, orientation, rotated = exif_transpose(img, enabled=False)
"""

import logging

from PIL import Image

log = logging.getLogger(__name__)

# ─── EXIF Orientation 常量 ────────────────────────────────────────
ORIENTATION_TAG = 274          # 0x0112 Orientation 标签号
EXIF_IFD_POINTER = 0x8769      # 指向 Exif 子 IFD 的标签号（少数相机把方向写在这里）
ORIENTATION_NORMAL = 1         # 1 = 方向正常，无需处理

# 方向值 → (PIL 转置方式, 是否交换宽高, 人类可读说明)
# 2 水平镜像 | 3 旋转 180° | 4 垂直镜像 | 5 转置
# 6 顺时针 90° | 7 反对角线转置 | 8 逆时针 90°
ORIENTATION_TRANSPOSE = {
    2: (Image.Transpose.FLIP_LEFT_RIGHT, False, "水平镜像翻转"),
    3: (Image.Transpose.ROTATE_180, False, "旋转 180°"),
    4: (Image.Transpose.FLIP_TOP_BOTTOM, False, "垂直镜像翻转"),
    5: (Image.Transpose.TRANSPOSE, True, "对角线转置"),
    6: (Image.Transpose.ROTATE_270, True, "顺时针旋转 90°"),
    7: (Image.Transpose.TRANSVERSE, True, "反对角线转置"),
    8: (Image.Transpose.ROTATE_90, True, "逆时针旋转 90°"),
}


def _read_orientation_tag(img):
    """读取方向标签，取不到返回 None（先读 IFD0，再兜底读 Exif 子 IFD）"""
    try:
        exif = img.getexif()
        if not exif:
            return None

        value = exif.get(ORIENTATION_TAG)
        if value is None:
            # 少数古怪相机把方向标签写进 Exif 子 IFD，这里兜底
            try:
                value = exif.get_ifd(EXIF_IFD_POINTER).get(ORIENTATION_TAG)
            except Exception:
                value = None
        if value is None:
            return None

        return int(value)
    except Exception:
        # EXIF 解析失败不应让整张照片推送失败
        return None


def get_exif_orientation(img):
    """读取照片的方向值（1~8）。

    EXIF 缺失、标签损坏、取值越界时一律按 1（方向正常）处理，
    保证方向检查永远不会中断选片推送流程。
    """
    orientation = _read_orientation_tag(img)
    if orientation is None:
        return ORIENTATION_NORMAL

    if orientation < 1 or orientation > 8:
        # EXIF 预留给未来版本的值，无法解释就不旋转
        log.warning(f"照片方向值异常({orientation})，按方向正常处理")
        return ORIENTATION_NORMAL

    return orientation


def describe_orientation(orientation):
    """方向值的人类可读说明"""
    if orientation == ORIENTATION_NORMAL:
        return "方向正常"

    info = ORIENTATION_TRANSPOSE.get(orientation)
    if info is None:
        return f"未知方向值({orientation})"
    return info[2]


def _drop_orientation_tag(img):
    """清掉旋转后残留的方向元数据（EXIF / XMP / PNG raw profile）。

    否则带着旧方向标签的照片若被再次处理或预览，可能二次旋转，
    把已经转正的照片又转歪。
    """
    for key in ("exif", "Raw profile type exif", "XML:com.adobe.xmp", "xmp"):
        img.info.pop(key, None)


def exif_transpose(img, enabled=True, logger=None, label=""):
    """按 EXIF 方向把照片旋转到正确方向。

    Args:
        img:     PIL Image 对象（无需预先 load）
        enabled: False 时只检查方向，不旋转（供配置开关使用）
        logger:  日志记录器，默认用本模块 logger
        label:   照片标识（文件名），仅用于日志输出

    Returns:
        (img, orientation, rotated)：
            旋转后的图片、原图方向值（1~8）、本次是否发生了旋转
    """
    logger = logger or log
    prefix = f"{label} " if label else ""
    orientation = get_exif_orientation(img)
    info = ORIENTATION_TRANSPOSE.get(orientation)

    # 方向正常（或无法解释的值）→ 不需要旋转
    if info is None:
        if orientation != ORIENTATION_NORMAL:
            logger.warning(f"{prefix}照片方向值异常({orientation})，按原方向处理")
        else:
            logger.debug(f"{prefix}方向检查: 方向正常，无需旋转")
        return img, orientation, False

    if not enabled:
        logger.info(f"{prefix}方向检查: Orientation={orientation}（{info[2]}），"
                    f"自动旋转已在配置中关闭，保持原样")
        return img, orientation, False

    try:
        method, _, desc = info
        old_w, old_h = img.size
        out = img.transpose(method)
        _drop_orientation_tag(out)
        logger.info(f"🧭 方向修正: {prefix}Orientation={orientation}（{desc}），"
                    f"{old_w}x{old_h} → {out.size[0]}x{out.size[1]}")
        return out, orientation, True
    except Exception as e:
        # 旋转失败绝不阻塞推送，退回原图
        logger.warning(f"{prefix}方向修正失败（{desc}）: {e}，按原方向处理")
        return img, orientation, False
