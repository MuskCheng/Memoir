# -*- coding: utf-8 -*-
"""Acceptance regression tests for the v1.5.8 acceptance rework."""

import json

from PIL import Image, ImageDraw

from conftest import (
    ROOT, db_rows, deep_payload, env_factory, load_cfg, make_photo,
    parse_result, run_cli, run_python, save_cfg,
)


def _make_camera_jpeg(path, size, seed):
    """Create a textured JPEG carrying camera Make/Model EXIF."""
    make_photo(path, size, seed=seed, format="JPEG")
    img = Image.open(path)
    exif = img.getexif()
    exif[271] = "Apple"
    exif[272] = "iPhone 15 Pro"
    img.save(path, format="JPEG", quality=92, exif=exif)
    img.close()
    return path


def _ratio_responder(rec):
    kind = rec["kind"]
    ratio = rec.get("image_ratio") or 1.0
    if kind == "classify":
        if ratio > 1.45:
            return {"classification": "landscape", "reason": "环境开阔"}
        if ratio < 0.72:
            return {"classification": "portrait", "reason": "人物主体"}
        return {"classification": "other", "reason": "普通物品"}
    if kind == "deep":
        return deep_payload(8, 7, 6, 5, scene="landscape", classification="landscape")
    return {}


def _make_ui_screenshot_png(path, size=(1170, 2532)):
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, (245, 245, 245))
    d = ImageDraw.Draw(img)
    for y in range(40, size[1], 60):
        d.rectangle([60, y, size[0] - 80, y + 24], fill=(40, 80, 160))
    img.save(path, format="PNG")
    return path


def test_prescan_detects_phone_png_screenshots_with_zero_ai(env_factory):
    env = env_factory(responder=lambda rec: {})
    photos = env["photo_dir"]
    names = ["IMG_9001.PNG", "IMG_9002.PNG", "IMG_9003.PNG"]
    # 无 screenshot 关键字、无截图软件标签的 iOS / Android 屏幕比例 PNG
    make_photo(photos / names[0], (1170, 2532), seed=51, format="PNG")
    make_photo(photos / names[1], (1080, 2412), seed=52, format="PNG")
    # 典型浅底列表式界面截图：即使同时具备文档特征，分类仍应为 screenshot
    _make_ui_screenshot_png(photos / names[2], (1290, 2796))

    proc = run_cli("score.py", ["auto", "--build-index"], env["data_dir"], timeout=180)
    assert proc.returncode == 0, proc.stdout + proc.stderr

    rows = {r["file_name"]: r for r in db_rows(env["db_path"])}
    for name in names:
        r = rows[name]
        assert r["prescan_done"] == 1
        assert r["rule_pass"] == 0
        assert r["pipeline_status"] == "rule_failed"
        assert r["prescan_category"] == "screenshot"
        assert r["vlm_done"] == 0
        assert not (r["vlm_error"] or "")
    # 预扫描直接拦截：零 AI 调用
    assert env["server"].count() == 0


def test_phone_screen_resolution_does_not_kill_camera_or_normal_photos(env_factory):
    env = env_factory()
    photos = env["photo_dir"]
    names = [
        "camera_phone_size.jpg",
        "normal_3x2.jpg",
        "normal_4x3.jpg",
        "normal_portrait.jpg",
    ]
    _make_camera_jpeg(photos / names[0], (1170, 2532), seed=53)
    make_photo(photos / names[1], (900, 600), seed=54)
    make_photo(photos / names[2], (800, 600), seed=55)
    make_photo(photos / names[3], (600, 800), seed=56)

    code = r'''
import json, os
from config_module import load_config
import filter as filter_mod
photo_dir = load_config()["paths"]["photo_dir"]
names = ["camera_phone_size.jpg", "normal_3x2.jpg", "normal_4x3.jpg", "normal_portrait.jpg"]
out = {}
for n in names:
    r = filter_mod.analyze_image_quality(os.path.join(photo_dir, n))
    out[n] = {"rule_pass": r["rule_pass"], "category": r["filter_category"],
              "reasons": r["reject_reasons"]}
print("__RESULT__" + json.dumps(out, ensure_ascii=False))
'''
    res = parse_result(run_python(code, env["data_dir"], timeout=180))
    for name in names:
        assert res[name]["rule_pass"] is True, res[name]
        assert res[name]["category"] != "screenshot", res[name]


