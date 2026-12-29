"""Who pays for whom: an agreement between a payer's account and a customer's.

Only the agreement is here; no money moves by it yet. It counts while it is
agreed, its days run and the company has switched paying for others on. The
customer (or staff, saying how the customer agreed) agrees; either side of it
ends at any time. Ended, never deleted. It is no debt: the customer still owes.
"""

from __future__ import annotations

import enum
import sys
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final, cast
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_kernel import record_actions
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import acting
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import DONE, Answer
from dotmac_kernel.datasets import Use
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Record,
    action,
    choice,
    day,
    flag,
    helped,
    kept,
    kind,
    link,
    reference,
    shown_to,
    steps,
    text,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import STAFF, ActionRefused, ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve,
)
from dotmac_kernel.web_surfaces import CUSTOMER
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import event, select
from sqlalchemy.orm import Mapped, Session, mapped_column, object_session
from sqlalchemy.orm.attributes import flag_modified

from dotmac_customers import commands
from dotmac_customers.models import SCHEMA, CustomerAccount
from dotmac_customers.money_people import money_parties

READ: Final = "customers.pays_for.read"
CHANGE: Final = "customers.pays_for.change"
AUDIT_AGREED: Final = "customers.pays_for.agree"
AUDIT_ENDED: Final = "customers.pays_for.end"


#: Open: a bounced part still counts as paid (Q1); no way back for a part after
#: a partial credit note or for a prepaid customer (P7); an account with a list
#: under way can be closed; the cases not run on a database; the owner's yes.
def _not_yet(db: object, tenant_id: object, value: object) -> None:
    """Refused until a payment for others is right in every case."""
    if value:
        raise ValueError(
            "Paying for others can't be switched on yet: money taken back by "
            "the bank can still show as paid, and some parts have no way back."
        )


SWITCH: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("customers"),
    key="pays_for_others",
    value_type=SettingValueType("boolean"),
    default=False,
    label="One customer may pay for others",
    description="Off: no agreement is made or agreed, and none counts.",
    write_check=_not_yet,
)
ASKS_WAITING: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("customers"),
    key="pays_for_asks_waiting",
    value_type=SettingValueType("integer"),
    default=20,
    label="Asks to pay for others that may wait at once, per payer",
    description="Further asks are refused until one is answered or withdrawn.",
)
ASKS_A_DAY: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("customers"),
    key="pays_for_asks_a_day",
    value_type=SettingValueType("integer"),
    default=20,
    label="Asks to pay for others in a day, per payer",
    description="Counted with the withdrawn ones, so that numbers can't be tried.",
)
ASKS_OF_ONE: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("customers"),
    key="pays_for_asks_of_one",
    value_type=SettingValueType("integer"),
    default=1,
    min_value=1,
    label="Questions to one customer without a yes, before a rest",
    description="A further ask waits; the payer is not told.",
)
REST_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("customers"),
    key="pays_for_rest_days",
    value_type=SettingValueType("integer"),
    default=30,
    min_value=0,
    label="Days a customer is left alone about paying for them",
    description="Those questions count for this many days. 0: no rest.",
)
register_specs([SWITCH, ASKS_WAITING, ASKS_A_DAY, ASKS_OF_ONE, REST_DAYS])
READ_PAYING: Final = "customers.paying_for.read"


class PaysForStatus(enum.StrEnum):
    ASKED = "asked"
    AGREED = "agreed"
    ENDED = "ended"


_LIVE: Final = (PaysForStatus.ASKED, PaysForStatus.AGREED)
_OFF: Final = T("customers.pays_for.off", "Paying for others is not offered")
_NOT_POSSIBLE: Final = T("customers.pays_for.not_possible", "That isn't possible now")
_HOW: Final = T("customers.pays_for.how", "Say how the customer agreed")
_ALREADY: Final = T("customers.pays_for.already", "You have asked for this number")
_NUMBER: Final = T("customers.pays_for.number", "Type a customer number")
_MANY: Final = T("customers.pays_for.too_many", "Too many asks. Try later.")


