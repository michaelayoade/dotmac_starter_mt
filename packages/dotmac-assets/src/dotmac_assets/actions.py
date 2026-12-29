"""What each action of an asset, a disposal, a run or a vehicle does.

The statuses, rights and reasons are in the definitions (``models``); here is
only what else an action locks and changes, and what it books. A status written
anywhere else is refused by the kernel."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.audit_record import acting
from dotmac_kernel.booking import Booking, Entry, Line, has_books
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from dotmac_kernel.money import DEFAULT_ROUNDING, currency
from dotmac_kernel.record_actions import Act, Step, actions_of
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from dotmac_assets import sale
from dotmac_assets.books import (
    books_of,
    close_book,
    first_of_month,
    last_day,
    moves_to,
    of_kind,
    periods_due,
    record_cost,
    reopen_book,
    take_terms,
    term_of,
    today,
    written_off_states,
    year_lines,
)
from dotmac_assets.contracts import (
    AssetCondition,
    AssetState,
    AssignmentCreate,
    AssignmentEnd,
    AssignmentStatus,
    AssignmentTransfer,
    DisposalMethod,
    MaintenanceCancel,
    MaintenanceComplete,
    MaintenanceStatus,
)
from dotmac_assets.manifest import module
from dotmac_assets.models import (
    Asset,
    AssetAssignment,
    AssetBook,
    AssetCategory,
    AssetCostChange,
    AssetCount,
    AssetCountLine,
    AssetDisposal,
    AssetDisposalBook,
    AssetHandout,
    AssetLifecycleEvent,
    AssetMaintenance,
    AssetValuation,
    BookingStatus,
    BookKind,
    BookOpening,
    CountStatus,
    Found,
    RunStatus,
    ValuationStatus,
    Vehicle,
    VehicleBooking,
    VehicleIncident,
    VehicleStatus,
    Way,
    WriteOffLine,
    WriteOffRun,
)
from dotmac_assets.proof import proof_of
from dotmac_assets.service import (
    AssetConflict,
    _active_assignment,
    _event,
    assign_asset,
    cancel_maintenance,
    complete_maintenance,
    end_assignment,
    move_asset,
    require_disposable,
    start_maintenance,
    transfer_asset,
)
from dotmac_assets.settings import (
    LEAVING_MONTH,
    MOST_MONTHS_BACK,
    SECOND_PERSON_BOOKING,
    SECOND_PERSON_DISPOSAL,
    SECOND_PERSON_WRITE_OFF,
    values_kept,
    values_on,
)
from dotmac_assets.trips import why_not_free
from dotmac_assets.used_up import written_off_in_full
from dotmac_assets.valuation import Change, impair, revalue
from dotmac_assets.value_history import cost_since, next_seq
from dotmac_assets.writeoff import (
    Method,
    Period,
    YearRule,
    charge,
    money_step,
    month_before,
    months_between,
    months_on,
    year_end,
)


def _session(record: Any) -> Session:
    found = object_session(record)
    assert found is not None
    return found


def _who(locked: Any) -> UUID:
    try:
        return UUID(str(locked.actor_id))
    except ValueError:  # a job, which is no person (``writeoff_job``)
        return UUID(int=0)


def _on(value: Act, row: Any, now: datetime) -> date:
    """The day said, else the company's."""
    return value.day or company_day(_session(row), row.tenant_id, now)


def _changed(
    db: Session,
    asset: Asset,
    event: str,
    actor: UUID,
    value: Act,
    source: UUID,
    previous: str | None = None,
    new: str | None = None,
) -> None:
    """A history line. A change of status says from and to (``stood_since``)."""
    _event(
        db,
        tenant_id=asset.tenant_id,
        asset_id=asset.id,
        event_type=event,
        actor_id=actor,
        source_id=source,
        previous_state=previous,
        new_state=new,
        notes=value.reason or None,
    )


def _books(db: Session, tenant_id: UUID, asset_id: UUID) -> Mapping[type, list]:
    books = [book.id for book in books_of(db, tenant_id, asset_id)]
    return {AssetBook: books} if books else {}


def _book_in(locked: Any, book_kind_id: UUID | None) -> Any:
    """The locked asset's book of one kind; None is the ledger's."""
    return next(
        (b for b in locked.all(AssetBook) if b.book_kind_id == book_kind_id), None
    )


def _ledger(locked: Any) -> Any:
    return _book_in(locked, None)


# ── Asset ────────────────────────────────────────────────────────────────────


def _use_from(locked: Any, asset: Any, on: date) -> None:
    """Whether ``on`` may be the day the asset is in use from, with the asset
    and its books locked. The day says which months are written off."""
    db = _session(asset)
    now_day = today(db, asset.tenant_id)
    if on > now_day:
        raise BadRequestError("That day is still to come.")
    if asset.acquired_on is not None and on < asset.acquired_on:
        raise BadRequestError("It was bought after that day.")
    books = locked.all(AssetBook)
    if not books:
        return
    book = _ledger(locked) or books[0]
    if book.start_on is None:
        most = resolve(db, MOST_MONTHS_BACK, tenant_id=asset.tenant_id)
        if (now_day.year - on.year) * 12 + now_day.month - on.month > most:
            raise BadRequestError(
                f"That is more than {most} months back. Record it as an asset "
                "that was running before."
            )
        return
    # back in use: the months it stood still are not charged where the company
    # doesn't write those off (``moves_to``)
    left = db.scalar(
        select(AssetLifecycleEvent.occurred_at)
        .where(
            AssetLifecycleEvent.tenant_id == asset.tenant_id,
            AssetLifecycleEvent.asset_id == asset.id,
            AssetLifecycleEvent.previous_state == AssetState.IN_SERVICE.value,
        )
        .order_by(AssetLifecycleEvent.occurred_at.desc())
        .limit(1)
    )
    out = book.start_on if left is None else company_day(db, asset.tenant_id, left)
    if on < out:
        raise BadRequestError("It went out of use after that day.")


def _put_in_use(locked: Any, asset: Any, value: Act, now: datetime) -> Iterable[Any]:
    db = _session(asset)
    on = value.values["on"]
    _use_from(locked, asset, on)
    moves_to(db, asset, locked.all(AssetBook), AssetState.IN_SERVICE.value, on)
    _event(
        db,
        tenant_id=asset.tenant_id,
        asset_id=asset.id,
        event_type="asset_state_changed",
        actor_id=_who(locked),
        source_id=asset.id,
        previous_state=AssetState(asset.state).value,
        new_state=AssetState.IN_SERVICE.value,
        notes=f"In use since {on.isoformat()}",
    )
    return ()


def _may_leave_use(locked: Any, asset: Any) -> str | None:
    if any(book.written_off > 0 for book in locked.all(AssetBook)):
        return "Part of it is written off already."
    return None


def _not_in_use(locked: Any, asset: Any, value: Act, now: datetime) -> Iterable[Any]:
    for book in locked.all(AssetBook):
        book.start_on = None
        book.written_through = None
    _changed(
        _session(asset),
        asset,
        "asset_state_changed",
        _who(locked),
        value,
        asset.id,
        AssetState(asset.state).value,
        AssetState.REGISTERED.value,
    )
    return ()


def _end_custody(
    locked: Any, asset: Any, value: Act, now: datetime, how: AssignmentStatus
) -> bool:
    db = _session(asset)
    active = _active_assignment(db, asset.tenant_id, asset.id)
    if active is None:
        return False
    back = value.values.get("returned_as")  # asked by "Take back" only
    end_assignment(
        db,
        tenant_id=asset.tenant_id,
        request=AssignmentEnd(
            assignment_id=active.id,
            requested=how,
            expected=AssignmentStatus.ACTIVE,
            ended_on=_on(value, asset, now),
            condition_on_return=AssetCondition(back) if back else None,
            notes=value.reason or None,
            actor_id=_who(locked),
        ),
    )
    return True


def _take_back(locked: Any, asset: Any, value: Act, now: datetime) -> Iterable[Any]:
    if not _end_custody(locked, asset, value, now, AssignmentStatus.RETURNED):
        raise ConflictError("Nobody holds it.", code="blocked")
    return ()


def _report_lost(locked: Any, asset: Any, value: Act, now: datetime) -> Iterable[Any]:
    _end_custody(locked, asset, value, now, AssignmentStatus.LOST)
    _changed(
        _session(asset), asset, "asset_reported_lost", _who(locked), value, asset.id
    )
    return ()


