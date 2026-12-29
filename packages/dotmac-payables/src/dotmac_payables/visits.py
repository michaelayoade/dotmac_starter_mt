"""Work billed once: the contractors' approved visits, the drafts they become,
and what keeps them from being paid twice.

The visits are another module's, read through ``payables.visit_source``. Nothing
here books anything.

One lock order on every road: a bill before the visit rows, the rows by day and
number; what is written is read again under its lock.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.command_guard import told
from dotmac_kernel.commands import Key
from dotmac_kernel.contributions import ContributionError, partner
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.role_rights import current_staff
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    holds_since,
    register_specs,
    resolve_value,
)
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_party import companies_of_contact
from sqlalchemy import and_, event, func, inspect, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from dotmac_payables.match import AREA, bound_project_lines
from dotmac_payables.models import (
    CreditApplication,
    CreditApplicationReversal,
    CreditNote,
    PaymentObligation,
    SupplierInvoice,
    SupplierPayment,
    SupplierPaymentAllocation,
    SupplierVisitBill,
)
from dotmac_payables.records import (
    FREE_STANDINGS,
    ContractorMoney,
    ContractorReceived,
    ContractorWork,
    SupplierAdvance,
    SupplierAdvanceUse,
    SupplierBill,
    SupplierBillLine,
    SupplierCredit,
    SupplierCreditLine,
    SupplierTerms,
    SupplierVisit,
    VisitStanding,
    WorkState,
    advance_left,
)

VISIT_SOURCE: Final = "payables.visit_source"
OWN_STAFF: Final = "payables.own_staff"
SUPPLIER_MEMBERS: Final = "payables.supplier_members"
BILL_VISITS: Final = "payables.supplier_visit.bill"


def _setting(
    key: str, value_type: SettingValueType, default: Any, label: str, **more: Any
) -> SettingSpec[Any]:
    return SettingSpec(
        domain=SettingDomain(AREA),
        key=key,
        value_type=value_type,
        default=default,
        label=label,
        description=label,
        **more,
    )


VISIT_BILLING: Final = _setting(
    "visit_billing",
    SettingValueType.boolean,
    False,
    "Bill contractors' approved visits",
)
SHEET_BOOKABLE: Final = _setting(
    "visit_sheet_may_be_booked",
    SettingValueType.boolean,
    False,
    "Book our own visit sheet without the contractor's invoice (no tax)",
)
VISIT_TOLERANCE: Final = _setting(
    "visit_tolerance_percent",
    SettingValueType.integer,
    0,
    "Invoice above the approved visit amounts (percent)",
    min_value=0,
    max_value=10,
)
#: Days between the drafts the job makes; ``off``: only a person's press.
_PERIODS: Final = {"weekly": 7, "two_weeks": 14, "monthly": 30}
VISIT_SCHEDULE: Final = _setting(
    "visit_draft_schedule",
    SettingValueType.string,
    "off",
    "Draft approved visits by itself: off, weekly, two_weeks or monthly",
    allowed={"off", *_PERIODS},
)
SPECS: Final = (VISIT_BILLING, SHEET_BOOKABLE, VISIT_TOLERANCE, VISIT_SCHEDULE)
register_specs(list(SPECS))


def _value(db: Session, tenant_id: UUID, spec: SettingSpec[Any]) -> Any:
    return resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id)


def tolerance(db: Session, tenant_id: UUID) -> int:
    """Percent a bill may stand above the approved visit amounts."""
    return int(_value(db, tenant_id, VISIT_TOLERANCE) or 0)


def _money(db: Session, tenant_id: UUID) -> ContractorMoney | None:
    return db.scalar(
        select(ContractorMoney).where(ContractorMoney.tenant_id == tenant_id)
    )


def money_away(db: Session, tenant_id: UUID) -> str:
    """The application supplier money leaves from; "" for here."""
    found = _money(db, tenant_id)
    return "" if found is None else str(found.application or "")


def billing_on(db: Session, tenant_id: UUID) -> bool:
    """Not while supplier money leaves from another application."""
    return bool(_value(db, tenant_id, VISIT_BILLING)) and not money_away(db, tenant_id)


def _held_elsewhere() -> Any:
    """The visits another application has and has not released."""
    return select(ContractorWork.visit_id).where(
        ContractorWork.state != WorkState.ENDED
    )


def _asked(point: str) -> Any:
    try:
        return partner(point)
    except ContributionError:
        return None


def visit_source(db: Session, tenant_id: UUID) -> Any:
    """Our own approved visits and the ones another application sent; ``None``
    where neither is there."""
    from dotmac_payables import received as sent_here  # it imports this module

    own = _asked(VISIT_SOURCE)
    if own is None and not sent_here.any_received(db, tenant_id):
        return None
    return sent_here.Sources(own)


def _aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def _since(db: Session, tenant_id: UUID) -> datetime | None:
    """When visit billing was last switched, or supplier money came back here:
    what was approved before may have been paid elsewhere, so a person ticks it."""
    money = _money(db, tenant_id)
    back = None if money is None or money.back_at is None else _aware(money.back_at)
    switched = holds_since(db, VISIT_BILLING, tenant_id=tenant_id)
    return max((at for at in (switched, back) if at is not None), default=None)


# ---------------------------------------------------------------- who is paid


def _is_supplier(db: Session, tenant_id: UUID, party: UUID) -> bool:
    return (
        db.scalar(
            select(SupplierTerms.id).where(
                SupplierTerms.tenant_id == tenant_id, SupplierTerms.supplier == party
            )
        )
        is not None
    )


def own_staff(db: Session, tenant_id: UUID, person: UUID, day: date) -> bool:
    road = _asked(OWN_STAFF)
    if road is not None:
        return bool(road.employed_on(db, tenant_id, person, day))
    # no employment records: the staff by role are all there is to go by
    staff = current_staff(db, tenant_id).subquery()
    return db.scalar(select(staff).where(next(iter(staff.c)) == person)) is not None


def received(visit: Any) -> str:
    """The application a visit came from; "" for our own. The source says it,
    with ``known_at``, when the approval became known here."""
    return str(getattr(visit, "application", "") or "")


def candidates(
    db: Session, tenant_id: UUID, installer: UUID | None, day: date
) -> list[UUID]:
    """The suppliers the installer works for on that day: their own, and those
    whose people they are; a company contact only where there is neither."""
    if installer is None:  # received: nobody here to look up
        return []
    road = _asked(SUPPLIER_MEMBERS)
    found = [] if road is None else list(road.members_on(db, tenant_id, installer, day))
    if _is_supplier(db, tenant_id, installer):
        found.append(installer)
    if not found:
        found = [
            company
            for company in companies_of_contact(db, tenant_id, installer)
            if _is_supplier(db, tenant_id, company)
        ]
    return list(dict.fromkeys(found))


class PayeeRoad:
    """``work_orders.payee``: asked when a visit's amount is approved."""

    def payee(
        self,
        db: Session,
        tenant_id: UUID,
        installer: UUID,
        day: date,
        chosen: UUID | None,
    ) -> tuple[UUID | None, bool]:
        if own_staff(db, tenant_id, installer, day):
            return None, True
        found = candidates(db, tenant_id, installer, day)
        if chosen is not None:
            if chosen not in found:
                raise ConflictError("The installer didn't work for that company then.")
            return chosen, False
        return (found[0] if len(found) == 1 else None), False

    def companies(
        self, db: Session, tenant_id: UUID, installer: UUID, day: date
    ) -> list[tuple[UUID, str]]:
        if own_staff(db, tenant_id, installer, day):
            return []
        found = candidates(db, tenant_id, installer, day)
        if len(found) < 2:
            return []
        rows = db.execute(
            select(Party.id, Party.display_name)
            .where(Party.tenant_id == tenant_id, Party.id.in_(found))
            .order_by(Party.display_name)
        )
        return [(row[0], row[1]) for row in rows]


