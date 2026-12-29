"""Every change to banking's money, as commands on the one money road.

Each writer of money seen elsewhere, matches and reconciliations locks the bank
account first, so none of them works on figures another is changing.

A line's one date is its ``transaction_date``, an observation's ``effective_on``
and a transfer's ``on``, which is also the date of its booking.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from types import SimpleNamespace
from typing import Any, Final
from uuid import NAMESPACE_OID, UUID, uuid4, uuid5

from dotmac_kernel.audit_record import running_job, signed_in_person
from dotmac_kernel.booking import Booking, Entry, Line
from dotmac_kernel.commands import (
    DONE,
    Answer,
    Command,
    Effect,
    Key,
    Locked,
    Move,
    run_command,
    run_together,
)
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from dotmac_kernel.fingerprints import fingerprint_of
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Tenant
from dotmac_kernel.money import Money
from dotmac_kernel.outbox_event_types import (
    OutboxEventTypesNotInstalledError,
    active_outbox_event_types,
)
from dotmac_kernel.rates import document_rate
from dotmac_kernel.record_actions import (
    Act,
    Later,
    LaterFirst,
    Step,
    actions_of,
    carried_by,
    carry_out,
)
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_models import SettingValueType
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    register_specs,
    resolve,
    resolve_strict,
)
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, object_session

from dotmac_banking import ledger_accounts, names
from dotmac_banking.contracts import (
    BankStatementInput,
    CashObservationInput,
    MatchInput,
    TransferInput,
)
from dotmac_banking.manifest import module
from dotmac_banking.models import (
    BankAccount,
    BankInstitution,
    BankStatement,
    BankStatementLine,
    BankTransfer,
    BookingRule,
    CashAccountObservation,
    MatchAllocation,
    MatchDecision,
    MatchPolicy,
    Reconciliation,
)
from dotmac_banking.paid_into import BOOKED_FROM_LINE, lock_bank, not_matched
from dotmac_banking.paid_out import BATCH, task_waiting
from dotmac_banking.told import OUT_TASK, TAKEN_BACK_TASK

SECOND_PERSON: SettingSpec[bool] = SettingSpec(
    domain=SettingDomain("banking"),
    key="reconciliation_second_person",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Somebody else must approve a bank reconciliation",
    description="When on, whoever prepared a reconciliation cannot approve it.",
)
register_specs([SECOND_PERSON])

_TRANSFER = "banking.transfer:"
_RULE = BOOKED_FROM_LINE
_STANDING = "standing"


def _person(actor_id: str) -> UUID:
    """The signed-in person; a job has a name and no id, so a lasting one."""
    try:
        return UUID(actor_id)
    except ValueError:
        return uuid5(NAMESPACE_OID, actor_id)


def _clean(value: str, label: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise BadRequestError(f"Say the {label}.")
    return cleaned


def _optional(value: str | None) -> str | None:
    return value.strip() if value and value.strip() else None


def _exact(value: Money, holder: Any) -> Decimal:
    """The amount of money in the holder's (account's, statement's) currency."""
    currency = value.currency
    if (currency.code, currency.minor_units) != (
        holder.currency_code,
        holder.minor_units,
    ):
        raise BadRequestError("The currency is not the account's.")
    return value.amount


def _one(locked: Locked, model: Any, record_id: UUID) -> Any:
    found = next((r for r in locked.all(model) if r.id == record_id), None)
    if found is None:
        raise NotFoundError("The record is not there.")
    return found


def _require(db: Session, model: Any, tenant_id: UUID, record_id: UUID) -> Any:
    found = db.execute(
        select(model).where(model.tenant_id == tenant_id, model.id == record_id)
    ).scalar_one_or_none()
    if found is None:
        raise NotFoundError("The record is not there.")
    return found


def _ids(db: Session, model: Any, tenant_id: UUID, *where: Any) -> list[UUID]:
    return list(
        db.scalars(select(model.id).where(model.tenant_id == tenant_id, *where))
    )


def _account_of(db: Session, tenant_id: UUID, account_id: UUID) -> UUID:
    return _require(db, BankAccount, tenant_id, account_id).id


def _matching(
    db: Session, tenant_id: UUID, observation_ids: Iterable[UUID]
) -> dict[type, list[UUID]]:
    """The allocations of these observations and their matches, to be locked."""
    allocations = db.execute(
        select(MatchAllocation.id, MatchAllocation.decision_id).where(
            MatchAllocation.tenant_id == tenant_id,
            MatchAllocation.observation_id.in_(list(observation_ids)),
        )
    ).all()
    return {
        MatchAllocation: [row.id for row in allocations],
        MatchDecision: [row.decision_id for row in allocations],
    }


def _live(locked: Locked, observation_ids: set[UUID]) -> list[Any]:
    """The standing matches that use one of these observations."""
    using = {
        a.decision_id
        for a in locked.all(MatchAllocation)
        if a.observation_id in observation_ids
    }
    return [
        d for d in locked.all(MatchDecision) if d.id in using and d.status == "accepted"
    ]


def _later(match_ids: Iterable[UUID]) -> tuple[Later, ...]:
    return tuple(
        Later("the bank match of a statement line", "bank_match", found)
        for found in match_ids
    )


# ── Statements ───────────────────────────────────────────────────────────────


def _totals(value: BankStatementInput) -> tuple[Decimal, Decimal]:
    credits = [x.amount.amount for x in value.lines if x.direction.value == "credit"]
    debits = [x.amount.amount for x in value.lines if x.direction.value == "debit"]
    return sum(credits, Decimal(0)), sum(debits, Decimal(0))


#: What a line received from the bank's feed begins its id with.
FEED_LINE = "feed:"
_A_DAY = timedelta(days=1)


def _find_import(
    db: Session, tenant_id: UUID, value: BankStatementInput
) -> Mapping[type, Iterable[UUID]]:
    account_id = _account_of(db, tenant_id, value.account_id)
    held = db.scalars(
        select(BankStatementLine.id)
        .join(BankStatement, BankStatement.id == BankStatementLine.statement_id)
        .where(
            BankStatementLine.tenant_id == tenant_id,
            BankStatement.account_id == account_id,
            BankStatementLine.transaction_date >= value.period_start - _A_DAY,
            BankStatementLine.transaction_date <= value.period_end + _A_DAY,
        )
    )
    return {BankAccount: [account_id], BankStatementLine: list(held)}


def _double(
    locked: Locked, value: BankStatementInput, item: Any, amount: Decimal
) -> str:
    """A line with the date, way and amount of one already held, and its id at
    the bank or its words, is perhaps the same money twice."""
    for held in locked.all(BankStatementLine):
        if held.direction != item.direction.value or held.amount != amount:
            continue
        apart = abs((held.transaction_date - item.transaction_date).days)
        if apart == 0 and (
            held.external_ref == item.external_ref.strip()
            or held.description == item.description.strip()
        ):
            return "doubtful"
        # One came from the bank's feed, one from a file: their words differ.
        one_fed = held.external_ref.startswith(FEED_LINE) != (
            item.external_ref.startswith(FEED_LINE)
        )
        if apart <= 1 and one_fed:
            return "doubtful"
    return ""


def _import(locked: Locked, value: BankStatementInput, now: datetime) -> Sequence[Any]:
    account = _one(locked, BankAccount, value.account_id)
    if account.status != "active":
        raise ConflictError("This bank account is not in use.", code="blocked")
    if value.period_end < value.period_start:
        raise BadRequestError("The statement ends before it begins.")
    credits, debits = _totals(value)
    opening, closing = (
        None if x is None else _exact(x, account)
        for x in (value.opening_balance, value.closing_balance)
    )
    if opening is not None and closing is not None:
        calculated = (opening + credits - debits).quantize(
            Decimal(1).scaleb(-account.minor_units), rounding=ROUND_HALF_UP
        )
        if calculated != closing:
            raise BadRequestError(
                "The lines do not add up to the closing balance: they differ by "
                f"{calculated - closing}."
            )
    statement = BankStatement(
        id=uuid4(),
        tenant_id=locked.tenant_id,
        account_id=account.id,
        statement_ref=_clean(value.statement_ref, "statement number"),
        period_start=value.period_start,
        period_end=value.period_end,
        opening_balance=opening,
        closing_balance=closing,
        total_credits=credits,
        total_debits=debits,
        currency_code=account.currency_code,
        minor_units=account.minor_units,
        status="imported",
        total_lines=len(value.lines),
        matched_lines=0,
        source_ref=_clean(value.source_ref, "source"),
        source_version=_clean(value.source_version, "source version"),
        evidence_ref=_clean(value.evidence_ref, "evidence"),
        imported_by_id=_person(locked.actor_id),
        imported_at=now,
    )
    numbers: set[int] = set()
    lines = []
    for item in value.lines:
        if item.line_number <= 0 or item.line_number in numbers:
            raise BadRequestError("Line numbers are above zero and each stands once.")
        numbers.add(item.line_number)
        if not value.period_start <= item.transaction_date <= value.period_end:
            raise BadRequestError("A line is dated outside the statement.")
        amount = _exact(item.amount, account)
        if amount <= 0:
            raise BadRequestError("A line's amount is above zero.")
        lines.append(
            BankStatementLine(
                tenant_id=locked.tenant_id,
                statement_id=statement.id,
                line_number=item.line_number,
                transaction_date=item.transaction_date,
                value_date=item.value_date,
                direction=item.direction.value,
                amount=amount,
                external_ref=_clean(item.external_ref, "id at the bank"),
                description=_clean(item.description, "description"),
                reference=_optional(item.reference),
                counterparty=_optional(item.counterparty),
                bank_transaction_code=_optional(item.bank_transaction_code),
                is_matched=False,
                check_state=_double(locked, value, item, amount),
            )
        )
    return (statement, *lines)


