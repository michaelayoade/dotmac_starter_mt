"""An asset's money: its cost, its category's accounts and the monthly run.

Nothing here books. A run is a draft until its Book action (``actions``), which
books it once through the application's ledger."""

from __future__ import annotations

import calendar
from collections.abc import Iterable, Mapping
from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid5

from dotmac_kernel.audit_record import acting
from dotmac_kernel.booking import Entry, bound_ledger, has_books
from dotmac_kernel.display import company_currency, company_day
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import DEFAULT_ROUNDING
from dotmac_kernel.money import currency as currency_of
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_assets import yearly
from dotmac_assets.contracts import (
    AnotherPrice,
    AssetCreate,
    AssetState,
    BoughtAsset,
    DisposalStatus,
)
from dotmac_assets.models import (
    Asset,
    AssetBook,
    AssetCategory,
    AssetCostChange,
    AssetDisposal,
    AssetLifecycleEvent,
    AssetValuation,
    BookKind,
    BookOpening,
    BookTerm,
    RunStatus,
    WriteOffLine,
    WriteOffRun,
)
from dotmac_assets.service import (
    AssetConflict,
    AssetNotFound,
    _event,
    _open_maintenance,
    create_asset,
    today,
)
from dotmac_assets.settings import WRITE_OFF_WHILE, values_on
from dotmac_assets.value_history import follow_told, next_seq
from dotmac_assets.writeoff import (
    Method,
    Period,
    YearRule,
    charge,
    first_of_month,
    money_step,
    month_before,
    months_between,
    months_on,
    take_years,
    whole_years,
    year_end,
    year_parts,
)

_CURRENCY_LENGTH = 3


_ROLES: Final = (
    ("cost", ("ASSET",), "what assets cost"),
    ("written_off", ("ASSET",), "what is written off their cost"),
    ("impairment", ("ASSET",), "what they lost in value"),
    ("sale_money", ("ASSET",), "money a sold asset brings in"),
    ("disposal_money", ("ASSET",), "money a disposed asset brings in"),
    ("gain_or_loss", ("REVENUE", "EXPENSE"), "gain or loss on disposal"),
    ("write_off_expense", ("EXPENSE",), "the cost of writing assets off"),
    ("value_loss", ("EXPENSE", "REVENUE"), "loss on a valuation"),
    ("revaluation_reserve", ("EQUITY",), "surplus of a revaluation"),
)


def catalogue_data() -> dict[str, Any]:
    """The roles of the lines an application without books keeps, in the shape
    accounting's ``RoleCatalogue.from_data`` reads."""
    return {
        "owner": "assets",
        "version": "1",
        "roles": [
            {
                "role": role,
                "mapping_keys": ["asset_category"],
                "allowed_classes": list(classes),
                "wildcard_allowed": True,
                "meaning": meaning,
            }
            for role, classes, meaning in _ROLES
        ],
    }


def _category(db: Session, tenant_id: UUID, category_id: UUID) -> AssetCategory:
    row = db.scalar(
        select(AssetCategory).where(
            AssetCategory.tenant_id == tenant_id, AssetCategory.id == category_id
        )
    )
    if row is None:
        raise AssetNotFound("asset category not found")
    return row


def of_kind(column: Any, book_kind_id: UUID | None) -> Any:
    """Rows of one kind of book; None is the ledger's."""
    return column.is_(None) if book_kind_id is None else column == book_kind_id


def book_of(
    db: Session, tenant_id: UUID, asset_id: UUID, book_kind_id: UUID | None
) -> AssetBook | None:
    return db.scalar(
        select(AssetBook).where(
            AssetBook.tenant_id == tenant_id,
            AssetBook.asset_id == asset_id,
            of_kind(AssetBook.book_kind_id, book_kind_id),
        )
    )


def ledger_book_of(db: Session, tenant_id: UUID, asset_id: UUID) -> AssetBook | None:
    return book_of(db, tenant_id, asset_id, None)


def books_of(db: Session, tenant_id: UUID, asset_id: UUID) -> list[AssetBook]:
    return list(
        db.scalars(
            select(AssetBook)
            .where(AssetBook.tenant_id == tenant_id, AssetBook.asset_id == asset_id)
            .order_by(AssetBook.book_kind_id.is_not(None), AssetBook.id)
        )
    )


