# -*- coding: utf-8 -*-
"""Version / documentation / deployment contract checks for v1.5.11."""

from conftest import ROOT


def test_version_is_1_5_11():
    assert (ROOT / "VERSION").read_text(encoding="utf-8").strip() == "1.5.11"


def test_docs_cover_v158_features():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    design = (ROOT / "DESIGN.md").read_text(encoding="utf-8")
    guide = (ROOT / "docs" / "local-operation-guide.md").read_text(encoding="utf-8")

    assert "1.5.11" in readme
    for token in ("三阶段", "一键重新扫描", "确认重新扫描", "全库重评", "rescan",
                  "landscape", "portrait", "other",
                  "uncertain", "emotion", "content", "composition", "lighting",
                  "min_score_threshold", "year_bonus_cap", "scene_weights",
                  "severe_issue_penalty", "video_extensions", "EXIF",
                  "智能裁切", "smart_crop", "人脸", "opencv-python-headless",
                  "face_detection_yunet_2023mar.onnx", "水印避让", "实际推送画面",
                  "手动上传部署", "最小可运行集合", "pushed_cache"):
        assert token in readme, token

    assert "v1.5.10" in design
    for token in ("rescan-modal", "progress-stages", "stage-stats-grid",
                  "drawer-dims", "一键重新扫描", "确认重新扫描", "全库重评", "四维",
                  "智能裁切", "仅「🔧 操作」页", "水印", "实际推送画面", "/api/today-push/thumb"):
        assert token in design, token

    assert "1.5.10" in guide
    for token in ("三阶段", "一键重新扫描", "确认重新扫描", "全库重评", "rescan",
                  "landscape", "other", "uncertain",
                  "video_extensions", "dimension_weights", "min_score_threshold",
                  "year_bonus_cap", "severe_issue_penalty", "EXIF",
                  "智能裁切", "smart_crop", "水印避让", "实际发送画面"):
        assert token in guide, token


def test_deployment_and_dependencies_unchanged_no_video_deps():
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
    for pkg in ("pillow", "requests", "flask", "apscheduler", "numpy",
                "croniter", "psutil", "opencv-python-headless"):
        assert pkg in req, pkg
    # 允许 OpenCV 人脸检测；仍禁止视频处理依赖与把 pytest 打进镜像
    for banned in ("ffmpeg", "moviepy", "av>=", "imageio", "pytest"):
        assert banned not in req, banned

    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert any(line.strip() in ("tests/", "tests") for line in dockerignore.splitlines())
    # 人脸模型必须随镜像一起复制（不能被 .dockerignore 排除）
    assert "models" not in dockerignore.lower()
    model = ROOT / "models" / "face_detection_yunet_2023mar.onnx"
    assert model.is_file() and model.stat().st_size > 100000

    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "ffmpeg" not in dockerfile.lower()
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "container_name: ollama" in compose
    assert "container_name: memoir" in compose
    assert "webui:" in compose and "ollama:" in compose
    assert "记忆相册" in (ROOT / "README.md").read_text(encoding="utf-8")
    assert "记忆相册" in (ROOT / "DESIGN.md").read_text(encoding="utf-8")

    # 不引入 fnOS .fpk 打包产物
    assert not list(ROOT.glob("**/*.fpk"))
