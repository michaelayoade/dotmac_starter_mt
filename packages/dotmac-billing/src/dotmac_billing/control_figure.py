"""One control figure a day, beside the daily totals.

The row is worked out from billing's own documents and kept orders, never from
the totals: what the documents of this run moved by role, what customers owe and
the tax on the invoices at that moment, and beside each the part that is in no
total yet. It names the totals made since the last row, and the highest number
per currency, so that the accounting application compares up to a number and
never up to a time. The accounting application books nothing from it.

A row too long for one message is cut into pieces (``piece``: which of how
many), made in one save, the figures in the first. The receiving side counts a
row only when it has every piece.

Both readings must see the same moment: a row is made only in a save that reads
one snapshot (REPEATABLE READ or above). Without that no row is made, and the
accounting application says that none comes. A row never changes.

Not proven by it: that the right customer was credited, or that a role points to
the right account, that two opposite mistakes on one day did not cancel, or that
an exchange rate is right. Only receivable and tax are read from the documents.

The row is made inside its own savepoint with a time limit: a row that fails or
is slow is left out, the day's totals are saved all the same, and the next run
makes it. The accounting application reports a row that does not come.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from time import monotonic
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.booking import KeptOrder, kept_not_sent
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_day, load_display
from dotmac_kernel.idempotency import fingerprint_of
from dotmac_kernel.resource_api import (
    ResourceDeclaration,
    ResourceScopes,
    publish_router,
)
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import get_spec, resolve_value
from dotmac_posting_contracts import (
    OUTPUT_TAX_SETTLED,
    OUTPUT_TAX_UNSETTLED,
    RECEIVABLE,
    TAX_CODE_ID,
    TREATMENT_CODE,
    UNKEYED_REASON,
)
from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from dotmac_billing import models, money_checks, service, vat_sent
from dotmac_billing.daily_total_feed import READ_SCOPE

RESOURCE: Final = "control_figures"
#: The most total lines one piece carries, as much as one daily total may.
PIECE_LINES: Final = 500
_OWNER: Final = "billing"
_LOG: Final = logging.getLogger(__name__)
#: The longest the row may read before it is given up for this run.
ROW_SECONDS: Final = 120
#: Documents read at once for the tax figure.
_BATCH: Final = 1000
_SNAPSHOT: Final = ("REPEATABLE READ", "SERIALIZABLE")
_TAX_ROLES: Final = (OUTPUT_TAX_UNSETTLED, OUTPUT_TAX_SETTLED)
_TAX_KEYS: Final = (TAX_CODE_ID, TREATMENT_CODE, UNKEYED_REASON)
#: Money a customer has with the company: a figure beside what is owed.
_ON_ACCOUNT: Final = ("customer_credit", "prepaid_funding")
#: Every word a row may say. The checksum covers what it says, so all of them are
#: published: a word that is not here is refused when the row is made.
_WORDS: Final = frozenset(
    {
        "number",
        "owner",
        "vat_from",  # only where the application has Tax
        "day",
        "high",
        "totals",
        "moved",
        "owed",
        "tax",
        "without_order",
        "documents",
        "held",
        "unmoved",
        "piece",
        "receivable_role",
        "tax_roles",
    }
)
_FIELDS: Final = _WORDS | {"checksum"}


def _text(value: Decimal) -> str:
    return format(value.normalize(), "f")


def in_one_snapshot(db: Session) -> bool:
    return db.connection().get_isolation_level() in _SNAPSHOT


def _signed(order: KeptOrder) -> Iterable[tuple[str, Decimal, Decimal, list[Any]]]:
    """Its lines as a total counts them: a taking back with its sides swapped."""
    for name, debit, credit, _, keys, *_ in order.entry["lines"]:
        sides = (Decimal(debit), Decimal(credit))
        if order.part == "end":
            sides = (sides[1], sides[0])
        yield name, sides[0], sides[1], keys


def moved(orders: Sequence[KeptOrder]) -> list[list[Any]]:
    """Per owner, currency, role and keys: how many documents, debit, credit."""
    sums: dict[tuple[str, str, str, tuple[tuple[str, str], ...]], list[Any]] = {}
    for order in orders:
        for name, debit, credit, keys in _signed(order):
            said = tuple((k, v) for k, v in keys)
            at = (order.owner, order.entry["currency"], name, said)
            held = sums.setdefault(at, [set(), Decimal(0), Decimal(0)])
            held[0].add((order.order_id, order.part))
            held[1] += debit
            held[2] += credit
    return [
        [owner, currency, name, [list(k) for k in keys], len(n), _text(d), _text(c)]
        for (owner, currency, name, keys), (n, d, c) in sorted(sums.items())
    ]


def documents(orders: Sequence[KeptOrder]) -> list[list[Any]]:
    """How many documents per owner and currency."""
    found: dict[tuple[str, str], set[tuple[UUID, str]]] = {}
    for order in orders:
        at = (order.owner, order.entry["currency"])
        found.setdefault(at, set()).add((order.order_id, order.part))
    return [[*at, len(held)] for at, held in sorted(found.items())]


def pieces(totals: Sequence[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """The totals cut so that no piece carries too many lines; none is split."""
    cut: list[list[dict[str, Any]]] = [[]]
    held = 0
    for total in totals:
        size = len(total["lines"])
        if cut[-1] and held + size > PIECE_LINES:
            cut.append([])
            held = 0
        cut[-1].append(total)
        held += size
    return cut


def _tax_key(keys: Sequence[Sequence[str]]) -> tuple[str, str]:
    for name, value in keys:
        if name in _TAX_KEYS:
            return name, value
    return "", ""


def not_yet(
    orders: Sequence[KeptOrder],
) -> tuple[dict[str, Decimal], dict[tuple[str, str, str], Decimal]]:
    """What billing's kept orders not yet in a total move: what is owed (debit
    less credit) per currency, and tax (credit less debit) per currency and key."""
    owed: dict[str, Decimal] = {}
    tax: dict[tuple[str, str, str], Decimal] = {}
    tax_names = {f"role:{role}" for role in _TAX_ROLES}
    for order in orders:
        if order.owner != _OWNER:
            continue
        currency = order.entry["currency"]
        for name, debit, credit, keys in _signed(order):
            if name == f"role:{RECEIVABLE}":
                owed[currency] = owed.get(currency, Decimal(0)) + debit - credit
            elif name in tax_names:
                at = (currency, *_tax_key(keys))
                tax[at] = tax.get(at, Decimal(0)) + credit - debit
    return owed, tax


def held_since(orders: Sequence[KeptOrder]) -> list[list[str]]:
    """Per currency, the oldest day of what is held back from receivable or
    tax: billing's kept orders not yet in a total."""
    counted = {f"role:{role}" for role in (RECEIVABLE, *_TAX_ROLES)}
    oldest: dict[str, str] = {}
    for order in orders:
        if order.owner != _OWNER:
            continue
        if not any(line[0] in counted for line in order.entry["lines"]):
            continue
        ended = order.part == "end" and order.ended_on is not None
        day = order.ended_on.isoformat() if ended else order.entry["day"]
        currency = order.entry["currency"]
        oldest[currency] = min(day, oldest.get(currency, day))
    return [[currency, day] for currency, day in sorted(oldest.items())]