def close_book(db: Session, book: AssetBook) -> None:
    """By the book's own step, inside the command that closes it."""
    _move_book(db, book, "derecognized")


def reopen_book(db: Session, book: AssetBook) -> None:
    """By the book's own step, inside the command that opens it again."""
    _move_book(db, book, "active")


#: The book's own step to each of its two statuses.
_BOOK_STEPS = {"derecognized": "derecognize", "active": "reopen"}


def _move_book(db: Session, book: AssetBook, status: str) -> None:
    if book.status == status:
        return
    from dotmac_assets.manifest import module  # the manifest stands on this file

    with acting(db, module, AssetBook, _BOOK_STEPS[status]):
        book.status = status


def _further_books(db: Session, ledger: AssetBook, category_id: UUID) -> None:
    """One book for each active kind that has terms for the category, with the
    same cost. A book whose kind no longer fits is closed, never deleted.
    Retired terms open, reopen and rewrite no book: one already open keeps its
    own months and rest value, and only the cost follows the ledger's."""
    tenant_id, asset_id = ledger.tenant_id, ledger.asset_id
    terms = {
        term.book_kind_id: term
        for term in db.scalars(
            select(BookTerm)
            .join(
                BookKind,
                (BookKind.tenant_id == BookTerm.tenant_id)
                & (BookKind.id == BookTerm.book_kind_id),
            )
            .where(
                BookTerm.tenant_id == tenant_id,
                BookTerm.category_id == category_id,
                BookKind.active.is_(True),
            )
        )
    }
    held = {
        row.book_kind_id: row
        for row in books_of(db, tenant_id, asset_id)
        if row.book_kind_id is not None
    }
    for book_kind_id, row in held.items():
        if book_kind_id not in terms:
            close_book(db, row)
    for book_kind_id, term in terms.items():
        row = held.get(book_kind_id)
        if term.retired_on is not None:
            if row is not None and row.status == "active":
                row.currency_code = ledger.currency_code
                row.cost = row.booked_cost = ledger.cost
                row.residual_value = (
                    ledger.cost * (row.residual_percent or Decimal(0)) / 100
                ).quantize(money_step(ledger.currency_code), rounding=DEFAULT_ROUNDING)
            continue
        if row is None:
            row = AssetBook(
                tenant_id=tenant_id,
                asset_id=asset_id,
                book_kind_id=book_kind_id,
                status="active",
                months_taken=0,
                written_off=Decimal(0),
            )
            db.add(row)
        else:
            reopen_book(db, row)
        row.currency_code = ledger.currency_code
        row.cost = row.booked_cost = ledger.cost
        take_terms(db, row, term)


def take_terms(db: Session, book: AssetBook, term: BookTerm) -> None:
    """A further book's own copy of its kind's terms, for its cost and
    currency: a later change of a term moves nothing."""
    kind = db.get(BookKind, term.book_kind_id)
    step = money_step(book.currency_code)
    book.method = Method(term.method).value
    book.lower_reason = book.told_cost = None
    if kind is not None and kind.period == Period.YEAR:
        rule = yearly.rule_of(term, kind)
        stays = yearly.stays_for(term, book.currency_code)
        book.months = None
        book.yearly = rule.held() | {"stays": str(stays)}
        book.residual_percent = None
        book.residual_value = min(
            stays.quantize(step, rounding=DEFAULT_ROUNDING), book.cost
        )
        return
    if term.months is None or term.residual_percent is None:
        raise AssetConflict("this kind's terms have no months or rest value")
    book.months = term.months
    book.yearly = None
    book.residual_percent = term.residual_percent
    book.residual_value = min(
        (book.cost * term.residual_percent / 100).quantize(
            step, rounding=DEFAULT_ROUNDING
        ),
        book.cost,
    )


def set_category_accounts(
    db: Session,
    *,
    tenant_id: UUID,
    category_id: UUID,
    asset_account_id: UUID,
    written_off_account_id: UUID,
    expense_account_id: UUID,
    gain_loss_account_id: UUID,
    value_loss_account_id: UUID | None = None,
    reserve_account_id: UUID | None = None,
) -> AssetCategory:
    """Counts for assets whose cost is recorded afterwards, not for old ones."""
    category = _category(db, tenant_id, category_id)
    category.asset_account_id = asset_account_id
    category.written_off_account_id = written_off_account_id
    category.expense_account_id = expense_account_id
    category.gain_loss_account_id = gain_loss_account_id
    # not given: left as they are
    if value_loss_account_id is not None:
        category.value_loss_account_id = value_loss_account_id
    if reserve_account_id is not None:
        category.reserve_account_id = reserve_account_id
    db.flush()
    return category


