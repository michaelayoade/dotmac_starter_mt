"""Is the money whole: the twelve checks, at the end of every scenario.

`assert_money_whole` runs the same queries as the exceptions page
(`dotmac_kernel.money_checks`) and only reads. A number nobody answers in this
app says "not here" and is never counted as passed. Three of the twelve are
about what a run does, not about what is stored, and are asked by their own
helpers: `money_rows` (5, the same key twice; 11, another company's rows) and
`assert_nothing_left` (10, a fault at every step). Work over several
transactions (a job) is cut with `broken_between`.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Final, TypeVar
from uuid import UUID

from sqlalchemy import Engine, event, text
from sqlalchemy.orm import Session

from dotmac_kernel import list_action
from dotmac_kernel.contributions import installed_manifests
from dotmac_kernel.money_checks import MoneyRow, NotHere, money_checks
from dotmac_kernel.testing.commands import planted

On = TypeVar("On")

#: The one list. 5, 10 and 11 have helpers of their own.
TWELVE: Final = {
    1: "each entry's two sides are equal",
    2: "each posted document has one entry or one kept order",
    3: "a payment is spread, given back or left over, never below zero",
    4: "an invoice is never paid beyond its total",
    5: "the same key twice adds no money row",
    6: "a reversal is the exact opposite, once",
    7: "no prepaid invoice is open",
    8: "stock is the sum of its movements",
    9: "customers, suppliers, VAT and withheld tax equal their ledger accounts",
    10: "a fault at any step leaves no row",
    11: "no row of another company is touched",
    12: "every document is in exactly one daily total",
}
ASKED_BY_HELPER: Final = frozenset({5, 10, 11})
#: Compared although no manifest says money for them: the entries an
#: application without accounting keeps, and what becomes a charge: network
#: usage, and a device not given back.
ALSO_TABLES: Final = ("booking_orders", "booking_orders_sent")
ALSO_MODULES: Final = ("usage", "pon_access")


@dataclass(frozen=True, slots=True)
class Result:
    number: int
    #: "passed", "failed", "not here" or "asked by helper".
    state: str
    wrong: tuple[tuple[str, MoneyRow], ...] = ()


def check_money(db: Session, company: UUID) -> tuple[Result, ...]:
    out = []
    for number in TWELVE:
        if number in ASKED_BY_HELPER:
            out.append(Result(number, "asked by helper"))
            continue
        wrong: tuple[tuple[str, MoneyRow], ...] = ()
        looked = 0
        for check in money_checks():
            if check.number != number or check.informs:
                continue
            try:
                found = check.find(db, company)
            except NotHere:
                continue
            looked += 1
            wrong += tuple((check.code, row) for row in found)
        state = "failed" if wrong else "passed" if looked else "not here"
        out.append(Result(number, state, wrong))
    return tuple(out)


def _asked_by_code(
    db: Session, company: UUID, codes: Collection[str]
) -> tuple[list[str], list[str]]:
    """What the named checks found, and those that did not look: not
    registered, or nothing to look at."""
    registered = {check.code: check for check in money_checks()}
    wrong: list[str] = []
    missing: list[str] = []
    for code in sorted(codes):
        try:
            if code not in registered:
                raise NotHere
            found = registered[code].find(db, company)
        except NotHere:
            missing.append(code)
            continue
        wrong += [f"{code}: {row.record} {row.amount}" for row in found]
    return wrong, missing


def assert_money_whole(
    db: Session, company: UUID, *, expected: Collection[int | str] = ()
) -> tuple[Result, ...]:
    """No check finds anything wrong. ``expected`` names what this app must
    answer: a number of the twelve "not here" fails, and so does a check named
    by its code that is not registered or did not look (the only way to ask one
    that has none of the twelve numbers). Returns every result by number, so a
    scenario can show what was not looked at."""
    results = check_money(db, company)
    codes = {one for one in expected if isinstance(one, str)}
    found_wrong, not_looked = _asked_by_code(db, company, codes)
    wrong = [
        f"{r.number} {code}: {row.record} {row.amount}"
        for r in results
        for code, row in r.wrong
    ]
    wrong += found_wrong
    assert not wrong, "the money is not whole:\n" + "\n".join(wrong)
    missing = [r.number for r in results if r.number in expected]
    missing = [
        n
        for n in missing
        if next(r for r in results if r.number == n).state != "passed"
    ]
    missing_all = [*missing, *not_looked]
    assert not missing_all, f"checks not answered here: {missing_all}"
    return results


def money_schemas() -> tuple[str, ...]:
    """The schema of every running module whose manifest says it holds money
    (`keeps_money` or `money_tables`), and of `ALSO_MODULES`: asked of the
    modules the application was composed of, so that a new one that says so is
    compared without being listed anywhere."""
    return tuple(
        sorted(
            {
                one.db_schema
                for one in installed_manifests()
                if getattr(one, "db_schema", None)
                and (one.keeps_money or one.money_tables or one.code in ALSO_MODULES)
            }
        )
    )


def _each_is_there(found: Collection[str]) -> None:
    expected = money_schemas()
    assert expected, "no module that holds money is running"
    gone = sorted(set(expected) - set(found))
    assert not gone, f"money modules with no table of a company here: {gone}"


def _is_money(schema: str, table: str) -> bool:
    return schema in money_schemas() or (schema == "public" and table in ALSO_TABLES)


def _company_tables(db: Session) -> list[tuple[str, str, bool, bool]]:
    """Each table that is compared, as (schema, table, has ``tenant_id``, read
    whole): every table with a ``tenant_id`` this login may read, and every
    table of a money module, without one too. A money table it may not read at
    all fails by name. Not a money module's declared platform tables: they have
    no company, and the company's login is refused them."""
    platform = {
        f"{one.db_schema}.{table}"
        for one in installed_manifests()
        if getattr(one, "db_schema", None)
        for table in getattr(one, "platform_tables", ())
    }
    found = db.execute(
        text(
            "SELECT n.nspname, c.relname, a.attnum IS NOT NULL, "
            "has_table_privilege(c.oid, 'SELECT'), "
            "has_schema_privilege(n.oid, 'USAGE') "
            "AND (has_table_privilege(c.oid, 'SELECT') OR coalesce("
            "has_column_privilege(c.oid, a.attnum, 'SELECT'), false)) "
            "FROM pg_catalog.pg_class c "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "LEFT JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid "
            "AND a.attname = 'tenant_id' AND NOT a.attisdropped "
            "WHERE c.relkind IN ('r', 'p') "
            "AND (a.attnum IS NOT NULL OR n.nspname = ANY(:money))"
        ),
        {"money": list(money_schemas())},
    ).all()
    tables = []
    unread = []
    for schema, table, tenanted, whole, readable in found:
        name = f"{schema}.{table}"
        if not tenanted and name in platform:
            continue
        if readable:
            tables.append((schema, table, tenanted, whole))
        elif _is_money(schema, table):
            unread.append(name)
    assert not unread, f"money tables this login can't read: {sorted(unread)}"
    _each_is_there({schema for schema, *_ in tables})
    gone = sorted(set(ALSO_TABLES) - {table for _, table, *_ in tables})
    assert not gone, f"tables of kept entries not here: {gone}"
    return tables


