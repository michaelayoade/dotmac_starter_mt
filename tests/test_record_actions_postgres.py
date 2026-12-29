"""Actions from a record's definition and the one reversal rule, on made-up
documents and a made-up ledger. The ledger must end at 0."""

from __future__ import annotations

import enum
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from dotmac_kernel import booking, command_guard, commands, record_actions
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.audit_record import UnrecordedWriteError, acting, job_run
from dotmac_kernel.booking import Booking, Entry, LedgerRefusal, Line
from dotmac_kernel.command_guard import UnguardedWriteError
from dotmac_kernel.commands import Key
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Record,
    action,
    amount,
    choice,
    currency,
    kind,
    link,
    none,
    reverse,
    steps,
)
from dotmac_kernel.exceptions import BadRequestError, ConflictError, ForbiddenError
from dotmac_kernel.modules import ModuleManifest, MoneyTable
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    PermissionSpec,
    active_permissions,
    install_permissions,
)
from dotmac_kernel.record_actions import (
    Later,
    LaterFirst,
    Step,
    actions_of,
    carry_out,
    names_of,
    offers,
)
from dotmac_kernel.testing.commands import Actor, tenant_session, together
from sqlalchemy import create_engine, insert, select, text, update
from sqlalchemy.orm import Mapped, Session

from tests.test_command_kit_postgres import (
    SCHEMA,
    _keeper,
    database,  # noqa: F401 -- the fixture
)

_DAY = date(2026, 12, 26)
_CLOSED = date(2026, 11, 30)
_DEBTORS, _SALES, _BANK = (uuid.UUID(int=n) for n in (1, 2, 3))


class State(enum.StrEnum):
    DRAFT = "draft"
    POSTED = "posted"
    REVERSED = "reversed"


def _lifecycle(prefix: str) -> Any:
    post = action(
        "post", "Post", right=f"{prefix}.post", from_states=["draft"], to="posted"
    )
    back = reverse(right=f"{prefix}.reverse", from_states=["posted"], to="reversed")
    return steps("state", start="draft", actions=[post, back])


class Invoice(Record):
    __tablename__ = "kt_invoices"
    __table_args__ = {"schema": SCHEMA}  # noqa: RUF012
    __kind__ = kind(
        "kt_invoice",
        "Invoice",
        read="kittoy.invoice.read",
        change="kittoy.invoice.change",
        lifecycle=_lifecycle("kittoy.invoice"),
        sees=EVERYONE_WITH_THE_RIGHT,
    )
    state: Mapped[State] = choice("State", State, default=State.DRAFT)
    unit: Mapped[str] = currency("Currency")
    total: Mapped[Decimal] = amount("Total", currency="unit")
    paid: Mapped[Decimal] = amount("Paid", currency="unit")


class Payment(Record):
    __tablename__ = "kt_payments"
    __table_args__ = {"schema": SCHEMA}  # noqa: RUF012
    __kind__ = kind(
        "kt_payment",
        "Payment",
        read="kittoy.payment.read",
        change="kittoy.payment.change",
        lifecycle=_lifecycle("kittoy.payment"),
        sees=EVERYONE_WITH_THE_RIGHT,
    )
    state: Mapped[State] = choice("State", State, default=State.DRAFT)
    invoice_id: Mapped[uuid.UUID] = link("kt_invoice", "Invoice")
    unit: Mapped[str] = currency("Currency")
    total: Mapped[Decimal] = amount("Total", currency="unit")


class InvoiceLine(Record):
    __tablename__ = "kt_invoice_lines"
    __table_args__ = {"schema": SCHEMA}  # noqa: RUF012
    __kind__ = kind(
        "kt_invoice_line",
        "Invoice line",
        read="kittoy.invoice.read",
        change="kittoy.invoice.change",
        lifecycle=none("A line moves with its invoice."),
        sees=THROUGH_PARENT,
        parent="invoice_id",
    )
    invoice_id: Mapped[uuid.UUID] = link("kt_invoice", "Invoice")
    unit: Mapped[str] = currency("Currency")
    total: Mapped[Decimal] = amount("Total", currency="unit")


