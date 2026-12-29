"""Run two commands against each other on PostgreSQL, and plant a fault.

For the cases every money command answers: two connections, one stopped at a
named step of the road (`dotmac_kernel.commands`) while the other is asked. A
case is only a proof once it has been seen to fail with its step replaced
(`planted`).
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from dotmac_kernel import commands
from dotmac_kernel.audit_record import set_audit_actor
from dotmac_kernel.lists import STAFF, ListContext, SaidRefusal

#: How long the other side is given to finish before it counts as waiting.
_WAIT = 1.0
_STUCK = 30.0


@contextmanager
def tenant_session(engine: Engine, tenant_id: UUID) -> Iterator[Session]:
    """A session of one tenant; commits when the block ends without error."""
    with Session(engine) as db:
        db.execute(
            text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(tenant_id)},
        )
        yield db
        db.commit()


@dataclass(frozen=True)
class Actor:
    """Who asks, and with which rights."""

    engine: Engine
    tenant_id: UUID
    actor_id: str
    permissions: frozenset[str]

    def without(self, *permissions: str) -> Actor:
        """The same person after those rights were taken away."""
        return replace(self, permissions=self.permissions - set(permissions))

    def sign_in(self, db: Session) -> None:
        """Say who the person on this session is, as an app's sign-in does."""
        set_audit_actor(
            db, actor_type="user", actor_id=self.actor_id, tenant_id=self.tenant_id
        )

    def context(self, db: Session, now: datetime | None = None) -> Any:
        return ListContext(
            db,
            self.tenant_id,
            None,
            self.actor_id,
            now or datetime.now(UTC),
            self.permissions,
            audience=STAFF,
        )

    def run(
        self,
        command: commands.Command,
        value: Any,
        key: commands.Key,
        now: datetime | None = None,
    ) -> commands.Answer:
        with tenant_session(self.engine, self.tenant_id) as db:
            self.sign_in(db)
            return commands.run_command(self.context(db, now), command, value, key)


@dataclass
class Outcome:
    value: Any = None
    error: BaseException | None = None

    def result(self) -> Any:
        if self.error is not None:
            raise self.error
        return self.value


@contextmanager
def planted(target: Any, name: str, replacement: Any) -> Iterator[None]:
    """Replace one step for the block."""
    original = getattr(target, name)
    setattr(target, name, replacement)
    try:
        yield
    finally:
        setattr(target, name, original)


def refused_saying(words: str) -> Any:
    """Expects a `SaidRefusal`, an owner's own sentence, that holds ``words``.
    Every such refusal has the same code, which is what ``str()`` gives, so
    ``match=`` cannot look for the sentence. A refusal with a declared word is
    matched by its code."""
    return _RefusedSaying(words)


class _RefusedSaying:
    def __init__(self, words: str) -> None:
        self.words = words

    def __enter__(self) -> None:
        return None

    def __exit__(self, kind: Any, error: BaseException | None, trace: Any) -> bool:
        assert error is not None, f"nothing refused: expected {self.words!r}"
        if not isinstance(error, SaidRefusal):
            return False
        assert error.word is not None
        said = error.word.default
        assert self.words in said, f"refused, saying {said!r}, not {self.words!r}"
        return True


def together(
    first: Callable[[], Any],
    second: Callable[[], Any],
    *,
    at: str = "_locked",
    of: Any = commands,
) -> tuple[Outcome, Outcome, bool]:
    """``first`` stops where the road reaches ``at`` while ``second`` is asked.

    Returns both outcomes and whether ``second`` had to wait for ``first``.
    """
    stopped, go = threading.Event(), threading.Event()
    outcomes = (Outcome(), Outcome())
    original = getattr(of, at)
    leader: list[int] = []

    def step(*args: Any) -> Any:
        found = original(*args)
        if threading.get_ident() in leader and not stopped.is_set():
            stopped.set()
            go.wait(_STUCK)
        return found

    def run(work: Callable[[], Any], into: Outcome, leads: bool) -> None:
        if leads:
            leader.append(threading.get_ident())
        try:
            into.value = work()
        except BaseException as exc:  # handed to the test
            into.error = exc
        finally:
            if leads:
                stopped.set()

    with planted(of, at, step):
        one = threading.Thread(target=run, args=(first, outcomes[0], True))
        two = threading.Thread(target=run, args=(second, outcomes[1], False))
        one.start()
        stopped.wait(_STUCK)
        two.start()
        two.join(_WAIT)
        waited = two.is_alive()
        go.set()
        one.join(_STUCK)
        two.join(_STUCK)
    if one.is_alive() or two.is_alive():
        raise AssertionError("a command never finished")
    return outcomes[0], outcomes[1], waited


def unequal(
    engine: Engine, tenant_id: UUID, command: commands.Command
) -> dict[str, Sequence[Any]]:
    """The command's equalities that do not hold, with their rows."""
    with tenant_session(engine, tenant_id) as db:
        found = {
            item.name: db.execute(text(item.sql)).all() for item in command.equalities
        }
    return {name: rows for name, rows in found.items() if rows}


__all__ = [
    "Actor",
    "Outcome",
    "planted",
    "tenant_session",
    "together",
    "unequal",
]
