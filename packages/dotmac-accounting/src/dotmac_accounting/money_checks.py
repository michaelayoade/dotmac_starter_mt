"""The ledger's money checks (one list with the exceptions page)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Final
from uuid import UUID

from dotmac_kernel.booking import (
    KeptOrder,
    bound_ledger,
    ended_before_sent,
    kept_not_sent,
)
from dotmac_kernel.display import company_day, load_display
from dotmac_kernel.money_checks import (
    MoneyCheck,
    MoneyRow,
    MoneyTotal,
    NotHere,
    money_totals,
    register_money_checks,
)
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import resolve_strict
from sqlalchemy import text
from sqlalchemy.orm import Session

from dotmac_accounting.ledger import books_began, opening_holds, opening_holds_end
from dotmac_accounting.models import SCHEMA
from dotmac_accounting.posting_settings import TOTAL_WAIT_DAYS, rules_spec
from dotmac_accounting.service import BOOKED_LIKE, HAND_KINDS

_ENTRIES: Final = f"{SCHEMA}.journal_entries"
_LINES: Final = f"{SCHEMA}.journal_lines"
_INTAKE: Final = f"{SCHEMA}.posting_intake_rows"
_STANDING: Final = "('POSTED', 'REVERSED')"

_ACCOUNTS: Final = f"{SCHEMA}.accounts"
_POSTED: Final = f"{SCHEMA}.posted_ledger_lines"

#: A line one of ``:owners`` booked, a reversal of one included.
_BOOKED_BY: Final = f"""(l.source_owner = ANY(:owners) OR (
    l.source_owner = 'accounting.reversal' AND l.source_document_id IN (
        SELECT b.journal_id::text FROM {_POSTED} b
        WHERE b.tenant_id = :tenant_id AND b.source_owner = ANY(:owners))))"""  # noqa: S608 - own schema and literals; values are bound


#: A line of an entry made by hand, as the ledger itself tells it
#: (`service._made_by_hand`): no document kind of a program's, and no intake.
_HAND: Final = f"""(l.source_document_kind = ANY(:hand_kinds)
    AND l.source_version NOT LIKE :booked
    AND NOT EXISTS (SELECT 1 FROM {_INTAKE} i
                    WHERE i.tenant_id = l.tenant_id
                      AND i.journal_id = l.journal_id))"""  # noqa: S608 - own schema and literals; values are bound


@dataclass(frozen=True, slots=True)
class Keyed(MoneyRow):
    """A finding, and what stays the same about it while its words run on: the
    ledger account and the currency."""

    key: str = ""


def _ids_in(entry: object) -> set[str]:
    """Every account a posting rule names, whatever chooses among them."""
    if isinstance(entry, str):
        return {entry}
    if isinstance(entry, dict):
        return {found for value in entry.values() for found in _ids_in(value)}
    return set()


def _accounts_of(
    db: Session, tenant_id: UUID, total: MoneyTotal, named: str | None
) -> set[str]:
    if named is None:
        rules = resolve_strict(
            db, rules_spec(total.owner), scope=SettingScope.tenant(tenant_id)
        )
        roles = (total.role, *total.also)
        return set().union(*(_ids_in(rules.get(role)) for role in roles))
    found = db.execute(
        text(
            f"SELECT id::text FROM {_ACCOUNTS} "  # noqa: S608 - own schema; bound
            "WHERE tenant_id = :tenant_id AND (id::text = :named OR code = :named)"
        ),
        {"tenant_id": tenant_id, "named": named},
    )
    return set(found.scalars())


def _not_in_the_books(db: Session, tenant_id: UUID) -> list[KeptOrder]:
    """Kept orders the ledger has no entry for. A module that keeps its own list
    goes on listing what a command booked at once, which is nothing to wait for."""
    ledger = bound_ledger()
    return [
        order
        for order in kept_not_sent(db, tenant_id)
        if order.part != "book"
        or ledger.booked(
            db,
            tenant_id=tenant_id,
            owner=order.owner,
            kind=order.kind,
            document_id=order.document_id,
        )
        is None
    ]


def _still_to_come(
    db: Session, tenant_id: UUID
) -> Iterator[tuple[KeptOrder, date, int]]:
    """What "Book what was kept" would still book: the order, the day, and 1, or
    -1 for a taking back. Not what the opening balances hold."""
    began = books_began(db, tenant_id)
    for order in _not_in_the_books(db, tenant_id):
        if order.part == "end":
            assert order.ended_on is not None
            yield order, order.ended_on, -1
        elif not opening_holds(began, order):
            yield order, date.fromisoformat(order.entry["day"]), 1
    for order in ended_before_sent(db, tenant_id):
        assert order.ended_on is not None
        if not opening_holds(began, order):
            yield order, date.fromisoformat(order.entry["day"]), 1
        elif opening_holds_end(began, order):
            continue
        yield order, order.ended_on, -1


def _kept(db: Session, tenant_id: UUID, until: date | None = None) -> dict:
    """What the orders not yet in the books would add to debit less credit, by
    owner, currency and by what each line names: they are named as such, not as a
    difference. An order taken back takes its amounts off."""
    found: dict[tuple[str, str, str], Decimal] = {}
    for order, day, sign in _still_to_come(db, tenant_id):
        if until is not None and day > until:
            continue
        for name, debit, credit, *_ in order.entry.get("lines", ()):
            at = (order.owner, order.entry["currency"], name)
            moved = sign * (Decimal(debit) - Decimal(credit))
            found[at] = found.get(at, Decimal(0)) + moved
    return found


def _owner_of(total: MoneyTotal) -> str:
    return total.owner or total.module


def _values(db: Session, tenant_id: UUID) -> dict:
    return {
        "tenant_id": tenant_id,
        "day": company_day(db, tenant_id, datetime.now(UTC)),
        "zone": str(load_display(db, tenant_id).timezone),
    }


def _compare(
    db: Session, tenant_id: UUID, number: int, until: date | None = None
) -> tuple[MoneyRow, ...]:
    totals = [t for t in money_totals() if t.number == number]
    if not totals:
        raise NotHere
    values = _values(db, tenant_id)
    if until is not None:
        values["day"] = until
    kept = _kept(db, tenant_id, until)
    wrong: list[MoneyRow] = []
    for total in totals:
        # Several of a module's rows may name one account: added up first.
        owed: dict[tuple[str, frozenset[str]], Decimal] = {}
        named: dict[frozenset[str], set[str]] = {}
        for row in db.execute(text(total.sql), values):
            accounts = frozenset(_accounts_of(db, tenant_id, total, row.account))
            if not accounts:
                if row.total:
                    said = row.account or total.role
                    record = f"{total.code} {row.currency}: no account for {said}"
                    wrong.append(Keyed(record, None, row.total, record))
                continue
            at = (row.currency, accounts)
            owed[at] = owed.get(at, Decimal(0)) + row.total
            roles = (total.role, *total.also)
            named[accounts] = {*(f"role:{role}" for role in roles), *accounts}
        only = f" AND {_BOOKED_BY}" if total.own else ""
        owner = _owner_of(total)
        for (currency, accounts), expected in owed.items():
            held = db.execute(
                text(
                    "SELECT coalesce(sum(l.original_debit - l.original_credit), 0) "  # noqa: S608
                    f"FROM {_POSTED} l WHERE l.tenant_id = :tenant_id "
                    "AND l.currency_code = :currency AND l.posting_date <= :day "
                    f"AND l.account_id::text = ANY(:accounts){only}"
                ),
                {
                    **values,
                    "currency": currency,
                    "accounts": sorted(accounts),
                    "owners": [owner],
                },
            ).scalar_one()
            held += sum(
                (
                    amount
                    for (by, in_currency, name), amount in kept.items()
                    if in_currency == currency
                    and name in named[accounts]
                    and (not total.own or by == owner)
                ),
                Decimal(0),
            )
            balance = -held if total.credit else held
            if balance != expected:
                record = f"{total.code} {currency}"
                key = f"{record} {','.join(sorted(accounts))}"
                wrong.append(Keyed(record, None, expected - balance, key))
    return tuple(wrong)


def _tax_accounts(db: Session, tenant_id: UUID) -> tuple[list[str], list[str]]:
    """The accounts the tax totals name, and who books tax on them."""
    totals = [t for t in money_totals() if t.tax]
    if not totals:
        raise NotHere
    values = _values(db, tenant_id)
    accounts: set[str] = set()
    for total in totals:
        if total.role:  # named by the posting rules, with or without a document
            accounts |= _accounts_of(db, tenant_id, total, None)
            continue
        for row in db.execute(text(total.sql), values):
            accounts |= _accounts_of(db, tenant_id, total, row.account)
    return sorted(accounts), sorted({_owner_of(t) for t in totals})


def _tax_rest(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """One line for each tax account and currency: what stands on it beyond the
    documents' own entries, each source with its amount (debit less credit)."""
    accounts, owners = _tax_accounts(db, tenant_id)
    found = db.execute(
        text(
            f"""
            SELECT l.account_code, l.currency_code,
                   CASE WHEN {_HAND} THEN 'by hand'
                        ELSE l.source_owner || ' ' || l.source_document_kind
                   END AS source,
                   sum(l.original_debit - l.original_credit) AS amount
            FROM {_POSTED} l
            WHERE l.tenant_id = :tenant_id AND l.account_id::text = ANY(:accounts)
              AND NOT {_BOOKED_BY}
            GROUP BY 1, 2, 3
            HAVING sum(l.original_debit - l.original_credit) <> 0
            ORDER BY 1, 2, 3
            """  # noqa: S608 - own schema and literals; values are bound
        ),
        {
            "tenant_id": tenant_id,
            "accounts": accounts,
            "owners": owners,
            "hand_kinds": sorted(HAND_KINDS),
            "booked": BOOKED_LIKE,
        },
    )
    lines: dict[tuple[str, str], list] = {}
    for row in found:
        lines.setdefault((row.account_code, row.currency_code), []).append(row)
    return tuple(
        MoneyRow(
            f"{account} {currency}: "
            + "; ".join(f"{row.source} {row.amount:f}" for row in rows),
            None,
            sum((row.amount for row in rows), Decimal(0)),
        )
        for (account, currency), rows in lines.items()
    )


