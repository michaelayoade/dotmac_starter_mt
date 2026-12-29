"""F2 FundedCharge: pay one prepaid charge from account credit, or hold it pending.

Every command runs in the caller's transaction. Nothing here commits, rolls back,
opens a savepoint, reads a clock, or holds an amount. The money facts stay with
Billing; the instance row carries references and a state only.

Prepaid is pay as you go (whole charges only, oldest first):

* A due charge the balance covers in full is invoiced and paid from available
  credit in the same transaction: ``discharged``. Revenue and VAT are recognised
  at that moment and the prepayment liability falls.
* A charge the balance cannot cover in full stays ``pending``, held by flows
  only: no invoice, no VAT, no receivable, no deadline, no timer, no cancel. The
  service is off exactly while a ``pending`` row exists for it (D-F2-7:
  ``attention_required`` never keeps it off).
* A charge the source no longer holds, or whose account is no longer prepaid at
  the period start, is ``withdrawn`` and nothing is posted.
* An owner refusal on a charge the balance covers is ``attention_required``;
  ``retry_funded_charge`` is the one human path out of it.

The prepaid period starts when it is paid. F2 owns the instant: ``issue_at`` is
the charge's ``due_at`` at start, ``max(due_at, settlement.observed_at)`` on
re-evaluation, and ``max(due_at, settlement.observed_at)`` (or ``due_at``) on
retry; every posting instant comes from an owner fact. The charge source builds
the invoice command for that instant; F2 refuses it unless it carries the charge's
own identity and account, the amount due at ``issue_at`` and a verified service
period starting at ``issue_at``. The contract type and the period length are
Billing account terms, read at ``issue_at``.

GAP-5, the period rule: the period is ``[issue_at, end)`` where ``end`` counts the
terms period (day or month units) from ``issue_at`` in the policy's billing time
zone, clamped to the month end (private ``_service_period``). The command must be
``advance``, due at ``issue_at``, in the policy's time zone. A charge carrying an
enclosing period (``period_starts_at``/``period_ends_at``) is prorated by actual
calendar days when ``policy.proration`` allows: the amount is ``total`` x the days
from ``issue_at`` to the enclosing end / the days in it, rounded half-up once, and
the period is ``[issue_at, enclosing end)``. An enclosing period that disagrees
with the terms at its start, proration off, a wrong amount, a wrong zone or any
other period is ``charge_command_mismatch``. No day left is withdrawn as
``period_elapsed`` (``start_funded_charge`` refuses it and writes no row).

Assembly contract:

* The caller owns the transaction. An existing instance for the charge is a
  replay: its outcome is returned and no owner is called.
* ``start_funded_charge`` writes no row for a charge the source does not hold,
  whose account is not prepaid, or whose enclosing period is already over (refused
  ``period_elapsed``: the source must retire the charge); an owner exception
  propagates untouched. The
  caller rolls back, then calls ``record_funded_charge_attention`` in a NEW
  transaction.
* ``on_settlement_settled`` is routed by the assembly for
  ``money_flows.settle.settled.v1`` and for its own
  ``money_flows.funded_charge.reevaluate.v1``. It examines at most
  ``reevaluation_batch_cap`` pending rows and continues by event, resuming after
  the last row examined. An owner refusal raises ``FundedChargeStepFailed``; the
  transport rolls back, calls ``record_funded_charge_attention`` and returns
  normally so the event is not poisoned.
* ``on_account_credit_changed`` (GAP-L1) is routed by the assembly for every
  tenant ``billing.receivable.position.v2`` and for ``money_flows.funded_charge.
  credit_recheck.v1``. Credit can reach an account with no deposit (an opening
  lot, an admitted held partition, a staff reversal); the same re-evaluation runs
  with the period starting at ``max(due_at, newest credit line since due_at)``.
  A technical fault raises and writes nothing; an owner refusal is a step failure
  recorded with ``continue_credit_recheck=True``.
* ``reevaluate_account_terms`` is called by the assembly when an account's
  contract terms change, and is routed for ``money_flows.funded_charge.
  terms_recheck.v1``. It only withdraws (or sends to attention); it never pays.
* ``retry_funded_charge`` is human-triggered: gate it with a permission and pass
  the actor as ``actor_ref``.
* Lock order, always within one account: the Billing account first (via the
  funding availability or settlement read). ``start_funded_charge`` then takes
  the service advisory lock before it writes its row; re-evaluation, attention
  and retry lock the instance rows first and the service advisory lock after.
  Only one account is ever locked per call, and the funds check always uses the
  row's own account.
* F2 is the only writer of the PREPAID_DEPLETED access signal. The signal is an
  outbox event shaped like the Service Access Policy ``RecordAccessInputV2``;
  its ``source_version`` is the sum of ``version + 1`` over the service's rows,
  which rises with every write.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

from dotmac_billing import (
    HELD_FOR_CHARGE,
    ON_LET_GO,
    AccountTermsV1,
    ApplyAvailableCreditCommand,
    ApplyNonCashCredit,
    BillingError,
    BillingPorts,
    ClaimWithholding,
    DocumentsRefused,
    GetConfirmedSettlementV1,
    GetFundingAvailabilityV1,
    HoldGoodwill,
    HoldMoney,
    IssueRatedInvoiceV3,
    ReleaseHeldGoodwill,
    ReleaseHeldMoney,
    UseHeldGoodwill,
    UseHeldMoney,
    charge_is_covered,
    expected_withholding,
    free_money,
    get_billed_charge,
    get_confirmed_settlement,
    get_document_exposure,
    get_effective_account_terms,
    get_funding_availability,
    get_withholding_component_position,
    goodwill_hold_amount,
    hold_amount,
    loose_goodwill,
    what_is_paid_first,
)
from dotmac_kernel import command_guard
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import followers
from dotmac_kernel.idempotency import IdempotencyConflict
from dotmac_kernel.messaging import enqueue_event
from dotmac_kernel.money import Money
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import (
    BigInteger,
    Text,
    and_,
    case,
    exists,
    func,
    literal,
    or_,
    select,
)
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from dotmac_money_flows import waiting
from dotmac_money_flows._billing_road import actor_of, run_billing
from dotmac_money_flows._credit_dating import newest_credit_at
from dotmac_money_flows._service_period import (
    day_span,
    period_end,
    prorated,
    zone_of,
)
from dotmac_money_flows.contracts import (
    FUNDED_CHARGE_DEFINITION_VERSION,
    AccountCreditChangedV1,
    AccountTermsChangedV1,
    BalancePassFailed,
    CreditRecheckOutcomeV1,
    DatedChargeSource,
    FundedChargeCursorV1,
    FundedChargeInstanceV1,
    FundedChargeOutcomeV1,
    FundedChargePolicyV1,
    FundedChargePorts,
    FundedChargeRefused,
    FundedChargeState,
    FundedChargeStepFailed,
    RatedChargeKeyV1,
    RatedChargeV1,
    SettledFundsV1,
    StartFundedChargeV1,
    funded_charge_transition_allowed,
)
from dotmac_money_flows.events import (
    FUNDED_CHARGE_ATTENTION_EVENT_TYPE,
    FUNDED_CHARGE_CREDIT_RECHECK_EVENT_TYPE,
    FUNDED_CHARGE_DISCHARGED_EVENT_TYPE,
    FUNDED_CHARGE_REEVALUATE_EVENT_TYPE,
    FUNDED_CHARGE_TERMS_RECHECK_EVENT_TYPE,
    SERVICE_PAID,
    SERVICE_UNPAID,
)
from dotmac_money_flows.models import FundedChargeInstance
from dotmac_money_flows.order_funds import draw, money_for, own_money
from dotmac_money_flows.period_port import paid_ahead, period_owner

_log = logging.getLogger(__name__)

#: Constraint names a duplicate attempt can trip, as ``mf_0002`` creates them.
REPLAY_CONSTRAINTS = frozenset(
    {
        "funded_charge_instances_pkey",
        "uq_funded_charge_instances_charge",
        "uq_funded_charge_instances_tenant_id_id",
    }
)

#: The states in which a service is off (D-F2-7). ``attention_required`` is never
#: among them: our own posting errors leave the service on.
_DEFAULT_ACCESS_STATES = ("pending",)

_PAGE_LIMIT = 100
_CHARGE_REF_MAX_BYTES = 1024
_INSTANCE_NAMESPACE = uuid5(NAMESPACE_URL, "urn:dotmac:money-flows:funded-charge:v1")
_PREPAID = "prepaid"
_MISMATCH = "charge_command_mismatch"
_ELAPSED = "period_elapsed"
_SOURCE_ERROR = "charge_source_error"
_VERIFIED = "verified"
_ADVANCE = "advance"
_PRORATE = "actual_calendar_days"
_PRORATIONS = frozenset({_PRORATE, "none"})
_CODE_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_.-")


def _tenant(scope: TenantScope) -> UUID:
    if not isinstance(scope, TenantScope):
        raise TypeError("money flows requires a TenantScope")
    return scope.tenant_id


def _read_policy(
    db: Session, scope: TenantScope, ports: FundedChargePorts
) -> FundedChargePolicyV1:
    """Read the tenant policy and refuse a value F2 cannot honour.

    An unknown ``proration`` or ``billing_timezone`` raises ``ValueError`` before
    anything is written (as the ``reevaluation_batch_cap`` check does), so the
    event is redelivered rather than a charge being priced on a guess.
    """
    policy = ports.policy.read(db, scope=scope)
    if policy.proration not in _PRORATIONS:
        raise ValueError("proration must be actual_calendar_days or none")
    if zone_of(policy.billing_timezone) is None:
        raise ValueError("billing_timezone must be a known IANA time zone")
    return policy


def _zone(policy: FundedChargePolicyV1) -> ZoneInfo:
    zone = zone_of(policy.billing_timezone)
    if zone is None:  # unreachable behind _read_policy
        raise ValueError("billing_timezone must be a known IANA time zone")
    return zone


def _length_prefixed(*parts: str) -> str:
    return "".join(f"{len(part)}:{part}" for part in parts)


def charge_ref_for(key: RatedChargeKeyV1) -> str:
    """The canonical length-prefixed identity of a charge.

    Derived by flows from the key, so two different keys can never share a
    reference. A reference over 1024 bytes is refused and nothing is written.
    """
    ref = _length_prefixed(
        key.source_system, key.source_kind, key.source_fact_id, key.source_fact_version
    )
    if len(ref.encode("utf-8")) > _CHARGE_REF_MAX_BYTES:
        raise ValueError("charge identity exceeds 1024 bytes")
    return ref


def key_for_charge_ref(charge_ref: str) -> RatedChargeKeyV1:
    """Invert ``charge_ref_for`` (the reference is length-prefixed, so exact)."""
    parts: list[str] = []
    position = 0
    while position < len(charge_ref):
        colon = charge_ref.index(":", position)
        length = int(charge_ref[position:colon])
        parts.append(charge_ref[colon + 1 : colon + 1 + length])
        position = colon + 1 + length
    if len(parts) != 4:
        raise ValueError("not a charge reference")
    return RatedChargeKeyV1(parts[0], parts[1], parts[2], parts[3])


def instance_id_for(scope: TenantScope, charge_ref: str) -> UUID:
    """The deterministic instance id of a charge, so owner references are stable."""
    return uuid5(_INSTANCE_NAMESPACE, f"{_tenant(scope)}:{charge_ref}")


def is_funded_charge_replay_conflict(error: BaseException) -> bool:
    """True if ``error`` is the duplicate-charge violation (a replay).

    Matches the constraint name the driver reports and nothing else.
    """
    if not isinstance(error, IntegrityError):
        return False
    diag = getattr(error.orig, "diag", None)
    return getattr(diag, "constraint_name", None) in REPLAY_CONSTRAINTS


def _check_code(code: str) -> str:
    if not code or len(code) > 80 or any(c not in _CODE_CHARACTERS for c in code):
        raise ValueError("reason code must be a short machine code")
    return code


@dataclass(frozen=True, slots=True)
class _Ctx:
    db: Session
    scope: TenantScope
    tenant_id: UUID
    ports: FundedChargePorts
    policy: FundedChargePolicyV1
    actor_ref: str | None = None
    #: Newest-credit instants read this call, keyed by (window start, currency).
    credit_dates: dict[tuple[datetime, str], datetime | None] = field(
        default_factory=dict
    )

    @property
    def policy_version(self) -> str:
        return self.policy.version


# --------------------------------------------------------------------------
# Reads of our own table
# --------------------------------------------------------------------------
def _find(
    db: Session, tenant_id: UUID, *, charge_ref: str, lock: bool = False
) -> FundedChargeInstance | None:
    statement = select(FundedChargeInstance).where(
        FundedChargeInstance.tenant_id == tenant_id,
        FundedChargeInstance.charge_ref == charge_ref,
    )
    if lock:
        statement = statement.with_for_update()
    return db.execute(
        statement.execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _find_id(
    db: Session, tenant_id: UUID, instance_id: UUID, *, lock: bool = False
) -> FundedChargeInstance | None:
    statement = select(FundedChargeInstance).where(
        FundedChargeInstance.tenant_id == tenant_id,
        FundedChargeInstance.id == instance_id,
    )
    if lock:
        statement = statement.with_for_update()
    return db.execute(
        statement.execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _after(cursor: FundedChargeCursorV1) -> Any:
    return or_(
        FundedChargeInstance.created_at > cursor.created_at,
        and_(
            FundedChargeInstance.created_at == cursor.created_at,
            FundedChargeInstance.id > cursor.id,
        ),
    )


_USED_DAYS_REF = _length_prefixed("money_flows", "used_days")


def _ranks(db: Session, scope: TenantScope) -> list[Any]:
    """The order money pays waiting charges in, before their age."""
    first = what_is_paid_first(db, scope=scope)
    used = FundedChargeInstance.charge_ref.startswith(_USED_DAYS_REF, autoescape=True)
    ranks = []
    if first == "used_days":
        ranks.append(case((used, 0), else_=1))
    ranks.append(case((FundedChargeInstance.service_ref.is_not(None), 0), else_=1))
    if first == "renewal":
        ranks.append(case((used, 1), else_=0))
    return ranks


def waiting_in_order(
    db: Session, tenant_id: UUID, account_id: UUID, at: datetime
) -> list[tuple[RatedChargeKeyV1, Money | None, bool, bool]]:
    """(key, amount due or None where it can't be said, whether it keeps a
    service on, whether it waits behind those that do) of the account's charges
    that money would pay, in the order it pays them. It reads only."""
    from dotmac_money_flows.charging import charge_ports, charge_stopped

    scope = TenantScope(tenant_id)
    rows = db.scalars(
        select(FundedChargeInstance)
        .where(
            FundedChargeInstance.tenant_id == tenant_id,
            FundedChargeInstance.billing_account_id == account_id,
            FundedChargeInstance.state == FundedChargeState.PENDING.value,
            FundedChargeInstance.paid_from.is_(None),
        )
        .order_by(
            *_ranks(db, scope),
            FundedChargeInstance.created_at,
            FundedChargeInstance.id,
        )
    ).all()
    if not rows:
        return []
    ports = charge_ports()
    ctx = _Ctx(db, scope, tenant_id, ports, _read_policy(db, scope, ports))
    found = []
    for row in rows:
        key = key_for_charge_ref(row.charge_ref)
        if charge_stopped(db, tenant_id, key):  # no lock: it reads
            continue
        try:
            charge = ports.charges.read(db, scope=scope, key=key)
            if charge is None:
                continue
            due = _amount_at(ctx, charge, max(charge.due_at, at))
        except DocumentsRefused:
            due = None  # this one only: it can't be said
        if due is not None:
            # what was paid ahead for it is there already
            left = due.amount - _aside(db, scope, account_id, key)
            due = Money.of(max(left, Decimal(0)), due.currency)
        behind = _behind(db, scope, row.service_ref, row.charge_ref)
        found.append((key, due, row.service_ref is not None, behind))
    return found


def _paying_page(
    db: Session,
    scope: TenantScope,
    statement: Any,
    after: FundedChargeCursorV1 | None,
    limit: int,
) -> list[FundedChargeInstance]:
    """Waiting charges in the order money pays them, locked: what keeps a
    service on before the rest, then as set (oldest, or renewals before used
    days). Set to used days first, those come before all."""
    ranks = _ranks(db, scope)
    if after is not None:
        # where the last one examined stood in that order
        was = db.execute(
            select(*ranks).where(
                FundedChargeInstance.tenant_id == scope.tenant_id,
                FundedChargeInstance.id == after.id,
            )
        ).one()
        further = _after(after)
        for rank, value in zip(reversed(ranks), reversed(was), strict=True):
            further = or_(rank > value, and_(rank == value, further))
        statement = statement.where(further)
    return list(
        db.execute(
            statement.order_by(
                *ranks, FundedChargeInstance.created_at, FundedChargeInstance.id
            )
            .limit(limit)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalars()
    )


def _behind(
    db: Session, scope: TenantScope, service_ref: str | None, charge_ref: str
) -> bool:
    """It keeps no service on and is not used days paid before all, as set: so it
    is paid only when no charge that keeps one on waits."""
    if service_ref is not None:
        return False
    return not (
        what_is_paid_first(db, scope=scope) == "used_days"
        and charge_ref.startswith(_USED_DAYS_REF)
    )


def waits_behind_services(
    db: Session, tenant_id: UUID, key: RatedChargeKeyV1, service_ref: str | None
) -> bool:
    """The same for a charge not asked yet. It reads only."""
    return _behind(db, TenantScope(tenant_id), service_ref, charge_ref_for(key))


def _service_first(db: Session, scope: TenantScope, row: Any) -> bool:
    """Whether ``row``, which keeps no service on, must wait: a charge that does
    still waits on the account. Used days paid before all, as set, do not."""
    if not _behind(db, scope, row.service_ref, row.charge_ref):
        return False
    if _share_covers(db, scope, row):
        return False
    return bool(
        db.scalar(
            select(
                exists().where(
                    FundedChargeInstance.tenant_id == scope.tenant_id,
                    FundedChargeInstance.billing_account_id == row.billing_account_id,
                    FundedChargeInstance.state == FundedChargeState.PENDING.value,
                    FundedChargeInstance.service_ref.is_not(None),
                    FundedChargeInstance.paid_from.is_(None),
                )
            )
        )
    )


def _share_covers(db: Session, scope: TenantScope, row: Any) -> bool:
    """The order it was sold on holds all of it for this line: it takes nothing
    a service waits for, so it does not wait."""
    from dotmac_money_flows.charging import charge_ports

    ports = charge_ports()
    key = key_for_charge_ref(row.charge_ref)
    try:
        charge = ports.charges.read(db, scope=scope, key=key)
        if charge is None or charge.sale_line is None:
            return False
        ctx = _Ctx(db, scope, scope.tenant_id, ports, _read_policy(db, scope, ports))
        due = _amount_at(ctx, charge, charge.due_at)
    except DocumentsRefused:
        return False  # not known what it asks: it waits its turn
    return due is not None and due.amount <= own_money(
        db, scope, row.billing_account_id, charge.sale_line
    )


def _has_pending(db: Session, tenant_id: UUID, account_id: UUID) -> bool:
    return bool(
        db.scalar(
            select(
                exists().where(
                    FundedChargeInstance.tenant_id == tenant_id,
                    FundedChargeInstance.billing_account_id == account_id,
                    FundedChargeInstance.state == FundedChargeState.PENDING.value,
                )
            )
        )
    )


def _outcome(row: FundedChargeInstance, *, replayed: bool) -> FundedChargeOutcomeV1:
    return FundedChargeOutcomeV1(
        instance_id=row.id,
        state=FundedChargeState(row.state),
        reason_code=row.reason_code,
        version=row.version,
        billing_account_id=row.billing_account_id,
        document_id=row.document_id,
        replayed=replayed,
    )


def _view(row: FundedChargeInstance) -> FundedChargeInstanceV1:
    return FundedChargeInstanceV1(
        id=row.id,
        charge_ref=row.charge_ref,
        state=FundedChargeState(row.state),
        reason_code=row.reason_code,
        policy_version=row.policy_version,
        definition_version=row.definition_version,
        version=row.version,
        billing_account_id=row.billing_account_id,
        service_ref=row.service_ref,
        obligation_id=row.obligation_id,
        document_id=row.document_id,
        credit_draw_id=row.credit_draw_id,
        funding_settlement_id=row.funding_settlement_id,
        actor_ref=row.actor_ref,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _text(value: UUID | None) -> str | None:
    return None if value is None else str(value)


# --------------------------------------------------------------------------
# Events (caller's transaction; references only)
# --------------------------------------------------------------------------
def _emit(db: Session, row: FundedChargeInstance) -> None:
    state = FundedChargeState(row.state)
    if state is FundedChargeState.DISCHARGED:
        event_type = FUNDED_CHARGE_DISCHARGED_EVENT_TYPE
    elif state is FundedChargeState.ATTENTION_REQUIRED:
        event_type = FUNDED_CHARGE_ATTENTION_EVENT_TYPE
    else:
        return
    payload: dict[str, object] = {
        "instance_id": str(row.id),
        "charge_ref": row.charge_ref,
        "billing_account_id": str(row.billing_account_id),
        "service_ref": row.service_ref,
        "state": row.state,
        "reason_code": row.reason_code,
        "version": row.version,
        "obligation_id": _text(row.obligation_id),
        "document_id": _text(row.document_id),
        "credit_draw_id": _text(row.credit_draw_id),
        "funding_settlement_id": _text(row.funding_settlement_id),
    }
    enqueue_event(
        db,
        tenant_id=row.tenant_id,
        event_type=event_type,
        payload=payload,
        correlation_id=f"funded-charge:{row.id}:{row.version}",
    )


def _enqueue_reevaluate(
    db: Session,
    tenant_id: UUID,
    account_id: UUID,
    settlement_id: UUID,
    after: FundedChargeCursorV1 | None,
) -> None:
    payload: dict[str, object] = {
        "billing_account_id": str(account_id),
        "settlement_id": str(settlement_id),
        "after_created_at": None if after is None else after.created_at.isoformat(),
        "after_id": None if after is None else str(after.id),
    }
    marker = "start" if after is None else str(after.id)
    enqueue_event(
        db,
        tenant_id=tenant_id,
        event_type=FUNDED_CHARGE_REEVALUATE_EVENT_TYPE,
        payload=payload,
        correlation_id=f"funded-charge:reevaluate:{settlement_id}:{marker}",
    )


def _enqueue_terms_recheck(
    db: Session,
    tenant_id: UUID,
    account_id: UUID,
    at: datetime,
    after: FundedChargeCursorV1 | None,
) -> None:
    payload: dict[str, object] = {
        "billing_account_id": str(account_id),
        "at": at.isoformat(),
        "after_created_at": None if after is None else after.created_at.isoformat(),
        "after_id": None if after is None else str(after.id),
    }
    marker = "start" if after is None else str(after.id)
    enqueue_event(
        db,
        tenant_id=tenant_id,
        event_type=FUNDED_CHARGE_TERMS_RECHECK_EVENT_TYPE,
        payload=payload,
        correlation_id=f"funded-charge:terms-recheck:{account_id}:{at.isoformat()}:{marker}",
    )


def _enqueue_credit_recheck(
    db: Session,
    tenant_id: UUID,
    account_id: UUID,
    after: FundedChargeCursorV1 | None,
) -> None:
    payload: dict[str, object] = {
        "billing_account_id": str(account_id),
        "after_created_at": None if after is None else after.created_at.isoformat(),
        "after_id": None if after is None else str(after.id),
    }
    marker = "start" if after is None else str(after.id)
    enqueue_event(
        db,
        tenant_id=tenant_id,
        event_type=FUNDED_CHARGE_CREDIT_RECHECK_EVENT_TYPE,
        payload=payload,
        correlation_id=f"funded-charge:credit-recheck:{account_id}:{marker}",
    )


# --------------------------------------------------------------------------
# The service lock and the access signal
# --------------------------------------------------------------------------
def _service_state(db: Session, tenant_id: UUID, service_ref: str) -> tuple[bool, int]:
    """``(active, source_version)`` of a service, read under its lock."""
    active_rows, version_sum = db.execute(
        select(
            func.count(FundedChargeInstance.id).filter(
                FundedChargeInstance.state.in_(_DEFAULT_ACCESS_STATES),
                # paid for, only its invoice is missing: not off
                FundedChargeInstance.paid_from.is_(None),
            ),
            func.coalesce(func.sum(FundedChargeInstance.version + 1), 0),
        ).where(
            FundedChargeInstance.tenant_id == tenant_id,
            FundedChargeInstance.service_ref == service_ref,
        )
    ).one()
    return active_rows > 0, int(version_sum)


def service_access(db: Session, tenant_id: UUID, service_ref: str) -> tuple[bool, int]:
    """``(off for money, source_version)`` as it stands, for whoever starts to
    follow a service after its charge began to wait."""
    return _service_state(db, tenant_id, service_ref)


def lock_service(db: Session, tenant_id: UUID, service_ref: str) -> None:
    """Held to the end of the save by everything that changes or tells whether a
    service is off for money."""
    name = _length_prefixed("money_flows:service", str(tenant_id), service_ref)
    db.execute(
        select(
            func.pg_advisory_xact_lock(
                func.hashtextextended(literal(name, Text()), literal(0, BigInteger()))
            )
        )
    )


def _service_rows(
    db: Session, tenant_id: UUID, service_ref: str
) -> list[FundedChargeInstance]:
    """The unpaid waiting charges of a service."""
    return list(
        db.scalars(
            select(FundedChargeInstance).where(
                FundedChargeInstance.tenant_id == tenant_id,
                FundedChargeInstance.service_ref == service_ref,
                FundedChargeInstance.state == FundedChargeState.PENDING.value,
                FundedChargeInstance.paid_from.is_(None),
            )
        )
    )


def unpriced(db: Session, tenant_id: UUID, service_ref: str) -> bool:
    """The service has unpaid waiting charges and none of them can be priced:
    something of the company's own is missing (D-1615). Asked of the port
    itself; a charge that can be priced gives the service the ordinary rule,
    and so does one that can't be read at all: this look breaks nothing."""
    from dotmac_money_flows.charging import charge_ports

    rows = _service_rows(db, tenant_id, service_ref)
    if not rows:
        return False
    scope = TenantScope(tenant_id)
    try:
        ports = charge_ports()
        for row in rows:
            key = key_for_charge_ref(row.charge_ref)
            try:
                ports.charges.read(db, scope=scope, key=key)
            except DocumentsRefused as refused:
                if refused.code not in waiting.NEVER:
                    continue
            return False
    except DBAPIError:
        raise
    except Exception:  # its source is off, or fails: the ordinary rule
        _log.exception("a waiting charge of %s could not be read", service_ref)
        return False
    return True