# --------------------------------------------------------------- the register


def rows_of(db: Session, tenant_id: UUID, bill_id: UUID) -> list[SupplierVisit]:
    return list(
        db.scalars(
            select(SupplierVisit)
            .where(
                SupplierVisit.tenant_id == tenant_id, SupplierVisit.bill_id == bill_id
            )
            .order_by(SupplierVisit.visit_day, SupplierVisit.visit_number)
        )
    )


def note_of(db: Session, tenant_id: UUID, bill_id: UUID) -> SupplierVisitBill | None:
    return db.scalar(
        select(SupplierVisitBill).where(
            SupplierVisitBill.tenant_id == tenant_id,
            SupplierVisitBill.bill_id == bill_id,
        )
    )


def note(db: Session, tenant_id: UUID, bill_id: UUID) -> SupplierVisitBill:
    found = note_of(db, tenant_id, bill_id)
    if found is None:
        found = SupplierVisitBill(id=uuid4(), tenant_id=tenant_id, bill_id=bill_id)
        db.add(found)
        db.flush()
    return found


def content(db: Session, tenant_id: UUID, bill_id: UUID) -> str:
    # what an approver decides; the actions import this module
    from dotmac_payables.actions import _content

    return _content(db, tenant_id, bill_id)


#: Every field a person can change on a draft, of the bill and of its lines.
_HEADER: Final = (
    "supplier",
    "supplier_number",
    "billed_on",
    "received_on",
    "due_on",
    "currency_code",
    "rate",
    "rate_reason",
    "liability_account",
    "explanation",
    "purchase_order_id",
    "goods_receipt_id",
)
_LINE: Final = (
    "line",
    "description",
    "billed",
    "unit_price",
    "tax",
    "expense_account",
    "tax_account",
    "tax_code",
    "tax_not_deductible",
    "project_id",
    "vehicle_id",
    "order_line",
    "receipt",
    "asset_category_id",
)


def _plain(value: Any) -> Any:
    # "1" as written and "1.000000" as read back are the same figure
    return format(value.normalize(), "f") if isinstance(value, Decimal) else value


def made_content(db: Session, tenant_id: UUID, bill_id: UUID) -> str:
    """The draft as our press left it. Wider than what an approver decides:
    any field a person changed means the draft is theirs."""
    bill = db.get(SupplierBill, bill_id)
    assert bill is not None
    said = [
        [_plain(getattr(bill, name)) for name in _HEADER],
        *(
            [_plain(getattr(line, name)) for name in _LINE]
            for line in sorted(_lines(db, tenant_id, bill_id), key=lambda x: x.line)
        ),
    ]
    held = json.dumps(said, default=str)
    return f"sha256:{sha256(held.encode()).hexdigest()}"


def _untouched(db: Session, tenant_id: UUID, bill: SupplierBill) -> bool:
    """Our own sheet, and nobody has changed it since we last made it."""
    said = note_of(db, tenant_id, bill.id)
    return bool(
        bill.visit_sheet
        and said is not None
        and said.made_digest == made_content(db, tenant_id, bill.id)
    )


def refresh(db: Session, tenant_id: UUID) -> int:
    """Bring the register up to the visits. A row on a bill is left as it is:
    a visit sent back and approved again never makes a second line."""
    source = visit_source(db, tenant_id)
    if source is None or not billing_on(db, tenant_id):
        return 0
    # Two may write one new visit at once (the job and a press): the database
    # takes one row, and the other reads again by itself.
    for left in (2, 1, 0):
        try:
            with conflict_savepoint(db):
                return _bring_up(db, tenant_id, source)
        except IntegrityError:
            if not left:
                raise
    raise AssertionError("unreachable")