def record_cost(
    db: Session,
    *,
    tenant_id: UUID,
    asset_id: UUID,
    category_id: UUID,
    cost: Decimal,
    currency: str,
) -> AssetBook:
    """Cost can change only while the asset is not in use."""
    if not values_on(db, tenant_id):
        raise AssetConflict("values are switched off in the asset settings")
    asset = db.scalar(
        select(Asset)
        .where(Asset.tenant_id == tenant_id, Asset.id == asset_id)
        .with_for_update()
    )
    if asset is None:
        raise AssetNotFound("asset not found")
    if AssetState(asset.state) is not AssetState.REGISTERED:
        raise AssetConflict("cost changes only while the asset is not in use")
    if not isinstance(cost, Decimal) or not cost.is_finite() or cost < 0:
        raise ValueError("cost is an exact amount, not negative")
    if len(currency) != _CURRENCY_LENGTH or currency != currency.upper():
        raise ValueError("currency is three capital letters")
    category = _category(db, tenant_id, category_id)
    if not category.active:
        raise AssetConflict("the category is not active")
    row = ledger_book_of(db, tenant_id, asset_id)
    if row is None:
        row = AssetBook(
            tenant_id=tenant_id,
            asset_id=asset_id,
            status="active",
            months_taken=0,
            written_off=Decimal(0),
        )
        db.add(row)
    elif row.start_on is not None:
        raise AssetConflict("this asset has been in use; its cost is fixed")
    asset.category_id = category.id
    reopen_book(db, row)
    row.currency_code = currency
    row.method = Method(category.method).value
    row.months = category.months
    row.cost = row.booked_cost = cost
    row.residual_value = (cost * category.residual_percent / 100).quantize(
        money_step(currency), rounding=DEFAULT_ROUNDING
    )
    row.asset_account_id = category.asset_account_id
    row.written_off_account_id = category.written_off_account_id
    row.expense_account_id = category.expense_account_id
    row.gain_loss_account_id = category.gain_loss_account_id
    db.flush()
    _further_books(db, row, category.id)
    db.flush()
    return row


def asset_from_purchase(db: Session, *, tenant_id: UUID, bought: BoughtAsset) -> Asset:
    """The seam for a goods receipt or a bill. The same line makes one asset,
    however often it is handed over. The bill books the cost, not this. With
    values off the asset is made without a book."""
    ref = bought.bought_ref.strip()
    if not ref:
        raise ValueError("say which line bought it")
    serial = (bought.serial_number or "").strip()[:120] or None
    found = db.scalar(
        select(Asset).where(Asset.tenant_id == tenant_id, Asset.bought_ref == ref)
    )
    if found is not None:
        book = ledger_book_of(db, tenant_id, found.id)
        # none: made while values were off, so there is no figure to differ
        if (
            book is not None
            and bought.cost is not None
            and (book.booked_cost, book.currency_code)
            != (
                bought.cost,
                bought.currency,
            )
        ):
            raise AssetConflict("this line already made an asset with other figures")
        if serial and not found.serial_number:
            found.serial_number = serial
            db.flush()
        return found
    asset = create_asset(
        db,
        tenant_id=tenant_id,
        request=AssetCreate(
            code=bought.code,
            name=bought.name,
            kind=_category(db, tenant_id, bought.category_id).code,
            acquired_on=bought.acquired_on,
            source_ref=bought.supplier_ref,
            actor_id=bought.actor_id,
            serial_number=serial,
        ),
    )
    asset.bought_ref = ref
    if bought.cost is None or not values_on(db, tenant_id):
        asset.category_id = bought.category_id
        db.flush()
        return asset
    record_cost(
        db,
        tenant_id=tenant_id,
        asset_id=asset.id,
        category_id=bought.category_id,
        cost=bought.cost,
        currency=bought.currency,
    )
    return asset