def _marked(event: str, to: AssetState) -> Any:
    def rule(locked: Any, asset: Any, value: Act, now: datetime) -> Iterable[Any]:
        db = _session(asset)
        day = _on(value, asset, now)
        moves_to(db, asset, locked.all(AssetBook), to.value, day)
        was = AssetState(asset.state).value
        _changed(db, asset, event, _who(locked), value, asset.id, was, to.value)
        return ()

    return rule


def _repaired(locked: Any, asset: Any, value: Act, now: datetime) -> Iterable[Any]:
    book = _ledger(locked)
    # Never put in use: it goes back to "not in use".
    never = book is not None and book.start_on is None
    db = _session(asset)
    was = AssetState(asset.state).value
    to = AssetState.REGISTERED if never else AssetState.IN_SERVICE
    if not never:
        day = _on(value, asset, now)
        moves_to(db, asset, locked.all(AssetBook), to.value, day)
    asset.state = to
    _changed(db, asset, "asset_repaired", _who(locked), value, asset.id, was, to.value)
    return ()


def _asset_step(rule: Any, *writes: type, blocked: Any = None, **more: Any) -> Step:
    """``writes``: what this action writes besides the asset. The books are
    locked only where they are written."""
    also = _books if AssetBook in writes else None
    return Step(writes=writes, also=also, rule=rule, blocked=blocked, **more)


# ── Hand out, Move and what it cost ──────────────────────────────────────────


def _id(given: Any) -> UUID | None:
    return UUID(str(given)) if given else None


def _hand_out(locked: Any, asset: Any, value: Act, now: datetime) -> Iterable[Any]:
    db = _session(asset)
    entering = AssetState(asset.state) in {AssetState.REGISTERED, AssetState.IN_STORE}
    active = _active_assignment(db, asset.tenant_id, asset.id)
    holder = UUID(str(value.values["holder"]))
    on = value.values["on"]
    place = _id(value.values.get("place"))
    if entering:  # its day starts the write-off too
        _use_from(locked, asset, on)
        moves_to(db, asset, locked.all(AssetBook), AssetState.IN_SERVICE.value, on)
    if active is None:
        assign_asset(
            db,
            tenant_id=asset.tenant_id,
            request=AssignmentCreate(
                asset_id=asset.id,
                custodian_id=holder,
                starts_on=on,
                location_id=place,
                actor_id=_who(locked),
            ),
        )
    else:
        # A hand-out that ends as "Passed on".
        transfer_asset(
            db,
            tenant_id=asset.tenant_id,
            request=AssignmentTransfer(
                assignment_id=active.id,
                new_custodian_id=holder,
                transferred_on=on,
                new_location_id=place,
                actor_id=_who(locked),
            ),
        )
    return ()


def _move(locked: Any, asset: Any, value: Act, now: datetime) -> Iterable[Any]:
    move_asset(
        _session(asset),
        tenant_id=asset.tenant_id,
        asset_id=asset.id,
        location_id=_id(value.values["place"]),
        actor_id=_who(locked),
        occurred_at=now,
    )
    return ()


def _cost(locked: Any, asset: Any, value: Act, now: datetime) -> Iterable[Any]:
    if asset.bought_ref:  # typed by hand it would part from what was paid
        raise BadRequestError(
            "Its cost came with the purchase. A later price corrects it."
        )
    proof = proof_of(_session(asset), asset.tenant_id, value.values.get("proof"))
    book = record_cost(
        _session(asset),
        tenant_id=asset.tenant_id,
        asset_id=asset.id,
        category_id=UUID(str(value.values["category"])),
        cost=Decimal(value.values["cost"]),
        currency=str(value.values["currency"]).strip().upper(),
    )
    book.cost_proof = proof
    return ()


ASSET_ACTIONS = actions_of(
    Asset,
    module=module,
    steps={
        "put_in_use": _asset_step(_put_in_use, AssetBook, AssetLifecycleEvent),
        "not_in_use": _asset_step(
            _not_in_use, AssetBook, AssetLifecycleEvent, blocked=_may_leave_use
        ),
        "take_back": _asset_step(_take_back, AssetAssignment, AssetLifecycleEvent),
        "report_lost": _asset_step(_report_lost, AssetAssignment, AssetLifecycleEvent),
        "report_faulty": _asset_step(
            _marked("asset_reported_faulty", AssetState.FAULTY),
            AssetBook,
            AssetLifecycleEvent,
        ),
        "send_to_repair": _asset_step(
            _marked("asset_sent_to_repair", AssetState.UNDER_REPAIR),
            AssetBook,
            AssetLifecycleEvent,
        ),
        "mark_repaired": _asset_step(_repaired, AssetBook, AssetLifecycleEvent),
        "hand_out": _asset_step(
            _hand_out,
            AssetBook,
            AssetAssignment,
            AssetHandout,
            AssetLifecycleEvent,
        ),
        "move": _asset_step(_move, AssetLifecycleEvent),
        "record_cost": _asset_step(_cost, AssetBook, offered=values_kept),
    },
)


# ── Maintenance ──────────────────────────────────────────────────────────────


def _asset_of_maintenance(
    db: Session, tenant_id: UUID, maintenance_id: UUID
) -> Mapping[type, list]:
    found = db.scalar(
        select(AssetMaintenance.asset_id).where(
            AssetMaintenance.tenant_id == tenant_id,
            AssetMaintenance.id == maintenance_id,
        )
    )
    return {} if found is None else {Asset: [found]}


def _asset_and_books_of_maintenance(
    db: Session, tenant_id: UUID, maintenance_id: UUID
) -> Mapping[type, list]:
    found = _asset_of_maintenance(db, tenant_id, maintenance_id)
    if not found:
        return found
    return {**found, **_books(db, tenant_id, found[Asset][0])}


def _back_from_maintenance(locked: Any, row: Any, day: date) -> None:
    """Where ending the maintenance puts the asset back in use, on ``day``."""
    asset = locked.one(Asset)
    if (
        row.asset_state_before == AssetState.IN_SERVICE.value
        and AssetState(asset.state) is AssetState.OUT_OF_SERVICE
    ):
        books = locked.all(AssetBook)
        moves_to(_session(row), asset, books, AssetState.IN_SERVICE.value, day)


def _start(locked: Any, row: Any, value: Act, now: datetime) -> Iterable[Any]:
    start_maintenance(
        _session(row),
        tenant_id=row.tenant_id,
        maintenance_id=row.id,
        expected=MaintenanceStatus(row.status),
        actor_id=_who(locked),
        started_at=now,
    )
    return ()


def _finish(locked: Any, row: Any, value: Act, now: datetime) -> Iterable[Any]:
    if not str(value.values.get("work_performed") or "").strip():
        raise BadRequestError("Say what was done.")
    done = value.values.get("completed_on") or _on(value, row, now)
    _back_from_maintenance(locked, row, min(done, today(_session(row), row.tenant_id)))
    complete_maintenance(
        _session(row),
        tenant_id=row.tenant_id,
        request=MaintenanceComplete(
            maintenance_id=row.id,
            expected=MaintenanceStatus(row.status),
            completed_on=done,
            work_performed=value.values.get("work_performed") or "",
            next_due_on=value.values.get("next_due_on"),
            actor_id=_who(locked),
        ),
    )
    return ()


def _call_off(locked: Any, row: Any, value: Act, now: datetime) -> Iterable[Any]:
    _back_from_maintenance(locked, row, today(_session(row), row.tenant_id))
    cancel_maintenance(
        _session(row),
        tenant_id=row.tenant_id,
        request=MaintenanceCancel(
            maintenance_id=row.id,
            expected=MaintenanceStatus(row.status),
            reason=value.reason,
            actor_id=_who(locked),
        ),
    )
    return ()


def _maintenance_step(rule: Any, *, books: bool = False) -> Step:
    """``books``: the action can put the asset back in use."""
    if books:
        return Step(
            writes=(Asset, AssetBook, AssetLifecycleEvent),
            also=_asset_and_books_of_maintenance,
            rule=rule,
        )
    return Step(
        writes=(Asset, AssetLifecycleEvent), also=_asset_of_maintenance, rule=rule
    )


MAINTENANCE_ACTIONS = actions_of(
    AssetMaintenance,
    module=module,
    steps={
        "start": _maintenance_step(_start),
        "finish": _maintenance_step(_finish, books=True),
        "cancel": _maintenance_step(_call_off, books=True),
    },
)


