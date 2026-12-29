"""'I have looked at it' on a file the person may not open says so and does not
ask for a second file (D-999)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_compliance_reporting import sent
from dotmac_kernel.exceptions import BadRequestError


def test_a_file_they_may_not_open_is_not_called_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    road = SimpleNamespace(staff_named=lambda *_: None)
    monkeypatch.setattr(sent, "record_files_road", lambda: road)
    with pytest.raises(BadRequestError, match="or it holds data you may not open"):
        sent.look(SimpleNamespace(), SimpleNamespace(id=uuid4()))  # type: ignore[arg-type]