IMPORT_STATEMENT = Command(
    name=names.IMPORT_STATEMENT,
    module=module,
    permission="banking.statement.import",
    action=names.IMPORT_STATEMENT,
    record=BankStatement,
    find=_find_import,
    rule=_import,
    writes=(BankStatement, BankStatementLine),
    stamp=lambda row: (str(row.imported_by_id), row.imported_at),
    effect=Effect(
        constraint="uq_bank_statements_ref",
        identity=lambda v: {
            "account_id": v.account_id,
            "statement_ref": v.statement_ref.strip(),
        },
        content=lambda v: {
            "period_start": v.period_start,
            "period_end": v.period_end,
            "total_lines": len(v.lines),
            "total_credits": _totals(v)[0],
            "total_debits": _totals(v)[1],
        },
        live=("imported", "reconciled", "closed"),
    ),
)


# ── Money seen elsewhere ─────────────────────────────────────────────────────


def _find_observed(
    db: Session, tenant_id: UUID, value: CashObservationInput
) -> Mapping[type, Iterable[UUID]]:
    return {BankAccount: [_account_of(db, tenant_id, value.account_id)]}


def _observe(
    locked: Locked, value: CashObservationInput, now: datetime
) -> Sequence[Any]:
    account = _one(locked, BankAccount, value.account_id)
    amount = _exact(value.amount, account)
    if amount <= 0:
        raise BadRequestError("The amount is above zero.")
    return (
        CashAccountObservation(
            id=uuid4(),
            tenant_id=locked.tenant_id,
            account_id=account.id,
            effective_on=value.effective_on,
            direction=value.direction.value,
            amount=amount,
            currency_code=account.currency_code,
            minor_units=account.minor_units,
            source_ref=_clean(value.source_ref, "source"),
            source_version=_clean(value.source_version, "source version"),
            evidence_ref=_clean(value.evidence_ref, "evidence"),
            description=_clean(value.description, "description"),
            reference=_optional(value.reference),
            counterparty_ref=_optional(value.counterparty_ref),
            observed_at=now,
            status=_STANDING,
        ),
    )


RECORD_OBSERVATION = Command(
    name=names.RECORD_OBSERVATION,
    module=module,
    permission="banking.statement.match",
    action=names.RECORD_OBSERVATION,
    record=CashAccountObservation,
    find=_find_observed,
    rule=_observe,
    writes=(CashAccountObservation,),
    stamp=lambda row: (None, row.observed_at),
    effect=Effect(
        constraint="uq_cash_observations_source",
        identity=lambda v: {
            "source_ref": v.source_ref.strip(),
            "source_version": v.source_version.strip(),
        },
        content=lambda v: {
            "account_id": v.account_id,
            "effective_on": v.effective_on,
            "direction": v.direction.value,
            "amount": v.amount.amount,
        },
        live=(_STANDING, "withdrawn"),
    ),
)


def _find_withdrawn(
    db: Session, tenant_id: UUID, value: Act
) -> Mapping[type, Iterable[UUID]]:
    row = _require(db, CashAccountObservation, tenant_id, value.record_id)
    return {
        BankAccount: [row.account_id],
        CashAccountObservation: [row.id],
        **_matching(db, tenant_id, [row.id]),
        **_history(db, tenant_id, row.account_id),
    }


def _still_matched(locked: Locked, value: Act) -> ConflictError | None:
    found = _later(match.id for match in _live(locked, {value.record_id}))
    if found:
        return LaterFirst(found)
    row = _one(locked, CashAccountObservation, value.record_id)
    if _counted(locked, row.account_id, row.effective_on, row.observed_at):
        return ConflictError(
            "An approved reconciliation counted it. Correct that one first.",
            code="blocked",
        )
    return None


def _withdraw(locked: Locked, value: Act, now: datetime) -> Sequence[Any]:
    _one(locked, CashAccountObservation, value.record_id).status = "withdrawn"
    return ()


#: For a payment that never came in or was booked twice: its match goes first.
#: One that came in and went back (a bounced cheque) keeps its first match; its
#: owner records the money going back, which is matched with the second line.
WITHDRAW_OBSERVATION = Command(
    name=names.WITHDRAW_OBSERVATION,
    module=module,
    permission="banking.statement.match",
    action=names.WITHDRAW_OBSERVATION,
    record=CashAccountObservation,
    find=_find_withdrawn,
    rule=_withdraw,
    writes=(CashAccountObservation,),
    stamp=lambda row: (None, None),
    move=Move(
        record_id=lambda v: v.record_id,
        end="withdrawn",
        from_states=(_STANDING,),
    ),
    blocked=_still_matched,
    needs_reason=True,
)


def standing_observation(db: Session, tenant_id: UUID, source_ref: str) -> UUID | None:
    """The entry a source made that still stands."""
    return db.scalar(
        select(CashAccountObservation.id)
        .where(
            CashAccountObservation.tenant_id == tenant_id,
            CashAccountObservation.source_ref == source_ref,
            CashAccountObservation.status == _STANDING,
        )
        .limit(1)
    )


def matches_of_source(
    db: Session, tenant_id: UUID, source_ref: str
) -> tuple[Later, ...]:
    """For the reversal of a payment that never came in or was booked twice:
    what must be unmatched first. A payment that went back asks nothing here."""
    return _later(
        db.scalars(
            select(MatchDecision.id)
            .join(MatchAllocation, MatchAllocation.decision_id == MatchDecision.id)
            .join(
                CashAccountObservation,
                CashAccountObservation.id == MatchAllocation.observation_id,
            )
            .where(
                MatchDecision.tenant_id == tenant_id,
                MatchDecision.status == "accepted",
                CashAccountObservation.source_ref == source_ref,
            )
            .distinct()
        )
    )


def line_taken_otherwise(
    db: Session,
    tenant_id: UUID,
    account_id: UUID,
    *,
    day: date,
    amount: Decimal,
    source_ref: str,
) -> bool:
    """Of the credit lines of ``amount`` within five days of ``day``: is one
    matched with something else, and none with ``source_ref``'s own entry? A
    line matched only with the same kind of record is that record's own."""
    lines = db.scalars(
        select(BankStatementLine.id)
        .join(BankStatement, BankStatement.id == BankStatementLine.statement_id)
        .where(
            BankStatement.tenant_id == tenant_id,
            BankStatement.account_id == account_id,
            BankStatementLine.direction == "credit",
            BankStatementLine.amount == amount,
            BankStatementLine.transaction_date.between(
                day - timedelta(days=5), day + timedelta(days=5)
            ),
        )
    ).all()
    kind = source_ref.rpartition(":")[0] + ":"
    taken = False
    for line in lines:
        sources = set(
            db.scalars(
                select(CashAccountObservation.source_ref)
                .join(
                    MatchAllocation,
                    MatchAllocation.observation_id == CashAccountObservation.id,
                )
                .join(MatchDecision, MatchDecision.id == MatchAllocation.decision_id)
                .where(
                    MatchDecision.tenant_id == tenant_id,
                    MatchDecision.statement_line_id == line,
                    MatchDecision.status == "accepted",
                )
            )
        )
        if source_ref in sources:
            return False  # its own line is known
        if any(not str(one or "").startswith(kind) for one in sources):
            taken = True
    return taken


# ── Matching ─────────────────────────────────────────────────────────────────


def _content_ref(value: MatchInput) -> str:
    return fingerprint_of(
        {
            "allocations": sorted(
                [str(found), format(money.amount.normalize(), "f")]
                for found, money in value.allocations
            )
        }
    )


def _line_targets(
    db: Session, tenant_id: UUID, line_id: UUID
) -> dict[type, list[UUID]]:
    line = _require(db, BankStatementLine, tenant_id, line_id)
    statement = _require(db, BankStatement, tenant_id, line.statement_id)
    return {
        BankAccount: [statement.account_id],
        BankStatement: [statement.id],
        BankStatementLine: [line.id],
    }


def _find_match(
    db: Session, tenant_id: UUID, value: MatchInput
) -> Mapping[type, Iterable[UUID]]:
    found = _line_targets(db, tenant_id, value.statement_line_id)
    ids = [observation for observation, _ in value.allocations]
    for observation in ids:
        _require(db, CashAccountObservation, tenant_id, observation)
    if value.policy_id is not None:
        _require(db, MatchPolicy, tenant_id, value.policy_id)
    found[CashAccountObservation] = ids
    found.update(_matching(db, tenant_id, ids))
    return found


def _recount(locked: Locked, statement: Any) -> None:
    """Counted from the locked lines, never added to a figure read earlier."""
    statement.matched_lines = sum(
        1
        for line in locked.all(BankStatementLine)
        if line.statement_id == statement.id and line.is_matched
    )


#: Lines that are neither matched nor booked as they stand.
_NOT_OPEN = ("doubtful", "double")


def _may_change_matches(statement: Any) -> ConflictError | None:
    if statement.status == "closed":
        return ConflictError("This statement is closed.", code="blocked")
    return None


def _counted(
    locked: Locked, account_id: UUID, on: date, since: datetime | None
) -> bool:
    """Whether an approved reconciliation of the account already counted what is
    dated ``on`` and stood at ``since`` (None: whenever it was made). The latest
    approved one covers every earlier day, and is the one locked."""
    return any(
        r.status == "approved"
        and r.account_id == account_id
        and on <= r.as_of
        and (since is None or _aware(since) <= _aware(r.approved_at))
        for r in locked.all(Reconciliation)
    )


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _latest_approved(db: Session, tenant_id: UUID, account_id: UUID) -> Any | None:
    return db.scalar(
        select(Reconciliation)
        .where(
            Reconciliation.tenant_id == tenant_id,
            Reconciliation.account_id == account_id,
            Reconciliation.status == "approved",
        )
        .order_by(Reconciliation.as_of.desc())
        .limit(1)
    )


def _history(db: Session, tenant_id: UUID, account_id: UUID) -> dict[type, list[UUID]]:
    """What was approved last: never the whole history."""
    latest = _latest_approved(db, tenant_id, account_id)
    return {Reconciliation: [] if latest is None else [latest.id]}


