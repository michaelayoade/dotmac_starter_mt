"""Ask a database, before an upgrade, whether any new revision would refuse it.

An application lists one :class:`Question` per thing a revision refuses on: a
query that returns the records at fault. :func:`check` asks every question whose
revision the database has not applied and returns every finding at once. It
changes nothing: each question runs on a connection of its own, in a read-only
transaction, as one prepared statement (the server refuses a second statement in
it, so a question cannot end that transaction), with a time limit.

A question about a table that may not exist yet says so with ``only_if``, a
query answering one boolean; anything but a plain false asks the question.

A question that cannot be answered (a missing table, the time limit, no
connection) is a finding, never "fine". A query selects numbers and ids, never
a setting's value or a credential.

What a caller prints is :func:`report` and :func:`describe_error`: rules,
revisions, questions, counts, error types and constraint names, and no record.
The records and an error's full text go to :func:`write_private`.

:func:`claim_upgrade` is what an upgrade asks on its own transaction before its
first step.

Needs the psycopg (3) driver. Knows no application and no table.
"""

from __future__ import annotations

import ast
import os
import re
import tempfile
import traceback
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

__all__ = [
    "Finding",
    "Question",
    "applied_revisions",
    "autocommit_revisions",
    "check",
    "claim_upgrade",
    "coverage_gaps",
    "describe_error",
    "failure",
    "full_error",
    "listing",
    "lock_room",
    "refusal_marks",
    "other_logins",
    "recorded_revisions",
    "refusal",
    "report",
    "write_private",
]

#: Records listed per question; more are said to exist, not listed.
_LISTED = 100

_SQL = re.compile(
    r"SET\s+NOT\s+NULL|ADD\s+CONSTRAINT|ADD\s+(UNIQUE|CHECK|FOREIGN|PRIMARY|EXCLUDE)\b"
    r"|CREATE\s+UNIQUE\s+INDEX|RAISE\s+EXCEPTION"
    r"|ALTER\s+COLUMN\s+\S+\s+(SET\s+DATA\s+)?TYPE|VALIDATE\s+CONSTRAINT",
    re.IGNORECASE,
)
_CONSTRAINT_CALLS = frozenset(
    {
        "create_check_constraint",
        "create_exclude_constraint",
        "create_foreign_key",
        "create_primary_key",
        "create_unique_constraint",
    }
)


@dataclass(frozen=True)
class Question:
    """``query`` returns one row per record that ``revision`` would refuse."""

    rule: str
    revision: str
    question: str
    query: str
    seconds: float = 30.0
    only_if: str = ""


@dataclass(frozen=True)
class Finding:
    rule: str
    revision: str
    question: str
    found: str
    #: ``found`` says why the question could not be answered; it is no record.
    unanswered: bool = False


class _Unanswered(str):
    """Why a question could not be answered, apart from a record it returned."""


def applied_revisions(scripts: Any, recorded: Iterable[str]) -> frozenset[str]:
    """Every revision the recorded rows reach in an Alembic ``ScriptDirectory``.

    A head another revision depends on is applied without a row of its own. A
    recorded revision the graph does not hold raises.
    """
    rows = tuple(recorded)
    if not rows:
        return frozenset()
    return frozenset(
        script.revision for script in scripts.iterate_revisions(rows, "base")
    )


def _found(row: Sequence[Any]) -> str:
    return " ".join("-" if value is None else str(value) for value in row).replace(
        "\n", " "
    )