def _bring_up(db: Session, tenant_id: UUID, source: Any) -> int:
    since = _since(db, tenant_id)
    # what is written is locked first, bills before visits as drafting does
    db.scalars(
        select(SupplierBill)
        .where(
            SupplierBill.tenant_id == tenant_id,
            SupplierBill.visit_sheet.is_(True),
            SupplierBill.status == "draft",
        )
        .order_by(SupplierBill.number)
        .with_for_update()
    ).all()
    db.scalars(
        select(SupplierVisit)
        .where(SupplierVisit.tenant_id == tenant_id, SupplierVisit.bill_id.is_(None))
        .order_by(SupplierVisit.visit_day, SupplierVisit.visit_number)
        .with_for_update()
    ).all()
    rows = {
        each.visit_id: each
        for each in db.scalars(
            select(SupplierVisit)
            .where(SupplierVisit.tenant_id == tenant_id)
            .execution_options(populate_existing=True)
        )
    }
    changed = 0
    # what another application has is not waiting to be billed here
    away = set(
        db.scalars(_held_elsewhere().where(ContractorWork.tenant_id == tenant_id))
    )
    approved = [v for v in source.approved(db, tenant_id) if v.id not in away]
    for visit in approved:
        row: SupplierVisit | None = rows.get(visit.id)
        if row is not None and row.bill_id is not None:
            continue
        same = row is not None and _aware(row.approved_at) == _aware(visit.approved_at)
        # received: what the source says counts, also when it is nobody
        supplier, own = visit.payee_id, visit.own_staff
        if supplier is None and not own and not received(visit):
            if same and row is not None and row.supplier is not None:
                supplier = row.supplier  # what a person chose
            else:
                own = own_staff(db, tenant_id, visit.installer_id, visit.day)
                found = (
                    []
                    if own
                    else candidates(db, tenant_id, visit.installer_id, visit.day)
                )
                supplier = found[0] if len(found) == 1 else None
        if own:
            # what our own people earn stays on the visit (D-1733): no row is
            # made of it, and one that stands keeps its figures
            if row is not None:
                row.standing, row.supplier = VisitStanding.SALARY, None
                changed += 1
            continue
        born = row is None
        if row is None:
            row = SupplierVisit(id=uuid4(), tenant_id=tenant_id, visit_id=visit.id)
            row.by_hand = False
            row.standing = VisitStanding.WAITING
        row.visit_number = visit.number
        row.installer = visit.installer_id
        row.application = received(visit) or None
        row.visit_day = visit.day
        row.approved_at = visit.approved_at
        row.known_at = getattr(visit, "known_at", None)
        row.approved = visit.amount
        row.currency_code = visit.currency
        row.project_id = visit.project_id
        row.supplier = supplier
        # received: the sender's word, a restore or a doubt asks for a tick
        row.by_hand = (
            bool(row.by_hand)
            or bool(getattr(visit, "tick", False))
            or (since is not None and _aware(visit.approved_at) < since)
        )
        if born:
            # saved waiting, the one first standing: what follows is a move
            db.add(row)
            db.flush()
        if row.standing != VisitStanding.SET_ASIDE:
            row.standing = VisitStanding.WAITING if supplier else VisitStanding.NO_PAYEE
        changed += 1
    standing = {visit.id for visit in approved}
    for each in rows.values():
        if each.bill_id is None and each.visit_id not in standing:
            gone: SupplierVisit = each
            gone.standing = VisitStanding.NOT_APPROVED
    db.flush()
    return changed


def scheduled(db: Session, tenant_id: UUID, now: datetime) -> int:
    """The drafts the schedule is due to make: what a press would, never what
    needs a tick. Counted from the last drafting, a person's press too."""
    days = _PERIODS.get(str(_value(db, tenant_id, VISIT_SCHEDULE)))
    if days is None or not billing_on(db, tenant_id):
        return 0
    last = db.scalar(
        select(func.max(SupplierVisitBill.updated_at)).where(
            SupplierVisitBill.tenant_id == tenant_id,
            SupplierVisitBill.made_digest.is_not(None),
        )
    )
    if last is not None and _aware(now) - _aware(last) < timedelta(days=days):
        return 0
    made = 0
    for group in ready(db, tenant_id):
        try:
            draft(db, tenant_id, now, group)
        except ConflictError:
            continue  # this contractor's waits; the list still shows it
        made += 1
    return made


def job(db: Any, scope: Any, run_context: Any) -> Any:
    import sys

    outcome = sys.modules[type(run_context).__module__].JobOutcome
    seen = refresh(db, scope.tenant_id)
    drafted = scheduled(db, scope.tenant_id, datetime.now(UTC))
    return outcome(counters={"visits": seen, "drafts": drafted})


def free(row: SupplierVisit) -> None:
    row.bill_id = row.line_id = row.carried_by = row.said_bill = None
    row.by_hand = True
    row.standing = VisitStanding.SET_ASIDE


def _same_line(
    session: Session, bill: SupplierBill, line_id: UUID | None, on: UUID
) -> UUID | None:
    """The line of bill ``on`` with the number of ``line_id``: our sheet and
    their invoice for it number their lines alike."""
    old = None if line_id is None else session.get(SupplierBillLine, line_id)
    if old is None:
        return None
    return session.scalar(
        select(SupplierBillLine.id).where(
            SupplierBillLine.tenant_id == bill.tenant_id,
            SupplierBillLine.bill == on,
            SupplierBillLine.line == old.line,
        )
    )


@event.listens_for(Session, "before_flush")
def _follow_the_bill(
    session: Session, flush_context: object, instances: object
) -> None:
    """On every road: a cancelled or wholly reversed bill and a deleted line
    free their visits, for a person to decide. A credit or a returned payment
    changes nothing here."""
    moved: list[tuple[SupplierBill, str]] = []
    lines: list[SupplierBillLine] = []
    for row in session.dirty:
        if isinstance(row, SupplierBill):
            history = inspect(row).attrs.status.history
            if history.has_changes():
                moved.append((row, str(getattr(row.status, "value", row.status))))
    for gone in session.deleted:
        if isinstance(gone, SupplierBillLine):
            lines.append(gone)
        elif isinstance(gone, SupplierBill):
            moved.append((gone, "cancelled"))
    if not moved and not lines:
        return
    with session.no_autoflush:
        for line in lines:
            for visit in session.scalars(
                select(SupplierVisit).where(
                    SupplierVisit.tenant_id == line.tenant_id,
                    SupplierVisit.line_id == line.id,
                )
            ):
                free(visit)
        for bill, status in moved:
            visits = rows_of(session, bill.tenant_id, bill.id)
            if status == "booked":
                for each in visits:
                    paid: SupplierVisit = each
                    paid.standing = VisitStanding.BILLED
                said = note_of(session, bill.tenant_id, bill.id)
                if said is not None and said.difference_of is not None:
                    # their invoice has taken our sheet's place
                    for each in rows_of(session, bill.tenant_id, said.difference_of):
                        over: SupplierVisit = each
                        over.carried_by = _same_line(
                            session, bill, over.line_id or over.carried_by, bill.id
                        )
                        over.bill_id, over.line_id = bill.id, None
                        over.standing = VisitStanding.BILLED
            elif status in ("cancelled", "reversed"):
                said = note_of(session, bill.tenant_id, bill.id)
                sheet = (
                    session.get(SupplierBill, said.difference_of)
                    if said is not None and said.difference_of is not None
                    else None
                )
                for each in visits:
                    kept: SupplierVisit = each
                    if (
                        sheet is not None
                        and str(sheet.status) == "booked"
                        and kept.standing == VisitStanding.BILLED
                        and kept.said_bill != bill.id
                    ):
                        # our paid sheet stands: its visits are billed there
                        # still. One put on this bill only was never on it
                        kept.carried_by = _same_line(
                            session, bill, kept.carried_by, sheet.id
                        )
                        kept.bill_id, kept.line_id = sheet.id, None
                        kept.standing = VisitStanding.BILLED
                    else:
                        free(kept)
            else:
                for each in visits:
                    back: SupplierVisit = each
                    back.standing = VisitStanding.DRAFTED