def _owed(db: Session, tenant_id: UUID) -> dict[str, Decimal]:
    """Billing's own position, everything it knows at this moment."""
    (position,) = [t for t in money_checks.TOTALS if t.code == "billing.customers"]
    values = {
        "tenant_id": tenant_id,
        "day": date.max,
        "zone": str(load_display(db, tenant_id).timezone),
    }
    return {row.currency: row.total for row in db.execute(text(position.sql), values)}


def _on_account(db: Session, tenant_id: UUID) -> dict[str, Decimal]:
    effect = models.PostingEffect
    return dict(
        db.execute(
            select(effect.currency, func.sum(effect.amount_delta))
            .where(effect.tenant_id == tenant_id, effect.lane.in_(_ON_ACCOUNT))
            .group_by(effect.currency)
        ).all()
    )


def invoice_tax(
    db: Session, tenant_id: UUID, deadline: float | None = None
) -> dict[tuple[str, str, str], Decimal]:
    """The tax on the issued invoices and credit notes per currency and key, as
    billing keys its postings: a tax code where Tax evidence names one, else the
    treatment. A credit note takes its tax off. Read in batches of documents, so
    that no run holds them all at once; past ``deadline`` it gives up."""
    document = models.BillingDocument
    columns = (
        document.id,
        document.currency,
        document.document_kind,
        document.obligation_id,
    )
    issued = select(*columns).where(
        document.tenant_id == tenant_id,
        document.lifecycle == "issued",
        document.document_kind.in_(("invoice", "credit_note")),
        document.authoring_mode.not_in(("imported_open_item", "opening_late_item")),
    )
    tax: dict[tuple[str, str, str], Decimal] = {}
    after: UUID | None = None
    while True:
        if deadline is not None and monotonic() > deadline:
            raise TimeoutError("control figure: the tax on invoices took too long")
        query = issued if after is None else issued.where(document.id > after)
        rows = db.execute(query.order_by(document.id).limit(_BATCH)).all()
        if not rows:
            return tax
        after = rows[-1].id
        found = {
            row.id: (
                row.currency,
                -1 if row.document_kind == "credit_note" else 1,
                row.obligation_id,
            )
            for row in rows
        }
        _batch_tax(db, tenant_id, found, tax)