class PaysFor(Record):
    """A payer's account pays for a customer's."""

    __tablename__ = "customer_pays_for"
    __kind__ = kind(
        "pays_for",
        "Pays for",
        no_own_fields="who agreed that one customer pays for another, and how",
        read=READ,
        change=CHANGE,
        lifecycle=steps(
            "status",
            start=PaysForStatus.ASKED,
            actions=(
                action(
                    "agree",
                    "Agree",
                    right=CHANGE,
                    from_states=(PaysForStatus.ASKED,),
                    to=PaysForStatus.AGREED,
                    ask={"how": text("How the customer agreed", 200)},
                    optional=("how",),
                    warns="Agree? If their payment is taken back, your invoice is"
                    " open again, and days already used wait on your own account.",
                    undone_by="end",
                ),
                action(
                    "end",
                    "End",
                    right=CHANGE,
                    from_states=_LIVE,
                    to=PaysForStatus.ENDED,
                    warns="End this? Nothing more is paid for this customer.",
                    follows=("payer_stopped", "account_closed"),
                    undone_by="can't be undone: ask again",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="payer_name",
        shown=(
            shown_to(
                CUSTOMER,
                fields=("payer_name", "status", "starts_on", "ends_on"),
                account="customer_id",
                needs="money",
                actions=("agree", "end"),
                acting={"agree": "money", "end": "money"},
                switches={
                    "Customers agree that another customer pays for them": ("agree",)
                },
                starts_on=("end",),
                named="Who pays for you",
            ),
        ),
        never_from_file="It asks one account to pay for another and lets it see it.",
        ends=kept("An arrangement is ended; who paid for whom stays."),
    )
    __table_args__ = (
        sa.CheckConstraint("payer_id <> customer_id", name="ck_customer_pays_for_two"),
        sa.Index(
            "uq_customer_pays_for_live",
            "tenant_id",
            "payer_id",
            "customer_id",
            unique=True,
            postgresql_where=sa.text("status <> 'ended'"),
            sqlite_where=sa.text("status <> 'ended'"),
        ),
        {"schema": SCHEMA},
    )

    payer_id: Mapped[UUID] = link("customer", "Payer", uses=Use.LIST | Use.CREATE)
    customer_id: Mapped[UUID] = link(
        "customer", "Pays for", uses=Use.LIST | Use.CREATE | Use.FILTER
    )
    #: a copy, so that the customer reads who asks on their own record
    payer_name: Mapped[str | None] = text("Paid by", 200, uses=Use.LIST | Use.SEARCH)
    #: the payer's own word for them, such as a branch
    payer_word: Mapped[str | None] = text(
        "The payer's word for them", 80, uses=Use.LIST | Use.CREATE
    )
    #: the payer's yes to being named on what they pay for the customer
    payer_named: Mapped[bool] = flag(
        "The payer agrees to be named", False, uses=Use.LIST | Use.CREATE
    )
    status: Mapped[str] = choice(
        "Status",
        PaysForStatus,
        default=PaysForStatus.ASKED,
        uses=Use.LIST | Use.FILTER,
    )
    starts_on: Mapped[date | None] = day("From", uses=Use.LIST)
    ends_on: Mapped[date | None] = day("Ended on", uses=Use.LIST)
    agreed_by: Mapped[str | None] = text("Agreed by", 200, uses=Use.PAGE)
    agreed_how: Mapped[str | None] = text("How they agreed", 200, uses=Use.PAGE)


class PayingFor(Record):
    """The payer's side: a customer number they asked to pay for. It reads
    "asked" whether or not anybody has that number, until that customer
    agrees."""

    __tablename__ = "customer_paying_for"
    __kind__ = kind(
        "paying_for",
        "Customer paid for",
        no_own_fields="a number a payer typed, and where the ask stands",
        read=READ_PAYING,
        change=CHANGE,
        lifecycle=steps(
            "status",
            start=PaysForStatus.ASKED,
            actions=(
                # nobody presses it: the customer's yes does (`_tell`)
                action(
                    "agreed",
                    "Agreed",
                    right=CHANGE,
                    from_states=(PaysForStatus.ASKED,),
                    to=PaysForStatus.AGREED,
                    job_only=True,
                    follows=("customer_agreed",),
                    undone_by="stop",
                ),
                action(
                    "stop",
                    "Stop paying",
                    right=CHANGE,
                    from_states=_LIVE,
                    to=PaysForStatus.ENDED,
                    warns="Stop? Nothing more is paid for this customer. What was"
                    " paid stays paid, unless the bank takes the payment back.",
                    follows=("agreement_ended", "account_closed"),
                    undone_by="can't be undone: ask again",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        plural="Customers paid for",
        no_import="Asking to pay for a customer is a person's act.",
        shown=(
            shown_to(
                CUSTOMER,
                fields=("number", "payer_word", "status", "ends_on"),
                account="payer_id",
                creates=("number", "payer_word"),
                actions=("stop",),
                needs="pay",
                acting={"create": "pay", "stop": "pay"},
                switches={"Customers ask to pay for another customer": ("create",)},
                starts_on=("stop",),
                named="Customers you pay for",
            ),
        ),
    )
    __table_args__ = (
        sa.Index(
            "uq_customer_paying_for_live",
            "tenant_id",
            "payer_id",
            "number",
            unique=True,
            postgresql_where=sa.text("status <> 'ended'"),
            sqlite_where=sa.text("status <> 'ended'"),
        ),
        {"schema": SCHEMA},
    )

    payer_id: Mapped[UUID] = link(
        "customer", "Payer", uses=Use.LIST | Use.CREATE | Use.FILTER
    )
    number: Mapped[str] = helped(
        text("Customer number", 40, uses=Use.LIST | Use.CREATE),
        "The customer with this number is asked, and sees your name.",
    )
    payer_word: Mapped[str | None] = text(
        "Your word for them", 80, uses=Use.LIST | Use.CREATE
    )
    status: Mapped[str] = choice(
        "Status",
        PaysForStatus,
        default=PaysForStatus.ASKED,
        uses=Use.LIST | Use.FILTER,
    )
    ends_on: Mapped[date | None] = day("Ended on", uses=Use.LIST)
    #: the agreement it made; empty where nobody has the number
    pays_for_id: Mapped[UUID | None] = mapped_column(sa.Uuid(), nullable=True)
    #: the job has looked the number up, whatever it found
    looked: Mapped[bool] = mapped_column(default=False, server_default=sa.false())


def agreed(
    db: Session,
    tenant_id: UUID,
    payer_id: UUID,
    customer_id: UUID,
    *,
    lock: bool = False,
) -> bool:
    """``payer_id`` may pay for ``customer_id`` today. ``lock``: hold the
    agreement until the save, so that ending it waits."""
    if not resolve(db, SWITCH, tenant_id=tenant_id):
        return False
    row = PaysFor
    found = select(row.id).where(
        row.tenant_id == tenant_id,
        row.payer_id == payer_id,
        row.customer_id == customer_id,
        row.status == PaysForStatus.AGREED,
        row.starts_on <= company_day(db, tenant_id, datetime.now(UTC)),
    )
    return db.scalar(found.with_for_update() if lock else found) is not None


class _Payers:
    """What whoever takes such a payment asks."""

    def on(self, db: Session, tenant_id: UUID) -> bool:
        return bool(resolve(db, SWITCH, tenant_id=tenant_id))

    def agreed(
        self,
        db: Session,
        tenant_id: UUID,
        payer_id: UUID,
        customer_id: UUID,
        *,
        lock: bool = False,
    ) -> bool:
        return agreed(db, tenant_id, payer_id, customer_id, lock=lock)

    def named(
        self, db: Session, tenant_id: UUID, payer_id: UUID, customer_id: UUID
    ) -> bool:
        """The payer said yes to being named to this customer, in the newest
        agreement between them."""
        row = PaysFor
        newest = (
            select(row.payer_named)
            .where(
                row.tenant_id == tenant_id,
                row.payer_id == payer_id,
                row.customer_id == customer_id,
                row.status != PaysForStatus.ASKED,
            )
            .order_by(row.created_at.desc(), row.id)
            .limit(1)
        )
        return bool(db.scalar(newest))

    def people(self, db: Session, tenant_id: UUID, account: Any) -> list[UUID]:
        """Who hears about money on the payer's account."""
        if account.customer_id is None:
            return []
        return list(money_parties(db, tenant_id, account.customer_id))


PAYERS: Final = _Payers()


# Every road saves through this: the form, the import and the API.
@event.listens_for(PaysFor, "before_insert")
def _made(_mapper: Any, _connection: Any, row: PaysFor) -> None:
    db = object_session(row)
    if db is None:
        return

    def refuse(words: str) -> None:
        raise ConflictError(words, code="blocked")

    if not resolve(db, SWITCH, tenant_id=row.tenant_id):
        refuse(_OFF.default)
    if row.payer_id == row.customer_id:
        refuse("A customer can't pay for themselves.")
    if row.status not in (None, PaysForStatus.ASKED):
        refuse("It begins as asked.")
    payer = db.get(CustomerAccount, row.payer_id)
    if payer is None or payer.tenant_id != row.tenant_id:
        refuse("There is no such payer.")
    other = db.get(CustomerAccount, row.customer_id)
    if _closed_account(payer) or (other is not None and _closed_account(other)):
        refuse("A closed account takes no agreement.")
    row.payer_name = str(payer.display_name or payer.account_number)[:200]
    held = PaysFor
    if (
        db.scalar(
            select(held.id).where(
                held.tenant_id == row.tenant_id,
                held.payer_id == row.payer_id,
                held.customer_id == row.customer_id,
                held.status.in_(_LIVE),
            )
        )
        is not None
    ):
        refuse("This is already asked or agreed.")


def _closed_account(account: CustomerAccount) -> bool:
    return str(getattr(account.status, "value", account.status)) == "closed"


def _link(db: Session, mine: PayingFor, row: PaysFor) -> None:
    """The payer's row beside its agreement. The row keeps its moment, which
    would tell of a question that was put late."""
    # imported here: the manifest stands on this file
    from dotmac_customers.manifest import module

    if row.status == PaysForStatus.AGREED:
        with acting(db, module, PayingFor, "agreed", cause="customer_agreed"):
            mine.status = PaysForStatus.AGREED
            _beside(db, mine, row)
    else:
        _beside(db, mine, row)


def _beside(db: Session, mine: PayingFor, row: PaysFor) -> None:
    assert mine.updated_at is not None  # loaded, so that it can be kept
    mine.pays_for_id, mine.looked = row.id, True
    flag_modified(mine, "updated_at")
    db.flush()


def _listed(db: Session, row: PaysFor) -> None:
    """A live agreement is on the payer's list: the ask they have for that
    number, or a new row."""
    number = db.scalar(
        select(CustomerAccount.account_number).where(
            CustomerAccount.tenant_id == row.tenant_id,
            CustomerAccount.id == row.customer_id,
        )
    )
    if number is None:
        return
    mine = db.scalar(
        select(PayingFor)
        .where(
            PayingFor.tenant_id == row.tenant_id,
            PayingFor.payer_id == row.payer_id,
            PayingFor.number == number,
            PayingFor.status != PaysForStatus.ENDED,
        )
        .with_for_update()
    )
    if mine is None:
        mine = PayingFor(
            id=uuid4(),
            tenant_id=row.tenant_id,
            payer_id=row.payer_id,
            number=number,
            payer_word=row.payer_word,
            status=PaysForStatus.ASKED,
        )
        db.add(mine)
        db.flush()
    _link(db, mine, row)


def _tell(db: Session, row: PaysFor) -> None:
    """Where the agreement stands, on the payer's list: each by a step of the
    payer's row."""
    from dotmac_customers.manifest import module

    theirs = db.scalars(
        select(PayingFor)
        .where(
            PayingFor.tenant_id == row.tenant_id,
            PayingFor.pays_for_id == row.id,
            PayingFor.status != PaysForStatus.ENDED,
        )
        .with_for_update()
    ).all()
    if row.status == PaysForStatus.AGREED:
        if not theirs:
            _listed(db, row)
            return
        with acting(db, module, PayingFor, "agreed", cause="customer_agreed"):
            for found in theirs:
                waiting: PayingFor = found
                waiting.status = PaysForStatus.AGREED
    elif theirs:
        with acting(db, module, PayingFor, "stop", cause="agreement_ended"):
            for found in theirs:
                paying: PayingFor = found
                paying.status, paying.ends_on = PaysForStatus.ENDED, row.ends_on


def _ask(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """The payer's ask, from their portal or typed by staff for them. The number
    is not looked up here (``link_asked``), so the answer, its words and the
    time it takes are the same whether or not anybody has it."""
    db, tenant_id = ctx.db, ctx.tenant_id
    if ctx.audience == STAFF and not ctx.can(CHANGE):
        raise ActionRefused(_NOT_POSSIBLE)
    if not resolve(db, SWITCH, tenant_id=tenant_id):
        raise ActionRefused(_OFF)
    payer_id = UUID(str(values["payer_id"]))
    number = str(values.get("number") or "").strip().upper()
    if not number or len(number) > 40:
        raise ActionRefused(_NUMBER)
    # one ask of this payer at a time, so the limits and the list hold
    payer = db.get(CustomerAccount, payer_id, with_for_update=True)
    if payer is None or payer.tenant_id != tenant_id or _closed_account(payer):
        raise ActionRefused(_NOT_POSSIBLE)
    mine = PayingFor
    theirs = (mine.tenant_id == tenant_id, mine.payer_id == payer_id)
    live = select(mine.id).where(*theirs, mine.number == number, mine.status.in_(_LIVE))
    if db.scalar(live.limit(1)) is not None:
        raise ActionRefused(_ALREADY)
    count = select(sa.func.count()).select_from(mine).where(*theirs)
    for limit, narrowed in (
        (ASKS_WAITING, mine.status == PaysForStatus.ASKED),
        (ASKS_A_DAY, mine.created_at >= ctx.now - timedelta(days=1)),
    ):
        if int(db.scalar(count.where(narrowed)) or 0) >= int(
            resolve(db, limit, tenant_id=tenant_id)
        ):
            raise ActionRefused(_MANY)
    db.add(
        PayingFor(
            id=record_id,
            tenant_id=tenant_id,
            payer_id=payer_id,
            number=number,
            payer_word=str(values.get("payer_word") or "").strip()[:80] or None,
            status=PaysForStatus.ASKED,
        )
    )
    db.flush()
    return record_id


def _unanswered(db: Session, tenant_id: UUID, payer_id: UUID, other_id: UUID) -> Any:
    """The questions of this payer to that customer that ended without a yes."""
    held = PaysFor
    return (
        select(sa.func.count())
        .select_from(held)
        .where(
            held.tenant_id == tenant_id,
            held.payer_id == payer_id,
            held.customer_id == other_id,
            held.status == PaysForStatus.ENDED,
            held.starts_on.is_(None),
        )
    )


def _rests(db: Session, tenant_id: UUID, asked: Any) -> bool:
    days = int(resolve(db, REST_DAYS, tenant_id=tenant_id))
    if not days:
        return False
    since = company_day(db, tenant_id, datetime.now(UTC)) - timedelta(days=days)
    recent = int(db.scalar(asked.where(PaysFor.ends_on > since)) or 0)
    return recent >= int(resolve(db, ASKS_OF_ONE, tenant_id=tenant_id))


def link_asked(db: Session, tenant_id: UUID) -> int:
    """Each waiting ask is looked up, and the customer who has the number gets
    the question. A row is marked whatever was found, so that nothing on the
    payer's side differs. A customer who was asked lately without saying yes is
    left alone for the days set; the ask waits and is put afterwards."""
    if not resolve(db, SWITCH, tenant_id=tenant_id):
        return 0
    mine = PayingFor
    waiting = db.scalars(
        select(mine)
        .where(
            mine.tenant_id == tenant_id,
            mine.status == PaysForStatus.ASKED,
            mine.pays_for_id.is_(None),
        )
        .with_for_update(skip_locked=True)
    ).all()
    looked = 0
    for row in waiting:
        first = not row.looked
        if first:
            row.looked = True
            looked += 1
            db.flush()
        payer = db.get(CustomerAccount, row.payer_id)
        other = db.scalar(
            select(CustomerAccount).where(
                CustomerAccount.tenant_id == tenant_id,
                CustomerAccount.account_number == row.number,
            )
        )
        if (
            payer is None
            or other is None
            or other.id == row.payer_id
            or _closed_account(payer)
            or _closed_account(other)
        ):
            continue
        asked = _unanswered(db, tenant_id, row.payer_id, other.id)
        # looked up before: only an ask that was left resting is put now
        if not first and not db.scalar(asked):
            continue
        held = PaysFor
        there = db.scalar(
            select(held).where(
                held.tenant_id == tenant_id,
                held.payer_id == row.payer_id,
                held.customer_id == other.id,
                held.status.in_(_LIVE),
            )
        )
        if there is None:
            if _rests(db, tenant_id, asked):
                continue
            there = PaysFor(
                id=uuid4(),
                tenant_id=tenant_id,
                payer_id=row.payer_id,
                customer_id=other.id,
                payer_word=row.payer_word,
                status=PaysForStatus.ASKED,
            )
            db.add(there)
            db.flush()
        _link(db, row, there)
    _list_the_rest(db, tenant_id)
    return looked


def _list_the_rest(db: Session, tenant_id: UUID) -> None:
    """Live agreements made by staff that are on no payer's list yet."""
    listed = select(PayingFor.id).where(
        PayingFor.tenant_id == tenant_id, PayingFor.pays_for_id == PaysFor.id
    )
    for row in db.scalars(
        select(PaysFor)
        .where(
            PaysFor.tenant_id == tenant_id,
            PaysFor.status.in_(_LIVE),
            ~listed.exists(),
        )
        .with_for_update(skip_locked=True)
    ).all():
        _listed(db, row)


def link_job(db: Session, scope: Any, run_context: Any) -> Any:
    looked = link_asked(db, scope.tenant_id)
    # The outcome class belongs to the runner, which a module never imports.
    runner = sys.modules[type(run_context).__module__]
    return runner.JobOutcome(counters={"asks": looked})


def _finish(db: Session, row: PaysFor, cause: str = "") -> None:
    """The payer is told only of an agreement: an ask that was never answered
    stays "asked" on their list, as for a number nobody has. ``cause``: what
    ends it, where it is not the agreement's own End."""
    from dotmac_customers.manifest import module

    was_agreed = row.status == PaysForStatus.AGREED
    # with no cause the press of the agreement's own End is running
    with acting(db, module, PaysFor, "end", cause=cause):
        row.status = PaysForStatus.ENDED
        row.ends_on = company_day(db, row.tenant_id, datetime.now(UTC))
        db.flush()
    if was_agreed:
        _tell(db, row)
    db.flush()


def end_for_closed(db: Session, tenant_id: UUID, account_id: UUID) -> None:
    """A closed account pays for nobody and nobody pays for it: in the closing's
    own save."""
    from dotmac_customers.manifest import module

    held = PaysFor
    for row in db.scalars(
        select(held)
        .where(
            held.tenant_id == tenant_id,
            sa.or_(held.payer_id == account_id, held.customer_id == account_id),
            held.status.in_(_LIVE),
        )
        .with_for_update()
    ).all():
        _finish(db, row, "account_closed")
        write_audit_event(
            db,
            tenant_id=tenant_id,
            actor_type="system",
            actor_id=None,
            action=AUDIT_ENDED,
            entity_type="customer_account",
            entity_id=str(row.customer_id),
            details={"payer": row.payer_name or str(row.payer_id)},
        )
    mine = PayingFor
    left = db.scalars(
        select(mine)
        .where(
            mine.tenant_id == tenant_id,
            mine.payer_id == account_id,
            mine.status.in_(_LIVE),
        )
        .with_for_update()
    ).all()
    if not left:
        return
    today = company_day(db, tenant_id, datetime.now(UTC))
    with acting(db, module, PayingFor, "stop", cause="account_closed"):
        for found in left:
            each: PayingFor = found
            each.status, each.ends_on = PaysForStatus.ENDED, today


class Standing:
    """Listed before a customer is closed (``customers.still_stands``)."""

    label = "Agreements on paying for others; closing ends them"
    right = READ
    step = 80

    def __init__(self, level: SettingSpec[str]) -> None:
        self.level = level

    def open_in(
        self, db: Session, tenant_id: UUID, account_id: UUID
    ) -> list[tuple[str, str, str]]:
        held = PaysFor
        rows = db.scalars(
            select(held)
            .where(
                held.tenant_id == tenant_id,
                sa.or_(held.payer_id == account_id, held.customer_id == account_id),
                held.status.in_(_LIVE),
            )
            .order_by(held.id)
        )
        return [
            (
                f"Paid by {row.payer_name}"
                if row.customer_id == account_id
                else f"Pays for {row.payer_word or 'a customer'}",
                "pays_for",
                str(row.id),
            )
            for row in rows
        ]


def _row(ctx: ListContext, record_id: UUID, states: tuple[str, ...]) -> PaysFor:
    row = ctx.db.get(PaysFor, record_id, with_for_update=True)
    if row is None or row.tenant_id != ctx.tenant_id or row.status not in states:
        raise ActionRefused(_NOT_POSSIBLE)
    return row


def _done(ctx: ListContext, row: PaysFor, audit_action: str) -> Answer:
    ctx.db.flush()
    commands.audit(
        ctx.db,
        TenantScope(ctx.tenant_id),
        ctx.actor.id,
        audit_action,
        row.customer_id,
        {"payer": row.payer_name or str(row.payer_id)},
    )
    return Answer(DONE, row.id, ctx.actor_id, datetime.now(UTC), str(row.status))


def _agree(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Any,
    reason: str = "",
    day: Any = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    # the customer's right and their record are proven before this runs
    if ctx.audience == STAFF and not ctx.can(CHANGE):
        raise ActionRefused(_NOT_POSSIBLE)
    if not resolve(ctx.db, SWITCH, tenant_id=ctx.tenant_id):
        raise ActionRefused(_OFF)
    row = _row(ctx, record_id, (PaysForStatus.ASKED,))
    if ctx.audience == STAFF:
        how = str((values or {}).get("how") or "").strip()
        if not how:
            raise ActionRefused(_HOW)
    else:
        how = "In the portal"
    person = ctx.db.get(Party, ctx.actor.id)
    row.status = PaysForStatus.AGREED
    row.starts_on = company_day(ctx.db, ctx.tenant_id, datetime.now(UTC))
    row.agreed_by = None if person is None else str(person.display_name)
    row.agreed_how = how[:200]
    _tell(ctx.db, row)
    return _done(ctx, row, AUDIT_AGREED)


def _end(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Any,
    reason: str = "",
    day: Any = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    # ending works with the switch off too
    if ctx.audience == STAFF and not ctx.can(CHANGE):
        raise ActionRefused(_NOT_POSSIBLE)
    row = _row(ctx, record_id, _LIVE)
    _finish(ctx.db, row)
    return _done(ctx, row, AUDIT_ENDED)


def _stop(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Any,
    reason: str = "",
    day: Any = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    # the payer's: works with the switches off too
    if ctx.audience == STAFF and not ctx.can(CHANGE):
        raise ActionRefused(_NOT_POSSIBLE)
    mine = ctx.db.get(PayingFor, record_id)
    if mine is None or mine.tenant_id != ctx.tenant_id or mine.status not in _LIVE:
        raise ActionRefused(_NOT_POSSIBLE)
    # the agreement is locked first and then the payer's row, as ending does
    linked = mine.pays_for_id
    row = _locked_agreement(ctx.db, linked)
    mine = ctx.db.get(
        PayingFor, record_id, with_for_update=True, populate_existing=True
    )
    if mine is None or mine.status not in _LIVE:
        raise ActionRefused(_NOT_POSSIBLE)
    if mine.pays_for_id != linked:  # the job linked it in between
        row = _locked_agreement(ctx.db, mine.pays_for_id)
    if row is not None and row.status in _LIVE:
        _finish(ctx.db, row, "payer_stopped")
        _done(ctx, row, AUDIT_ENDED)
    # imported here: the manifest stands on this file
    from dotmac_customers.manifest import module

    with acting(ctx.db, module, PayingFor, "stop"):
        mine.status = PaysForStatus.ENDED
        mine.ends_on = company_day(ctx.db, ctx.tenant_id, datetime.now(UTC))
    return Answer(DONE, mine.id, ctx.actor_id, datetime.now(UTC), str(mine.status))


def _locked_agreement(db: Session, agreement_id: UUID | None) -> PaysFor | None:
    if agreement_id is None:
        return None
    return db.get(PaysFor, agreement_id, with_for_update=True, populate_existing=True)


def wire() -> None:
    """Agreeing, ending and stopping are this module's own commands."""
    for model, code, run in (
        (PaysFor, "agree", _agree),
        (PaysFor, "end", _end),
        (PayingFor, "stop", _stop),
    ):
        record_actions.carried_by(
            model,
            code,
            run,
            moves_value=False,
            inside=True,
            audiences=(CUSTOMER,),
        )


RESOURCES: Final = (
    resource(cast(Any, PaysFor), changes=False),
    resource(
        cast(Any, PayingFor),
        create=_ask,
        sent_by=_ask,
        sends_when=lambda ctx: bool(resolve(ctx.db, SWITCH, tenant_id=ctx.tenant_id)),
        changes=False,
        refusals=(_OFF, _NOT_POSSIBLE, _ALREADY, _NUMBER, _MANY),
        asks_rights=lambda: (READ_PAYING,),
    ),
)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        PayingFor,
        "pays_for_id",
        reference(
            "Arrangement",
            why=(
                "The paying arrangement this request became; empty where nobody has"
                " the number."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

__all__ = [
    "ASKS_A_DAY",
    "ASKS_OF_ONE",
    "ASKS_WAITING",
    "AUDIT_AGREED",
    "AUDIT_ENDED",
    "CHANGE",
    "PAYERS",
    "READ",
    "READ_PAYING",
    "RESOURCES",
    "REST_DAYS",
    "SWITCH",
    "PayingFor",
    "PaysFor",
    "PaysForStatus",
    "Standing",
    "agreed",
    "end_for_closed",
    "link_asked",
    "wire",
]