_NAMES = (*names_of("kittoy", Invoice), *names_of("kittoy", Payment))
_RIGHTS = tuple(
    f"kittoy.{what}.{how}"
    for what in ("invoice", "payment")
    for how in ("read", "change", "post", "reverse")
)
MODULE = ModuleManifest(
    code="kittoy",
    version="1",
    short_code="kittoy",
    migration_prefix="kt",
    migration_branch="kittoy",
    tables=("kt_invoices", "kt_payments", "kt_invoice_lines"),
    lock_order=("kt_invoices", "kt_payments"),
    money_tables=(
        MoneyTable("kt_invoices", "open", writers=("the test",), kind="money"),
        MoneyTable("kt_payments", "open", writers=("the test",), kind="money"),
    ),
    commands=_NAMES,
    audit_actions=_NAMES,
    permissions=tuple(
        PermissionSpec(code=code, description=code, default_roles=("keeper",))
        for code in _RIGHTS
    ),
)


def _entry(debit: uuid.UUID, credit: uuid.UUID):
    def make(locked: Any, value: Any, record: Any) -> Entry:
        lines = (
            Line(debit, debit=record.total),
            Line(credit, credit=record.total),
        )
        return Entry(_DAY, record.unit, lines)

    return make


def _invoice_of(db: Session, tenant_id: uuid.UUID, payment_id: uuid.UUID):
    found = db.scalar(
        select(Payment.invoice_id).where(
            Payment.tenant_id == tenant_id, Payment.id == payment_id
        )
    )
    return {Invoice: [found]}


def _payments_of(db: Session, tenant_id: uuid.UUID, invoice_id: uuid.UUID):
    found = db.scalars(
        select(Payment.id).where(
            Payment.tenant_id == tenant_id, Payment.invoice_id == invoice_id
        )
    ).all()
    return {Payment: found}


def _pay(locked, payment, value, now):
    invoice = locked.one(Invoice)
    if invoice.state != State.POSTED:
        raise ConflictError("The invoice is not posted.", code="wrong_state")
    invoice.paid = invoice.paid + payment.total
    return []


def _unpay(locked, payment, value, now):
    invoice = locked.one(Invoice)
    invoice.paid = invoice.paid - payment.total
    return []


def _standing_payments(locked, invoice):
    return [
        Later(f"payment of {p.total}", "kt_payment", p.id)
        for p in locked.all(Payment)
        if p.state == State.POSTED
    ]


def _payment_post(may_wait: bool = False) -> Step:
    return Step(
        writes=(Invoice,),
        also=_invoice_of,
        rule=_pay,
        booking=Booking(
            "kt_payment", entry=_entry(_BANK, _DEBTORS), may_wait=may_wait
        ),
    )


_PAYMENT_BACK = Step(writes=(Invoice,), also=_invoice_of, rule=_unpay)


def _wire(payment_post: Step | None = None, payment_back: Step | None = None):
    actions_of(
        Invoice,
        module=MODULE,
        steps={
            "post": Step(
                booking=Booking("kt_invoice", entry=_entry(_DEBTORS, _SALES))
            ),
            "reverse": Step(also=_payments_of, later=_standing_payments),
        },
    )
    actions_of(
        Payment,
        module=MODULE,
        steps={
            "post": payment_post or _payment_post(),
            "reverse": payment_back or _PAYMENT_BACK,
        },
    )


