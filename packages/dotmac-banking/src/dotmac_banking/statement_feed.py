"""Bank lines received through the integrator. Off until connected.

A connector that reads a bank claims the contract below. The flow is off until
a person switches it on for a connection, and each bank account is tied to its
connection on the account's page; the integrator keeps that link. A line that
can't be taken is kept and shown at the connection, never dropped. The same
line twice adds nothing. A line a file already brought under the bank's own
reference adds nothing either; one that only looks the same is marked doubtful
until a person says it is not double.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_integration import checks, is_redacted, replay_receipt
from dotmac_integration.capability_registry import (
    CapabilityContract,
    CapabilityOwner,
)
from dotmac_integration.flows import FLOW_POINT, FlowSpec
from dotmac_integration.mapping import (
    OWNERS_POINT,
    MappingError,
    MappingOwner,
    RecordLink,
    correct,
    partners,
)
from dotmac_integration.planes import bindings, installations, receipts, revisions
from dotmac_kernel.audit_record import running_job, signed_in_person
from dotmac_kernel.commands import Key
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.jobs import TaskSpec
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Tenant
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.money import Money, currency
from dotmac_kernel.web_surfaces import STAFF, LocalizedText
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_banking.bankfile import NAME_CHECK
from dotmac_banking.commands import FEED_LINE, import_bank_statement
from dotmac_banking.contracts import (
    BankStatementInput,
    StatementLineDirection,
    StatementLineInput,
)
from dotmac_banking.models import BankAccount, BankStatement, BankStatementLine
from dotmac_banking.outside import OUTSIDE
from dotmac_banking.tax_bank import module_told

ACCOUNT_KIND: Final = "banking.bank_account"
_CONNECTORS: Final = ("mono",)


def _connections(db: Any, tenant_id: UUID) -> list[tuple[UUID, str, str]]:
    """``(id, name, provider account id)`` of the connections that read a bank."""
    held, saved = installations(tenant_id), revisions(tenant_id)
    rows = db.execute(
        sa.select(held.id, held.connector_key, saved.config_json)
        .join(saved, saved.id == held.current_config_revision_id)
        .where(
            held.tenant_id == tenant_id,
            held.connector_key.in_(_CONNECTORS),
            held.state == "enabled",  # never one that is off or retired
        )
        .order_by(held.id)
    ).all()
    out = []
    for connection_id, key, config in rows:
        account = str((config or {}).get("account_id") or "")
        if account:
            out.append((connection_id, f"{key} {account[-4:]}", account))
    return out


class _Ties:
    """Bank accounts whose lines come by one connection and no other yet."""

    def uses(
        self, db: Any, tenant_id: UUID, connection_id: UUID
    ) -> list[tuple[str, int, str]]:
        here = {
            str(one)
            for one, _, _ in _connections(db, tenant_id)
            if one != connection_id
        }
        rows = db.execute(
            sa.select(RecordLink.own_id, RecordLink.installation_id).where(
                RecordLink.tenant_id == tenant_id,
                RecordLink.kind == ACCOUNT_KIND,
                RecordLink.ended_at.is_(None),
            )
        ).all()
        elsewhere = {own for own, one in rows if str(one) in here}
        tied = {own for own, one in rows if one == connection_id}
        return [("bank accounts tied to it alone", len(tied - elsewhere), "")]


def connection_options(ctx: Any) -> list[tuple[str, str]]:
    return [(str(one), name) for one, name, _ in _connections(ctx.db, ctx.tenant_id)]


def tie_account(ctx: Any, record_id: str, values: Mapping[str, Any]) -> None:
    chosen = str(values.get("connection") or "")
    found = [
        item for item in _connections(ctx.db, ctx.tenant_id) if str(item[0]) == chosen
    ]
    if not found:
        raise ConflictError("Choose a connection.", code="blocked")
    try:
        correct(
            ctx.db,
            tenant=ctx.db.get(Tenant, ctx.tenant_id),
            party=signed_in_person(ctx.db),
            installation_id=found[0][0],
            kind=ACCOUNT_KIND,
            own_id=str(record_id),
            other_id=found[0][2],
            reason="Tied on the bank account's page",
        )
    except MappingError as exc:
        raise ConflictError(str(exc), code="blocked") from exc
    _take_up_again(ctx, found[0][0], found[0][2])


def _take_up_again(ctx: Any, connection_id: UUID, theirs: str) -> None:
    """Lines that waited for a tie and were given up are put back in line."""
    inbox, bound = receipts(ctx.tenant_id), bindings(ctx.tenant_id)
    given_up = ctx.db.scalars(
        select(inbox)
        .join(bound, bound.id == inbox.capability_binding_id)
        .where(
            inbox.tenant_id == ctx.tenant_id,
            inbox.installation_id == connection_id,
            bound.capability_id == CAPABILITY_ID,
            inbox.state == "dead_letter",
            inbox.error_code == "apply_failed",
            inbox.error_detail == NotTaken.__name__,
        )
        .order_by(inbox.received_at, inbox.id)
        .with_for_update(of=inbox)
    ).all()
    person = signed_in_person(ctx.db)
    for receipt in given_up:
        if (receipt.payload_json or {}).get("provider_account_id") != theirs:
            continue
        replay_receipt(
            ctx.db,
            receipt,
            actor_admin_id=None if person is None else person.id,
            reason="Its bank account was tied again",
        )


def untie_account(ctx: Any, record_id: str) -> None:
    """The account's lines no longer come by any connection. What was taken in
    stays; a line that still arrives waits at the connection, and tying the
    account again takes it up."""
    tied = ctx.db.execute(
        sa.select(RecordLink.installation_id).where(
            RecordLink.tenant_id == ctx.tenant_id,
            RecordLink.kind == ACCOUNT_KIND,
            RecordLink.own_id == str(record_id),
            RecordLink.ended_at.is_(None),
        )
    ).scalars()
    ended = False
    for connection_id in tied.all():
        try:
            correct(
                ctx.db,
                tenant=ctx.db.get(Tenant, ctx.tenant_id),
                party=signed_in_person(ctx.db),
                installation_id=connection_id,
                kind=ACCOUNT_KIND,
                own_id=str(record_id),
                other_id=None,
                reason="Untied on the bank account's page",
            )
        except MappingError as exc:
            raise ConflictError(str(exc), code="blocked") from exc
        ended = True
    if not ended:
        raise ConflictError("The account is tied to no feed.", code="blocked")


def _subject(subject: tuple[str, str, str]) -> checks.Subject:
    return checks.Subject(*subject)


class _Outside:
    def connected(self, db: Session, tenant_id: UUID) -> bool:
        return NAME_CHECK in checks.providers(db, tenant_id)

    def connections(self, ctx: Any) -> list[tuple[str, str]]:
        return connection_options(ctx)

    def tie(self, ctx: Any, record_id: str, values: Mapping[str, Any]) -> None:
        tie_account(ctx, record_id, values)

    def untie(self, ctx: Any, record_id: str) -> None:
        untie_account(ctx, record_id)

    def check_of(
        self, db: Session, *, subject: tuple[str, str, str], **asked: Any
    ) -> Any:
        return checks.check_of(
            db, capability_id=NAME_CHECK, subject=_subject(subject), **asked
        )

    def ask(self, db: Session, *, subject: tuple[str, str, str], **asked: Any) -> None:
        checks.ask(db, capability_id=NAME_CHECK, subject=_subject(subject), **asked)


CAPABILITY_ID: Final = "banking.transaction.observation.v1"
_TASK: Final = "banking:take_feed_line"

_SAID: dict[str, Any] = {"type": "string", "minLength": 1}
#: What a connector that reads a bank emits. A published schema is never edited:
#: a change is a new ``.vN`` id.
LINE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "provider_account_id",
        "provider_transaction_id",
        "amount_minor",
        "currency",
        "direction",
        "occurred_at",
    ],
    "properties": {
        "provider_account_id": _SAID,
        "provider_transaction_id": _SAID,
        "amount_minor": {"type": "string", "pattern": "^[0-9]{1,18}$"},
        "currency": {"type": "string", "pattern": "^[A-Z]{3}$"},
        "direction": {"enum": ["credit", "debit"]},
        "occurred_at": _SAID,
        "narration": _SAID,
        "bank_reference": _SAID,
    },
}


def feed_contract(application: str) -> CapabilityContract:
    """What an app that takes bank feeds declares among its contracts."""
    return CapabilityContract(
        capability_id=CAPABILITY_ID,
        owner=CapabilityOwner(application=application, module="banking"),
        summary="A line seen at the bank",
        observation_schema=LINE_SCHEMA,
        keep_rejected=True,
    )


class NotTaken(ValueError):
    """A line that can't be held. Raised, so it is set aside and shown."""