# ── Disposal ─────────────────────────────────────────────────────────────────


def _of_disposal(
    db: Session, tenant_id: UUID, disposal_id: UUID
) -> Mapping[type, list]:
    asset_id = db.scalar(
        select(AssetDisposal.asset_id).where(
            AssetDisposal.tenant_id == tenant_id, AssetDisposal.id == disposal_id
        )
    )
    if asset_id is None:
        return {}
    vehicles = db.scalars(
        select(Vehicle.id).where(
            Vehicle.tenant_id == tenant_id, Vehicle.asset_id == asset_id
        )
    ).all()
    return {
        Asset: [asset_id],
        Vehicle: list(vehicles),
        **_books(db, tenant_id, asset_id),
    }


def _same_person(db: Session, locked: Any, spec: Any, maker: UUID) -> bool:
    return maker == _who(locked) and resolve(db, spec, tenant_id=locked.tenant_id)


_without_books = False


def retire_without_books() -> None:
    """For an application with no Accounting: approving a disposal retires the
    asset, and nothing is booked. The application says so; a ledger that was
    only forgotten never does."""
    global _without_books
    _without_books = True


def _values(db: Session, tenant_id: UUID) -> bool:
    return values_on(db, tenant_id)


def _retires_at_approval(db: Session, tenant_id: UUID) -> bool:
    """No books to book it in: no accounting, or values switched off."""
    return _without_books or not _values(db, tenant_id)


def _may_approve(locked: Any, disposal: Any) -> str | None:
    db = _session(disposal)
    if _same_person(db, locked, SECOND_PERSON_DISPOSAL, disposal.requested_by_id):
        return "Another person approves it."
    if _without_books and has_books():
        return "This application has a ledger: it books the disposal."
    if _retires_at_approval(db, disposal.tenant_id):
        try:
            require_disposable(db, disposal.tenant_id, locked.one(Asset))
        except AssetConflict as refused:
            return str(refused).capitalize() + "."
    return None


def _approve(locked: Any, row: Any, value: Act, now: datetime) -> Iterable[Any]:
    row.approved_by_id = _who(locked)
    row.approved_at = now
    asset = locked.one(Asset)
    # Recorded always, also when the one who asked approves.
    own = row.requested_by_id == row.approved_by_id
    _event(
        _session(row),
        tenant_id=row.tenant_id,
        asset_id=asset.id,
        event_type="disposal_approved",
        actor_id=row.approved_by_id,
        source_id=row.id,
        notes="approved by the person who asked" if own else None,
    )
    if _retires_at_approval(_session(row), row.tenant_id):
        day = _on(value, row, now)
        _retire(locked, row, asset, day)
        _changed(
            _session(row),
            asset,
            "disposal_completed",
            _who(locked),
            value,
            row.id,
            row.prior_state,
            AssetState.RETIRED.value,
        )
    return ()


def _may_cancel(locked: Any, row: Any) -> str | None:
    if row.disposed_on is not None:
        return "The asset is already retired."
    billing = sale.partner()
    if billing is not None and row.invoice_draft_id:
        figures = billing.figures(_session(row), row.tenant_id, row.invoice_draft_id)
        if figures is not None and figures.standing == "issued":
            return "Take the invoice back first."
        if billing.open_draft(_session(row), row.tenant_id, row.invoice_draft_id):
            return "Withdraw the sale's invoice draft first: open it, press Withdraw."
    return None


def _cancel(locked: Any, row: Any, value: Act, now: datetime) -> Iterable[Any]:
    asset = locked.one(Asset)
    _changed(_session(row), asset, "disposal_cancelled", _who(locked), value, row.id)
    return ()


def _value(book: Any) -> Decimal:
    return Decimal(0) if book is None else book.cost - book.written_off


def _may_book(locked: Any, row: Any) -> str | None:
    asset, book = locked.one(Asset), _ledger(locked)
    if _without_books:
        return "This application keeps no books."
    if not _values(_session(row), row.tenant_id):
        return "Values are switched off: nothing is booked."
    if row.approved_by_id is None:
        return "It is not approved."
    if row.method == DisposalMethod.SALE.value and (why := _sale_lacks(row)):
        return why
    try:
        require_disposable(_session(row), row.tenant_id, asset)
    except AssetConflict as refused:
        return str(refused).capitalize() + "."
    net = row.proceeds - row.selling_costs
    if book is None:
        return "Record the asset's cost first." if net else None
    if has_books() and (
        book.asset_account_id is None
        or book.written_off_account_id is None
        or book.gain_loss_account_id is None
    ):
        return "The asset's category has no accounts."
    return None


def _invoice_lacks(figures: sale.SaleFigures, row: Any) -> str | None:
    if figures.standing != "issued":
        return "The sale's invoice was taken back."
    if figures.net != row.proceeds:
        return "The invoice says another amount than the money coming in."
    return None


def _used_by_another(row: Any, number: str) -> bool:
    return (
        _session(row).scalar(
            select(AssetDisposal.id)
            .where(
                AssetDisposal.tenant_id == row.tenant_id,
                AssetDisposal.id != row.id,
                AssetDisposal.invoice_ref == number,
                AssetDisposal.status.in_(("booked", "completed")),
            )
            .limit(1)
        )
        is not None
    )


def _sale_lacks(row: Any) -> str | None:
    """A sale is an ordinary invoice or cash sale, which carries the VAT: the
    disposal only takes what that sale booked for it."""
    billing = sale.partner()
    number = (row.invoice_ref or "").strip()
    if billing is not None and row.invoice_draft_id:
        figures = billing.figures(_session(row), row.tenant_id, row.invoice_draft_id)
        if figures is None:
            return "Issue the sale's invoice first."
        if why := _invoice_lacks(figures, row):
            return why
        if _used_by_another(row, figures.number):
            return "That invoice is already on another disposal."
    elif not number:
        return "Say the invoice or receipt of the sale."
    elif billing is not None:
        figures = billing.numbered(_session(row), row.tenant_id, number)
        if figures is None:
            return "There is no invoice with that number."
        if why := _invoice_lacks(figures, row):
            return why
        if _used_by_another(row, number):
            return "That invoice is already on another disposal."
    if row.selling_costs:
        return "Book the cost of selling by its own bill."
    if has_books():
        said = sale.sale_account(_session(row), row.tenant_id)
        if said is None:
            return "Set the account for asset sales in the asset settings first."
        if row.money_account_id != said:
            return "The money of a sale goes to the account its invoice books to."
    return None


def _last_year_due(book: Any, leaving: date) -> date:
    """The years that ended, and the year of leaving where its terms say so."""
    rule = YearRule.of(book.yearly)
    end = year_end(leaving, rule.year_start_month)
    if not rule.disposal_year_counts:
        end = end.replace(year=end.year - 1)
    return end


def _missing_write_off(book: Any, day: date, how: str) -> tuple[Decimal, int]:
    """The ended months not yet run, then the month of leaving as ``how`` says."""
    nothing = Decimal(0), 0
    if book.status != "active" or book.written_through is None:
        return nothing
    leaving = first_of_month(day)
    if book.written_through >= leaving:
        return nothing
    if book.yearly is not None:
        amount, years = periods_due(book, _last_year_due(book, leaving))
        return (amount, years) if amount > 0 else nothing
    said = {
        "residual": book.residual_value,
        "months": book.months,
        "method": Method(book.method),
        "minor": currency(book.currency_code).minor_units,
    }
    value = book.cost - book.written_off
    ended = months_between(book.written_through, month_before(day))
    amount, months = charge(value=value, taken=book.months_taken, periods=ended, **said)
    if how != "none":
        part, one = charge(
            value=value - amount,
            taken=book.months_taken + months,
            periods=1,
            **said,
        )
        if how == "days":
            part = (part * day.day / last_day(leaving).day).quantize(
                money_step(book.currency_code), ROUND_HALF_UP
            )
        if part > 0:
            amount, months = amount + part, months + one
    return (amount, months) if amount > 0 else nothing


