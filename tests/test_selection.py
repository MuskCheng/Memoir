# -*- coding: utf-8 -*-
"""Acceptance tests for candidate / push selection rules (push.py)."""

import datetime
import json
from pathlib import Path

from conftest import (
    insert_score_row, init_db, parse_result, run_python,
)

CURRENT_YEAR = datetime.datetime.now().year


def _seed_rows(db_path, rows):
    init_db(db_path)
    for r in rows:
        insert_score_row(db_path, **r)


def _rel(name):
    return name


def parametrized_score_row(name, **overrides):
    row = {
        "file_hash": f"hash-{name}",
        "file_path": name,
        "file_name": name,
        "shoot_date": f"{CURRENT_YEAR}:05:01 10:00:00",
        "year": CURRENT_YEAR,
        "rule_pass": 1,
        "vlm_done": 1,
        "vlm_score": 7.0,
        "vlm_scene": "landscape",
        "vlm_class": "landscape",
        "vlm_final_class": "landscape",
        "vlm_subject": "风景",
        "vlm_shot": "全景",
        "vlm_memory": "中",
        "vlm_issues": "无",
    }
    row.update(overrides)
    return row


def test_min_score_threshold_is_enforced_and_zero_means_no_limit(env_factory):
    env = env_factory(overrides={"scoring": {"min_score_threshold": 6.0}})
    _seed_rows(env["db_path"], [
        parametrized_score_row("low.jpg", vlm_score=5.0),
        parametrized_score_row("high.jpg", vlm_score=8.0),
        parametrized_score_row("edge.jpg", vlm_score=6.0),
    ])
    code = r'''
import json, push
score_map = push.load_score_db()
year = %d
candidates = {year: [
    (push.PHOTO_DIR + "/" + name, "d") for name in ("low.jpg", "high.jpg", "edge.jpg")
]}
picked = set()
for _ in range(300):
    res = push.pick_by_weighted_scores(candidates, set(), score_map)
    picked.add(res[0].replace("\\", "/").split("/")[-1])
print("__RESULT__" + json.dumps({
    "picked": sorted(picked),
    "excluded_low": push.is_excluded(score_map["by_name"]["low.jpg"], "low.jpg"),
    "excluded_high": push.is_excluded(score_map["by_name"]["high.jpg"], "high.jpg"),
    "excluded_edge": push.is_excluded(score_map["by_name"]["edge.jpg"], "edge.jpg"),
}, ensure_ascii=False))
''' % CURRENT_YEAR
    res = parse_result(run_python(code, env["data_dir"]))
    assert res["picked"] == ["edge.jpg", "high.jpg"], res
    assert res["excluded_low"][0] is True and "低于阈值" in res["excluded_low"][1]
    assert res["excluded_high"][0] is False
    assert res["excluded_edge"][0] is False

    # 默认 0 = 不限制，低于 6 分的也能入选
    cfg_path = env["data_dir"] / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg["scoring"]["min_score_threshold"] = 0
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    code2 = r'''
import json, push
score_map = push.load_score_db()
print("__RESULT__" + json.dumps({
    "low": push.is_excluded(score_map["by_name"]["low.jpg"], "low.jpg"),
}, ensure_ascii=False))
'''
    res2 = parse_result(run_python(code2, env["data_dir"]))
    assert res2["low"][0] is False