def test_mixed_library_after_rescan_has_zero_pending_and_100pct(env_factory):
    env = env_factory(responder=_ratio_responder)
    photos = env["photo_dir"]
    make_photo(photos / "land_a.jpg", (800, 500), seed=61)
    make_photo(photos / "land_b.jpg", (900, 600), seed=62)
    make_photo(photos / "port_a.jpg", (500, 800), seed=63)
    make_photo(photos / "other_a.jpg", (800, 800), seed=64)
    make_photo(photos / "IMG_7771.PNG", (1080, 2412), seed=65, format="PNG")

    proc1 = run_cli("score.py", ["auto", "--build-index"], env["data_dir"], timeout=180)
    assert proc1.returncode == 0, proc1.stdout + proc1.stderr
    proc2 = run_cli("score.py", ["rescan"], env["data_dir"], timeout=180)
    assert proc2.returncode == 0, proc2.stdout + proc2.stderr

    rows = db_rows(env["db_path"])
    assert len(rows) == 5
    assert sum(1 for r in rows if r["vlm_done"] == 1) == 3
    statuses = sorted(r["pipeline_status"] for r in rows)
    assert statuses.count("deep_done") == 3
    assert statuses.count("rule_failed") == 1
    assert statuses.count("classified_other") == 1

    code = r'''
import json, os, logging
from logging.handlers import RotatingFileHandler
root = logging.getLogger()
root.addHandler(RotatingFileHandler(
    os.path.join(os.environ["DATA_DIR"], "app_test.log"), encoding="utf-8"))
from webui import app as appmod
client = appmod.app.test_client()
stats_resp = client.get("/api/stats")
about_resp = client.get("/api/about")
print("__RESULT__" + json.dumps({
    "stats_code": stats_resp.status_code,
    "stats": stats_resp.get_json(),
    "about_code": about_resp.status_code,
    "about": about_resp.get_json(),
    "pending_count": appmod.process_mgr.get_pending_count(),
}, ensure_ascii=False))
'''
    res = parse_result(run_python(code, env["data_dir"]))
    assert res["stats_code"] == 200 and res["about_code"] == 200
    stats = res["stats"]["stats"]
    stages = res["stats"]["stages"]
    assert stats["total"] == 5
    assert stats["done"] == 3
    assert stats["pending"] == 0
    assert stats["error"] == 0
    assert stats["completion_total"] == 3
    assert stats["completion_rate"] == 100.0
    assert stages["prescan_excluded"] == 1
    assert stages["class_other"] == 1
    assert stages["deep_pending"] == 0
    assert res["pending_count"] == 0
    # 关于页复用同一统计口径
    about_stats = res["about"]["stats"]
    assert about_stats["pending"] == 0
    assert about_stats["done"] == 3
    assert about_stats["completion_total"] == 3
    assert about_stats["completion_rate"] == 100.0


def test_legacy_config_migration_adds_phone_screen_defaults_without_overwrite(env_factory):
    env = env_factory()
    cfg = load_cfg(env["data_dir"])
    cfg["filter_rules"] = {
        "enabled": True,
        "exclude_aspect_ratios": ["2:1"],
        "exclude_resolutions": ["1000x1000"],
    }
    save_cfg(env["data_dir"], cfg)

    code = r'''
import json
from config_module import load_config
c1 = load_config()
c2 = load_config()
print("__RESULT__" + json.dumps({
    "aspects": c1["filter_rules"]["exclude_aspect_ratios"],
    "resolutions": c1["filter_rules"]["exclude_resolutions"],
    "aspects2": c2["filter_rules"]["exclude_aspect_ratios"],
    "resolutions2": c2["filter_rules"]["exclude_resolutions"],
}, ensure_ascii=False))
'''
    res = parse_result(run_python(code, env["data_dir"]))
    aspects = res["aspects"]
    resolutions = res["resolutions"]
    for token in ("2:1", "9:19.5", "19.5:9", "9:20", "20:9", "9:21", "21:9"):
        assert token in aspects, token
    for token in ("1000x1000", "1170x2532", "2532x1170", "1290x2796",
                  "1080x2412", "1440x3200", "1640x2360"):
        assert token in resolutions, token
    # 幂等：重复加载不产生重复项
    assert len(aspects) == len(set(aspects))
    assert len(resolutions) == len(set(resolutions))
    assert res["aspects2"] == aspects
    assert res["resolutions2"] == resolutions


def test_static_contracts_prompt_quotes_and_dashboard_completion_fields():
    score_src = (ROOT / "score.py").read_text(encoding="utf-8")
    issues_line = next(line for line in score_src.splitlines() if '"issues":' in line)
    assert "若无则填「无」" in issues_line
    assert '若无则填"无"' not in issues_line

    app_js = (ROOT / "webui" / "static" / "js" / "app.js").read_text(encoding="utf-8")
    assert "completion_total" in app_js
    assert "completion_rate" in app_js
