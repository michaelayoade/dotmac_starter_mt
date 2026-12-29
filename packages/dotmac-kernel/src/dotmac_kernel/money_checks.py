"""The money checks: one query each, written by the module that owns the records.

The exceptions page, the alarm and the tests read the same `MoneyCheck`; there
is no second query. A module declares its checks in its ``money_checks`` module
and registers them when its manifest is loaded. A check only reads, and returns
what is wrong: no rows is the answer wanted.

A module can't read the accounts, so what it owes them it says as a
`MoneyTotal`: its own total on a day, and the control account it should equal.
Accounting compares each with the balance and reports the difference.

The numbers are those of the relationship design's one list, so that a check
whose module is not there is seen to be missing and never counted as passed.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import kind_named


@dataclass(frozen=True, slots=True)
class MoneyRow:
    record: str
    since: datetime | None
    amount: Decimal | None


@dataclass(frozen=True, slots=True)
class MoneyCheck:
    code: str
    #: Which of the twelve it answers, and the module whose records it reads.
    number: int
    module: str
    #: The right of the person who can solve it, and what solves it.
    right: str
    solve: str
    #: Returns ``record, since, amount`` of what is wrong; ``:tenant_id``, and
    #: ``:today`` for the company's day.
    sql: str = ""
    #: Instead of ``sql``, for what one question to the database can't say.
    #: Raises `NotHere` when there is nothing it could look at.
    rows: Callable[[Session, UUID], tuple[MoneyRow, ...]] | None = None
    #: ``module.kind`` of the record a row names, so that a page can link to
    #: it. Empty: the row names no record of a kind, and there is no link.
    kind: str = ""
    #: Its rows are to be read, never to be taken as a fault.
    informs: bool = False
    #: With ``rows``: the tables the function reads, by full name, since it has
    #: no text to read them from. The register refuses one that names none.
    tables: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if bool(self.sql) == (self.rows is not None):
            raise ValueError(f"{self.code}: a question or a function, one of them")

    def find(self, db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
        if self.rows is not None:
            return self.rows(db, tenant_id)
        values: dict[str, object] = {"tenant_id": tenant_id}
        if ":today" in self.sql:
            values["today"] = company_day(db, tenant_id, datetime.now(UTC))
        rows = db.execute(text(self.sql), values)
        return tuple(MoneyRow(str(r.record), r.since, r.amount) for r in rows)


class MoneyCheckError(ValueError):
    """A check that could not be shown to anyone as it is declared."""


class NotHere(Exception):
    """A check with nothing to look at: never counted as passed."""


@dataclass(frozen=True, slots=True)
class MoneyTotal:
    """What a module's records add up to, and the control account that should
    hold the same."""

    code: str
    #: 8 (stock value) or 9 (customers, suppliers, tax).
    number: int
    module: str
    #: Returns ``currency, account, total`` for ``:tenant_id`` up to and
    #: including ``:day``. ``account`` is an account's id or code, or NULL for
    #: the accounts the company's posting rules give ``role``.
    sql: str
    #: Whose posting rules name ``role``, and the role.
    owner: str = ""
    role: str = ""
    #: The account's normal side is credit (what is owed by the company).
    credit: bool = False
    #: Further roles of ``owner`` that make up the same total.
    also: tuple[str, ...] = ()
    #: Compared only with what ``owner`` booked itself: others move the account
    #: too (a remittance, a return).
    own: bool = False
    #: A tax account: the rest of its balance is listed.
    tax: bool = False


_CHECKS: dict[str, MoneyCheck] = {}
_TOTALS: dict[str, MoneyTotal] = {}


def register_money_totals(*totals: MoneyTotal) -> None:
    for total in totals:
        held = _TOTALS.get(total.code)
        if held is not None and held != total:
            raise ValueError(f"two money totals are named {total.code!r}")
        _TOTALS[total.code] = total


def money_totals() -> tuple[MoneyTotal, ...]:
    return tuple(_TOTALS[code] for code in sorted(_TOTALS))


def register_money_checks(*checks: MoneyCheck) -> None:
    for check in checks:
        held = _CHECKS.get(check.code)
        if held is not None and held != check:
            raise ValueError(f"two money checks are named {check.code!r}")
        _CHECKS[check.code] = check


def refuse_unknown(
    modules: Collection[str], known_right: Callable[[str], bool]
) -> None:
    """At start: every check of an installed module names a right that module or
    another declares, and a kind, if it says one, that exists under it."""
    for check in money_checks():
        if check.module not in modules:
            continue
        if not known_right(check.right):
            raise MoneyCheckError(f"{check.code}: no right {check.right!r}")
        if not check.kind:
            continue
        module, _, code = check.kind.partition(".")
        found = kind_named(code)
        if found is None or found[0].read.partition(".")[0] != module:
            raise MoneyCheckError(f"{check.code}: no kind {check.kind!r}")


def money_checks() -> tuple[MoneyCheck, ...]:
    """Every check of the modules this process has loaded."""
    return tuple(_CHECKS[code] for code in sorted(_CHECKS))


__all__ = [
    "MoneyCheck",
    "MoneyCheckError",
    "MoneyRow",
    "MoneyTotal",
    "NotHere",
    "money_checks",
    "money_totals",
    "refuse_unknown",
    "register_money_checks",
    "register_money_totals",
]