def _columns_are_there(
    db: Session,
    tables: list[tuple[str, str, bool, bool]],
    without: Mapping[str, Collection[str]],
) -> None:
    """What is left out of a row is there: a wrong name leaves nothing out."""
    compared = {f"{schema}.{table}" for schema, table, *_ in tables}
    for name, columns in without.items():
        assert name in compared, f"no such table is compared: {name}"
        found = db.scalars(
            text(
                "SELECT attname FROM pg_catalog.pg_attribute WHERE "
                "attrelid = to_regclass(:name) AND attnum > 0 AND NOT attisdropped"
            ),
            {"name": name},
        ).all()
        gone = sorted(set(columns) - set(found))
        assert not gone, f"{name} has no column {gone}"


def _fingerprints(
    db: Session,
    company: UUID,
    tables: list[tuple[str, str, bool, bool]],
    without: Mapping[str, Collection[str]] | None = None,
) -> dict[str, str]:
    without = without or {}
    _columns_are_there(db, tables, without)
    reads = []
    for schema, table, tenanted, whole in tables:
        seen = "''"
        if whole or _is_money(schema, table):
            row = "t"
            left_out = without.get(f"{schema}.{table}")
            if left_out:
                names = ",".join(sorted(left_out))
                row = f"(to_jsonb(t) - '{{{names}}}'::text[])"
            seen = (
                f"coalesce(md5(string_agg({row}::text, '' ORDER BY {row}::text)), '')"
            )
        mine = " WHERE tenant_id = :company" if tenanted else ""
        reads.append(
            f"SELECT '{schema}.{table}', count(*) || ':' || {seen} "  # noqa: S608 - names from the catalog
            f'FROM "{schema}"."{table}" t{mine}'
        )
    found: dict[str, str] = {}
    for start in range(0, len(reads), 100):
        query = text(" UNION ALL ".join(reads[start : start + 100]))
        found |= dict(db.execute(query, {"company": company}).all())
    return found


