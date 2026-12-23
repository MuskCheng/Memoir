# -*- coding: utf-8 -*-
"""v1.5.10 今日推送展示实际发送画面（裁切/缩放/水印后的取景范围）测试。"""

import datetime
import hashlib
import json
from pathlib import Path

from conftest import (
    ROOT, init_db, insert_score_row, make_photo, parse_result, run_python,
    write_config,
)

CURRENT_YEAR = datetime.datetime.now().year


def _cache_name(rel_path):
    return hashlib.md5(rel_path.encode("utf-8")).hexdigest() + ".jpg"


def _seed_push_env(env, rel="photo.jpg"):
    make_photo(env["photo_dir"] / rel, (900, 1600), seed=7)
    init_db(env["db_path"])
    insert_score_row(
        env["db_path"],
        file_hash="h-" + rel, file_path=rel, file_name=Path(rel).name,
        shoot_date=f"{CURRENT_YEAR}:05:01 10:00:00", year=CURRENT_YEAR,
        rule_pass=1, prescan_done=1, pipeline_status="deep_done",
        vlm_done=1, vlm_score=7.5, vlm_scene="landscape",
        vlm_class="landscape", vlm_final_class="landscape",
        vlm_subject="风景", vlm_shot="全景", vlm_memory="中",
        vlm_issues="无", vlm_severe=0,
    )
    env["index_file"].write_text(
        f"{CURRENT_YEAR}:05:01 10:00:00|{rel}\n", encoding="utf-8")


def test_push_caches_actual_processed_image_and_endpoint_serves_it(env_factory):
    env = env_factory()
    _seed_push_env(env)

    code = r'''
import hashlib, json, os
from pathlib import Path
import push
res = push.get_history_image()
out_file, rel, shoot_date = res
cache = Path(os.environ["DATA_DIR"]) / "pushed_cache" / (
    hashlib.md5(rel.encode("utf-8")).hexdigest() + ".jpg")
print("__RESULT__" + json.dumps({
    "rel": rel,
    "out_exists": os.path.isfile(out_file),
    "cache_exists": cache.is_file(),
    "same_bytes": cache.is_file() and cache.read_bytes() == Path(out_file).read_bytes(),
    "size": os.path.getsize(cache) if cache.is_file() else 0,
}, ensure_ascii=False))
'''
    res = parse_result(run_python(code, env["data_dir"]))
    assert res["rel"] == "photo.jpg"
    assert res["out_exists"] and res["cache_exists"] and res["same_bytes"], res
    assert res["size"] > 1000

    # 接口返回缓存的实际发送画面（与推送输出字节完全一致）
    expected = (env["data_dir"] / "pushed_cache" / _cache_name("photo.jpg")).read_bytes()
    api_code = r'''
import hashlib, json
from webui import app as appmod
client = appmod.app.test_client()
r = client.get("/api/today-push/thumb?rel_path=photo.jpg&v=2026-12-23T08:00:00")
print("__RESULT__" + json.dumps({
    "status": r.status_code,
    "ctype": r.content_type,
    "sha": hashlib.sha256(r.data).hexdigest(),
    "cache_control": r.headers.get("Cache-Control", ""),
}, ensure_ascii=False))
'''
    api_res = parse_result(run_python(api_code, env["data_dir"]))
    assert api_res["status"] == 200
    assert api_res["ctype"].startswith("image/jpeg")
    assert api_res["sha"] == hashlib.sha256(expected).hexdigest()
    assert "max-age" in api_res["cache_control"]


def test_today_push_thumb_rejects_bad_rel_path(env_factory):
    env = env_factory()
    code = r'''
import json
from webui import app as appmod
client = appmod.app.test_client()
out = {}
for key in ("missing", "traversal", "absolute", "backslash"):
    if key == "missing":
        url = "/api/today-push/thumb"
    elif key == "traversal":
        url = "/api/today-push/thumb?rel_path=../secret.jpg"
    elif key == "absolute":
        url = "/api/today-push/thumb?rel_path=/etc/passwd"
    else:
        url = "/api/today-push/thumb?rel_path=..%5Csecret.jpg"
    out[key] = client.get(url).status_code
print("__RESULT__" + json.dumps(out))
'''
    res = parse_result(run_python(code, env["data_dir"]))
    assert res == {"missing": 400, "traversal": 400, "absolute": 400, "backslash": 400}, res


def test_today_push_thumb_falls_back_to_smart_crop_for_old_history(tmp_path):
    """旧记录没有缓存时，按当前智能裁切规则即时生成 4:3 取景画面（不含水印）。"""
    data_dir = tmp_path / "data"
    photo_dir = tmp_path / "photos"
    write_config(data_dir, photo_dir, "http://127.0.0.1:1")
    photo_dir.mkdir(parents=True, exist_ok=True)
    # 竖图：上 800px 红色、下 800px 蓝色；人脸框定位在上半部
    from PIL import Image
    img = Image.new("RGB", (900, 1600), (30, 30, 220))
    for y in range(0, 800):
        for x in range(900):
            img.putpixel((x, y), (220, 30, 30))
    img.save(photo_dir / "old.jpg", "JPEG", quality=95)

    code = r'''
import json
from PIL import Image
import io, smart_crop
smart_crop.detect_faces = lambda img, cfg=None: [{"x": 350, "y": 180, "w": 200, "h": 220}]
from webui import app as appmod
client = appmod.app.test_client()
r = client.get("/api/today-push/thumb?rel_path=old.jpg")
im = Image.open(io.BytesIO(r.data)).convert("RGB")
w, h = im.size
px = im.getpixel((w // 2, h - 10))
print("__RESULT__" + json.dumps({
    "status": r.status_code, "size": [w, h], "bottom_px": list(px),
    "ctype": r.content_type,
}, ensure_ascii=False))
'''
    res = parse_result(run_python(code, data_dir))
    assert res["status"] == 200
    assert res["size"] == [400, 300]
    assert res["ctype"].startswith("image/jpeg")
    # 智能裁切把窗口上移到人脸附近，底部应为上半部的红色（居中裁切会带出蓝色）
    assert res["bottom_px"][0] > 150 and res["bottom_px"][2] < 120, res

    # 不存在/越界照片返回 404，不泄露目录外文件
    code2 = r'''
import json
from webui import app as appmod
client = appmod.app.test_client()
print("__RESULT__" + json.dumps({
    "missing": client.get("/api/today-push/thumb?rel_path=nope.jpg").status_code,
    "escape": client.get("/api/today-push/thumb?rel_path=sub/../../x.jpg").status_code,
}))
'''
    res2 = parse_result(run_python(code2, data_dir))
    assert res2 == {"missing": 404, "escape": 400}, res2


def test_today_push_frontend_uses_actual_sent_thumb():
    js = (ROOT / "webui" / "static" / "js" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "webui" / "static" / "css" / "app.css").read_text(encoding="utf-8")
    start = js.index("function todayThumbHtml")
    chunk = js[start:js.index("function todayInfoHtml", start)]
    assert "/api/today-push/thumb?rel_path=" in chunk
    assert "item.rel_path" in chunk
    assert "实际推送画面" in chunk
    thumb_css = css[css.index(".today-batch .today-thumb-sm img"):]
    thumb_css = thumb_css[:thumb_css.index("}") + 1]
    assert "object-fit: cover" in thumb_css
