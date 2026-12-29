""" "Keep this": only a marked report as delivered, never a line per person, and
only by somebody who may take the data out and sees all of it."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_reporting import kept


def _column(name: str, private: bool = False, record: str | None = None):
    return SimpleNamespace(name=name, private=private, record=record)


DATA = SimpleNamespace(
    columns=[
        _column("account"),
        _column("amount"),
        _column("who", record="party.person"),
        _column("phone", private=True),
    ],
    export_permission="a.export",
    sees_all="a.all",
)


def _shape(*columns: str) -> SimpleNamespace:
    return SimpleNamespace(columns=columns, group_by=(), totals=())


@pytest.mark.parametrize("name", ["who", "phone", "customer.name"])
def test_no_line_per_person(name: str) -> None:
    assert kept.per_person(DATA, _shape("account", name))


@pytest.mark.parametrize(
    ("held", "keeps", "may"),
    [
        ({"a.export", "a.all"}, True, True),
        ({"a.export"}, True, False),
        ({"a.all"}, True, False),
        ({"a.export", "a.all"}, False, False),
    ],
)
def test_who_may_keep(
    monkeypatch: pytest.MonkeyPatch, held: set[str], keeps: bool, may: bool
) -> None:
    definition = SimpleNamespace(code="a.month", keeps=keeps)
    monkeypatch.setattr(kept.figures, "reports_for", lambda viewer: (definition,))
    viewer = SimpleNamespace(holds=held.__contains__)
    assert kept.may_keep(viewer, "report:a.month", DATA, _shape("account")) is may
    assert not kept.may_keep(viewer, "view:x", DATA, _shape("account"))
