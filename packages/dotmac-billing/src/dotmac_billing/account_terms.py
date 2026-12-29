"""Account terms: dated per-account contract terms over a tenant default.

Contract type (prepaid | postpaid), period, postpaid billing timing and postpaid
grace are owned here, on the billing account. Two append-only tables hold them:
dated versions of an account's own terms (every term nullable, NULL = use the
tenant default) and dated versions of the tenant default (every term set).

Billing performs no period arithmetic and reads no clock. Callers read the terms
*at the start of the period they charge* (``get_effective_account_terms``), so a
change dated mid-period only affects periods that start after it. Back-dating is
refused by the database (``effective_from`` may not precede the DB recording
instant). Commands run in the caller's transaction and never commit.

Correction: a version that has not yet taken effect may be corrected by recording a
new version at the same ``effective_from``; at one ``effective_from`` only the latest
recorded version counts (``recorded_at`` desc, then ``id`` desc) and it replaces the
earlier one wholly. Both rows stay (append-only). A version already in effect cannot
be superseded because the new row would be back-dated. Re-recording identical terms at
the same ``effective_from`` is an exact retry and is refused
(``terms_version_exists``).

Cutover order: record the tenant default and each migrated account's terms BEFORE the
flip, with ``effective_from`` = the flip instant; a caller that is already live always
sends a future ``effective_from`` (e.g. the next period start). Terms cannot be
back-dated.

Resolution at instant ``at``: the account's latest version with
``effective_from <= at`` is that account's statement of overrides; each term it
leaves NULL, and every term when the account has no such version, comes from the
latest default version with ``effective_from <= at``. Each resolved term reports
its source and the version id it came from. A term that neither says is a
refusal: an account whose own terms say all four needs no default.

On the day an account opens, its own terms count: terms recorded that day to
hold from then on cannot start before they are recorded, so a charge dated
earlier (the order it came from, the start of the day) is read with them.

Existing Billing commands are unchanged; nothing here is called by them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final, Generic, Literal, TypeVar, cast
from uuid import UUID, uuid4

from dotmac_kernel.cache import PlatformScope, Scope, TenantScope
from dotmac_kernel.display import company_day
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_models import SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_billing import models
from dotmac_billing.contracts import CollectionTiming
from dotmac_billing.errors import BillingConflict, BillingRuleViolation

ContractType = Literal["prepaid", "postpaid"]
TermsPeriod = Literal["daily", "monthly", "quarterly", "annually"]
PostpaidBillingTiming = Literal["period_start", "period_end"]
TermSource = Literal["customer", "default"]

CONTRACT_TYPES: tuple[str, ...] = ("prepaid", "postpaid")
TERMS_PERIODS: tuple[str, ...] = ("daily", "monthly", "quarterly", "annually")
POSTPAID_BILLING_TIMINGS: tuple[str, ...] = ("period_start", "period_end")

#: The start value of a customer's payment terms.
PAYMENT_DAYS: SettingSpec[int] = SettingSpec(
    domain=SettingDomain("billing"),
    key="payment_days",
    value_type=SettingValueType("integer"),
    default=14,
    min_value=0,
    max_value=365,
    label="Days to pay an invoice",
    description="Used where neither the customer nor the default terms say.",
)
register_specs([PAYMENT_DAYS])

T = TypeVar("T")

#: "To hold from now on": the database refuses an earlier start, so a caller adds
#: a moment to its clock.
_FROM_NOW = timedelta(minutes=1)


def _aware(value: object, name: str) -> None:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise BillingRuleViolation(
            "terms_instant_invalid", f"{name} must be a timezone-aware datetime"
        )


def _text(value: object, name: str) -> None:
    if not isinstance(value, str) or not value.strip() or len(value) > 255:
        raise BillingRuleViolation(
            "terms_attribution_invalid", f"{name} must be 1 to 255 non-blank characters"
        )


def _member(
    value: object, allowed: tuple[str, ...], name: str, *, nullable: bool
) -> None:
    if value is None and nullable:
        return
    if not isinstance(value, str) or value not in allowed:
        raise BillingRuleViolation(
            "terms_value_invalid", f"{name} must be one of {', '.join(allowed)}"
        )


def _grace(value: object, *, nullable: bool) -> None:
    if value is None and nullable:
        return
    if (
        not isinstance(value, timedelta)
        or isinstance(value, bool)
        or value < timedelta(0)
    ):
        raise BillingRuleViolation(
            "terms_value_invalid", "postpaid_grace must be a non-negative timedelta"
        )


def _days(value: object) -> None:
    if value is None:
        return
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 365:
        raise BillingRuleViolation(
            "terms_value_invalid", "payment_days must be a whole number up to 365"
        )


def _scope(scope: object) -> None:
    if not isinstance(scope, TenantScope | PlatformScope) or (
        isinstance(scope, TenantScope) and not isinstance(scope.tenant_id, UUID)
    ):
        raise BillingRuleViolation(
            "scope_mismatch", "account terms require an explicit scope"
        )


@dataclass(frozen=True, slots=True)
class RecordAccountTermsV1:
    """One dated version of an account's own terms; a NULL term uses the default.

    The version is a complete statement of the account's overrides: a term left
    ``None`` returns to the tenant default from ``effective_from``.
    """

    scope: Scope
    billing_account_id: UUID
    effective_from: datetime
    actor_ref: str
    reason: str
    contract_type: ContractType | None = None
    period: TermsPeriod | None = None
    postpaid_billing_timing: PostpaidBillingTiming | None = None
    postpaid_grace: timedelta | None = None
    payment_days: int | None = None

    def __post_init__(self) -> None:
        _scope(self.scope)
        if not isinstance(self.billing_account_id, UUID):
            raise BillingRuleViolation(
                "invalid_account_id", "billing account identity must be a UUID"
            )
        _aware(self.effective_from, "effective_from")
        _text(self.actor_ref, "actor_ref")
        _text(self.reason, "reason")
        _member(self.contract_type, CONTRACT_TYPES, "contract_type", nullable=True)
        _member(self.period, TERMS_PERIODS, "period", nullable=True)
        _member(
            self.postpaid_billing_timing,
            POSTPAID_BILLING_TIMINGS,
            "postpaid_billing_timing",
            nullable=True,
        )
        _grace(self.postpaid_grace, nullable=True)
        _days(self.payment_days)


@dataclass(frozen=True, slots=True)
class RecordDefaultTermsV1:
    """One dated version of the tenant default terms; every term is required."""

    scope: Scope
    effective_from: datetime
    contract_type: ContractType
    period: TermsPeriod
    postpaid_billing_timing: PostpaidBillingTiming
    postpaid_grace: timedelta
    actor_ref: str
    reason: str
    payment_days: int | None = None
    #: From when it is recorded: ``effective_from`` is then taken from the
    #: database's clock as the version is written, after any wait for a lock.
    from_now: bool = False

    def __post_init__(self) -> None:
        _scope(self.scope)
        _aware(self.effective_from, "effective_from")
        _text(self.actor_ref, "actor_ref")
        _text(self.reason, "reason")
        _member(self.contract_type, CONTRACT_TYPES, "contract_type", nullable=False)
        _member(self.period, TERMS_PERIODS, "period", nullable=False)
        _member(
            self.postpaid_billing_timing,
            POSTPAID_BILLING_TIMINGS,
            "postpaid_billing_timing",
            nullable=False,
        )
        _grace(self.postpaid_grace, nullable=False)
        _days(self.payment_days)


@dataclass(frozen=True, slots=True)
class TermsVersionRefV1:
    """The recorded version: its identity and the DB recording instant."""

    id: UUID
    effective_from: datetime
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class EffectiveTermV1(Generic[T]):
    value: T
    source: TermSource
    version_id: UUID


@dataclass(frozen=True, slots=True)
class AccountTermsV1:
    billing_account_id: UUID
    at: datetime
    contract_type: EffectiveTermV1[ContractType]
    period: EffectiveTermV1[TermsPeriod]
    postpaid_billing_timing: EffectiveTermV1[PostpaidBillingTiming]
    postpaid_grace: EffectiveTermV1[timedelta]


_COLLECTED: Final[dict[ContractType, CollectionTiming]] = {
    "prepaid": "advance",
    "postpaid": "arrears",
}


def collection_timing_of(terms: AccountTermsV1) -> CollectionTiming:
    """What a charge made under these terms says about who pays ahead. When it
    is invoiced (``postpaid_billing_timing``) says nothing about that."""
    return _COLLECTED[terms.contract_type.value]


def _plane(scope: Scope) -> tuple[Any, Any, Any]:
    if isinstance(scope, TenantScope):
        return (
            models.BillingAccount,
            models.BillingAccountTermsVersion,
            models.BillingTermsDefaultsVersion,
        )
    return (
        models.PlatformBillingAccount,
        models.PlatformBillingAccountTermsVersion,
        models.PlatformBillingTermsDefaultsVersion,
    )


def _scoped(statement: Any, scope: Scope, model: Any) -> Any:
    if isinstance(scope, TenantScope):
        return statement.where(model.tenant_id == scope.tenant_id)
    return statement


def _require_account(db: Session, scope: Scope, account_id: UUID) -> None:
    account = _plane(scope)[0]
    found = db.execute(
        _scoped(select(account.id).where(account.id == account_id), scope, account)
    ).first()
    if found is None:
        raise BillingRuleViolation(
            "account_not_found", "the billing account does not exist in this scope"
        )


_TERM_FIELDS = (
    "contract_type",
    "period",
    "postpaid_billing_timing",
    "postpaid_grace",
    "payment_days",
)


def _same_terms(latest: Any, row: Any) -> bool:
    return all(getattr(latest, name) == getattr(row, name) for name in _TERM_FIELDS)


def _unique_constraint(table: str) -> str:
    return f"uq_{table}_effective"


def _append(
    db: Session, scope: Scope, row: Any, *, latest: Any = None
) -> TermsVersionRefV1:
    if latest is not None and _same_terms(latest, row):
        # L2: an exact retry of the current latest version at this instant.
        raise BillingConflict(
            "terms_version_exists",
            "identical terms are already recorded for that effective_from",
        )
    try:
        with conflict_savepoint(db):
            db.add(row)
            db.flush()
    except IntegrityError as exc:
        orig = exc.orig
        code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
        constraint = getattr(getattr(orig, "diag", None), "constraint_name", None)
        if constraint == _unique_constraint(row.__tablename__):
            raise BillingConflict(
                "terms_version_exists",
                "terms are already recorded for that effective_from",
            ) from exc
        # The admission trigger raises a bare check_violation (no constraint name).
        if code == "23514" and "back-dated" in str(orig):
            raise BillingRuleViolation(
                "terms_back_dated",
                "terms cannot take effect before the instant they are recorded",
            ) from exc
        raise
    # recorded_at is stamped by the database trigger; read it back.
    db.refresh(row)
    return TermsVersionRefV1(
        id=row.id, effective_from=row.effective_from, recorded_at=row.recorded_at
    )


def _latest_at(db: Session, scope: Scope, model: Any, *where: Any) -> Any:
    """The superseding version: latest recorded at the latest effective_from."""
    return db.execute(
        _scoped(
            select(model)
            .where(*where)
            .order_by(
                model.effective_from.desc(),
                model.recorded_at.desc(),
                model.id.desc(),
            )
            .limit(1),
            scope,
            model,
        )
    ).scalar_one_or_none()


def contract_type_at(
    db: Session, *, scope: Scope, account_id: UUID, at: datetime
) -> str | None:
    """The account's contract type at ``at``; None while nobody has said one.

    The same reading as the database's prepaid check: the account's own value,
    else the default's.
    """
    _, version, default = _plane(scope)
    customer = _latest_at(
        db,
        scope,
        version,
        version.billing_account_id == account_id,
        version.effective_from <= at,
    )
    if customer is not None and customer.contract_type is not None:
        return str(customer.contract_type)
    base = _latest_at(db, scope, default, default.effective_from <= at)
    return None if base is None else str(base.contract_type)


def payment_days_at(
    db: Session, *, scope: Scope, account_id: UUID, at: datetime
) -> int:
    """Days from a postpaid invoice to its due day: the account's own, else the
    default terms', else the company's setting."""
    _, version, default = _plane(scope)
    for found in (
        _latest_at(
            db,
            scope,
            version,
            version.billing_account_id == account_id,
            version.effective_from <= at,
        ),
        _latest_at(db, scope, default, default.effective_from <= at),
    ):
        if found is not None and found.payment_days is not None:
            return int(found.payment_days)
    tenant_id = scope.tenant_id if isinstance(scope, TenantScope) else None
    return int(resolve(db, PAYMENT_DAYS, tenant_id=tenant_id))


def _read_at(db: Session, scope: Scope, account_id: UUID, at: datetime) -> datetime:
    """``at``, or the start of the account's opening terms where ``at`` is before
    them. Opening terms: the first own version, recorded on the day the account
    opened to hold from then on. Terms agreed for a later day, or first recorded
    on a later day, never reach back.

    The day is the company's (UTC on the platform plane).
    """
    if not isinstance(scope, TenantScope):
        return at
    account, version, _ = _plane(scope)
    first = db.execute(
        _scoped(
            select(version)
            .where(version.billing_account_id == account_id)
            .order_by(version.effective_from, version.recorded_at, version.id)
            .limit(1),
            scope,
            version,
        )
    ).scalar_one_or_none()
    if first is None or at >= first.effective_from:
        return at
    opened = db.scalar(
        _scoped(
            select(account.created_at).where(account.id == account_id), scope, account
        )
    )
    from_now_on = first.effective_from - first.recorded_at <= _FROM_NOW
    same_day = company_day(db, scope.tenant_id, first.recorded_at) == company_day(
        db, scope.tenant_id, opened
    )
    return first.effective_from if from_now_on and same_day else at


def customer_of_account(db: Session, *, scope: Scope, account_id: UUID) -> UUID | None:
    """The customer a billing account belongs to, where it was opened for one."""
    account = _plane(scope)[0]
    if not hasattr(account, "customer_id"):
        return None
    return db.scalar(
        _scoped(
            select(account.customer_id).where(account.id == account_id), scope, account
        )
    )


def record_account_terms(
    db: Session, *, command: RecordAccountTermsV1
) -> TermsVersionRefV1:
    """Append one dated version of an account's terms. Never commits."""
    if not isinstance(command, RecordAccountTermsV1):
        raise BillingRuleViolation(
            "invalid_command", "record_account_terms needs RecordAccountTermsV1"
        )
    scope = command.scope
    _require_account(db, scope, command.billing_account_id)
    _, version, _ = _plane(scope)
    values: dict[str, object] = {
        "id": uuid4(),
        "billing_account_id": command.billing_account_id,
        "effective_from": command.effective_from,
        "contract_type": command.contract_type,
        "period": command.period,
        "postpaid_billing_timing": command.postpaid_billing_timing,
        "postpaid_grace": command.postpaid_grace,
        "payment_days": command.payment_days,
        "actor_ref": command.actor_ref,
        "reason": command.reason,
    }
    if isinstance(scope, TenantScope):
        values["tenant_id"] = scope.tenant_id
    latest = _latest_at(
        db,
        scope,
        version,
        version.billing_account_id == command.billing_account_id,
        version.effective_from == command.effective_from,
    )
    return _append(db, scope, version(**values), latest=latest)