@event.listens_for(Session, "before_flush")
def _not_billed_twice(
    session: Session, flush_context: object, instances: object
) -> None:
    """A visit another application has goes on no bill here, on any road."""
    put = [
        row
        for row in [*session.new, *session.dirty]
        if isinstance(row, SupplierVisit)
        and row.bill_id is not None
        and inspect(row).attrs.bill_id.history.has_changes()
    ]
    if not put:
        return
    with session.no_autoflush:
        for row in put:
            found = session.scalar(
                _held_elsewhere().where(
                    ContractorWork.tenant_id == row.tenant_id,
                    ContractorWork.visit_id == row.visit_id,
                )
            )
            if found is not None:
                raise ConflictError(
                    f"Visit {row.visit_number} is with the finance application: "
                    "it is billed there, not here."
                )


class BilledRoad:
    """``work_orders.billed``."""

    def billed(self, db: Session, tenant_id: UUID) -> set[UUID]:
        """Whose cost the booked bill already counts, so that a project has it
        once (D-1046, D-1089): a project's visit counts where its own line, or
        the line said to carry it, names a project itself or through its
        order."""
        line = SupplierBillLine
        found = db.execute(
            select(SupplierVisit, line)
            .join(SupplierBill, SupplierBill.id == SupplierVisit.bill_id)
            .outerjoin(
                line,
                and_(
                    line.tenant_id == tenant_id,
                    line.bill == SupplierVisit.bill_id,
                    line.id
                    == func.coalesce(SupplierVisit.line_id, SupplierVisit.carried_by),
                ),
            )
            .where(
                SupplierVisit.tenant_id == tenant_id,
                SupplierBill.status == "booked",
            )
        ).all()
        ordered_for = bound_project_lines()
        ordered: set[str] = set()
        if ordered_for is not None:
            for project in {row.project_id for row, _ in found if row.project_id}:
                ordered.update(map(str, ordered_for(db, tenant_id, project)))
        return {
            row.visit_id
            for row, own in found
            if row.project_id is None
            or (
                own is not None
                and (own.project_id is not None or str(own.order_line) in ordered)
            )
        }

    def stands(self, db: Session, tenant_id: UUID, visit_id: UUID) -> bool:
        """Booked, so whoever asked for it keeps the amount approved. Asked with
        the bill held, so that this and "Book" can't both pass (D-1041)."""
        _, bill = _held_row(db, tenant_id, visit_id)
        return bill is not None and str(bill.status) == "booked"

    def why_held(self, db: Session, tenant_id: UUID, visit_id: UUID) -> str:
        """Why the visit can't come off its bill; "" where it can."""
        row = _row(db, tenant_id, visit_id)
        if row is None or row.bill_id is None:
            return ""
        bill = db.get(SupplierBill, row.bill_id)
        assert bill is not None
        return _held(db, tenant_id, row, bill)

    def release(self, db: Session, tenant_id: UUID, visit_id: UUID) -> None:
        """The visit is no longer approved: its line leaves our untouched
        draft, anything else refuses. Judged again under the locks."""
        with told(db, "payables", "payables_services"):
            row, bill = _held_row(db, tenant_id, visit_id)
            if row is None:
                return
            if bill is not None:
                if why := _held(db, tenant_id, row, bill):
                    raise ConflictError(why)
                _leave(db, tenant_id, row, bill)
            left: SupplierVisit = row
            if left.standing != VisitStanding.SALARY:
                left.standing = VisitStanding.NOT_APPROVED
            db.flush()