def _retire(locked: Any, row: Any, asset: Any, day: date) -> None:
    if day < row.requested_on:
        raise BadRequestError("The disposal date is before its request.")
    if day > today(_session(row), row.tenant_id):
        raise BadRequestError("The disposal date is still to come.")
    db = _session(row)
    books = locked.all(AssetBook)
    # a month written off after it left would stay as write-off
    for book in books:
        through = book.written_through
        if book.status == "active" and through and through > first_of_month(day):
            raise BadRequestError(
                f"Reverse the write-off run of {through:%B %Y} first."
            )
    net = row.proceeds - row.selling_costs
    # what leaves is written off up to its leaving first, so it is no loss
    if AssetState(asset.state).value in written_off_states(db, row.tenant_id):
        how = resolve(db, LEAVING_MONTH, tenant_id=row.tenant_id)
        taken = {}
        for book in books:
            amount, months = _missing_write_off(book, day, how)
            if amount:
                # only what takes write-off needs its account: land never does
                if (
                    has_books()
                    and book.book_kind_id is None
                    and book.expense_account_id is None
                ):
                    raise BadRequestError("The asset's category has no accounts.")
                said = {"amount": str(amount), "months": months}
                if book.yearly is not None:  # before the book moves
                    due = _last_year_due(book, first_of_month(day))
                    said["years"] = year_lines(book, due)
                book.written_off += amount
                book.months_taken += months
                taken[str(book.id)] = said
        row.caught_up = taken or None
    row.disposed_on = day
    row.completed_by_id = _who(locked)
    row.prior_state = AssetState(asset.state).value
    asset.state = AssetState.RETIRED
    asset.custodian_id = None
    for book in books:
        if book.book_kind_id is not None and book.status == "active":
            _session(row).add(
                AssetDisposalBook(
                    tenant_id=row.tenant_id,
                    disposal_id=row.id,
                    book_kind_id=book.book_kind_id,
                    cost=book.cost,
                    written_off=book.written_off,
                    value=_value(book),
                    gain_or_loss=net - _value(book),
                )
            )
        book.status = "derecognized"
    for vehicle in locked.all(Vehicle):
        vehicle.status = VehicleStatus.DISPOSED


def _book_disposal(locked: Any, row: Any, value: Act, now: datetime) -> Iterable[Any]:
    asset, book = locked.one(Asset), _ledger(locked)
    billing = sale.partner()
    if billing is not None and row.invoice_draft_id:
        figures = billing.figures(_session(row), row.tenant_id, row.invoice_draft_id)
        if figures is not None:
            row.invoice_ref = figures.number
    _retire(locked, row, asset, value.values.get("disposed_on") or _on(value, row, now))
    row.value_at_disposal = _value(book)
    row.gain_or_loss = row.proceeds - row.selling_costs - row.value_at_disposal
    _changed(
        _session(row),
        asset,
        "disposal_completed",
        _who(locked),
        value,
        row.id,
        row.prior_state,
        AssetState.RETIRED.value,
    )
    return ()


def booked_line(
    account: UUID | None, purpose: str, category: UUID | None, amount: Decimal
) -> Line:
    """``amount`` above nought is a debit. Where the application has no books,
    what the account is for is kept in its place, so that it can be found when
    there are books. The purpose is a role of `catalogue_data`."""
    debit, credit = (amount, Decimal(0)) if amount > 0 else (Decimal(0), -amount)
    if has_books():
        return Line(account, debit=debit, credit=credit)
    return Line(
        role=purpose,
        # a role is chosen by category; "*" answers one the books don't know
        keys=(("asset_category", "none" if category is None else str(category)),),
        debit=debit,
        credit=credit,
    )


def disposal_entry(locked: Any, value: Act, row: Any) -> Entry | None:
    """Value out, money in, and only the difference as gain or loss."""
    book = _ledger(locked)
    if book is None:
        return None
    net = row.proceeds - row.selling_costs
    gain = net - (book.cost - book.written_off)
    # what was impaired sits in its own account
    held = book.impaired + book.reserve_used
    sides = (
        (book.written_off_account_id, "written_off", book.written_off - held),
        (
            book.impairment_account_id or book.written_off_account_id,
            "impairment",
            held,
        ),
        (
            row.money_account_id,
            "sale_money" if row.method == "sale" else "disposal_money",
            net,
        ),
        (book.gain_loss_account_id, "gain_or_loss", -gain),
        (book.asset_account_id, "cost", -book.cost),
    )
    category = locked.one(Asset).category_id
    if just := (row.caught_up or {}).get(str(book.id)):
        sides += (
            (book.expense_account_id, "write_off_expense", Decimal(just["amount"])),
            (book.written_off_account_id, "written_off", -Decimal(just["amount"])),
        )
    lines = tuple(
        booked_line(account, purpose, category, amount)
        for account, purpose, amount in sides
        if amount
    )
    if not lines:
        return None
    return Entry(day=row.disposed_on, currency=book.currency_code, lines=lines)


def _may_reverse(locked: Any, row: Any) -> str | None:
    # reversing opens its book again, which the next disposal would not book
    if locked.all(AssetBook) and not _values(_session(row), row.tenant_id):
        return "Switch values on first."
    return None


def _undo_disposal(locked: Any, row: Any, value: Act, now: datetime) -> Iterable[Any]:
    # Write-offs missed meanwhile go into the next run: ``written_through``
    # was never moved.
    asset = locked.one(Asset)
    was = AssetState(asset.state).value
    asset.state = AssetState(row.prior_state)
    # the ledger's, and those this disposal closed
    closed = set(
        _session(row).scalars(
            select(AssetDisposalBook.book_kind_id).where(
                AssetDisposalBook.tenant_id == row.tenant_id,
                AssetDisposalBook.disposal_id == row.id,
            )
        )
    )
    for book in locked.all(AssetBook):
        if book.book_kind_id is None or book.book_kind_id in closed:
            book.status = "active"
        if just := (row.caught_up or {}).get(str(book.id)):
            book.written_off -= Decimal(just["amount"])
            book.months_taken -= just["months"]
    for vehicle in locked.all(Vehicle):
        vehicle.status = VehicleStatus.ACTIVE
    _changed(
        _session(row),
        asset,
        "disposal_reversed",
        _who(locked),
        value,
        row.id,
        was,
        row.prior_state,
    )
    return ()


def _asset_of_disposal(
    db: Session, tenant_id: UUID, disposal_id: UUID
) -> Mapping[type, list]:
    """The asset alone: read under lock, not written."""
    found = _of_disposal(db, tenant_id, disposal_id)
    return {Asset: found[Asset]} if found else {}


# Retiring the asset: at booking, or at approval where nothing is booked.
_RETIRES = (Asset, AssetBook, AssetDisposalBook, Vehicle, AssetLifecycleEvent)


DISPOSAL_ACTIONS = actions_of(
    AssetDisposal,
    module=module,
    steps={
        "approve": Step(
            writes=_RETIRES,
            also=_of_disposal,
            rule=_approve,
            blocked=_may_approve,
            person_only=True,
        ),
        "cancel": Step(
            writes=(AssetLifecycleEvent,),
            also=_asset_of_disposal,
            rule=_cancel,
            blocked=_may_cancel,
        ),
        "book": Step(
            writes=_RETIRES,
            also=_of_disposal,
            rule=_book_disposal,
            blocked=_may_book,
            booking=Booking(kind="asset_disposal", entry=disposal_entry),
        ),
        # the disposal's own book figures are read, not written
        "reverse": Step(
            writes=(Asset, AssetBook, Vehicle, AssetLifecycleEvent),
            also=_of_disposal,
            rule=_undo_disposal,
            blocked=_may_reverse,
        ),
    },
)


# ── The monthly write-off ────────────────────────────────────────────────────


def _lines(db: Session, tenant_id: UUID, run_id: UUID) -> list[WriteOffLine]:
    return list(
        db.scalars(
            select(WriteOffLine)
            .where(WriteOffLine.tenant_id == tenant_id, WriteOffLine.run_id == run_id)
            .order_by(WriteOffLine.book_id)
        )
    )


def _of_run(db: Session, tenant_id: UUID, run_id: UUID) -> Mapping[type, list]:
    books = [line.book_id for line in _lines(db, tenant_id, run_id)]
    assets = db.scalars(
        select(AssetBook.asset_id).where(
            AssetBook.tenant_id == tenant_id, AssetBook.id.in_(books)
        )
    ).all()
    return {AssetBook: books, Asset: list(assets)}


def _may_book_run(locked: Any, run: Any) -> str | None:
    db = _session(run)
    if _same_person(db, locked, SECOND_PERSON_WRITE_OFF, run.created_by_id):
        return "Another person books it."
    books = {book.id: book for book in locked.all(AssetBook)}
    for line in _lines(db, run.tenant_id, run.id):
        book = books[line.book_id]
        if book.status != "active" or (book.months_taken, book.written_through) != (
            line.months_taken_before,
            line.through_before,
        ):
            return "An asset changed since it was prepared. Cancel and prepare again."
    return None


