"""Rates entered and fetched: what is selected, and what is never changed."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from dotmac_fx_policy import models, rates
from dotmac_fx_policy.contracts import Conflict, DetermineRate
from dotmac_fx_policy.manifest import module
from dotmac_fx_policy.service import determine_rate
from dotmac_fx_policy.settings import DOMAIN, FETCH_CURRENCIES
from dotmac_kernel import contributions
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import (
    Contribution,
    ContributionRegistry,
    Partner,
    install_contributions,
)
from dotmac_kernel.display import company_currency
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.settings_models import DomainSetting, DomainSettingHistory
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
TODAY = datetime.now(UTC).date()
SCOPE = TenantScope(TENANT)


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_fx_policy": None}},
    )
    for table in (Tenant, Party, DomainSetting, DomainSettingHistory):
        table.__table__.create(engine)
    for name in models.TENANT_TABLES:
        models.metadata_table(name).create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="a", name="A"))
        session.flush()
        yield session
    engine.dispose()


_HELD = (
    "_active",
    "_loaded",
    "_points",
    "_datasets",
    "_feeds",
    "_choices",
    "_grounds",
    "_followers",
)


def _source(fetch: object | None) -> None:
    """Install the module with, or without, a source of rates beside it."""
    modules = [module]
    if fetch is not None:
        given = Contribution("fx_policy.rate_feed", Partner("source", fetch))
        modules.append(
            ModuleManifest(
                code="source",
                version="1.0.0",
                works_with=("fx_policy",),
                contributions=(given,),
            )
        )
    install_contributions(ContributionRegistry(modules))


@pytest.fixture(autouse=True)
def no_source() -> Iterator[None]:
    held = {name: getattr(contributions, name) for name in _HELD}
    _source(None)
    yield
    for name, value in held.items():
        setattr(contributions, name, value)


def _keep(db: Session, rate: str, day: date = TODAY, **how: object) -> object:
    return rates.keep(
        db,
        tenant_id=TENANT,
        base="usd",
        quote="eur",
        rate=rate,
        day=day,
        source_code=str(how.get("source", rates.MANUAL)),
        reference=f"test:{uuid.uuid4()}",
    )


def _ask(db: Session, base: str = "USD", quote: str = "EUR") -> Decimal:
    return determine_rate(
        db,
        scope=SCOPE,
        command=DetermineRate(
            f"q:{uuid.uuid4()}", base, quote, "SPOT", datetime.now(UTC)
        ),
    ).rate


def test_the_first_rate_of_a_pair_is_selectable_both_ways(db: Session) -> None:
    _keep(db, "0.5")
    assert _ask(db) == Decimal("0.5")
    assert _ask(db, "EUR", "USD") == Decimal(2)


def test_a_correction_is_a_new_rate_and_what_was_determined_stays(
    db: Session,
) -> None:
    first = _keep(db, "0.5")
    before = determine_rate(
        db,
        scope=SCOPE,
        command=DetermineRate("booked", "USD", "EUR", "SPOT", datetime.now(UTC)),
    )
    _keep(db, "0.6")
    assert _ask(db) == Decimal("0.6")
    assert first.rate == Decimal("0.5")
    held = db.scalar(
        select(models.FXRateDetermination).where(
            models.FXRateDetermination.id == before.determination_id
        )
    )
    assert held is not None and held.rate == Decimal("0.5")


def test_a_newer_fetched_rate_is_not_hidden_by_an_older_one_by_hand(
    db: Session,
) -> None:
    _keep(db, "0.5", TODAY - timedelta(days=2))
    _keep(db, "0.7", source=rates.FETCHED)
    assert _ask(db) == Decimal("0.7")


def test_an_old_rate_is_refused_and_says_where_to_enter_one(db: Session) -> None:
    _keep(db, "0.5", TODAY - timedelta(days=30))
    with pytest.raises(Conflict, match="older than 7 days.*Exchange rates"):
        _ask(db)


def _fetch_from(db: Session, rate: str, day: date = TODAY) -> str:
    own = company_currency(db, TENANT)
    other = "EUR" if own != "EUR" else "USD"
    db.add(
        DomainSetting(
            tenant_id=TENANT,
            domain=DOMAIN,
            key=FETCH_CURRENCIES.key,
            value_type=FETCH_CURRENCIES.value_type,
            value_text=other,
            is_active=True,
        )
    )
    db.flush()
    _source(lambda *_: (day, {own: Decimal(rate)}))
    return other


def test_nothing_is_fetched_until_currencies_and_a_source_are_there(
    db: Session,
) -> None:
    assert rates.fetch_day(db, TENANT) == (0, 0)
    _source(lambda *_: pytest.fail("nothing is listed"))
    assert rates.fetch_day(db, TENANT) == (0, 0)


def test_a_fetch_keeps_a_day_once_and_never_overwrites(db: Session) -> None:
    other = _fetch_from(db, "3")
    assert rates.fetch_day(db, TENANT) == (1, 0)
    assert rates.fetch_day(db, TENANT) == (0, 0)
    assert _ask(db, other, company_currency(db, TENANT)) == Decimal(3)


def test_a_source_that_does_not_answer_keeps_the_old_rate(db: Session) -> None:
    _fetch_from(db, "3")
    _source(lambda *_: None)
    assert rates.fetch_day(db, TENANT) == (0, 1)
    assert db.scalar(select(models.FXRateObservation)) is None


def test_the_new_rights_are_the_administrators_only() -> None:
    assert all(item.default_roles == ("admin",) for item in module.permissions)
