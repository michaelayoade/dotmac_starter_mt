"""Paying by a provider's reference: ask for one, then learn whether it was paid.

The reference holds what the paying module needs to book. Only the provider's
answer, or a person who says why, makes it paid, and that books once: the
reference is locked and leaves "waiting" in the same save as the booking.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Final, Protocol
from uuid import UUID, uuid4

from dotmac_kernel.audit_record import running_job
from dotmac_kernel.contributions import (
    ContributionError,
    Partner,
    active_contributions,
)
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Tenant
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_models import SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import and_, false, or_, select
from sqlalchemy.orm import Session

from dotmac_payments import service_types
from dotmac_payments.models import PaymentReference
from dotmac_payments.references_provider import provider

SUBJECT_POINT: Final = "payments.reference_subjects"
_OWN: Final = "payments.payment_reference"


def _payer_setting(key: str, label: str, description: str) -> SettingSpec[str]:
    return SettingSpec(
        domain=SettingDomain("payments"),
        key=key,
        value_type=SettingValueType("string"),
        default="",
        label=label,
        description=description,
    )


#: Who the provider is told pays: the organisation, never a person.
PAYER_NAME: Final = _payer_setting(
    "reference_payer_name",
    "Payer's name on payment references",
    "Empty: the organisation's name.",
)
PAYER_EMAIL: Final = _payer_setting(
    "reference_payer_email",
    "Organisation's e-mail on payment references",
    "The organisation's, not a person's.",
)
PAYER_PHONE: Final = _payer_setting(
    "reference_payer_phone",
    "Organisation's phone on payment references",
    "May be left empty.",
)
ASK_MINUTES: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("payments"),
    key="reference_ask_minutes",
    value_type=SettingValueType("integer"),
    default=60,
    min_value=0,
    max_value=10080,
    label="Ask about a waiting payment reference every",
    description="Minutes. 0: only when somebody asks.",
)
WATCH_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("payments"),
    key="reference_watch_days",
    value_type=SettingValueType("integer"),
    default=30,
    min_value=0,
    max_value=365,
    label="Keep asking about a cancelled payment reference for",
    description="Days.",
)
register_specs((ASK_MINUTES, WATCH_DAYS, PAYER_NAME, PAYER_EMAIL, PAYER_PHONE))


class Subject(Protocol):
    """A module whose records are paid by reference."""

    kind: str

    def paid(self, ctx: ListContext, row: Any, on: date) -> str | None:
        """Book it. Runs in the same save that marks the reference paid. What
        is returned is a note for staff."""
        ...

    # A subject may also say, each optional:
    #   ``seen_by``  the right without which its rows are not shown;
    #   ``owed(ctx)`` choices to ask a reference for, on the payments' own form;
    #   ``accounts(ctx)`` the bank accounts the money can be said to leave from;
    #   ``wanted(ctx, choice, amount, bank_account_id)`` what to ask for one.


def _subject(kind: str) -> Subject:
    try:
        entries = active_contributions(SUBJECT_POINT)
    except ContributionError:
        entries = ()
    for entry in entries:
        if isinstance(entry, Partner) and entry.target.kind == kind:  # type: ignore[attr-defined]
            return entry.target  # type: ignore[return-value]
    raise ConflictError("Nothing here books this payment.", code="blocked")


def _subjects() -> list[Any]:
    try:
        entries = active_contributions(SUBJECT_POINT)
    except ContributionError:
        return []
    return [e.target for e in entries if isinstance(e, Partner)]


def hidden_from(viewer: Viewer) -> Any:
    """The rows a viewer sees: those of a subject that is here to say who may,
    and whose right they hold. A module that is away shows none of its rows."""
    kinds = [
        subject.kind
        for subject in _subjects()
        if (right := getattr(subject, "seen_by", None)) is None or viewer.holds(right)
    ]
    return PaymentReference.subject_kind.in_(kinds) if kinds else false()


def owed_choices(ctx: ListContext) -> list[tuple[str, str]]:
    return [
        (f"{subject.kind} {choice}", label)
        for subject in _subjects()
        if hasattr(subject, "owed")
        for choice, label in subject.owed(ctx)
    ]


def account_choices(ctx: ListContext) -> list[tuple[str, str]]:
    found: dict[str, str] = {}
    for subject in _subjects():
        if hasattr(subject, "accounts"):
            found.update(dict(subject.accounts(ctx)))
    return list(found.items())


def create(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """ "Get a reference to pay", for whatever a subject says is owed."""
    held = ctx.db.get(PaymentReference, record_id)
    if held is not None and held.tenant_id == ctx.tenant_id:
        return record_id  # the same press again
    kind, _, choice = str(values.get("owed") or "").partition(" ")
    subject: Any = next(
        (s for s in _subjects() if s.kind == kind and hasattr(s, "wanted")), None
    )
    if subject is None or not choice:
        raise BadRequestError("Choose what is paid.")
    try:
        amount = Decimal(str(values.get("paying")))
        account = UUID(str(values.get("paid_from")))
    except (InvalidOperation, ValueError):
        raise BadRequestError("Say the amount and the bank account.") from None
    wanted = Wanted(
        subject_kind=kind,
        service_type=str(values.get("service_type") or ""),
        **subject.wanted(ctx, choice, amount, account),
    )
    got = str(values.get("got") or "").strip()
    return make(ctx, wanted, record_id, got)


@dataclass(frozen=True)
class Wanted:
    subject_kind: str
    subject_id: UUID
    title: str
    detail: Mapping[str, str]
    amount: Decimal
    currency: str
    minor_units: int
    #: The chosen row of the list of service types.
    service_type: str
    #: The words the provider is given; empty: the title.
    outward: str = ""


def waiting(
    db: Session, tenant_id: UUID, kind: str, subject_ids: list[UUID]
) -> list[Any]:
    """References not yet booked: waiting, or paid and not in the books."""
    return list(
        db.scalars(
            select(PaymentReference).where(
                PaymentReference.tenant_id == tenant_id,
                PaymentReference.subject_kind == kind,
                PaymentReference.subject_id.in_(subject_ids),
                or_(
                    PaymentReference.status == "waiting",
                    and_(
                        PaymentReference.status == "paid",
                        PaymentReference.booked_at.is_(None),
                    ),
                ),
            )
        )
    )


def _payer(ctx: ListContext) -> tuple[str, str, str]:
    def said(spec: SettingSpec[str]) -> str:
        return str(resolve(ctx.db, spec, tenant_id=ctx.tenant_id) or "").strip()

    name = said(PAYER_NAME)
    if not name:
        tenant = ctx.db.get(Tenant, ctx.tenant_id)
        name = tenant.name if tenant is not None else ""
    email = said(PAYER_EMAIL)
    if not (name and email):
        raise ConflictError(
            "Enter the organisation's e-mail for payment references in the "
            "settings of Payments.",
            code="blocked",
        )
    return name, email, said(PAYER_PHONE)


#: In ``detail``: got outside, so booked only on a person's word.
_GOT: Final = "got_outside"


def _not_held_yet(ctx: ListContext, number: str) -> None:
    """One reference is one payment: a number already here is not tied again."""
    held = ctx.db.scalar(
        select(PaymentReference.id)
        .where(
            PaymentReference.tenant_id == ctx.tenant_id,
            PaymentReference.number == number,
        )
        .limit(1)
    )
    if held is not None:
        raise ConflictError("That reference is here already.", code="blocked")


def _integrator() -> tuple[Any, Any]:
    """The integrator's checks and payment calls, as ``integration_link`` hands
    them over. Where the integrator is left out or off, nothing is asked and
    nothing waiting is ended."""
    return provider().parts()


def make(
    ctx: ListContext,
    wanted: Wanted,
    reference_id: UUID | None = None,
    got: str = "",
) -> UUID:
    """Ask the provider, through the integrator, for a reference; or keep one
    ``got`` outside, to be asked about and booked like any other."""
    calls = _integrator()[1]

    if len(got) > 64:
        raise BadRequestError("That is too long for a reference.")
    if not wanted.service_type:
        raise BadRequestError("Choose the service type.")
    service_type_id = service_types.number_of(ctx, wanted.service_type)
    issuer, live = _issuer(ctx)
    asked_at = _fits(ctx, issuer, live)
    reference_id = reference_id or uuid4()
    order_id = reference_id.hex
    delivery = None
    if got:
        _not_held_yet(ctx, got)
    else:
        payer_name, payer_email, payer_phone = _payer(ctx)
    try:
        if not got:
            delivery = calls.request_reference(
                ctx.db,
                tenant_id=ctx.tenant_id,
                order_id=order_id,
                amount=wanted.amount,
                currency=wanted.currency,
                minor_units=wanted.minor_units,
                service_type_id=service_type_id,
                payer_name=payer_name,
                payer_email=payer_email,
                payer_phone=payer_phone,
                description=(wanted.outward or wanted.title)[:200],
            )
    except calls.PaymentRefused as exc:
        raise ConflictError(str(exc), code="blocked") from exc
    ctx.db.add(
        PaymentReference(
            issued_by_connection_id=issuer,
            connection_id=asked_at,
            account_mark=_mark(ctx, asked_at),
            live=live,
            id=reference_id,
            tenant_id=ctx.tenant_id,
            subject_kind=wanted.subject_kind,
            subject_id=wanted.subject_id,
            title=wanted.title[:200],
            detail={
                **wanted.detail,
                "service_type_id": service_type_id,
                **({_GOT: "yes"} if got else {}),
            },
            amount=wanted.amount,
            currency_code=wanted.currency,
            order_id=order_id,
            delivery_id=delivery,
            number=got or None,
            status="waiting",
            asked_by_id=UUID(ctx.actor_id),
            asked_at=ctx.now,
        )
    )
    ctx.db.flush()
    return reference_id


def _locked(ctx: ListContext, record_id: UUID | str) -> Any:
    row = ctx.db.scalar(
        select(PaymentReference)
        .where(
            PaymentReference.tenant_id == ctx.tenant_id,
            PaymentReference.id == UUID(str(record_id)),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise NotFoundError("There is no such reference.")
    return row


def _book(ctx: ListContext, row: Any, on: date) -> None:
    subject = _subject(row.subject_kind)
    note = subject.paid(ctx, row, on)
    row.note = note[:500] if note else None
    row.booked_at, row.not_booked = ctx.now, None
    ctx.db.flush()


def said_paid(answer: Mapping[str, Any]) -> bool:
    """The connector says paid, in live money. Test money pays nothing."""
    return answer.get("state") == "paid" and answer.get("live") is True


def said_amount(answer: Mapping[str, Any]) -> Decimal | None:
    try:
        return Decimal(str(answer.get("amount")))
    except InvalidOperation:
        return None


def said_day(answer: Mapping[str, Any]) -> date | None:
    try:
        return date.fromisoformat(str(answer.get("paid_on"))[:10])
    except ValueError:
        return None


def keep_paid(row: Any, answer: Mapping[str, Any]) -> None:
    """The provider says paid: that is kept whatever the books can do with it."""
    row.status = "paid"
    row.paid_on = said_day(answer)
    found = said_amount(answer)
    money = str(answer.get("currency") or "")
    row.amount_differs = found != row.amount or money != row.currency_code
    if row.amount_differs:
        row.not_booked = f"Paid, other amount: {found} {money}. Record it by hand."
    elif row.paid_on is None:
        row.not_booked = "The provider named no day: say which day it was paid."
    elif row.detail.get(_GOT):
        # it may be somebody else's payment: a person says it is ours
        row.not_booked = (
            f"Got outside. The provider says: paid {found} {money} on "
            f"{row.paid_on.isoformat()}; it does not say for what. If it is ours, "
            "press It was paid."
        )


def _issuer(ctx: ListContext) -> tuple[UUID | None, bool | None]:
    calls = _integrator()[1]

    found = calls.reference_connection(ctx.db, tenant_id=ctx.tenant_id)
    return (None, None) if found is None else found


def _fits(ctx: ListContext, issuer: UUID | None, live: bool | None) -> UUID | None:
    """The connection chosen for asking, if it can speak for the account that
    gave the reference: that connection itself, or one that names the same
    account in the same money. Another account is never asked: its "not there"
    says nothing."""
    calls = _integrator()[1]

    chosen = calls.status_connection(ctx.db, tenant_id=ctx.tenant_id)
    if chosen is None or issuer is None or live is None:
        return None
    if chosen == issuer:
        return chosen
    _, mode = calls.connection_facts(
        ctx.db, tenant_id=ctx.tenant_id, connection_id=chosen
    )
    account = calls.account_named(ctx.db, tenant_id=ctx.tenant_id, connection_id=issuer)
    named = calls.account_named(ctx.db, tenant_id=ctx.tenant_id, connection_id=chosen)
    return chosen if mode is live and account and account == named else None


def _mark(ctx: ListContext, connection_id: UUID | None) -> str | None:
    calls = _integrator()[1]

    if connection_id is None:
        return None
    return calls.account_mark(
        ctx.db, tenant_id=ctx.tenant_id, connection_id=connection_id
    )


def _asked_of(ctx: ListContext, row: Any) -> UUID | None:
    """The connection this reference is asked at; once found, it stays."""
    if row.connection_id is None:
        row.connection_id = _fits(ctx, row.issued_by_connection_id, row.live)
        row.account_mark = _mark(ctx, row.connection_id)
    return row.connection_id


def _same_account(ctx: ListContext, row: Any) -> bool:
    """The asking connection still speaks for the account it did."""
    return row.account_mark is not None and row.account_mark == _mark(
        ctx, row.connection_id
    )


def _silent(ctx: ListContext, row: Any) -> bool:
    """Its connection is off, or the last question about it wasn't answered."""
    checks, calls = _integrator()

    connection_id = _asked_of(ctx, row) if row.number else row.issued_by_connection_id
    if connection_id is None:
        return False
    if not calls.connection_on(
        ctx.db, tenant_id=ctx.tenant_id, connection_id=connection_id
    ):
        return True
    if not row.number:
        return False
    last = checks.check_of(
        ctx.db,
        tenant_id=ctx.tenant_id,
        capability_id=calls.REFERENCE_STATUS,
        subject=checks.Subject(_OWN, str(row.id), "number"),
        number=row.number,
    )
    return last is not None and last.status in (checks.WAITING, checks.NOT_CHECKED)