def _book_run(locked: Any, run: Any, value: Act, now: datetime) -> Iterable[Any]:
    db = _session(run)
    run.booked_at, run.booked_by_id = now, _who(locked)
    books = {book.id: book for book in locked.all(AssetBook)}
    assets = {asset.id: asset for asset in locked.all(Asset)}
    for line in _lines(db, run.tenant_id, run.id):
        book = books[line.book_id]
        was = written_off_in_full(book)
        book.written_off += line.amount
        book.months_taken += line.months
        book.written_through = run.month
        asset = assets[book.asset_id]
        # a fact about the money only: the thing stays in the use it is in
        if book.book_kind_id is None and written_off_in_full(book) and not was:
            _changed(db, asset, "asset_fully_written_off", _who(locked), value, run.id)
    return ()


def run_entry(locked: Any, value: Act, run: Any) -> Entry | None:
    if run.book_kind_id is not None:
        return None  # only the ledger's book posts
    db = _session(run)
    # without books the accounts say nothing: keep the lines apart by category
    of_book: dict[UUID, UUID | None] = {}
    if not has_books():
        of_book = {
            book_id: category
            for book_id, category in db.execute(
                select(AssetBook.id, Asset.category_id)
                .join(Asset, Asset.id == AssetBook.asset_id)
                .where(AssetBook.tenant_id == run.tenant_id)
            )
        }
    totals: dict[tuple[UUID | None, UUID | None, UUID | None], Decimal] = {}
    for line in _lines(db, run.tenant_id, run.id):
        group = (
            line.expense_account_id,
            line.written_off_account_id,
            of_book.get(line.book_id),
        )
        totals[group] = totals.get(group, Decimal(0)) + line.amount
    lines: list[Line] = []
    for (expense, written_off, category), total in totals.items():
        lines.append(booked_line(expense, "write_off_expense", category, total))
        lines.append(booked_line(written_off, "written_off", category, -total))
    return Entry(
        day=last_day(run.month), currency=run.currency_code, lines=tuple(lines)
    )


def _later_run(locked: Any, run: Any) -> str | None:
    db = _session(run)
    later = db.scalar(
        select(WriteOffRun.id)
        .where(
            WriteOffRun.tenant_id == run.tenant_id,
            WriteOffRun.currency_code == run.currency_code,
            of_kind(WriteOffRun.book_kind_id, run.book_kind_id),
            WriteOffRun.status == RunStatus.BOOKED,
            WriteOffRun.month > run.month,
        )
        .limit(1)
    )
    if later is not None:
        return "Only the last run can be reversed."
    books = {book.id: book for book in locked.all(AssetBook)}
    for line in _lines(db, run.tenant_id, run.id):
        book = books[line.book_id]
        if book.status != "active":
            return "An asset of this run was disposed of. Reverse that first."
        if book.months_taken != line.months_taken_before + line.months:
            return "An asset changed since. Correct its value instead."
        if db.scalar(
            select(AssetValuation.id)
            .where(
                AssetValuation.tenant_id == run.tenant_id,
                AssetValuation.asset_id == book.asset_id,
                of_kind(AssetValuation.book_kind_id, book.book_kind_id),
                AssetValuation.status == ValuationStatus.BOOKED,
                AssetValuation.months_taken_at >= book.months_taken,
            )
            .limit(1)
        ):
            return "An asset's value was assessed since. Reverse that first."
    return None


def _undo_run(locked: Any, run: Any, value: Act, now: datetime) -> Iterable[Any]:
    db = _session(run)
    books = {book.id: book for book in locked.all(AssetBook)}
    assets = {asset.id: asset for asset in locked.all(Asset)}
    for line in _lines(db, run.tenant_id, run.id):
        book = books[line.book_id]
        was = written_off_in_full(book)
        book.written_off -= line.amount
        book.months_taken = line.months_taken_before
        # back by what the run moved it, not to where it stood then: months
        # left out since (``moves_to``) stay left out
        if line.through_before is None or book.written_through is None:
            book.written_through = line.through_before
        else:
            run_took = months_between(line.through_before, run.month)
            book.written_through = months_on(book.written_through, -run_took)
        asset = assets[book.asset_id]
        if book.book_kind_id is None and was and not written_off_in_full(book):
            _changed(db, asset, "asset_write_off_undone", _who(locked), value, run.id)
    return ()


# Its assets are locked to be read: nothing of them is written. A reversal of
# these three names the asset too, which its definition opens again.
_RUN_WRITES = (AssetBook, AssetLifecycleEvent)

RUN_ACTIONS = actions_of(
    WriteOffRun,
    module=module,
    steps={
        "book": Step(
            writes=_RUN_WRITES,
            also=_of_run,
            rule=_book_run,
            blocked=_may_book_run,
            booking=Booking(kind="write_off_run", entry=run_entry),
        ),
        "reverse": Step(
            writes=(Asset, *_RUN_WRITES),
            also=_of_run,
            rule=_undo_run,
            blocked=_later_run,
        ),
    },
)


# ── Impairment and revaluation ───────────────────────────────────────────────

_KEPT = (
    "cost",
    "written_off",
    "residual_value",
    "reserve",
    "prior_loss",
    "impaired",
    "reserve_used",
    "ceiling",
)


def _of_valuation(db: Session, tenant_id: UUID, row_id: UUID) -> Mapping[type, list]:
    asset_id = db.scalar(
        select(AssetValuation.asset_id).where(
            AssetValuation.tenant_id == tenant_id, AssetValuation.id == row_id
        )
    )
    if asset_id is None:
        return {}
    return {Asset: [asset_id], **_books(db, tenant_id, asset_id)}


def _without_impairment(book: Any) -> Decimal:
    """What the asset would be worth now had it never been impaired."""
    if book.ceiling is None:
        return book.cost - book.written_off
    amount, _ = charge(
        value=book.ceiling,
        residual=book.residual_value,
        months=book.months,
        taken=book.ceiling_taken,
        periods=book.months_taken - book.ceiling_taken,
        method=Method(book.method),
        minor=currency(book.currency_code).minor_units,
    )
    return book.ceiling - amount


def _recoverable(row: Any) -> Decimal:
    """What can still be got out of it: by selling or by using, the higher."""
    in_use = row.value_in_use
    return row.assessed if in_use is None else max(row.assessed, in_use)


def _change(row: Any, book: Any) -> Change:
    value = book.cost - book.written_off
    minor = currency(book.currency_code).minor_units
    if row.way == Way.REVALUATION:
        return revalue(
            minor=minor,
            value=value,
            fair=row.assessed,
            reserve=book.reserve,
            prior_loss=book.prior_loss,
        )
    return impair(
        minor=minor,
        value=value,
        ceiling=_without_impairment(book),
        recoverable=_recoverable(row),
        reserve=book.reserve,
        prior_loss=book.prior_loss,
        impaired=book.impaired,
        reserve_used=book.reserve_used,
    )


def _accounts(db: Session, asset: Any) -> tuple[UUID | None, ...]:
    """The category's value loss, reserve and impairment accounts."""
    found = db.execute(
        select(
            AssetCategory.value_loss_account_id,
            AssetCategory.reserve_account_id,
            AssetCategory.impairment_account_id,
        ).where(
            AssetCategory.tenant_id == asset.tenant_id,
            AssetCategory.id == asset.category_id,
        )
    ).one_or_none()
    return (None, None, None) if found is None else tuple(found)