def _batch_tax(
    db: Session,
    tenant_id: UUID,
    found: Mapping[UUID, tuple[str, int, UUID | None]],
    tax: dict[tuple[str, str, str], Decimal],
) -> None:
    scope = TenantScope(tenant_id)
    line, obligation = models.DocumentLine, models.RatedObligation
    snapshot = models.AppliedTaxSnapshot

    def add(currency: str, name: str, value: str, amount: Decimal) -> None:
        at = (currency, name, value)
        tax[at] = tax.get(at, Decimal(0)) + amount

    for row in db.scalars(
        select(snapshot).where(
            snapshot.tenant_id == tenant_id, snapshot.document_id.in_(found)
        )
    ):
        currency, sign, _ = found[row.document_id]
        add(currency, TREATMENT_CODE, row.treatment_code, sign * row.tax_amount)
    billed: set[tuple[UUID, UUID]] = set()
    for document_id, obligation_id in db.execute(
        select(line.document_id, line.obligation_id).where(
            line.tenant_id == tenant_id, line.document_id.in_(found)
        )
    ):
        if found[document_id][1] > 0:
            used = obligation_id or found[document_id][2]
            if used is not None:
                billed.add((document_id, used))
    wanted = {used for _, used in billed}
    if not wanted:
        return
    by_obligation: dict[UUID, list[tuple[str, Decimal]]] = {}
    for row in db.scalars(
        select(snapshot).where(
            snapshot.tenant_id == tenant_id,
            snapshot.document_id.is_(None),
            snapshot.obligation_id.in_(wanted),
        )
    ):
        by_obligation.setdefault(row.obligation_id, []).append(
            (row.treatment_code, row.tax_amount)
        )
    rows = {
        row.id: row
        for row in db.scalars(
            select(obligation).where(
                obligation.tenant_id == tenant_id, obligation.id.in_(wanted)
            )
        )
    }
    for document_id, used in billed:
        currency = found[document_id][0]
        row = rows[used]
        if row.tax_evidence is None:
            for treatment, amount in by_obligation.get(used, ()):
                add(currency, TREATMENT_CODE, treatment, amount)
            continue
        money = service._money(row.tax_amount, row.currency, row.minor_units)
        for item in service._decode_tax_evidence(
            row.tax_evidence, scope=scope, tax_amount=money
        ):
            if item.purpose != "invoice_tax":
                continue
            for part in item.determination.components:
                code = str(part.tax_code_id)
                code = vat_sent.words(db, tenant_id, (code,)).get(code, code)
                add(currency, TAX_CODE_ID, code, part.tax_amount.amount)