def _ask(ctx: ListContext, row: Any) -> None:
    checks, calls = _integrator()

    connection_id = _asked_of(ctx, row)
    row.last_asked_at = ctx.now
    if connection_id is None:
        return
    checks.ask(
        ctx.db,
        tenant_id=ctx.tenant_id,
        capability_id=calls.REFERENCE_STATUS,
        subject=checks.Subject(_OWN, str(row.id), "number"),
        number=row.number,
        asked_by=checks.SCHEDULE if running_job() else UUID(ctx.actor_id),
        connection_id=connection_id,
    )


def check(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    """Take what has arrived: the reference, then the provider's answer about
    it; ask again where it says nothing new. Nothing is booked here: a job
    with the right to book does that."""
    with conflict_savepoint(ctx.db):
        row = _locked(ctx, record_id)
        if row.status == "paid":
            return
        checks, calls = _integrator()  # nobody to ask: it stays as it is
        if not row.number:
            state, number = calls.reference_issued(
                ctx.db, tenant_id=ctx.tenant_id, delivery_id=row.delivery_id
            )
            if state == "ready":
                row.number = number
            elif state == "failed" and row.status == "waiting":
                row.status = "failed"
            ctx.db.flush()
            if not row.number:
                return
        last = checks.check_of(
            ctx.db,
            tenant_id=ctx.tenant_id,
            capability_id=calls.REFERENCE_STATUS,
            subject=checks.Subject(_OWN, str(row.id), "number"),
            number=row.number,
        )
        # only the answer of the connection the reference belongs to counts
        if last is not None and last.installation_id != _asked_of(ctx, row):
            last = None
        if last is not None and last.id != row.check_id:
            if last.status == checks.WAITING:
                return
            row.check_id = last.id
            if last.status == checks.ANSWERED:
                answer = last.answer or {}
                if said_paid(answer):
                    keep_paid(row, answer)
                    ctx.db.flush()
                    return
                wanted = row.cancel_asked_at
                if row.status == "waiting" and wanted and last.asked_at >= wanted:
                    if not _same_account(ctx, row):
                        row.note = (
                            "The connection's account changed since this was "
                            "asked for: cancel it with the reason and who said so."
                        )
                        ctx.db.flush()
                        return
                    expired = row.detail.get(_ENDS) == "expired"
                    row.status = "expired" if expired else "cancelled"
                    row.cancelled_at = ctx.now
                    ctx.db.flush()
                    return
        _ask(ctx, row)
        ctx.db.flush()


#: In ``detail``: how a reference being closed is to be closed.
_ENDS: Final = "ends_as"


def cancel(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    """The provider is asked first; the answer "not paid" cancels it. Where it
    can't answer (never a number, its connection off, the last question
    unanswered), a person's reason and who said so end it."""
    _end(
        ctx,
        record_id,
        "cancelled",
        why=str(values.get("why") or "").strip(),
        said_by=str(values.get("said_by") or "").strip(),
    )


def expire(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    """The reference can't be paid any more. Asked first, as for cancelling."""
    _end(ctx, record_id, "expired")


def _unanswered(ctx: ListContext, row: Any) -> bool:
    calls = _integrator()[1]

    return (
        not row.number
        and calls.reference_issued(
            ctx.db, tenant_id=ctx.tenant_id, delivery_id=row.delivery_id
        )[0]
        == "unknown"
    )


def _end(
    ctx: ListContext, record_id: str, how: str, *, why: str = "", said_by: str = ""
) -> None:
    with conflict_savepoint(ctx.db):
        row = _locked(ctx, record_id)
        if row.status != "waiting":
            raise ConflictError(
                "Only a waiting reference is cancelled or expired.", code="blocked"
            )
        # no connection of its account to ask: only a person's word ends it
        unanswered = _unanswered(ctx, row) or bool(
            row.number and (_asked_of(ctx, row) is None or not _same_account(ctx, row))
        )
        # a person who says why and who said so doesn't wait for one that is
        # off or silent; money that does come is still asked about and booked
        by_word = unanswered or bool(why and said_by and _silent(ctx, row))
        if unanswered and not (why and said_by):
            raise ConflictError(
                "The provider can't be asked about this one. Cancel it with the "
                "reason and who said so.",
                code="blocked",
            )
        row.cancel_asked_at = ctx.now
        row.detail = {**row.detail, _ENDS: how}
        if by_word:
            row.detail = {**row.detail, "why": why[:400], "said_by": said_by[:200]}
            row.status, row.cancelled_at = "cancelled", ctx.now
        ctx.db.flush()
        if row.number:
            _ask(ctx, row)
            ctx.db.flush()


def due(db: Session, tenant_id: UUID, kind: str, now: datetime) -> list[UUID]:
    """What a job should look at: paid ones not yet booked first, then waiting
    ones, and cancelled ones for as long as they are still watched."""
    mine = (
        PaymentReference.tenant_id == tenant_id,
        PaymentReference.subject_kind == kind,
    )
    ids = list(
        db.scalars(
            select(PaymentReference.id).where(
                *mine,
                PaymentReference.status == "paid",
                PaymentReference.booked_at.is_(None),
                PaymentReference.not_booked.is_(None),
            )
        )
    )
    every = resolve(db, ASK_MINUTES, tenant_id=tenant_id)
    if not every:
        return ids
    watched = now - timedelta(days=resolve(db, WATCH_DAYS, tenant_id=tenant_id))
    return ids + list(
        db.scalars(
            select(PaymentReference.id).where(
                *mine,
                or_(
                    PaymentReference.status == "waiting",
                    and_(
                        PaymentReference.status.in_(("cancelled", "expired")),
                        PaymentReference.cancelled_at >= watched,
                    ),
                ),
                or_(
                    PaymentReference.last_asked_at.is_(None),
                    PaymentReference.last_asked_at <= now - timedelta(minutes=every),
                ),
            )
        )
    )


def _to_book(row: Any) -> bool:
    return row.status == "paid" and row.booked_at is None and row.not_booked is None


def work(ctx: ListContext, reference_id: UUID) -> bool:
    """A job's step on one reference: ask. True where it now waits to be
    booked, which is a save of its own."""
    row = _locked(ctx, str(reference_id))
    if row.status != "paid":
        check(ctx, str(reference_id), {})
    return _to_book(row)


def book(ctx: ListContext, reference_id: UUID) -> None:
    """Book one paid reference; what the books refuse is kept beside it."""
    row = _locked(ctx, str(reference_id))
    if not _to_book(row):
        return
    assert row.paid_on is not None
    try:
        with conflict_savepoint(ctx.db):
            _book(ctx, row, row.paid_on)
    except (BadRequestError, ConflictError, ForbiddenError, NotFoundError) as exc:
        row.not_booked = str(exc)[:500]
        ctx.db.flush()


def mark_paid(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    """A person, with why: says a waiting one was paid, or books a paid one
    the books could not take."""
    why = str(values.get("why") or "").strip()
    if not why:
        raise BadRequestError("Say why.")
    with conflict_savepoint(ctx.db):
        row = _locked(ctx, record_id)
        if row.booked_at is not None:
            raise ConflictError("It is already booked.", code="blocked")
        if row.amount_differs:
            raise ConflictError(
                "The provider names another amount: record it by hand.",
                code="blocked",
            )
        said = values.get("day") or row.paid_on
        if not said:  # the day of money is never taken to be today
            raise BadRequestError("Say which day it was paid.")
        on = said if isinstance(said, date) else date.fromisoformat(str(said))
        row.status, row.paid_on, row.paid_reason = "paid", on, why[:500]
        # the account asked with the reference can be corrected here
        if account := str(values.get("paid_from") or ""):
            row.detail = {**row.detail, "bank_account": account}
        ctx.db.flush()
        _book(ctx, row, on)


def recorded_by_hand(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> None:
    """Paid, and the payment was recorded outside this reference (another
    amount, say): a person says as what and why. Nothing is booked here."""
    why = str(values.get("why") or "").strip()
    held_as = str(values.get("recorded_as") or "").strip()
    if not (why and held_as):
        raise BadRequestError("Say the payment it was recorded as, and why.")
    with conflict_savepoint(ctx.db):
        row = _locked(ctx, record_id)
        if row.status != "paid" or row.booked_at is not None:
            raise ConflictError(
                "Only a paid reference that is not booked.", code="blocked"
            )
        if not (row.amount_differs or row.not_booked):
            raise ConflictError("It is still to be booked.", code="blocked")
        row.booked_at, row.not_booked = ctx.now, None
        row.paid_reason = why[:500]
        row.note = f"Recorded by hand as {held_as}"[:500]
        ctx.db.flush()


class _Keeper:
    """What tax and payroll ask: references, and what is still waiting."""

    def make(self, ctx: ListContext, **wanted: Any) -> UUID:
        return make(ctx, Wanted(**wanted))

    def waiting(
        self, db: Session, tenant_id: UUID, kind: str, subject_ids: list[UUID]
    ) -> list[Any]:
        return waiting(db, tenant_id, kind, subject_ids)

    def service_types(self, ctx: ListContext) -> list[tuple[str, str]]:
        return service_types.choices(ctx)

    def due(self, db: Session, tenant_id: UUID, kind: str, now: Any) -> list[UUID]:
        return due(db, tenant_id, kind, now)

    def work(self, ctx: ListContext, reference_id: UUID) -> bool:
        return work(ctx, reference_id)

    def book(self, ctx: ListContext, reference_id: UUID) -> None:
        book(ctx, reference_id)


FOR_TAX: Final = Partner("payments_references", _Keeper())
FOR_PAYROLL: Final = Partner("payments_references_for_payroll", _Keeper())


__all__ = [
    "FOR_PAYROLL",
    "FOR_TAX",
    "PAYER_EMAIL",
    "PAYER_NAME",
    "PAYER_PHONE",
    "account_choices",
    "create",
    "expire",
    "hidden_from",
    "owed_choices",
    "SUBJECT_POINT",
    "Subject",
    "Wanted",
    "book",
    "cancel",
    "check",
    "make",
    "mark_paid",
    "recorded_by_hand",
    "keep_paid",
    "said_paid",
    "waiting",
    "work",
]