def _may_book_valuation(locked: Any, row: Any) -> str | None:
    db = _session(row)
    asset, book = locked.one(Asset), _book_in(locked, row.book_kind_id)
    if _same_person(db, locked, SECOND_PERSON_WRITE_OFF, row.created_by_id):
        return "Another person books it."
    if book is None or book.status != "active":
        return "The asset has no cost on the books."
    if book.yearly is not None:
        return "A book written off by the year takes no assessed value."
    if row.day > today(db, row.tenant_id):
        return "That day is still to come."
    if row.currency_code != book.currency_code:
        return "The asset is kept in another currency."
    if (
        AssetState(asset.state).value in written_off_states(db, row.tenant_id)
        and book.written_through is not None
        and book.written_through < month_before(row.day)
    ):
        return "Write off the months before this date first."
    if db.scalar(
        select(WriteOffLine.id)
        .join(WriteOffRun, WriteOffRun.id == WriteOffLine.run_id)
        .where(
            WriteOffLine.tenant_id == row.tenant_id,
            WriteOffLine.book_id == book.id,
            WriteOffRun.status == RunStatus.DRAFT,
        )
        .limit(1)
    ):
        return "A write-off run is prepared for it. Book or cancel that first."
    if row.value_in_use is not None:  # a draft may be changed after it is made
        if row.way == Way.REVALUATION:
            return "A value in use counts for a loss only."
        if row.value_in_use < 0:
            return "A value is not below nought."
    if row.way == Way.REVALUATION and book.impaired + book.reserve_used > 0:
        return "Take the impairment back first."
    loss, reserve, _ = _accounts(db, asset)
    posts = has_books() and row.book_kind_id is None
    if posts and (loss is None or book.written_off_account_id is None):
        return "The asset's category has no accounts for a change in value."
    change = _change(row, book)
    needs_reserve = row.way == Way.REVALUATION or change.to_reserve
    if posts and needs_reserve and reserve is None:
        return "The asset's category has no revaluation reserve account."
    if change.value == book.cost - book.written_off:
        return "This changes nothing."
    return None


def _book_valuation(locked: Any, row: Any, value: Act, now: datetime) -> Iterable[Any]:
    db = _session(row)
    asset, book = locked.one(Asset), _book_in(locked, row.book_kind_id)
    change = _change(row, book)
    proof_of(db, row.tenant_id, value.values.get("proof"))
    ceiling = _without_impairment(book)
    row.before = {
        key: None if getattr(book, key) is None else str(getattr(book, key))
        for key in _KEPT
    } | {"ceiling_taken": book.ceiling_taken}
    row.months_taken_at = book.months_taken
    row.booked_at, row.booked_by_id = now, _who(locked)
    row.seq = next_seq(db, row.tenant_id, row.asset_id)
    row.to_result = change.to_result
    row.to_reserve = change.to_reserve
    if row.way == Way.REVALUATION:
        # the value becomes the cost, with nothing written off yet
        book.cost = change.value
        book.written_off = Decimal(0)
        book.residual_value = min(book.residual_value, change.value)
        book.ceiling = None
        book.ceiling_taken = None
    else:
        # kept once set, so that a later change of the category moves nothing
        if row.book_kind_id is None and book.impaired + book.reserve_used == 0:
            book.impairment_account_id = (
                _accounts(db, asset)[2] or book.written_off_account_id
            )
        book.written_off += (book.cost - book.written_off) - change.value
        book.ceiling = ceiling
        book.ceiling_taken = book.months_taken
    book.reserve = change.reserve
    book.prior_loss = change.prior_loss
    book.impaired = change.impaired
    book.reserve_used = change.reserve_used
    _changed(db, asset, "asset_value_assessed", _who(locked), value, row.id)
    return ()


def valuation_entry(locked: Any, value: Act, row: Any) -> Entry | None:
    if row.book_kind_id is not None:
        return None  # only the ledger's book posts
    asset, book = locked.one(Asset), _ledger(locked)
    loss, reserve, _ = _accounts(_session(row), asset)
    was = {key: Decimal(row.before[key]) for key in ("cost", "written_off")}
    # debit above nought, credit below
    sides = [
        (loss, "value_loss", -row.to_result),
        (reserve, "revaluation_reserve", -row.to_reserve),
    ]
    if row.way == Way.REVALUATION:
        sides += [
            (book.asset_account_id, "cost", book.cost - was["cost"]),
            (book.written_off_account_id, "written_off", was["written_off"]),
        ]
    else:
        sides.append(
            (
                book.impairment_account_id or book.written_off_account_id,
                "impairment",
                was["written_off"] - book.written_off,
            )
        )
    lines = tuple(
        booked_line(account, purpose, asset.category_id, amount)
        for account, purpose, amount in sides
        if amount
    )
    return Entry(day=row.day, currency=book.currency_code, lines=lines)


def _later_assessment(db: Session, book: Any, row: Any) -> bool:
    return bool(
        db.scalar(
            select(AssetValuation.id)
            .where(
                AssetValuation.tenant_id == row.tenant_id,
                AssetValuation.asset_id == row.asset_id,
                AssetValuation.id != row.id,
                of_kind(AssetValuation.book_kind_id, row.book_kind_id),
                AssetValuation.status == ValuationStatus.BOOKED,
                AssetValuation.seq > row.seq,
            )
            .limit(1)
        )
    )


def _may_undo_valuation(locked: Any, row: Any) -> str | None:
    book = _book_in(locked, row.book_kind_id)
    if book is None or book.status != "active":
        return "The asset was disposed of. Reverse that first."
    if book.months_taken != row.months_taken_at:
        return "Written off since. Assess it again instead."
    if _later_assessment(_session(row), book, row):
        return "Only the last assessment can be reversed."
    cost, _ = cost_since(
        _session(row),
        row.tenant_id,
        book.id,
        row.seq,
        Decimal(row.before["cost"]),
        Decimal(row.before["residual_value"]),
        money_step(book.currency_code),
        told=book.told_cost,
        paid=book.booked_cost,
    )
    if Decimal(row.before["written_off"]) > cost:
        return "Later prices left less cost than was written off. Assess it again."
    return None


def _undo_valuation(locked: Any, row: Any, value: Act, now: datetime) -> Iterable[Any]:
    asset, book = locked.one(Asset), _book_in(locked, row.book_kind_id)
    for key in _KEPT:
        kept = row.before[key]
        setattr(book, key, None if kept is None else Decimal(kept))
    book.ceiling_taken = row.before["ceiling_taken"]
    book.cost, book.residual_value = cost_since(
        _session(row),
        row.tenant_id,
        book.id,
        row.seq,
        book.cost,
        book.residual_value,
        money_step(book.currency_code),
        told=book.told_cost,
        paid=book.booked_cost,
    )
    _changed(_session(row), asset, "asset_value_restored", _who(locked), value, row.id)
    return ()


# The asset is locked to be read: nothing of it is written.
_VALUATION_WRITES = (AssetBook, AssetLifecycleEvent)

VALUATION_ACTIONS = actions_of(
    AssetValuation,
    module=module,
    steps={
        "book": Step(
            writes=_VALUATION_WRITES,
            also=_of_valuation,
            rule=_book_valuation,
            blocked=_may_book_valuation,
            booking=Booking(kind="asset_valuation", entry=valuation_entry),
        ),
        "reverse": Step(
            writes=(Asset, *_VALUATION_WRITES),
            also=_of_valuation,
            rule=_undo_valuation,
            blocked=_may_undo_valuation,
        ),
    },
)


# ── Opening a running book ───────────────────────────────────────────────────


def _of_opening(db: Session, tenant_id: UUID, row_id: UUID) -> Mapping[type, list]:
    asset_id = db.scalar(
        select(BookOpening.asset_id).where(
            BookOpening.tenant_id == tenant_id, BookOpening.id == row_id
        )
    )
    if asset_id is None:
        return {}
    return {Asset: [asset_id], **_books(db, tenant_id, asset_id)}


def _used(db: Session, book: Any) -> bool:
    """A run or an assessment stands on it: it can't be taken back or opened."""
    run = db.scalar(
        select(WriteOffLine.id)
        .join(WriteOffRun, WriteOffRun.id == WriteOffLine.run_id)
        .where(
            WriteOffLine.tenant_id == book.tenant_id,
            WriteOffLine.book_id == book.id,
            WriteOffRun.status.in_((RunStatus.DRAFT, RunStatus.BOOKED)),
        )
        .limit(1)
    )
    assessed = db.scalar(
        select(AssetValuation.id)
        .where(
            AssetValuation.tenant_id == book.tenant_id,
            AssetValuation.asset_id == book.asset_id,
            AssetValuation.book_kind_id == book.book_kind_id,
            AssetValuation.status == ValuationStatus.BOOKED,
        )
        .limit(1)
    )
    return run is not None or assessed is not None


