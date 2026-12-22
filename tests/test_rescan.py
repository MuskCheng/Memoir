# -*- coding: utf-8 -*-
"""Acceptance tests for one-click full rescan / shared pipeline / concurrency."""

import json
import time
from pathlib import Path

from conftest import (
    db_rows, deep_payload, load_cfg, make_photo, parse_result, run_cli,
    run_python, save_cfg,
)


def _ratio_responder(score_dims, scene_for_land="landscape", reason="分类"):
    """Classification by aspect ratio + deep scores using given dimensions."""
    def responder(rec):
        ratio = rec.get("image_ratio") or 1.0
        if rec["kind"] == "classify":
            if abs(ratio - 1.0) < 0.05:
                return {"classification": "other", "reason": "静物/物品"}
            if ratio < 0.72:
                return {"classification": "portrait", "reason": "人物主体"}
            return {"classification": "landscape", "reason": reason}
        if rec["kind"] == "deep":
            if ratio < 0.72:
                return deep_payload(*score_dims, scene="portrait",
                                    classification="portrait",
                                    subject="人物", description="人物肖像")
            return deep_payload(*score_dims, scene=scene_for_land,
                                classification="landscape",
                                subject="风景", description="风景照片")
        return {}
    return responder


def test_normal_and_rescan_share_same_process_photo(env_factory):
    env = env_factory(responder=_ratio_responder((8, 7, 6, 5)))
    make_photo(env["photo_dir"] / "shared.jpg", (800, 500), seed=1)

    code = (
        "import json, os, score\n"
        "photo_dir = score.CFG['paths']['photo_dir']\n"
        "index_file = score.CFG['paths']['index_file']\n"
        "db = score.ScoreDB()\n"
        "records = score.disk_scan(photo_dir)\n"
        "open(index_file, 'w', encoding='utf-8').write('\\n'.join(records) + '\\n')\n"
        "score.scan_photos(index_file, db)\n"
        "calls = []\n"
        "orig = score.process_photo\n"
        "def wrapped(db_, row, run_id=None):\n"
        "    calls.append({'file': row['file_name'], 'run_id': run_id})\n"
        "    return orig(db_, row, run_id=run_id)\n"
        "score.process_photo = wrapped\n"
        "processed = score.process_pending(db)\n"
        "res = score.rescan_library(db)\n"
        "print('__RESULT__' + json.dumps({'calls': calls, 'processed': processed,"
        " 'rescan': res}, ensure_ascii=False))\n"
        "db.close()\n"
    )
    res = parse_result(run_python(code, env["data_dir"]))
    assert len(res["calls"]) == 2, res
    assert res["calls"][0]["file"] == "shared.jpg"
    assert res["calls"][0]["run_id"] is None
    assert res["calls"][1]["file"] == "shared.jpg"
    assert res["calls"][1]["run_id"]
    assert res["rescan"]["status"] == "completed"
    assert env["server"].count("classify") == 2
    assert env["server"].count("deep") == 2