class LineChanged(ValueError):
    """The bank says a line again with another amount, day or words. It is set
    aside and shown at the connection; what is held stays. Not a ``NotTaken``:
    tying the account again must not replay it."""


class FeedLineArgs(BaseModel):
    account_id: UUID
    transaction_id: str
    day: date
    direction: str
    amount: Decimal
    currency: str
    narration: str = ""
    bank_reference: str = ""


def _day(db: Session, tenant_id: UUID, said: str) -> date:
    moment = datetime.fromisoformat(said.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        raise NotTaken("the line's time has no zone")
    return company_day(db, tenant_id, moment)


def line_of(
    db: Session, tenant_id: UUID, installation_id: UUID, said: Mapping[str, Any]
) -> FeedLineArgs:
    """The line one record says, for the account tied to this connection."""
    theirs = str(said["provider_account_id"])
    ours = partners(
        db,
        tenant_id=tenant_id,
        installation_id=installation_id,
        kind=ACCOUNT_KIND,
        side="other",
        ids=[theirs],
    ).get(theirs)
    account = None if ours is None else db.get(BankAccount, UUID(ours))
    if account is None or account.tenant_id != tenant_id:
        raise NotTaken("no bank account is tied to this connection")
    if said["currency"] != account.currency_code:
        raise NotTaken("the line is not in the account's currency")
    amount = Decimal(said["amount_minor"]).scaleb(-account.minor_units)
    if amount <= 0:
        raise NotTaken("a line's amount is above zero")
    return FeedLineArgs(
        account_id=account.id,
        transaction_id=str(said["provider_transaction_id"])[:160],
        day=_day(db, tenant_id, str(said["occurred_at"])),
        direction=str(said["direction"]),
        amount=amount,
        currency=account.currency_code,
        narration=str(said.get("narration") or "")[:500],
        bank_reference=str(said.get("bank_reference") or "")[:200],
    )


def _moment(said: str) -> datetime | str:
    """A record's time as a moment; as written where it is none."""
    try:
        return datetime.fromisoformat(said.replace("Z", "+00:00"))
    except ValueError:
        return said


def _says(said: Mapping[str, Any]) -> tuple[Any, ...]:
    """What a record says of its line. A category or a balance that the bank
    fills in later is not asked."""
    words = ("amount_minor", "currency", "direction", "narration", "bank_reference")
    return (
        *(str(said.get(name) or "") for name in words),
        _moment(str(said.get("occurred_at") or "")),
    )


def _said_first(db: Session, record: Any) -> Mapping[str, Any] | None:
    """What this connection said first of the record's transaction, before this
    record came, where its content is still there."""
    inbox = receipts(record.tenant_id)
    mine = db.scalars(
        select(inbox).where(
            inbox.tenant_id == record.tenant_id,
            inbox.installation_id == record.installation_id,
            inbox.provider_event_id == record.provider_event_id,
        )
    ).first()
    if mine is None:
        return None
    theirs = str(record.payload["provider_transaction_id"])
    earlier = db.scalars(
        select(inbox)
        .where(
            inbox.tenant_id == record.tenant_id,
            inbox.installation_id == record.installation_id,
            inbox.capability_binding_id == mine.capability_binding_id,
            sa.or_(
                inbox.provider_event_id == theirs,
                inbox.provider_event_id.startswith(f"{theirs}|", autoescape=True),
            ),
            inbox.received_at < mine.received_at,
        )
        .order_by(inbox.received_at, inbox.id)
    )
    for one in earlier:
        if one.payload_json is not None and not is_redacted(one):
            return one.payload_json
    return None


def _refuse_changed(db: Session, record: Any, args: FeedLineArgs) -> None:
    """A line said again is the line that was said first, or it is shown."""
    held = db.execute(
        select(
            BankStatementLine.direction,
            BankStatementLine.amount,
            BankStatementLine.transaction_date,
        )
        .join(BankStatement, BankStatement.id == BankStatementLine.statement_id)
        .where(
            BankStatementLine.tenant_id == record.tenant_id,
            BankStatement.account_id == args.account_id,
            BankStatementLine.external_ref == f"{FEED_LINE}{args.transaction_id}",
        )
    ).all()
    for direction, amount, day in held:
        if (direction, amount) != (args.direction, args.amount) or abs(
            (day - args.day).days
        ) > 1:
            raise LineChanged("the bank now says this held line differently")
    first = _said_first(db, record)
    if first is not None and _says(first) != _says(record.payload):
        raise LineChanged("the bank said this line differently before")


def queue_line(db: Session, record: Any) -> None:
    """The flow's ``apply``: in the save that takes the record in."""
    from dotmac_durable_timers import enqueue_task

    args = line_of(db, record.tenant_id, record.installation_id, record.payload)
    _refuse_changed(db, record, args)
    enqueue_task(
        db,
        tenant_id=record.tenant_id,
        task=_TASK,
        args=args,
        dedupe_key=f"banking.feed:{args.account_id}:{args.transaction_id}",
    )


def already_held(db: Session, tenant_id: UUID, args: FeedLineArgs) -> bool:
    """This line is held already: under its own feed reference, or a held line
    carries the bank's own reference of it. The day a line was first put on
    stays (D-1904): taken again after the change to the company's day, it may
    work out to the next one."""
    ref = f"{FEED_LINE}{args.transaction_id}"
    found = db.execute(
        select(BankStatementLine.external_ref, BankStatementLine.reference)
        .join(BankStatement, BankStatement.id == BankStatementLine.statement_id)
        .where(
            BankStatementLine.tenant_id == tenant_id,
            BankStatement.account_id == args.account_id,
            BankStatementLine.direction == args.direction,
            BankStatementLine.amount == args.amount,
            BankStatementLine.transaction_date >= args.day - timedelta(days=1),
            BankStatementLine.transaction_date <= args.day + timedelta(days=1),
        )
    ).all()
    return any(
        held == ref or (args.bank_reference and args.bank_reference in (held, theirs))
        for held, theirs in found
    )


def take(ctx: ListContext, args: FeedLineArgs) -> None:
    """Hold one received line as a statement of one line."""
    if already_held(ctx.db, ctx.tenant_id, args):
        return
    ref = f"{FEED_LINE}{args.transaction_id}"
    money = Money.of(args.amount, currency(args.currency))
    value = BankStatementInput(
        account_id=args.account_id,
        statement_ref=ref,
        period_start=args.day,
        period_end=args.day,
        opening_balance=None,
        closing_balance=None,
        source_ref=f"{ref}:{args.account_id}",
        source_version="1",
        evidence_ref=ref,
        lines=(
            StatementLineInput(
                line_number=1,
                transaction_date=args.day,
                direction=StatementLineDirection(args.direction),
                amount=money,
                external_ref=ref,
                description=args.narration or "Line received from the bank",
                reference=args.bank_reference or None,
            ),
        ),
    )
    import_bank_statement(ctx, value, key=Key("job", ref))


def take_feed_line(db: Session, args: FeedLineArgs, context: Any) -> None:
    job = running_job()
    if context.tenant_id is None or job is None:
        raise RuntimeError("this task is started by the job runner only")
    take(
        ListContext(
            db,
            context.tenant_id,
            None,
            job,
            datetime.now(UTC),
            audience=STAFF,
        ),
        args,
    )


BANK_LINES: Final = FlowSpec(
    code="bank_lines",
    label=LocalizedText("banking.flow.bank_lines", "Lines from the bank"),
    # a list that is asked for is declared per connector
    connector_key="mono",
    capability_id=CAPABILITY_ID,
    resource="transactions",
    source_application="",
    apply=queue_line,
    record_kinds=(ACCOUNT_KIND,),
)

module_connected: ModuleManifest = replace(
    module_told,
    dependencies=tuple(
        dict.fromkeys((*module_told.dependencies, "durable_timers", "integration"))
    ),
    works_with=tuple(w for w in module_told.works_with if w != "integration"),
    contributions=(
        *module_told.contributions,
        Contribution(FLOW_POINT, BANK_LINES),
        Contribution(OUTSIDE, Partner("banking", _Outside())),
        Contribution("integration.connection_uses", Partner("banking", _Ties())),
        # who may change a bank account may tie it to its feed
        Contribution(
            OWNERS_POINT, MappingOwner(ACCOUNT_KIND, "banking.account.change")
        ),
    ),
    tasks=(
        *module_told.tasks,
        TaskSpec(
            code="take_feed_line",
            handler="dotmac_banking.statement_feed:take_feed_line",
            args_model=FeedLineArgs,
            safe_to_repeat=True,  # the same line adds nothing
            permissions=("banking.statement.import",),
            description="Hold a line received from the bank.",
        ),
    ),
)

__all__ = [
    "BANK_LINES",
    "CAPABILITY_ID",
    "FeedLineArgs",
    "feed_contract",
    "line_of",
    "module_connected",
    "take",
]