def booked_cost(db: Session, *, tenant_id: UUID, bought_ref: str) -> Decimal | None:
    """What was paid for what this line made: the figure a later bill's price is
    compared with, not the register's cost, which a revaluation changes. None
    when the line made nothing or no cost is recorded."""
    asset = _bought(db, tenant_id, bought_ref)
    book = None if asset is None else ledger_book_of(db, tenant_id, asset.id)
    return None if book is None else book.booked_cost


def why_not_withdrawn(db: Session, *, tenant_id: UUID, bought_ref: str) -> str | None:
    """Why what this line made can't be withdrawn; None when it can, and when
    it made nothing. For whoever is about to reverse the receipt or bill."""
    asset = _bought(db, tenant_id, bought_ref)
    return None if asset is None else _stays(db, tenant_id, asset)


def withdraw_bought_asset(
    db: Session,
    *,
    tenant_id: UUID,
    bought_ref: str,
    reason: str,
    actor_id: UUID | None,
) -> Asset | None:
    """Take out what a line made, because its receipt or bill is reversed or
    the goods went back: only one never used. Whoever reverses also reverses
    the cost in the books; nothing is booked here. The record stays, disposed,
    and lets go of the line and the serial number, so both can come again.

    Inside the reversing command only: the status moves by Asset's ``withdraw``."""
    from dotmac_assets.manifest import module  # the manifest stands on this file

    why = reason.strip()
    if not why:
        raise ValueError("say why")
    asset = _bought(db, tenant_id, bought_ref, lock=True)
    if asset is None:
        return None
    if refused := _stays(db, tenant_id, asset):
        raise AssetConflict(refused)
    for book in books_of(db, tenant_id, asset.id):
        close_book(db, book)
    was = f"withdrawn: {asset.code}, line {asset.bought_ref}"
    if asset.serial_number:
        was += f", serial {asset.serial_number}"
    before = AssetState(asset.state)
    with acting(db, module, Asset, "withdraw"):
        asset.state = AssetState.DISPOSED
        asset.code = f"{asset.code[:31]}-W{asset.id.hex[:6]}"
        asset.bought_ref = None
        asset.serial_number = None
    _event(
        db,
        tenant_id=tenant_id,
        asset_id=asset.id,
        event_type="asset_withdrawn",
        actor_id=actor_id,
        source_id=asset.id,
        previous_state=before,
        new_state=AssetState.DISPOSED,
        notes=f"{was}. {why}",
    )
    db.flush()
    return asset