def recheck_service(db: Session, tenant_id: UUID, service_ref: str) -> None:
    """Try the waiting charges of a service's accounts again."""
    rows = _service_rows(db, tenant_id, service_ref)
    for account_id in sorted({row.billing_account_id for row in rows}, key=str):
        recheck_waiting(db, tenant_id, account_id)


def _begin_service(ctx: _Ctx, service_ref: str | None) -> bool:
    """Take the service lock; return whether the service is off before a write."""
    if service_ref is None:
        return False
    lock_service(ctx.db, ctx.tenant_id, service_ref)
    return _service_state(ctx.db, ctx.tenant_id, service_ref)[0]


def _signal(
    ctx: _Ctx,
    row: FundedChargeInstance,
    was_active: bool,
    observed_at: datetime | None,
) -> None:
    """Say that a service's charge is unpaid, or paid, if that changed. Who stops
    services follows these two signals."""
    if row.service_ref is None:
        return
    active, source_version = _service_state(ctx.db, ctx.tenant_id, row.service_ref)
    if active == was_active:
        return
    if observed_at is None:
        # No charge to date it by: the database time of the transition.
        ctx.db.refresh(row)
        observed_at = row.updated_at
    for tell in followers(SERVICE_UNPAID if active else SERVICE_PAID):
        tell(
            ctx,
            service_reference=row.service_ref,
            active=active,
            source_reference=f"money_flows:funded_charge:{row.id}",
            observed_at=observed_at,
            source_version=source_version,
            policy_version=ctx.policy_version,
            correlation_id=f"funded-charge:access:{row.id}:{source_version}",
        )


