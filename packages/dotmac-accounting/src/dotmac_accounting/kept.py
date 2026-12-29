"""Booking what was kept while this application had no accounting.

From the chosen day on, each kept order is booked; before it, it is part of the
opening balance and only marked so. All of it in one save: one order that can't
be booked refuses the whole, and says which."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.booking import (
    Entry,
    KeptOrder,
    LedgerRefusal,
    Line,
    bound_ledger,
    has_books,
    kept_not_sent,
    mark_sent,
)
from dotmac_kernel.commands import Key, run_together
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import BookingOrderSent
from dotmac_kernel.rates import document_rate
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_accounting.ledger import (
    _mark_booked_here,
    left_to_opening,
    onto_the_opening,
    own_ledger,
)
from dotmac_accounting.roles import with_accounts


def entry_of(order: KeptOrder) -> Entry:
    """The entry as it was asked. What a line was for (a department) is not in
    a kept order, so it is not booked."""
    said = order.entry
    lines = []
    for name, debit, credit, dimensions, keys, *settles in said["lines"]:
        role = name.removeprefix("role:") if name.startswith("role:") else ""
        paid_off = None
        if settles:
            owner, kind, document = settles[0]
            paid_off = (owner, kind, UUID(document))
        lines.append(
            Line(
                None if role else UUID(name),
                debit=Decimal(debit),
                credit=Decimal(credit),
                dimensions=tuple((UUID(a), UUID(b)) for a, b in dimensions),
                role=role,
                keys=tuple((a, b) for a, b in keys),
                settles=paid_off,
            )
        )
    rate = said.get("rate")
    return Entry(
        date.fromisoformat(said["day"]),
        said["currency"],
        tuple(lines),
        None if rate is None else Decimal(rate),
    )


def _in_order(order: KeptOrder) -> tuple[str, bool]:
    """By day; on one day what is paid off before what pays it."""
    return order.entry["day"], any(len(line) > 5 for line in order.entry["lines"])


def _not_booked(order: KeptOrder, exc: Exception) -> LedgerRefusal:
    return LedgerRefusal(
        f"{order.owner} {order.kind} {order.document_id} of {order.entry['day']}: {exc}"
    )


def _left_open(db: Session, tenant_id: UUID, order: KeptOrder) -> bool:
    mark = BookingOrderSent
    return (
        db.scalar(
            select(mark.id).where(
                mark.tenant_id == tenant_id,
                mark.owner == order.owner,
                mark.order_id == order.order_id,
                mark.part == "open",
            )
        )
        is not None
    )


def _against_the_opening(
    db: Session, tenant_id: UUID, order: KeptOrder, entry: Entry
) -> Entry | None:
    """``entry`` takes back something in the opening balance: its lines on what
    that stood on; None where it can't be tied."""
    try:
        lines = with_accounts(
            db,
            tenant_id,
            order.owner,
            getattr(bound_ledger(), "catalogues", None),
            entry.lines,
        )
    except LedgerRefusal:
        return None  # no account for a line: a person says where
    found = onto_the_opening(db, tenant_id, lines)
    return None if found is None or not found else replace(entry, lines=found)