def record_default_terms(
    db: Session, *, command: RecordDefaultTermsV1
) -> TermsVersionRefV1:
    """Append one dated version of the tenant default terms. Never commits."""
    if not isinstance(command, RecordDefaultTermsV1):
        raise BillingRuleViolation(
            "invalid_command", "record_default_terms needs RecordDefaultTermsV1"
        )
    scope = command.scope
    _, _, default = _plane(scope)
    values: dict[str, object] = {
        "id": uuid4(),
        "effective_from": command.effective_from,
        "contract_type": command.contract_type,
        "period": command.period,
        "postpaid_billing_timing": command.postpaid_billing_timing,
        "postpaid_grace": command.postpaid_grace,
        "payment_days": command.payment_days,
        "actor_ref": command.actor_ref,
        "reason": command.reason,
    }
    if isinstance(scope, TenantScope):
        values["tenant_id"] = scope.tenant_id
    if command.from_now:
        starts = db.scalar(select(func.clock_timestamp())) + timedelta(seconds=1)
        values["effective_from"] = starts
        # the same terms asked again say nothing new, whatever the moment
        latest = _latest_at(db, scope, default, default.effective_from <= starts)
    else:
        latest = _latest_at(
            db, scope, default, default.effective_from == command.effective_from
        )
    return _append(db, scope, default(**values), latest=latest)


