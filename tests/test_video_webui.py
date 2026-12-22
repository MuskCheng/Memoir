# -*- coding: utf-8 -*-
"""Acceptance tests for video exclusion, WebUI/API/stats and config migration."""

import json
from pathlib import Path

from conftest import (
    ROOT, db_rows, env_factory, init_db, insert_score_row, make_photo,
    parse_result, run_cli, run_python, save_cfg, load_cfg,
)

VIDEO_NAMES = ["clip.mp4", "clip.mov", "clip.webm", "clip.avi", "clip.mkv", "clip.m4v", "clip.MP4"]


def _make_mixed_dir(photo_dir):
    make_photo(photo_dir / "good_a.jpg", (800, 500), seed=101)
    make_photo(photo_dir / "good_b.jpg", (500, 800), seed=102)
    for i, name in enumerate(VIDEO_NAMES):
        (photo_dir / name).write_bytes(b"\x00\x00\x00\x18ftypmp42" + bytes([i]) * 64)
    (photo_dir / "notes.txt").write_text("not an image", encoding="utf-8")
    (photo_dir / "song.mp3").write_bytes(b"ID3fakeaudio")


def test_mixed_dir_ignores_videos_everywhere_and_never_opens_them(env_factory):
    from conftest import deep_payload

    def responder(rec):
        if rec["kind"] == "classify":
            ratio = rec.get("image_ratio") or 1.0
            cls = "portrait" if ratio < 0.72 else "landscape"
            return {"classification": cls, "reason": "ok"}
        if rec["kind"] == "deep":
            return deep_payload(8, 7, 6, 5, scene="landscape", classification="landscape")
        return {}

    env = env_factory(responder=responder)
    _make_mixed_dir(env["photo_dir"])

    code = r'''
import json, os, glob
from pathlib import Path
import PIL.Image as PILImage
orig_open = PILImage.open
opened = []
def guarded_open(fp, *a, **kw):
    name = str(fp)
    opened.append(name)
    low = name.lower()
    if low.endswith((".mp4", ".mov", ".webm", ".avi", ".mkv", ".m4v", ".mp3", ".txt")):
        raise AssertionError("video/non-image opened by Pillow: " + name)
    return orig_open(fp, *a, **kw)
PILImage.open = guarded_open

import score, filter as filter_mod
from pathlib import Path as _P
photo_dir = score.CFG["paths"]["photo_dir"]
# 直接调用规则层处理视频也必须早退，不触碰 Pillow
v = filter_mod.analyze_image_quality(os.path.join(photo_dir, "clip.mp4"))
index_file = score.CFG["paths"]["index_file"]
records = score.disk_scan(photo_dir)
open(index_file, "w", encoding="utf-8").write("\n".join(records) + "\n")
db = score.ScoreDB()
score.scan_photos(index_file, db)
processed = score.process_pending(db)
stats = db.get_stage_stats()
rows = [dict(r) for r in db.conn.execute(
    "SELECT file_name, vlm_done, prescan_done, rule_pass, pipeline_status FROM photo_scores ORDER BY file_name"
).fetchall()]
# 模拟老版本遗留的视频记录：重评/同步时应被清理
score._insert_video_legacy = True
import hashlib
db.conn.execute(
    """INSERT OR IGNORE INTO photo_scores
       (file_hash, file_path, file_name, file_size, mtime, vlm_done, rule_pass, vlm_score)
       VALUES (?,?,?,?,?,1,1,7.7)""",
    ("legacyvideo", os.path.join(photo_dir, "clip.webm"), "clip.webm", 10, 1.0))
db.conn.commit()
db.cleanup_video_records()
conn_names = [r[0] for r in db.conn.execute("SELECT file_name FROM photo_scores").fetchall()]
db.close()
print("__RESULT__" + json.dumps({
    "filter_video": [v.get("filter_category"), v.get("rule_pass")],
    "records": records,
    "processed": processed,
    "stats": stats,
    "rows": rows,
    "conn_names": conn_names,
    "opened": opened,
}, ensure_ascii=False))
'''
    res = parse_result(run_python(code, env["data_dir"]))
    assert res["filter_video"] == ["video", False], res
    assert sorted(Path(p).name for p in res["records"]) == ["good_a.jpg", "good_b.jpg"], res
    assert res["processed"] == 2
    assert res["stats"]["total"] == 2 and res["stats"]["deep_done"] == 2
    assert res["stats"]["deep_failed"] == 0 and res["stats"]["prescan_excluded"] == 0
    names = {r["file_name"] for r in res["rows"]}
    assert names == {"good_a.jpg", "good_b.jpg"}
    assert all(r["vlm_done"] == 1 for r in res["rows"])
    assert res["conn_names"] and set(res["conn_names"]) == {"good_a.jpg", "good_b.jpg"}
    # Pillow 只打开了真实图片
    for p in res["opened"]:
        assert str(p).lower().endswith((".jpg", ".jpeg")), p
    # 只有真实图片调用了 AI（2 张 * (分类+深评)），视频 0 次
    assert env["server"].count("classify") == 2
    assert env["server"].count("deep") == 2

    # CLI 入口（index/auto/rescan）也完全忽略视频，不产生任何视频记录/错误
    env2 = env_factory(responder=responder)
    _make_mixed_dir(env2["photo_dir"])
    proc = run_cli("score.py", ["auto", "--build-index"], env2["data_dir"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    rows = db_rows(env2["db_path"])
    names2 = {r["file_name"] for r in rows}
    assert names2 == {"good_a.jpg", "good_b.jpg"}, names2
    assert all(not (r.get("vlm_error") or "") for r in rows)
    idx_lines = [l.strip() for l in env2["index_file"].read_text(encoding="utf-8").splitlines() if l.strip()]
    assert sorted(Path(p).name for p in idx_lines) == ["good_a.jpg", "good_b.jpg"]
    assert env2["server"].count() == 4

    proc2 = run_cli("score.py", ["rescan"], env2["data_dir"])
    assert proc2.returncode == 0, proc2.stdout + proc2.stderr
    rows2 = db_rows(env2["db_path"])
    assert {r["file_name"] for r in rows2} == {"good_a.jpg", "good_b.jpg"}
    assert all(not (r.get("vlm_error") or "") for r in rows2)
    # 视频文件名不出现在日志/索引/数据库中，且没有 video/视频 相关错误记录
    log_text = (env2["data_dir"] / "test.log").read_text(encoding="utf-8", errors="replace")
    for vn in VIDEO_NAMES:
        assert vn not in log_text, vn


def _seed_webui_db(db_path):
    init_db(db_path)
    insert_score_row(
        db_path,
        file_hash="h-land", file_path="new_land.jpg", file_name="new_land.jpg",
        shoot_date="2026:05:01 09:00:00", year=2026,
        rule_pass=1, prescan_done=1, pipeline_status="deep_done",
        vlm_done=1, vlm_score=6.85, vlm_scene="landscape",
        vlm_class="landscape", vlm_final_class="landscape", vlm_class_reason="环境开阔",
        vlm_emotion=8, vlm_content=7, vlm_composition=6, vlm_lighting=5,
        vlm_desc="湖边日落", vlm_tags="日落,风景", vlm_subject="风景",
        vlm_shot="全景", vlm_memory="高", vlm_issues="无", vlm_severe=0,
        vlm_model="m-deep", vlm_class_model="m-class", vlm_class_at="2026-05-02 10:00:00",
        scored_at="2026-05-02 10:01:00",
    )
    insert_score_row(
        db_path,
        file_hash="h-port", file_path="new_port.jpg", file_name="new_port.jpg",
        shoot_date="2026:05:03 09:00:00", year=2026,
        rule_pass=1, prescan_done=1, pipeline_status="deep_done",
        vlm_done=1, vlm_score=7.5, vlm_scene="portrait",
        vlm_class="portrait", vlm_final_class="portrait", vlm_class_reason="人物主体",
        vlm_emotion=9, vlm_content=8, vlm_composition=7, vlm_lighting=6,
        vlm_desc="人物肖像", vlm_tags="人像", vlm_subject="人物",
        vlm_shot="中景", vlm_memory="高", vlm_issues="无", vlm_severe=0,
        vlm_model="m-deep", vlm_class_model="m-class", vlm_class_at="2026-05-04 10:00:00",
        scored_at="2026-05-04 10:01:00",
    )
    # 仅做初步分类为 other：不进入已评分图库
    insert_score_row(
        db_path,
        file_hash="h-other", file_path="other.jpg", file_name="other.jpg",
        shoot_date="2026:05:05 09:00:00", year=2026,
        rule_pass=1, prescan_done=1, pipeline_status="classified_other",
        vlm_done=0, vlm_class="other", vlm_class_reason="静物",
        vlm_class_model="m-class", vlm_class_at="2026-05-05 10:00:00",
    )
    # 预检失败：不进入已评分图库
    insert_score_row(
        db_path,
        file_hash="h-fail", file_path="pre_fail.jpg", file_name="pre_fail.jpg",
        shoot_date="2026:05:06 09:00:00", year=2026,
        rule_pass=0, prescan_done=1, pipeline_status="rule_failed",
        rule_reasons='["画面过暗"]', vlm_done=0,
    )
    # 老版本已评分记录（无新字段，中文场景）
    insert_score_row(
        db_path,
        file_hash="h-legacy", file_path="legacy.jpg", file_name="legacy.jpg",
        shoot_date="2025:04:01 09:00:00", year=2025,
        rule_pass=1, vlm_done=1, vlm_score=7.2, vlm_scene="风景",
        vlm_desc="老照片", vlm_tags="旧,风景", vlm_subject="风景",
        vlm_shot="全景", vlm_memory="中", scored_at="2026-01-01 09:00:00",
    )
    # 已过预检等待分类
    insert_score_row(
        db_path,
        file_hash="h-pending", file_path="pending.jpg", file_name="pending.jpg",
        shoot_date="2026:05:07 09:00:00", year=2026,
        rule_pass=1, prescan_done=1, pipeline_status="prescan_done", vlm_done=0,
    )


def test_webui_stats_scored_photos_api_new_and_legacy(env_factory):
    env = env_factory(responder=lambda rec: {})
    _seed_webui_db(env["db_path"])

    code = r'''
import json, os, logging
from logging.handlers import RotatingFileHandler
root = logging.getLogger()
root.addHandler(RotatingFileHandler(os.path.join(os.environ["DATA_DIR"], "app_test.log"), encoding="utf-8"))
from webui import app as appmod
client = appmod.app.test_client()
stats = client.get("/api/stats")
scored = client.get("/api/scored-photos?limit=100")
legacy_scene_filter = client.get("/api/scored-photos?scene=" + "%E9%A3%8E%E6%99%AF")  # 风景
legacy_portrait_filter = client.get("/api/scored-photos?scene=" + "%E4%BA%BA%E5%83%8F")  # 人像
eng_land_filter = client.get("/api/scored-photos?scene=landscape")
eng_port_filter = client.get("/api/scored-photos?scene=portrait")
page = client.get("/")
print("__RESULT__" + json.dumps({
    "stats_code": stats.status_code,
    "stats": stats.get_json(),
    "scored_code": scored.status_code,
    "scored": scored.get_json(),
    "filter_land_legacy": [p["file_name"] for p in legacy_scene_filter.get_json()["photos"]],
    "filter_port_legacy": [p["file_name"] for p in legacy_portrait_filter.get_json()["photos"]],
    "filter_land_eng": [p["file_name"] for p in eng_land_filter.get_json()["photos"]],
    "filter_port_eng": [p["file_name"] for p in eng_port_filter.get_json()["photos"]],
    "page_code": page.status_code,
    "page_has_rescan": "rescan-modal" in page.get_data(as_text=True),
}, ensure_ascii=False))
'''
    res = parse_result(run_python(code, env["data_dir"]))
    assert res["stats_code"] == 200
    stats = res["stats"]
    assert "stages" in stats and "stages" in stats["stats"]
    # 保留原有总数/完成/待处理/错误字段；待处理只统计仍可继续处理的照片
    assert stats["stats"]["total"] == 6
    assert stats["stats"]["done"] == 3
    assert stats["stats"]["pending"] == 1
    assert stats["stats"]["error"] == 0
    # 完成率分母排除预检排除与分类 other 的终态记录
    assert stats["stats"]["completion_total"] == 4
    assert stats["stats"]["completion_rate"] == 75.0
    stages = stats["stages"]
    assert stages["total"] == 6
    assert stages["prescan_done"] == 5
    assert stages["prescan_pass"] == 4
    assert stages["prescan_excluded"] == 1
    assert stages["class_landscape"] == 1
    assert stages["class_portrait"] == 1
    assert stages["class_other"] == 1
    assert stages["class_uncertain"] == 0
    assert stages["deep_done"] == 3
    assert stages["deep_failed"] == 0
    assert stages["deep_pending"] == 1
    assert stats["stats"]["stages"] == stages

    assert res["scored_code"] == 200
    scored = res["scored"]
    names = {p["file_name"] for p in scored["photos"]}
    assert names == {"new_land.jpg", "new_port.jpg", "legacy.jpg"}, scored
    by_name = {p["file_name"]: p for p in scored["photos"]}
    land = by_name["new_land.jpg"]
    assert land["classification"] == "landscape"
    assert land["pre_classification"] == "landscape"
    assert land["class_reason"] == "环境开阔"
    assert [land["emotion"], land["content"], land["composition"], land["lighting"]] == [8, 7, 6, 5]
    assert land["scene"] == "landscape" and land["scene_raw"] == "landscape"
    assert land["model"] == "m-deep" and land["class_model"] == "m-class"
    assert land["class_at"] == "2026-05-02 10:00:00"
    assert land["subject"] == "风景" and land["shot"] == "全景" and land["memory"] == "高"
    assert land["issues"] == "无" and land["severe"] is False
    # 老记录缺字段时不报错，优雅降级
    legacy = by_name["legacy.jpg"]
    assert legacy["classification"] == ""
    assert legacy["class_reason"] == ""
    assert legacy["emotion"] is None and legacy["content"] is None
    assert legacy["composition"] is None and legacy["lighting"] is None
    assert legacy["scene"] == "landscape" and legacy["scene_raw"] == "风景"
    assert legacy["model"] == "" and legacy["class_model"] == ""
    # 场景列表只输出英文枚举
    assert set(scored["scenes"]) == {"landscape", "portrait"}
    assert scored["years"] == ["2026", "2025"]
    # 中英文场景筛选兼容
    assert set(res["filter_land_legacy"]) == {"new_land.jpg", "legacy.jpg"}
    assert res["filter_land_legacy"] == res["filter_land_eng"]
    assert res["filter_port_legacy"] == ["new_port.jpg"]
    assert res["filter_port_eng"] == ["new_port.jpg"]
    assert res["page_code"] == 200 and res["page_has_rescan"] is True

    # 老 schema 数据库：接口不报错，仍可展示旧记录
    env_old = env_factory(responder=lambda rec: {})
    init_db(env_old["db_path"], old_schema=True)
    insert_score_row(
        env_old["db_path"],
        file_hash="h-old", file_path="old_only.jpg", file_name="old_only.jpg",
        shoot_date="2024:01:01 09:00:00", year=2024,
        rule_pass=1, vlm_done=1, vlm_score=6.5, vlm_scene="人像",
        vlm_desc="老库照片", vlm_subject="人物", vlm_shot="中景", vlm_memory="中",
    )
    code_old = r'''
import json, os, logging
from logging.handlers import RotatingFileHandler
logging.getLogger().addHandler(RotatingFileHandler(os.path.join(os.environ["DATA_DIR"], "app_old.log"), encoding="utf-8"))
from webui import app as appmod
client = appmod.app.test_client()
stats = client.get("/api/stats")
scored = client.get("/api/scored-photos")
print("__RESULT__" + json.dumps({
    "stats_code": stats.status_code, "stats": stats.get_json(),
    "scored_code": scored.status_code, "scored": scored.get_json(),
}, ensure_ascii=False))
'''
    old_res = parse_result(run_python(code_old, env_old["data_dir"]))
    assert old_res["stats_code"] == 200
    assert old_res["stats"]["stats"]["total"] == 1
    assert old_res["stats"]["stages"]["deep_done"] == 1
    assert old_res["scored_code"] == 200
    old_photos = old_res["scored"]["photos"]
    assert len(old_photos) == 1
    assert old_photos[0]["file_name"] == "old_only.jpg"
    assert old_photos[0]["scene"] == "portrait"
    assert old_photos[0]["emotion"] is None
    assert old_photos[0]["classification"] == ""


def test_webui_static_ui_contract():
    index_html = (ROOT / "webui" / "templates" / "index.html").read_text(encoding="utf-8")
    app_js = (ROOT / "webui" / "static" / "js" / "app.js").read_text(encoding="utf-8")
    app_css = (ROOT / "webui" / "static" / "css" / "app.css").read_text(encoding="utf-8")

    # 一键重新扫描（全库重评）入口 + 二次确认弹窗
    for token in ("rescan-modal", "rescan-confirm-btn", "openRescanConfirm()",
                  "confirmRescan()", "closeRescanModal()", "rescan-model-label",
                  "progress-stages", "ps-prescan", "ps-classify", "ps-deep",
                  "stage-stats-grid", "stage-prescan", "stage-class", "stage-deep",
                  "一键重新扫描", "确认重新扫描"):
        assert token in index_html or token in app_js, token
    # 二次确认文案说明当前模型、全库、长耗时、不可并发、不写入推送历史
    modal_slice = index_html[index_html.index("rescan-modal"):]
    modal_slice = modal_slice[:1800]
    for phrase in ("当前模型", "全库", "耗时", "并发", "推送历史", "重新扫描"):
        assert phrase in modal_slice, phrase
    # v1.5.9：面板快捷区不再放「一键重新扫描」（防误操作），仅保留操作页入口
    quick_slice = index_html[index_html.index('class="quick-actions"'):index_html.index('id="today-push-card"')]
    assert "openRescanConfirm()" not in quick_slice
    assert "一键重新扫描" not in quick_slice
    actions_slice = index_html[index_html.index('id="page-actions"'):index_html.index('id="page-about"')]
    assert 'onclick="openRescanConfirm()"' in actions_slice
    assert "一键重新扫描" in actions_slice
    assert 'onclick="openRescanConfirm()">全库重评</button>' not in index_html
    # 只保留一个主按钮在确认弹窗内，其余为 ghost
    assert 'class="btn btn-ghost" onclick="closeRescanModal()"' in index_html
    assert 'class="btn btn-primary" id="rescan-confirm-btn" onclick="confirmRescan()">确认重新扫描</button>' in index_html
    assert app_js.count("function confirmRescan") == 1
    # 前端场景中文映射与分类中文映射
    for token in ("SCENE_LABELS", "sceneLabel", "CLASS_LABELS", "classLabel",
                  "classification", "class_reason", "drawer-dims"):
        assert token in app_js or token in app_css, token
    # 零构建 ES5 风格
    for bad in ("const ", "let ", "=>"):
        assert bad not in app_js, bad
    # 样式仅用变量，不出现内联十六进制颜色
    stage_css = app_css[app_css.index(".progress-stages"):app_css.index(".progress-current")]
    dim_css = app_css[app_css.index(".drawer-dims"):app_css.index("/* ---------- logs")]
    assert "#" not in stage_css and "var(--" in stage_css
    assert "#" not in dim_css and "var(--" in dim_css
    # 关键旧 ID / 接口约定未丢失
    for legacy_id in ("progress-bar", "stat-total", "stat-done", "stat-pending",
                      "stat-error", "gallery-grid", "today-push-card",
                      "task-modal", "device-modal"):
        assert legacy_id in index_html or legacy_id in app_js, legacy_id


def test_legacy_config_migrates_with_defaults_and_is_idempotent(env_factory):
    env = env_factory()
    cfg_path = env["data_dir"] / "config.json"
    old_cfg = {
        "version": "1.5.7",
        "paths": env["config"]["paths"],
        "ollama": {
            "base_url": env["server"].url,
            "model": "old-model:4b",
            "timeout": 30,
            "temperature": 0.7,
            "num_predict": 256,
            "num_ctx": 2048,
            "disable_think": True,
            "num_thread": 2,
        },
        "logging": {"file": str(env["data_dir"] / "test.log"), "level": "INFO"},
        "scoring": {"min_score_threshold": 5.0, "decay_factor": 0.2},
        "filter_rules": {"enabled": True, "min_blur_score": 25},
        "content_filter": {"enabled": True},
        "custom_user_key": {"keep": "me"},
        # 旧配置不含 classification / video_extensions / 新评分字段
    }
    cfg_path.write_text(json.dumps(old_cfg, ensure_ascii=False), encoding="utf-8")

    code = r'''
import json
from config_module import load_config
cfg1 = load_config()
cfg2 = load_config()
print("__RESULT__" + json.dumps({
    "cfg": cfg1,
    "same_temp": cfg1["ollama"]["temperature"] == cfg2["ollama"]["temperature"],
    "same_weights": cfg1["scoring"]["dimension_weights"] == cfg2["scoring"]["dimension_weights"],
}, ensure_ascii=False))
'''
    res = parse_result(run_python(code, env["data_dir"]))
    cfg = res["cfg"]
    assert cfg["ollama"]["temperature"] == 0.15
    assert cfg["ollama"]["model"] == "old-model:4b"
    cls = cfg["classification"]
    assert cls["max_side"] == 320
    assert cls["temperature"] == 0
    assert cls["num_predict"] == 96
    assert cls["disable_think"] is True
    scoring = cfg["scoring"]
    assert scoring["min_score_threshold"] == 5.0
    assert scoring["decay_factor"] == 0.2
    assert scoring["dimension_weights"] == {
        "emotion": 0.35, "content": 0.30, "composition": 0.20, "lighting": 0.15,
    }
    assert scoring["year_bonus_per_year"] == 0.1
    assert scoring["year_bonus_cap"] == 1.25
    assert scoring["severe_issue_penalty"] == 1.5
    assert scoring["exclude_severe_issues"] is False
    assert "landscape" in scoring["scene_weights"]
    assert scoring["scene_weights"]["landscape"] == 1.0
    for ext in (".mp4", ".mov", ".webm", ".avi", ".mkv"):
        assert ext in cfg["video_extensions"], ext
    assert cfg["filter_rules"]["min_blur_score"] == 25
    assert cfg["custom_user_key"] == {"keep": "me"}
    assert cfg["paths"]["photo_dir"] == env["config"]["paths"]["photo_dir"]
    assert cfg["project_name"] == "记忆相册"
    assert res["same_temp"] is True and res["same_weights"] is True

    # 用户自定义的低温度（非旧默认 0.7）不被迁移覆盖
    raw = load_cfg(env["data_dir"])
    raw["ollama"]["temperature"] = 0.2
    save_cfg(env["data_dir"], raw)
    code2 = "import json; from config_module import load_config; print('__RESULT__' + json.dumps({'t': load_config()['ollama']['temperature']}))"
    res2 = parse_result(run_python(code2, env["data_dir"]))
    assert res2["t"] == 0.2
