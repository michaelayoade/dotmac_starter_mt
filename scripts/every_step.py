#!/usr/bin/env python3
# script-kind: developer-check
"""Every database step on an empty database, not stopping at the first fault.

    python -m scripts.every_step OUT [APPLICATION]   run R0, ``test_levels.py``

A diagnosis: it lists in one go what an ordinary upgrade would show one by one.
It is no way to upgrade. It takes only a server on this machine and makes the
databases it uses itself; no application can reach it, and the upgrade's own
code is as it is: the command, ``alembic/env.py`` and the application's steps
are the ordinary ones. Without a name it is the application of everything
(``tests/reference_app``); the others (``APPLICATIONS``) have fewer modules, or
one plane of a module, so a step can go wrong there that passes in everything.
What is put in between, in this process only:

- each command stands in a savepoint. One that fails is noted, taken back, and
  answered with nothing; the step goes on. ``lost`` keeps what it would have
  made, so that a later fault about a name in it says "follows from".
- a step that stops itself, or a need that isn't there, is noted, and the next
  step comes.

Twice, each on a database of its own: as the superuser, as ``make test-db-up``
does, and then as ``app_admin``, as an installation does, which also shows a
right that is missing. What fails in both is said once.

Said: the step, the command without its texts in quotes, and PostgreSQL's
message; never a value sent with it. A fault in the data (class 22 and 23)
says its kind only.

Not seen: a step that goes wrong on rows a company has, and the way back.
Exit 0: every step passed, both times. 1: a fault. 2: it could not be judged.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import subprocess  # nosec B404 - this file, no shell
import sys
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Final
from unittest import mock

from app.frame.listed import applications

ROOT: Final = Path(__file__).resolve().parents[1]
EVERYTHING: Final = "everything"
#: The applications there are, each by the file its own upgrade is started with;
#: those of ``app/`` from their lists.
APPLICATIONS: Final[dict[str, str | None]] = {
    EVERYTHING: None,
    "example": "app/example/alembic.ini",
    **{
        name.removeprefix("app."): f"{name.replace('.', '/')}/alembic.ini"
        for name in applications()
    },
    "staff-invoicing": "tests/scenarios/staff_invoicing.ini",
    "staff-people": "tests/scenarios/erp_people.ini",
}
SUPERUSER: Final = "superuser"
ADMIN: Final = "app_admin"
_HERE: Final = {"localhost", "127.0.0.1"}
_MARK: Final = "every_step"
BEFORE: Final = "before the steps"

_NAME: Final = r'((?:"?\w+"?\.)?"?\w+"?)'
#: What a command would have made, or what name it would have given.
_MAKES: Final = re.compile(
    r"\b(?:CREATE (?:OR REPLACE )?(?:UNIQUE |CONSTRAINT |MATERIALIZED )*"
    r"(?:TABLE|FUNCTION|VIEW|INDEX|TRIGGER|POLICY|SCHEMA|TYPE|ROLE|SEQUENCE)"
    r"|ADD COLUMN|ADD CONSTRAINT|RENAME(?: COLUMN \w+| CONSTRAINT \w+)? TO)"
    r"(?: IF NOT EXISTS)? " + _NAME,
    re.I,
)
_MADE_BY_OP: Final = re.compile(
    r"(?:create_table|Column|create_index|create_\w+_constraint)\(\s*[\"'](\w+)"
)
#: "relation mod_x.t does not exist", "column a of relation t does not exist"
_GONE: Final = re.compile(
    r"^\S+ \w+ (\S+?)(?:\(.*\))?(?: (?:of|for) \w+ \S+)? does not exist"
)
#: "needs x.v1: ... is bound to 'the step that gives it'"
_NEED: Final = re.compile(r"(needs \S+: ).*? is bound to '([^']+)'")
#: What the program does to its own transaction; a savepoint around it would
#: take it back.
_OWN_TRANSACTION: Final = re.compile(
    r"\s*(SAVEPOINT|RELEASE|ROLLBACK|BEGIN|COMMIT|START)\b", re.I
)
#: Something isn't there: schema, table, column, function, other object.
_MISSING: Final = {"3F000", "42P01", "42703", "42883", "42704"}


@dataclass
class Fault:
    step: str
    #: which command of the step, counted from 1; 0: the step itself
    command: int
    said: str
    text: str = ""
    follows: str = ""


@dataclass
class Taken:
    """What one pass found."""

    login: str
    steps: int = 0
    commands: int = 0
    finished: bool = False
    faults: list[Fault] = field(default_factory=list)

    @property
    def passed(self) -> int:
        """Steps without a fault; what the upgrade writes after a step is its."""
        return self.steps - len({f.step for f in self.faults} - {BEFORE})


@dataclass
class Notes:
    taken: Taken
    #: a name that was never made, and the fault it was lost by
    lost: dict[str, str] = field(default_factory=dict)
    step: str = BEFORE
    source: str = ""
    command: int = 0

    def begin(self, step: str, source: str) -> None:
        self.step, self.source, self.command = step, source, 0

    def failed(self, statement: str, error: Any) -> None:
        text = " ".join(statement.split())
        said, code = _message(error)
        number = f"{self.step} no. {self.command}"
        self.taken.faults.append(
            Fault(self.step, self.command, said, _shown(text), self._cause(said, code))
        )
        for name in _MAKES.findall(text):
            self.lost.setdefault(_last(name), number)

    def stopped(self, error: BaseException, what: str = "stopped") -> None:
        said, code = _message(error)
        said = f"{what}: {said}"
        self.taken.faults.append(Fault(self.step, 0, said, "", self._cause(said, code)))
        for name in (*_MAKES.findall(self.source), *_MADE_BY_OP.findall(self.source)):
            self.lost.setdefault(_last(name), f"{self.step} stopping (perhaps)")

    def _cause(self, said: str, code: str) -> str:
        if code and code not in _MISSING:
            return ""
        if need := _NEED.match(said):
            # the step that gives it had a fault, or it was missed before
            for fault in self.taken.faults:
                if fault.step == need[2] or fault.said.startswith(need[1]):
                    return f"{fault.step} no. {fault.command or '-'} (perhaps)"
            return ""
        if not code:
            # a step or a need that stopped itself: after a fault of the same step
            before = [f for f in self.taken.faults if f.step == self.step]
            return f"{self.step} no. {before[0].command} (perhaps)" if before else ""
        found = _GONE.search(said.replace('"', ""))
        return self.lost.get(_last(found[1]), "") if found else ""


def _last(name: str) -> str:
    return name.replace('"', "").rsplit(".", 1)[-1].lower()


def _shown(text: str) -> str:
    """The command's beginning, without what stands in quotes."""
    text = re.sub(r"\$(\w*)\$.*?\$\1\$", "$...$", text)
    return re.sub(r"'(?:[^']|'')*'", "'...'", text)[:200]


