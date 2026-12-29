"""Keeping a rate, and fetching the day's rates where a source is connected.

The rows of the selection policy are made with the first rate of a pair, so that
``service.determine_rate`` finds it: entered and fetched rates count alike, the
latest day wins and, within a day, the one recorded last."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import partner
from dotmac_kernel.display import company_currency, company_day
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import resolve_strict
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_fx_policy import service
from dotmac_fx_policy.contracts import (
    Conflict,
    CreateRateType,
    RecordRateObservation,
    RegisterRateSource,
    SetSelectionPolicy,
)
from dotmac_fx_policy.models import (
    FXRateObservation,
    FXRateSource,
    FXRateType,
    FXSelectionPolicy,
)
from dotmac_fx_policy.settings import FETCH_CURRENCIES, RATE_FEED

MANUAL: Final = "MANUAL"
FETCHED: Final = "FETCHED"
_NAMES: Final = {MANUAL: "By hand", FETCHED: "Fetched"}
#: Equal for both, so that an old entry by hand never hides a newer fetched one.
_PRIORITY: Final = 100
_FIRST: Final = datetime(2000, 1, 1, tzinfo=UTC)


def _rate_type(db: Session, scope: TenantScope) -> FXRateType:
    found = db.scalar(
        select(FXRateType)
        .where(
            FXRateType.tenant_id == scope.tenant_id,
            or_(FXRateType.is_default.is_(True), FXRateType.code == "SPOT"),
            FXRateType.retired_on.is_(None),
        )
        .order_by(FXRateType.is_default.desc())
        .limit(1)
    )
    if found is None and db.scalar(
        select(FXRateType.id).where(
            FXRateType.tenant_id == scope.tenant_id, FXRateType.code == "SPOT"
        )
    ):
        raise Conflict("The spot rate type is retired. Bring it back or set a default.")
    return found or service.create_rate_type(
        db, scope=scope, command=CreateRateType("SPOT", "Spot", is_default=True)
    )


def _source(db: Session, scope: TenantScope, code: str) -> FXRateSource:
    found = db.scalar(
        select(FXRateSource).where(
            FXRateSource.tenant_id == scope.tenant_id, FXRateSource.code == code
        )
    )
    return found or service.register_rate_source(
        db,
        scope=scope,
        command=RegisterRateSource(code, _NAMES[code], priority=_PRIORITY),
    )


def _selectable(
    db: Session, scope: TenantScope, type_id: UUID, base: str, quote: str
) -> None:
    """A company's own policy for the pair is left as it is."""
    held = db.scalar(
        select(FXSelectionPolicy.id)
        .where(
            FXSelectionPolicy.tenant_id == scope.tenant_id,
            FXSelectionPolicy.rate_type_id == type_id,
            FXSelectionPolicy.base_currency == base,
            FXSelectionPolicy.quote_currency == quote,
        )
        .limit(1)
    )
    if held is None:
        service.set_selection_policy(
            db,
            scope=scope,
            command=SetSelectionPolicy(type_id, base, quote, _FIRST),
        )


def _day_start(day: date) -> datetime:
    return datetime.combine(day, time(), tzinfo=UTC)


def keep(
    db: Session,
    *,
    tenant_id: UUID,
    base: str,
    quote: str,
    rate: object,
    day: date,
    source_code: str,
    reference: str,
    recorded_by: UUID | None = None,
) -> FXRateObservation:
    """One unit of ``base`` is ``rate`` of ``quote`` on ``day``."""
    scope = TenantScope(tenant_id)
    base, quote = base.strip().upper(), quote.strip().upper()
    try:
        number = Decimal(str(rate))
    except InvalidOperation:
        raise Conflict("exchange rate must be finite and positive") from None
    kind = _rate_type(db, scope)
    row = service.record_rate_observation(
        db,
        scope=scope,
        command=RecordRateObservation(
            kind.id,
            _source(db, scope, source_code).id,
            base,
            quote,
            number,
            _day_start(day),
            datetime.now(UTC),
            reference,
        ),
    )
    row.recorded_by_id = recorded_by
    _selectable(db, scope, kind.id, base, quote)
    _selectable(db, scope, kind.id, quote, base)
    db.flush()
    return row


def _known(db: Session, tenant_id: UUID, one: str, other: str, day: date) -> bool:
    """Whether the pair already has a rate of that day, whoever said it."""
    pair = FXRateObservation
    return (
        db.scalar(
            select(pair.id)
            .where(
                pair.tenant_id == tenant_id,
                pair.base_currency.in_((one, other)),
                pair.quote_currency.in_((one, other)),
                pair.effective_at == _day_start(day),
            )
            .limit(1)
        )
        is not None
    )


def fetch_day(db: Session, tenant_id: UUID) -> tuple[int, int]:
    """The listed currencies against the company's, from the connected source:
    ``(kept, not answered)``. A day that has a rate is left alone."""
    listed = str(
        resolve_strict(db, FETCH_CURRENCIES, scope=SettingScope.tenant(tenant_id))
    )
    own = company_currency(db, tenant_id)
    wanted = sorted(
        {code.strip().upper() for code in listed.split(",") if code.strip()} - {own}
    )
    fetch = partner(RATE_FEED) if wanted else None
    if fetch is None:
        return 0, 0
    today = company_day(db, tenant_id, datetime.now(UTC))
    kept = missed = 0
    for code in wanted:
        answer = fetch(db, tenant_id, code) if len(code) == 3 else None
        rate = None if answer is None else answer[1].get(own)
        # a day ahead of the company's own: the source writes by another zone
        if answer is None or rate is None or (answer[0] - today).days > 1:
            missed += 1
            continue
        day = min(answer[0], today)
        if _known(db, tenant_id, code, own, day):
            continue
        keep(
            db,
            tenant_id=tenant_id,
            base=code,
            quote=own,
            rate=rate,
            day=day,
            source_code=FETCHED,
            reference=f"fetched:{code}:{own}:{day.isoformat()}",
        )
        kept += 1
    return kept, missed


def fetch_job(session: Session, scope: Any, run_context: Any) -> Any:
    import sys

    kept, missed = fetch_day(session, scope.tenant_id)
    outcome = getattr(sys.modules[type(run_context).__module__], "JobOutcome")  # noqa: B009
    return outcome(
        detail=f"kept {kept}, not answered {missed}",
        counters={"kept": kept, "not_answered": missed},
    )


__all__ = ["FETCHED", "MANUAL", "fetch_day", "fetch_job", "keep"]