def _row(
    db: Session, tenant_id: UUID, visit_id: UUID, *, lock: bool = False
) -> SupplierVisit | None:
    query = select(SupplierVisit).where(
        SupplierVisit.tenant_id == tenant_id, SupplierVisit.visit_id == visit_id
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def _held_row(
    db: Session, tenant_id: UUID, visit_id: UUID
) -> tuple[SupplierVisit | None, SupplierBill | None]:
    """The visit's row and its bill, both held and read again: the bill before
    the visit, as every road takes them."""
    found = _row(db, tenant_id, visit_id)
    if found is None:
        return None, None
    stood = found.bill_id
    bill = None
    if stood is not None:
        bill = db.get(SupplierBill, stood, with_for_update=True, populate_existing=True)
    row = _row(db, tenant_id, visit_id, lock=True)
    assert row is not None
    if row.bill_id != stood:
        raise ConflictError("The visit was billed meanwhile: press again.")
    return row, bill


def _held(db: Session, tenant_id: UUID, row: SupplierVisit, bill: SupplierBill) -> str:
    """The one rule for every press that takes an approval off a visit."""
    number, status = bill.number, str(bill.status)
    if status == "booked" and row.said_bill == bill.id:
        return (
            f"It is said to be paid by the booked bill {number}: say It was not "
            "this bill first."
        )
    if status == "booked":
        return f"It is on the booked bill {number}: reverse that bill first."
    if status != "draft":
        return (
            f"It is on bill {number}, which waits for approval: send that bill "
            "back first."
        )
    if row.line_id is None or not _untouched(db, tenant_id, bill):
        return (
            f"It is on draft bill {number}, which a person changed: take the visit "
            "off that bill, or cancel the bill, first."
        )
    return ""


def _leave(
    db: Session, tenant_id: UUID, row: SupplierVisit, bill: SupplierBill
) -> None:
    """The line goes, and the draft stays one nobody has touched."""
    by_hand = row.by_hand
    line = db.get(SupplierBillLine, row.line_id)
    assert line is not None
    db.delete(line)
    db.flush()  # the deleted line frees the visit
    row.by_hand = by_hand  # approved anew, it is billed like any other
    said = note(db, tenant_id, bill.id)
    said.made_digest = made_content(db, tenant_id, bill.id)
    # the schedule counts from when a draft was last made: this makes none
    flag_modified(said, "updated_at")


# ------------------------------------------------------------------ drafting


@dataclass(frozen=True, slots=True)
class Group:
    supplier: UUID
    currency: str
    visits: tuple[UUID, ...]
    total: Decimal
    #: A person ticked these very visits; else only what needs no tick.
    ticked: bool = False


def ready(
    db: Session,
    tenant_id: UUID,
    ids: Sequence[UUID] | None = None,
    *,
    ticked: bool | None = None,
) -> list[Group]:
    """One group for each contractor and currency, of ``ids`` where given.
    Without ``ticked`` said, naming ids is ticking them; unticked, only what
    may be billed without a tick."""
    if ticked is None:
        ticked = ids is not None
    where = [
        SupplierVisit.tenant_id == tenant_id,
        SupplierVisit.bill_id.is_(None),
        SupplierVisit.supplier.is_not(None),
        SupplierVisit.visit_id.not_in(
            _held_elsewhere().where(ContractorWork.tenant_id == tenant_id)
        ),
    ]
    # a received visit whose contractor or project is not matched waits
    where.append(
        SupplierVisit.visit_id.not_in(
            select(ContractorReceived.id).where(
                ContractorReceived.tenant_id == tenant_id,
                ContractorReceived.waits.is_not(None),
            )
        )
    )
    if ids is not None:
        where.append(SupplierVisit.id.in_(ids))
    if ticked:
        where.append(SupplierVisit.standing.in_(FREE_STANDINGS))
    else:
        where += [
            SupplierVisit.standing == VisitStanding.WAITING,
            SupplierVisit.by_hand.is_(False),
        ]
    held: dict[tuple[UUID, str], list[SupplierVisit]] = {}
    for row in db.scalars(
        select(SupplierVisit)
        .where(*where)
        .order_by(SupplierVisit.visit_day, SupplierVisit.visit_number)
    ):
        assert row.supplier is not None
        held.setdefault((row.supplier, row.currency_code), []).append(row)
    return [
        Group(
            supplier,
            code,
            tuple(r.id for r in rows),
            sum((Decimal(r.approved) for r in rows), Decimal(0)),
            ticked,
        )
        for (supplier, code), rows in sorted(held.items(), key=lambda x: str(x[0]))
    ]


def _open_sheet(db: Session, tenant_id: UUID, group: Group) -> SupplierBill | None:
    """Our draft nobody has touched since it was made takes later visits."""
    for bill in db.scalars(
        select(SupplierBill)
        .where(
            SupplierBill.tenant_id == tenant_id,
            SupplierBill.supplier == group.supplier,
            SupplierBill.currency_code == group.currency,
            SupplierBill.visit_sheet.is_(True),
            SupplierBill.status == "draft",
        )
        .order_by(SupplierBill.number)
        .with_for_update()
    ):
        if _untouched(db, tenant_id, bill):
            return bill
    return None


def _still_stands(row: SupplierVisit, found: Any, group: Group) -> bool:
    """Read under the lock: still free, still approved as the register says,
    still this company's in this currency, and ticked where it has to be."""
    if row.bill_id is not None or row.standing not in FREE_STANDINGS:
        return False
    if not group.ticked and (
        row.standing != VisitStanding.WAITING
        or row.by_hand
        or getattr(found, "tick", False)
    ):
        return False
    if getattr(found, "waits", ""):
        return False
    if row.supplier != group.supplier or row.currency_code != group.currency:
        return False
    return _as_approved(row, found, group.supplier)


def _as_approved(row: SupplierVisit, found: Any, supplier: UUID) -> bool:
    """The register's approval is still the source's, for this company."""
    return (
        found is not None
        and not found.own_staff
        # received: the source must still name this company
        and (
            found.payee_id == supplier
            if received(found)
            else found.payee_id in (None, supplier)
        )
        and _aware(found.approved_at) == _aware(row.approved_at)
        and found.amount == row.approved
        and found.currency == row.currency_code
    )


def approval_stands(
    db: Session, tenant_id: UUID, row: SupplierVisit, supplier: UUID
) -> bool:
    """The source asked, as drafting asks it."""
    source = visit_source(db, tenant_id)
    if source is None:
        return False
    found = source.approved(db, tenant_id, [row.visit_id])
    return _as_approved(row, found[0] if found else None, supplier)


def bill_for(db: Session, bill: SupplierBill) -> Decimal:
    """What the bill is for before tax: its lines less the booked credits typed
    against it."""
    lines = sum(
        (x.billed * x.unit_price for x in _lines(db, bill.tenant_id, bill.id)),
        Decimal(0),
    )
    credited = db.execute(
        select(SupplierCreditLine.credited, SupplierCreditLine.unit_price)
        .join(SupplierCredit, SupplierCredit.id == SupplierCreditLine.credit)
        .where(
            SupplierCredit.tenant_id == bill.tenant_id,
            SupplierCreditLine.tenant_id == bill.tenant_id,
            SupplierCredit.bill == bill.id,
            SupplierCredit.status == "booked",
        )
    ).all()
    return lines - sum((qty * price for qty, price in credited), Decimal(0))


def draft(db: Session, tenant_id: UUID, now: datetime, group: Group) -> UUID:
    """The group's visits as lines of a draft bill, with no tax said."""
    with conflict_savepoint(db):
        bill = _open_sheet(db, tenant_id, group)
        # the bill first, then the visits: the order every road takes
        visits = list(
            db.scalars(
                select(SupplierVisit)
                .where(
                    SupplierVisit.tenant_id == tenant_id,
                    SupplierVisit.id.in_(group.visits),
                )
                .order_by(SupplierVisit.visit_day, SupplierVisit.visit_number)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        source = visit_source(db, tenant_id)
        standing = {
            found.id: found
            for found in (
                []
                if source is None
                else source.approved(db, tenant_id, [v.visit_id for v in visits])
            )
        }
        if (
            len(visits) != len(group.visits)
            or sum((Decimal(v.approved) for v in visits), Decimal(0)) != group.total
            or not all(
                _still_stands(v, standing.get(v.visit_id), group) for v in visits
            )
        ):
            raise ConflictError(
                "A visit changed meanwhile: look at the list again and press again."
            )
        if bill is None:
            today = company_day(db, tenant_id, now)
            bill = SupplierBill(
                id=uuid4(),
                tenant_id=tenant_id,
                supplier=group.supplier,
                supplier_number=f"OWN-{uuid4().hex[:12]}",
                billed_on=today,
                received_on=today,
                currency_code=group.currency,
                visit_sheet=True,
            )
            db.add(bill)
            db.flush()
            bill.supplier_number = bill.sheet_number = f"OWN-{bill.number}"
        last = max(
            (
                x.line
                for x in db.scalars(
                    select(SupplierBillLine).where(
                        SupplierBillLine.tenant_id == tenant_id,
                        SupplierBillLine.bill == bill.id,
                    )
                )
            ),
            default=0,
        )
        for number, visit in enumerate(visits, start=last + 1):
            line = SupplierBillLine(
                id=uuid4(),
                tenant_id=tenant_id,
                bill=bill.id,
                line=number,
                description=f"Visit {visit.visit_number}, {visit.visit_day}",
                billed=Decimal(1),
                unit_price=visit.approved,
                tax=Decimal(0),
                expense_account="",
                project_id=visit.project_id,
            )
            db.add(line)
            taken: SupplierVisit = visit
            taken.bill_id, taken.line_id = bill.id, line.id
            taken.standing = VisitStanding.DRAFTED
        db.flush()
        note(db, tenant_id, bill.id).made_digest = made_content(db, tenant_id, bill.id)
        db.flush()
    return bill.id


# ------------------------------------------------------------------- advances


def unused_advances(
    db: Session, tenant_id: UUID, supplier: UUID, currency: str
) -> list[SupplierAdvance]:
    """Paid ahead without an order: no bill takes these off by itself."""
    return [
        advance
        for advance in db.scalars(
            select(SupplierAdvance)
            .where(
                SupplierAdvance.tenant_id == tenant_id,
                SupplierAdvance.supplier == supplier,
                SupplierAdvance.currency_code == currency,
                SupplierAdvance.status == "paid",
                SupplierAdvance.purchase_order.is_(None),
            )
            .order_by(SupplierAdvance.paid_on, SupplierAdvance.number)
        )
        if advance_left(advance) > 0
    ]


def advance_total(db: Session, tenant_id: UUID, bill: SupplierBill) -> Decimal:
    return sum(
        (
            advance_left(a)
            for a in unused_advances(db, tenant_id, bill.supplier, bill.currency_code)
        ),
        Decimal(0),
    )


def take_off_advances(ctx: ListContext, bill_id: UUID, invoice: Any, key: str) -> None:
    """After a bill is booked, where a person said the advances come off it."""
    said = note_of(ctx.db, ctx.tenant_id, bill_id)
    bill = ctx.db.get(SupplierBill, bill_id)
    if said is None or bill is None or said.advances_choice != "take_off":
        return
    day = company_day(ctx.db, ctx.tenant_id, ctx.now)
    for advance in unused_advances(
        ctx.db, ctx.tenant_id, bill.supplier, bill.currency_code
    ):
        for due in ctx.db.scalars(
            select(PaymentObligation)
            .where(
                PaymentObligation.tenant_id == ctx.tenant_id,
                PaymentObligation.invoice_id == invoice.id,
            )
            .order_by(PaymentObligation.sequence)
        ).all():
            ctx.db.refresh(due)
            amount = min(advance_left(advance), due.outstanding_amount)
            if amount <= 0:
                continue
            use = SupplierAdvanceUse(
                tenant_id=ctx.tenant_id,
                advance=advance.id,
                obligation=str(due.id),
                used_on=day,
                currency_code=advance.currency_code,
                taken=amount,
            )
            ctx.db.add(use)
            ctx.db.flush()
            carry_out(
                ctx,
                SupplierAdvanceUse,
                "apply",
                use.id,
                key=Key("form", f"{key}:{use.id}"),
            )
            ctx.db.refresh(advance)


# --------------------------------------------------- what holds a booking back


def _has_visits_waiting(db: Session, tenant_id: UUID, supplier: UUID) -> bool:
    source = visit_source(db, tenant_id)
    if source is None or not billing_on(db, tenant_id):
        return False
    rows = {
        r.visit_id: r
        for r in db.scalars(
            select(SupplierVisit).where(SupplierVisit.tenant_id == tenant_id)
        )
    }
    away = set(
        db.scalars(_held_elsewhere().where(ContractorWork.tenant_id == tenant_id))
    )
    for visit in source.approved(db, tenant_id):
        row = rows.get(visit.id)
        if visit.id in away or (row is not None and row.bill_id is not None):
            continue
        if visit.own_staff:
            continue
        payee = visit.payee_id
        if payee is None and row is not None and not received(visit):
            payee = row.supplier
        if payee == supplier:
            return True
        if payee is None and supplier in candidates(
            db, tenant_id, visit.installer_id, visit.day
        ):
            return True
    return False


def _sheet_open(db: Session, tenant_id: UUID, bill: SupplierBill) -> bool:
    """A sheet of ours to this supplier that their invoice has not answered."""
    answered = (
        select(SupplierVisitBill.difference_of)
        .join(SupplierBill, SupplierBill.id == SupplierVisitBill.bill_id)
        .where(
            SupplierVisitBill.tenant_id == tenant_id,
            SupplierVisitBill.difference_of.is_not(None),
            SupplierBill.status == "booked",
        )
    )
    return (
        db.scalar(
            select(SupplierBill.id)
            .where(
                SupplierBill.tenant_id == tenant_id,
                SupplierBill.supplier == bill.supplier,
                SupplierBill.visit_sheet.is_(True),
                SupplierBill.status.in_(("draft", "waiting", "booked")),
                SupplierBill.id != bill.id,
                SupplierBill.id.not_in(answered),
                select(SupplierBillLine.id)
                .where(
                    SupplierBillLine.tenant_id == tenant_id,
                    SupplierBillLine.bill == SupplierBill.id,
                )
                .exists(),
            )
            .limit(1)
        )
        is not None
    )


def asks_about_visits(db: Session, bill: SupplierBill) -> bool:
    """Whether this bill waits for "for these visits" or "not for visits"."""
    tenant = bill.tenant_id
    said = note_of(db, tenant, bill.id)
    if rows_of(db, tenant, bill.id) or (said and said.difference_of):
        return False
    return _sheet_open(db, tenant, bill) or _has_visits_waiting(
        db, tenant, bill.supplier
    )


def _lines(db: Session, tenant_id: UUID, bill_id: UUID) -> list[SupplierBillLine]:
    return list(
        db.scalars(
            select(SupplierBillLine).where(
                SupplierBillLine.tenant_id == tenant_id,
                SupplierBillLine.bill == bill_id,
            )
        )
    )


def _known(row: SupplierVisit) -> datetime:
    return _aware(row.known_at or row.approved_at)


def earlier_bills(db: Session, bill: SupplierBill) -> list[SupplierBill]:
    """The contractor's bills booked since the first day of this draft's visits
    that may still have paid one of them before its approval was known here
    (D-891): one that names no visit and was answered about by nobody, or one
    whose visits don't take up what it is for (D-1045). Asked of every draft
    that carries visits, their invoice as our sheet."""
    tenant = bill.tenant_id
    rows = rows_of(db, tenant, bill.id)
    if not rows:
        return []
    first = min(r.visit_day for r in rows)
    # an answer given before the last of these approvals was known here said
    # nothing about it: that bill is named again (D-923)
    latest = max(_known(r) for r in rows)
    answered = [
        said.bill_id
        for said in db.scalars(
            select(SupplierVisitBill).where(SupplierVisitBill.tenant_id == tenant)
        )
        if said.difference_of is not None
        or (
            said.not_for_digest is not None
            and said.not_for_at is not None
            and _aware(said.not_for_at) >= latest
        )
    ]
    found = list(
        db.scalars(
            select(SupplierBill)
            .where(
                SupplierBill.tenant_id == tenant,
                SupplierBill.supplier == bill.supplier,
                SupplierBill.visit_sheet.is_(False),
                SupplierBill.status == "booked",
                or_(SupplierBill.billed_on >= first, SupplierBill.received_on >= first),
            )
            .order_by(SupplierBill.number)
        )
    )
    named: dict[UUID, Decimal] = {}
    for held in db.scalars(
        select(SupplierVisit).where(
            SupplierVisit.tenant_id == tenant,
            SupplierVisit.bill_id.in_([x.id for x in found]),
        )
    ):
        assert held.bill_id is not None
        named[held.bill_id] = named.get(held.bill_id, Decimal(0)) + held.approved
    # a bill that names visits is asked about while anything of it is left,
    # whatever was answered when it was booked: no tolerance here
    return [
        x
        for x in found
        if (bill_for(db, x) > named[x.id] if x.id in named else x.id not in answered)
    ]


def earlier_digest(db: Session, bill: SupplierBill) -> str:
    """What "those pay none of these visits" was said about: the sheet as it
    stands and those bills. One more bill asks again."""
    said = [content(db, bill.tenant_id, bill.id)]
    said += sorted(str(x.id) for x in earlier_bills(db, bill))
    return sha256("|".join(said).encode()).hexdigest()


def paid_sheet_rest(db: Session, credit: Any, invoice: Any) -> bool:
    """The credit that takes our sheet back, set on their bill for it: what is
    left of it is money already paid, so tax that waits for payment is released
    as for money (D-888)."""
    if credit.original_invoice_id == invoice.id:
        return False
    return any(
        str(invoice.procurement_ref) == f"supplier_bill:{bill_id}"
        and number.upper() == credit.number
        for bill_id, number in db.execute(
            select(SupplierVisitBill.bill_id, SupplierCredit.number)
            .join(
                SupplierCredit, SupplierCredit.id == SupplierVisitBill.difference_credit
            )
            .where(SupplierVisitBill.tenant_id == credit.tenant_id)
        )
    )


def taxed_part(
    db: Session, tenant_id: UUID, bill_id: UUID, invoice: Any, pay: Decimal
) -> Decimal:
    """What tax is withheld on when ``pay`` of this bill is paid. On their bill
    for our sheet, what was withheld when the sheet was paid counts (D-889)."""
    plain = Decimal(pay * invoice.subtotal / invoice.total_amount)
    said = note_of(db, tenant_id, bill_id)
    if said is None or said.difference_of is None or said.difference_credit is None:
        return plain
    credit = db.get(SupplierCredit, said.difference_credit)
    sheet = db.scalar(
        select(SupplierInvoice.id).where(
            SupplierInvoice.tenant_id == tenant_id,
            SupplierInvoice.procurement_ref == f"supplier_bill:{said.difference_of}",
        )
    )
    if credit is None or sheet is None:
        return plain
    set_off = Decimal(
        db.scalar(
            select(func.coalesce(func.sum(CreditApplication.amount), 0))
            .join(CreditNote, CreditNote.id == CreditApplication.credit_note_id)
            .join(
                PaymentObligation,
                PaymentObligation.id == CreditApplication.obligation_id,
            )
            .where(
                CreditApplication.tenant_id == tenant_id,
                CreditNote.number == credit.number.upper(),
                PaymentObligation.invoice_id == invoice.id,
                CreditApplication.id.not_in(
                    select(CreditApplicationReversal.application_id).where(
                        CreditApplicationReversal.tenant_id == tenant_id
                    )
                ),
            )
        )
    )
    paid_on_sheet = Decimal(
        db.scalar(
            select(func.coalesce(func.sum(SupplierPaymentAllocation.amount), 0))
            .join(
                SupplierPayment,
                SupplierPayment.id == SupplierPaymentAllocation.payment_id,
            )
            .join(
                PaymentObligation,
                PaymentObligation.id == SupplierPaymentAllocation.obligation_id,
            )
            .where(
                SupplierPaymentAllocation.tenant_id == tenant_id,
                PaymentObligation.invoice_id == sheet,
                SupplierPayment.status.in_(("APPROVED", "RECORDED")),
            )
        )
    )
    left = invoice.total_amount - set_off
    if left <= 0:
        return Decimal(0)
    base = max(invoice.subtotal - min(set_off, paid_on_sheet), Decimal(0))
    return Decimal(pay * base / left)


def _line_not_said(
    db: Session,
    bill: SupplierBill,
    visits: Sequence[SupplierVisit],
    said: SupplierVisitBill | None,
) -> str | None:
    """A project's visit is its cost only through a line of the bill (D-1089)."""
    lines = _lines(db, bill.tenant_id, bill.id)
    held = {x.id for x in lines}
    back = " Send it back first." if bill.status == "waiting" else ""
    for row in visits:
        if row.project_id and row.line_id not in held and row.carried_by not in held:
            return (
                f"Say which line of the bill visit {row.visit_number} is: Their "
                f"invoice is for these visits.{back}"
            )
    if said is None or said.difference_of is None:
        return None
    numbers = {x.line for x in lines}
    for row in rows_of(db, bill.tenant_id, said.difference_of):
        line_id = row.line_id or row.carried_by
        old = None if line_id is None else db.get(SupplierBillLine, line_id)
        if row.project_id and old is not None and old.line not in numbers:
            return (
                f"Line {old.line} carries visit {row.visit_number} and is not on "
                f"this bill: keep that line.{back}"
            )
    return None


def why_not_booked(db: Session, bill: SupplierBill) -> str | None:
    """Asked at book, ask and approve, on every road a bill came by."""
    tenant = bill.tenant_id
    visits = rows_of(db, tenant, bill.id)
    said = note_of(db, tenant, bill.id)
    away = set(db.scalars(_held_elsewhere().where(ContractorWork.tenant_id == tenant)))
    for row in visits:
        if row.visit_id in away:
            return (
                f"Visit {row.visit_number} is with the finance application: take it "
                "off this bill."
            )
    source = visit_source(db, tenant)
    if visits and source is not None:
        now = {
            v.id: v for v in source.approved(db, tenant, [r.visit_id for r in visits])
        }
        for row in visits:
            held = now.get(row.visit_id)
            if (
                held is None
                or _aware(held.approved_at) != _aware(row.approved_at)
                or held.amount != row.approved
                or held.currency != row.currency_code
            ):
                return (
                    f"The approval of visit {row.visit_number} changed or was taken "
                    "back: take it off this bill."
                )
            if received(held) and held.payee_id != bill.supplier:
                return (
                    f"Visit {row.visit_number} is now matched to another company, "
                    "or to none: take it off this bill."
                )
            if received(held) and (
                getattr(held, "waits", "") or held.project_id != row.project_id
            ):
                return (
                    f"The project of visit {row.visit_number} is matched otherwise "
                    "now, or not at all: take it off this bill."
                )
    for row in visits:
        if row.supplier != bill.supplier:
            return f"Visit {row.visit_number} is paid to another company."
        if row.currency_code != bill.currency_code:
            return f"Visit {row.visit_number} is in another currency."
    if why := _line_not_said(db, bill, visits, said):
        return why
    if bill.visit_sheet:
        if any((x.tax or 0) > 0 for x in _lines(db, tenant, bill.id)):
            return (
                "Our own visit sheet says no tax: enter the contractor's invoice "
                "to bill tax."
            )
        if not _value(db, tenant, SHEET_BOOKABLE):
            return (
                "Enter the contractor's own invoice first: booking our sheet "
                "without it is switched off."
            )
        needs = db.scalar(
            select(SupplierTerms.needs_invoice).where(
                SupplierTerms.tenant_id == tenant,
                SupplierTerms.supplier == bill.supplier,
            )
        )
        if needs:
            return (
                "This contractor's own invoice is needed before our sheet is "
                "booked: enter it first."
            )
    back = " Send it back first." if bill.status == "waiting" else ""
    if (earlier := earlier_bills(db, bill)) and (
        said is None or said.not_for_digest != earlier_digest(db, bill)
    ):
        numbers = ", ".join(x.number for x in earlier)
        return (
            f"Booked from this contractor since these visits: {numbers}. Where "
            "one of them pays a visit, say It is this booked bill on Visits to "
            f"bill; else answer that they pay none.{back}"
        )
    if asks_about_visits(db, bill) and (
        said is None or said.not_for_digest != content(db, tenant, bill.id)
    ):
        return (
            "Say first whether this invoice is for the contractor's approved "
            "visits: put them on it under Visits to bill, or answer Not for visits."
            f"{back}"
        )
    from dotmac_payables.received import _received_invoice  # it imports visits

    if visits or bill.visit_sheet or _received_invoice(db, tenant, [bill.id]):
        unused = advance_total(db, tenant, bill)
        if unused > 0 and (said is None or said.advances_seen != unused):
            return (
                f"The contractor has {unused:.2f} {bill.currency_code} paid ahead "
                f"and not used: say whether it comes off (Advances).{back}"
            )
    if said is not None and said.difference_credit is not None:
        credit = db.get(SupplierCredit, said.difference_credit)
        if credit is None or str(credit.status) != "booked":
            number = credit.number if credit else ""
            return f"Book the credit {number} that takes our sheet back first."
    return None


def over_approved(db: Session, bill: SupplierBill) -> str | None:
    """Above the approved amounts by more than the tolerance, a bill is not
    simply booked: it goes to whoever may approve an excess."""
    tenant = bill.tenant_id
    said = note_of(db, tenant, bill.id)
    of = said.difference_of if said and said.difference_of else bill.id
    visits = rows_of(db, tenant, of)
    if not visits:
        return None
    net = sum(
        (x.billed * x.unit_price for x in _lines(db, tenant, bill.id)), Decimal(0)
    )
    approved = sum((Decimal(r.approved) for r in visits), Decimal(0))
    allowed = Decimal(int(_value(db, tenant, VISIT_TOLERANCE)))
    if net * 100 > approved * (100 + allowed):
        return (
            f"Before tax this is {net:.2f}, the approved visits are {approved:.2f}: "
            "send it for approval."
        )
    return None


__all__ = [
    "BILL_VISITS",
    "OWN_STAFF",
    "SPECS",
    "SUPPLIER_MEMBERS",
    "VISIT_SOURCE",
    "BilledRoad",
    "Group",
    "PayeeRoad",
    "asks_about_visits",
    "billing_on",
    "candidates",
    "content",
    "draft",
    "job",
    "note",
    "note_of",
    "over_approved",
    "ready",
    "refresh",
    "rows_of",
    "take_off_advances",
    "unused_advances",
    "why_not_booked",
]