def _tax_by_hand(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    accounts, _ = _tax_accounts(db, tenant_id)
    found = db.execute(
        text(
            f"""
            SELECT e.id, e.posted_at,
                   sum(l.original_debit - l.original_credit) AS amount
            FROM {_ENTRIES} e
            JOIN {_POSTED} l ON l.tenant_id = e.tenant_id AND l.journal_id = e.id
            WHERE e.tenant_id = :tenant_id AND e.status = 'POSTED'
              AND e.reverses_journal_id IS NULL
              AND l.account_id::text = ANY(:accounts) AND {_HAND}
            GROUP BY e.id, e.posted_at
            """  # noqa: S608 - own schema and literals; values are bound
        ),
        {
            "tenant_id": tenant_id,
            "accounts": accounts,
            "hand_kinds": sorted(HAND_KINDS),
            "booked": BOOKED_LIKE,
        },
    )
    return tuple(MoneyRow(str(r.id), r.posted_at, r.amount) for r in found)


def _control_accounts(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    return _compare(db, tenant_id, 9)


def control_accounts_at(
    db: Session, tenant_id: UUID, day: date
) -> tuple[MoneyRow, ...]:
    """The control accounts against their documents as both stood on ``day``."""
    return _compare(db, tenant_id, 9, day)


def _stock_value(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    return _compare(db, tenant_id, 8)


def _orders_not_sent(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    return tuple(
        MoneyRow(
            f"kept, not sent: {o.owner} {o.kind} {o.document_id} ({o.part})",
            None,
            None,
        )
        for o in (
            *_not_in_the_books(db, tenant_id),
            *ended_before_sent(db, tenant_id),
        )
    )


#: How a total that waits says so, in the list of what is not booked.
WAITS: Final = "waits for the total that books"

#: How a daily total that was not taken in for what it says is kept, whole. A person
#: books it once that is solved, no job.
KEPT_WHOLE: Final = "kept whole: "


def _waited_long(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    days = resolve_strict(db, TOTAL_WAIT_DAYS, scope=SettingScope.tenant(tenant_id))
    rows = db.execute(
        text(
            f"""
            SELECT document_kind || ' ' || document_id AS record,
                   refused_at, amount
            FROM {SCHEMA}.refused_bookings
            WHERE tenant_id = :tenant_id AND settled_at IS NULL
              AND reason LIKE :waits AND refused_at <= :latest
            """  # noqa: S608 - own schema and literals; values are bound
        ),
        {
            "tenant_id": tenant_id,
            "waits": f"{WAITS}%",
            "latest": datetime.now(UTC) - timedelta(days=int(days)),
        },
    )
    return tuple(MoneyRow(r.record, r.refused_at, r.amount) for r in rows)


#: What the function checks read (the totals' own tables are in their SQL).
_KEPT_ORDERS: Final = ("booking_orders", "booking_orders_sent")
_COMPARED: Final = (_ACCOUNTS, _POSTED, _ENTRIES, *_KEPT_ORDERS)
_TAX_READ: Final = (_ACCOUNTS, _POSTED, _INTAKE)

CHECKS: Final = (
    # read, not solved: "Book what was kept" took these to be in the balances
    MoneyCheck(
        "ledger.left_to_opening",
        12,
        "accounting",
        "accounting.journal.read",
        "See that the opening balances hold them.",
        """
        SELECT s.owner || ' ' || COALESCE(o.kind || ' ' || o.document_id::text,
                                          s.order_id::text)
                   || CASE WHEN s.part = 'oend' THEN ' taken back' ELSE '' END
                   || ' left to the opening balance'
                   || COALESCE(' (' || o.currency || ')', '') AS record,
               NULL::timestamptz AS since,
               -- a taking back left there counts the other way
               CASE WHEN s.part = 'oend' THEN -1 ELSE 1 END * o.debit AS amount
        FROM public.booking_orders_sent s
        LEFT JOIN LATERAL (
            SELECT b.kind, b.document_id, b.entry ->> 'currency' AS currency,
                   (SELECT sum((l ->> 1)::numeric)
                    FROM json_array_elements(b.entry -> 'lines') AS l) AS debit
            FROM public.booking_orders b
            WHERE b.tenant_id = s.tenant_id AND b.id = s.order_id
        ) o ON true
        WHERE s.tenant_id = :tenant_id AND s.part IN ('open', 'oend')
        """,
        informs=True,
    ),
    # a wrong press shows by itself: the invoice can't be in both
    MoneyCheck(
        "ledger.in_opening_and_booked",
        12,
        "accounting",
        "accounting.journal.post",
        'Take the word back under "Said to be in the opening balance", or '
        "reverse the invoice's entry.",
        f"""
        SELECT w.owner || ' ' || w.document_kind || ' ' || w.document_id AS record,
               w.said_at AS since, NULL::numeric AS amount
        FROM {SCHEMA}.opening_words w
        WHERE w.tenant_id = :tenant_id AND w.word = 'said'
          AND NOT EXISTS (
              SELECT 1 FROM {SCHEMA}.opening_words n
              WHERE n.tenant_id = w.tenant_id AND n.owner = w.owner
                AND n.document_id = w.document_id AND n.number > w.number)
          AND EXISTS (
              SELECT 1 FROM {_ENTRIES} e
              WHERE e.tenant_id = w.tenant_id AND e.source_owner = w.owner
                AND e.source_document_kind = w.document_kind
                AND e.source_document_id = w.document_id
                AND e.source_version LIKE '{BOOKED_LIKE}' AND e.status = 'POSTED')
        """,  # noqa: S608 - own schema and literals; values are bound
    ),
    MoneyCheck(
        "ledger.total_waiting_long",
        12,
        "accounting",
        "accounting.journal.post",
        "Find why the total it pays off has not arrived.",
        rows=_waited_long,
        tables=(f"{SCHEMA}.refused_bookings",),
    ),
    MoneyCheck(
        "ledger.control_accounts",
        9,
        "accounting",
        "accounting.journal.post",
        "Find the document or entry that only one side holds, and book or reverse it.",
        rows=_control_accounts,
        tables=_COMPARED,
    ),
    MoneyCheck(
        "ledger.stock_value",
        8,
        "accounting",
        "accounting.journal.post",
        "Find the movement or entry that only one side holds.",
        rows=_stock_value,
        tables=_COMPARED,
    ),
    MoneyCheck(
        "ledger.tax_account_rest",
        9,
        "accounting",
        "accounting.journal.post",
        "Read what else stands on the tax account: remittances, returns, by hand.",
        rows=_tax_rest,
        tables=_TAX_READ,
        informs=True,
    ),
    MoneyCheck(
        "ledger.tax_entry_by_hand",
        9,
        "accounting",
        "accounting.journal.post",
        "Reverse the entry and book it from its document, or confirm it.",
        rows=_tax_by_hand,
        tables=(*_TAX_READ, _ENTRIES),
        kind="accounting.journal",
    ),
    MoneyCheck(
        "ledger.order_not_sent",
        2,
        "accounting",
        "accounting.journal.post",
        "Send the kept orders.",
        rows=_orders_not_sent,
        tables=(*_KEPT_ORDERS, _ENTRIES),
    ),
    # The receiving half of 12: one total per owner, day and currency. That each
    # document is in one is the sender's to show.
    MoneyCheck(
        "ledger.one_daily_total",
        12,
        "accounting",
        "accounting.journal.post",
        "Reverse the second total.",
        f"""
        SELECT source_owner || ' ' || source_document_id AS record,
               min(posted_at) AS since, sum(total_debit_functional) AS amount
        FROM {_ENTRIES}
        WHERE tenant_id = :tenant_id AND status = 'POSTED'
          AND source_document_kind = 'daily_total' AND reverses_journal_id IS NULL
        GROUP BY source_owner, source_document_id
        HAVING count(*) > 1
        """,  # noqa: S608 - own schema and literals; values are bound
    ),
    MoneyCheck(
        "ledger.sides_equal",
        1,
        "accounting",
        "accounting.journal.post",
        "Reverse the entry and book it again.",
        f"""
        SELECT e.id AS record, e.posted_at AS since,
               sum(l.debit_functional) - sum(l.credit_functional) AS amount
        FROM {_ENTRIES} e
        JOIN {_LINES} l ON l.tenant_id = e.tenant_id AND l.journal_id = e.id
        WHERE e.tenant_id = :tenant_id AND e.status IN {_STANDING}
        GROUP BY e.id, e.posted_at
        HAVING sum(l.debit) <> sum(l.credit)
            OR sum(l.debit_functional) <> sum(l.credit_functional)
        """,  # noqa: S608 - own schema and literals; values are bound
        kind="accounting.journal",
    ),
    MoneyCheck(
        "ledger.kept_order_has_its_entry",
        2,
        "accounting",
        "accounting.journal.post",
        "Send the kept order again.",
        f"""
        SELECT i.id AS record, i.received_at AS since, NULL::numeric AS amount
        FROM {_INTAKE} i
        LEFT JOIN {_ENTRIES} e
          ON e.tenant_id = i.tenant_id AND e.id = i.journal_id
         AND e.status IN {_STANDING}
        WHERE i.tenant_id = :tenant_id AND i.state = 'posted' AND e.id IS NULL
        """,  # noqa: S608 - own schema and literals; values are bound
    ),
    MoneyCheck(
        "ledger.one_entry_per_document",
        2,
        "accounting",
        "accounting.journal.post",
        "Reverse the second entry.",
        f"""
        SELECT (array_agg(id ORDER BY posted_at))[1] AS record,
               min(posted_at) AS since, sum(total_debit_functional) AS amount
        FROM {_ENTRIES}
        WHERE tenant_id = :tenant_id AND status = 'POSTED'
          AND reverses_journal_id IS NULL
        GROUP BY source_owner, source_document_kind, source_document_id,
                 CASE WHEN source_version LIKE '{BOOKED_LIKE}' THEN '{BOOKED_LIKE}'
                      ELSE source_version END
        HAVING count(*) > 1
        """,  # noqa: S608 - own schema and literals; values are bound
        kind="accounting.journal",
    ),
    MoneyCheck(
        "ledger.reversal_is_exact",
        6,
        "accounting",
        "accounting.journal.post",
        "Reverse the wrong reversal and reverse the entry again.",
        f"""
        SELECT r.reverses_journal_id AS record, min(r.posted_at) AS since,
               sum(l.debit_functional - l.credit_functional) AS amount
        FROM {_ENTRIES} r
        JOIN {_LINES} l ON l.tenant_id = r.tenant_id
         AND l.journal_id IN (r.id, r.reverses_journal_id)
        WHERE r.tenant_id = :tenant_id AND r.status IN {_STANDING}
          AND r.reverses_journal_id IS NOT NULL
        GROUP BY r.reverses_journal_id, l.account_id
        HAVING sum(l.debit_functional - l.credit_functional) <> 0
            OR count(DISTINCT r.id) > 1
        """,  # noqa: S608 - own schema and literals; values are bound
        kind="accounting.journal",
    ),
)

register_money_checks(*CHECKS)

__all__ = ["CHECKS"]
