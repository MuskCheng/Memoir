# -*- coding: utf-8 -*-
"""v1.5.9 智能裁切（保人脸/主体）+ 水印避让 + 配置迁移测试。"""

import json

import pytest
from PIL import Image

import config_module
import smart_crop
from conftest import ROOT, write_config, run_python, parse_result


# ─── VLM 主体位置解析 ─────────────────────────────────────────────

def test_parse_subject_pos_formats():
    assert smart_crop.parse_subject_pos({"x": 0.2, "y": 0.8}) == {"x": 0.2, "y": 0.8}
    assert smart_crop.parse_subject_pos('{"x": 1.5, "y": -0.2}') == {"x": 1.0, "y": 0.0}
    assert smart_crop.parse_subject_pos("右下") == {"x": 0.8333, "y": 0.8333}
    assert smart_crop.parse_subject_pos("top-left") == {"x": 0.1667, "y": 0.1667}
    assert smart_crop.parse_subject_pos([0.3, 0.4]) == {"x": 0.3, "y": 0.4}
    for bad in (None, "", "无", "unknown", {"x": "abc", "y": 1}, {"foo": 1}):
        assert smart_crop.parse_subject_pos(bad) is None


# ─── 裁切窗几何 ──────────────────────────────────────────────────

def test_vertical_face_keeps_head_and_upper_body():
    # 竖图 900x1600（3:4 原图），人脸在上半部
    face = [{"x": 350, "y": 180, "w": 200, "h": 220}]
    plan = smart_crop.compute_crop_plan(900, 1600, 400, 300, faces=face)
    assert plan["source"] == "face"
    assert plan["width"] == 900
    assert plan["height"] == 675  # 900 / (4/3)
    # 人脸完整在裁切窗内
    assert plan["top"] <= 180 and plan["top"] + plan["height"] >= 400
    # 比原居中（top=462）更靠上，保留头部与上半身，裁底部
    assert plan["top"] < (1600 - 675) // 2
    # 头顶留白合理（约脸高的 0.4-0.6 倍或窗高 10%-15%）
    headroom = 180 - plan["top"]
    assert 0.25 * 220 <= headroom <= 0.75 * 220 + 0.15 * 675
    # 输出尺寸精确 4:3 且不越界
    assert 0 <= plan["left"] and plan["left"] + plan["width"] <= 900
    assert plan["top"] + plan["height"] <= 1600


def test_horizontal_face_offsets_crop_to_subject():
    faces_left = [{"x": 80, "y": 260, "w": 150, "h": 170}]
    faces_right = [{"x": 1360, "y": 260, "w": 150, "h": 170}]
    p_left = smart_crop.compute_crop_plan(1600, 900, 400, 300, faces=faces_left)
    p_right = smart_crop.compute_crop_plan(1600, 900, 400, 300, faces=faces_right)
    center_left = (1600 - 1200) // 2
    assert p_left["source"] == "face" and p_right["source"] == "face"
    assert p_left["height"] == 900 and p_left["width"] == 1200
    assert p_left["left"] < center_left
    assert p_right["left"] > center_left
    # 人脸完整落在裁切窗内
    for plan, face in ((p_left, faces_left[0]), (p_right, faces_right[0])):
        assert plan["left"] <= face["x"]
        assert plan["left"] + plan["width"] >= face["x"] + face["w"]
        assert 0 <= plan["left"] <= 1600 - 1200


def test_multiple_faces_prioritize_largest_when_cannot_fit():
    # 三个人离得很远，4:3 窗口放不下 → 以最大/最靠前的人脸为中心
    faces = [
        {"x": 80, "y": 260, "w": 180, "h": 200},   # 最大
        {"x": 700, "y": 280, "w": 120, "h": 140},
        {"x": 1400, "y": 280, "w": 110, "h": 130},
    ]
    plan = smart_crop.compute_crop_plan(1800, 900, 400, 300, faces=faces)
    assert plan["source"] == "face"
    used = plan["used_faces"]
    assert used and used[0]["x"] == 80
    assert plan["left"] <= 80 and plan["left"] + plan["width"] >= 260