def _opposite(
    ctx: ListContext, order: KeptOrder, posting_day: date
) -> tuple[bool, Any]:
    """What the opening balance holds, taken back, under the document's kind with
    an ending of its own. ``(tied, call)``: not tied, nothing is booked and it
    stays listed; no call, the rules make no entry of it."""
    from dotmac_accounting import commands

    db, tenant_id, actor_id = ctx.db, ctx.tenant_id, ctx.actor_id
    try:
        entry = entry_of(order)
        found = with_accounts(
            db,
            tenant_id,
            order.owner,
            getattr(bound_ledger(), "catalogues", None),
            entry.lines,
        )
        lines = onto_the_opening(
            db,
            tenant_id,
            tuple(replace(x, debit=x.credit, credit=x.debit) for x in found),
            entry.day,
        )
    except LedgerRefusal:
        return False, None  # no account for a line: a person says where
    if lines is None:
        return False, None
    if entry.rate is None:
        try:
            # the rate of the document's own day
            rate = document_rate(
                db,
                tenant_id,
                entry.currency,
                entry.day,
                actor_id=actor_id,
                document=("booking_order", order.order_id),
            )
        except (ConflictError, ValueError) as exc:
            raise _not_booked(order, exc) from exc
        entry = replace(entry, rate=rate)
    value = commands.KeptBooking(
        order.owner,
        f"{order.kind}_opening_back",
        order.document_id,
        replace(entry, day=order.ended_on, lines=lines),
        None if posting_day == order.ended_on else posting_day,
    )
    if not lines or commands.books_nothing(db, tenant_id, value):
        return True, None
    return True, (commands.KEPT, value, Key("form", f"kept_end:{order.order_id}"))