def test_classification_gate_and_prescan_and_severe_exclusion(env_factory):
    env = env_factory()
    _seed_rows(env["db_path"], [
        parametrized_score_row("land.jpg", vlm_class="landscape", vlm_final_class="landscape"),
        parametrized_score_row("other.jpg", vlm_class="other", vlm_final_class="other"),
        # 预分类 other 的旧记录（即使有分数）也永不入选
        parametrized_score_row("pre_other.jpg", vlm_class="other", vlm_final_class=None),
        # uncertain 进入深评，最终 landscape/portrait 才可入选
        parametrized_score_row("unc_land.jpg", vlm_class="uncertain", vlm_final_class="landscape"),
        parametrized_score_row("unc_port.jpg", vlm_class="uncertain", vlm_final_class="portrait",
                               vlm_scene="portrait"),
        parametrized_score_row("unc_other.jpg", vlm_class="uncertain", vlm_final_class="other"),
        # 深评最终 other 覆盖之前 landscape
        parametrized_score_row("deep_other.jpg", vlm_class="landscape", vlm_final_class="other"),
        # 预检失败
        parametrized_score_row("rulefail.jpg", rule_pass=0),
        # 严重问题：默认不排除（分数已在评分阶段扣罚）
        parametrized_score_row("severe.jpg", vlm_severe=1, vlm_issues="严重模糊，主体不清"),
    ])
    code = r'''
import json, push
score_map = push.load_score_db()
names = ["land.jpg", "other.jpg", "pre_other.jpg", "unc_land.jpg", "unc_port.jpg",
         "unc_other.jpg", "deep_other.jpg", "rulefail.jpg", "severe.jpg"]
out = {}
for n in names:
    out[n] = list(push.is_excluded(score_map["by_name"][n], n))
print("__RESULT__" + json.dumps(out, ensure_ascii=False))
'''
    res = parse_result(run_python(code, env["data_dir"]))
    assert res["land.jpg"][0] is False
    assert res["other.jpg"][0] is True
    assert res["pre_other.jpg"][0] is True
    assert res["unc_land.jpg"][0] is False
    assert res["unc_port.jpg"][0] is False
    assert res["unc_other.jpg"][0] is True
    assert res["deep_other.jpg"][0] is True
    assert res["rulefail.jpg"][0] is True
    assert res["severe.jpg"][0] is False

    # 索引/候选池层面：other/rulefail 永不进入候选
    pick_code = r'''
import json, push
score_map = push.load_score_db()
year = %d
names = ["land.jpg", "other.jpg", "pre_other.jpg", "unc_land.jpg", "unc_port.jpg",
         "unc_other.jpg", "deep_other.jpg", "rulefail.jpg", "severe.jpg"]
candidates = {year: [((push.PHOTO_DIR + "/" + n), "d") for n in names]}
counts = {}
for _ in range(500):
    res = push.pick_by_weighted_scores(candidates, set(), score_map)
    if res:
        n = res[0].replace("\\", "/").split("/")[-1]
        counts[n] = counts.get(n, 0) + 1
print("__RESULT__" + json.dumps(counts, ensure_ascii=False))
''' % CURRENT_YEAR
    counts = parse_result(run_python(pick_code, env["data_dir"]))
    allowed = {"land.jpg", "unc_land.jpg", "unc_port.jpg", "severe.jpg"}
    assert set(counts).issubset(allowed), counts
    assert set(counts) == allowed, counts

    # 开启 exclude_severe_issues 后严重问题照片被排除
    cfg_path = env["data_dir"] / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg["scoring"]["exclude_severe_issues"] = True
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    code2 = r'''
import json, push
score_map = push.load_score_db()
out = {}
for n in ("severe.jpg", "land.jpg"):
    out[n] = list(push.is_excluded(score_map["by_name"][n], n))
print("__RESULT__" + json.dumps(out, ensure_ascii=False))
'''
    res2 = parse_result(run_python(code2, env["data_dir"]))
    assert res2["severe.jpg"][0] is True
    assert res2["land.jpg"][0] is False


def test_legacy_db_records_remain_usable_after_upgrade(env_factory):
    """Old v1.5.7 DB has no new columns and stores Chinese scene; it must still work."""
    env = env_factory()
    init_db(env["db_path"], old_schema=True)
    insert_score_row(
        env["db_path"],
        file_hash="h1", file_path="legacy.jpg", file_name="legacy.jpg",
        shoot_date=f"{CURRENT_YEAR}:04:01 12:00:00", year=CURRENT_YEAR,
        rule_pass=1, vlm_done=1, vlm_score=7.5, vlm_scene="风景",
        vlm_desc="老照片", vlm_subject="风景", vlm_shot="全景", vlm_memory="中",
    )
    code = r'''
import json, push, score
# 迁移是幂等的，老库补齐新列且不破坏旧数据
from config_module import ensure_photo_scores_columns
import sqlite3
conn = sqlite3.connect(push.SCORE_DB)
added1 = ensure_photo_scores_columns(conn)
added2 = ensure_photo_scores_columns(conn)
conn.commit()
conn.close()
db = score.ScoreDB()
stats = db.get_stage_stats()
db.close()
score_map = push.load_score_db()
entry = score_map["by_name"]["legacy.jpg"]
year = %d
res = push.pick_by_weighted_scores(
    {year: [((push.PHOTO_DIR + "/legacy.jpg"), "d")]}, set(), score_map)
print("__RESULT__" + json.dumps({
    "added1_has": "prescan_done" in added1,
    "added2": added2,
    "excluded": list(push.is_excluded(entry, "legacy.jpg")),
    "picked": res[0].replace("\\", "/").split("/")[-1] if res else None,
    "scene_norm": entry["scene_norm"],
    "has_classification": entry["has_classification"],
    "weight": push.get_weighted_score(entry, "legacy.jpg", set()),
    "stats_total": stats["total"],
    "stats_deep_done": stats["deep_done"],
}, ensure_ascii=False))
''' % CURRENT_YEAR
    res = parse_result(run_python(code, env["data_dir"]))
    assert res["added1_has"] is True
    assert res["added2"] == []
    assert res["excluded"][0] is False
    assert res["picked"] == "legacy.jpg"
    assert res["scene_norm"] == "landscape"
    assert res["has_classification"] is False
    assert abs(res["weight"] - (0.75 ** 2)) < 1e-6
    assert res["stats_total"] == 1 and res["stats_deep_done"] == 1