def _ask(url: str, question: Question) -> list[str]:
    """The records one question returns, or why it could not be answered."""
    limit = int(question.seconds * 1000)
    if limit <= 0:
        return [_Unanswered("could not be asked: no time limit")]
    engine = create_engine(url, poolclass=NullPool, hide_parameters=True)
    try:
        if engine.dialect.driver != "psycopg":
            return [_Unanswered("could not be asked: the psycopg driver is needed")]
        raw = engine.raw_connection()
        try:
            connection: Any = raw.driver_connection
            connection.rollback()
            connection.read_only = True
            with connection.cursor() as cursor:
                cursor.execute(f"SET LOCAL statement_timeout = {limit}")
                cursor.execute(f"SET LOCAL lock_timeout = {limit}")
                # A login that row security filters would see no record at
                # fault and call it fine: fail the question instead.
                cursor.execute("SET LOCAL row_security = off")
                if question.only_if:
                    cursor.execute(question.only_if, prepare=True)
                    if cursor.fetchall() == [(False,)]:
                        return []
                cursor.execute(question.query, prepare=True)
                if cursor.description is None:
                    return [
                        _Unanswered("could not be answered: the query returns no rows")
                    ]
                rows = cursor.fetchmany(_LISTED + 1)
            connection.rollback()
        finally:
            raw.close()
    except Exception as error:  # every failure is a finding
        cause = getattr(error, "orig", error)
        state = getattr(cause, "sqlstate", None)
        said = f"{type(cause).__name__}" + (f" {state}" if state else "")
        return [_Unanswered(f"could not be answered: {said}")]
    finally:
        engine.dispose()
    found = [_found(row) for row in rows[:_LISTED]]
    if len(rows) > _LISTED:
        found.append(f"and more than {_LISTED} in all")
    return found


def check(
    url: str, questions: Sequence[Question], *, applied: Iterable[str] = ()
) -> tuple[Finding, ...]:
    """Every finding of every question whose revision is not in ``applied``."""
    rules = [question.rule for question in questions]
    if len(rules) != len(set(rules)):
        raise ValueError("two questions carry the same rule name")
    done = frozenset(applied)
    return tuple(
        Finding(
            q.rule, q.revision, q.question, str(found), isinstance(found, _Unanswered)
        )
        for q in questions
        if q.revision not in done
        for found in _ask(url, q)
    )


def report(findings: Sequence[Finding]) -> str:
    """One line per question with a finding, safe to print: no record."""
    grouped: dict[str, list[Finding]] = {}
    for finding in findings:
        grouped.setdefault(finding.rule, []).append(finding)
    lines: list[str] = []
    for rule, found in grouped.items():
        records = sum(not f.unanswered for f in found)
        if records > _LISTED:
            said = f"more than {_LISTED} records"
        elif records:
            said = f"{records} record{'s' if records > 1 else ''}"
        else:
            said = "; ".join(f.found for f in found)
        lines.append(f"{rule} {found[0].revision}: {found[0].question} ({said})")
    return "\n".join(lines)


def listing(findings: Sequence[Finding]) -> str:
    """Every record at fault. It names customers' records: never print it."""
    lines: list[str] = []
    last = None
    for finding in findings:
        if finding.rule != last:
            lines.append(f"{finding.rule} {finding.revision}: {finding.question}")
            last = finding.rule
        lines.append(f"  {finding.found}")
    return "\n".join(lines)


#: Where :func:`write_private` writes when it is given no folder.
REPORT_DIR_ENV = "MIGRATION_REPORT_DIR"


def write_private(content: str, folder: str = "", name: str = "upgrade") -> str:
    """Write ``content`` to a new file only its owner reads; return its path.

    ``folder`` must outlive the container the upgrade runs in; empty uses
    ``MIGRATION_REPORT_DIR``, then the temporary folder.
    """
    handle, path = tempfile.mkstemp(
        prefix=f"{name}-",
        suffix=".txt",
        dir=folder or os.environ.get(REPORT_DIR_ENV) or None,
    )
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        out.write(content + "\n")
    return path


def _kept(content: str, name: str) -> str:
    try:
        return f"is in {write_private(content, name=name)} on the server"
    except OSError as error:
        return f"could not be written ({type(error).__name__})"


def refusal(findings: Sequence[Finding]) -> str:
    """What an upgrade prints for its findings; the records go to a file."""
    return (
        "migrate: REFUSED, nothing was changed. Correct every finding and run "
        f"again.\n{report(findings)}\nThe list of records "
        f"{_kept(listing(findings), 'upgrade-findings')}."
    )


def failure(error: BaseException) -> str:
    """What an upgrade prints when it fails; the full error goes to a file."""
    return (
        f"migrate: FAILED: {describe_error(error)}\nThe full error "
        f"{_kept(full_error(error), 'upgrade-error')}."
    )