def _match_blocked(locked: Locked, value: MatchInput) -> ConflictError | None:
    line = _one(locked, BankStatementLine, value.statement_line_id)
    if line.check_state == "double":
        return ConflictError("The other line counts for this one.", code="blocked")
    if line.check_state == "doubtful":
        return ConflictError(
            "Perhaps the same line twice. Say it is not first.", code="blocked"
        )
    return _may_change_matches(_one(locked, BankStatement, line.statement_id))


def _match(locked: Locked, value: MatchInput, now: datetime) -> Sequence[Any]:
    line = _one(locked, BankStatementLine, value.statement_line_id)
    statement = _one(locked, BankStatement, line.statement_id)
    if line.is_matched:
        raise ConflictError("This line is already matched.", code="blocked")
    if not value.allocations:
        raise BadRequestError("Say what the line is.")
    # a job read its money before this lock: a person may have said no since
    turned = set(line.turned_down or ())
    if running_job() and any(str(one) in turned for one, _ in value.allocations):
        raise ConflictError("A person turned this suggestion down.", code="blocked")
    standing = {d.id for d in locked.all(MatchDecision) if d.status == "accepted"}
    decision = MatchDecision(
        id=uuid4(),
        tenant_id=locked.tenant_id,
        statement_line_id=line.id,
        policy_id=value.policy_id,
        status="accepted",
        content_ref=_content_ref(value),
        decided_by_id=_person(locked.actor_id),
        decided_at=now,
    )
    seen: set[UUID] = set()
    allocations = []
    total = Decimal(0)
    for observation_id, money in value.allocations:
        if observation_id in seen:
            raise BadRequestError("A record stands once in a match.")
        seen.add(observation_id)
        observed = _one(locked, CashAccountObservation, observation_id)
        amount = _exact(money, statement)
        if amount <= 0:
            raise BadRequestError("The amount is above zero.")
        if (
            observed.status != _STANDING
            or observed.account_id != statement.account_id
            or observed.direction != line.direction
        ):
            raise ConflictError(
                "That money is not of this account and direction.", code="blocked"
            )
        used = sum(
            (
                a.amount
                for a in locked.all(MatchAllocation)
                if a.observation_id == observed.id and a.decision_id in standing
            ),
            Decimal(0),
        )
        if used + amount > observed.amount:
            raise ConflictError("More than what is left of that money.", code="blocked")
        total += amount
        allocations.append(
            MatchAllocation(
                tenant_id=locked.tenant_id,
                decision_id=decision.id,
                observation_id=observed.id,
                amount=amount,
            )
        )
    if total != line.amount:
        raise BadRequestError("The parts must add up to the line's amount.")
    line.is_matched = True
    line.matched_at = now
    _recount(locked, statement)
    return (decision, *allocations)


ACCEPT_MATCH = Command(
    name=names.ACCEPT_MATCH,
    module=module,
    permission="banking.statement.match",
    action=names.ACCEPT_MATCH,
    record=MatchDecision,
    find=_find_match,
    rule=_match,
    writes=(MatchDecision, MatchAllocation, BankStatement, BankStatementLine),
    stamp=lambda row: (str(row.decided_by_id), row.decided_at),
    effect=Effect(
        constraint="uq_match_decisions_live_line",
        identity=lambda v: {"statement_line_id": v.statement_line_id},
        content=lambda v: {"content_ref": _content_ref(v)},
        live=("accepted",),
    ),
    blocked=_match_blocked,
)


# A match another module's own record holds: taken back by that module only.
#: Who takes some bank lines for its own, asked of ``(db, tenant, account, line)``.
_CARD_BOOKERS: dict[str, Callable[[Session, UUID, Any, Any], bool]] = {}


def card_lines_booked_by(
    name: str, asks: Callable[[Session, UUID, Any, Any], bool]
) -> None:
    """A line ``asks`` says yes to is not booked here, by hand or by a rule: its
    own module books it. With nobody saying so it is booked like any other."""
    _CARD_BOOKERS[name] = asks


_KEPT: dict[str, str] = {}
_RELEASING: ContextVar[str] = ContextVar("released_match", default="")


def keep_matches(prefix: str, words: str) -> None:
    """Matches whose note's ``source_ref`` starts so are not undone here; the
    person is told ``words``."""
    _KEPT[prefix] = words


@contextmanager
def releasing(source_ref: str) -> Iterator[None]:
    """The holder takes back the match of this note itself."""
    token = _RELEASING.set(source_ref)
    try:
        yield
    finally:
        _RELEASING.reset(token)


def _held_elsewhere(locked: Locked, record: Any) -> str | None:
    for noted in locked.all(CashAccountObservation):
        for prefix, words in _KEPT.items():
            if noted.source_ref.startswith(prefix) and (
                noted.source_ref != _RELEASING.get()
            ):
                return words
    return None