def first_default_terms_from(db: Session, *, scope: Scope) -> datetime | None:
    """From when the company has had default terms; ``None``: it has none. For a
    record older than that, which is judged by the first ones."""
    _scope(scope)
    _, _, default = _plane(scope)
    return cast(
        "datetime | None",
        db.execute(
            _scoped(select(func.min(default.effective_from)), scope, default)
        ).scalar(),
    )


def get_effective_account_terms(
    db: Session, *, scope: Scope, account_id: UUID, at: datetime
) -> AccountTermsV1:
    """Resolve the account's terms at ``at`` (read-only; the caller owns the txn).

    Refuses when the account does not exist in the scope, or when a term is said
    neither by the account nor by a default version effective then. Before the
    account's opening terms, the moment of those is read (``_read_at``).
    """
    _scope(scope)
    if not isinstance(account_id, UUID):
        raise BillingRuleViolation(
            "invalid_account_id", "billing account identity must be a UUID"
        )
    _aware(at, "at")
    _require_account(db, scope, account_id)
    _, version, default = _plane(scope)
    read_at = _read_at(db, scope, account_id, at)
    # Supersede step: at one effective_from only the latest recorded version counts.
    customer = _latest_at(
        db,
        scope,
        version,
        version.billing_account_id == account_id,
        version.effective_from <= read_at,
    )
    base = _latest_at(db, scope, default, default.effective_from <= read_at)

    def effective(name: str) -> EffectiveTermV1[Any]:
        if customer is not None and getattr(customer, name) is not None:
            return EffectiveTermV1(getattr(customer, name), "customer", customer.id)
        if base is None:
            raise BillingRuleViolation(
                "terms_default_missing",
                "no default terms are recorded for that moment (Billing, "
                "Default terms) and the account does not say all of its own",
            )
        return EffectiveTermV1(getattr(base, name), "default", base.id)

    return AccountTermsV1(
        billing_account_id=account_id,
        at=at,
        contract_type=cast(EffectiveTermV1[ContractType], effective("contract_type")),
        period=cast(EffectiveTermV1[TermsPeriod], effective("period")),
        postpaid_billing_timing=cast(
            EffectiveTermV1[PostpaidBillingTiming], effective("postpaid_billing_timing")
        ),
        postpaid_grace=cast(EffectiveTermV1[timedelta], effective("postpaid_grace")),
    )


__all__ = [
    "AccountTermsV1",
    "ContractType",
    "EffectiveTermV1",
    "PostpaidBillingTiming",
    "RecordAccountTermsV1",
    "RecordDefaultTermsV1",
    "TermSource",
    "TermsPeriod",
    "TermsVersionRefV1",
    "collection_timing_of",
    "customer_of_account",
    "get_effective_account_terms",
    "payment_days_at",
    "record_account_terms",
    "record_default_terms",
]