def describe_error(error: BaseException) -> str:
    """An error's type, code, revision and constraint name, and nothing it said.

    The database quotes rows and keys in its messages.
    """
    cause = getattr(error, "orig", None) or error
    said = [type(cause).__name__]
    if state := getattr(cause, "sqlstate", None):
        said.append(f"code {state}")
        if state == "55P03":
            said.append("(lock timeout)")
    frame = error.__traceback__
    revision = None
    while frame is not None:
        names = frame.tb_frame.f_globals
        if "down_revision" in names and isinstance(names.get("revision"), str):
            revision = names["revision"]
        frame = frame.tb_next
    if revision:
        said.append(f"in revision {revision}")
    diag = getattr(cause, "diag", None)
    if constraint := getattr(diag, "constraint_name", None):
        said.append(f"constraint {constraint}")
    return " ".join(said)


def full_error(error: BaseException) -> str:
    """The whole error. It may quote rows: never print it."""
    return "".join(traceback.format_exception(error))


def other_logins(connection: Any) -> list[str]:
    """The logins holding another session on this database, by name.

    Asked of every session: a role that is not a superuser sees little else of
    another login's session, so no filter on its state can be relied on.
    """
    return sorted(
        str(row[0])
        for row in connection.execute(
            text(
                "SELECT DISTINCT usename FROM pg_catalog.pg_stat_activity "
                "WHERE datname = pg_catalog.current_database() "
                "AND usename IS NOT NULL AND pid <> pg_catalog.pg_backend_pid()"
            )
        )
    )


#: The advisory lock an upgrade holds, and a reading for a deploy takes.
_UPGRADE_LOCK = (
    "SELECT pg_catalog.pg_try_advisory_xact_lock("
    "pg_catalog.hashtext('dotmac:upgrade'))"
)


def recorded_revisions(
    url: str, *, lock_seconds: int = 5, statement_seconds: int = 15
) -> tuple[str, ...] | None:
    """The revisions the database records, or None when that cannot be known.

    What a deploy asks before it starts the previous image. Read while holding
    the upgrade's advisory lock, without waiting for it: an upgrade that has not
    committed leaves the recorded rows as they were, so a reading beside it
    would say "unchanged". None also for any error.
    """
    engine = create_engine(url, poolclass=NullPool, connect_args={"connect_timeout": 5})
    try:
        with engine.connect() as connection, connection.begin():
            connection.execute(
                text(
                    "SELECT pg_catalog.set_config('lock_timeout', :lock, true), "
                    "pg_catalog.set_config('statement_timeout', :statement, true)"
                ),
                {
                    "lock": f"{lock_seconds}s",
                    "statement": f"{statement_seconds}s",
                },
            )
            if not connection.execute(text(_UPGRADE_LOCK)).scalar():
                return None
            if connection.execute(
                text("SELECT pg_catalog.to_regclass('public.alembic_version') IS NULL")
            ).scalar():
                return ()
            rows = connection.execute(
                text("SELECT version_num FROM public.alembic_version")
            ).scalars()
            return tuple(sorted(rows))
    except Exception:
        return None
    finally:
        engine.dispose()


def claim_upgrade(
    connection: Any,
    *,
    allowed_logins: Iterable[str] = (),
    lock_seconds: int = 0,
    idle_seconds: int = 0,
) -> str:
    """Why this upgrade may not start; empty when it holds the database.

    Call first inside the upgrade's transaction, with the application closed.
    It takes one advisory lock, held to the end of the transaction, refuses
    while any login not in ``allowed_logins`` is connected, and sets the given
    time limits for the transaction.
    """
    if not connection.execute(text(_UPGRADE_LOCK)).scalar():
        return "another upgrade of this database is running"
    if there := sorted(set(other_logins(connection)) - set(allowed_logins)):
        return f"these logins are still connected: {', '.join(there)}"
    for setting, seconds in (
        ("lock_timeout", lock_seconds),
        ("idle_in_transaction_session_timeout", idle_seconds),
    ):
        if seconds > 0:
            connection.execute(
                text("SELECT pg_catalog.set_config(:name, :value, true)"),
                {"name": setting, "value": f"{seconds}s"},
            )
    return ""