def correct_bought_cost(
    db: Session,
    *,
    tenant_id: UUID,
    bought_ref: str,
    difference: Decimal,
    correction_ref: str,
    day: date,
    actor_id: UUID | None,
    parked_account_id: UUID | None = None,
) -> str:
    """A later bill's price on an asset: ``difference`` is what it books beyond
    what the register holds (below nought: cheaper). It sits on
    ``parked_account_id``, or on the asset account when not said.

    Not in use: the register's cost changes. In use: by the category, the cost
    changes and what is left is written off over the months left, or the
    difference is expense. Closed months are never touched. The same
    ``correction_ref`` counts once. Returns ``cost``, ``expense`` or
    ``already``."""
    ref = correction_ref.strip()
    if not ref or not difference:
        raise ValueError("say what corrects it and by how much")
    asset = _bought(db, tenant_id, bought_ref, lock=True)
    if asset is None:
        raise AssetNotFound("this line made no asset")
    book = ledger_book_of(db, tenant_id, asset.id)
    # made without a cost (values were off): no book to correct, but the
    # difference still has to leave the account the bill put it on
    unkept = book is None and (
        asset.category_id is not None or not values_on(db, tenant_id)
    )
    if not unkept and (book is None or asset.category_id is None):
        raise AssetConflict("the asset has no cost on the books")
    document = uuid5(asset.id, ref)
    if db.scalar(
        select(AssetLifecycleEvent.id).where(
            AssetLifecycleEvent.tenant_id == tenant_id,
            AssetLifecycleEvent.asset_id == asset.id,
            AssetLifecycleEvent.source_id == document,
        )
    ):
        return "already"
    if unkept:
        _expense_the_difference(
            db, asset, difference, document, day, actor_id, parked_account_id
        )
        return "expense"
    category = _category(db, tenant_id, asset.category_id)

    def corrected(one: AssetBook) -> bool:
        """Every book by its own state: to its cost, or expense of that book."""
        # a further book keeps its own; the ledger's follows the category
        percent = category.residual_percent
        if one.yearly is not None:
            percent = Decimal(0)
        elif one.book_kind_id is not None and one.residual_percent is not None:
            percent = one.residual_percent
        if one.told_cost is None:
            cost = one.cost + difference
        else:  # a said amount does not follow the bill (D-848)
            cost = follow_told(
                one.told_cost, one.cost, one.booked_cost, one.booked_cost + difference
            )
        add = one.status == "active" and (
            one.start_on is None
            or (
                category.another_price == AnotherPrice.COST
                and (one.months is None or one.months_taken < one.months)
                and cost >= one.written_off
            )
        )
        if add:
            if cost < 0:
                # a further book may count less than was paid: it stops at nought
                if one.book_kind_id is None:
                    raise AssetConflict("the price would go below nought")
                cost = Decimal(0)
            step = money_step(one.currency_code)
            residual = (
                (cost * percent / 100).quantize(step, rounding=DEFAULT_ROUNDING)
                if one.yearly is None
                else Decimal(str(one.yearly["stays"])).quantize(
                    step, rounding=DEFAULT_ROUNDING
                )
            )
            one.cost, one.residual_value = cost, min(residual, cost)
        # paid for either way, so the next bill is not asked the same difference
        one.booked_cost += difference
        db.add(
            AssetCostChange(
                tenant_id=tenant_id,
                asset_id=asset.id,
                book_id=one.id,
                seq=next_seq(db, tenant_id, asset.id),
                day=day,
                difference=difference,
                to_cost=add,
                residual_percent=percent,
                reference=ref[:200],
                reason="Another price on the bill",
                actor_id=actor_id,
            )
        )
        db.flush()
        return add

    add = corrected(book)
    for one in books_of(db, tenant_id, asset.id):
        if one.book_kind_id is not None and one.status == "active":
            corrected(one)
    # the bill booked it where it parked it; move it where it belongs
    target = book.asset_account_id if add else book.expense_account_id
    parked = parked_account_id or book.asset_account_id
    books = has_books()
    # without books there are no accounts to compare: it moves when it is expense
    moves = parked != target if books else not add
    if moves and not _without_books():
        if books and (parked is None or target is None):
            raise AssetConflict(f"asset {asset.code}: its category has no accounts")
        from dotmac_assets.actions import booked_line

        bound_ledger().book(
            db,
            tenant_id=tenant_id,
            owner="assets",
            kind="asset_cost_correction",
            document_id=document,
            entry=Entry(
                day=day,
                currency=book.currency_code,
                lines=(
                    booked_line(
                        target,
                        "cost" if add else "write_off_expense",
                        asset.category_id,
                        difference,
                    ),
                    booked_line(parked, "cost", asset.category_id, -difference),
                ),
            ),
            actor_id=str(actor_id or "system"),
        )
    _event(
        db,
        tenant_id=tenant_id,
        asset_id=asset.id,
        event_type="asset_cost_corrected",
        actor_id=actor_id,
        source_id=document,
        notes=f"{difference} {book.currency_code} to {'cost' if add else 'expense'}",
    )
    db.flush()
    return "cost" if add else "expense"


def _expense_the_difference(
    db: Session,
    asset: Asset,
    difference: Decimal,
    document: UUID,
    day: date,
    actor_id: UUID | None,
    parked_account_id: UUID | None,
) -> None:
    """A later price on an asset without a cost: what it bought was expense, so
    the difference goes from where the bill parked it to the category's expense
    account. Not said where it parked: it sits on that account already."""
    if parked_account_id is None or asset.category_id is None or _without_books():
        return
    target = _category(db, asset.tenant_id, asset.category_id).expense_account_id
    if has_books() and target is None:
        raise AssetConflict(f"asset {asset.code}: its category has no accounts")
    if target == parked_account_id:
        return
    from dotmac_assets.actions import booked_line

    # the currency of what bought it, kept on no book: the company's
    bound_ledger().book(
        db,
        tenant_id=asset.tenant_id,
        owner="assets",
        kind="asset_cost_correction",
        document_id=document,
        entry=Entry(
            day=day,
            currency=company_currency(db, asset.tenant_id),
            lines=(
                booked_line(target, "write_off_expense", asset.category_id, difference),
                booked_line(parked_account_id, "cost", asset.category_id, -difference),
            ),
        ),
        actor_id=str(actor_id or "system"),
    )
    _event(
        db,
        tenant_id=asset.tenant_id,
        asset_id=asset.id,
        event_type="asset_cost_corrected",
        actor_id=actor_id,
        source_id=document,
        notes=f"{difference} to expense: no cost is kept",
    )
    db.flush()