class MadeUpLedger:
    """A table of signed amounts. Debit is above zero."""

    closed_until = _CLOSED

    def book(self, db, *, tenant_id, owner, kind, document_id, entry, actor_id):
        ref = uuid.uuid4()
        for line in entry.lines:
            sum_ = line.debit - line.credit
            self._add(db, (tenant_id, ref, kind, document_id), line.account_id, sum_)
        return str(ref)

    def reverse(
        self, db, *, tenant_id, owner, kind, document_id, day, reason, actor_id
    ):
        if day <= self.closed_until:
            raise LedgerRefusal("That month is closed.")
        standing = self.booked(
            db,
            tenant_id=tenant_id,
            owner=owner,
            kind=kind,
            document_id=document_id,
        )
        if standing is None:
            return None
        ref = uuid.uuid4()
        lines = db.execute(
            text(
                f"SELECT account, amount FROM {SCHEMA}.kt_ledger "  # noqa: S608
                "WHERE entry = :e"
            ),
            {"e": standing},
        ).all()
        about = (tenant_id, ref, kind, document_id)
        for account, sum_ in lines:
            self._add(db, about, account, -sum_, standing)
        return str(ref)

    def not_booked(self, db, *, tenant_id, owner, kind, document_id, **said):
        self.refused = (document_id, said["reason"])

    def booked(self, db, *, tenant_id, owner, kind, document_id):
        found = db.execute(
            text(
                f"SELECT DISTINCT entry FROM {SCHEMA}.kt_ledger o "  # noqa: S608
                "WHERE tenant_id = :t AND kind = :k AND document = :d "
                "AND reverses IS NULL AND NOT EXISTS (SELECT 1 FROM "
                f"{SCHEMA}.kt_ledger r WHERE r.reverses = o.entry)"
            ),
            {"t": tenant_id, "k": kind, "d": document_id},
        ).scalar()
        return None if found is None else str(found)

    def _add(self, db, about, account, sum_, reverses=None):
        tenant_id, ref, kind, document_id = about
        db.execute(
            text(
                f"INSERT INTO {SCHEMA}.kt_ledger "  # noqa: S608
                "VALUES (:t, :e, :k, :d, :a, :s, :r)"
            ),
            {
                "t": tenant_id,
                "e": ref,
                "k": kind,
                "d": document_id,
                "a": account,
                "s": sum_,
                "r": reverses,
            },
        )


@pytest.fixture(scope="module")
def tables(database) -> tuple[str, str]:
    owner_url, app_url = database
    owner = create_engine(owner_url)
    with owner.begin() as connection:
        Invoice.__table__.create(connection)
        Payment.__table__.create(connection)
        InvoiceLine.__table__.create(connection)
        connection.execute(
            text(
                f"CREATE TABLE {SCHEMA}.kt_ledger (tenant_id uuid, entry uuid, "
                "kind text, document uuid, account uuid, amount numeric(20,2), "
                "reverses uuid)"
            )
        )
        for table in (
            "kt_invoices",
            "kt_payments",
            "kt_invoice_lines",
            "kt_ledger",
        ):
            connection.execute(text(f"GRANT ALL ON {SCHEMA}.{table} TO app_user"))
    owner.dispose()
    return owner_url, app_url


@dataclass
class Books:
    actor: Actor
    owner: Any

    def make(self, model, **values) -> uuid.UUID:
        record_id = uuid.uuid4()
        with tenant_session(self.actor.engine, self.actor.tenant_id) as db:
            self.actor.sign_in(db)
            db.add(
                model(
                    id=record_id,
                    tenant_id=self.actor.tenant_id,
                    unit="NGN",
                    **values,
                )
            )
        return record_id

    def invoice(self, total="100.00") -> uuid.UUID:
        return self.make(Invoice, total=Decimal(total), paid=Decimal(0))

    def payment(self, invoice_id, total="100.00") -> uuid.UUID:
        return self.make(Payment, invoice_id=invoice_id, total=Decimal(total))

    def do(self, model, code, record_id, key=None, **said):
        with tenant_session(self.actor.engine, self.actor.tenant_id) as db:
            self.actor.sign_in(db)
            return carry_out(
                self.actor.context(db),
                model,
                code,
                record_id,
                key=key or Key("form", uuid.uuid4().hex),
                **said,
            )

    def undo(self, model, record_id, day=_DAY, reason="entered twice"):
        return self.do(model, "reverse", record_id, day=day, reason=reason)

    def balances(self) -> dict[uuid.UUID, Decimal]:
        with self.owner.connect() as connection:
            return dict(
                connection.execute(
                    text(
                        f"SELECT account, sum(amount) FROM {SCHEMA}.kt_ledger "  # noqa: S608
                        "WHERE tenant_id = :t GROUP BY account"
                    ),
                    {"t": self.actor.tenant_id},
                ).all()
            )

    def read(self, model, record_id):
        with Session(self.owner) as db:
            return db.get(model, record_id)


