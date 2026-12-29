"""A vote on each approval whose record has steps, for `test_every_kind`: the
voter holds no right of the owner, and the screens' road moves the record."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from decimal import Decimal
from functools import partial
from uuid import UUID

from dotmac_approvals import DecisionAction, get_run, registry
from dotmac_expenses import advance_approval, approval, money
from dotmac_expenses.models import CashAdvance, ExpenseClaim
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.commands import Actor, tenant_session
from dotmac_kernel.testing.kind_conformance import Vote, World
from sqlalchemy import Engine, text

from tests.test_expenses_approval_postgres import (
    Organisation,
    _claim,
    _shown,
    _submit,
)

#: What a person asking for their own claim or advance holds.
_ASKING = frozenset({"expenses.claims.submit"})


class People:
    """Persons of an organisation, and a context signed in as one of them."""

    def __init__(self, admin: Engine, engine: Engine) -> None:
        self.admin, self.engine = admin, engine

    def new(self, organisation: UUID) -> UUID:
        person = uuid.uuid4()
        values = {"p": person, "t": organisation}
        with self.admin.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO parties (id, tenant_id, party_type, display_name) "
                    "VALUES (:p, :t, 'person', 'Kit')"
                ),
                values,
            )
            connection.execute(
                text(
                    "INSERT INTO party_persons (party_id, first_name, last_name) "
                    "VALUES (:p, 'Kit', 'Person')"
                ),
                values,
            )
        return person

    @contextmanager
    def context(
        self, organisation: UUID, person: UUID, rights: frozenset[str]
    ) -> Iterator[ListContext]:
        actor = Actor(self.engine, organisation, str(person), rights)
        with tenant_session(self.engine, organisation) as db:
            actor.sign_in(db)
            yield actor.context(db)


class TwoManagers(Organisation):
    """The claimant's manager and, above, the secondary approver."""

    def __init__(self, claimant: UUID, manager: UUID, second: UUID) -> None:
        super().__init__(claimant, manager)
        self.second = second

    def holds(self, person_id: UUID, permission: str) -> bool:
        return person_id == self.second or super().holds(person_id, permission)

    def person_exists(self, person_id: UUID) -> bool:
        return person_id == self.second or super().person_exists(person_id)

    def line_above(self, person_id: UUID) -> tuple[UUID, ...]:
        if person_id == self.second:
            return ()
        if person_id == self.manager:
            return (self.second,)
        return (self.manager, self.second)


def _ballot(
    organisation: UUID,
    record_id: UUID,
    shown: object,
    actor: UUID,
    verdict: str,
) -> registry.Ballot:
    return registry.Ballot(
        tenant_id=organisation,
        subject_id=str(record_id),
        shown=shown,  # type: ignore[arg-type]
        actor_id=actor,
        vote=DecisionAction(verdict),
        reason=None if verdict == "approve" else "Not this",
        on_behalf_of=None,
    )


def _first_approved(
    org: TwoManagers,
    organisation: UUID,
    people: People,
    process: str,
    record_id: UUID,
    shown: object,
) -> object:
    """The approver has voted; what waits is the secondary approver's step."""
    with people.context(organisation, org.manager, frozenset()) as ctx:
        ballot = _ballot(organisation, record_id, shown, org.manager, "approve")
        registry.decide(ctx.db, ballot=ballot, people=org, code=process)
        run = get_run(ctx.db, tenant_id=organisation, run_id=ballot.shown.run_id)
        return run.shown


def _vote(
    org: TwoManagers,
    organisation: UUID,
    people: People,
    *,
    model: type,
    process: str,
    record_id: UUID,
    shown: object,
    verdict: str,
) -> Vote:
    shown = _first_approved(org, organisation, people, process, record_id, shown)

    def cast(ctx: ListContext) -> None:
        ballot = _ballot(organisation, record_id, shown, org.second, verdict)
        registry.decide(ctx.db, ballot=ballot, people=org, code=process)

    return Vote(
        model=model,
        record_id=str(record_id),
        after={"approve": "approved", "send_back": "draft"}.get(verdict, "rejected"),
        voter=partial(people.context, organisation, org.second, frozenset()),
        cast=cast,
    )


def _claim_vote(world: World, people: People, verdict: str) -> Vote:
    organisation = world.organisation
    org = TwoManagers(*(people.new(organisation) for _ in range(3)))
    with people.context(organisation, org.claimant, _ASKING) as ctx:
        claim_id = _claim(ctx.db, organisation, org).id
        _submit(ctx.db, organisation, org, claim_id)
        shown = _shown(ctx.db, organisation, claim_id)
    return _vote(
        org,
        organisation,
        people,
        model=ExpenseClaim,
        process=approval.CLAIM_PROCESS.code,
        record_id=claim_id,
        shown=shown,
        verdict=verdict,
    )


def _advance_vote(world: World, people: People, verdict: str) -> Vote:
    organisation = world.organisation
    org = TwoManagers(*(people.new(organisation) for _ in range(3)))
    with people.context(organisation, org.claimant, _ASKING) as ctx:
        row = money.request_advance(
            ctx,
            person_party_id=org.claimant,
            purpose="Fuel",
            amount=Decimal("10.00"),
            currency_code="NGN",
        )
        advance_approval.submit(
            ctx.db,
            tenant_id=organisation,
            advance_id=row.id,
            actor=org.claimant,
            people=org,
        )
        assert row.approval_run_id is not None
        shown = get_run(ctx.db, tenant_id=organisation, run_id=row.approval_run_id)
        record_id, shown_now = row.id, shown.shown
    return _vote(
        org,
        organisation,
        people,
        model=CashAdvance,
        process=advance_approval.ADVANCE_PROCESS.code,
        record_id=record_id,
        shown=shown_now,
        verdict=verdict,
    )


#: (process, verdict) -> makes the waiting item.
VOTES: dict[tuple[str, str], Callable[[World, People, str], Vote]] = {
    (process, verdict): make
    for process, make in (
        (approval.CLAIM_PROCESS.code, _claim_vote),
        (advance_approval.ADVANCE_PROCESS.code, _advance_vote),
    )
    for verdict in ("approve", "reject", "send_back")
}
