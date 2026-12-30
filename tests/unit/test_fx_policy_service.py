"""FX-policy behavior canaries adjudicated from ERP."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_fx_policy import service
from dotmac_fx_policy.contracts import (
    Conflict,
    CreateRateType,
    DetermineRate,
    RecordRateObservation,
    RegisterRateSource,
    SetSelectionPolicy,
)
from dotmac_fx_policy.models import TENANT_TABLES
from dotmac_fx_policy.service import (
    create_rate_type,
    determine_rate,
    record_rate_observation,
    register_rate_source,
    set_selection_policy,
)
from dotmac_kernel import display
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.settings_models import DomainSetting, DomainSettingHistory
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

TENANT_A = uuid.uuid4()
NOW = datetime(2026, 8, 20, tzinfo=UTC)


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_fx_policy": None}},
    )
    for table in (Tenant, Party, DomainSetting, DomainSettingHistory):
        table.__table__.create(engine)
    from dotmac_fx_policy import models

    for name in TENANT_TABLES:
        models.metadata_table(name).create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT_A, slug="a", name="A"))
        session.flush()
        yield session
    engine.dispose()


def _configured(db: Session) -> tuple[TenantScope, object, object]:
    scope = TenantScope(TENANT_A)
    rate_type = create_rate_type(
        db,
        scope=scope,
        command=CreateRateType("SPOT", "Spot", is_default=True),
    )
    source = register_rate_source(
        db,
        scope=scope,
        command=RegisterRateSource("MANUAL", "Manual", priority=10),
    )
    return scope, rate_type, source


def test_latest_effective_direct_observation_is_selected_and_evidenced(
    db: Session,
) -> None:
    scope, rate_type, source = _configured(db)
    policy = set_selection_policy(
        db,
        scope=scope,
        command=SetSelectionPolicy(
            rate_type.id,
            "USD",
            "NGN",
            NOW - timedelta(days=30),
            preferred_source_id=source.id,
            allow_inverse=True,
        ),
    )
    selected = record_rate_observation(
        db,
        scope=scope,
        command=RecordRateObservation(
            rate_type.id,
            source.id,
            "USD",
            "NGN",
            Decimal("1500.5000000000"),
            NOW - timedelta(days=2),
            NOW - timedelta(days=2),
            "manual:2026-08-18",
        ),
    )
    record_rate_observation(
        db,
        scope=scope,
        command=RecordRateObservation(
            rate_type.id,
            source.id,
            "USD",
            "NGN",
            Decimal("1550"),
            NOW + timedelta(days=1),
            NOW,
            "manual:2026-08-21",
        ),
    )

    result = determine_rate(
        db,
        scope=scope,
        command=DetermineRate("quote:1", "USD", "NGN", "SPOT", NOW),
    )

    assert result.rate == Decimal("1500.5000000000")
    assert result.observation_id == selected.id
    assert result.policy_id == policy.id
    assert result.source_code == "MANUAL"
    assert result.inverted is False
    assert result.determination_id is not None


def test_inverse_fallback_is_explicitly_controlled_by_policy(db: Session) -> None:
    scope, rate_type, source = _configured(db)
    set_selection_policy(
        db,
        scope=scope,
        command=SetSelectionPolicy(
            rate_type.id,
            "USD",
            "NGN",
            NOW - timedelta(days=30),
            preferred_source_id=source.id,
            allow_inverse=True,
        ),
    )
    record_rate_observation(
        db,
        scope=scope,
        command=RecordRateObservation(
            rate_type.id,
            source.id,
            "NGN",
            "USD",
            Decimal("0.000666666666666667"),
            NOW - timedelta(hours=1),
            NOW - timedelta(hours=1),
            "manual:inverse",
        ),
    )

    result = determine_rate(
        db,
        scope=scope,
        command=DetermineRate("quote:2", "USD", "NGN", "SPOT", NOW),
    )

    assert result.inverted is True
    assert result.rate == Decimal(1) / Decimal("0.000666666666666667")


def test_identity_pair_needs_no_policy_or_observation(db: Session) -> None:
    result = determine_rate(
        db,
        scope=TenantScope(TENANT_A),
        command=DetermineRate("quote:identity", "NGN", "ngn", "SPOT", NOW),
    )
    assert result.rate == Decimal(1)
    assert result.source_code == "identity"
    assert result.observation_id is None
    assert result.determination_id is None


def test_nonpositive_observation_and_missing_policy_fail_closed(db: Session) -> None:
    scope, rate_type, source = _configured(db)
    with pytest.raises(Conflict, match="positive"):
        record_rate_observation(
            db,
            scope=scope,
            command=RecordRateObservation(
                rate_type.id,
                source.id,
                "USD",
                "NGN",
                Decimal("0"),
                NOW,
                NOW,
                "manual:zero",
            ),
        )
    with pytest.raises(Conflict, match="policy"):
        determine_rate(
            db,
            scope=scope,
            command=DetermineRate("quote:missing", "USD", "NGN", "SPOT", NOW),
        )


def test_a_rate_older_than_the_setting_is_refused_with_its_date(db: Session) -> None:
    scope, rate_type, source = _configured(db)
    set_selection_policy(
        db,
        scope=scope,
        command=SetSelectionPolicy(
            rate_type.id,
            "USD",
            "NGN",
            NOW - timedelta(days=30),
            preferred_source_id=source.id,
        ),
    )
    record_rate_observation(
        db,
        scope=scope,
        command=RecordRateObservation(
            rate_type.id,
            source.id,
            "USD",
            "NGN",
            Decimal("1500"),
            NOW - timedelta(days=8),
            NOW - timedelta(days=8),
            "manual:old",
        ),
    )
    with pytest.raises(Conflict, match="older than 7 days"):
        determine_rate(
            db,
            scope=scope,
            command=DetermineRate("quote:old", "USD", "NGN", "SPOT", NOW),
        )


@pytest.mark.parametrize(
    ("greatest", "age", "taken"), [(7, 7, True), (7, 8, False), (0, 0, True)]
)
def test_in_lagos_a_rate_s_age_counts_the_day_it_is_kept_on(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    greatest: int,
    age: int,
    taken: bool,
) -> None:
    lagos = SimpleNamespace(timezone=display.zone_named("Africa/Lagos"))
    monkeypatch.setattr(display, "load_display", lambda db, tenant: lagos)
    monkeypatch.setattr(service, "resolve_strict", lambda *a, **k: greatest)
    scope, rate_type, source = _configured(db)
    set_selection_policy(
        db,
        scope=scope,
        command=SetSelectionPolicy(
            rate_type.id,
            "USD",
            "NGN",
            NOW - timedelta(days=30),
            preferred_source_id=source.id,
        ),
    )
    kept = NOW - timedelta(days=age)
    record_rate_observation(
        db,
        scope=scope,
        command=RecordRateObservation(
            rate_type.id,
            source.id,
            "USD",
            "NGN",
            Decimal("1500"),
            kept,
            kept,
            "manual:kept",
        ),
    )
    # 23:30 world time: already the next day in Lagos
    asked = NOW + timedelta(hours=23, minutes=30)
    command = DetermineRate("quote:lagos", "USD", "NGN", "SPOT", asked)
    if taken:
        assert determine_rate(db, scope=scope, command=command).rate == 1500
        return
    with pytest.raises(Conflict, match="older than 7 days"):
        determine_rate(db, scope=scope, command=command)