def _without_order(db: Session, tenant_id: UUID) -> list[list[Any]]:
    """Issued documents whose booking was never kept. They are on billing's side
    and in no total; they are named by themselves."""
    rows = db.execute(
        text(
            f"""
            SELECT d.currency, count(*) AS documents,
                   sum(CASE WHEN d.document_kind = 'credit_note'
                            THEN -d.grand_total ELSE d.grand_total END) AS amount
            FROM {models.SCHEMA}.documents d
            WHERE d.tenant_id = :tenant_id AND d.lifecycle = 'issued'
              AND d.document_kind IN ('invoice', 'credit_note')
              AND {money_checks._OWN}
              AND NOT EXISTS (
                  SELECT 1 FROM {models.SCHEMA}.posting_groups g
                  JOIN {models.SCHEMA}.posting_consequences c
                    ON c.tenant_id = g.tenant_id AND c.posting_group_id = g.id
                  WHERE g.tenant_id = d.tenant_id AND {money_checks._ITS_GROUP})
            GROUP BY d.currency
            ORDER BY d.currency
            """  # noqa: S608 - own schema and literals; values are bound
        ),
        {"tenant_id": tenant_id},
    )
    return [[row.currency, row.documents, _text(row.amount)] for row in rows]


def _totals_since(
    db: Session, tenant_id: UUID, high: Mapping[str, int]
) -> list[dict[str, Any]]:
    total = models.DailyTotalMade
    query = select(total.content).where(total.tenant_id == tenant_id)
    for currency, number in high.items():
        query = query.where(or_(total.currency != currency, total.number > number))
    keys = ("number", "owner", "day", "currency", "rate", "lines", "document")
    return [
        {k: content[k] for k in keys if k in content}
        for content in db.scalars(query.order_by(total.currency, total.number))
    ]


def highest_totals(db: Session, tenant_id: UUID) -> dict[str, int]:
    """The last total's number per currency."""
    total = models.DailyTotalMade
    return dict(
        db.execute(
            select(total.currency, func.max(total.number))
            .where(total.tenant_id == tenant_id)
            .group_by(total.currency)
        ).all()
    )


def make_control_figure_apart(
    db: Session,
    tenant_id: UUID,
    now: datetime,
    before: Sequence[KeptOrder],
    made_after: Mapping[str, int],
) -> tuple[int, bool]:
    """The row in its own savepoint, each statement and the whole read limited.
    Returns (pieces made, whether it failed); a failure leaves the save as it
    was, so the day's totals are not lost with the row."""
    if not in_one_snapshot(db):
        return 0, False
    try:
        with db.begin_nested():
            held = db.scalar(select(func.current_setting("statement_timeout")))
            if held == "0":  # one already set is the tighter rule: keep it
                _set_timeout(db, f"{ROW_SECONDS}s")
            made = make_control_figure(
                db,
                tenant_id,
                now,
                before,
                made_after,
                deadline=monotonic() + ROW_SECONDS,
            )
            if held == "0":
                _set_timeout(db, held)
    except Exception as error:
        # the kind only: a database message can carry values
        _LOG.error("control figure not made: %s", type(error).__name__)
        return 0, True
    return made, False


def _set_timeout(db: Session, value: str) -> None:
    db.execute(select(func.set_config("statement_timeout", value, True)))


