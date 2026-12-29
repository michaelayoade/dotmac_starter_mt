"""Every one-time key a package builds is of a kind the kernel takes.

A key of another kind raises when it is built, so the button or the file behind
it ends in an error every time (D-1182). One reading, in
``scripts/command_key_kinds.py``. Written new, not run.
"""

from __future__ import annotations

from pathlib import Path

from scripts.command_key_kinds import faults

ROOT = Path(__file__).resolve().parents[2]


def test_every_key_is_a_form_message_or_job_key() -> None:
    wrong = faults(ROOT, ROOT.glob("packages/*/src/**/*.py"))
    assert not wrong, wrong