def test_score_gap_materially_affects_selection_and_year_bonus_is_capped(env_factory):
    env = env_factory()
    old_year = CURRENT_YEAR - 30
    _seed_rows(env["db_path"], [
        parametrized_score_row(
            "high_new.jpg", vlm_score=9.0, year=CURRENT_YEAR,
            shoot_date=f"{CURRENT_YEAR}:06:01 10:00:00"),
        parametrized_score_row(
            "low_old.jpg", vlm_score=5.0, year=old_year,
            shoot_date=f"{old_year}:06:01 10:00:00"),
        parametrized_score_row(
            "high_old.jpg", vlm_score=9.0, year=old_year,
            shoot_date=f"{old_year}:06:02 10:00:00"),
        parametrized_score_row(
            "low_new.jpg", vlm_score=5.0, year=CURRENT_YEAR,
            shoot_date=f"{CURRENT_YEAR}:06:02 10:00:00"),
    ])
    code = r'''
import json, push
score_map = push.load_score_db()
score_map.pop("by_path", None)
# 直接按评分取权重验证分差与年份封顶
by_name = score_map["by_name"]
def fi(name, year):
    w = push.get_weighted_score(by_name[name], name, set())
    scoring = push._scoring_section()
    bonus = 1.0
    if scoring.get("year_bonus_enabled", True):
        from datetime import datetime
        cur = datetime.now().year
        per = float(scoring.get("year_bonus_per_year", 0.1))
        cap = max(1.0, float(scoring.get("year_bonus_cap", 1.25)))
        if year < cur:
            bonus = min(cap, 1.0 + (cur - year) * per)
    return w * bonus
weights = {
    "high_new": fi("high_new.jpg", %d),
    "low_old": fi("low_old.jpg", %d),
    "high_old": fi("high_old.jpg", %d),
    "low_new": fi("low_new.jpg", %d),
}
# 分别统计单一年份内的选择概率
res = {}
for label in ("pair_old_low_vs_new_high", "pair_old_high_vs_new_low", "pair_new_high_vs_new_low"):
    if label == "pair_old_low_vs_new_high":
        cand = {OLD: [((push.PHOTO_DIR + "/low_old.jpg"), "d")],
                CUR: [((push.PHOTO_DIR + "/high_new.jpg"), "d")]}
        hi, lo = "high_new.jpg", "low_old.jpg"
    elif label == "pair_old_high_vs_new_low":
        cand = {OLD: [((push.PHOTO_DIR + "/high_old.jpg"), "d")],
                CUR: [((push.PHOTO_DIR + "/low_new.jpg"), "d")]}
        hi, lo = "high_old.jpg", "low_new.jpg"
    else:
        cand = {CUR: [((push.PHOTO_DIR + "/high_new.jpg"), "d"),
                     ((push.PHOTO_DIR + "/low_new.jpg"), "d")]}
        hi, lo = "high_new.jpg", "low_new.jpg"
    hi_n = 0
    for _ in range(1200):
        r = push.pick_by_weighted_scores(cand, set(), score_map)
        if r and r[0].endswith(hi):
            hi_n += 1
    res[label] = hi_n / 1200.0
print("__RESULT__" + json.dumps({"weights": weights, "probs": res}, ensure_ascii=False))
''' % (CURRENT_YEAR, old_year, old_year, CURRENT_YEAR)
    code = code.replace("OLD", str(old_year)).replace("CUR", str(CURRENT_YEAR))
    out = parse_result(run_python(code, env["data_dir"]))
    w = out["weights"]
    assert abs(w["high_new"] - 0.81) < 1e-6
    assert abs(w["low_new"] - 0.25) < 1e-6
    # 年份奖励封顶 1.25：30 年旧照片也不会无限放大
    assert abs(w["low_old"] - 0.25 * 1.25) < 1e-6
    assert abs(w["high_old"] - 0.81 * 1.25) < 1e-6
    probs = out["probs"]
    # 高分显著更可能中选，即使低分照片更老
    assert probs["pair_old_low_vs_new_high"] > 0.68, probs
    assert probs["pair_old_high_vs_new_low"] > 0.72, probs
    assert probs["pair_new_high_vs_new_low"] > 0.68, probs


