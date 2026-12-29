"""What every database case uses: a company, the composed modules, two at once.

`at_once` holds the FIRST person at one named point: all their work is done and
nothing is committed, so every lock and unique row of theirs is held. The second
person then presses. `waited` says the database made them wait; a case that only
passes because the two never met must assert it.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from dotmac_kernel.list_action import ActionForbidden
from dotmac_kernel.lists import ActionRefused, FieldErrors, ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.testing.commands import Actor, Outcome, tenant_session
from dotmac_kernel.testing.kind_conformance import _rights_as_given
from sqlalchemy import create_engine, text

from app.example.assembly import assembly
from tests.scenarios.people import Cast

#: How long the second is given to finish before it counts as waiting.
_WAIT = 2.0
_STUCK = 60.0


def needs(*codes: str) -> None:
    """The named modules are composed: a case never passes with one left out."""
    composed = {m.code for m in assembly.modules if isinstance(m, ModuleManifest)}
    assert set(codes) <= composed, f"not composed: {sorted(set(codes) - composed)}"


def new_company(database: dict[str, str]) -> Cast:
    """A new organisation in the case file's database, and its people."""
    organisation = uuid.uuid4()
    admin = create_engine(database["super"])
    with admin.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO tenants (id, name, slug, is_active) "
                "VALUES (:id, :slug, :slug, true)"
            ),
            {"id": organisation, "slug": f"case-{organisation.hex[:12]}"},
        )
    admin.dispose()
    return Cast(SimpleNamespace(organisation=organisation), database)  # type: ignore[arg-type]


def every_right(cast: Cast) -> str:
    """The name of the person who holds the company's Super administrator role.

    For what the product asks the database about rather than the press: the right
    to take a payment back, to say which ledger account. `cast.staff` gives a
    right to the press only, so a person without grants is refused there.
    """
    cast._apply_pack()
    return "first administrator"


@dataclass(frozen=True)
class Press:
    """One person with these rights and what they do in one save."""

    name: str
    rights: frozenset[str]
    work: Callable[[ListContext], Any]


def at_once(cast: Cast, first: Press, second: Press) -> tuple[Outcome, Outcome, bool]:
    """(first's outcome, second's outcome, whether the second had to wait).

    Two connections, two transactions. Rights are planted once around both:
    `Cast.staff` plants per call and is not safe from two threads.
    """
    people = {press.name: cast.person(press.name) for press in (first, second)}
    assert len(people) == 2, "two at once are two persons"
    done, go = threading.Event(), threading.Event()
    outcomes = (Outcome(), Outcome())

    def run(press: Press, into: Outcome, leads: bool) -> None:
        person = people[press.name]
        actor = Actor(cast.engine, cast.organisation, str(person), press.rights)
        try:
            with tenant_session(cast.engine, cast.organisation) as db:
                actor.sign_in(db)
                ctx = replace(actor.context(db), actor=SimpleNamespace(id=person))
                into.value = press.work(ctx)
                if leads:
                    db.flush()
                    done.set()
                    # the named point: everything is done, nothing committed
                    go.wait(_STUCK)
        except BaseException as error:  # handed to the case
            into.error = error
        finally:
            if leads:
                done.set()

    with _rights_as_given():
        one = threading.Thread(target=run, args=(first, outcomes[0], True))
        two = threading.Thread(target=run, args=(second, outcomes[1], False))
        one.start()
        assert done.wait(_STUCK), "the first never reached its point"
        two.start()
        two.join(_WAIT)
        waited = two.is_alive()
        go.set()
        one.join(_STUCK)
        two.join(_STUCK)
    assert not one.is_alive() and not two.is_alive(), "a press never finished"
    return outcomes[0], outcomes[1], waited


def met_it_done(second: Outcome) -> bool:
    """The second press waited, and then found the record where the first left
    it: its button is not there any more. No other refusal counts."""
    return (
        isinstance(second.error, ActionRefused)
        and second.error.reason == "not_applicable"
    )


#: What a press is refused with. A fault in the code or the database is none.
REFUSALS = (
    ActionRefused,
    ActionForbidden,
    FieldErrors,
    ConflictError,
    BadRequestError,
)


def refused(  # type: ignore[no-untyped-def]
    cast: Cast,
    name: str,
    rights: frozenset[str],
    work,
    said: str,
) -> None:
    """The press is refused in words holding ``said``, and nothing is saved."""
    with pytest.raises(REFUSALS) as caught, cast.staff(name, rights) as ctx:
        work(ctx)
    # an ActionRefused's text is its code: its words are on ``word``
    word = getattr(caught.value, "word", None)
    heard = str(caught.value) if word is None else word.default
    assert said.casefold() in heard.casefold(), repr(caught.value)