def _may_open_running(locked: Any, row: Any) -> str | None:
    """The ledger's own book, of an asset that was running before. Nothing is
    posted: Accounting's opening balances hold its cost and written-off."""
    db = _session(row)
    asset, ledger = locked.one(Asset), _ledger(locked)
    if not _values(db, row.tenant_id):
        return "Values are switched off."
    if asset.bought_ref:
        return "Its cost came with a purchase: it is not an opening."
    if AssetState(asset.state) is not AssetState.REGISTERED:
        return "Only an asset not yet in use is opened."
    if ledger is not None and (ledger.status == "active" or _used(db, ledger)):
        return "The asset has its book already."
    if first_of_month(row.opened_on) > today(db, row.tenant_id):
        return "That day is still to come."
    category = db.get(AssetCategory, row.category_id)
    if category is None or category.tenant_id != row.tenant_id or not category.active:
        return "The category is not active."
    if has_books() and (
        category.asset_account_id is None
        or category.written_off_account_id is None
        or category.expense_account_id is None
        or category.gain_loss_account_id is None
    ):
        return "The asset's category has no accounts."
    if row.months_taken > category.months:
        return "More months than the category has."
    residual = min(row.cost * category.residual_percent / 100, row.cost)
    if row.months_taken == category.months and row.written_off < row.cost - residual:
        return "All its months are used while value is left."
    return None


def _may_confirm_opening(locked: Any, row: Any) -> str | None:
    db = _session(row)
    asset, ledger = locked.one(Asset), _ledger(locked)
    if _same_person(db, locked, SECOND_PERSON_WRITE_OFF, row.created_by_id):
        return "Another person confirms it."
    if row.book_kind_id is None:
        return _may_open_running(locked, row)
    if ledger is None or ledger.status != "active" or ledger.start_on is None:
        return "Only an asset already in use has a book to open."
    if row.currency_code != ledger.currency_code:
        return "The asset is kept in another currency."
    if row.opened_on > today(db, row.tenant_id):
        return "That day is still to come."
    term = term_of(db, row.tenant_id, asset.category_id, row.book_kind_id)
    if term is None:
        return "This kind of book has no terms for the asset's category."
    by_year = db.get(BookKind, row.book_kind_id).period == Period.YEAR
    if not by_year and row.months_taken > term.months:
        return "More months than the terms have."
    if by_year and term.stays_amount and term.stays_currency != row.currency_code:
        return "The sum that stays is in another currency than the asset."
    if first_of_month(row.opened_on) < first_of_month(ledger.start_on):
        return "That is before the asset was in use."
    if not by_year:
        residual = min(row.cost * term.residual_percent / 100, row.cost)
        if row.months_taken == term.months and row.written_off < row.cost - residual:
            return "All its months are used while value is left."
    held = _book_in(locked, row.book_kind_id)
    if held is not None and (held.status == "active" or _used(db, held)):
        return "The asset has this book already."
    return None


def _open_running(locked: Any, row: Any, value: Act, now: datetime) -> None:
    db = _session(row)
    asset: Asset = locked.one(Asset)
    book = _ledger(locked)
    category = db.get(AssetCategory, row.category_id)
    if book is None:
        book = AssetBook(
            tenant_id=row.tenant_id,
            asset_id=row.asset_id,
            book_kind_id=None,
            status="active",
        )
        db.add(book)
    else:
        reopen_book(db, book)
    book.cost_proof = proof_of(db, row.tenant_id, value.values.get("proof"))
    book.currency_code = row.currency_code
    book.method = Method(category.method).value
    book.months = category.months
    book.months_taken = row.months_taken
    book.cost = book.booked_cost = row.cost
    book.residual_value = (row.cost * category.residual_percent / 100).quantize(
        money_step(row.currency_code), rounding=DEFAULT_ROUNDING
    )
    book.written_off = row.written_off
    book.asset_account_id = category.asset_account_id
    book.written_off_account_id = category.written_off_account_id
    book.expense_account_id = category.expense_account_id
    book.gain_loss_account_id = category.gain_loss_account_id
    book.start_on = row.opened_on
    book.written_through = month_before(row.opened_on)
    asset.category_id = category.id
    with acting(db, module, Asset, "put_in_use"):
        asset.state = AssetState.IN_SERVICE


def _confirm_opening(locked: Any, row: Any, value: Act, now: datetime) -> Iterable[Any]:
    db = _session(row)
    asset, ledger = locked.one(Asset), _ledger(locked)
    if row.book_kind_id is None:
        _open_running(locked, row, value, now)
        row.confirmed_at, row.confirmed_by_id = now, _who(locked)
        _changed(
            db,
            asset,
            "asset_book_opened",
            _who(locked),
            value,
            row.id,
            AssetState.REGISTERED.value,
            AssetState.IN_SERVICE.value,
        )
        return ()
    proof_of(db, row.tenant_id, value.values.get("proof"))
    term = term_of(db, row.tenant_id, asset.category_id, row.book_kind_id)
    book = _book_in(locked, row.book_kind_id)
    if book is None:
        book = AssetBook(
            tenant_id=row.tenant_id,
            asset_id=row.asset_id,
            book_kind_id=row.book_kind_id,
            status="active",
        )
        db.add(book)
    else:
        reopen_book(db, book)
    book.currency_code = ledger.currency_code
    book.months_taken = row.months_taken
    book.cost = book.booked_cost = row.cost
    take_terms(db, book, term)
    book.written_off = row.written_off
    book.start_on = row.opened_on
    book.written_through = month_before(row.opened_on)
    row.confirmed_at, row.confirmed_by_id = now, _who(locked)
    _changed(db, asset, "asset_book_opened", _who(locked), value, row.id)
    return ()


def _may_take_back_opening(locked: Any, row: Any) -> str | None:
    book = _book_in(locked, row.book_kind_id)
    if book is None or book.status != "active":
        return "The asset was disposed of. Reverse that first."
    if _used(_session(row), book):
        return "The book has been run or assessed since. Reverse that first."
    if row.book_kind_id is None:
        asset = locked.one(Asset)
        if AssetState(asset.state) is not AssetState.IN_SERVICE or asset.custodian_id:
            return "Take the asset back first: it must be in use and with nobody."
        if any(
            other.status == "active" and other.book_kind_id is not None
            for other in locked.all(AssetBook)
        ):
            return "Reverse the openings of its other books first."
        if _session(row).scalar(
            select(AssetCostChange.id)
            .where(
                AssetCostChange.tenant_id == row.tenant_id,
                AssetCostChange.book_id == book.id,
            )
            .limit(1)
        ):
            return "A later price reached it since."
    return None


def _take_back_opening(
    locked: Any, row: Any, value: Act, now: datetime
) -> Iterable[Any]:
    asset: Asset = locked.one(Asset)
    book = _book_in(locked, row.book_kind_id)
    was = AssetState(asset.state).value
    close_book(_session(row), book)
    # nothing was run or assessed on it: what it said was written off goes too
    book.written_off, book.months_taken = Decimal(0), 0
    if row.book_kind_id is None:
        # the asset is as it was before: registered, its cost free to be said
        book.start_on = book.written_through = None
        with acting(_session(row), module, Asset, "not_in_use"):
            asset.state = AssetState.REGISTERED
    now_is = AssetState(asset.state).value
    _changed(
        _session(row),
        asset,
        "asset_book_opening_reversed",
        _who(locked),
        value,
        row.id,
        was if now_is != was else None,
        now_is if now_is != was else None,
    )
    return ()


# The asset is locked to be read: nothing of it is written.
_OPENING_WRITES = (AssetBook, AssetLifecycleEvent)

OPENING_ACTIONS = actions_of(
    BookOpening,
    module=module,
    steps={
        "confirm": Step(
            # the ledger's opening also sets the asset in use
            writes=(Asset, *_OPENING_WRITES),
            also=_of_opening,
            rule=_confirm_opening,
            blocked=_may_confirm_opening,
            person_only=True,
        ),
        "reverse": Step(
            writes=(Asset, *_OPENING_WRITES),
            also=_of_opening,
            rule=_take_back_opening,
            blocked=_may_take_back_opening,
        ),
    },
)


# ── Asset count ──────────────────────────────────────────────────────────────


def _start_count(locked: Any, count: Any, value: Act, now: datetime) -> Iterable[Any]:
    db = _session(count)
    # A count that starts again keeps the lines it had.
    listed = set(
        db.scalars(
            select(AssetCountLine.asset_id).where(
                AssetCountLine.tenant_id == count.tenant_id,
                AssetCountLine.count_id == count.id,
            )
        )
    )
    assets = db.scalars(
        select(Asset).where(
            Asset.tenant_id == count.tenant_id,
            Asset.state.not_in((AssetState.RETIRED, AssetState.DISPOSED)),
        )
    ).all()
    return [
        AssetCountLine(
            tenant_id=count.tenant_id,
            count_id=count.id,
            asset_id=asset.id,
            expected_holder_id=asset.custodian_id,
            expected_location_id=asset.location_id,
            found=Found.TO_DO.value,
        )
        for asset in assets
        if asset.id not in listed
    ]