def test_scene_weights_apply_to_english_enum_and_legacy_chinese(env_factory):
    env = env_factory(overrides={"scoring": {"scene_weights": {
        "landscape": 1.0, "portrait": 0.1, "other": 1.0,
        "food": 1.0, "pet": 1.0, "architecture": 1.0, "night": 1.0, "document": 1.0,
    }}})
    _seed_rows(env["db_path"], [
        parametrized_score_row("land.jpg", vlm_scene="landscape",
                               vlm_class="landscape", vlm_final_class="landscape"),
        parametrized_score_row("portrait.jpg", vlm_scene="portrait",
                               vlm_class="portrait", vlm_final_class="portrait"),
        parametrized_score_row("legacy_land.jpg", vlm_scene="风景",
                               vlm_class=None, vlm_final_class=None),
        parametrized_score_row("legacy_portrait.jpg", vlm_scene="人像",
                               vlm_class=None, vlm_final_class=None),
    ])
    code = r'''
import json, push
score_map = push.load_score_db()
by_name = score_map["by_name"]
w_land = push.get_weighted_score(by_name["land.jpg"], "land.jpg", set())
w_port = push.get_weighted_score(by_name["portrait.jpg"], "portrait.jpg", set())
w_l_land = push.get_weighted_score(by_name["legacy_land.jpg"], "legacy_land.jpg", set())
w_l_port = push.get_weighted_score(by_name["legacy_portrait.jpg"], "legacy_portrait.jpg", set())
year = %d
cand = {year: [((push.PHOTO_DIR + "/" + n), "d")
               for n in ("land.jpg", "portrait.jpg", "legacy_land.jpg", "legacy_portrait.jpg")]}
counts = {}
for _ in range(1500):
    r = push.pick_by_weighted_scores(cand, set(), score_map)
    if r:
        n = r[0].replace("\\", "/").split("/")[-1]
        counts[n] = counts.get(n, 0) + 1
print("__RESULT__" + json.dumps({
    "w_land": w_land, "w_port": w_port,
    "w_l_land": w_l_land, "w_l_port": w_l_port,
    "counts": counts,
}, ensure_ascii=False))
''' % CURRENT_YEAR
    out = parse_result(run_python(code, env["data_dir"]))
    assert abs(out["w_land"] / out["w_port"] - 10.0) < 1e-6
    assert abs(out["w_l_land"] / out["w_l_port"] - 10.0) < 1e-6
    counts = out["counts"]
    total = sum(counts.values())
    land_group = counts.get("land.jpg", 0) + counts.get("legacy_land.jpg", 0)
    assert land_group / total > 0.78, counts


def test_year_bonus_parameter_cap_configurable(env_factory):
    env = env_factory(overrides={"scoring": {
        "year_bonus_enabled": True, "year_bonus_per_year": 0.5, "year_bonus_cap": 1.1,
    }})
    old_year = CURRENT_YEAR - 10
    _seed_rows(env["db_path"], [
        parametrized_score_row("old.jpg", vlm_score=5.0, year=old_year),
        parametrized_score_row("new.jpg", vlm_score=5.0, year=CURRENT_YEAR),
    ])
    code = r'''
import json, push
score_map = push.load_score_db()
year = %d
cand = {year: [((push.PHOTO_DIR + "/old.jpg"), "d")], %d: [((push.PHOTO_DIR + "/new.jpg"), "d")]}
# 直接检查权重：旧照片封顶 1.1 倍
scoring = push._scoring_section()
# 用 total weight 推断：构造只含旧、新各一张的候选，随机选 1000 次
n_old = 0
for _ in range(1000):
    r = push.pick_by_weighted_scores(cand, set(), score_map)
    if r and r[0].endswith("old.jpg"):
        n_old += 1
print("__RESULT__" + json.dumps({
    "cap": scoring.get("year_bonus_cap"),
    "per": scoring.get("year_bonus_per_year"),
    "n_old": n_old,
}, ensure_ascii=False))
''' % (old_year, CURRENT_YEAR)
    out = parse_result(run_python(code, env["data_dir"]))
    assert out["cap"] == 1.1 and out["per"] == 0.5
    # 理论比例 1.1/(1.1+1)=0.5238；若未封顶会是 6/(6+1)=0.857
    assert 0.44 < out["n_old"] / 1000.0 < 0.61, out
