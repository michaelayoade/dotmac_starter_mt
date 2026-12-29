"""A job acts with what it declares: every command it calls is among its rights.

It sees only calls that can be followed by name (`scripts/job_rights.py`), so
it proves nothing about a command reached through a port, a listener or a
hook, nor about the places the script lists as "can't tell"."""

from __future__ import annotations

import importlib
import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


SCRIPT = runpy.run_path(str(ROOT / "scripts" / "job_rights.py"))


@pytest.mark.parametrize("app", SCRIPT["APPS"])
def test_every_job_declares_the_rights_of_the_commands_it_calls(app: str) -> None:
    modules = importlib.import_module(app).assembly.modules
    assert SCRIPT["findings"](modules, ROOT) == []
