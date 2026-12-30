"""Every page drawn with the settings frame loads settings.js; without it the
groups menu stays open on a phone."""

from __future__ import annotations

from pathlib import Path

PACKAGES = Path(__file__).resolve().parents[2] / "packages"


def test_every_page_with_the_settings_frame_loads_settings_js() -> None:
    missing = []
    seen = 0
    for path in sorted(PACKAGES.glob("*/src/**/*.html")):
        text = path.read_text(encoding="utf-8")
        if (
            "import settings_frame" not in text
            or "macro" in text.split("{% macro")[0][:0]
        ):
            continue
        if "{% extends" not in text:
            continue
        seen += 1
        if "js/settings.js" not in text:
            missing.append(str(path.relative_to(PACKAGES)))
    assert seen >= 8
    assert not missing, missing