def _open_lines(db: Session, count: Any, *states: Found) -> bool:
    return (
        db.scalar(
            select(AssetCountLine.id)
            .where(
                AssetCountLine.tenant_id == count.tenant_id,
                AssetCountLine.count_id == count.id,
                AssetCountLine.found.in_([state.value for state in states]),
            )
            .limit(1)
        )
        is not None
    )


def _may_finish(locked: Any, count: Any) -> str | None:
    if _open_lines(_session(count), count, Found.TO_DO):
        return "Some assets are still to be looked at."
    return None


def mark_line(
    db: Session,
    *,
    tenant_id: UUID,
    line_id: UUID,
    found: Found,
    note: str | None = None,
) -> AssetCountLine:
    """While counting; "Solved" also after, once the asset's own action has put
    a difference right."""
    line = db.scalar(
        select(AssetCountLine)
        .where(AssetCountLine.tenant_id == tenant_id, AssetCountLine.id == line_id)
        .with_for_update()
    )
    if line is None:
        raise NotFoundError("The line is not there.")
    count = db.get(AssetCount, line.count_id)
    assert count is not None
    allowed = count.status == CountStatus.COUNTING or (
        count.status == CountStatus.FINISHED and found is Found.SOLVED
    )
    if not allowed:
        raise ConflictError("This count is not open for that.", code="blocked")
    line.found = found.value
    line.note = note or None
    db.flush()
    return line


def _may_be_corrected(locked: Any, count: Any) -> str | None:
    if _open_lines(_session(count), count, Found.MISSING, Found.DIFFERENT):
        return "Some differences are not solved."
    return None


def _mark(locked: Any, line: Any, value: Act, now: datetime) -> Iterable[Any]:
    mark_line(
        _session(line),
        tenant_id=line.tenant_id,
        line_id=line.id,
        found=Found(
            str(getattr(value.values["result"], "value", value.values["result"]))
        ),
        note=str(value.values.get("note") or ""),
    )
    return ()


#: A book is closed and opened again by the asset's own actions; these are
#: offered to nobody.
ASSET_BOOK_ACTIONS = actions_of(AssetBook, module=module)

LINE_ACTIONS = actions_of(
    AssetCountLine, module=module, steps={"mark": Step(rule=_mark)}
)


COUNT_ACTIONS = actions_of(
    AssetCount,
    module=module,
    steps={
        "start": Step(writes=(AssetCountLine,), rule=_start_count),
        "finish": Step(blocked=_may_finish),
        "corrected": Step(blocked=_may_be_corrected),
    },
)


# ── Vehicle ──────────────────────────────────────────────────────────────────


def _mileage(locked: Any, vehicle: Any, value: Act, now: datetime) -> Iterable[Any]:
    read = value.values.get("odometer_km")
    if not isinstance(read, int) or read < (vehicle.odometer_km or 0):
        raise BadRequestError("Kilometres only go up.")
    if not value.values.get("odometer_read_on"):
        vehicle.odometer_read_on = _on(value, vehicle, now)
    return ()


def _registration(
    locked: Any, vehicle: Any, value: Act, now: datetime
) -> Iterable[Any]:
    if not str(value.values.get("plate") or "").strip():
        raise BadRequestError("Give the new registration.")
    return ()


VEHICLE_ACTIONS = actions_of(
    Vehicle,
    module=module,
    steps={
        "record_mileage": Step(rule=_mileage),
        "change_registration": Step(rule=_registration),
    },
)


# ── Incidents and bookings ───────────────────────────────────────────────────


def _claim(locked: Any, row: Any, value: Act, now: datetime) -> Iterable[Any]:
    if not row.claimed_on:
        row.claimed_on = _on(value, row, now)
    return ()


def _resolved(locked: Any, row: Any, value: Act, now: datetime) -> Iterable[Any]:
    if not row.resolved_on:
        row.resolved_on = _on(value, row, now)
    return ()


INCIDENT_ACTIONS = actions_of(
    VehicleIncident,
    module=module,
    steps={
        "file_claim": Step(rule=_claim),
        "resolve": Step(rule=_resolved),
        "close": Step(rule=_resolved),
    },
)


def _of_booking(db: Session, tenant_id: UUID, row_id: UUID) -> Mapping[type, list]:
    found = db.scalar(
        select(VehicleBooking.vehicle_id).where(
            VehicleBooking.tenant_id == tenant_id, VehicleBooking.id == row_id
        )
    )
    return {} if found is None else {Vehicle: [found]}


def _may_approve_booking(locked: Any, row: Any) -> str | None:
    if _same_person(_session(row), locked, SECOND_PERSON_BOOKING, row.person_id):
        return "This booking is yours: somebody else approves it."
    vehicle = locked.one(Vehicle)
    return why_not_free(
        _session(row), row.tenant_id, vehicle, row.starts_at, row.ends_at, row.id
    )


def _may_take_out(locked: Any, row: Any) -> str | None:
    vehicle = locked.one(Vehicle)
    if vehicle.status != VehicleStatus.ACTIVE:
        return "The vehicle is not in service."
    if _session(row).scalar(
        select(VehicleBooking.id)
        .where(
            VehicleBooking.tenant_id == row.tenant_id,
            VehicleBooking.vehicle_id == row.vehicle_id,
            VehicleBooking.status == BookingStatus.OUT.value,
        )
        .limit(1)
    ):
        return "The vehicle is still out."
    return None


def _take_out(locked: Any, row: Any, value: Act, now: datetime) -> Iterable[Any]:
    row.taken_at = now
    if row.start_km is None:
        row.start_km = locked.one(Vehicle).odometer_km
    return ()


def _bring_back(locked: Any, row: Any, value: Act, now: datetime) -> Iterable[Any]:
    row.returned_at = now
    if row.end_km is None:
        return ()
    if row.start_km is not None and row.end_km < row.start_km:
        raise BadRequestError("Kilometres only go up.")
    vehicle = locked.one(Vehicle)
    if row.end_km > (vehicle.odometer_km or 0):
        vehicle.odometer_km = row.end_km
        vehicle.odometer_read_on = _on(value, row, now)
    return ()


def _booking_step(
    rule: Any = None, blocked: Any = None, writes: tuple[type, ...] = ()
) -> Step:
    """The vehicle is locked to be read; ``writes`` says where it is written."""
    return Step(writes=writes, also=_of_booking, rule=rule, blocked=blocked)


BOOKING_ACTIONS = actions_of(
    VehicleBooking,
    module=module,
    steps={
        "approve": _booking_step(blocked=_may_approve_booking),
        "take_out": _booking_step(_take_out, _may_take_out),
        "bring_back": _booking_step(_bring_back, writes=(Vehicle,)),
    },
)


def _not_theirs(locked: Any, handout: Any) -> str | None:
    """Only the person it was given to answers, and only while they hold it."""
    if str(locked.actor_id) != str(handout.holder_id):
        return "Only the person it was given to answers."
    db = _session(handout)
    active = _active_assignment(db, handout.tenant_id, handout.asset_id)
    if active is None or active.id != handout.assignment_id:
        return "This is not with you any more."
    return None


def _answered(locked: Any, handout: Any, value: Act, now: datetime) -> Iterable[Any]:
    handout.note = (value.reason or "")[:500] or None
    return ()


HANDOUT_ACTIONS = actions_of(
    AssetHandout,
    module=module,
    steps={
        "received": Step(rule=_answered, blocked=_not_theirs),
        "not_received": Step(rule=_answered, blocked=_not_theirs),
    },
)


__all__ = [
    "ASSET_ACTIONS",
    "ASSET_BOOK_ACTIONS",
    "BOOKING_ACTIONS",
    "COUNT_ACTIONS",
    "DISPOSAL_ACTIONS",
    "HANDOUT_ACTIONS",
    "INCIDENT_ACTIONS",
    "MAINTENANCE_ACTIONS",
    "RUN_ACTIONS",
    "VEHICLE_ACTIONS",
    "disposal_entry",
    "mark_line",
    "retire_without_books",
    "run_entry",
]