def _bought(
    db: Session, tenant_id: UUID, bought_ref: str, *, lock: bool = False
) -> Asset | None:
    query = select(Asset).where(
        Asset.tenant_id == tenant_id, Asset.bought_ref == bought_ref.strip()
    )
    return db.scalar(query.with_for_update() if lock else query)


def _stays(db: Session, tenant_id: UUID, asset: Asset) -> str | None:
    books = books_of(db, tenant_id, asset.id)
    if AssetState(asset.state) is not AssetState.REGISTERED or any(
        book.start_on is not None or book.written_off or book.months_taken
        for book in books
    ):
        return (
            f"asset {asset.code} has been in use or written off; dispose of it "
            "the ordinary way"
        )
    if asset.custodian_id is not None:
        return f"asset {asset.code} is with someone; take it back first"
    if any(book.reserve or book.impaired or book.prior_loss for book in books):
        return f"asset {asset.code} has an assessed value; reverse the assessment first"
    return _open_work(db, tenant_id, asset)


def _open_work(db: Session, tenant_id: UUID, asset: Asset) -> str | None:
    """A disposal or maintenance still to be ended; a draft stops nothing."""
    disposal = db.scalar(
        select(AssetDisposal.id)
        .where(
            AssetDisposal.tenant_id == tenant_id,
            AssetDisposal.asset_id == asset.id,
            AssetDisposal.status.in_(
                (DisposalStatus.REQUESTED.value, DisposalStatus.APPROVED.value)
            ),
        )
        .limit(1)
    )
    if disposal is not None:
        return f"asset {asset.code} has an open disposal; cancel or book that first"
    if _open_maintenance(db, tenant_id, asset.id) is not None:
        return f"asset {asset.code} has open maintenance; finish or cancel that first"
    return None


def _without_books() -> bool:
    from dotmac_assets import actions  # actions imports this module

    return actions._without_books


def stood_since(db: Session, asset: Asset, states: frozenset[str]) -> date | None:
    """Since which day, by the company's, the asset has stood in statuses outside
    ``states``, from its history. None where the history names none."""
    said = db.execute(
        select(AssetLifecycleEvent.new_state, AssetLifecycleEvent.occurred_at)
        .where(
            AssetLifecycleEvent.tenant_id == asset.tenant_id,
            AssetLifecycleEvent.asset_id == asset.id,
            AssetLifecycleEvent.new_state.is_not(None),
        )
        .order_by(AssetLifecycleEvent.occurred_at.desc())
    )
    since = None
    for state, at in said:
        if state in states:
            break
        since = at
    return None if since is None else company_day(db, asset.tenant_id, since)


def moves_to(
    db: Session, asset: Asset, books: Iterable[AssetBook], to: str, day: date
) -> None:
    """The asset goes to status ``to`` on ``day``; called before it changes, with
    its books locked. A month is left out only if the asset stood still the whole
    of it in a status the company doesn't write off. Every other month stays
    owed, and the next run takes it."""
    states = written_off_states(db, asset.tenant_id)
    back = AssetState(asset.state).value not in states and to in states
    since = stood_since(db, asset, states) if back else None
    for book in books:
        if book.start_on is None:
            if to == AssetState.IN_SERVICE.value:
                book.start_on, book.written_through = day, month_before(day)
            continue
        if not back:
            continue
        if book.written_through is None:
            book.written_through = month_before(day)
            continue
        held = book.written_through
        if since is not None:
            held = max(held, first_of_month(since))
        stood = months_between(held, day) - 1
        if book.yearly is not None:
            rule = YearRule.of(book.yearly)
            stood = 12 * whole_years(rule.year_start_month, held, day)
        if stood > 0:
            book.written_through = months_on(book.written_through, stood)


def written_off_states(db: Session, tenant_id: UUID) -> frozenset[str]:
    standing = (
        state
        for state, spec in WRITE_OFF_WHILE.items()
        if resolve(db, spec, tenant_id=tenant_id)
    )
    return frozenset(("in_service", *standing))