def test_two_people_fit_in_same_crop():
    faces = [
        {"x": 300, "y": 300, "w": 200, "h": 220},
        {"x": 900, "y": 300, "w": 160, "h": 180},
    ]
    plan = smart_crop.compute_crop_plan(1400, 900, 400, 300, faces=faces)
    assert plan["source"] == "face"
    assert len(plan["used_faces"]) == 2
    assert plan["left"] <= 300 and plan["left"] + plan["width"] >= 1060


def test_no_face_vertical_bias_and_square_center():
    p_tall = smart_crop.compute_crop_plan(900, 1600, 400, 300)
    assert p_tall["source"] == "fallback"
    assert p_tall["top"] < (1600 - 675) // 2  # 竖图略上移
    p_square = smart_crop.compute_crop_plan(1200, 1200, 400, 300)
    assert p_square["source"] == "center"
    assert p_square["top"] == (1200 - 900) // 2
    p_wide = smart_crop.compute_crop_plan(1600, 900, 400, 300)
    assert p_wide["source"] == "center"
    assert p_wide["left"] == (1600 - 1200) // 2


def test_vlm_subject_pos_fallback_mild_shift():
    # 无人脸，VLM 指示主体在左上 → 裁切窗向该方向移动，但只做温和修正
    plan = smart_crop.compute_crop_plan(
        1600, 900, 400, 300, vlm_subject_pos={"x": 0.3, "y": 0.5},
        cfg={"image_processing": {"smart_crop_vlm_strength": 0.5}})
    center = (1600 - 1200) // 2
    assert plan["source"] == "vlm"
    assert plan["left"] < center
    assert plan["left"] > 0  # 温和修正，不直接贴边


def test_face_wins_over_vlm():
    plan = smart_crop.compute_crop_plan(
        900, 1600, 400, 300,
        faces=[{"x": 350, "y": 180, "w": 200, "h": 220}],
        vlm_subject_pos={"x": 0.9, "y": 0.9})
    assert plan["source"] == "face"


# ─── 水印避让 ────────────────────────────────────────────────────

def test_watermark_avoidance_moves_off_face():
    # 输出 400x300；人脸覆盖右下角
    face_br = [{"x": 280, "y": 200, "w": 120, "h": 100}]
    pos = smart_crop.choose_watermark_position(400, 300, face_br, 80, 14)
    assert pos != "br"
    assert pos in ("bl", "tr", "tl")
    # 无人脸/关闭避让 → 保持右下
    assert smart_crop.choose_watermark_position(400, 300, [], 80, 14) == "br"
    assert smart_crop.choose_watermark_position(
        400, 300, face_br, 80, 14,
        cfg={"image_processing": {"smart_crop_watermark_avoid": False}}) == "br"
    # 脸在左上 → 右下不冲突
    face_tl = [{"x": 10, "y": 10, "w": 80, "h": 80}]
    assert smart_crop.choose_watermark_position(400, 300, face_tl, 80, 14) == "br"
    # 映射到输出坐标
    mapped = smart_crop.map_faces_to_output(
        [{"x": 0, "y": 0, "w": 400, "h": 300}], (0, 0, 800, 600), 400, 300)
    assert mapped[0]["x"] == 0 and mapped[0]["w"] == 200 and mapped[0]["h"] == 150


# ─── 推送处理流程与回退（通过子进程导入 push，避免其 Windows stdout 包装干扰 pytest）──

def _run_push_code(tmp_path, code, overrides=None):
    data_dir = tmp_path / "data"
    photo_dir = tmp_path / "photos"
    cfg = write_config(data_dir, photo_dir, "http://127.0.0.1:1", overrides=overrides)
    env = {"DATA_DIR": str(data_dir)}
    proc = run_python(code, data_dir, extra_env=env)
    return parse_result(proc), data_dir, cfg