@pytest.fixture
def books(tables, monkeypatch) -> Iterator[Books]:
    owner_url, app_url = tables
    owner, engine = create_engine(owner_url), create_engine(app_url)
    monkeypatch.setattr(commands, "_rank", lambda module: 900)
    monkeypatch.setattr(record_actions, "_WIRED", {})
    install_audit_actions(AuditActionRegistry.from_manifests([MODULE]))
    catalogue = active_permissions()
    install_permissions(PermissionCatalogue.from_manifests([MODULE]))
    command_guard.guard([MODULE])
    booking.bind_ledger(MadeUpLedger())
    _wire()
    tenant_id = uuid.uuid4()
    with owner.begin() as connection:
        connection.execute(
            text("INSERT INTO public.tenants (id, slug, name) VALUES (:i, :s, 'T')"),
            {"i": tenant_id, "s": f"t-{tenant_id.hex[:10]}"},
        )
    person = _keeper(owner, tenant_id, "keeper")
    try:
        yield Books(Actor(engine, tenant_id, str(person), frozenset(_RIGHTS)), owner)
    finally:
        booking.bind_ledger(None)
        install_permissions(catalogue)
        engine.dispose()
        owner.dispose()


def _posted_and_paid(books: Books) -> tuple[uuid.UUID, uuid.UUID]:
    invoice = books.invoice()
    books.do(Invoice, "post", invoice)
    payment = books.payment(invoice)
    books.do(Payment, "post", payment)
    return invoice, payment


def test_later_things_first_and_the_ledger_ends_at_nothing(books) -> None:
    invoice, payment = _posted_and_paid(books)
    with pytest.raises(LaterFirst, match="payment of 100"):
        books.undo(Invoice, invoice)
    assert books.undo(Payment, payment).in_books is False
    assert books.read(Invoice, invoice).paid == 0
    answer = books.undo(Invoice, invoice)
    assert (answer.outcome, answer.state, answer.in_books) == (
        "done",
        "reversed",
        False,
    )
    assert set(books.balances().values()) == {Decimal(0)}


def test_a_document_is_locked_with_its_lines(books) -> None:
    invoice = books.invoice()
    line = books.make(InvoiceLine, invoice_id=invoice, total=Decimal("100"))
    seen: list[uuid.UUID] = []

    def look(locked, record):
        seen.extend(row.id for row in locked.all(InvoiceLine))
        return None

    actions_of(Invoice, module=MODULE, steps={"post": Step(blocked=look)})
    books.do(Invoice, "post", invoice)
    assert seen == [line]


def test_reversed_once(books) -> None:
    invoice = books.invoice()
    books.do(Invoice, "post", invoice)
    assert books.undo(Invoice, invoice).outcome == "done"
    assert books.undo(Invoice, invoice).outcome == "already_done"
    assert set(books.balances().values()) == {Decimal(0)}


def test_two_people_reversing_at_once(books) -> None:
    _, payment = _posted_and_paid(books)
    one, two, waited = together(
        lambda: books.undo(Payment, payment), lambda: books.undo(Payment, payment)
    )
    assert waited, "did not wait"
    assert [one.result().outcome, two.result().outcome] == ["done", "already_done"]
    assert books.balances()[_BANK] == 0


def test_paying_while_the_invoice_is_reversed(books) -> None:
    invoice = books.invoice()
    books.do(Invoice, "post", invoice)
    payment = books.payment(invoice)
    one, two, waited = together(
        lambda: books.undo(Invoice, invoice),
        lambda: books.do(Payment, "post", payment),
    )
    assert waited, "did not wait"
    assert one.result().outcome == "done"
    assert getattr(two.error, "code", None) == "wrong_state"
    assert set(books.balances().values()) == {Decimal(0)}


def test_a_closed_month_takes_nothing_back(books) -> None:
    invoice, payment = _posted_and_paid(books)
    with pytest.raises(LedgerRefusal):
        books.undo(Payment, payment, day=_CLOSED)
    assert books.read(Payment, payment).state == State.POSTED
    assert books.read(Invoice, invoice).paid == Decimal("100")


def test_a_part_that_cannot_be_undone_keeps_everything(books) -> None:
    _, payment = _posted_and_paid(books)

    def fails(locked, record, value, now):
        _unpay(locked, record, value, now)
        raise ConflictError("The tax claim is certified.", code="blocked")

    _wire(payment_back=Step(writes=(Invoice,), also=_invoice_of, rule=fails))
    with pytest.raises(ConflictError, match="certified"):
        books.undo(Payment, payment)
    assert books.read(Payment, payment).state == State.POSTED
    assert books.balances()[_BANK] == Decimal("100")


