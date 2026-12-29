"""Evidence of a filed return is never taken off; a wrong file is said to be
replaced, with why."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import doctype_resource
from dotmac_kernel.lists import ActionRefused
from dotmac_tax.evidence import KEPT_EVIDENCE


def _removing(monkeypatch, kept: bool) -> list:
    removed: list = []
    road = SimpleNamespace(staff_remove=lambda *a: removed.append(a))
    monkeypatch.setattr(doctype_resource, "record_files_road", lambda: road)
    monkeypatch.setattr(doctype_resource, "_still_open", lambda *a, **k: None)
    monkeypatch.setattr(doctype_resource, "files_are_kept", lambda *a: kept)
    monkeypatch.setattr(doctype_resource, "_files_changed", lambda *a, **k: None)
    doctype_resource.remove_staff_file(
        None, SimpleNamespace(code="tax.return"), uuid4(), uuid4()
    )
    return removed


def test_nothing_is_taken_off_a_filed_return(monkeypatch) -> None:
    with pytest.raises(ActionRefused):
        _removing(monkeypatch, True)


def test_before_filing_a_file_may_be_taken_off(monkeypatch) -> None:
    assert len(_removing(monkeypatch, False)) == 1


def test_a_return_keeps_its_files_from_filing_on() -> None:
    assert KEPT_EVIDENCE.statuses == ("filed", "accepted", "rejected")