def money_rows(
    db: Session,
    company: UUID,
    *,
    without: Mapping[str, Collection[str]] | None = None,
) -> dict[str, str]:
    """A fingerprint of every money table's rows of one company. Equal before
    and after a repeated key (5), or for another company (11). ``without``:
    columns left out of the named tables (``schema.table``)."""
    tables = [one for one in _company_tables(db) if _is_money(one[0], one[1])]
    return _fingerprints(db, company, tables, without)


def company_rows(db: Session, company: UUID) -> dict[str, str]:
    """A fingerprint of every table's rows of one company, money or not: the
    audit, the outbox and the key of a press are written with the money
    (`_company_tables` says which). A table this login may read only in part is
    counted; a money table is read whole or the read fails."""
    return _fingerprints(db, company, _company_tables(db))


class _Stopped(Exception):
    pass


def _from_stop(error: BaseException) -> bool:
    """Whether the stop is in the chain of causes: a command may raise it again
    in words of its own."""
    seen: set[int] = set()
    waiting: list[BaseException | None] = [error]
    while waiting:
        one = waiting.pop()
        if isinstance(one, _Stopped):
            return True
        if one is not None and id(one) not in seen:
            seen.add(id(one))
            waiting += [one.__cause__, one.__context__]
    return False


_WRITES: Final = re.compile(
    r"\s*(?:insert|update|delete)\b"
    r"|\s*with\b.*?(?:\binsert\s+into\b|\bdelete\s+from\b|(?<!for )\bupdate\b)",
    re.IGNORECASE | re.DOTALL,
)


@contextmanager
def _stopping_after(
    number: int, written: list[str], stop: type[BaseException] = _Stopped
) -> Iterator[None]:
    """For the block, keeps each write the database is sent and stops after the
    ``number``th. A page action hands the stop on as it is."""

    def saw(*sent: Any) -> None:
        statement = sent[2]
        if _WRITES.match(statement):
            written.append(" ".join(statement.split())[:80])
            if len(written) == number:
                raise stop(written[-1])

    failed = list_action._failed

    def handed_on(error: Exception) -> Any:
        return error if isinstance(error, _Stopped) else failed(error)

    event.listen(Engine, "after_cursor_execute", saw)
    try:
        with planted(list_action, "_failed", handed_on):
            yield
    finally:
        event.remove(Engine, "after_cursor_execute", saw)


