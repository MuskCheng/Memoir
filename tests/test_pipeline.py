# -*- coding: utf-8 -*-
"""Acceptance tests for the three-stage photo pipeline (v1.5.8)."""

import json
import sqlite3
from pathlib import Path

import pytest

from conftest import (
    db_rows, deep_payload, make_black_photo, make_photo, make_screenshot,
    parse_result, run_cli, run_python,
)


def _ratio_responder(rec):
    kind = rec["kind"]
    ratio = rec.get("image_ratio") or 1.0
    if kind == "classify":
        if ratio > 1.45:
            return {"classification": "landscape", "reason": "环境开阔"}
        if ratio < 0.72:
            return {"classification": "portrait", "reason": "人物主体"}
        if abs(ratio - 1.0) < 0.08:
            return {"classification": "uncertain", "reason": "难以判断"}
        return {"classification": "other", "reason": "普通物品"}
    if kind == "deep":
        if ratio > 1.45:
            # 故意给中文旧场景值，验证归一化为英文枚举
            return deep_payload(8, 7, 6, 5, scene="夜景", classification="landscape")
        if ratio < 0.72:
            return deep_payload(6, 5, 7, 8, scene="portrait", classification="portrait",
                                subject="人物", memory="高", description="人物肖像")
        # uncertain 进入深度评分，最终分类为 landscape
        return deep_payload(8, 7, 6, 5, scene="landscape", classification="landscape",
                            description="不确定但最终风景")
    return {}


def test_threestage_pipeline_classification_deep_and_zero_ai_for_filtered(env_factory):
    env = env_factory(responder=_ratio_responder)
    photos = env["photo_dir"]
    make_photo(photos / "album_land.jpg", (800, 500), seed=1)       # landscape
    make_photo(photos / "album_port.jpg", (500, 800), seed=2)       # portrait
    make_photo(photos / "album_other.jpg", (800, 600), seed=3)      # other
    make_photo(photos / "album_uncertain.jpg", (700, 700), seed=4)  # uncertain -> deep
    make_black_photo(photos / "album_dark.jpg", (600, 400))         # pre-scan fail
    make_screenshot(photos / "album_screen.png", (1080, 1920))      # pre-scan fail

    proc = run_cli("score.py", ["auto", "--build-index"], env["data_dir"])
    assert proc.returncode == 0, proc.stdout + proc.stderr

    srv = env["server"]
    # 5 张通过预检照片进入分类；其中 other 终止，其余 3 张（land/port/uncertain）深度评分
    assert srv.count("classify") == 4, srv.calls
    assert srv.count("deep") == 3, srv.calls

    # 预检失败的两张（纯黑 + 截图）完全不产生 AI 调用（按比例识别：黑图 1.5 / 截图 0.5625）
    called_ratios = [c["image_ratio"] for c in srv.calls]
    assert not any(1.44 < r < 1.56 for r in called_ratios), called_ratios
    assert not any(r < 0.6 for r in called_ratios), called_ratios

    # 分类与深评使用同一配置模型；分类预算小、温度 0、关闭思考
    class_calls = [c for c in srv.calls if c["kind"] == "classify"]
    deep_calls = [c for c in srv.calls if c["kind"] == "deep"]
    for c in class_calls + deep_calls:
        assert c["model"] == "mock-vlm:4b"
        assert c["think"] is False and c["has_think_key"] is True
        assert max(c["image_size"]) <= (320 if c["kind"] == "classify" else 512)
    for c in class_calls:
        assert c["options"]["temperature"] == 0
        assert c["options"]["num_predict"] == 96
    for c in deep_calls:
        assert 0.1 <= c["options"]["temperature"] <= 0.2
        assert c["options"]["num_predict"] == 320

    rows = {r["file_name"]: r for r in db_rows(env["db_path"])}
    assert set(rows) == {
        "album_land.jpg", "album_port.jpg", "album_other.jpg",
        "album_uncertain.jpg", "album_dark.jpg", "album_screen.png",
    }

    # (1) 规则预检失败：持久化原因，清除/不产生 AI 结果
    for name in ("album_dark.jpg", "album_screen.png"):
        r = rows[name]
        assert r["prescan_done"] == 1
        assert r["rule_pass"] == 0
        assert r["pipeline_status"] == "rule_failed"
        assert r["vlm_done"] == 0
        assert r["vlm_score"] is None
        assert r["vlm_class"] is None
        assert not r["vlm_error"]
        reasons = json.loads(r["rule_reasons"] or "[]")
        assert isinstance(reasons, list) and len(reasons) >= 1
        assert r["prescan_category"] in ("blocked", "screenshot", "document", "thumbnail", "rule")

    # 正常照片没有被激进规则误杀
    for name in ("album_land.jpg", "album_port.jpg", "album_other.jpg", "album_uncertain.jpg"):
        assert rows[name]["rule_pass"] == 1 and rows[name]["prescan_done"] == 1

    # (2) other：终止、不深评、不保存分数、分类信息完整
    r_other = rows["album_other.jpg"]
    assert r_other["vlm_class"] == "other"
    assert r_other["vlm_final_class"] == "other"
    assert r_other["pipeline_status"] == "classified_other"
    assert r_other["vlm_done"] == 0
    assert r_other["vlm_score"] is None
    assert r_other["vlm_class_reason"] == "普通物品"
    assert r_other["vlm_class_model"] == "mock-vlm:4b"
    assert r_other["vlm_class_at"]

    # uncertain：进入深度评分并按最终分类保存
    r_unc = rows["album_uncertain.jpg"]
    assert r_unc["vlm_class"] == "uncertain"
    assert r_unc["vlm_done"] == 1
    assert r_unc["vlm_final_class"] == "landscape"
    assert r_unc["pipeline_status"] == "deep_done"

    # (3) 四维分数、加权总分（忽略模型自评 1.0）、英文场景、模型/时间
    r_land = rows["album_land.jpg"]
    assert r_land["vlm_done"] == 1
    assert r_land["vlm_class"] == "landscape"
    assert r_land["vlm_final_class"] == "landscape"
    assert (r_land["vlm_emotion"], r_land["vlm_content"],
            r_land["vlm_composition"], r_land["vlm_lighting"]) == (8.0, 7.0, 6.0, 5.0)
    expected = 8 * 0.35 + 7 * 0.30 + 6 * 0.20 + 5 * 0.15
    assert abs(r_land["vlm_score"] - expected) < 0.011, (r_land["vlm_score"], expected)
    assert r_land["vlm_scene"] == "night"  # 中文「夜景」归一化为英文枚举
    assert r_land["vlm_model"] == "mock-vlm:4b"
    assert r_land["vlm_class_model"] == "mock-vlm:4b"
    assert r_land["scored_at"] and r_land["vlm_class_at"]
    assert r_land["vlm_desc"] and r_land["vlm_tags"]
    assert r_land["vlm_severe"] == 0

    r_port = rows["album_port.jpg"]
    expected_port = 6 * 0.35 + 5 * 0.30 + 7 * 0.20 + 8 * 0.15
    assert abs(r_port["vlm_score"] - expected_port) < 0.011
    assert r_port["vlm_final_class"] == "portrait"
    assert r_port["vlm_scene"] == "portrait"

    # 阶段统计
    code = (
        "import json, score\n"
        "db = score.ScoreDB()\n"
        "print('__RESULT__' + json.dumps(db.get_stage_stats(), ensure_ascii=False))\n"
        "db.close()\n"
    )
    stats = parse_result(run_python(code, env["data_dir"]))
    assert stats["total"] == 6
    assert stats["prescan_done"] == 6
    assert stats["prescan_pass"] == 4
    assert stats["prescan_excluded"] == 2
    assert stats["class_landscape"] == 1
    assert stats["class_portrait"] == 1
    assert stats["class_other"] == 1
    assert stats["class_uncertain"] == 1
    assert stats["deep_done"] == 3
    assert stats["deep_failed"] == 0
    assert stats["deep_pending"] == 0

    # 日志包含阶段结果与排除原因，且不刷屏（每张一行左右）
    out = proc.stdout + proc.stderr
    assert "预检排除" in out and "🏷️ 分类" in out and "📈 预检" in out
    assert "四维" in out