def test_rescan_model_switch_recomputes_all_syncs_index_and_keeps_push_state(env_factory):
    env = env_factory(model="model-a", responder=_ratio_responder((8, 7, 6, 5), reason="旧模型"))
    photos = env["photo_dir"]
    make_photo(photos / "a_land.jpg", (800, 500), seed=11)
    make_photo(photos / "c_other.jpg", (800, 800), seed=12)
    make_photo(photos / "d_portrait.jpg", (500, 800), seed=13)
    # 纯黑图片：规则预检必然排除
    from conftest import make_black_photo
    make_black_photo(photos / "b_dark.jpg", (600, 400))
    # 视频文件：扫描/重评都必须忽略
    (photos / "clip.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42not-a-real-video")

    proc = run_cli("score.py", ["auto", "--build-index"], env["data_dir"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    rows = {r["file_name"]: r for r in db_rows(env["db_path"])}
    assert set(rows) == {"a_land.jpg", "b_dark.jpg", "c_other.jpg", "d_portrait.jpg"}
    assert rows["a_land.jpg"]["vlm_model"] == "model-a"
    assert rows["a_land.jpg"]["vlm_done"] == 1
    assert abs(rows["a_land.jpg"]["vlm_score"] - 6.85) < 0.02
    assert rows["b_dark.jpg"]["rule_pass"] == 0 and rows["b_dark.jpg"]["vlm_done"] == 0
    assert rows["c_other.jpg"]["vlm_class"] == "other" and rows["c_other.jpg"]["vlm_done"] == 0
    assert rows["d_portrait.jpg"]["vlm_final_class"] == "portrait"
    assert rows["d_portrait.jpg"]["vlm_model"] == "model-a"

    # 第二轮：切到 model-b，新增 f_new，删除 d_portrait；写推送状态哨兵
    cfg = load_cfg(env["data_dir"])
    cfg["ollama"]["model"] = "model-b"
    save_cfg(env["data_dir"], cfg)
    env["server"].model = "model-b"
    env["server"].responder = _ratio_responder(
        (4, 4, 4, 4), scene_for_land="night", reason="新模型")
    make_photo(photos / "f_new.jpg", (900, 500), seed=14)
    (photos / "d_portrait.jpg").unlink()
    history = env["data_dir"] / "push_history.json"
    shown = Path(cfg["paths"]["shown_file"])
    history.write_text('[{"sentinel": "push-history"}]', encoding="utf-8")
    shown.write_text("a_land.jpg\n", encoding="utf-8")
    history_before = history.read_bytes()
    shown_before = shown.read_bytes()

    with env["server"]._lock:
        env["server"].calls.clear()

    proc2 = run_cli("score.py", ["rescan"], env["data_dir"])
    assert proc2.returncode == 0, proc2.stdout + proc2.stderr

    # 只处理了当前模型下的全库照片，视频/删除照片被移除，新照片入库
    rows2 = {r["file_name"]: r for r in db_rows(env["db_path"])}
    assert set(rows2) == {"a_land.jpg", "b_dark.jpg", "c_other.jpg", "f_new.jpg"}
    calls = env["server"].calls
    assert env["server"].count("classify") == 3  # a, c, f (b 预检失败 0 次 AI)
    assert env["server"].count("deep") == 2      # a, f (c 判 other 终止)
    assert all(c["model"] == "model-b" for c in calls)

    for name in ("a_land.jpg", "f_new.jpg"):
        r = rows2[name]
        assert r["vlm_model"] == "model-b"
        assert abs(r["vlm_score"] - 4.0) < 0.01, r
        assert r["vlm_scene"] == "night"
        assert r["vlm_class_model"] == "model-b"
        assert r["rescan_run_id"] and r["rescan_at"]

    # 之前已评分照片被当前模型覆盖；之前 other/预检失败也全部重新走过
    c_other = rows2["c_other.jpg"]
    assert c_other["vlm_class"] == "other" and c_other["vlm_done"] == 0
    assert c_other["vlm_class_model"] == "model-b"
    assert c_other["rescan_run_id"]
    b_dark = rows2["b_dark.jpg"]
    assert b_dark["rule_pass"] == 0 and b_dark["vlm_done"] == 0
    assert b_dark["vlm_class"] is None and b_dark["vlm_model"] is None
    assert b_dark["rescan_run_id"]
    reasons = json.loads(b_dark["rule_reasons"] or "[]")
    assert reasons

    # 重评不触发推送、不改 push_history / shown
    assert history.read_bytes() == history_before
    assert shown.read_bytes() == shown_before
    assert not (env["data_dir"] / "zectrix_today.jpg").exists()

    # 重评状态与阶段计数
    code = (
        "import json, score\n"
        "db = score.ScoreDB()\n"
        "print('__RESULT__' + json.dumps({'state': db.get_rescan_state(),"
        " 'stats': db.get_stage_stats()}, ensure_ascii=False))\n"
        "db.close()\n"
    )
    info = parse_result(run_python(code, env["data_dir"]))
    state = info["state"]
    assert state["model"] == "model-b"
    assert state["status"] == "completed"
    assert state["total"] == 4 and state["processed"] == 4 and state["failed"] == 0
    counters = json.loads(state["counters"])
    assert counters["prescan_pass"] == 3 and counters["prescan_excluded"] == 1
    assert counters["class_landscape"] == 2 and counters["class_other"] == 1
    assert counters["deep_done"] == 2 and counters["deep_failed"] == 0
    stats = info["stats"]
    assert stats["total"] == 4 and stats["deep_done"] == 2
    assert stats["prescan_excluded"] == 1 and stats["class_other"] == 1


def test_rescan_interrupt_and_resume_without_data_loss(env_factory):
    env = env_factory(model="model-a", responder=_ratio_responder((8, 7, 6, 5)))
    photos = env["photo_dir"]
    for i in range(3):
        make_photo(photos / f"p{i}.jpg", (800, 500), seed=20 + i)

    proc = run_cli("score.py", ["auto", "--build-index"], env["data_dir"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    rows = db_rows(env["db_path"])
    assert len(rows) == 3 and all(r["vlm_model"] == "model-a" for r in rows)

    cfg = load_cfg(env["data_dir"])
    cfg["ollama"]["model"] = "model-b"
    save_cfg(env["data_dir"], cfg)
    env["server"].model = "model-b"
    env["server"].responder = _ratio_responder((4, 4, 4, 4))
    history = env["data_dir"] / "push_history.json"
    shown = Path(cfg["paths"]["shown_file"])
    history.write_text('[]', encoding="utf-8")
    shown.write_text("p0.jpg\n", encoding="utf-8")
    history_before, shown_before = history.read_bytes(), shown.read_bytes()
    with env["server"]._lock:
        env["server"].calls.clear()

    # 处理完第一张后模拟中断
    code = (
        "import json, score\n"
        "orig = score.process_photo\n"
        "def wrapped(db_, row, run_id=None):\n"
        "    out = orig(db_, row, run_id=run_id)\n"
        "    score._interrupted = True\n"
        "    return out\n"
        "score.process_photo = wrapped\n"
        "db = score.ScoreDB()\n"
        "res = score.rescan_library(db)\n"
        "print('__RESULT__' + json.dumps(res, ensure_ascii=False))\n"
        "db.close()\n"
    )
    first = parse_result(run_python(code, env["data_dir"]))
    assert first["status"] == "interrupted", first
    assert first["total"] == 3 and first["processed"] == 1
    run_id = first["run_id"]

    rows_mid = {r["file_name"]: r for r in db_rows(env["db_path"])}
    marked = [r for r in rows_mid.values() if r["rescan_run_id"] == run_id]
    unmarked = [r for r in rows_mid.values() if r["rescan_run_id"] != run_id]
    assert len(marked) == 1 and len(unmarked) == 2
    first_name = marked[0]["file_name"]
    first_rescan_at = marked[0]["rescan_at"]
    assert marked[0]["vlm_model"] == "model-b"
    assert abs(marked[0]["vlm_score"] - 4.0) < 0.01
    # 未处理照片保留原模型结果，图片库没有被清空
    for r in unmarked:
        assert r["vlm_model"] == "model-a"
        assert abs(r["vlm_score"] - 6.85) < 0.02
        assert r["vlm_done"] == 1
    assert env["server"].count("classify") == 1
    assert env["server"].count("deep") == 1

    # 同一模型再次执行：从断点继续，跳过已完成照片
    with env["server"]._lock:
        env["server"].calls.clear()
    proc2 = run_cli("score.py", ["rescan"], env["data_dir"])
    assert proc2.returncode == 0, proc2.stdout + proc2.stderr
    assert env["server"].count("classify") == 2
    assert env["server"].count("deep") == 2

    rows_final = {r["file_name"]: r for r in db_rows(env["db_path"])}
    assert all(r["vlm_model"] == "model-b" for r in rows_final.values())
    assert rows_final[first_name]["rescan_at"] == first_rescan_at
    assert all(r["rescan_run_id"] == run_id for r in rows_final.values())
    assert history.read_bytes() == history_before
    assert shown.read_bytes() == shown_before

    code = (
        "import json, score\n"
        "db = score.ScoreDB()\n"
        "print('__RESULT__' + json.dumps(db.get_rescan_state(), ensure_ascii=False))\n"
        "db.close()\n"
    )
    state = parse_result(run_python(code, env["data_dir"]))
    assert state["run_id"] == run_id
    assert state["status"] == "completed"
    assert state["processed"] == 3 and state["failed"] == 0


def test_rescan_single_failure_does_not_stop_batch_and_retry_succeeds(env_factory):
    env = env_factory(model="model-a", responder=_ratio_responder((8, 7, 6, 5)))
    photos = env["photo_dir"]
    for i in range(3):
        make_photo(photos / f"f{i}.jpg", (800, 500), seed=30 + i)

    proc = run_cli("score.py", ["auto", "--build-index"], env["data_dir"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    cfg = load_cfg(env["data_dir"])
    cfg["ollama"]["model"] = "model-b"
    save_cfg(env["data_dir"], cfg)
    env["server"].model = "model-b"

    state = {"class_calls": 0}

    def flaky(rec):
        if rec["kind"] == "classify":
            state["class_calls"] += 1
            if state["class_calls"] == 2:
                return 500, {"error": "mock failure"}
            return {"classification": "landscape", "reason": "ok"}
        if rec["kind"] == "deep":
            return deep_payload(4, 4, 4, 4, scene="landscape", classification="landscape")
        return {}

    env["server"].responder = flaky
    proc2 = run_cli("score.py", ["rescan"], env["data_dir"])
    # 单张失败不会导致 CLI 崩溃，其余照片继续完成
    assert proc2.returncode == 0, proc2.stdout + proc2.stderr
    rows = {r["file_name"]: r for r in db_rows(env["db_path"])}
    failed = [r for r in rows.values() if r["rescan_run_id"] is None]
    done = [r for r in rows.values() if r["rescan_run_id"] is not None]
    assert len(failed) == 1 and len(done) == 2
    frow = failed[0]
    assert frow["vlm_error"]
    assert frow["pipeline_status"] == "failed"
    # 失败时保留旧结果可用
    assert frow["vlm_done"] == 1
    assert frow["vlm_model"] == "model-a"
    assert abs(frow["vlm_score"] - 6.85) < 0.02
    for r in done:
        assert r["vlm_model"] == "model-b" and abs(r["vlm_score"] - 4.0) < 0.01

    code = (
        "import json, score\n"
        "db = score.ScoreDB()\n"
        "print('__RESULT__' + json.dumps(db.get_rescan_state(), ensure_ascii=False))\n"
        "db.close()\n"
    )
    st = parse_result(run_python(code, env["data_dir"]))
    assert st["status"] == "completed_with_errors"
    assert st["failed"] == 1 and st["processed"] == 2
    failed_run_id = st["run_id"]

    # 修复后再次执行：只重试失败项，成功后收尾为 completed
    def healthy(rec):
        if rec["kind"] == "classify":
            return {"classification": "landscape", "reason": "retry ok"}
        if rec["kind"] == "deep":
            return deep_payload(4, 4, 4, 4, scene="landscape", classification="landscape")
        return {}

    env["server"].responder = healthy
    with env["server"]._lock:
        env["server"].calls.clear()
    proc3 = run_cli("score.py", ["rescan"], env["data_dir"])
    assert proc3.returncode == 0, proc3.stdout + proc3.stderr
    assert env["server"].count("classify") == 1
    assert env["server"].count("deep") == 1

    rows2 = {r["file_name"]: r for r in db_rows(env["db_path"])}
    assert all(r["vlm_model"] == "model-b" for r in rows2.values())
    assert all(r["rescan_run_id"] == failed_run_id for r in rows2.values())
    assert rows2[frow["file_name"]]["vlm_error"] in (None, "")
    assert rows2[frow["file_name"]]["pipeline_status"] == "deep_done"
    st2 = parse_result(run_python(code, env["data_dir"]))
    assert st2["status"] == "completed"
    assert st2["failed"] == 0 and st2["processed"] == 3
    assert st2["run_id"] == failed_run_id


def test_webui_rescan_rejects_concurrent_tasks(env_factory):
    env = env_factory(responder=_ratio_responder((8, 7, 6, 5)))
    make_photo(env["photo_dir"] / "a.jpg", (800, 500), seed=40)
    env["server"].delay = 0.35

    code = r'''
import json, os, time, logging
from logging.handlers import RotatingFileHandler
data_dir = os.environ["DATA_DIR"]
# 预先添加指向临时目录的日志 handler，避免 import app 时写入仓库根 photopush.log
root = logging.getLogger()
root.addHandler(RotatingFileHandler(os.path.join(data_dir, "app_test.log"), encoding="utf-8"))
from webui import app as appmod
client = appmod.app.test_client()
r1 = client.post("/api/action/rescan")
proc = appmod.process_mgr.process
r2 = client.post("/api/action/rescan")
r3 = client.post("/api/action/score_auto")
rc = None
if proc is not None:
    try:
        rc = proc.wait(timeout=60)
    except Exception as exc:
        rc = str(exc)
for _ in range(200):
    if not appmod.process_mgr.running:
        break
    time.sleep(0.05)
print("__RESULT__" + json.dumps({
    "r1": [r1.status_code, r1.get_json()],
    "r2": [r2.status_code, r2.get_json()],
    "r3": [r3.status_code, r3.get_json()],
    "rc": rc,
}, ensure_ascii=False))
'''
    res = parse_result(run_python(code, env["data_dir"], timeout=120))
    assert res["r1"][0] == 200 and res["r1"][1].get("success") is True, res
    assert res["r2"][0] == 409 and res["r2"][1].get("success") is False, res
    assert "已有任务" in res["r2"][1].get("error", "")
    assert res["r3"][0] == 409 and res["r3"][1].get("success") is False, res
    assert res["rc"] == 0
    rows = db_rows(env["db_path"])
    assert len(rows) == 1 and rows[0]["vlm_done"] == 1
    assert rows[0]["vlm_model"] == "mock-vlm:4b"