def make_control_figure(
    db: Session,
    tenant_id: UUID,
    now: datetime,
    before: Sequence[KeptOrder],
    made_after: Mapping[str, int] | None = None,
    *,
    deadline: float | None = None,
) -> int:
    """In the save that made the totals. ``before`` is what was kept and unsent
    when that save began, ``made_after`` the highest totals then: an older total
    that no row has named yet is marked as outside this row's movement. A row is
    made for totals not yet in one, and one for every day, also an empty one.
    Returns how many rows were made, one for each piece; none outside a
    snapshot. The caller commits."""
    if not in_one_snapshot(db):
        return 0
    row = models.ControlFigureMade
    last = db.scalar(
        select(row)
        .where(row.tenant_id == tenant_id)
        .order_by(row.number.desc())
        .limit(1)
    )
    day = company_day(db, tenant_id, now) - timedelta(days=1)
    high: dict[str, int] = {} if last is None else dict(last.content["high"])
    totals = _totals_since(db, tenant_id, high)
    if last is not None and not totals and last.day >= day:
        return 0
    for total in totals:
        high[total["currency"]] = max(high.get(total["currency"], 0), total["number"])
    left = kept_not_sent(db, tenant_id)
    still = {(o.owner, o.order_id, o.part) for o in left}
    sent = [o for o in before if (o.owner, o.order_id, o.part) not in still]
    owed, on_account = _owed(db, tenant_id), _on_account(db, tenant_id)
    tax = invoice_tax(db, tenant_id, deadline)
    owed_not_yet, tax_not_yet = not_yet(left)
    zero = Decimal(0)
    number = 1 if last is None else last.number + 1
    figures: dict[str, Any] = {
        "moved": moved(sent),
        "owed": [
            [
                currency,
                _text(owed.get(currency, zero)),
                _text(owed_not_yet.get(currency, zero)),
                _text(on_account.get(currency, zero)),
            ]
            for currency in sorted({*owed, *owed_not_yet, *on_account, *high})
        ],
        "tax": [
            [*at, _text(tax.get(at, zero)), _text(tax_not_yet.get(at, zero))]
            for at in sorted({*tax, *tax_not_yet})
        ],
        "without_order": _without_order(db, tenant_id),
        "documents": documents(sent),
        "held": held_since(left),
        "unmoved": [
            [t["currency"], t["number"]]
            for t in totals
            if t["number"] <= (made_after or {}).get(t["currency"], 0)
        ],
    }
    cut = pieces(totals)
    for index, held in enumerate(cut, start=1):
        content: dict[str, Any] = {
            "number": number,
            "owner": _OWNER,
            **_vat_from(db, tenant_id),
            "day": day.isoformat(),
            "high": high,
            "totals": held,
            "piece": [index, len(cut)],
            "receivable_role": RECEIVABLE,
            "tax_roles": list(_TAX_ROLES),
            # said once, in the first piece
            **(figures if index == 1 else {name: [] for name in figures}),
        }
        if unknown := set(content) - _WORDS:
            raise ValueError(f"control figure: not published: {sorted(unknown)}")
        # The unique rule on the number refuses a second run at the same time.
        db.add(
            row(
                tenant_id=tenant_id,
                number=number,
                day=day,
                content=content,
                checksum=fingerprint_of(content),
                made_at=now,
            )
        )
        number += 1
    db.flush()
    return len(cut)


def _vat_from(db: Session, tenant_id: UUID) -> dict[str, str]:
    """The day this application hands VAT over, for the receiver to compare
    with its own; tax's setting, read by name."""
    domain = SettingDomain("tax")
    try:
        get_spec(domain, "returns_filed_from")
    except KeyError:
        return {}
    said = resolve_value(db, domain, "returns_filed_from", tenant_id=tenant_id)
    return {"vat_from": str(said or "")}


def _said(row: Any) -> Mapping[str, Any]:
    return {**row.content, "checksum": row.checksum}


DECLARATION: Final = ResourceDeclaration(
    name=RESOURCE,
    model=models.ControlFigureMade,
    scopes=ResourceScopes(read=READ_SCOPE),
    serialize=_said,
    stamped_by_trigger=True,
    deleted_at_column=None,  # a row is never removed
    sealed=_WORDS,
)
router = publish_router(DECLARATION, fields=_FIELDS)

__all__ = [
    "DECLARATION",
    "PIECE_LINES",
    "RESOURCE",
    "documents",
    "held_since",
    "highest_totals",
    "in_one_snapshot",
    "invoice_tax",
    "make_control_figure",
    "make_control_figure_apart",
    "moved",
    "not_yet",
    "pieces",
    "router",
]