def _message(error: Any) -> tuple[str, str]:
    """(what is said of it, PostgreSQL's code or nothing)."""
    held = getattr(error, "orig", None) or error
    told = getattr(held, "diag", None)
    code = getattr(told, "sqlstate", None) or ""
    if told is None or not code:
        words = str(error).splitlines()[0][:300] if str(error) else ""
        return f"{type(error).__name__}: {words}", ""
    if code[:2] in ("22", "23"):
        name = getattr(told, "constraint_name", None) or ""
        return f"{code} {type(held).__name__} {name}".strip(), code
    return f"{code} {told.message_primary}", code


class _Nothing:
    """The answer of a command that failed."""

    rowcount = 0
    returns_rows = False

    def _none(self, *_: Any, **__: Any) -> None:
        return None

    def _empty(self, *_: Any, **__: Any) -> list[Any]:
        return []

    first = fetchone = one_or_none = scalar = scalar_one_or_none = close = _none
    all = fetchall = fetchmany = _empty

    def _same(self, *_: Any, **__: Any) -> _Nothing:
        return self

    mappings = scalars = unique = _same

    def scalar_one(self) -> int:
        return 0

    def __iter__(self) -> Iterator[Any]:
        return iter(())


class ServerGone(BaseException):
    """The connection itself is lost: nothing after it can be judged."""


