"""Run the dotmac-ui script tests with Node's built-in runner.

The scripts are plain files served from the package; their tests live beside
them in `packages/dotmac-ui/tests/js`. Skipped where Node is not installed.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parents[2] / "packages" / "dotmac-ui" / "tests" / "js"


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_script_tests_pass() -> None:
    files = sorted(str(p) for p in TESTS.glob("*.test.cjs"))
    assert files
    result = subprocess.run(  # noqa: S603
        ["node", "--test", *files],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-1000:]