def _undo_also(
    db: Session, tenant_id: UUID, decision_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    decision = _require(db, MatchDecision, tenant_id, decision_id)
    found = _line_targets(db, tenant_id, decision.statement_line_id)
    account_id = found[BankAccount][0]
    for model, ids in _history(db, tenant_id, account_id).items():
        found[model] = [*found.get(model, []), *ids]
    if _KEPT:
        found[CashAccountObservation] = list(
            db.scalars(
                select(MatchAllocation.observation_id).where(
                    MatchAllocation.tenant_id == tenant_id,
                    MatchAllocation.decision_id == decision_id,
                )
            )
        )
    return found


def _undo_blocked(locked: Locked, record: Any) -> str | None:
    if _was_booked(record.content_ref):
        return "It was booked from the line: take the booking back instead."
    return _held_elsewhere(locked, record) or _match_kept(locked, record)


def _match_kept(locked: Locked, record: Any) -> str | None:
    line = _one(locked, BankStatementLine, record.statement_line_id)
    statement = _one(locked, BankStatement, line.statement_id)
    if refusal := _may_change_matches(statement):
        return str(refusal)
    if _counted(locked, statement.account_id, line.transaction_date, record.decided_at):
        return "An approved reconciliation counted it. Correct that one first."
    return None


def _undo(locked: Locked, record: Any, value: Act, now: datetime) -> Sequence[Any]:
    line = _one(locked, BankStatementLine, record.statement_line_id)
    line.is_matched = False
    line.matched_at = None
    _recount(locked, _one(locked, BankStatement, line.statement_id))
    record.reversed_by_id = _person(locked.actor_id)
    record.reversed_at = now
    record.reversal_reason = value.reason.strip()
    return ()


_DECISION_COMMANDS = actions_of(
    MatchDecision,
    module=module,
    steps={
        "undo": Step(
            writes=(BankStatement, BankStatementLine),
            also=_undo_also,
            blocked=_undo_blocked,
            rule=_undo,
        )
    },
)


# ── Transfers between own accounts ───────────────────────────────────────────


def _find_transfer(
    db: Session, tenant_id: UUID, value: TransferInput
) -> Mapping[type, Iterable[UUID]]:
    return {
        BankAccount: [
            _account_of(db, tenant_id, value.from_account_id),
            _account_of(db, tenant_id, value.to_account_id),
        ]
    }


def _ledger_account(account: Any) -> UUID | None:
    try:
        return UUID(account.cash_account_ref or "")
    except ValueError:
        return None


def _transfer_entry(locked: Locked, value: Any, record: Any) -> Entry | None:
    """Debit where it arrived, credit where it left. None while an account has no
    ledger account, or both have the same one: nothing to book."""
    target = _ledger_account(_one(locked, BankAccount, record.to_account_id))
    source = _ledger_account(_one(locked, BankAccount, record.from_account_id))
    if target is None or source is None or target == source:
        return None
    return Entry(
        day=record.on,
        currency=record.currency_code,
        lines=(Line(target, debit=record.amount), Line(source, credit=record.amount)),
        rate=record.rate,
    )


def _record_transfer(
    locked: Locked, value: TransferInput, now: datetime
) -> Sequence[Any]:
    source = _one(locked, BankAccount, value.from_account_id)
    target = _one(locked, BankAccount, value.to_account_id)
    if source.id == target.id:
        raise BadRequestError("A transfer is between two accounts.")
    if source.status != "active" or target.status != "active":
        raise ConflictError("Both accounts must be in use.", code="blocked")
    if source.holds != "our_money":
        raise ConflictError("Money is not moved out of a card account.", code="blocked")
    amount = _exact(value.amount, source)
    _exact(value.amount, target)
    if amount <= 0:
        raise BadRequestError("The amount is above zero.")
    transfer_id = uuid4()
    db = object_session(source)
    assert db is not None
    try:
        rate = document_rate(
            db,
            locked.tenant_id,
            source.currency_code,
            value.on,
            actor_id=locked.actor_id,
            document=("bank_transfer", transfer_id),
            given=value.rate,
            reason=value.rate_reason,
        )
    except ConflictError:
        if value.rate is not None:
            raise
        # money that moved is recorded; it is booked once there is a rate
        rate = None
    transfer = BankTransfer(
        id=transfer_id,
        tenant_id=locked.tenant_id,
        reference=_clean(value.reference, "reference"),
        from_account_id=source.id,
        to_account_id=target.id,
        on=value.on,
        amount=amount,
        currency_code=source.currency_code,
        rate=rate,
        status="recorded",
        recorded_by_id=_person(locked.actor_id),
        recorded_at=now,
    )
    observed = [
        CashAccountObservation(
            id=uuid4(),
            tenant_id=locked.tenant_id,
            account_id=account_id,
            effective_on=transfer.on,
            direction=direction,
            amount=amount,
            currency_code=source.currency_code,
            minor_units=source.minor_units,
            source_ref=f"{_TRANSFER}{transfer.id}",
            source_version=direction,
            evidence_ref=f"{_TRANSFER}{transfer.id}",
            description=f"Transfer {transfer.reference}",
            reference=transfer.reference,
            observed_at=now,
            status=_STANDING,
        )
        for account_id, direction in ((source.id, "debit"), (target.id, "credit"))
    ]
    return (transfer, *observed)


RECORD_TRANSFER = Command(
    name=names.RECORD_TRANSFER,
    module=module,
    permission="banking.transfer.change",
    action=names.RECORD_TRANSFER,
    record=BankTransfer,
    find=_find_transfer,
    rule=_record_transfer,
    writes=(BankTransfer, CashAccountObservation),
    stamp=lambda row: (str(row.recorded_by_id), row.recorded_at),
    effect=Effect(
        constraint="uq_bank_transfers_live_ref",
        identity=lambda v: {"reference": v.reference.strip()},
        content=lambda v: {
            "from_account_id": v.from_account_id,
            "to_account_id": v.to_account_id,
            "on": v.on,
            "amount": v.amount.amount,
            "currency_code": v.amount.currency.code,
        },
        live=("recorded",),
    ),
    booking=Booking(kind="bank_transfer", entry=_transfer_entry, may_wait=True),
)


def _find_booked(
    db: Session, tenant_id: UUID, value: Act
) -> Mapping[type, Iterable[UUID]]:
    row = _require(db, BankTransfer, tenant_id, value.record_id)
    return {
        BankAccount: [row.from_account_id, row.to_account_id],
        BankTransfer: [row.id],
    }


def _cannot_book(locked: Locked, value: Act) -> ConflictError | None:
    record = _one(locked, BankTransfer, value.record_id)
    if _transfer_entry(locked, value, record) is None:
        return ConflictError(
            "Name a ledger account on each of the two accounts first.", code="blocked"
        )
    return None


def _rate_for_booking(locked: Locked, value: Act, now: datetime) -> Sequence[Any]:
    """A transfer recorded without a rate takes the one of its own day, once."""
    record = _one(locked, BankTransfer, value.record_id)
    if record.rate is None:
        db = object_session(record)
        assert db is not None
        record.rate = document_rate(
            db,
            locked.tenant_id,
            record.currency_code,
            record.on,
            actor_id=locked.actor_id,
            document=("bank_transfer", record.id),
        )
    return ()


BOOK_TRANSFER = Command(
    name=names.BOOK_TRANSFER,
    module=module,
    permission="banking.transfer.change",
    action=names.BOOK_TRANSFER,
    record=BankTransfer,
    find=_find_booked,
    rule=_rate_for_booking,
    writes=(BankTransfer,),
    stamp=lambda row: (str(row.recorded_by_id), row.recorded_at),
    move=Move(record_id=lambda v: v.record_id, end=None, from_states=("recorded",)),
    booking=Booking(kind="bank_transfer", entry=_transfer_entry),
    blocked=_cannot_book,
)


def _reverse_also(
    db: Session, tenant_id: UUID, transfer_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    row = _require(db, BankTransfer, tenant_id, transfer_id)
    observed = _ids(
        db,
        CashAccountObservation,
        tenant_id,
        CashAccountObservation.source_ref == f"{_TRANSFER}{transfer_id}",
    )
    found: dict[type, list[UUID]] = {BankStatement: [], Reconciliation: []}
    for account_id in (row.from_account_id, row.to_account_id):
        for model, ids in _history(db, tenant_id, account_id).items():
            found[model] += ids
    return {
        BankAccount: [row.from_account_id, row.to_account_id],
        CashAccountObservation: observed,
        **_matching(db, tenant_id, observed),
        **found,
    }


def _observed_of(locked: Locked, record: Any) -> list[Any]:
    ref = f"{_TRANSFER}{record.id}"
    return [o for o in locked.all(CashAccountObservation) if o.source_ref == ref]


def _transfer_later(locked: Locked, record: Any) -> Sequence[Later]:
    observed = {o.id for o in _observed_of(locked, record)}
    return _later(match.id for match in _live(locked, observed))


def _transfer_counted(locked: Locked, record: Any) -> str | None:
    for observed in _observed_of(locked, record):
        if _counted(
            locked, observed.account_id, observed.effective_on, observed.observed_at
        ):
            return "An approved reconciliation counted it. Correct that one first."
    return None


def _reverse_transfer(
    locked: Locked, record: Any, value: Act, now: datetime
) -> Sequence[Any]:
    for observed in _observed_of(locked, record):
        observed.status = "withdrawn"
    record.reversed_on = value.day
    return ()


actions_of(
    BankTransfer,
    module=module,
    steps={
        "reverse": Step(
            writes=(CashAccountObservation,),
            also=_reverse_also,
            later=_transfer_later,
            blocked=_transfer_counted,
            rule=_reverse_transfer,
        )
    },
)


# ── Reconciliation ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Prepare:
    statement_id: UUID
    #: Said for an account's first one only; after it, the one before says it.
    cash_opening_balance: Money | None


@dataclass(frozen=True)
class Approve:
    record_id: UUID
    #: The setting as it stood when asked.
    second_person: bool


def _carried(previous: Any | None, side: str) -> list[UUID]:
    left = [] if previous is None else previous.left_over or []
    return [UUID(item["id"]) for item in left if item["side"] == side]


def _reconciled_targets(
    db: Session, tenant_id: UUID, statement_id: UUID
) -> dict[type, list[UUID]]:
    """The account, and only what came after its last approval: the new lines and
    money, and what was left over then."""
    statement = _require(db, BankStatement, tenant_id, statement_id)
    account_id, as_of = statement.account_id, statement.period_end
    previous = _latest_approved(db, tenant_id, account_id)
    since = None if previous is None else previous.as_of
    start = statement.period_start if previous is None else previous.chain_start
    after = (
        BankStatementLine.transaction_date >= start
        if since is None
        else BankStatementLine.transaction_date > since
    )
    lines = list(
        db.scalars(
            select(BankStatementLine.id)
            .join(BankStatement, BankStatement.id == BankStatementLine.statement_id)
            .where(
                BankStatementLine.tenant_id == tenant_id,
                BankStatement.account_id == account_id,
                BankStatementLine.transaction_date <= as_of,
                or_(
                    BankStatementLine.statement_id == statement.id,
                    after,
                    BankStatementLine.id.in_(_carried(previous, "bank_only")),
                ),
            )
        )
    )
    decisions = _ids(
        db,
        MatchDecision,
        tenant_id,
        MatchDecision.statement_line_id.in_(lines),
        MatchDecision.status == "accepted",
    )
    allocations = db.execute(
        select(MatchAllocation.id, MatchAllocation.observation_id).where(
            MatchAllocation.tenant_id == tenant_id,
            MatchAllocation.decision_id.in_(decisions),
        )
    ).all()
    window = [CashAccountObservation.effective_on >= start]
    if previous is not None:
        window = [
            CashAccountObservation.effective_on > since,
            # recorded after that approval, dated before it
            and_(
                CashAccountObservation.effective_on >= start,
                CashAccountObservation.observed_at > previous.approved_at,
            ),
            CashAccountObservation.id.in_(_carried(previous, "ours_only")),
            CashAccountObservation.id.in_([item[1] for item in allocations]),
        ]
    observed = _ids(
        db,
        CashAccountObservation,
        tenant_id,
        CashAccountObservation.account_id == account_id,
        CashAccountObservation.status == _STANDING,
        CashAccountObservation.effective_on <= as_of,
        or_(*window),
    )
    return {
        BankAccount: [account_id],
        BankStatement: [statement.id],
        BankStatementLine: lines,
        CashAccountObservation: observed,
        MatchDecision: decisions,
        MatchAllocation: [item[0] for item in allocations],
        **_history(db, tenant_id, account_id),
    }


def _signed(direction: str, amount: Decimal) -> Decimal:
    return amount if direction == "credit" else -amount


def _left(
    side: str, item: Any, on: date, as_of: date, rest: Decimal, what: str
) -> dict:
    return {
        "side": side,
        "id": str(item.id),
        "date": on.isoformat(),
        "days": (as_of - on).days,
        "direction": item.direction,
        "amount": str(rest),
        "what": what,
        "cause": "not recorded by us" if side == "bank_only" else "not yet at the bank",
    }


def _figures(locked: Locked, statement: Any, opening: Decimal | None) -> dict[str, Any]:
    """As of the statement's last day, from the rows as they are now.

    bank closing = our closing + what only the bank has - what only we have.
    """
    if statement.closing_balance is None:
        raise ConflictError("The statement has no closing balance.", code="blocked")
    as_of = statement.period_end
    previous = next(
        (
            r
            for r in locked.all(Reconciliation)
            if r.status == "approved" and r.account_id == statement.account_id
        ),
        None,
    )
    if previous is not None and previous.as_of >= as_of:
        raise ConflictError(
            "A later day is already reconciled. Correct that one first.",
            code="blocked",
        )
    if previous is None:
        opening = statement.opening_balance if opening is None else opening
        if opening is None:
            raise BadRequestError("Say the opening balance of the first one.")
        since, start = None, statement.period_start
    else:
        if opening is not None and opening != previous.cash_closing_balance:
            raise BadRequestError("The opening is the last one's closing.")
        opening = previous.cash_closing_balance
        since, start = previous.as_of, previous.chain_start
    carried_bank = set(_carried(previous, "bank_only"))
    carried_ours = set(_carried(previous, "ours_only"))
    observed = {
        o.id: o
        for o in locked.all(CashAccountObservation)
        if o.account_id == statement.account_id
        and o.status == _STANDING
        and o.effective_on <= as_of
    }
    counted = {
        o.id
        for o in observed.values()
        if o.effective_on >= start
        and (
            since is None
            or o.effective_on > since
            or _aware(o.observed_at) > _aware(previous.approved_at)
        )
    }
    closing = opening + sum(
        (_signed(observed[i].direction, observed[i].amount) for i in counted),
        Decimal(0),
    )
    lines = {
        x.id: x
        for x in locked.all(BankStatementLine)
        if x.transaction_date <= as_of
        and x.check_state != "double"
        and (
            x.id in carried_bank
            or x.statement_id == statement.id
            or (x.transaction_date > since if since else x.transaction_date >= start)
        )
    }
    line_of = {
        d.id: d.statement_line_id
        for d in locked.all(MatchDecision)
        if d.status == "accepted"
    }
    of_line: dict[UUID, Decimal] = {}
    of_ours: dict[UUID, Decimal] = {}
    for part in locked.all(MatchAllocation):
        line_id = line_of.get(part.decision_id)
        ours = observed.get(part.observation_id)
        if line_id not in lines or ours is None:
            continue
        of_line[line_id] = of_line.get(line_id, Decimal(0)) + part.amount
        of_ours[ours.id] = of_ours.get(ours.id, Decimal(0)) + part.amount
    left: list[dict] = []
    gap = statement.closing_balance - closing
    for line in sorted(lines.values(), key=lambda x: (x.transaction_date, str(x.id))):
        if rest := line.amount - of_line.get(line.id, Decimal(0)):
            gap -= _signed(line.direction, rest)
            left.append(
                _left(
                    "bank_only",
                    line,
                    line.transaction_date,
                    as_of,
                    rest,
                    line.description,
                )
            )
    for ours in sorted(observed.values(), key=lambda o: (o.effective_on, str(o.id))):
        if ours.id not in counted and ours.id not in carried_ours:
            continue
        if rest := ours.amount - of_ours.get(ours.id, Decimal(0)):
            gap += _signed(ours.direction, rest)
            left.append(
                _left(
                    "ours_only",
                    ours,
                    ours.effective_on,
                    as_of,
                    rest,
                    ours.description,
                )
            )
    own = [x for x in lines.values() if x.statement_id == statement.id]
    matched = sum(1 for x in own if x.is_matched)
    return {
        "account_id": statement.account_id,
        "as_of": as_of,
        "chain_start": start,
        "cash_opening_balance": opening,
        "cash_closing_balance": closing,
        "statement_closing_balance": statement.closing_balance,
        "difference": gap,
        "total_lines": len(own),
        "matched_lines": matched,
        "previous_id": None if previous is None else previous.id,
        "left_over": left,
        "snapshot_ref": (
            f"statement:{statement.id}:source:{statement.source_version}:"
            f"matched:{matched}"
        ),
    }


def _find_prepare(
    db: Session, tenant_id: UUID, value: Prepare
) -> Mapping[type, Iterable[UUID]]:
    return _reconciled_targets(db, tenant_id, value.statement_id)


def _prepare(locked: Locked, value: Prepare, now: datetime) -> Sequence[Any]:
    statement = _one(locked, BankStatement, value.statement_id)
    given = value.cash_opening_balance
    opening = None if given is None else _exact(given, statement)
    return (
        Reconciliation(
            id=uuid4(),
            tenant_id=locked.tenant_id,
            statement_id=statement.id,
            status="prepared",
            prepared_by_id=_person(locked.actor_id),
            prepared_at=now,
            **_figures(locked, statement, opening),
        ),
    )


PREPARE_RECONCILIATION = Command(
    name=names.PREPARE_RECONCILIATION,
    module=module,
    permission="banking.reconciliation.prepare",
    action=names.PREPARE_RECONCILIATION,
    record=Reconciliation,
    find=_find_prepare,
    rule=_prepare,
    writes=(Reconciliation,),
    stamp=lambda row: (str(row.prepared_by_id), row.prepared_at),
    effect=Effect(
        constraint="uq_reconciliations_statement",
        identity=lambda v: {"statement_id": v.statement_id},
        content=lambda v: (
            {}
            if v.cash_opening_balance is None
            else {"cash_opening_balance": v.cash_opening_balance.amount}
        ),
        live=("prepared", "approved"),
    ),
)


def _find_reconciliation(
    db: Session, tenant_id: UUID, record_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    row = _require(db, Reconciliation, tenant_id, record_id)
    return _reconciled_targets(db, tenant_id, row.statement_id)


def _find_approve(
    db: Session, tenant_id: UUID, value: Approve
) -> Mapping[type, Iterable[UUID]]:
    return _find_reconciliation(db, tenant_id, value.record_id)


def _fresh(locked: Locked, value: Approve) -> tuple[Any, Any, dict[str, Any]]:
    row = _one(locked, Reconciliation, value.record_id)
    statement = _one(locked, BankStatement, row.statement_id)
    given = None if row.previous_id else row.cash_opening_balance
    return row, statement, _figures(locked, statement, given)


def _cannot_approve(locked: Locked, value: Approve) -> ConflictError | None:
    row, _, figures = _fresh(locked, value)
    why = ""
    if value.second_person and row.prepared_by_id == _person(locked.actor_id):
        why = "Somebody else must approve it."
    elif figures["previous_id"] != row.previous_id:
        why = "The one before it changed. Prepare it again."
    elif figures["difference"] != 0:
        why = f"The difference is {figures['difference']} today, not zero."
    return ConflictError(why, code="blocked") if why else None


def _approve(locked: Locked, value: Approve, now: datetime) -> Sequence[Any]:
    row, statement, figures = _fresh(locked, value)
    for key, found in figures.items():
        setattr(row, key, found)
    row.status = "approved"
    row.approved_by_id = _person(locked.actor_id)
    row.approved_at = now
    statement.status = "reconciled"
    return ()


APPROVE_RECONCILIATION = Command(
    name=names.APPROVE_RECONCILIATION,
    module=module,
    permission="banking.reconciliation.approve",
    action=names.APPROVE_RECONCILIATION,
    record=Reconciliation,
    find=_find_approve,
    rule=_approve,
    writes=(Reconciliation, BankStatement),
    stamp=lambda row: (str(row.approved_by_id), row.approved_at),
    move=Move(
        record_id=lambda v: v.record_id, end="approved", from_states=("prepared",)
    ),
    blocked=_cannot_approve,
)


def _find_refused(
    db: Session, tenant_id: UUID, value: Act
) -> Mapping[type, Iterable[UUID]]:
    row = _require(db, Reconciliation, tenant_id, value.record_id)
    statement = _require(db, BankStatement, tenant_id, row.statement_id)
    latest = _history(db, tenant_id, statement.account_id)[Reconciliation]
    return {
        BankAccount: [statement.account_id],
        BankStatement: [statement.id],
        Reconciliation: [row.id, *latest],
    }


def _refuse(locked: Locked, value: Act, now: datetime) -> Sequence[Any]:
    row = _one(locked, Reconciliation, value.record_id)
    row.status = "rejected"
    row.refused_reason = value.reason.strip()
    return ()


def _later_approved(locked: Locked, value: Act) -> ConflictError | None:
    row = _one(locked, Reconciliation, value.record_id)
    if any(
        r.status == "approved" and r.id != row.id and r.as_of > row.as_of
        for r in locked.all(Reconciliation)
    ):
        return ConflictError("Correct the later one first.", code="blocked")
    return None


def _reopen(locked: Locked, value: Act, now: datetime) -> Sequence[Any]:
    row = _one(locked, Reconciliation, value.record_id)
    _one(locked, BankStatement, row.statement_id).status = "imported"
    return _refuse(locked, value, now)


REFUSE_RECONCILIATION = Command(
    name=names.REFUSE_RECONCILIATION,
    module=module,
    permission="banking.reconciliation.approve",
    action=names.REFUSE_RECONCILIATION,
    record=Reconciliation,
    find=_find_refused,
    rule=_refuse,
    writes=(Reconciliation,),
    stamp=lambda row: (None, None),
    move=Move(
        record_id=lambda v: v.record_id, end="rejected", from_states=("prepared",)
    ),
    needs_reason=True,
)

#: An approved one is corrected by setting it aside, newest first.
REOPEN_RECONCILIATION = Command(
    name=names.REOPEN_RECONCILIATION,
    module=module,
    permission="banking.reconciliation.approve",
    action=names.REOPEN_RECONCILIATION,
    record=Reconciliation,
    find=_find_refused,
    rule=_reopen,
    writes=(Reconciliation, BankStatement),
    stamp=lambda row: (None, None),
    move=Move(
        record_id=lambda v: v.record_id, end="rejected", from_states=("approved",)
    ),
    blocked=_later_approved,
    needs_reason=True,
    person_only=True,
)


def _delete(locked: Locked, value: Act, now: datetime) -> Sequence[Any]:
    row = _one(locked, Reconciliation, value.record_id)
    object_session(row).delete(row)
    return ()


#: One that was never approved; an approved one is only corrected.
DELETE_RECONCILIATION = Command(
    name=names.DELETE_RECONCILIATION,
    module=module,
    permission="banking.reconciliation.prepare",
    action=names.DELETE_RECONCILIATION,
    record=Reconciliation,
    find=_find_refused,
    rule=_delete,
    writes=(Reconciliation,),
    stamp=lambda row: (None, None),
    move=Move(
        record_id=lambda v: v.record_id,
        end=None,
        from_states=("prepared", "rejected"),
    ),
    person_only=True,
)


# ── Doubtful lines ───────────────────────────────────────────────────────────


def _find_line(
    db: Session, tenant_id: UUID, value: Act
) -> Mapping[type, Iterable[UUID]]:
    return _line_targets(db, tenant_id, value.record_id)


def _confirm(locked: Locked, value: Act, now: datetime) -> Sequence[Any]:
    _one(locked, BankStatementLine, value.record_id).check_state = "confirmed"
    return ()


CONFIRM_LINE = Command(
    name=names.CONFIRM_LINE,
    module=module,
    permission="banking.statement.match",
    action=names.CONFIRM_LINE,
    record=BankStatementLine,
    find=_find_line,
    rule=_confirm,
    writes=(BankStatementLine,),
    stamp=lambda row: (None, None),
    move=Move(
        record_id=lambda v: v.record_id,
        end="confirmed",
        from_states=("doubtful",),
        column="check_state",
    ),
    person_only=True,
)


@dataclass(frozen=True)
class TurnDown:
    record_id: UUID
    observations: tuple[UUID, ...]


def _find_turn_down(
    db: Session, tenant_id: UUID, value: TurnDown
) -> Mapping[type, Iterable[UUID]]:
    return _line_targets(db, tenant_id, value.record_id)


def _matched(locked: Locked, value: Any) -> ConflictError | None:
    if _one(locked, BankStatementLine, value.record_id).is_matched:
        return ConflictError("The line is matched.", code="blocked")
    return None


def _turn_down(locked: Locked, value: TurnDown, now: datetime) -> Sequence[Any]:
    line = _one(locked, BankStatementLine, value.record_id)
    said = {str(one) for one in value.observations}
    line.turned_down = sorted(said.union(line.turned_down or ()))
    return ()


def _offer_again(locked: Locked, value: Act, now: datetime) -> Sequence[Any]:
    line = _one(locked, BankStatementLine, value.record_id)
    if not line.turned_down:
        raise ConflictError("Nothing was turned down for this line.", code="blocked")
    line.turned_down = None
    return ()


#: A line that is doubtful or double has no suggestions to judge.
_JUDGED: Final = Move(
    record_id=lambda v: v.record_id,
    end=None,
    from_states=("", "confirmed"),
    column="check_state",
)
TURN_DOWN = Command(
    name=names.TURN_DOWN,
    module=module,
    permission="banking.statement.match",
    action=names.TURN_DOWN,
    record=BankStatementLine,
    find=_find_turn_down,
    rule=_turn_down,
    writes=(BankStatementLine,),
    stamp=lambda row: (None, None),
    move=_JUDGED,
    blocked=_matched,
    person_only=True,
)
OFFER_AGAIN = Command(
    name=names.OFFER_AGAIN,
    module=module,
    permission="banking.statement.match",
    action=names.OFFER_AGAIN,
    record=BankStatementLine,
    find=_find_line,
    rule=_offer_again,
    writes=(BankStatementLine,),
    stamp=lambda row: (None, None),
    move=_JUDGED,
    blocked=_matched,
    person_only=True,
)


def _counterparts(db: Session, tenant_id: UUID, line_id: UUID) -> list[UUID]:
    """The lines of the account that may be the same money as this one and are
    not tied to another yet: the nearest day first, then the earliest."""
    line = _require(db, BankStatementLine, tenant_id, line_id)
    statement = _require(db, BankStatement, tenant_id, line.statement_id)
    tied = select(BankStatementLine.same_as_id).where(
        BankStatementLine.tenant_id == tenant_id,
        BankStatementLine.same_as_id.is_not(None),
    )
    found = db.scalars(
        select(BankStatementLine)
        .join(BankStatement, BankStatement.id == BankStatementLine.statement_id)
        .where(
            BankStatementLine.tenant_id == tenant_id,
            BankStatement.account_id == statement.account_id,
            BankStatementLine.id != line.id,
            BankStatementLine.direction == line.direction,
            BankStatementLine.amount == line.amount,
            BankStatementLine.check_state != "double",
            BankStatementLine.id.not_in(tied),
        )
        .order_by(BankStatementLine.created_at, BankStatementLine.id)
    ).all()
    near = [
        (abs((held.transaction_date - line.transaction_date).days), held)
        for held in found
    ]
    return [held.id for days, held in sorted(near, key=lambda x: x[0]) if days <= 1]


def _find_same(
    db: Session, tenant_id: UUID, value: Act
) -> Mapping[type, Iterable[UUID]]:
    found = _line_targets(db, tenant_id, value.record_id)
    found[BankStatementLine] += _counterparts(db, tenant_id, value.record_id)[:1]
    return found


def _same_blocked(locked: Locked, value: Act) -> ConflictError | None:
    held = locked.all(BankStatementLine)
    line = next(x for x in held if x.id == value.record_id)
    if len(held) < 2:
        return ConflictError(
            "There is no other line it could be the same as.", code="blocked"
        )
    return _may_change_matches(_one(locked, BankStatement, line.statement_id))


def _same(locked: Locked, value: Act, now: datetime) -> Sequence[Any]:
    held = locked.all(BankStatementLine)
    line = next(x for x in held if x.id == value.record_id)
    line.check_state = "double"
    line.same_as_id = next(x.id for x in held if x.id != line.id)
    return ()


#: It is the same money: tied to the other line, which counts for both.
SAME_LINE = Command(
    name=names.SAME_LINE,
    module=module,
    permission="banking.statement.match",
    action=names.SAME_LINE,
    record=BankStatementLine,
    find=_find_same,
    rule=_same,
    blocked=_same_blocked,
    writes=(BankStatementLine,),
    stamp=lambda row: (None, None),
    move=Move(
        record_id=lambda v: v.record_id,
        end="double",
        from_states=("doubtful",),
        column="check_state",
    ),
    person_only=True,
)


# ── Booking rules: book and match ────────────────────────────────────────────


@dataclass(frozen=True)
class BookLine:
    statement_line_id: UUID
    #: None: booked straight to ``ledger_account``.
    rule_id: UUID | None
    #: Company currency per unit, for an account in another currency.
    rate: Decimal | None = None
    #: "This line is something else": why it is booked although money is noted
    #: beside it. Kept in the audit record.
    reason: str = ""
    #: Why ``rate`` is not the company's rate of the line's day.
    rate_reason: str = ""
    #: Without a rule: the ledger account the money is booked to.
    ledger_account: str = ""


def _booked_as(value: BookLine) -> str:
    if value.rule_id is None:
        return f"account:{value.ledger_account}"
    return f"rule:{value.rule_id}"


def _was_booked(content_ref: Any) -> bool:
    """Booked from the line itself, by a rule or to an account."""
    return str(content_ref or "").startswith(("rule:", "account:"))


def rules_for_line(db: Session, tenant_id: UUID, line_id: UUID) -> tuple[Any, ...]:
    """The active rules whose words the line says, by name."""
    line = _require(db, BankStatementLine, tenant_id, line_id)
    said = " ".join(
        (line.description, line.reference or "", line.counterparty or "")
    ).casefold()
    found = db.scalars(
        select(BookingRule)
        .where(BookingRule.tenant_id == tenant_id, BookingRule.active.is_(True))
        .order_by(BookingRule.name)
    )
    return tuple(
        rule
        for rule in found
        if rule.direction in (None, line.direction)
        and any(
            word.strip() and word.strip().casefold() in said
            for word in rule.words.split("|")
        )
    )


def _find_book(
    db: Session, tenant_id: UUID, value: BookLine
) -> Mapping[type, Iterable[UUID]]:
    targets = _line_targets(db, tenant_id, value.statement_line_id)
    if value.rule_id is None:
        return targets
    _require(db, BookingRule, tenant_id, value.rule_id)
    return {**targets, BookingRule: [value.rule_id]}


def _may_name_account(db: Session, locked: Locked) -> bool:
    """Booking to a typed account is a booking rule of one line."""
    tenant = db.get(Tenant, locked.tenant_id)
    person: Any = signed_in_person(db)
    return (
        tenant is not None
        and person is not None
        and str(person.id) == locked.actor_id
        and authorize_party(
            db, tenant=tenant, party=person, code="banking.booking_rule.change"
        )
    )


_WAITING = (
    "A payment of this amount is recorded as paid into this bank and is not "
    "matched: match the line with it, or say why this line is something else."
)


def _book_blocked(locked: Locked, value: BookLine) -> ConflictError | None:
    line = _one(locked, BankStatementLine, value.statement_line_id)
    statement = _one(locked, BankStatement, line.statement_id)
    rule = None if value.rule_id is None else _one(locked, BookingRule, value.rule_id)
    account = _one(locked, BankAccount, statement.account_id)
    cash = _ledger_account(account)
    other = _other_account(locked, value)
    why = ""
    db = object_session(line)
    assert db is not None
    if rule is None and not _may_name_account(db, locked):
        why = "You do not have the right to say which account: it is a rule's."
    elif line.is_matched or line.check_state in _NOT_OPEN:
        why = "This line is matched already, doubtful or a double."
    elif rule is not None and (
        not rule.active or rule.direction not in (None, line.direction)
    ):
        why = "This rule is not for this line."
    elif any(
        asks(db, locked.tenant_id, account, line) for asks in _CARD_BOOKERS.values()
    ):
        why = (
            "A company card takes this line: bring it in on the card (switch the "
            "link on, or give the card its bank account)."
        )
    elif cash is None:
        why = "Name the bank account's ledger account first."
    elif other is None:
        why = (
            "Say which ledger account."
            if rule is None
            else "The rule names no ledger account."
        )
    elif other == cash:
        why = "That is the bank account's own ledger account."
    elif kept := ledger_accounts.refusal(db, locked.tenant_id, other, value.reason):
        why = kept
    elif not value.reason.strip() and _noted_near(line, statement.account_id):
        why = (
            "Money of this amount is noted as paid or received near that day: "
            "match the line with it instead of booking it again, or say why "
            "this line is something else."
        )
    elif not value.reason.strip() and _note_waiting(line):
        why = (
            "A payment is still being noted with the bank. Wait a moment, or "
            "say why this line is something else."
        )
    elif not value.reason.strip() and _payment_waiting(line, account):
        why = _WAITING
    return _may_change_matches(statement) or (
        ConflictError(why, code="blocked") if why else None
    )


def _noted_near(line: Any, account_id: UUID) -> bool:
    """A standing note of the same money near the line, not yet matched: one of
    the amount, or a bank file adding up to it (also with a small charge in the
    line)."""
    from dotmac_banking.matching import FILE_CHARGE_PERCENT, WINDOW_DAYS

    db = object_session(line)
    assert db is not None
    scope = SettingScope.tenant(line.tenant_id)
    window = timedelta(days=int(resolve_strict(db, WINDOW_DAYS, scope=scope)))
    matched = (
        select(MatchAllocation.observation_id)
        .join(MatchDecision, MatchDecision.id == MatchAllocation.decision_id)
        .where(
            MatchDecision.tenant_id == line.tenant_id,
            MatchDecision.status == "accepted",
        )
    )
    open_near = (
        CashAccountObservation.tenant_id == line.tenant_id,
        CashAccountObservation.account_id == account_id,
        CashAccountObservation.direction == line.direction,
        CashAccountObservation.status == _STANDING,
        CashAccountObservation.effective_on >= line.transaction_date - window,
        CashAccountObservation.effective_on <= line.transaction_date + window,
        CashAccountObservation.id.not_in(matched),
    )
    if db.scalar(
        select(CashAccountObservation.id)
        .where(*open_near, CashAccountObservation.amount == line.amount)
        .limit(1)
    ):
        return True
    over = 1 + Decimal(int(resolve_strict(db, FILE_CHARGE_PERCENT, scope=scope))) / 100
    totals = db.execute(
        select(func.sum(CashAccountObservation.amount))
        .where(*open_near, CashAccountObservation.evidence_ref.startswith(BATCH))
        .group_by(CashAccountObservation.evidence_ref)
    ).scalars()
    return any(total <= line.amount <= total * over for total in totals)


def _payment_waiting(line: Any, account: Any) -> bool:
    """Money in that a payment naming this bank may be (D-977)."""
    from dotmac_banking.matching import WINDOW_DAYS

    if line.direction != "credit":
        return False
    db = object_session(line)
    assert db is not None
    scope = SettingScope.tenant(line.tenant_id)
    window = timedelta(days=int(resolve_strict(db, WINDOW_DAYS, scope=scope)))
    return bool(
        not_matched(
            db,
            line.tenant_id,
            account.account_code,
            account.currency_code,
            line.amount,
            line.transaction_date - window,
            line.transaction_date + window,
        )
    )


def _note_waiting(line: Any) -> bool:
    """A note another module asked for that has not arrived. What it holds is
    not readable, so any of them counts."""
    try:
        registry = active_outbox_event_types()
    except OutboxEventTypesNotInstalledError:
        return False
    db = object_session(line)
    assert db is not None
    # money going out, and money that came back or was taken back
    for task in (OUT_TASK, TAKEN_BACK_TASK):
        spec = registry.task(*task.split(":"))
        if spec is not None and task_waiting(db, line.tenant_id, task, spec.lane):
            return True
    return False


def _ledger_of(named: str | None) -> UUID | None:
    try:
        return UUID(named or "")
    except ValueError:
        return None


def _other_account(locked: Locked, value: BookLine) -> UUID | None:
    if value.rule_id is None:
        return _ledger_of(value.ledger_account.strip())
    return _ledger_of(_one(locked, BookingRule, value.rule_id).ledger_account_ref)


def _book_match(locked: Locked, value: BookLine, now: datetime) -> Sequence[Any]:
    line = _one(locked, BankStatementLine, value.statement_line_id)
    statement = _one(locked, BankStatement, line.statement_id)
    if line.direction == "credit":
        db = object_session(line)
        assert db is not None
        account = _one(locked, BankAccount, statement.account_id)
        # D-1017: a payment recorded at the same moment is seen here, under the
        # bank's lock, which `blocked` does not hold
        lock_bank(db, locked.tenant_id, account.account_code)
        if not value.reason.strip() and _payment_waiting(line, account):
            raise ConflictError(_WAITING, code="blocked")
    decision = MatchDecision(
        id=uuid4(),
        tenant_id=locked.tenant_id,
        statement_line_id=line.id,
        status="accepted",
        content_ref=_booked_as(value),
        decided_by_id=_person(locked.actor_id),
        decided_at=now,
    )
    observed = CashAccountObservation(
        id=uuid4(),
        tenant_id=locked.tenant_id,
        account_id=statement.account_id,
        effective_on=line.transaction_date,
        direction=line.direction,
        amount=line.amount,
        currency_code=statement.currency_code,
        minor_units=statement.minor_units,
        source_ref=f"{_RULE}{line.id}",
        source_version=str(decision.id),
        evidence_ref=(
            f"{_RULE}{value.rule_id}" if value.rule_id else _booked_as(value)
        ),
        description=line.description,
        reference=line.reference,
        observed_at=now,
        status=_STANDING,
    )
    line.is_matched = True
    line.matched_at = now
    _recount(locked, statement)
    return (
        decision,
        observed,
        MatchAllocation(
            tenant_id=locked.tenant_id,
            decision_id=decision.id,
            observation_id=observed.id,
            amount=line.amount,
        ),
    )


def _line_entry(locked: Locked, value: BookLine, record: Any) -> Entry | None:
    line = _one(locked, BankStatementLine, value.statement_line_id)
    statement = _one(locked, BankStatement, line.statement_id)
    cash = _ledger_account(_one(locked, BankAccount, statement.account_id))
    other = _other_account(locked, value)
    assert cash is not None and other is not None
    debit, credit = (cash, other) if line.direction == "credit" else (other, cash)
    db = object_session(line)
    assert db is not None
    return Entry(
        day=line.transaction_date,
        currency=statement.currency_code,
        lines=(Line(debit, debit=line.amount), Line(credit, credit=line.amount)),
        rate=document_rate(
            db,
            locked.tenant_id,
            statement.currency_code,
            line.transaction_date,
            actor_id=locked.actor_id,
            document=("match_decision", record.id),
            given=value.rate,
            reason=value.rate_reason,
        ),
    )


BOOK_AND_MATCH = Command(
    name=names.BOOK_AND_MATCH,
    module=module,
    permission="banking.statement.match",
    action=names.BOOK_AND_MATCH,
    record=MatchDecision,
    find=_find_book,
    rule=_book_match,
    writes=(
        MatchDecision,
        MatchAllocation,
        CashAccountObservation,
        BankStatement,
        BankStatementLine,
    ),
    stamp=lambda row: (str(row.decided_by_id), row.decided_at),
    effect=Effect(
        constraint="uq_match_decisions_live_line",
        identity=lambda v: {"statement_line_id": v.statement_line_id},
        content=lambda v: {"content_ref": _booked_as(v)},
        live=("accepted",),
    ),
    blocked=_book_blocked,
    booking=Booking(kind="bank_line", entry=_line_entry),
    person_only=True,
)


def _find_unbook(
    db: Session, tenant_id: UUID, value: Act
) -> Mapping[type, Iterable[UUID]]:
    found = dict(_undo_also(db, tenant_id, value.record_id))
    found[MatchDecision] = [value.record_id]
    found[CashAccountObservation] = list(
        db.scalars(
            select(MatchAllocation.observation_id).where(
                MatchAllocation.tenant_id == tenant_id,
                MatchAllocation.decision_id == value.record_id,
            )
        )
    )
    return found


def _unbook_blocked(locked: Locked, value: Act) -> ConflictError | None:
    record = _one(locked, MatchDecision, value.record_id)
    if not _was_booked(record.content_ref):
        return ConflictError("It was not booked by a rule.", code="blocked")
    why = _match_kept(locked, record)
    return ConflictError(why, code="blocked") if why else None


def _unbook(locked: Locked, value: Act, now: datetime) -> Sequence[Any]:
    record = _one(locked, MatchDecision, value.record_id)
    _undo(locked, record, value, now)
    record.status = "reversed"
    for observed in locked.all(CashAccountObservation):
        observed.status = "withdrawn"
    return ()


UNBOOK_MATCH = Command(
    name=names.UNBOOK_MATCH,
    module=module,
    permission="banking.match.take_back",
    action=names.UNBOOK_MATCH,
    record=MatchDecision,
    find=_find_unbook,
    rule=_unbook,
    writes=(
        MatchDecision,
        CashAccountObservation,
        BankStatement,
        BankStatementLine,
    ),
    stamp=lambda row: (None, None),
    move=Move(
        record_id=lambda v: v.record_id, end="reversed", from_states=("accepted",)
    ),
    blocked=_unbook_blocked,
    booking=Booking(kind="bank_line", reverses=True),
    needs_reason=True,
    person_only=True,
)


# ── Retiring a bank, closing an account ──────────────────────────────────────


def _institution_accounts(
    db: Session, tenant_id: UUID, institution_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    return {
        BankAccount: _ids(
            db, BankAccount, tenant_id, BankAccount.institution_id == institution_id
        )
    }


def _open_accounts(locked: Locked, record: Any) -> str | None:
    if any(a.status != "closed" for a in locked.all(BankAccount)):
        return "This bank still has accounts that are not closed."
    return None


actions_of(
    BankInstitution,
    module=module,
    steps={"retire": Step(also=_institution_accounts, blocked=_open_accounts)},
)


def _account_statements(
    db: Session, tenant_id: UUID, account_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    return {
        BankStatement: _ids(
            db, BankStatement, tenant_id, BankStatement.account_id == account_id
        )
    }


def _open_statements(locked: Locked, record: Any) -> str | None:
    if any(s.status == "imported" for s in locked.all(BankStatement)):
        return "This account still has statements that are not reconciled."
    return None


def _privacy(private: bool) -> Step:
    def rule(locked: Locked, record: Any, value: Act, now: datetime) -> Sequence[Any]:
        record.is_private = private
        return ()

    def blocked(locked: Locked, record: Any) -> str | None:
        if record.is_private is private:
            return "It is so already."
        if private and record.shown_on_invoices:
            return "Stop showing it on invoices first."
        return None

    return Step(rule=rule, blocked=blocked)


actions_of(
    BankAccount,
    module=module,
    steps={
        "close": Step(also=_account_statements, blocked=_open_statements),
        "make_private": _privacy(True),
        "make_open": _privacy(False),
    },
)


# ── What a page, the API, an import or a job calls ───────────────────────────


def import_bank_statement(
    ctx: ListContext, value: BankStatementInput, *, key: Key
) -> Answer:
    return run_command(ctx, IMPORT_STATEMENT, value, key)


def record_cash_observation(
    ctx: ListContext, value: CashObservationInput, *, key: Key
) -> Answer:
    return run_command(ctx, RECORD_OBSERVATION, value, key)


def withdraw_cash_observation(
    ctx: ListContext, observation_id: UUID, *, reason: str, key: Key
) -> Answer:
    return run_command(ctx, WITHDRAW_OBSERVATION, Act(observation_id, reason), key)


def accept_match(ctx: ListContext, value: MatchInput, *, key: Key) -> Answer:
    ask_private(ctx, value.statement_line_id)
    return run_command(ctx, ACCEPT_MATCH, value, key)


def ask_private(ctx: ListContext, statement_line_id: UUID) -> None:
    """A line showing a private payment is matched by who may see it."""
    from dotmac_banking.private_lines import private_right_of

    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    person: Any = signed_in_person(ctx.db)
    for right in private_right_of(ctx, statement_line_id):
        if (
            tenant is None
            or person is None
            or not authorize_party(ctx.db, tenant=tenant, party=person, code=right)
        ):
            raise ForbiddenError("You do not have the right to match this line.")


def undo_match(ctx: ListContext, decision_id: UUID, *, reason: str, key: Key) -> Answer:
    return carry_out(ctx, MatchDecision, "undo", decision_id, key=key, reason=reason)


def locks_to_match(account_id: UUID, line_id: UUID) -> list[tuple[Command, Any, Key]]:
    """For `lock_together`: what a caller locks before it notes money and matches
    the line in one save. The notes don't exist yet; the save that makes them
    holds them."""
    unused = Key("form", "locks")
    return [
        (RECORD_OBSERVATION, SimpleNamespace(account_id=account_id), unused),
        (ACCEPT_MATCH, MatchInput(line_id, ()), unused),
    ]


def locks_to_unmatch(
    decision_id: UUID, observation_ids: Sequence[UUID]
) -> list[tuple[Command, Any, Key]]:
    """The same for taking a match back and withdrawing its notes."""
    unused = Key("form", "locks")
    return [
        (_DECISION_COMMANDS["undo"], Act(decision_id), unused),
        *((WITHDRAW_OBSERVATION, Act(found), unused) for found in observation_ids),
    ]


def locks_to_withdraw(observation_id: UUID) -> list[tuple[Command, Any, Key]]:
    """For `lock_together`: a caller that takes its own booking back and then
    withdraws the entry locks both first."""
    return [(WITHDRAW_OBSERVATION, Act(observation_id), Key("form", "locks"))]


def record_transfer(ctx: ListContext, value: TransferInput, *, key: Key) -> Answer:
    return run_command(ctx, RECORD_TRANSFER, value, key)


def book_transfer(ctx: ListContext, transfer_id: UUID, *, key: Key) -> Answer:
    return run_command(ctx, BOOK_TRANSFER, Act(transfer_id), key)


def prepare_reconciliation(
    ctx: ListContext,
    statement_id: UUID,
    cash_opening_balance: Money | None,
    *,
    key: Key,
) -> Answer:
    value = Prepare(statement_id, cash_opening_balance)
    return run_command(ctx, PREPARE_RECONCILIATION, value, key)


def approve_reconciliation(
    ctx: ListContext, reconciliation_id: UUID, *, key: Key
) -> Answer:
    second = bool(resolve(ctx.db, SECOND_PERSON, tenant_id=ctx.tenant_id))
    value = Approve(reconciliation_id, second)
    return run_command(ctx, APPROVE_RECONCILIATION, value, key)


def refuse_reconciliation(
    ctx: ListContext, reconciliation_id: UUID, *, reason: str, key: Key
) -> Answer:
    value = Act(reconciliation_id, reason)
    return run_command(ctx, REFUSE_RECONCILIATION, value, key)


def reopen_reconciliation(
    ctx: ListContext, reconciliation_id: UUID, *, reason: str, key: Key
) -> Answer:
    value = Act(reconciliation_id, reason)
    return run_command(ctx, REOPEN_RECONCILIATION, value, key)


def confirm_statement_line(ctx: ListContext, line_id: UUID, *, key: Key) -> Answer:
    return run_command(ctx, CONFIRM_LINE, Act(line_id), key)


def same_statement_line(ctx: ListContext, line_id: UUID, *, key: Key) -> Answer:
    return run_command(ctx, SAME_LINE, Act(line_id), key)


def turn_down_suggestions(
    ctx: ListContext, line_id: UUID, observations: tuple[UUID, ...], *, key: Key
) -> Answer:
    return run_command(ctx, TURN_DOWN, TurnDown(line_id, observations), key)


def offer_suggestions_again(ctx: ListContext, line_id: UUID, *, key: Key) -> Answer:
    return run_command(ctx, OFFER_AGAIN, Act(line_id), key)


def book_and_match(ctx: ListContext, value: BookLine, *, key: Key) -> Answer:
    return run_command(ctx, BOOK_AND_MATCH, value, key)


def unbook_match(
    ctx: ListContext, decision_id: UUID, *, reason: str, day: date, key: Key
) -> Answer:
    value = Act(decision_id, reason, day)
    return run_command(ctx, UNBOOK_MATCH, value, key)


# ── The buttons of the record pages ──────────────────────────────────────────
#
# Each declared action goes by the command above and by nothing beside it.


def _approve_button(ctx: ListContext, record_id: UUID, *, key: Key, **_: Any) -> Answer:
    return approve_reconciliation(ctx, record_id, key=key)


def _refuse_button(
    ctx: ListContext, record_id: UUID, *, key: Key, reason: str = "", **_: Any
) -> Answer:
    return refuse_reconciliation(ctx, record_id, reason=reason, key=key)


def _correct_button(
    ctx: ListContext, record_id: UUID, *, key: Key, reason: str = "", **_: Any
) -> Answer:
    return reopen_reconciliation(ctx, record_id, reason=reason, key=key)


def _delete_button(ctx: ListContext, record_id: UUID, *, key: Key, **_: Any) -> Answer:
    return run_command(ctx, DELETE_RECONCILIATION, Act(record_id), key)


def _take_back_button(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    **_: Any,
) -> Answer:
    if day is None:
        raise BadRequestError("Say which day.")
    return unbook_match(ctx, record_id, reason=reason, day=day, key=key)


def _rule_booked(ctx: ListContext, record_id: UUID, plain: Any) -> str | None:
    content = ctx.db.scalar(
        select(MatchDecision.content_ref).where(
            MatchDecision.tenant_id == ctx.tenant_id, MatchDecision.id == record_id
        )
    )
    if not _was_booked(content):
        return "It was not booked from the line."
    return plain()


def _done(ctx: ListContext, statement_id: UUID) -> Answer:
    state = ctx.db.scalar(
        select(BankStatement.status).where(
            BankStatement.tenant_id == ctx.tenant_id,
            BankStatement.id == statement_id,
        )
    )
    return Answer(DONE, statement_id, ctx.actor_id, ctx.now, str(state))


def _prepare_button(ctx: ListContext, record_id: UUID, *, key: Key, **_: Any) -> Answer:
    prepare_reconciliation(ctx, record_id, None, key=key)
    return _done(ctx, record_id)


def book_by_rules(ctx: ListContext, statement_id: UUID, *, key: Key) -> Answer:
    """Book and match every open line that exactly one rule fits, all or none."""
    open_lines = ctx.db.scalars(
        select(BankStatementLine.id)
        .where(
            BankStatementLine.tenant_id == ctx.tenant_id,
            BankStatementLine.statement_id == statement_id,
            BankStatementLine.is_matched.is_(False),
            BankStatementLine.check_state.not_in(_NOT_OPEN),
        )
        .order_by(BankStatementLine.line_number)
    ).all()
    calls = []
    for line_id in open_lines:
        rules = rules_for_line(ctx.db, ctx.tenant_id, line_id)
        if len(rules) == 1:
            calls.append(
                (
                    BOOK_AND_MATCH,
                    BookLine(line_id, rules[0].id),
                    Key(key.kind, f"{key.value}:{line_id}"),
                )
            )
    if not calls:
        raise ConflictError("No open line fits exactly one rule.", code="blocked")
    run_together(ctx, calls)
    return _done(ctx, statement_id)


def _book_button(ctx: ListContext, record_id: UUID, *, key: Key, **_: Any) -> Answer:
    return book_by_rules(ctx, record_id, key=key)


actions_of(Reconciliation, module=module)
actions_of(BankStatement, module=module)
for _model, _code, _run in (
    (Reconciliation, "approve", _approve_button),
    (Reconciliation, "refuse", _refuse_button),
    (Reconciliation, "correct", _correct_button),
    (Reconciliation, "delete", _delete_button),
    (BankStatement, "prepare", _prepare_button),
    (BankStatement, "book_by_rules", _book_button),
):
    carried_by(_model, _code, _run)
carried_by(MatchDecision, "reverse", _take_back_button, why_not=_rule_booked)


__all__ = [
    "ACCEPT_MATCH",
    "APPROVE_RECONCILIATION",
    "BOOK_TRANSFER",
    "DELETE_RECONCILIATION",
    "IMPORT_STATEMENT",
    "PREPARE_RECONCILIATION",
    "RECORD_OBSERVATION",
    "RECORD_TRANSFER",
    "SECOND_PERSON",
    "WITHDRAW_OBSERVATION",
    "BookLine",
    "accept_match",
    "approve_reconciliation",
    "book_and_match",
    "book_by_rules",
    "book_transfer",
    "confirm_statement_line",
    "import_bank_statement",
    "matches_of_source",
    "offer_suggestions_again",
    "prepare_reconciliation",
    "record_cash_observation",
    "record_transfer",
    "refuse_reconciliation",
    "reopen_reconciliation",
    "rules_for_line",
    "same_statement_line",
    "turn_down_suggestions",
    "unbook_match",
    "undo_match",
    "ask_private",
    "locks_to_match",
    "locks_to_unmatch",
    "withdraw_cash_observation",
]