@contextmanager
def _going_on(notes: Notes) -> Iterator[None]:
    """Each command of this process in a savepoint of its own."""
    from sqlalchemy.engine import Connection
    from sqlalchemy.exc import StatementError

    own = Connection._execute_context

    def guarded(
        self: Any,
        dialect: Any,
        constructor: Any,
        statement: Any,
        *rest: Any,
        **named: Any,
    ) -> Any:
        if self._transaction is None:
            # what a command begins by itself must stand before its savepoint
            self._autobegin()
        if _OWN_TRANSACTION.match(str(statement)):
            return own(self, dialect, constructor, statement, *rest, **named)
        notes.command += 1
        notes.taken.commands += 1
        mine = self.connection.cursor()
        mine.execute(f"SAVEPOINT {_MARK}")
        answer: Any = None
        try:
            try:
                answer = own(self, dialect, constructor, statement, *rest, **named)
            except StatementError as error:
                try:
                    mine.execute(f"ROLLBACK TO SAVEPOINT {_MARK}")
                except Exception as lost:
                    raise ServerGone(type(lost).__name__) from error
                notes.failed(str(statement), error)
                answer = _Nothing()
            except BaseException:
                mine.execute(f"ROLLBACK TO SAVEPOINT {_MARK}")
                mine.execute(f"RELEASE SAVEPOINT {_MARK}")
                raise
            mine.execute(f"RELEASE SAVEPOINT {_MARK}")
        finally:
            mine.close()
        return answer

    with mock.patch.object(Connection, "_execute_context", guarded):
        yield


def _wrapped(step: Any, notes: Notes, source: Callable[[str], str]) -> Any:
    own = step.migration_fn
    name = str(step.revision.revision)

    def go_on(**given: Any) -> None:
        notes.begin(name, source(name))
        notes.taken.steps += 1
        try:
            own(**given)
        except Exception as error:  # noted, the next step comes
            notes.stopped(error)

    step.migration_fn = go_on
    return step


def _configured(application: str) -> Any:
    """What the application's own upgrade is started with. Its modules are loaded
    here, for each says what it can prove when it is."""
    ini = APPLICATIONS[application]
    if ini is None:
        from tests.reference_app.__main__ import _config

        return _config()
    from alembic.config import Config

    config = Config(str(ROOT / ini))
    importlib.import_module(str(config.get_main_option("dotmac_assembly")))
    return config


def take(notes: Notes, application: str = EVERYTHING) -> None:
    """One upgrade of an application, MIGRATION_DATABASE_URL."""
    from dotmac_kernel.migrations import verify

    from alembic import command
    from alembic.script import ScriptDirectory

    own = ScriptDirectory._upgrade_revs

    def every(self: Any, destination: str, current: str) -> list[Any]:
        def source(name: str) -> str:
            return Path(self.get_revision(name).path).read_text(encoding="utf-8")

        return [_wrapped(s, notes, source) for s in own(self, destination, current)]

    def noted(needed: Callable[[Any], None], name: str) -> Callable[[Any], None]:
        def asked(bind: Any) -> None:
            try:
                needed(bind)
            except Exception as error:  # noted, the step goes on
                notes.stopped(error, f"needs {name}")

        return asked

    config = _configured(application)
    needs = dict(verify.registered_verifiers())
    asked = {name: noted(needed, name) for name, needed in needs.items()}
    try:
        with (
            mock.patch.object(ScriptDirectory, "_upgrade_revs", every),
            mock.patch.dict(verify._VERIFIERS, asked),
            _going_on(notes),
        ):
            command.upgrade(config, "heads")
            notes.taken.finished = True
    except (Exception, ServerGone) as error:  # what stands around the steps
        notes.stopped(error, f"the upgrade ended after {notes.taken.steps} steps")


# ── the two passes ─────────────────────────────────────────────────────────


def _address(server: str, database: str, login: str | None = None) -> str:
    from sqlalchemy.engine import make_url

    url = make_url(server).set(database=database)
    if login is not None:
        url = url.set(username=login, password=None)
    return url.render_as_string(hide_password=False)


