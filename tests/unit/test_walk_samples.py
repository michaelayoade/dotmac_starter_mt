"""What a walk leaves unsaid, as the test kit fills it in (D-2566, D-2567).

The kind is made up here: a line with one link a walk gives, so no database and
no composed app are needed.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from dotmac_kernel.testing import samples

from tests.scenarios import journey


def _box(name: str, *, required: bool = False, kind: str = "text") -> Any:
    return SimpleNamespace(name=name, required=required, kind=kind, options=())


def _kind(code: str, columns: list[sa.Column[Any]], boxes: list[Any]) -> Any:
    table = sa.Table(code, sa.MetaData(), *columns)
    action = SimpleNamespace(code="create", fields=boxes, offered=None, start=None)
    model = SimpleNamespace(
        __kind__=SimpleNamespace(code=code, parent="head_id"), __table__=table
    )
    spec = SimpleNamespace(actions=[action], action=lambda _: action)
    return SimpleNamespace(
        code=code,
        model=model,
        kind=SimpleNamespace(declared=SimpleNamespace(spec=spec)),
    )


def _link(name: str, to: str, *, nullable: bool = False) -> sa.Column[Any]:
    said = SimpleNamespace(link=to, outside=None, choices=(), is_currency=False)
    return sa.Column(name, sa.Uuid, nullable=nullable, info={"dotmac_field": said})


def test_a_link_the_walk_gives_is_not_made(monkeypatch: pytest.MonkeyPatch) -> None:
    line = _kind("made_line", [_link("bill", "made_bill")], [_box("bill")])
    monkeypatch.setattr(samples, "resource_of_kind", lambda code: _kind(code, [], []))
    monkeypatch.setattr(samples, "list_action_boxes", lambda *_: ({"bill"}, set()))

    def made(*args: Any, **kwargs: Any) -> str:
        raise AssertionError("a second bill was made")

    monkeypatch.setattr(samples, "make_record", made)
    given = str(uuid.uuid4())
    ctx: Any = SimpleNamespace()
    assert journey._line(ctx, line, {"bill": given}) == {"bill": given}


def test_an_unsaid_tick_box_stays_as_the_form_opens_it() -> None:
    columns = [sa.Column(n, sa.Boolean, nullable=False) for n in ("off", "on", "said")]
    boxes = [_box(n, kind="checkbox") for n in ("off", "on", "said")]
    item = _kind("made_flags", columns, boxes)
    item.kind.declared.spec.actions[0].start = lambda ctx: {"on": "1"}
    ctx: Any = SimpleNamespace()
    walk = samples.values_for(ctx, item, given={"said": "true"}, as_opened=True)
    assert walk == {"off": "", "on": "1", "said": "true"}
    assert samples.values_for(ctx, item) == {"off": "1", "on": "1", "said": "1"}


def test_what_may_be_empty_is_not_filled_for_a_walk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    columns = [
        _link("category", "made_category", nullable=True),
        _link("supplier", "made_supplier"),
        sa.Column("ends_on", sa.Date, nullable=True),
    ]
    boxes = [_box(c.name) for c in columns]
    item = _kind("made_order", columns, boxes)
    targets = {c: _kind(c, [], []) for c in ("made_category", "made_supplier")}
    monkeypatch.setattr(samples, "resource_of_kind", targets.__getitem__)
    made: list[str] = []

    def make(ctx: Any, target: Any, **_: Any) -> str:
        made.append(target.code)
        return "a-record"

    monkeypatch.setattr(samples, "make_record", make)
    ctx: Any = SimpleNamespace()
    walk = samples.values_for(ctx, item, as_opened=True)
    assert walk == {"supplier": "a-record", "ends_on": ""}
    assert made == ["made_supplier"]


def test_an_unsaid_date_is_the_companys_day_and_stays_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(samples, "company_day", lambda db, tenant, at: at.date())
    new_year = datetime(2031, 12, 31, 23, 59, tzinfo=UTC)
    company: Any = SimpleNamespace(tenant_id=uuid.uuid4(), db=None, now=new_year)
    assert samples.day_of(company) == date(2031, 12, 31)
    company.now += timedelta(minutes=2)
    assert samples.day_of(company) == date(2031, 12, 31)
    other: Any = SimpleNamespace(tenant_id=uuid.uuid4(), db=None, now=company.now)
    assert samples.day_of(other) == date(2032, 1, 1)

    boxes = [_box("happened_on")]
    item = _kind("made_note", [sa.Column("happened_on", sa.Date)], boxes)
    assert samples.values_for(company, item) == {"happened_on": "2031-12-31"}