def _observed(
    row: FundedChargeInstance, charge: RatedChargeV1 | None, issue_at: datetime
) -> datetime | None:
    if FundedChargeState(row.state) is FundedChargeState.DISCHARGED:
        return issue_at
    return None if charge is None else charge.due_at


# --------------------------------------------------------------------------
# Paid, and no invoice can be made yet
# --------------------------------------------------------------------------
def _funded_billing(
    ctx: _Ctx, command: str, value: Any, key: str, at: datetime
) -> UUID:
    return run_billing(
        ctx.db,
        ctx.scope,
        command,
        value,
        key=key,
        at=at,
        ports=BillingPorts(numbering=ctx.ports.numbering),
    )


def _release(ctx: _Ctx, row: FundedChargeInstance) -> None:
    """Let go what was kept for the charge: money, goodwill or both."""
    at = ctx.db.scalar(select(func.now()))
    if row.hold_id is not None:
        _funded_billing(
            ctx,
            "billing.funding.release",
            ReleaseHeldMoney(
                billing_account_id=row.billing_account_id,
                hold_id=row.hold_id,
                asked_by_holder=True,
            ),
            f"funded-charge:{row.id}:release:{row.version}",
            at,
        )
    if row.goodwill_hold_id is not None:
        _funded_billing(
            ctx,
            "billing.goodwill.release_set_aside",
            ReleaseHeldGoodwill(
                billing_account_id=row.billing_account_id,
                hold_id=row.goodwill_hold_id,
                asked_by_holder=True,
            ),
            f"funded-charge:{row.id}:goodwill-release:{row.version}",
            at,
        )


def _held_money(ctx: _Ctx, row: FundedChargeInstance) -> Money | None:
    if row.hold_id is None:
        return None
    return hold_amount(ctx.db, scope=ctx.scope, hold_id=row.hold_id)


def _cash_due(
    ctx: _Ctx, charge: RatedChargeV1, at: datetime
) -> tuple[Money, Decimal] | None:
    """The amount due at ``at``, and how much of it is cash of the account."""
    due = _amount_at(ctx, charge, at)
    if due is None:
        return None
    amount = due.amount
    if getattr(ctx.ports.charges, "may_withhold", True):
        # what the customer withholds as tax is never cash of the account
        command = ctx.ports.charges.issue_command(
            ctx.db, scope=ctx.scope, key=charge.key, issue_at=at
        )
        amount -= expected_withholding(command)
    return due, amount


def _short(
    ctx: _Ctx,
    row: FundedChargeInstance,
    charge: RatedChargeV1,
    at: datetime,
    free: Decimal,
) -> tuple[Decimal, Money] | None:
    """What the money held for a paid charge and ``free`` leave unpaid of it
    (nothing or less: covered), and what is held. None: it can't be said."""
    found = _cash_due(ctx, charge, at)
    held = _held_money(ctx, row)
    # kept by goodwill alone, nothing of the account's money is held (D-1263)
    if found is None or (held is None and row.goodwill_hold_id is None):
        return None
    if held is None:
        held = Money.of(Decimal(0), found[0].currency)
    kept = Decimal(0)
    if row.goodwill_hold_id is not None:
        kept = goodwill_hold_amount(
            ctx.db, scope=ctx.scope, hold_id=row.goodwill_hold_id
        )
    return found[1] - held.amount - kept - free, held


def paid_shorts(
    ctx: _Ctx, account_id: UUID
) -> list[tuple[FundedChargeInstance, tuple[Decimal, Money] | None]]:
    """What each paid charge of one account is short, in the order money pays
    them: the unused money is counted once, and so is each order's own for its
    lines' charges. The money run and "Charges waiting" both say this."""
    return _shorts(ctx, account_id)[0]


def goodwill_for_waiting(ctx: _Ctx, account_id: UUID, code: str) -> Decimal:
    """The goodwill in that currency that the short paid charges leave for the
    waiting ones (D-1299)."""
    left = _shorts(ctx, account_id)[1].get(code)
    return goodwill_left(ctx.db, ctx.scope, account_id, code) if left is None else left


def _shorts(
    ctx: _Ctx, account_id: UUID
) -> tuple[
    list[tuple[FundedChargeInstance, tuple[Decimal, Money] | None]],
    dict[str, Decimal],
]:
    """``paid_shorts``, and what of each currency's goodwill it leaves."""
    rows = ctx.db.scalars(
        select(FundedChargeInstance)
        .where(
            FundedChargeInstance.tenant_id == ctx.tenant_id,
            FundedChargeInstance.billing_account_id == account_id,
            FundedChargeInstance.state == FundedChargeState.PENDING.value,
            FundedChargeInstance.paid_from.is_not(None),
        )
        .order_by(
            *_ranks(ctx.db, ctx.scope),
            FundedChargeInstance.created_at,
            FundedChargeInstance.id,
        )
    ).all()
    if not rows:
        return [], {}
    free = free_money(ctx.db, scope=ctx.scope, account_id=account_id)
    had: dict[UUID, Decimal] = {}  # of each order line's money, already counted
    gifts: dict[str, Decimal] = {}  # goodwill naming no invoice, counted once
    said = []
    for row in rows:
        key = key_for_charge_ref(row.charge_ref)
        line, own, code = None, Decimal(0), ""
        try:
            rated = ctx.ports.charges.read(ctx.db, scope=ctx.scope, key=key)
            if rated is not None:
                line = rated.sale_line
                own = own_money(ctx.db, ctx.scope, account_id, line, had)
            found = None
            if rated is not None:
                code = rated.total.currency.code
                if code not in gifts:
                    gifts[code] = goodwill_left(ctx.db, ctx.scope, account_id, code)
                found = _short(ctx, row, rated, row.paid_from, free + own + gifts[code])
        except DocumentsRefused:
            found = None  # nothing is asked while it can't be worked out
        if found is not None:
            # what it takes beyond its held money: its order's first, then
            # goodwill, which is used before own money
            gift = gifts[code]
            taken = max(free + own + gift + found[0], Decimal(0))
            from_order = min(taken, own)
            if line is not None:
                had[line] = had.get(line, Decimal(0)) + from_order
            from_gift = min(taken - from_order, gift)
            gifts[code] = gift - from_gift
            free = max(free - (taken - from_order - from_gift), Decimal(0))
        said.append((row, found))
    return said, gifts


def _held_too_little(
    ctx: _Ctx, row: FundedChargeInstance, charge: RatedChargeV1, at: datetime
) -> bool:
    """A paid charge that held money, free money and its own order's no longer
    cover. It stays waiting, so nothing else falls with it; what the customer
    is shown and told is worked out by the money run
    (`waiting_money.refresh_short`)."""
    free = money_for(ctx.db, ctx.scope, row.billing_account_id, charge.sale_line)
    free += goodwill_left(
        ctx.db, ctx.scope, row.billing_account_id, charge.total.currency.code
    )
    found = _short(ctx, row, charge, at, free)
    if found is None or found[0] <= 0:
        return False
    short, held = found
    # said as the money run says it: what older charges use is not counted again
    for other, shared in paid_shorts(ctx, row.billing_account_id):
        if other.id == row.id and shared is not None and shared[0] > short:
            short = shared[0]
    left = Money.of(short, held.currency)
    waiting.keep(
        ctx.db,
        ctx.tenant_id,
        key_for_charge_ref(row.charge_ref),
        row.billing_account_id,
        DocumentsRefused(
            "held_too_little",
            f"{left.amount} {left.currency.code} left to pay.",
        ),
        held=None if _only_goodwill(row) else held,
        by_goodwill=_only_goodwill(row),
    )
    return True


def _only_goodwill(row: FundedChargeInstance) -> bool:
    return row.goodwill_hold_id is not None and row.hold_id is None


def is_paid(db: Session, tenant_id: UUID, key: RatedChargeKeyV1) -> bool:
    """Whether the charge is paid for and waits for its invoice only."""
    found = _find(db, tenant_id, charge_ref=charge_ref_for(key))
    return found is not None and found.paid_from is not None


def _keep_paid(
    ctx: _Ctx, row: FundedChargeInstance, charge: RatedChargeV1, paid_from: datetime
) -> None:
    """The money or goodwill is there and only the invoice is missing: keep it
    for this charge, fix the day, and keep the service on. Every later try uses
    the day."""
    try:
        found = _cash_due(ctx, charge, paid_from)
    except DocumentsRefused:
        return  # the tax to withhold is not known: it goes on waiting
    if found is None:
        return
    due, amount = found
    if amount <= 0:
        return
    account_id = row.billing_account_id
    ahead = paid_ahead(ctx.db, ctx.scope, account_id, charge.key)
    aside = Decimal(0) if ahead is None else ahead[1]
    free = money_for(ctx.db, ctx.scope, account_id, charge.sale_line)
    goodwill = goodwill_left(ctx.db, ctx.scope, account_id, due.currency.code)
    # what was paid ahead for this period first, then goodwill before the
    # customer's free money, as the invoice will take them
    from_goodwill = min(goodwill, max(amount - aside, Decimal(0)))
    from_money = amount - from_goodwill
    if from_money > max(free, Decimal(0)) + aside:
        return
    if ahead is not None:
        # held whole for this charge from here on: what was paid ahead goes first
        _funded_billing(
            ctx,
            "billing.funding.release",
            ReleaseHeldMoney(
                billing_account_id=account_id,
                hold_id=ahead[0],
                asked_by_holder=True,
            ),
            f"funded-charge:{row.id}:ahead:{row.version}",
            paid_from,
        )
        _ahead_used(ctx.db, ctx.tenant_id, ahead[0])
    # the order's money first, then held for this charge like any other
    if from_money > 0:
        draw(
            ctx.db,
            ctx.scope,
            row.billing_account_id,
            charge.sale_line,
            Money.of(from_money, due.currency),
            onto=f"c{row.id.hex}",
            attempt=f"keep{row.version}",
        )
    was_active = _begin_service(ctx, row.service_ref)
    key = key_for_charge_ref(row.charge_ref)
    named = {
        "source_system": key.source_system,
        "source_kind": key.source_kind,
        "source_fact_id": key.source_fact_id,
        "source_fact_version": key.source_fact_version,
    }
    hold_id = goodwill_hold_id = None
    if from_money > 0:
        hold_id = _funded_billing(
            ctx,
            "billing.funding.hold",
            HoldMoney(
                billing_account_id=row.billing_account_id,
                amount=Money.of(from_money, due.currency),
                why=HELD_FOR_CHARGE,
                held_from=paid_from,
                **named,
            ),
            f"funded-charge:{row.id}:hold:{row.version}",
            paid_from,
        )
    if from_goodwill > 0:
        goodwill_hold_id = _funded_billing(
            ctx,
            "billing.goodwill.set_aside",
            HoldGoodwill(
                billing_account_id=row.billing_account_id,
                amount=Money.of(from_goodwill, due.currency),
                held_from=paid_from,
                **named,
            ),
            f"funded-charge:{row.id}:goodwill-hold:{row.version}",
            paid_from,
        )
    row.paid_from, row.hold_id = paid_from, hold_id
    row.goodwill_hold_id = goodwill_hold_id
    row.version = row.version + 1
    # imported here: that module stands on this one
    from dotmac_money_flows.waiting_money import not_waiting

    not_waiting(ctx.db, ctx.tenant_id, row.charge_ref)
    ctx.db.flush()
    _signal(ctx, row, was_active, paid_from)