def _make_image(path, size):
    """生成渐变图（纯色图不同裁切区域编码后可能完全相同，无法验证裁切差异）。"""
    import numpy as np
    w, h = size
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    arr[:, :, 0] = np.linspace(20, 240, w, dtype=np.uint8)[None, :]
    arr[:, :, 1] = np.linspace(240, 20, h, dtype=np.uint8)[:, None]
    arr[:, :, 2] = 128
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr, "RGB").save(path, "JPEG", quality=90)
    return str(path)


def test_process_image_smart_crop_integration(tmp_path):
    src = _make_image(tmp_path / "src.jpg", (900, 1600))
    out = tmp_path / "out.jpg"
    code = f"""
import json
from PIL import Image
import push, smart_crop
smart_crop.detect_faces = lambda img, cfg=None: [{{"x": 350, "y": 180, "w": 200, "h": 220}}]
push.load_vlm_subject_pos = lambda p: None
cfg = {{"image_processing": {{
    "output_width": 400, "output_height": 300, "jpeg_quality": 85,
    "exif_auto_rotate": True, "smart_crop": True, "watermark_enabled": False,
}}}}
ok = push.process_image(r"{src}", r"{out}", "2026-12-22", cfg)
size = list(Image.open(r"{out}").size) if ok else None
print("__RESULT__" + json.dumps({{"ok": ok, "size": size}}))
"""
    res, _, _ = _run_push_code(tmp_path, code)
    assert res["ok"] is True and res["size"] == [400, 300]


def test_process_image_detection_failure_falls_back_to_center(tmp_path):
    src = _make_image(tmp_path / "src.jpg", (900, 1600))
    out = tmp_path / "out.jpg"
    code = f"""
import json
from PIL import Image
import push, smart_crop
def boom(img, cfg=None):
    raise RuntimeError("cv2 broken")
smart_crop.detect_faces = boom
cfg = {{"image_processing": {{
    "output_width": 400, "output_height": 300, "jpeg_quality": 85,
    "exif_auto_rotate": True, "smart_crop": True, "watermark_enabled": False,
}}}}
ok = push.process_image(r"{src}", r"{out}", "2026-12-22", cfg)
size = list(Image.open(r"{out}").size) if ok else None
print("__RESULT__" + json.dumps({{"ok": ok, "size": size}}))
"""
    res, _, _ = _run_push_code(tmp_path, code)
    assert res["ok"] is True and res["size"] == [400, 300]


def test_process_image_smart_crop_disabled_matches_center(tmp_path):
    src = _make_image(tmp_path / "src.jpg", (900, 1600))
    out_on = tmp_path / "on.jpg"
    out_off = tmp_path / "off.jpg"
    code = f"""
import json
from PIL import Image
import push, smart_crop
push.load_vlm_subject_pos = lambda p: None
base = {{"output_width": 400, "output_height": 300, "jpeg_quality": 85,
         "exif_auto_rotate": True, "watermark_enabled": False}}
smart_crop.detect_faces = lambda img, cfg=None: [{{"x": 350, "y": 180, "w": 200, "h": 220}}]
ok_on = push.process_image(r"{src}", r"{out_on}", "2026-12-22",
                           {{"image_processing": dict(base, smart_crop=True)}})
calls = []
def marker(img, cfg=None):
    calls.append(1)
    return []
smart_crop.detect_faces = marker
ok_off = push.process_image(r"{src}", r"{out_off}", "2026-12-22",
                            {{"image_processing": dict(base, smart_crop=False)}})
print("__RESULT__" + json.dumps({{"ok_on": ok_on, "ok_off": ok_off, "calls": len(calls)}}))
"""
    res, _, _ = _run_push_code(tmp_path, code)
    assert res == {"ok_on": True, "ok_off": True, "calls": 0}
    assert out_on.read_bytes() != out_off.read_bytes()


