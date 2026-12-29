"""A new price or plan allowance is usable, starts today at the earliest and
stands once."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.models import Tenant
from dotmac_usage_rating import pages
from dotmac_usage_rating.models import RatingRule
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
TOMORROW = (datetime.now(UTC) + timedelta(days=1)).isoformat()


@pytest.fixture
def ctx(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    monkeypatch.setattr(pages, "resolve_value", lambda *a, **k: False)
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_usage_rate": None}},
    )
    Tenant.__table__.create(engine)
    RatingRule.__table__.create(engine)
    with Session(engine) as db:
        db.add(Tenant(id=TENANT, slug="a", name="A"))
        db.flush()
        yield SimpleNamespace(db=db, tenant_id=TENANT)
    engine.dispose()


def _new(ctx: SimpleNamespace, **said: object) -> None:
    values = {
        "code": "data",
        "currency": "ngn",
        "unit_price": "100",
        "effective_from": TOMORROW,
        **said,
    }
    pages._new_price(ctx, uuid.uuid4(), values)


@pytest.mark.parametrize(
    "said",
    [
        {"unit_price": "0"},
        {"unit_price": "-1"},
        {"currency": "naira"},
        {"code": " "},
        {"effective_from": "2020-01-01T00:00:00+00:00"},
    ],
)
def test_an_unusable_price_is_refused(ctx, said) -> None:
    with pytest.raises(ActionRefused):
        _new(ctx, **said)


def test_one_price_stands_once_from_a_moment(ctx) -> None:
    _new(ctx)
    with pytest.raises(ActionRefused):
        _new(ctx)