def hold_let_go(db: Session, tenant_id: UUID, hold_id: UUID) -> None:
    """Billing let a hold go (the bank took the money back, or it was released
    by itself): the charge waits for money again and its service goes off. In
    billing's save."""
    from dotmac_money_flows.charging import charge_ports

    # inside billing's command: this module's two tables, written in that save
    with command_guard.told(db, "money_flows", "hold_let_go"):
        row = db.execute(
            select(FundedChargeInstance)
            .where(
                FundedChargeInstance.tenant_id == tenant_id,
                or_(
                    FundedChargeInstance.hold_id == hold_id,
                    FundedChargeInstance.goodwill_hold_id == hold_id,
                ),
                FundedChargeInstance.state.in_(
                    (
                        FundedChargeState.PENDING.value,
                        FundedChargeState.ATTENTION_REQUIRED.value,
                    )
                ),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if row is None:
            # not a charge's money: perhaps a period paid ahead
            owner = period_owner()
            if owner is not None:
                # the bank's return is booked even where this fails
                try:
                    with conflict_savepoint(db):
                        owner.let_go(db, tenant_id, hold_id)
                except Exception:
                    _log.exception("a let-go hold %s was not passed on", hold_id)
            return
        scope = TenantScope(tenant_id)
        ports = charge_ports()
        # only its version is used here: an unreadable setting must not refuse a
        # bank's return
        ctx = _Ctx(db, scope, tenant_id, ports, ports.policy.read(db, scope=scope))
        was_active = _begin_service(ctx, row.service_ref)
        row.paid_from = row.hold_id = row.goodwill_hold_id = None
        row.version = row.version + 1
        db.flush()
        _signal(ctx, row, was_active, None)
        waiting.not_held(db, tenant_id, key_for_charge_ref(row.charge_ref))
        waiting.short(
            db,
            tenant_id,
            key_for_charge_ref(row.charge_ref),
            "Waiting for money: the money held for it is gone.",
        )


def still_to_pay(
    db: Session, tenant_id: UUID, account_id: UUID, at: datetime
) -> Decimal:
    """What the account's unpaid waiting charges of running services would
    take: that much of its money is not paid back.

    Goodwill is left out on purpose: this says how much of the customer's own
    money is not paid back, and counting a gift here would pay it out in
    cash."""
    from dotmac_money_flows.charging import charge_ports

    rows = db.scalars(
        select(FundedChargeInstance).where(
            FundedChargeInstance.tenant_id == tenant_id,
            FundedChargeInstance.billing_account_id == account_id,
            FundedChargeInstance.state == FundedChargeState.PENDING.value,
            FundedChargeInstance.paid_from.is_(None),
            FundedChargeInstance.service_ref.is_not(None),
        )
    ).all()
    if not rows:
        return Decimal(0)
    scope = TenantScope(tenant_id)
    ports = charge_ports()
    ctx = _Ctx(db, scope, tenant_id, ports, _read_policy(db, scope, ports))
    total = Decimal(0)
    had: dict[UUID, Decimal] = {}  # of each order line's money, already counted
    for row in rows:
        key = key_for_charge_ref(row.charge_ref)
        charge = ports.charges.read(db, scope=scope, key=key)
        if charge is None:
            continue
        due = _amount_at(ctx, charge, max(charge.due_at, at))
        if due is None:
            continue
        # the order's money is there once, however many of its lines wait (D-706)
        line = charge.sale_line
        own = min(due.amount, own_money(db, scope, account_id, line, had))
        own = max(own, Decimal(0))
        if line is not None:
            had[line] = had.get(line, Decimal(0)) + own
        ahead = _aside(db, scope, account_id, key)
        total += max(due.amount - own - ahead, Decimal(0))
    return total


def waiting_amount(db: Session, tenant_id: UUID, key: RatedChargeKeyV1) -> Decimal:
    """What the unpaid waiting charge of ``key`` would still take beyond what
    was paid ahead for it; 0: none waits (D-938)."""
    from dotmac_money_flows.charging import charge_ports

    row = db.scalar(
        select(FundedChargeInstance).where(
            FundedChargeInstance.tenant_id == tenant_id,
            FundedChargeInstance.charge_ref == charge_ref_for(key),
            FundedChargeInstance.state == FundedChargeState.PENDING.value,
            FundedChargeInstance.paid_from.is_(None),
        )
    )
    if row is None:
        return Decimal(0)
    scope = TenantScope(tenant_id)
    ports = charge_ports()
    ctx = _Ctx(db, scope, tenant_id, ports, _read_policy(db, scope, ports))
    charge = ports.charges.read(db, scope=scope, key=key)
    due = None if charge is None else _amount_at(ctx, charge, charge.due_at)
    if due is None:
        return Decimal(0)
    ahead = _aside(db, scope, row.billing_account_id, key)
    return max(due.amount - ahead, Decimal(0))


def paid_waiting(
    db: Session, tenant_id: UUID, account_id: UUID
) -> list[tuple[Decimal, str]]:
    """What is held for paid charges of an account whose invoice is not made."""
    rows = db.scalars(
        select(FundedChargeInstance).where(
            FundedChargeInstance.tenant_id == tenant_id,
            FundedChargeInstance.billing_account_id == account_id,
            FundedChargeInstance.hold_id.is_not(None),
        )
    ).all()
    found = []
    for row in rows:
        held = hold_amount(db, scope=TenantScope(tenant_id), hold_id=row.hold_id)
        if held is not None:
            found.append((held.amount, held.currency.code))
    return found


def paid_period(
    db: Session, tenant_id: UUID, row: FundedChargeInstance, ports: FundedChargePorts
) -> tuple[datetime, datetime] | None:
    """The period a paid charge's invoice will carry."""
    scope = TenantScope(tenant_id)
    # dates only, where the port can say them: no tax rate is needed for a period
    read = getattr(ports.charges, "dated", ports.charges.read)
    charge = read(db, scope=scope, key=key_for_charge_ref(row.charge_ref))
    if charge is None or row.paid_from is None:
        return None
    enclosing = _enclosing(charge)
    if _is_used_days(charge) and enclosing is not None:
        return enclosing
    if enclosing is not None:
        return row.paid_from, enclosing[1] + timedelta(days=charge.days_moved)
    zone = _zone(_read_policy(db, scope, ports))
    terms = _terms(db, scope, row.billing_account_id, row.paid_from)
    end = period_end(row.paid_from, terms.period.value, zone)
    return None if end is None else (row.paid_from, end)


def try_paid(db: Session, tenant_id: UUID, key: RatedChargeKeyV1) -> bool:
    """Try the invoice of a paid charge again; False where none is waiting."""
    from dotmac_money_flows.charging import charge_ports

    charge_ref = charge_ref_for(key)
    found = _find(db, tenant_id, charge_ref=charge_ref)
    if found is None or found.paid_from is None:
        return False
    scope = TenantScope(tenant_id)
    get_funding_availability(
        db,
        scope=scope,
        request=GetFundingAvailabilityV1(scope, found.billing_account_id),
    )  # account lock
    row = _find(db, tenant_id, charge_ref=charge_ref, lock=True)
    if row is None or row.state != FundedChargeState.PENDING.value:
        return False
    ports = charge_ports()
    ctx = _Ctx(db, scope, tenant_id, ports, _read_policy(db, scope, ports))
    _reevaluate_funded(ctx, row, lambda charge: charge.due_at, None)
    return True


# --------------------------------------------------------------------------
# Persistence of the outcome
# --------------------------------------------------------------------------
def _write(
    ctx: _Ctx,
    row: FundedChargeInstance | None,
    *,
    charge_ref: str,
    charge: RatedChargeV1 | None,
    state: FundedChargeState,
    reason_code: str | None,
    obligation_id: UUID | None = None,
    document_id: UUID | None = None,
    credit_draw_id: UUID | None = None,
    goodwill_effect_id: UUID | None = None,
    funding_settlement_id: UUID | None = None,
) -> FundedChargeInstance:
    """Insert the instance (``row`` None) or advance it, then emit its event."""
    if row is None:
        if charge is None:
            raise ValueError("a new instance needs the charge it is for")
        row = FundedChargeInstance(
            id=instance_id_for(ctx.scope, charge_ref),
            tenant_id=ctx.tenant_id,
            state=state.value,
            reason_code=reason_code,
            policy_version=ctx.policy_version,
            definition_version=FUNDED_CHARGE_DEFINITION_VERSION,
            version=0,
            actor_ref=ctx.actor_ref,
            charge_ref=charge_ref,
            billing_account_id=charge.billing_account_id,
            service_ref=charge.service_ref,
            obligation_id=obligation_id,
            document_id=document_id,
            credit_draw_id=credit_draw_id,
            goodwill_effect_id=goodwill_effect_id,
            funding_settlement_id=funding_settlement_id,
        )
        ctx.db.add(row)
    else:
        if not funded_charge_transition_allowed(FundedChargeState(row.state), state):
            raise FundedChargeRefused("transition_not_allowed")
        # before the row changes: the release flushes what the session holds
        # "needs a look" keeps the money held: only "withdrawn" lets it go
        releasing = row.paid_from is not None and state is FundedChargeState.WITHDRAWN
        if releasing:
            _release(ctx, row)
            row.paid_from = row.hold_id = row.goodwill_hold_id = None
            waiting.not_held(ctx.db, ctx.tenant_id, key_for_charge_ref(charge_ref))
        row.state = state.value
        row.reason_code = reason_code
        row.policy_version = ctx.policy_version
        row.obligation_id = obligation_id
        row.document_id = document_id
        row.credit_draw_id = credit_draw_id
        row.goodwill_effect_id = goodwill_effect_id
        if funding_settlement_id is not None:
            row.funding_settlement_id = funding_settlement_id
        if ctx.actor_ref is not None:
            row.actor_ref = ctx.actor_ref
        row.version = row.version + 1
    ctx.db.flush()
    _emit(ctx.db, row)
    return row


# --------------------------------------------------------------------------
# Owner steps
# --------------------------------------------------------------------------
def _terms(
    db: Session, scope: TenantScope, account_id: UUID, at: datetime
) -> AccountTermsV1:
    """The Billing account terms in force at ``at``."""
    return get_effective_account_terms(db, scope=scope, account_id=account_id, at=at)


def _is_prepaid(
    db: Session, scope: TenantScope, account_id: UUID, at: datetime
) -> bool:
    """The contract type is a Billing account term, read at the period start."""
    return _terms(db, scope, account_id, at).contract_type.value == _PREPAID


def _enclosing(charge: RatedChargeV1) -> tuple[datetime, datetime] | None:
    """The enclosing period of a prorated charge; None for an ordinary one."""
    if charge.period_starts_at is None or charge.period_ends_at is None:
        return None
    return charge.period_starts_at, charge.period_ends_at


def _enclosing_valid(charge: RatedChargeV1) -> bool:
    """Both ends or neither, timezone-aware, and a forward interval."""
    ends = (charge.period_starts_at, charge.period_ends_at)
    if ends == (None, None):
        return True
    if None in ends:
        return False
    start, end = charge.period_starts_at, charge.period_ends_at
    return bool(
        start is not None
        and end is not None
        and start.utcoffset() is not None
        and end.utcoffset() is not None
        and start < end
    )


def _is_used_days(charge: RatedChargeV1) -> bool:
    """Time already used, billed after a refund or kept on unpaid: its period is
    what it is, and so is its amount."""
    return charge.period_fixed or (
        charge.key.source_system == "money_flows"
        and charge.key.source_kind == "used_days"
    )


def _elapsed(
    charge: RatedChargeV1, issue_at: datetime, policy: FundedChargePolicyV1
) -> bool:
    """Nothing left to bill: a prorated charge whose enclosing period is over."""
    if _is_used_days(charge):
        return False
    enclosing = _enclosing(charge)
    if enclosing is None or not _enclosing_valid(charge):
        return False
    end = enclosing[1] + timedelta(days=charge.days_moved)
    return issue_at >= end or day_span(issue_at, end, _zone(policy)) < 1


def _amount_at(
    ctx: _Ctx, charge: RatedChargeV1, issue_at: datetime, *, bare: bool = False
) -> Money | None:
    """The amount due at ``issue_at``: ``total``, or for a part of a period what
    the port says is due then (``amount_due``: the part of the price once, then
    tax), else ``total``'s share of the days left. None when
    the charge cannot be priced (a malformed or elapsed enclosing period, or
    proration off): F2 then refuses the command, or withdraws an elapsed charge,
    and never guesses an amount. The policy is already validated by
    ``_read_policy``. ``bare``: ``charge`` was read by ``dated``, and the same
    share of its price is answered without tax being asked.
    """
    policy = ctx.policy
    enclosing = _enclosing(charge)
    if enclosing is None or _is_used_days(charge):
        return charge.total if _enclosing_valid(charge) else None
    zone = _zone(policy)
    if (
        policy.proration != _PRORATE
        or not _enclosing_valid(charge)
        or not enclosing[0]
        <= issue_at
        < enclosing[1] + timedelta(days=charge.days_moved)
    ):
        return None
    used = day_span(issue_at, enclosing[1], zone) + charge.days_moved
    whole = day_span(enclosing[0], enclosing[1], zone)
    if used < 1 or whole < 1:
        return None
    amount_due = None if bare else getattr(ctx.ports.charges, "amount_due", None)
    if amount_due is None:
        return prorated(charge.total, used, whole)
    due: Money = amount_due(ctx.db, scope=ctx.scope, key=charge.key, at=issue_at)
    return due


def _aside(db: Session, scope: TenantScope, account_id: UUID, key: Any) -> Decimal:
    """What was paid ahead for exactly this charge's period and is still held."""
    found = paid_ahead(db, scope, account_id, key)
    return Decimal(0) if found is None else found[1]


def _ahead_used(db: Session, tenant_id: UUID, hold_id: UUID) -> None:
    owner = period_owner()
    if owner is not None:
        owner.used(db, tenant_id, hold_id)


def _free(ctx: _Ctx, account_id: UUID, sale_line: UUID | None, key: Any) -> Decimal:
    """What a charge without money held on its row may take: the unused money
    less what is held for another, what its own order holds and what was paid
    ahead for it. Reading the availability takes the account lock."""
    get_funding_availability(
        ctx.db,
        scope=ctx.scope,
        request=GetFundingAvailabilityV1(ctx.scope, account_id),
    )
    ahead = _aside(ctx.db, ctx.scope, account_id, key)
    return money_for(ctx.db, ctx.scope, account_id, sale_line) + ahead


def goodwill_left(
    db: Session, scope: TenantScope, account_id: UUID, code: str
) -> Decimal:
    """Goodwill on the account that names no invoice: used before own money."""
    found = loose_goodwill(
        db, scope=scope, billing_account_id=account_id, currency=code
    )
    return sum((one.available for one in found), Decimal(0))


def _dated_with_goodwill(
    ctx: _Ctx, charge: RatedChargeV1, account_id: UUID, at: datetime
) -> datetime:
    """The day a waiting charge is paid from, ``at`` being the day of its money:
    where goodwill goes on it, not before that goodwill came. Goodwill is no
    line of the account's statement, so the money's day alone doesn't know it."""
    amount = _amount_at(ctx, charge, at)
    if amount is None:
        return at
    left = amount.amount
    for one in loose_goodwill(
        ctx.db,
        scope=ctx.scope,
        billing_account_id=account_id,
        currency=amount.currency.code,
    ):
        if left <= 0:
            break
        left -= one.available
        at = max(at, one.occurred_at)
    return at


def _use_goodwill(
    ctx: _Ctx, instance_id: UUID, account_id: UUID, invoice_id: UUID, at: datetime
) -> tuple[UUID | None, Money]:
    """Put the account's goodwill on a charge's new invoice, oldest first.
    Returns the first application (none: there was none) and what stays open."""
    owing = get_document_exposure(
        ctx.db, scope=ctx.scope, document_id=invoice_id
    ).collectible_receivable
    left, first = owing.amount, None
    for one in loose_goodwill(
        ctx.db,
        scope=ctx.scope,
        billing_account_id=account_id,
        currency=owing.currency.code,
    ):
        amount = min(one.available, left)
        if amount <= 0:
            continue
        ref = f"money-flows:funded-charge:{instance_id}:goodwill:{one.grant_id}"
        when = max(at, one.occurred_at)
        applied = run_billing(
            ctx.db,
            ctx.scope,
            "billing.goodwill.use",
            ApplyNonCashCredit(
                ctx.scope,
                one.grant_id,
                invoice_id,
                ref,
                "money_flows",
                ref,
                "1",
                actor_of(ctx.db),
                ref,
                when,
                Money(amount, owing.currency),
            ),
            key=ref,
            at=when,
        )
        first = first or applied
        left -= amount
    return first, Money(left, owing.currency)


def _fits(
    ctx: _Ctx, charge: RatedChargeV1, account_id: UUID, issue_at: datetime
) -> bool:
    """Whether the account's spendable credit covers the amount due now.

    ``account_id`` is the instance's own account, never the port's. Reading the
    availability also takes the Billing account lock. A charge that cannot be
    priced "fits": the discharge refuses or withdraws it, so it is never held
    pending behind an amount nobody can compute.
    """
    amount = _amount_at(ctx, charge, issue_at)
    free = _free(ctx, account_id, charge.sale_line, charge.key)  # takes the lock
    if amount is None or free >= amount.amount:
        return True
    goodwill = goodwill_left(ctx.db, ctx.scope, account_id, amount.currency.code)
    if free + goodwill >= amount.amount:
        return True
    # Tax the customer withholds counts too: billing says whether the invoice
    # this charge would get is covered. A port whose invoices never withhold is
    # not asked, so no tax result is stored for a question.
    if not getattr(ctx.ports.charges, "may_withhold", True):
        return False
    try:
        command = ctx.ports.charges.issue_command(
            ctx.db, scope=ctx.scope, key=charge.key, issue_at=issue_at
        )
        return charge_is_covered(
            ctx.db,
            scope=ctx.scope,
            command=command,
            own=own_money(ctx.db, ctx.scope, account_id, charge.sale_line)
            + _aside(ctx.db, ctx.scope, account_id, charge.key),
        )
    except (DBAPIError, DocumentsRefused):
        raise
    except Exception:
        return False


def _due_matches(command: IssueRatedInvoiceV3, issue_at: datetime) -> bool:
    """A prepaid invoice is due the day it is issued: the instant the period was
    paid for, or later where the invoice itself could only be made later."""
    issued = command.due_date_basis.issued_at
    if command.due_at == issue_at:
        return True
    return command.due_at == issued and issued is not None and issued >= issue_at


def _command_matches(
    ctx: _Ctx,
    command: IssueRatedInvoiceV3,
    key: RatedChargeKeyV1,
    account_id: UUID,
    charge: RatedChargeV1,
    issue_at: datetime,
) -> bool:
    """The port's invoice command must be this charge, for this period.

    The period length is the terms period at ``issue_at``. A prorated charge is
    checked against the terms at its own enclosing start (immutable: terms cannot
    be back-dated).
    """
    obligation = command.obligation
    period = obligation.service_period
    policy = ctx.policy
    zone = _zone(policy)
    amount = _amount_at(ctx, charge, issue_at)
    if amount is None or command.timezone != policy.billing_timezone:
        return False
    enclosing = _enclosing(charge)
    starts = issue_at
    if _is_used_days(charge) and enclosing is not None:
        starts, expected_end = enclosing
    elif enclosing is None:
        terms = _terms(ctx.db, ctx.scope, account_id, issue_at)
        expected_end = period_end(issue_at, terms.period.value, zone)
    else:
        start_terms = _terms(ctx.db, ctx.scope, account_id, enclosing[0])
        if period_end(enclosing[0], start_terms.period.value, zone) != enclosing[1]:
            return False
        expected_end = enclosing[1] + timedelta(days=charge.days_moved)
    return bool(
        (
            obligation.source_system,
            obligation.source_kind,
            obligation.source_fact_id,
            obligation.source_fact_version,
        )
        == (
            key.source_system,
            key.source_kind,
            key.source_fact_id,
            key.source_fact_version,
        )
        and obligation.billing_account_id == account_id == charge.billing_account_id
        and obligation.total_amount == amount
        and period.status.value == _VERIFIED
        and period.starts_at == starts
        and expected_end is not None
        and period.ends_at == expected_end
        and obligation.collection_timing == _ADVANCE
        and _due_matches(command, issue_at)
    )


def _gate(
    ctx: _Ctx,
    row: FundedChargeInstance,
    charge: RatedChargeV1,
    *,
    charge_ref: str,
    issue_at: datetime,
    funding_settlement_id: UUID | None,
) -> FundedChargeInstance | None:
    """Decide what needs no funds before the funds are looked at (lock held).

    A charge the port reports under another key or account is not this
    instance's charge: attention, no owner write, and no second account is
    locked. An account that is no longer prepaid at the period start withdraws
    the row whatever the balance. None means: go on to the funds check.
    """
    if (
        charge.key != key_for_charge_ref(charge_ref)
        or charge.billing_account_id != row.billing_account_id
        or not _enclosing_valid(charge)
    ):
        return _write(
            ctx,
            row,
            charge_ref=charge_ref,
            charge=charge,
            state=FundedChargeState.ATTENTION_REQUIRED,
            reason_code=_MISMATCH,
            funding_settlement_id=funding_settlement_id,
        )
    if not _is_prepaid(ctx.db, ctx.scope, row.billing_account_id, issue_at):
        return _write(
            ctx,
            row,
            charge_ref=charge_ref,
            charge=charge,
            state=FundedChargeState.WITHDRAWN,
            reason_code="contract_type_changed",
        )
    if _elapsed(charge, issue_at, ctx.policy):
        return _write(
            ctx,
            row,
            charge_ref=charge_ref,
            charge=charge,
            state=FundedChargeState.WITHDRAWN,
            reason_code=_ELAPSED,
        )
    return None


def _discharge(
    ctx: _Ctx,
    row: FundedChargeInstance | None,
    charge: RatedChargeV1,
    *,
    charge_ref: str,
    issue_at: datetime,
    funding_settlement_id: UUID | None,
) -> FundedChargeInstance:
    """Issue the invoice and pay it from credit, or record why not (lock held)."""
    key = key_for_charge_ref(charge_ref)
    account_id = charge.billing_account_id if row is None else row.billing_account_id
    if not _is_prepaid(ctx.db, ctx.scope, account_id, issue_at):
        if row is None:
            raise FundedChargeRefused("not_prepaid")
        return _write(
            ctx,
            row,
            charge_ref=charge_ref,
            charge=charge,
            state=FundedChargeState.WITHDRAWN,
            reason_code="contract_type_changed",
        )
    if _elapsed(charge, issue_at, ctx.policy):
        if row is None:
            raise FundedChargeRefused(_ELAPSED)
        return _write(
            ctx,
            row,
            charge_ref=charge_ref,
            charge=charge,
            state=FundedChargeState.WITHDRAWN,
            reason_code=_ELAPSED,
        )
    try:
        command: IssueRatedInvoiceV3 = ctx.ports.charges.issue_command(
            ctx.db, scope=ctx.scope, key=key, issue_at=issue_at
        )
    except (DBAPIError, DocumentsRefused):
        # A database fault (not an ORM usage error) is not a bad row: redeliver.
        # Something missing for the invoice keeps the charge waiting.
        raise
    except Exception as exc:
        if row is None:
            raise
        raise FundedChargeStepFailed(row.id, _SOURCE_ERROR) from exc
    if not _command_matches(ctx, command, key, account_id, charge, issue_at):
        return _write(
            ctx,
            row,
            charge_ref=charge_ref,
            charge=charge,
            state=FundedChargeState.ATTENTION_REQUIRED,
            reason_code=_MISMATCH,
            funding_settlement_id=funding_settlement_id,
        )
    instance_id = instance_id_for(ctx.scope, charge_ref)
    issued = command.due_date_basis.issued_at or issue_at
    invoice_id = run_billing(
        ctx.db,
        ctx.scope,
        "billing.invoice.issue",
        command,
        key=f"funded-charge:{instance_id}:issue:{issue_at.isoformat()}",
        at=issued,
        ports=BillingPorts(
            numbering=ctx.ports.numbering,
            obligation_sources=ctx.ports.obligation_sources,
        ),
    )
    billed = get_billed_charge(
        ctx.db,
        scope=ctx.scope,
        source_system=key.source_system,
        source_kind=key.source_kind,
        source_fact_id=key.source_fact_id,
        source_fact_version=key.source_fact_version,
    )
    if billed is None:
        raise FundedChargeRefused("charge_not_recorded")
    # The tax the customer withholds is claimed in the same save; what is left
    # is paid from the account.
    if any(
        component.residual.is_positive
        for component in get_withholding_component_position(
            ctx.db, scope=ctx.scope, document_id=invoice_id
        )
    ):
        claim = f"money-flows:funded-charge:{instance_id}:claim"
        run_billing(
            ctx.db,
            ctx.scope,
            "billing.tax.record",
            ClaimWithholding(
                billing_account_id=account_id,
                document_id=invoice_id,
                occurred_at=issued,
                source_ref=claim,
                actor_ref=actor_of(ctx.db),
            ),
            key=claim,
            at=issued,
        )
    hold_id = None if row is None else row.hold_id
    ahead = None
    if hold_id is None:
        ahead = paid_ahead(ctx.db, ctx.scope, account_id, key)
        hold_id = None if ahead is None else ahead[0]
    if hold_id is not None:
        _funded_billing(
            ctx,
            "billing.funding.use",
            UseHeldMoney(
                billing_account_id=account_id,
                hold_id=hold_id,
                document_id=invoice_id,
            ),
            f"funded-charge:{instance_id}:hold-use:{invoice_id}",
            issued,
        )
    if ahead is not None:
        _ahead_used(ctx.db, ctx.tenant_id, ahead[0])
    if row is not None and row.goodwill_hold_id is not None:
        _funded_billing(
            ctx,
            "billing.goodwill.use_set_aside",
            UseHeldGoodwill(
                billing_account_id=account_id,
                hold_id=row.goodwill_hold_id,
                document_id=invoice_id,
            ),
            f"funded-charge:{instance_id}:goodwill-hold-use:{invoice_id}",
            issued,
        )
    goodwill_effect_id, rest = _use_goodwill(
        ctx, instance_id, account_id, invoice_id, issued
    )
    # its own order's money is freed for what is left, then paid like any other
    if rest.is_positive:
        draw(
            ctx.db,
            ctx.scope,
            account_id,
            charge.sale_line,
            rest,
            onto=f"c{instance_id.hex}",
        )
    source_ref = f"money-flows:funded-charge:{instance_id}:{invoice_id}"
    credit_draw_id = None
    # goodwill alone may have paid it; otherwise money takes the rest
    if goodwill_effect_id is None or rest.is_positive:
        credit_draw_id = run_billing(
            ctx.db,
            ctx.scope,
            "billing.payment.spread",
            ApplyAvailableCreditCommand(
                billing_account_id=account_id,
                document_id=invoice_id,
                amount=rest,
                occurred_at=issued,
                source_ref=source_ref,
            ),
            key=source_ref,
            at=issued,
        )
    return _write(
        ctx,
        row,
        charge_ref=charge_ref,
        charge=charge,
        state=FundedChargeState.DISCHARGED,
        reason_code=None,
        obligation_id=billed.obligation_id,
        document_id=invoice_id,
        credit_draw_id=credit_draw_id,
        goodwill_effect_id=goodwill_effect_id,
        funding_settlement_id=funding_settlement_id,
    )


def pay_from_order(
    db: Session,
    scope: TenantScope,
    account_id: UUID,
    sale_line: UUID,
    invoice_id: UUID,
    charge_ref: str,
    at: datetime,
) -> None:
    """A customer who pays after use: what the order holds goes on the invoice
    at once, the rest stays open."""
    exposure = get_document_exposure(db, scope=scope, document_id=invoice_id)
    ref = f"draw:{charge_ref}"
    freed = draw(
        db,
        scope,
        account_id,
        sale_line,
        exposure.collectible_receivable,
        onto=f"i{invoice_id.hex}",
    )
    if freed is None:
        return
    run_billing(
        db,
        scope,
        "billing.payment.spread",
        ApplyAvailableCreditCommand(
            billing_account_id=account_id,
            document_id=invoice_id,
            amount=freed,
            occurred_at=at,
            source_ref=ref,
        ),
        key=f"{ref}:spread",
        at=at,
        # whoever got this far has just billed the line
        right="billing.invoice.issue",
    )


def _step_code(error: BaseException) -> str:
    if isinstance(error, BillingError):
        return _check_code(error.code)
    return "idempotency_conflict"


# --------------------------------------------------------------------------
# Public commands
# --------------------------------------------------------------------------
def start_funded_charge(
    db: Session,
    *,
    scope: TenantScope,
    command: StartFundedChargeV1,
    ports: FundedChargePorts,
) -> FundedChargeOutcomeV1:
    """Start one charge at its due time, in the caller's transaction.

    See the module docstring: replay first, no row for an unknown or non-prepaid
    charge (the contract type is read again after the account lock is taken), the
    balance covering the whole charge discharges it at ``due_at``, otherwise it is
    held ``pending``. An owner exception propagates.
    """
    tenant_id = _tenant(scope)
    charge_ref = charge_ref_for(command.key)
    existing = _find(db, tenant_id, charge_ref=charge_ref)
    if existing is not None:
        return _outcome(existing, replayed=True)
    charge = ports.charges.read(db, scope=scope, key=command.key)
    if charge is None:
        raise FundedChargeRefused("charge_not_found")
    # Fast path, no lock and no funds read for a postpaid account; the check
    # under the lock below is the authoritative one.
    if not _is_prepaid(db, scope, charge.billing_account_id, charge.due_at):
        raise FundedChargeRefused("not_prepaid")
    ctx = _Ctx(db, scope, tenant_id, ports, _read_policy(db, scope, ports))
    funded = _fits(ctx, charge, charge.billing_account_id, charge.due_at)  # lock
    winner = _find(db, tenant_id, charge_ref=charge_ref)
    if winner is not None:
        # A duplicate that won the race has committed: its row is the answer.
        return _outcome(winner, replayed=True)
    # The terms are read only now, under the account lock: a terms switch (and
    # its re-check) that committed while this start waited is seen, so a pending
    # row is never inserted behind a re-check that has already run.
    if not _is_prepaid(db, scope, charge.billing_account_id, charge.due_at):
        raise FundedChargeRefused("not_prepaid")
    # under the same lock: what keeps no service on waits behind what does
    if funded and _service_first(
        db,
        scope,
        SimpleNamespace(
            service_ref=charge.service_ref,
            charge_ref=charge_ref,
            billing_account_id=charge.billing_account_id,
        ),
    ):
        funded = False
    was_active = _begin_service(ctx, charge.service_ref)
    if funded:
        try:
            row = _discharge(
                ctx,
                None,
                charge,
                charge_ref=charge_ref,
                issue_at=charge.due_at,
                funding_settlement_id=None,
            )
        except DocumentsRefused as refused:
            if refused.code in waiting.NEVER:
                raise
            row = _write(
                ctx,
                None,
                charge_ref=charge_ref,
                charge=charge,
                state=FundedChargeState.PENDING,
                reason_code=None,
            )
            _keep_paid(ctx, row, charge, charge.due_at)
            waiting.keep(
                ctx.db,
                ctx.tenant_id,
                charge.key,
                charge.billing_account_id,
                refused,
                held=_held_money(ctx, row),
                by_goodwill=_only_goodwill(row),
            )
    else:
        row = _write(
            ctx,
            None,
            charge_ref=charge_ref,
            charge=charge,
            state=FundedChargeState.PENDING,
            reason_code=None,
        )
    _signal(ctx, row, was_active, _observed(row, charge, charge.due_at))
    return _outcome(row, replayed=False)


def _say_short(
    ctx: _Ctx, charge: RatedChargeV1, account_id: UUID, issue_at: datetime
) -> None:
    """Where finance already sees the charge waiting, say what is left to pay."""
    if waiting.reason_of(ctx.db, ctx.tenant_id, charge.key) is None:
        return
    amount = _amount_at(ctx, charge, issue_at)
    if amount is None:
        return
    free = _free(ctx, account_id, charge.sale_line, charge.key)
    left = (
        amount.amount
        - free
        - goodwill_left(ctx.db, ctx.scope, account_id, amount.currency.code)
    )
    if left > 0:
        waiting.short(
            ctx.db,
            ctx.tenant_id,
            charge.key,
            f"Waiting for money: {left} {amount.currency.code} left to pay.",
        )


def _reevaluate_funded(
    ctx: _Ctx,
    row: FundedChargeInstance,
    funded_at: Callable[[RatedChargeV1], datetime],
    settlement: Any | None,
) -> FundedChargeInstance | None:
    """As ``_reevaluate_row``, but a charge whose invoice lacks something stays
    pending with the reason kept, so the payment that brought us here goes on;
    a stopped one is left alone."""
    key = key_for_charge_ref(row.charge_ref)
    if waiting.stopped(ctx.db, ctx.tenant_id, key):
        return None
    try:
        return _reevaluate_row(ctx, row, funded_at, settlement)
    except DocumentsRefused as refused:
        waiting.keep(
            ctx.db,
            ctx.tenant_id,
            key,
            row.billing_account_id,
            refused,
            held=_held_money(ctx, row),
            by_goodwill=_only_goodwill(row),
        )
        if row.paid_from is None and refused.code not in waiting.NEVER:
            _start_unpriced(ctx, row, funded_at)
        return None


def _bare_covered(
    ctx: _Ctx,
    service_ref: str,
    account_id: UUID,
    funded_at: Callable[[RatedChargeV1], datetime],
) -> bool:
    """Whether the account's money, goodwill and what was paid ahead cover what
    is certain of the service's waiting charges, after what money pays before
    them: the price without tax being worked out, for a running period its share
    of the days left. No figure is kept or shown."""
    db, scope, tenant_id = ctx.db, ctx.scope, ctx.tenant_id
    rows = _service_rows(db, tenant_id, service_ref)
    if not rows or any(row.billing_account_id != account_id for row in rows):
        return False
    charges = ctx.ports.charges
    if not isinstance(charges, DatedChargeSource):
        return False  # without the bare price nothing is certain: it stays off
    own = {row.charge_ref for row in rows}
    first = charges.dated(db, scope=scope, key=key_for_charge_ref(rows[0].charge_ref))
    if first is None:
        return False
    at = max(first.due_at, funded_at(first))
    need = Decimal(0)
    currency = first.total.currency.code
    had: dict[UUID, Decimal] = {}  # of each order line's money, already counted
    for key, due, _, _ in waiting_in_order(db, tenant_id, account_id, at):
        charge = charges.dated(db, scope=scope, key=key)
        if charge is None:
            continue
        ref = charge_ref_for(key)
        if ref in own or due is None:
            said = _amount_at(ctx, charge, max(charge.due_at, at), bare=True)
            if said is None:
                if ref in own:
                    return False
                said = charge.total
            aside = _aside(db, scope, account_id, key)
            amount = max(said.amount - aside, Decimal(0))
        else:
            amount = due.amount
        line = charge.sale_line
        of_order = min(amount, own_money(db, scope, account_id, line, had))
        of_order = max(of_order, Decimal(0))
        if line is not None:
            had[line] = had.get(line, Decimal(0)) + of_order
        need += amount - of_order
        own.discard(ref)
        if not own:
            break
    if own:  # one that money doesn't pay: nothing is certain to be covered
        return False
    free = free_money(db, scope=scope, account_id=account_id)
    return need <= free + goodwill_left(db, scope, account_id, currency)


def _start_unpriced(
    ctx: _Ctx,
    row: FundedChargeInstance,
    funded_at: Callable[[RatedChargeV1], datetime],
) -> None:
    """D-1615: a stopped service whose charges can't be priced runs again once
    the account's money covers what is certain. Nothing is held or invoiced:
    the charge takes the money in the ordinary way once it can be priced."""
    from dotmac_money_flows.service_stops import mark_of

    ref = row.service_ref
    if ref is None or not _begin_service(ctx, ref):
        return
    mark = mark_of(ctx.db, ctx.tenant_id, ref)
    if mark is None or not mark.told or not unpriced(ctx.db, ctx.tenant_id, ref):
        return
    try:
        covered = _bare_covered(ctx, ref, row.billing_account_id, funded_at)
    except DBAPIError:
        raise
    except Exception:  # a charge of the account can't be read: it stays off
        _log.exception("the waiting charges behind %s could not be read", ref)
        return
    if not covered:
        return
    # two rises of one, as the table's guard allows: the opening is told
    # between them, so it is above the last stop, and a later stop is above
    # the opening. Services refuses one version said both ways.
    row.version = row.version + 1
    ctx.db.flush()
    version = _service_state(ctx.db, ctx.tenant_id, ref)[1]
    ctx.db.refresh(row)
    for tell in followers(SERVICE_PAID):
        tell(
            ctx,
            service_reference=ref,
            active=False,
            source_reference=f"money_flows:funded_charge:{row.id}",
            observed_at=row.updated_at,
            source_version=version,
            policy_version=ctx.policy_version,
            correlation_id=f"funded-charge:access:{row.id}:{version}",
        )
    row.version = row.version + 1
    ctx.db.flush()


def _reevaluate_row(
    ctx: _Ctx,
    row: FundedChargeInstance,
    funded_at: Callable[[RatedChargeV1], datetime],
    settlement: Any | None,
) -> FundedChargeInstance | None:
    """Re-examine one pending row against new funds; None if it stays pending.

    ``funded_at(charge)`` is the instant the funds reached the account (a
    settlement's ``observed_at``, or the newest credit line for GAP-L1); the
    period starts at ``max(due_at, funded_at(charge))``. ``settlement`` is the
    funding settlement (its id is recorded on the row), or None for GAP-L1.
    """
    key = key_for_charge_ref(row.charge_ref)
    try:
        charge = ctx.ports.charges.read(ctx.db, scope=ctx.scope, key=key)
    except (DBAPIError, DocumentsRefused):
        # A database fault (not an ORM usage error) is not a bad row: redeliver.
        raise
    except Exception as exc:
        raise FundedChargeStepFailed(row.id, _SOURCE_ERROR) from exc
    was_active = _begin_service(ctx, row.service_ref)
    if charge is None:
        _write(
            ctx,
            row,
            charge_ref=row.charge_ref,
            charge=None,
            state=FundedChargeState.WITHDRAWN,
            reason_code="charge_withdrawn",
        )
        _signal(ctx, row, was_active, None)
        return row
    funding_id = None if settlement is None else settlement.settlement_id
    paid = row.paid_from
    issue_at = paid or _dated_with_goodwill(
        ctx, charge, row.billing_account_id, max(charge.due_at, funded_at(charge))
    )
    decided = _gate(
        ctx,
        row,
        charge,
        charge_ref=row.charge_ref,
        issue_at=issue_at,
        funding_settlement_id=funding_id,
    )
    if (
        decided is None
        and paid is None
        and not _fits(ctx, charge, row.billing_account_id, issue_at)
    ):
        _say_short(ctx, charge, row.billing_account_id, issue_at)
        return None
    if decided is not None:
        _signal(ctx, row, was_active, _observed(row, charge, issue_at))
        return row
    if paid is not None and _held_too_little(ctx, row, charge, paid):
        return None
    try:
        _discharge(
            ctx,
            row,
            charge,
            charge_ref=row.charge_ref,
            issue_at=issue_at,
            funding_settlement_id=funding_id,
        )
    except DocumentsRefused as refused:
        if paid is None and refused.code not in waiting.NEVER:
            _keep_paid(ctx, row, charge, issue_at)
        raise
    _signal(ctx, row, was_active, _observed(row, charge, issue_at))
    return row


def _reevaluate(
    ctx: _Ctx, row: FundedChargeInstance, settlement: Any
) -> FundedChargeInstance | None:
    """Re-examine one pending row against a settlement's funds (F1 and F2)."""
    return _reevaluate_funded(
        ctx, row, lambda _charge: settlement.observed_at, settlement
    )


def on_settlement_settled(
    db: Session,
    *,
    scope: TenantScope,
    event: SettledFundsV1,
    ports: FundedChargePorts,
) -> tuple[FundedChargeOutcomeV1, ...]:
    """Re-evaluate the account's pending charges against new funds.

    What keeps a service on first (``_paying_page``), whole charges only,
    skipping any that does not fit. At most
    ``reevaluation_batch_cap`` rows are examined per call; when more remain a
    ``reevaluate.v1`` event resumes after the last one examined, so nothing is
    dropped and skipped rows are not examined again by the chain. Billing
    refuses a settlement that does not belong to the account.
    """
    tenant_id = _tenant(scope)
    policy = _read_policy(db, scope, ports)
    cap = policy.reevaluation_batch_cap
    if cap < 1:
        raise ValueError("reevaluation_batch_cap must be at least 1")
    settlement = get_confirmed_settlement(
        db,
        scope=scope,
        request=GetConfirmedSettlementV1(
            scope, event.billing_account_id, event.settlement_id
        ),
    )
    ctx = _Ctx(db, scope, tenant_id, ports, policy)
    statement = select(FundedChargeInstance).where(
        FundedChargeInstance.tenant_id == tenant_id,
        FundedChargeInstance.billing_account_id == event.billing_account_id,
        FundedChargeInstance.state == FundedChargeState.PENDING.value,
    )
    rows = _paying_page(db, scope, statement, event.after, cap + 1)
    batch = rows[:cap]
    changed: list[FundedChargeOutcomeV1] = []
    for row in batch:
        if _service_first(db, scope, row):
            continue
        try:
            result = _reevaluate(ctx, row, settlement)
        except (BillingError, IdempotencyConflict) as exc:
            raise FundedChargeStepFailed(row.id, _step_code(exc)) from exc
        if result is not None:
            changed.append(_outcome(result, replayed=False))
    if len(rows) > cap:
        last = batch[-1]
        _enqueue_reevaluate(
            db,
            tenant_id,
            event.billing_account_id,
            event.settlement_id,
            FundedChargeCursorV1(last.created_at, last.id),
        )
    return tuple(changed)


def on_account_credit_changed(
    db: Session,
    *,
    scope: TenantScope,
    request: AccountCreditChangedV1,
    ports: FundedChargePorts,
) -> CreditRecheckOutcomeV1:
    """GAP-L1: credit may have reached the account; pay its pending charges.

    Routed by the assembly for every tenant ``billing.receivable.position.v2``
    and for ``money_flows.funded_charge.credit_recheck.v1``. The payload supplies
    only the account; everything else is re-read from Billing, so a mis-routed
    event causes at most an early, harmless re-check.

    1. No pending row: return ``no_pending_charges`` with no lock (safe: a start
       holds the account lock from its funds read to its commit, and every credit
       posting locks the account, so they serialise).
    2. Take the Billing account lock first (as every F2 command does); no
       unrestricted credit returns ``no_balance``.
    3. Lock the pending rows oldest first (``reevaluation_batch_cap`` + 1) and
       run each through the same re-evaluation as a settlement, dated
       ``max(due_at, newest credit line in [due_at, 9999))`` read from Billing's
       account statement (``issue_at = due_at`` when there is none). Whole
       charges only; a misfit is skipped. More rows than the cap enqueue
       ``credit_recheck.v1`` after the last one examined.

    A technical fault (an unreadable statement) raises and writes nothing; the
    caller rolls back and event delivery retries. An owner refusal on a covered
    charge raises ``FundedChargeStepFailed`` as in ``on_settlement_settled``; the
    transport then calls ``record_funded_charge_attention(...,
    continue_credit_recheck=True)``. There is no new source reference: the
    pending to discharged change under the row lock is the exactly-once guard, so
    a replay finds nothing pending.
    """
    tenant_id = _tenant(scope)
    account_id = request.billing_account_id

    def done(
        changed: tuple[FundedChargeOutcomeV1, ...] = (), reason: str | None = None
    ) -> CreditRecheckOutcomeV1:
        return CreditRecheckOutcomeV1(account_id, changed, reason)

    if not _has_pending(db, tenant_id, account_id):
        return done(reason="no_pending_charges")
    policy = _read_policy(db, scope, ports)
    cap = policy.reevaluation_batch_cap
    if cap < 1:
        raise ValueError("reevaluation_batch_cap must be at least 1")
    availability = get_funding_availability(
        db, scope=scope, request=GetFundingAvailabilityV1(scope, account_id)
    )  # account lock
    # money an order holds pays its own charges, so it counts here too
    if not (
        availability.unrestricted.is_positive
        or availability.held.is_positive
        or goodwill_left(db, scope, account_id, availability.unrestricted.currency.code)
    ):
        return done(reason="no_balance")
    ctx = _Ctx(db, scope, tenant_id, ports, policy)
    statement = select(FundedChargeInstance).where(
        FundedChargeInstance.tenant_id == tenant_id,
        FundedChargeInstance.billing_account_id == account_id,
        FundedChargeInstance.state == FundedChargeState.PENDING.value,
    )
    rows = _paying_page(db, scope, statement, request.after, cap + 1)
    if not rows:
        return done(reason="no_pending_charges")

    def funded_at(charge: RatedChargeV1) -> datetime:
        start = charge.due_at
        memo_key = (start, charge.total.currency.code)
        if memo_key not in ctx.credit_dates:
            try:
                ctx.credit_dates[memo_key] = newest_credit_at(
                    db, scope, account_id, charge.total.currency, start
                )
            except BillingError as exc:
                # A statement read is a technical fault, never an owner refusal
                # on a charge: raise, write nothing, let delivery retry.
                raise BalancePassFailed("credit_dating_failed") from exc
        newest = ctx.credit_dates[memo_key]
        return start if newest is None else newest

    batch = rows[:cap]
    changed: list[FundedChargeOutcomeV1] = []
    for row in batch:
        if _service_first(db, scope, row):
            continue
        try:
            result = _reevaluate_funded(ctx, row, funded_at, None)
        except (BillingError, IdempotencyConflict) as exc:
            raise FundedChargeStepFailed(row.id, _step_code(exc)) from exc
        if result is not None:
            changed.append(_outcome(result, replayed=False))
    if len(rows) > cap:
        last = batch[-1]
        _enqueue_credit_recheck(
            db, tenant_id, account_id, FundedChargeCursorV1(last.created_at, last.id)
        )
    if changed:
        return done(tuple(changed))
    return done(reason="nothing_fits")


def _recheck_terms(
    ctx: _Ctx, row: FundedChargeInstance, at: datetime
) -> FundedChargeInstance | None:
    """Re-check one pending row against the terms at ``max(due_at, at)``.

    Never pays or issues: a row the gate does not decide is left unchanged
    (None), for the next settlement or retry. A paid row is left alone: it was
    judged on the day it was paid.
    """
    if row.paid_from is not None:
        return None
    key = key_for_charge_ref(row.charge_ref)
    try:
        charge = ctx.ports.charges.read(ctx.db, scope=ctx.scope, key=key)
    except DocumentsRefused:
        return None  # it waits for its invoice; nothing to decide here
    except DBAPIError:
        # A database fault (not an ORM usage error) is not a bad row: redeliver.
        raise
    except Exception as exc:
        raise FundedChargeStepFailed(row.id, _SOURCE_ERROR) from exc
    was_active = _begin_service(ctx, row.service_ref)
    if charge is None:
        _write(
            ctx,
            row,
            charge_ref=row.charge_ref,
            charge=None,
            state=FundedChargeState.WITHDRAWN,
            reason_code="charge_withdrawn",
        )
        _signal(ctx, row, was_active, None)
        return row
    issue_at = max(charge.due_at, at)
    decided = _gate(
        ctx,
        row,
        charge,
        charge_ref=row.charge_ref,
        issue_at=issue_at,
        funding_settlement_id=None,
    )
    if decided is None:
        return None
    _signal(ctx, row, was_active, issue_at)
    return row


def reevaluate_account_terms(
    db: Session,
    *,
    scope: TenantScope,
    request: AccountTermsChangedV1,
    ports: FundedChargePorts,
) -> tuple[FundedChargeOutcomeV1, ...]:
    """Re-check an account's pending charges after its contract terms changed.

    Each pending row is checked at ``max(due_at, request.at)`` through the same
    gate as settlement re-evaluation: a row whose account is no longer prepaid is
    withdrawn (``contract_type_changed``) and the service resumes; a row whose
    charge the source no longer holds is withdrawn (``charge_withdrawn``); a
    mismatch goes to attention; a prorated row whose enclosing period is over at
    that instant is withdrawn (``period_elapsed``). Nothing is ever paid or
    issued here, and
    ``attention_required`` rows are not touched. Idempotent: a repeat finds no
    pending row to change and returns ``()``. The caller must not call before
    ``request.at`` has passed (flows reads no clock). Locks as
    ``on_settlement_settled``; at most ``reevaluation_batch_cap`` rows are
    examined and a ``terms_recheck.v1`` event resumes after the last.
    """
    tenant_id = _tenant(scope)
    at = request.at
    if at.tzinfo is None or at.utcoffset() is None:
        raise FundedChargeRefused("at_not_timezone_aware")
    policy = _read_policy(db, scope, ports)
    cap = policy.reevaluation_batch_cap
    if cap < 1:
        raise ValueError("reevaluation_batch_cap must be at least 1")
    account_id = request.billing_account_id
    get_funding_availability(
        db,
        scope=scope,
        request=GetFundingAvailabilityV1(scope, account_id),
    )  # account lock
    ctx = _Ctx(db, scope, tenant_id, ports, policy)
    statement = select(FundedChargeInstance).where(
        FundedChargeInstance.tenant_id == tenant_id,
        FundedChargeInstance.billing_account_id == account_id,
        FundedChargeInstance.state == FundedChargeState.PENDING.value,
    )
    if request.after is not None:
        statement = statement.where(_after(request.after))
    rows = list(
        db.execute(
            statement.order_by(FundedChargeInstance.created_at, FundedChargeInstance.id)
            .limit(cap + 1)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalars()
    )
    batch = rows[:cap]
    changed: list[FundedChargeOutcomeV1] = []
    for row in batch:
        try:
            result = _recheck_terms(ctx, row, at)
        except (BillingError, IdempotencyConflict) as exc:
            raise FundedChargeStepFailed(row.id, _step_code(exc)) from exc
        if result is not None:
            changed.append(_outcome(result, replayed=False))
    if len(rows) > cap:
        last = batch[-1]
        _enqueue_terms_recheck(
            db,
            tenant_id,
            account_id,
            at,
            FundedChargeCursorV1(last.created_at, last.id),
        )
    return tuple(changed)


def record_funded_charge_attention(
    db: Session,
    *,
    scope: TenantScope,
    code: str,
    ports: FundedChargePorts,
    instance_id: UUID | None = None,
    key: RatedChargeKeyV1 | None = None,
    funding_settlement_id: UUID | None = None,
    actor_ref: str | None = None,
    continue_credit_recheck: bool = False,
) -> FundedChargeOutcomeV1:
    """Persist the attention row for an owner refusal, in a NEW transaction.

    Call it after the failed transaction rolled back, naming the instance or the
    charge key. It takes the account lock first, never touches a discharged or
    withdrawn row, and records an unchanged reason as a replay. When a funding
    settlement is named and the account still has pending rows, the continuation
    event is enqueued so they are not stranded behind the failed one. A step
    failure of ``on_account_credit_changed`` passes ``continue_credit_recheck=True``
    instead: the same, with ``credit_recheck.v1`` (there is no settlement to name).
    """
    tenant_id = _tenant(scope)
    code = _check_code(code)
    if (instance_id is None) == (key is None):
        raise ValueError("name exactly one of instance_id or key")
    charge: RatedChargeV1 | None = None
    if instance_id is not None:
        found = _find_id(db, tenant_id, instance_id)
        if found is None:
            raise FundedChargeRefused("instance_not_found")
        account_id = found.billing_account_id
        charge_ref = found.charge_ref
    else:
        if key is None:
            raise ValueError("name exactly one of instance_id or key")
        charge_ref = charge_ref_for(key)
        found = _find(db, tenant_id, charge_ref=charge_ref)
        if found is None:
            charge = ports.charges.read(db, scope=scope, key=key)
            if charge is None:
                raise FundedChargeRefused("charge_not_found")
            account_id = charge.billing_account_id
        else:
            account_id = found.billing_account_id
    availability = GetFundingAvailabilityV1(scope, account_id)
    get_funding_availability(db, scope=scope, request=availability)  # account lock
    row = _find(db, tenant_id, charge_ref=charge_ref, lock=True)
    ctx = _Ctx(
        db,
        scope,
        tenant_id,
        ports,
        _read_policy(db, scope, ports),
        actor_ref,
    )
    if row is not None:
        state = FundedChargeState(row.state)
        if state not in (
            FundedChargeState.PENDING,
            FundedChargeState.ATTENTION_REQUIRED,
        ) or (
            state is FundedChargeState.ATTENTION_REQUIRED
            and row.reason_code == code
            and funding_settlement_id in (None, row.funding_settlement_id)
        ):
            return _outcome(row, replayed=True)
    if row is not None:
        service_ref = row.service_ref
    else:
        service_ref = None if charge is None else charge.service_ref
    was_active = _begin_service(ctx, service_ref)
    row = _write(
        ctx,
        row,
        charge_ref=charge_ref,
        charge=charge,
        state=FundedChargeState.ATTENTION_REQUIRED,
        reason_code=code,
        funding_settlement_id=funding_settlement_id,
    )
    _signal(ctx, row, was_active, None if charge is None else charge.due_at)
    if funding_settlement_id is not None and _has_pending(db, tenant_id, account_id):
        _enqueue_reevaluate(db, tenant_id, account_id, funding_settlement_id, None)
    if continue_credit_recheck and _has_pending(db, tenant_id, account_id):
        _enqueue_credit_recheck(db, tenant_id, account_id, None)
    return _outcome(row, replayed=False)


#: A person said it is not asked any more. Never a write-off: nothing was owed.
STOPPED_BY_STAFF = "stopped_by_staff"


def stop_funded_charge(
    db: Session,
    *,
    scope: TenantScope,
    key: RatedChargeKeyV1,
    actor_ref: str,
    ports: FundedChargePorts,
) -> None:
    """Withdraw one pending charge on a person's word, under the account lock.
    Nothing is posted. One that is no longer pending is left as it is."""
    tenant_id = _tenant(scope)
    charge_ref = charge_ref_for(key)
    found = _find(db, tenant_id, charge_ref=charge_ref)
    if found is None:
        return
    get_funding_availability(
        db,
        scope=scope,
        request=GetFundingAvailabilityV1(scope, found.billing_account_id),
    )  # account lock
    row = _find(db, tenant_id, charge_ref=charge_ref, lock=True)
    if row is None or FundedChargeState(row.state) is not FundedChargeState.PENDING:
        return
    ctx = _Ctx(
        db,
        scope,
        tenant_id,
        ports,
        _read_policy(db, scope, ports),
        actor_ref,
    )
    was_active = _begin_service(ctx, row.service_ref)
    _write(
        ctx,
        row,
        charge_ref=charge_ref,
        charge=None,
        state=FundedChargeState.WITHDRAWN,
        reason_code=STOPPED_BY_STAFF,
    )
    _signal(ctx, row, was_active, None)


def recheck_waiting(db: Session, tenant_id: UUID, billing_account_id: UUID) -> None:
    """Try the account's waiting charges again with the money it has now: for
    when a charge got smaller. Runs after the caller's save."""
    if _has_pending(db, tenant_id, billing_account_id):
        _enqueue_credit_recheck(db, tenant_id, billing_account_id, None)


def retry_funded_charge(
    db: Session,
    *,
    scope: TenantScope,
    instance_id: UUID,
    expected_version: int,
    actor_ref: str,
    ports: FundedChargePorts,
) -> FundedChargeOutcomeV1:
    """Retry an ``attention_required`` instance. No other state may be retried.

    Takes the account lock, then the row ``FOR UPDATE``, and checks
    ``expected_version`` before the charge source, the terms or any owner write
    is touched. The period starts at ``max(due_at, funding settlement
    observed_at)`` when a funding settlement is recorded, else at ``max(due_at,
    newest credit line since due_at)`` (``due_at`` when there is none). A funded
    charge is discharged; otherwise it returns to ``pending``.
    """
    tenant_id = _tenant(scope)
    if not actor_ref or not actor_ref.strip():
        raise FundedChargeRefused("actor_required")
    found = _find_id(db, tenant_id, instance_id)
    if found is None:
        raise FundedChargeRefused("instance_not_found")
    get_funding_availability(
        db,
        scope=scope,
        request=GetFundingAvailabilityV1(scope, found.billing_account_id),
    )  # account lock
    row = _find_id(db, tenant_id, instance_id, lock=True)
    if row is None:
        raise FundedChargeRefused("instance_not_found")
    if row.version != expected_version:
        raise FundedChargeRefused("stale_version")
    if FundedChargeState(row.state) is not FundedChargeState.ATTENTION_REQUIRED:
        raise FundedChargeRefused("retry_not_allowed")
    ctx = _Ctx(
        db,
        scope,
        tenant_id,
        ports,
        _read_policy(db, scope, ports),
        actor_ref,
    )
    try:
        charge = ports.charges.read(
            db, scope=scope, key=key_for_charge_ref(row.charge_ref)
        )
    except (DBAPIError, DocumentsRefused):
        # A database fault (not an ORM usage error) is not a bad row: redeliver.
        raise
    except Exception as exc:
        raise FundedChargeStepFailed(row.id, _SOURCE_ERROR) from exc
    was_active = _begin_service(ctx, row.service_ref)
    if charge is None:
        _write(
            ctx,
            row,
            charge_ref=row.charge_ref,
            charge=None,
            state=FundedChargeState.WITHDRAWN,
            reason_code="charge_withdrawn",
        )
        _signal(ctx, row, was_active, None)
        return _outcome(row, replayed=False)
    paid = row.paid_from
    issue_at = paid or charge.due_at
    if paid is not None:
        pass  # paid for already: the day stands and the money is held
    elif row.funding_settlement_id is not None:
        settlement = get_confirmed_settlement(
            db,
            scope=scope,
            request=GetConfirmedSettlementV1(
                scope, row.billing_account_id, row.funding_settlement_id
            ),
        )
        issue_at = max(charge.due_at, settlement.observed_at)
    else:
        # No funding settlement (a credit re-check, or a start): date it at the
        # newest credit since the due time, so days the customer was cut off are
        # never billed (GAP-L1 Q1).
        newest = newest_credit_at(
            db, scope, row.billing_account_id, charge.total.currency, charge.due_at
        )
        if newest is not None:
            issue_at = max(charge.due_at, newest)
    if paid is None:
        issue_at = _dated_with_goodwill(ctx, charge, row.billing_account_id, issue_at)
    decided = _gate(
        ctx,
        row,
        charge,
        charge_ref=row.charge_ref,
        issue_at=issue_at,
        funding_settlement_id=None,
    )
    if decided is not None:
        pass
    elif paid is not None or _fits(ctx, charge, row.billing_account_id, issue_at):
        _discharge(
            ctx,
            row,
            charge,
            charge_ref=row.charge_ref,
            issue_at=issue_at,
            funding_settlement_id=None,
        )
    else:
        _write(
            ctx,
            row,
            charge_ref=row.charge_ref,
            charge=charge,
            state=FundedChargeState.PENDING,
            reason_code=None,
        )
    _signal(ctx, row, was_active, _observed(row, charge, issue_at))
    return _outcome(row, replayed=False)


def get_funded_charge_instance(
    db: Session,
    *,
    scope: TenantScope,
    instance_id: UUID | None = None,
    key: RatedChargeKeyV1 | None = None,
) -> FundedChargeInstanceV1 | None:
    """Read one instance by id or by charge key (exactly one)."""
    tenant_id = _tenant(scope)
    if (instance_id is None) == (key is None):
        raise ValueError("name exactly one of instance_id or key")
    statement = select(FundedChargeInstance).where(
        FundedChargeInstance.tenant_id == tenant_id
    )
    if instance_id is not None:
        statement = statement.where(FundedChargeInstance.id == instance_id)
    else:
        if key is None:
            raise ValueError("name exactly one of instance_id or key")
        statement = statement.where(
            FundedChargeInstance.charge_ref == charge_ref_for(key)
        )
    row = db.execute(statement).scalar_one_or_none()
    return None if row is None else _view(row)


def _page(
    db: Session,
    statement: Any,
    after: FundedChargeCursorV1 | None,
    limit: int,
) -> tuple[FundedChargeInstanceV1, ...]:
    if after is not None:
        statement = statement.where(_after(after))
    rows = db.execute(
        statement.order_by(
            FundedChargeInstance.created_at, FundedChargeInstance.id
        ).limit(max(1, min(limit, 500)))
    ).scalars()
    return tuple(_view(row) for row in rows)


def list_pending_funded_charges(
    db: Session,
    *,
    scope: TenantScope,
    billing_account_id: UUID,
    after: FundedChargeCursorV1 | None = None,
    limit: int = _PAGE_LIMIT,
) -> tuple[FundedChargeInstanceV1, ...]:
    """An account's charges due and awaiting payment, oldest first (keyset)."""
    statement = select(FundedChargeInstance).where(
        FundedChargeInstance.tenant_id == _tenant(scope),
        FundedChargeInstance.billing_account_id == billing_account_id,
        FundedChargeInstance.state == FundedChargeState.PENDING.value,
    )
    return _page(db, statement, after, limit)


def list_funded_charge_attention(
    db: Session,
    *,
    scope: TenantScope,
    after: FundedChargeCursorV1 | None = None,
    limit: int = _PAGE_LIMIT,
) -> tuple[FundedChargeInstanceV1, ...]:
    """Instances needing a person (attention required), oldest first (keyset)."""
    statement = select(FundedChargeInstance).where(
        FundedChargeInstance.tenant_id == _tenant(scope),
        FundedChargeInstance.state == FundedChargeState.ATTENTION_REQUIRED.value,
    )
    return _page(db, statement, after, limit)


# billing tells this module in the same save when the bank took money back
if hold_let_go not in ON_LET_GO:  # others listen on it too
    ON_LET_GO.append(hold_let_go)


__all__ = [
    "REPLAY_CONSTRAINTS",
    "charge_ref_for",
    "get_funded_charge_instance",
    "instance_id_for",
    "is_funded_charge_replay_conflict",
    "key_for_charge_ref",
    "list_funded_charge_attention",
    "list_pending_funded_charges",
    "on_account_credit_changed",
    "on_settlement_settled",
    "record_funded_charge_attention",
    "reevaluate_account_terms",
    "retry_funded_charge",
    "start_funded_charge",
]
