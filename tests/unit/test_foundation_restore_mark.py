"""The mark a restore leaves in the form copying between apps reads."""

from __future__ import annotations

import re
from pathlib import Path

from dotmac_deployment_foundation.restore_mark import write_restore_mark


def test_each_restore_writes_a_new_mark(tmp_path: Path) -> None:
    assert write_restore_mark(tmp_path) is False
    (tmp_path / "web").mkdir()
    assert write_restore_mark(tmp_path) is True
    first = (tmp_path / "web" / "restore.mark").read_text("ascii").strip()
    assert re.fullmatch(r"[A-Za-z0-9_-]{8,128}", first)
    write_restore_mark(tmp_path)
    assert (tmp_path / "web" / "restore.mark").read_text("ascii").strip() != first