def _made(server: str, login: str) -> str | None:
    """An empty database for this login, or nothing where the login isn't there."""
    from sqlalchemy import create_engine, text

    name = f"{_MARK}_{uuid.uuid4().hex[:12]}"
    engine = create_engine(server, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        if login == ADMIN:
            there = conn.execute(
                text("SELECT 1 FROM pg_roles WHERE rolname = :name"), {"name": ADMIN}
            ).first()
            if there is None:
                return None
        conn.execute(text(f'CREATE DATABASE "{name}" TEMPLATE template0'))
    engine.dispose()
    if login == SUPERUSER:
        return _address(server, name)
    # as tests/test_self_composed_reference_app.py prepares it
    own = create_engine(_address(server, name), isolation_level="AUTOCOMMIT")
    with own.connect() as conn:
        for grant in (
            "ALTER SCHEMA public OWNER TO app_admin",
            f'GRANT CREATE ON DATABASE "{name}" TO app_admin',
            f'GRANT CONNECT ON DATABASE "{name}" TO app_user, platform_api',
            "GRANT USAGE ON SCHEMA public TO app_user",
        ):
            conn.execute(text(grant))
    own.dispose()
    return _address(server, name, ADMIN)


def one(login: str, out: Path, application: str) -> int:
    notes = Notes(Taken(login))
    take(notes, application)
    out.write_text(json.dumps(asdict(notes.taken)), encoding="utf-8")
    return 0


def report(
    passes: list[Taken], absent: list[str], application: str = EVERYTHING
) -> tuple[str, int]:
    """The list, as Markdown, and how to end."""
    rows = []
    for taken in passes:
        rows.append(
            f"- as {taken.login}: {taken.passed} of {taken.steps} steps passed, "
            f"{taken.commands} commands, {len(taken.faults)} faults"
            + ("" if taken.finished else "; THE UPGRADE DID NOT END")
        )
    rows += [f"- NOT TAKEN: {name}" for name in absent]
    rows += ["", "| as | Step | No. | Said | Command | Follows from |"]
    rows += ["|---|---|---:|---|---|---|"]
    once: dict[tuple[str, str, str], tuple[str, Fault]] = {}
    for taken in passes:
        for fault in taken.faults:
            once.setdefault((fault.step, fault.said, fault.text), (taken.login, fault))
    # what follows from no earlier one comes first
    for login, fault in sorted(once.values(), key=lambda held: bool(held[1].follows)):
        cells = (
            login,
            fault.step,
            str(fault.command or "-"),
            fault.said,
            fault.text or "-",
            fault.follows or "**no earlier one**",
        )
        rows.append("| " + " | ".join(c.replace("|", "\\|") for c in cells) + " |")
    first = sum(not fault.follows for _, fault in once.values())
    head = (
        f"# {application}: {len(once)} faults; "
        f"{first} of them follow from no earlier one"
    )
    if once or not all(taken.finished for taken in passes):
        code = 1
    else:
        code = 2 if absent or not passes or not all(t.steps for t in passes) else 0
    return "\n".join([head, "", *rows, ""]), code


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[0] == "one":
        return one(argv[1], Path(argv[2]), argv[3])
    if len(argv) not in (1, 2):
        print(__doc__)
        return 2
    application = argv[1] if len(argv) == 2 else EVERYTHING
    if application not in APPLICATIONS:
        print(f"no such application: {application!r}; {', '.join(APPLICATIONS)}")
        return 2
    from sqlalchemy.engine import make_url

    server = os.environ.get("TEST_MIGRATION_DATABASE_URL", "")
    if not server or make_url(server).host not in _HERE:
        print("TEST_MIGRATION_DATABASE_URL must name a test server on this machine")
        return 2
    out = Path(argv[0])
    out.mkdir(parents=True, exist_ok=True)
    passes, absent = [], []
    for login in (SUPERUSER, ADMIN):
        address, kept = _made(server, login), out / f"{login}.json"
        if address is None:
            absent.append(f"{login}: the steps did not make this login")
            continue
        ended = subprocess.run(  # nosec B603 - this file
            [
                *(sys.executable, "-m", "scripts.every_step"),
                *("one", login, str(kept), application),
            ],
            cwd=ROOT,
            env=os.environ
            | {"MIGRATION_DATABASE_URL": address, "DATABASE_URL": address},
            check=False,
        )
        if not kept.is_file():
            absent.append(f"{login}: ended with {ended.returncode} before its report")
            continue
        held = json.loads(kept.read_text(encoding="utf-8"))
        held["faults"] = [Fault(**fault) for fault in held["faults"]]
        passes.append(Taken(**held))
    text, code = report(passes, absent, application)
    (out / "steps.md").write_text(text, encoding="utf-8")
    print(text)
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
