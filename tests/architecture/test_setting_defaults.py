"""Each default is as released, or says what it does to what runs (D-1667)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REGISTER = ROOT / "docs" / "setting_defaults.json"
READING_STEP = (
    ROOT / "packages/dotmac-network-observability/src/dotmac_network_observability"
    "/migrations/versions/no_0007_reading_removal.py"
)


def test_no_default_changed_without_its_line() -> None:
    # a process of its own: it imports every module
    path = os.pathsep.join([str(ROOT), *map(str, sorted(ROOT.glob("packages/*/src")))])
    result = subprocess.run(  # noqa: S603 # nosec B603 — fixed argv, no shell
        [sys.executable, str(ROOT / "scripts" / "setting_defaults.py")],
        env={**os.environ, "PYTHONPATH": path},
        capture_output=True,
        text=True,
        timeout=240,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_default_written_again_in_the_database_is_the_declared_one() -> None:
    held = json.loads(REGISTER.read_text(encoding="utf-8"))["settings"]
    written = re.findall(
        r"reading_setting\('(\w+)', (\d+)\)", READING_STEP.read_text(encoding="utf-8")
    )
    assert len(written) == 3
    for key, value in written:
        entry = held[f"network_monitoring/{key}"]
        now = entry.get("own_step", {}).get("new", entry["default"])
        assert now == int(value), key
