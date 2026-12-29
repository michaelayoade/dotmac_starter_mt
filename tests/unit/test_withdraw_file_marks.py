"""A withdrawn audience is taken off the files a record now uses, and no other
mark with it. Written new, not run.
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_files import access
from dotmac_kernel.testing.stand_ins import stand_in


def test_the_current_links_lose_the_one_audience(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def link(marked: str | None, superseded: object = None) -> SimpleNamespace:
        return SimpleNamespace(
            file_id=uuid4(), marked_for=marked, superseded_at=superseded
        )

    theirs, other, none = link("customer installer"), link("installer"), link(None)
    old = link("customer", superseded="then")
    rows = [(item, None) for item in (theirs, other, none, old)]
    monkeypatch.setattr(access, "_record_rows", lambda *a, **k: rows)
    said: list[tuple[object, set[str]]] = []
    monkeypatch.setattr(
        access,
        "mark_file_for",
        stand_in(
            access.mark_file_for,
            lambda db, **k: said.append((k["file_id"], k["audiences"])),
        ),
    )
    access._close_marks(None, uuid4(), "projects.project", [uuid4()], "customer", "")
    assert said == [(theirs.file_id, {"installer"})]