def test_add_watermark_default_position_unchanged(tmp_path):
    out = tmp_path / "wm.jpg"
    code = f"""
import json
from PIL import Image
import push
push.WATERMARK_ENABLED = True
img = Image.new("RGB", (400, 300), (255, 255, 255))
res = push.add_watermark(img, "2026-12-22")
res.save(r"{out}", "JPEG", quality=100)
br = sum(1 for x in range(300, 400) for y in range(250, 300) if res.getpixel((x, y))[0] < 60)
tl = sum(1 for x in range(0, 100) for y in range(0, 50) if res.getpixel((x, y))[0] < 250)
print("__RESULT__" + json.dumps({{"br_dark": br, "tl_dark": tl}}))
"""
    res, _, _ = _run_push_code(tmp_path, code)
    assert res["br_dark"] > 0
    assert res["tl_dark"] == 0


def test_process_image_log_records_anchor_source(tmp_path):
    src = _make_image(tmp_path / "src.jpg", (900, 1600))
    out = tmp_path / "out.jpg"
    code = f"""
import json
import push, smart_crop
smart_crop.detect_faces = lambda img, cfg=None: [{{"x": 350, "y": 180, "w": 200, "h": 220}}]
push.load_vlm_subject_pos = lambda p: None
cfg = {{"image_processing": {{
    "output_width": 400, "output_height": 300, "jpeg_quality": 85,
    "exif_auto_rotate": True, "smart_crop": True, "watermark_enabled": False,
}}}}
ok = push.process_image(r"{src}", r"{out}", "2026-12-22", cfg)
print("__RESULT__" + json.dumps({{"ok": ok}}))
"""
    res, data_dir, _ = _run_push_code(tmp_path, code)
    assert res["ok"] is True
    log_text = ""
    for candidate in (data_dir / "test.log", ROOT / "photopush.log"):
        if candidate.is_file():
            log_text = candidate.read_text(encoding="utf-8", errors="replace")
            if "裁切[" in log_text:
                break
    assert "裁切[face]" in log_text
    assert "人脸 1 个" in log_text


# ─── 人脸检测真实模型/回退冒烟 ─────────────────────────────────────

def test_detect_faces_runs_with_model_or_haar():
    img = Image.new("RGB", (640, 480), (200, 200, 200))
    faces = smart_crop.detect_faces(img, cfg={"image_processing": {}})
    assert isinstance(faces, list)


def test_yunet_model_file_loads_if_present():
    path = ROOT / "models" / "face_detection_yunet_2023mar.onnx"
    if not path.is_file():
        pytest.skip("YuNet 模型文件不存在，运行时回退 Haar 级联")
    cv2 = smart_crop._import_cv2()
    detector = cv2.FaceDetectorYN.create(str(path), "", (320, 240), 0.6, 0.3, 5000)
    assert detector is not None


# ─── 配置默认值与迁移 ─────────────────────────────────────────────

def test_config_smart_crop_defaults_and_idempotent_migration():
    defaults = config_module.DEFAULT_CONFIG["image_processing"]
    for key in ("smart_crop", "smart_crop_headroom_ratio", "smart_crop_vertical_bias",
                "smart_crop_watermark_avoid", "smart_crop_face_model"):
        assert key in defaults
    assert defaults["smart_crop"] is True
    assert defaults["smart_crop_watermark_avoid"] is True
    assert "vlm_subject_pos" in [c[0] for c in config_module.EXTRA_SCORE_COLUMNS]

    cfg = {"image_processing": {"smart_crop": False, "output_width": 400}}
    config_module._apply_migrations(cfg)
    assert cfg["image_processing"]["smart_crop"] is False  # 不覆盖用户值
    assert cfg["image_processing"]["output_width"] == 400
    assert cfg["image_processing"]["smart_crop_headroom_ratio"] == defaults["smart_crop_headroom_ratio"]
    before = dict(cfg["image_processing"])
    config_module._apply_migrations(cfg)
    assert cfg["image_processing"] == before  # 幂等
    # 非 dict 也能补齐
    cfg2 = {"image_processing": None}
    config_module._apply_migrations(cfg2)
    assert cfg2["image_processing"]["smart_crop"] is True