def assert_nothing_left(
    press: Callable[[On], Any],
    opened: Callable[[], AbstractContextManager[On]],
    rows: Callable[[On], Mapping[str, str]],
    *,
    refused: tuple[type[Exception], ...] = (),
    outside: Callable[[], AbstractContextManager[On]] | None = None,
) -> Any:
    """``press`` broken off after every write it sends, in turn, and once more
    when it is done and not yet kept: each time every row is as before (10).
    Then it is pressed, and pressed again: one posting. Gives what the press
    that was kept answered.

    ``opened()`` is one transaction, or a savepoint: kept when the block ends
    well and undone when it raises. ``rows`` reads what `company_rows` reads.
    ``outside()`` is a session apart from it: what it sees must be as before
    too, so nothing was kept past the broken transaction.
    Not seen: outside the money schemas, a table without ``tenant_id`` or one
    this login can't read; a money module's platform tables; what runs at or
    after the outermost commit (approvals' ``rounds.settle``); what is outside
    the database (mail, a provider); a row of another company, since both readings
    ask one company only. A write inside ``SELECT
    mod_x.function(...)`` gets no stop of its own; it is undone with the rest.

    A press the product refuses is raised as it is, after what it wrote before
    refusing was found undone. ``refused``: how the second press may answer
    instead of the first one's answer again.

    A press that catches the fault itself and goes on (an optional part in its
    own savepoint) is undone too, and must have had as many rows in every money
    table as the whole press; no table is left out of that."""

    views = [opened] if outside is None else [opened, outside]

    def now(view: Callable[[], AbstractContextManager[On]] = opened) -> Any:
        with view() as on:
            return rows(on)

    def money(found: Mapping[str, str]) -> dict[str, str]:
        return {k: v for k, v in found.items() if _is_money(*k.split(".", 1))}

    def counted(found: Mapping[str, str]) -> dict[str, str]:
        return {k: v.split(":", 1)[0] for k, v in money(found).items()}

    before = [now(view) for view in views]
    whole: dict[str, str] = {}
    went_on: list[tuple[str, dict[str, str]]] = []
    number = 1
    while True:
        written: list[str] = []
        done = False
        try:
            with _stopping_after(number, written), opened() as on:
                press(on)
                rows_now = counted(rows(on))
                if len(written) < number:  # past the last write: not yet kept
                    done, whole = True, rows_now
                else:  # the product caught the fault and went on
                    went_on.append((written[number - 1], rows_now))
                raise _Stopped("not kept")
        except _Stopped:
            pass
        except Exception as error:
            if not _from_stop(error):
                if len(written) < number:
                    assert [
                        now(view) for view in views
                    ] == before, "a refused press left rows"
                    raise
                raise AssertionError(
                    f"the fault after {written[number - 1]!r} came out as "
                    f"{type(error).__name__}"
                ) from error
        where = "the whole press, not kept" if done else written[number - 1]
        left = sorted(
            {
                k
                for view, was in zip(views, before, strict=True)
                for after in [now(view)]
                for k in was.keys() | after.keys()
                if was.get(k) != after.get(k)
            }
        )
        assert not left, f"a fault after {where!r} left rows in {left}"
        if done:
            break
        number += 1
    assert number > 1, "the press writes nothing: nothing was proven"
    for write, held in went_on:
        other = sorted(
            k for k in whole.keys() | held.keys() if whole.get(k) != held.get(k)
        )
        assert not other, f"the press went on after {write!r}, half saved in {other}"
    with opened() as on:
        answer = press(on)
    posted = money(now())
    assert posted != money(before[0]), "pressed after the faults, and no money row"
    try:
        with opened() as on:
            press(on)
    except refused:
        pass
    assert money(now()) == posted, "pressed again: money rows changed"
    return answer


class Cut(BaseException):
    """The process ends here: no ``except Exception`` of a job catches it."""


def broken_between(
    run: Callable[[Any], object],
    sessions: Any,
    *,
    after: int = 0,
    write: tuple[int, int] | None = None,
    kept: Callable[[int], None] | None = None,
) -> bool:
    """``run(sessions)`` for work over several transactions, cut as said: once
    transaction ``after`` is kept, or, with ``write=(k, j)``, after write ``j``
    of transaction ``k``, which is then not kept. Transactions are those of
    ``sessions.transaction()``, counted from 1 as they are opened; ``kept(k)``
    is told of each that is kept. Says whether it was cut."""
    opened = 0

    @contextmanager
    def transaction() -> Iterator[Any]:
        nonlocal opened
        opened += 1
        number = opened
        cutting: AbstractContextManager[None] = nullcontext()
        if write is not None and write[0] == number:
            cutting = _stopping_after(write[1], [], Cut)
        with cutting, sessions.transaction() as db:
            yield db
        if kept is not None:
            kept(number)
        if number == after:
            raise Cut(f"after transaction {number}")

    try:
        run(SimpleNamespace(transaction=transaction))
    except Cut:
        return True
    return False


__all__ = [
    "ALSO_MODULES",
    "ALSO_TABLES",
    "ASKED_BY_HELPER",
    "TWELVE",
    "Cut",
    "Result",
    "assert_money_whole",
    "assert_nothing_left",
    "broken_between",
    "check_money",
    "company_rows",
    "money_rows",
    "money_schemas",
]