@pytest.mark.parametrize("missing", [{"reason": " "}, {"day": None}])
def test_a_reversal_says_why_and_when(books, missing) -> None:
    _, payment = _posted_and_paid(books)
    with pytest.raises(BadRequestError):
        books.undo(Payment, payment, **missing)


def test_no_job_reverses(books) -> None:
    _, payment = _posted_and_paid(books)
    job = replace(books, actor=replace(books.actor, actor_id="kittoy.sweep"))
    with job_run("kittoy.sweep"), pytest.raises(ForbiddenError):
        with tenant_session(job.actor.engine, job.actor.tenant_id) as db:
            carry_out(
                job.actor.context(db),
                Payment,
                "reverse",
                payment,
                key=Key("job", "nightly"),
                reason="r",
                day=_DAY,
            )


def test_a_fact_that_may_wait_is_not_in_the_books(books) -> None:
    class Refusing(MadeUpLedger):
        def book(self, db, **said):
            raise LedgerRefusal("No account.")

    invoice = books.invoice()
    books.do(Invoice, "post", invoice)
    payment = books.payment(invoice)
    refusing = Refusing()
    booking.bind_ledger(refusing)
    _wire(payment_post=_payment_post(may_wait=True))
    answer = books.do(Payment, "post", payment)
    assert (answer.state, answer.in_books) == ("posted", False)
    assert refusing.refused == (payment, "No account.")
    booking.bind_ledger(MadeUpLedger())
    assert books.undo(Payment, payment).state == "reversed"
    assert books.balances().get(_BANK, 0) == 0


@pytest.mark.parametrize("road", ["form", "statement", "born"])
def test_a_state_changes_by_its_actions_only(books, road) -> None:
    invoice = books.invoice()
    actor = books.actor
    with tenant_session(actor.engine, actor.tenant_id) as db:
        actor.sign_in(db)
        with pytest.raises(ConflictError, match="actions only"):
            if road == "form":
                db.get(Invoice, invoice).state = State.POSTED
                db.flush()
            elif road == "statement":
                db.execute(
                    update(Invoice)
                    .where(Invoice.id == invoice)
                    .values(state=State.POSTED)
                )
            else:
                db.add(
                    Invoice(
                        tenant_id=actor.tenant_id,
                        unit="NGN",
                        total=1,
                        paid=0,
                        state=State.POSTED,
                    )
                )
                db.flush()
        db.rollback()


def test_acting_opens_nothing_outside_a_money_command(books) -> None:
    with pytest.raises(ConflictError, match="actions only"):
        with tenant_session(books.actor.engine, books.actor.tenant_id) as db:
            with acting(db, MODULE, Invoice, "post"):
                pass


@pytest.mark.parametrize("rate", [1.5, Decimal(0), Decimal("NaN")])
def test_a_rate_is_exact_and_above_zero(rate) -> None:
    lines = (
        booking.Line(uuid.uuid4(), debit=Decimal(1)),
        booking.Line(uuid.uuid4(), credit=Decimal(1)),
    )
    with pytest.raises(ValueError):
        booking.Entry(_DAY, "USD", lines, rate=rate)


def test_a_bulk_insert_is_refused_too(books) -> None:
    actor = books.actor
    with tenant_session(actor.engine, actor.tenant_id) as db:
        actor.sign_in(db)
        with pytest.raises(
            (ConflictError, UnrecordedWriteError, UnguardedWriteError),
            match="recorded|actions only|starts with",
        ):
            db.execute(insert(Invoice), [{"tenant_id": actor.tenant_id}])
        db.rollback()


def test_an_action_says_why_it_cannot_be_done(books) -> None:
    invoice, _ = _posted_and_paid(books)
    actor = books.actor
    with tenant_session(actor.engine, actor.tenant_id) as db:
        actor.sign_in(db)
        said = {
            o.code: o.why_not for o in offers(actor.context(db), Invoice, invoice)
        }
    assert "needs: draft" in said["post"]
    assert said["reverse"].startswith("Reverse these first")
