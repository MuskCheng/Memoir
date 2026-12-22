# -*- coding: utf-8 -*-
"""Version / documentation / deployment contract checks for v1.5.8."""

from conftest import ROOT


def test_version_is_1_5_8():
    assert (ROOT / "VERSION").read_text(encoding="utf-8").strip() == "1.5.8"


def test_docs_cover_v158_features():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    design = (ROOT / "DESIGN.md").read_text(encoding="utf-8")
    guide = (ROOT / "docs" / "local-operation-guide.md").read_text(encoding="utf-8")

    assert "1.5.8" in readme
    for token in ("三阶段", "一键重新扫描", "确认重新扫描", "全库重评", "rescan",
                  "landscape", "portrait", "other",
                  "uncertain", "emotion", "content", "composition", "lighting",
                  "min_score_threshold", "year_bonus_cap", "scene_weights",
                  "severe_issue_penalty", "video_extensions", "EXIF"):
        assert token in readme, token

    assert "v1.5.8" in design
    for token in ("rescan-modal", "progress-stages", "stage-stats-grid",
                  "drawer-dims", "一键重新扫描", "确认重新扫描", "全库重评", "四维"):
        assert token in design, token

    assert "1.5.8" in guide
    for token in ("三阶段", "一键重新扫描", "确认重新扫描", "全库重评", "rescan",
                  "landscape", "other", "uncertain",
                  "video_extensions", "dimension_weights", "min_score_threshold",
                  "year_bonus_cap", "severe_issue_penalty", "EXIF"):
        assert token in guide, token


def test_deployment_and_dependencies_unchanged_no_video_deps():
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
    for pkg in ("pillow", "requests", "flask", "apscheduler", "numpy",
                "croniter", "psutil"):
        assert pkg in req, pkg
    for banned in ("opencv", "ffmpeg", "moviepy", "av>=", "imageio", "pytest"):
        assert banned not in req, banned

    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert any(line.strip() in ("tests/", "tests") for line in dockerignore.splitlines())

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
