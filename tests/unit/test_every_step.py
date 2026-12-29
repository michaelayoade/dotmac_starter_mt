"""Run R0 (``scripts/every_step.py``): it goes on after a fault, says which only
follow, and shows no value. With a stand-in for the driver's connection, so no
database. Written new, not run."""

from __future__ import annotations

import re
from typing import Any

import psycopg
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

from scripts import every_step
from scripts.every_step import Fault, Notes, Taken, report


class _Diag:
    constraint_name = "ck_things"

    def __init__(self, sqlstate: str, message: str) -> None:
        self.sqlstate, self.message_primary = sqlstate, message


class _Refused(psycopg.ProgrammingError):
    def __init__(self, sqlstate: str, message: str) -> None:
        super().__init__(message)
        self._said = _Diag(sqlstate, message)

    @property
    def diag(self) -> Any:
        return self._said


#: What the stand-in refuses, by a word of the command.
_REFUSES = {
    "SELEC ": ("42601", 'syntax error at or near "SELEC"'),
    "TABLE broken": ("42601", 'syntax error at or near ")"'),
    "ON mod_x.broken": ("42P01", 'relation "mod_x.broken" does not exist'),
    "ON mod_x.other": ("42P01", 'relation "mod_x.other" does not exist'),
    "INSERT": ("23514", "new row (secret-value) violates a check"),
}


class _Cursor:
    description = None
    rowcount = 1

    def __init__(self, sent: list[str]) -> None:
        self._sent = sent

    def execute(self, command: str, *_: Any, **__: Any) -> _Cursor:
        self._sent.append(str(command))
        for word, refusal in _REFUSES.items():
            if word in str(command):
                raise _Refused(*refusal)
        return self

    def close(self) -> None: ...


class _Connection:
    autocommit = False
    closed = broken = False

    def __init__(self) -> None:
        self.sent: list[str] = []

    def cursor(self, *_: Any, **__: Any) -> _Cursor:
        return _Cursor(self.sent)

    def commit(self) -> None: ...
    def rollback(self) -> None: ...
    def close(self) -> None: ...


def _sent(commands: list[str], values: dict[str, str] | None = None) -> tuple:
    held = _Connection()
    engine = create_engine(
        "postgresql+psycopg://x@localhost/x",
        creator=lambda: held,
        poolclass=StaticPool,
        _initialize=False,
    )
    notes = Notes(Taken("superuser", steps=1, finished=True))
    notes.begin("xx_0001_things", "")
    with every_step._going_on(notes), engine.connect() as connection:
        for command in commands:
            connection.execute(text(command), values or {})
    return notes, held.sent


def test_a_fault_is_noted_taken_back_and_the_rest_goes_on() -> None:
    notes, sent = _sent(["CREATE TABLE one (a int)", "SELEC 1", "CREATE TABLE two ()"])
    (fault,) = notes.taken.faults
    assert (fault.step, fault.command) == ("xx_0001_things", 2)
    assert "syntax error" in fault.said and fault.text == "SELEC 1"
    assert notes.taken.commands == 3
    own = [c for c in sent if "every_step" in c]
    assert own == [
        "SAVEPOINT every_step",
        "RELEASE SAVEPOINT every_step",
        "SAVEPOINT every_step",
        "ROLLBACK TO SAVEPOINT every_step",
        "RELEASE SAVEPOINT every_step",
        "SAVEPOINT every_step",
        "RELEASE SAVEPOINT every_step",
    ]
    assert any("TABLE two" in c for c in sent)


def test_a_fault_about_something_lost_before_says_so() -> None:
    notes, _ = _sent(
        [
            "CREATE TABLE broken ()",
            "CREATE INDEX i ON mod_x.broken (a)",
            "CREATE INDEX j ON mod_x.other (a)",
        ]
    )
    follows = [fault.follows for fault in notes.taken.faults]
    assert follows == ["", "xx_0001_things no. 1", ""]


def test_a_need_missed_again_follows_from_the_first_time() -> None:
    notes = Notes(Taken("superuser"))
    said = "x.v1 is bound to 'yy_0001_gives' (owner 'yy') but it isn't there"
    for step in ("xx_0001", "xx_0002"):
        notes.begin(step, "")
        notes.stopped(RuntimeError(said), "needs x.v1")
    first, second = (fault.follows for fault in notes.taken.faults)
    assert first == "" and second.startswith("xx_0001")


def test_a_value_is_never_shown() -> None:
    notes, _ = _sent(["INSERT INTO t VALUES (:a, 'typed')"], {"a": "secret-value"})
    out, code = report([notes.taken], [])
    assert code == 1
    assert "secret-value" not in out and "typed" not in out
    assert "23514" in out and "ck_things" in out


def test_a_savepoint_of_the_step_itself_is_left_alone() -> None:
    """One around it would be released with it, and take it away."""
    _, sent = _sent(["SAVEPOINT own", "CREATE TABLE one (a int)", "RELEASE own"])
    assert [c for c in sent if "own" in c] == ["SAVEPOINT own", "RELEASE own"]
    assert sent[0] == "SAVEPOINT own" and sent[-1] == "RELEASE own"


@pytest.mark.parametrize(
    ("taken", "absent", "code"),
    [
        ([Taken("superuser", steps=3, finished=True)], [], 0),
        ([Taken("superuser", steps=3, finished=False)], [], 1),
        ([Taken("superuser", steps=0, finished=True)], [], 2),
        ([Taken("superuser", steps=3, finished=True)], ["app_admin: no"], 2),
        ([], ["superuser: no"], 2),
        ([Taken("x", 3, 9, True, [Fault("a", 1, "no", "t", "b no. 1")])], [], 1),
    ],
)
def test_only_every_step_passed_both_times_is_green(taken, absent, code) -> None:
    assert report(taken, absent)[1] == code


def test_a_fault_of_both_passes_is_said_once_and_the_first_causes_first() -> None:
    faults = [Fault("b", 1, "no x", "t", "a no. 1"), Fault("c", 2, "bad", "u")]
    both = [Taken(who, 3, 9, True, list(faults)) for who in ("superuser", "app_admin")]
    out, _ = report(both, [])
    assert out.startswith("# everything: 2 faults; 1 of them follow from no")
    rows = [r for r in out.splitlines() if re.match(r"\| (superuser|app_admin)", r)]
    assert ["bad" in rows[0], "no x" in rows[1], len(rows)] == [True, True, 2]


def test_an_application_nobody_knows_is_not_judged(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("TEST_MIGRATION_DATABASE_URL", "postgresql://x@localhost/x")
    monkeypatch.setattr(every_step, "_made", lambda *_: pytest.fail("reached"))
    assert every_step.main([str(tmp_path / "out"), "nobody's"]) == 2


@pytest.mark.parametrize("server", ["", "postgresql+psycopg://x@db.example.com/x"])
def test_only_a_server_on_this_machine(server, monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("TEST_MIGRATION_DATABASE_URL", server)
    monkeypatch.setattr(every_step, "_made", lambda *_: pytest.fail("reached"))
    assert every_step.main([str(tmp_path / "out")]) == 2
