"""What may be loaded beside a small application, asked in one place."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

from tests.start_limit import APPLICATION_START_SECONDS

_ROOT = Path(__file__).resolve().parents[2]
#: Prints every module loaded once pytest has collected a file: its conftests,
#: the file and whatever they or a plugin import. No case runs.
_COLLECT = """
import json, sys
import pytest
code = pytest.main(["--collect-only", "-q", "-p", "no:cacheprovider", sys.argv[1]])
print()
print(json.dumps([int(code), sorted(sys.modules)]))
"""


def strangers(
    loaded: Iterable[str], package: str, packages: frozenset[str]
) -> list[str]:
    """Of ``loaded``, what is neither ``package``, the frame, nor in
    ``packages``: a module's code, or another application's."""
    own = ("app", "app.frame", package)
    found = set()
    for name in loaded:
        top = name.partition(".")[0]
        if top.startswith("dotmac_") and top not in packages:
            found.add(top)
        elif top == "app" and name not in own:
            if not name.startswith(("app.frame.", f"{package}.")):
                found.add(name)
    return sorted(found)


def collected(file: str) -> list[str]:
    """What is loaded when pytest starts on ``file`` alone, asked of a process
    of its own."""
    run = subprocess.run(  # noqa: S603 - this repository's own test file
        [sys.executable, "-c", _COLLECT, file],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        timeout=APPLICATION_START_SECONDS,
        check=False,
    )
    assert run.returncode == 0, run.stderr[-4000:]
    code, loaded = json.loads(run.stdout.splitlines()[-1])
    assert code == 0, run.stdout[-4000:]
    return list(loaded)


__all__ = ["collected", "strangers"]