def refusal_marks(path: str | Path) -> frozenset[str]:
    """What in a revision file could refuse rows a database already holds.

    Read from the source, without running it: a ``raise``, a rule or a type
    change, in any function but ``downgrade``. A table the revision creates is
    empty, so ``create_table`` is passed over. It cannot see a refusal that
    comes from copying or casting rows, or from a helper in another file.
    """
    marks: set[str] = set()

    def walk(node: ast.AST) -> None:
        if isinstance(node, ast.FunctionDef) and node.name == "downgrade":
            return
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            return  # a docstring
        if isinstance(node, ast.Raise):
            marks.add("raise")
        if isinstance(node, ast.Call):
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            words = {word.arg: word.value for word in node.keywords}
            given = {
                arg: value.value
                for arg, value in words.items()
                if arg is not None and isinstance(value, ast.Constant)
            }
            if name == "create_table":
                return
            if name in _CONSTRAINT_CALLS:
                marks.add(name)
            if name == "create_index" and given.get("unique"):
                marks.add("unique index")
            if name == "make_required":
                marks.add("required field")
            if name == "alter_column" and (
                given.get("nullable") is False or "type_" in words
            ):
                marks.add("alter column")
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if match := _SQL.search(node.value):
                marks.add(" ".join(match.group(0).upper().split()[:2]))
        for child in ast.iter_child_nodes(node):
            walk(child)

    walk(ast.parse(Path(path).read_text(encoding="utf-8")))
    return frozenset(marks)


def coverage_gaps(
    scripts: Any,
    released: Iterable[str],
    questions: Sequence[Question],
    reasons: Mapping[str, str],
) -> list[str]:
    """What keeps a release's question list from being complete.

    ``released`` is what the database in use records. Every revision it does
    not reach that carries a refusal mark needs a question, or a reason in
    ``reasons`` why it cannot refuse. A question or a reason that no longer
    matches such a revision is a gap too.
    """
    done = applied_revisions(scripts, released)
    new = {
        script.revision: refusal_marks(script.path)
        for script in scripts.walk_revisions()
        if script.revision not in done
    }
    asked = {question.revision for question in questions}
    gaps = [
        f"{revision}: can refuse ({', '.join(sorted(marks))}) and is neither "
        "asked about nor explained"
        for revision, marks in new.items()
        if marks and revision not in asked and revision not in reasons
    ]
    gaps += [f"{revision}: asked about but not new" for revision in asked - set(new)]
    for revision, reason in reasons.items():
        if not reason.strip():
            gaps.append(f"{revision}: explained with no reason")
        if not new.get(revision):
            gaps.append(f"{revision}: explained but not new with a refusal mark")
        if revision in asked:
            gaps.append(f"{revision}: both asked about and explained away")
    return sorted(gaps)


def _needs_autocommit(path: str | Path) -> bool:
    """Whether a revision's upgrade leaves the transaction it is run in."""

    def walk(node: ast.AST) -> bool:
        if isinstance(node, ast.FunctionDef) and node.name == "downgrade":
            return False
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            return False  # a docstring
        if isinstance(node, ast.Attribute) and node.attr == "autocommit_block":
            return True
        if isinstance(node, ast.keyword) and node.arg == "postgresql_concurrently":
            return True
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and re.search(r"\bCONCURRENTLY\b", node.value, re.IGNORECASE)
        ):
            return True
        return any(walk(child) for child in ast.iter_child_nodes(node))

    return walk(ast.parse(Path(path).read_text(encoding="utf-8")))


def autocommit_revisions(scripts: Any, applied: Iterable[str]) -> list[str]:
    """The revisions still to run that cannot be inside one transaction.

    ``applied`` is every applied revision, as :func:`applied_revisions` gives
    them, not the recorded rows. Read from the source, as :func:`refusal_marks`
    is.
    """
    done = frozenset(applied)
    return sorted(
        script.revision
        for script in scripts.walk_revisions()
        if script.revision not in done and _needs_autocommit(script.path)
    )


def lock_room(url: str) -> int:
    """``max_locks_per_transaction`` times ``max_connections``.

    One transaction over a whole upgrade holds every lock to its end, and this
    is the size of the table those locks are held in.
    """
    engine = create_engine(url, poolclass=NullPool, hide_parameters=True)
    try:
        with engine.connect() as connection:
            return int(
                connection.exec_driver_sql(
                    "SELECT current_setting('max_locks_per_transaction')::bigint"
                    " * current_setting('max_connections')::bigint"
                ).scalar_one()
            )
    finally:
        engine.dispose()