def book_kept(ctx: ListContext, *, first_day: date) -> dict[str, int]:
    """``booked``, ``opening`` (before the day), ``reversed``, and ``waiting``:
    takings back with no open day yet. The day leaves out only what never came
    into these books; a taking back of an entry they hold is always booked.
    Each entry is posted by accounting's own command, all in the one save."""
    # the commands import the manifest, which imports this module
    from dotmac_accounting import commands

    if not has_books():
        raise ConflictError("This application keeps no books.", code="blocked")
    db, tenant_id, actor_id = ctx.db, ctx.tenant_id, ctx.actor_id
    ledger = bound_ledger()
    done = {"booked": 0, "opening": 0, "reversed": 0}
    orders = kept_not_sent(db, tenant_id)
    calls, sent = [], []
    #: (order, part) that no entry is made of: part of the opening balance
    left: set[tuple[UUID, str]] = set()
    waiting: list[str] = []
    #: order ids left to the opening balance by this press
    opened: set[UUID] = set()
    for order in sorted((o for o in orders if o.part == "book"), key=_in_order):
        document = {
            "tenant_id": tenant_id,
            "owner": order.owner,
            "kind": order.kind,
            "document_id": order.document_id,
        }
        if ledger.booked(db, **document) is None:
            own_day = date.fromisoformat(order.entry["day"])
            # it takes back what these books hold: never left out, and booked
            # on the first day that takes entries
            posting_day = None
            if order.here:
                posting_day = commands.open_day(db, tenant_id, own_day)
                if posting_day is None:
                    waiting.append(f"{order.owner} {order.document_id} of {own_day}")
                    continue
                if posting_day == own_day:
                    posting_day = None
            elif order.may_post_later:
                moved = own_ledger().posts_on(db, tenant_id, own_day)
                posting_day = None if moved == own_day else moved
            if own_day < first_day and not order.here:
                done["opening"] += 1
                left.add((order.order_id, order.part))
                opened.add(order.order_id)
                # said of the document before anything after it is booked: its
                # payment in this same press finds it
                if not left_to_opening(db, tenant_id, order.owner, order.document_id):
                    db.add(
                        BookingOrderSent(
                            tenant_id=tenant_id,
                            owner=order.owner,
                            order_id=order.document_id,
                            part="odoc",
                        )
                    )
                    db.flush()
            else:
                try:
                    entry = entry_of(order)
                    if order.opening or opened.intersection(order.takes_back):
                        entry = _against_the_opening(db, tenant_id, order, entry)
                        if entry is None:
                            continue  # nobody can tie it: it stays listed
                    if entry.rate is None:
                        rate = document_rate(
                            db,
                            tenant_id,
                            entry.currency,
                            entry.day,
                            actor_id=actor_id,
                            document=("booking_order", order.order_id),
                        )
                        entry = replace(entry, rate=rate)
                except (ConflictError, ValueError) as exc:
                    raise _not_booked(order, exc) from exc
                value = commands.KeptBooking(
                    order.owner, order.kind, order.document_id, entry, posting_day
                )
                if commands.books_nothing(db, tenant_id, value):
                    own_ledger().book(
                        db,
                        entry=entry,
                        actor_id=actor_id,
                        posting_day=posting_day,
                        **document,
                    )
                else:
                    key = Key("form", f"kept:{order.order_id}")
                    calls.append((commands.KEPT, value, key))
                done["booked"] += 1
        sent.append(order)
    # One run_together for both: a second in the same save asks for rows the
    # first did not lock, and is refused every time. What is taken back was
    # booked by an earlier press; one booked only now is taken back by the next.
    for order in (o for o in orders if o.part == "end" and o.ended_on is not None):
        standing = commands.standing_entry(db, tenant_id, order)
        if standing is None and not order.entry["lines"]:
            # kept only as a taking back, and nothing stands to reverse (a
            # second kind of the document that was never booked): closed
            sent.append(order)
            done["closed"] = done.get("closed", 0) + 1
            continue
        if standing is None:
            # Left to the opening balance and taken back since: these books hold
            # it through that balance, so its taking back is booked, whatever
            # the chosen day says. What nobody can tie to it stays listed.
            if not _left_open(db, tenant_id, order):
                continue
            day = commands.open_day(db, tenant_id, order.ended_on)
            if day is None:
                waiting.append(f"{order.owner} {order.document_id} of {order.ended_on}")
                continue
            tied, call = _opposite(ctx, order, day)
            if not tied:
                continue
            if call is not None:
                calls.append(call)
            sent.append(order)
            done["reversed"] += 1
            continue
        # what these books hold is always reversed in them, whatever the
        # chosen day says: on its own day, or the first one that takes entries
        day = commands.open_day(
            db,
            tenant_id,
            max(order.ended_on, commands.entry_day(db, tenant_id, order)),
        )
        if day is None:
            waiting.append(f"{order.owner} {order.document_id} of {order.ended_on}")
            continue
        value = commands.KeptReversal(
            standing,
            order.owner,
            order.kind,
            order.document_id,
            day,
            "Taken back before it was booked.",
        )
        key = Key("form", f"kept_end:{order.order_id}")
        calls.append((commands.KEPT_REVERSE, value, key))
        sent.append(order)
        done["reversed"] += 1
    if calls:
        run_together(ctx, calls)
    mark_sent(db, tenant_id, sent)
    # these went into this app's own books, or were left to its opening balance:
    # no total has them. The second kind has its own word, and a check shows it.
    for order in sent:
        if (order.order_id, order.part) in left:
            db.add(
                BookingOrderSent(
                    tenant_id=tenant_id,
                    owner=order.owner,
                    order_id=order.order_id,
                    part="oend" if order.part == "end" else "open",
                )
            )
        else:
            _mark_booked_here(db, tenant_id, order.owner, order.order_id)
    if waiting:
        done["waiting"] = len(waiting)
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="user",
        actor_id=actor_id,
        action="booking.kept_booked",
        entity_type="booking_order",
        entity_id=str(tenant_id),
        details={
            "first_day": first_day.isoformat(),
            **done,
            # by name: nothing is left out in silence
            "waits_for": waiting[:100],
            "left_to_opening": [
                f"{o.owner} {o.kind} {o.document_id} of {o.entry['day']}"
                for o in orders
                if (o.order_id, o.part) in left
            ][:100],
        },
    )
    return done


def book_kept_action(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> None:
    """From the chosen day, or from the first day of this month."""
    from dotmac_accounting.uses import _month

    typed = values.get("first_day")
    month = _month(ctx, record_id)
    first = date.fromisoformat(str(typed)) if typed else month.start_date
    book_kept(ctx, first_day=first)


__all__ = ["book_kept", "book_kept_action", "entry_of"]
