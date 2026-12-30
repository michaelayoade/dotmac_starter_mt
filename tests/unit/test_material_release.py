"""A vendor asks for material for their own project work only."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from dotmac_procurement import releases
from dotmac_procurement.contracts import ContractError

_NOW = datetime(2030, 1, 7, tzinfo=UTC)


def _asked(monkeypatch, *, belongs, project, what="two drums of cable", lines=()):
    person = SimpleNamespace(id=uuid.uuid4())
    db = SimpleNamespace(
        scalar=lambda query: belongs,
        execute=lambda query: SimpleNamespace(all=lambda: list(lines)),
    )
    monkeypatch.setattr(releases, "object_session", lambda row: db)
    monkeypatch.setattr(releases, "signed_in_person", lambda db: person)
    order = SimpleNamespace(
        tenant_id=uuid.uuid4(),
        id=uuid.uuid4(),
        supplier_party_id=uuid.uuid4(),
        project_id=project,
        project_name="Tower",
    )
    return releases.ask_release(
        SimpleNamespace(), order, SimpleNamespace(values={"what": what}), _NOW
    )


def test_it_is_kept_against_the_order(monkeypatch) -> None:
    [row] = _asked(monkeypatch, belongs=uuid.uuid4(), project=uuid.uuid4())

    assert (row.what, row.project_name) == ("two drums of cable", "Tower")


@pytest.mark.parametrize(
    ("said", "why"),
    [
        ({"belongs": None, "project": uuid.uuid4()}, "their own work"),
        ({"belongs": uuid.uuid4(), "project": None}, "no project"),
        ({"belongs": uuid.uuid4(), "project": uuid.uuid4(), "what": " "}, "needed"),
    ],
)
def test_why_nothing_is_asked(monkeypatch, said, why) -> None:
    with pytest.raises(ContractError, match=why):
        _asked(monkeypatch, **said)


def test_an_order_with_no_project_takes_the_one_its_lines_name(monkeypatch) -> None:
    named = SimpleNamespace(project_name="Mast")
    [row] = _asked(monkeypatch, belongs=uuid.uuid4(), project=None, lines=(named,))

    assert row.project_name == "Mast"

    with pytest.raises(ContractError, match="several projects"):
        _asked(monkeypatch, belongs=uuid.uuid4(), project=None, lines=(named, named))