def test_filter_disabled_passes_through_and_continues(env_factory):
    env = env_factory(
        overrides={"filter_rules": {"enabled": False}},
        responder=lambda rec: (
            {"classification": "landscape", "reason": "通过"}
            if rec["kind"] == "classify" else deep_payload(7, 7, 7, 7)
        ),
    )
    make_black_photo(env["photo_dir"] / "album_dark.jpg", (700, 500))

    proc = run_cli("score.py", ["auto", "--build-index"], env["data_dir"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert env["server"].count("classify") == 1
    assert env["server"].count("deep") == 1

    row = db_rows(env["db_path"])[0]
    assert row["rule_pass"] == 1
    assert row["prescan_done"] == 1
    assert row["prescan_category"] == "disabled"
    assert row["vlm_done"] == 1
    assert abs(row["vlm_score"] - 7.0) < 0.01


def test_exif_orientation_transposed_before_ai(env_factory):
    env = env_factory(
        responder=lambda rec: (
            {"classification": "portrait", "reason": "竖拍人像"}
            if rec["kind"] == "classify"
            else deep_payload(7, 7, 7, 7, classification="portrait", scene="portrait")
        ),
    )
    # 原始像素 800x600（横），EXIF Orientation=6 表示需顺时针旋转 90° → 实际竖图 600x800
    make_photo(env["photo_dir"] / "album_rotated.jpg", (800, 600),
               seed=8, exif_orientation=6)

    proc = run_cli("score.py", ["auto", "--build-index"], env["data_dir"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    calls = env["server"].calls
    class_call = next(c for c in calls if c["kind"] == "classify")
    deep_call = next(c for c in calls if c["kind"] == "deep")
    # 分类 max_side=320 → 旋转后应为 240x320；深评 max_side=512 → 384x512
    assert class_call["image_size"][1] > class_call["image_size"][0], class_call["image_size"]
    assert deep_call["image_size"][1] > deep_call["image_size"][0], deep_call["image_size"]
    assert max(deep_call["image_size"]) == 512
    row = db_rows(env["db_path"])[0]
    assert row["vlm_done"] == 1 and row["vlm_final_class"] == "portrait"


def test_custom_weights_and_severe_issue_penalty(env_factory):
    env = env_factory(
        overrides={"scoring": {
            "dimension_weights": {
                "emotion": 0.1, "content": 0.2, "composition": 0.3, "lighting": 0.4
            },
            "severe_issue_penalty": 2.0,
        }},
        responder=lambda rec: (
            {"classification": "landscape", "reason": "风景"}
            if rec["kind"] == "classify"
            else deep_payload(8, 7, 6, 5, scene="landscape",
                              classification="landscape", issues="画面模糊且有遮挡")
        ),
    )
    make_photo(env["photo_dir"] / "album_severe.jpg", (800, 600), seed=9)
    proc = run_cli("score.py", ["auto", "--build-index"], env["data_dir"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    row = db_rows(env["db_path"])[0]
    weighted = 8 * 0.1 + 7 * 0.2 + 6 * 0.3 + 5 * 0.4  # 6.0
    assert abs(row["vlm_score"] - (weighted - 2.0)) < 0.011
    assert row["vlm_severe"] == 1