def last_day(month: date) -> date:
    return month.replace(day=calendar.monthrange(month.year, month.month)[1])


def create_valuation(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    book_kind_id = values.get("book_kind_id") or None
    book = book_of(ctx.db, ctx.tenant_id, values["asset_id"], book_kind_id)
    if book is None or book.status != "active":
        raise AssetConflict("the asset has no cost on the books")
    if book_kind_id is not None and not ctx.db.scalar(
        select(BookKind.assessed).where(
            BookKind.tenant_id == ctx.tenant_id, BookKind.id == book.book_kind_id
        )
    ):
        raise AssetConflict("this kind of book keeps no assessed value")
    if book.yearly is not None:
        raise AssetConflict("a book written off by the year takes no assessed value")
    in_use = values.get("value_in_use")
    if values["assessed"] < 0 or (in_use is not None and in_use < 0):
        raise ValueError("a value is not below nought")
    row = AssetValuation(
        id=record_id,
        tenant_id=ctx.tenant_id,
        asset_id=values["asset_id"],
        book_kind_id=book.book_kind_id,
        way=values["way"],
        day=values["day"],
        assessed=values["assessed"],
        value_in_use=in_use,
        currency_code=book.currency_code,
        basis=values["basis"],
        created_by_id=UUID(str(ctx.actor_id)),
    )
    ctx.db.add(row)
    ctx.db.flush()
    return row.id


def create_opening(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    """A draft. What it says is checked against the asset when confirmed. With
    no kind it opens the ledger's own book, in the company's money."""
    cost, written = values["cost"], values["written_off"]
    if not 0 <= written <= cost:
        raise ValueError("written off is not below nought and not above the cost")
    kind_id = values.get("book_kind_id") or None
    if kind_id is None:
        if not values.get("category_id"):
            raise ValueError("say the category")
        currency = company_currency(ctx.db, ctx.tenant_id)
    else:
        ledger = ledger_book_of(ctx.db, ctx.tenant_id, values["asset_id"])
        if ledger is None:
            raise AssetConflict("the asset has no cost on the books")
        currency = ledger.currency_code
    row = BookOpening(
        id=record_id,
        tenant_id=ctx.tenant_id,
        asset_id=values["asset_id"],
        book_kind_id=kind_id,
        category_id=values.get("category_id") if kind_id is None else None,
        opened_on=values["opened_on"],
        cost=cost,
        written_off=written,
        months_taken=values["months_taken"],
        currency_code=currency,
        basis=values["basis"],
        created_by_id=UUID(str(ctx.actor_id)),
    )
    ctx.db.add(row)
    ctx.db.flush()
    return row.id


def term_of(
    db: Session, tenant_id: UUID, category_id: UUID, book_kind_id: UUID
) -> BookTerm | None:
    """The terms of an active kind for a category."""
    return db.scalar(
        select(BookTerm)
        .join(
            BookKind,
            (BookKind.tenant_id == BookTerm.tenant_id)
            & (BookKind.id == BookTerm.book_kind_id),
        )
        .where(
            BookTerm.tenant_id == tenant_id,
            BookTerm.category_id == category_id,
            BookTerm.book_kind_id == book_kind_id,
            BookTerm.retired_on.is_(None),
            BookKind.active.is_(True),
        )
    )


def periods_due(book: AssetBook, through: date) -> tuple[Decimal, int]:
    """``(amount, periods)`` a book has to take up to ``through``'s month:
    months, or whole years on a yearly book."""
    minor = currency_of(book.currency_code).minor_units
    if book.yearly is not None:
        return take_years(
            YearRule.of(book.yearly),
            cost=book.cost,
            written_off=book.written_off,
            stays=book.residual_value,
            taken=book.months_taken,
            start_on=book.start_on,
            written_through=book.written_through,
            through=through,
            minor=minor,
        )
    return charge(
        value=book.cost - book.written_off,
        residual=book.residual_value,
        months=book.months,
        taken=book.months_taken,
        periods=months_between(book.written_through, through),
        method=Method(book.method),
        minor=minor,
    )


def year_lines(book: AssetBook, through: date) -> list[dict[str, str]] | None:
    """Each year a yearly book takes up to ``through``, with the value after it,
    to be kept where it is taken. None for a book by the month."""
    if book.yearly is None:
        return None
    parts = year_parts(
        YearRule.of(book.yearly),
        cost=book.cost,
        written_off=book.written_off,
        stays=book.residual_value,
        taken=book.months_taken,
        start_on=book.start_on,
        written_through=book.written_through,
        through=through,
        minor=currency_of(book.currency_code).minor_units,
    )
    left, out = book.cost - book.written_off, []
    for end, amount in parts:
        left -= amount
        out.append(
            {
                "year": last_day(end).isoformat(),
                "amount": str(amount),
                "value": str(left),
            }
        )
    return out


def prepare_write_off_run(
    db: Session,
    *,
    tenant_id: UUID,
    month: date,
    currency: str,
    actor_id: UUID,
    book_kind_id: UUID | None = None,
) -> WriteOffRun:
    """A draft of one month. One draft or booked run per month, currency and
    kind of book."""
    month = first_of_month(month)
    kind = None
    if book_kind_id is not None:
        kind = db.scalar(
            select(BookKind).where(
                BookKind.tenant_id == tenant_id, BookKind.id == book_kind_id
            )
        )
        if kind is None or not kind.active:
            raise AssetConflict("this kind of book has ended")
    # a kind written off by the year: one run per year, kept under its last month
    by_year = kind is not None and kind.period == Period.YEAR
    if by_year:
        month = year_end(month, kind.year_start_month or 1)
    if last_day(month) > today(db, tenant_id):
        raise AssetConflict(f"this {'year' if by_year else 'month'} hasn't ended yet")
    standing = db.scalar(
        select(WriteOffRun.id).where(
            WriteOffRun.tenant_id == tenant_id,
            WriteOffRun.month == month,
            WriteOffRun.currency_code == currency,
            of_kind(WriteOffRun.book_kind_id, book_kind_id),
            WriteOffRun.status.in_((RunStatus.DRAFT, RunStatus.BOOKED)),
        )
    )
    if standing is not None:
        raise AssetConflict("this month already has a write-off run")
    states = written_off_states(db, tenant_id)
    found = db.execute(
        select(AssetBook, Asset)
        .join(
            Asset,
            (Asset.tenant_id == AssetBook.tenant_id) & (Asset.id == AssetBook.asset_id),
        )
        .where(
            AssetBook.tenant_id == tenant_id,
            AssetBook.currency_code == currency,
            of_kind(AssetBook.book_kind_id, book_kind_id),
            AssetBook.status == "active",
            AssetBook.start_on <= last_day(month),
        )
        .order_by(Asset.code)
    ).all()
    lines = []
    for book, asset in found:
        if AssetState(asset.state).value not in states or book.written_through is None:
            continue
        amount, months = periods_due(book, month)
        if amount <= 0:
            continue
        posts = book_kind_id is None
        if (
            posts
            and has_books()
            and (book.expense_account_id is None or book.written_off_account_id is None)
        ):
            raise AssetConflict(f"asset {asset.code}: its category has no accounts")
        lines.append(
            WriteOffLine(
                tenant_id=tenant_id,
                book_id=book.id,
                amount=amount,
                months=months,
                value_after=book.cost - book.written_off - amount,
                years=year_lines(book, month),
                months_taken_before=book.months_taken,
                through_before=book.written_through,
                expense_account_id=book.expense_account_id,
                written_off_account_id=book.written_off_account_id,
            )
        )
    if not lines:
        raise AssetConflict("nothing is left to write off for this month")
    run = WriteOffRun(
        tenant_id=tenant_id,
        month=month,
        book_kind_id=book_kind_id,
        currency_code=currency,
        total=sum((line.amount for line in lines), Decimal(0)),
        created_by_id=actor_id,
    )
    db.add(run)
    db.flush()
    for line in lines:
        line.run_id = run.id
        db.add(line)
    db.flush()
    return run


__all__ = [
    "asset_from_purchase",
    "booked_cost",
    "correct_bought_cost",
    "why_not_withdrawn",
    "withdraw_bought_asset",
    "book_of",
    "books_of",
    "create_opening",
    "term_of",
    "today",
    "ledger_book_of",
    "of_kind",
    "last_day",
    "periods_due",
    "year_lines",
    "prepare_write_off_run",
    "take_terms",
    "record_cost",
    "set_category_accounts",
    "moves_to",
    "stood_since",
    "written_off_states",
]
