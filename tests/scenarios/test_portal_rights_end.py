"""What a person of a customer was given ends by every road that ends it: the
button on the right, the contact ended on the customer and on Party's page, two
persons merged, the customer closed and their sign-ins withdrawn (D-1289). Each
is pressed as the page presses it.

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
from dotmac_customers import lists, pages
from dotmac_customers.contacts import add_contact
from dotmac_customers.models import CustomerAccount, CustomerContact, PortalRole
from dotmac_kernel import portal_auth, record_actions
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key
from dotmac_kernel.doctype_resource import save
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.list_action import run_action
from dotmac_kernel.models import PortalAccess
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party import directory
from dotmac_party import lists as party_lists
from dotmac_party.directory import NewPerson, Reach
from sqlalchemy import select

from tests.scenarios.journey import Held, kind, make
from tests.scenarios.people import Cast
from tests.scenarios.portal_open import opens_the_customer_portal
from tests.scenarios.selling import new_customer

_RIGHTS = frozenset(
    {
        "customers.read",
        "customers.manage",
        "customers.account.signin",
        "customers.portal_role.read",
        "customers.portal_role.give",
        "party.merge",
        "party.party.read",
    }
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@dataclass
class Given:
    held: Held
    account: UUID
    contact: UUID
    person: UUID
    right: UUID


def _given(cast: Cast, *, signs_in: bool = False, phone: str = "") -> Given:
    """A customer, a second person as its contact, and one right given to that
    person on the customer's page."""
    if signs_in:
        opens_the_customer_portal(cast)
    held = Held()
    tag = held.run[:8]
    address = f"given-{tag}@example.com"
    with cast.staff("desk", _RIGHTS) as ctx:
        account = new_customer(
            ctx, "Walk", f"Holder {tag}", email=f"holder-{tag}@example.com"
        ).account.id
        reach = [Reach("email", address)]
        if phone:
            reach.append(Reach("phone", phone))
        contact = add_contact(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=ctx.can,
            actor=ctx.actor.id,
            account_id=account,
            person=NewPerson("Walk", f"Given {tag}", tuple(reach), confirmed_new=True),
        )
        contact_id, person = contact.id, contact.party_id
        right = UUID(
            make(
                ctx,
                held,
                f"walk:{held.run}:give",
                "right",
                "portal_role",
                given={
                    "account_id": str(account),
                    "person_party_id": str(person),
                    "role": "money",
                },
            )
        )
    if signs_in:
        with cast.staff("desk", _RIGHTS) as ctx:
            # stood in: the person confirming the address by their own code
            directory.record_own_confirmation(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                party_id=person,
                channel="email",
                value=address,
            )
            portal_auth.invite(
                ctx.db,
                tenant_id=ctx.tenant_id,
                audience="customer",
                party_id=person,
                sign_in_url="https://portal.example.com/account/login",
            )
    return Given(held, account, contact_id, person, right)


def _press(ctx, spec, action: str, record_id: UUID, key: str, **answers: str) -> None:  # type: ignore[no-untyped-def]
    seen = spec.version.read(ctx, str(record_id)) if spec.version else None
    run_action(ctx, spec, action, str(record_id), answers, seen, key=key)


def _ended(cast: Cast, right: UUID, why: str, *, by_hand: bool = True) -> None:
    with cast.staff("desk", _RIGHTS) as ctx:
        row = ctx.db.get(PortalRole, right)
        assert (str(row.status), row.ended_why) == ("ended", why)
        assert row.ended_at is not None
        # a merge and Party's page name nobody here: their own line says who
        assert (row.ended_by is not None) is by_hand


def _signs_in(ctx, person: UUID) -> list[bool]:  # type: ignore[no-untyped-def]
    return list(
        ctx.db.scalars(
            select(PortalAccess.is_active).where(PortalAccess.party_id == person)
        )
    )


def test_end_is_pressed_on_the_right(cast: Cast) -> None:
    given = _given(cast)
    key = f"walk:{given.held.run}"
    with cast.staff("desk", _RIGHTS) as ctx:
        record_actions.carry_out(
            ctx,
            PortalRole,
            "end",
            given.right,
            key=Key("form", f"{key}:end"),
            reason="Left them",
        )
    _ended(cast, given.right, "Left them")
    with cast.staff("desk", _RIGHTS) as ctx:
        with pytest.raises(ConflictError) as refused:
            record_actions.carry_out(
                ctx,
                PortalRole,
                "end",
                given.right,
                key=Key("form", f"{key}:again"),
                reason="Again",
            )
        assert refused.value.code == "wrong_state", refused.value


def test_ending_the_contact_ends_what_they_were_given(cast: Cast) -> None:
    given = _given(cast)
    with cast.staff("desk", _RIGHTS) as ctx:
        _press(
            ctx,
            pages.CONTACTS.declared.spec,
            "end",
            given.contact,
            f"walk:{given.held.run}:end",
        )
        assert ctx.db.get(CustomerContact, given.contact).active is False
    _ended(cast, given.right, "Contact ended")


def test_a_contact_who_has_access_is_merged(cast: Cast) -> None:
    # a shared number is what puts the two on the page of possible doubles
    phone = f"+999{uuid4().int % 10**9:09d}"
    given = _given(cast, phone=phone)
    with cast.staff("desk", _RIGHTS) as ctx:
        other = add_contact(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=ctx.can,
            actor=ctx.actor.id,
            account_id=given.account,
            person=NewPerson(
                "Walk", "Other", (Reach("phone", phone),), confirmed_new=True
            ),
        ).party_id
    with cast.staff("desk", _RIGHTS) as ctx:
        # the one who holds nothing is merged away: Party refuses the other way
        # round, where the one kept would be given what they may not see
        _press(
            ctx,
            party_lists.DOUBLES.declared.spec,
            "merge",
            other,
            f"walk:{given.held.run}:merge",
            keep=str(given.person),
            why="Kept twice",
        )
    _ended(cast, given.right, "Two persons were merged", by_hand=False)


def test_a_companys_contact_is_ended_on_partys_page(cast: Cast) -> None:
    held = Held()
    tag = held.run[:8]
    rights = _RIGHTS | {"party.company_contact.read", "party.company_contact.change"}
    with cast.staff("desk", rights) as ctx:
        account = new_customer(
            ctx, company=f"Company {tag}", email=f"co-{tag}@example.com"
        ).account
        account_id, company = account.id, account.party_id
        person = directory.make_person(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=ctx.can,
            actor=ctx.actor.id,
            person=NewPerson(
                "Walk",
                f"Theirs {tag}",
                (Reach("email", f"theirs-{tag}@example.com"),),
                confirmed_new=True,
            ),
        )
        contact = make(
            ctx,
            held,
            f"walk:{held.run}:contact",
            "contact",
            "company_contact",
            given={
                "company_party_id": str(company),
                "existing_person": str(person),
            },
        )
        right = UUID(
            make(
                ctx,
                held,
                f"walk:{held.run}:give",
                "right",
                "portal_role",
                given={
                    "account_id": str(account_id),
                    "person_party_id": str(person),
                    "role": "money",
                },
            )
        )
    with cast.staff("desk", rights) as ctx:
        item = kind("company_contact")
        seen = item.kind.declared.spec.version.read(ctx, contact)
        save(
            ctx,
            item,
            contact,
            {"active": ""},
            {},
            seen,
            key=f"walk:{held.run}:end",
        )
    _ended(cast, right, "Contact ended", by_hand=False)


_COMPANY_RIGHTS = _RIGHTS | {
    "party.company_contact.read",
    "party.company_contact.change",
}


def _company(cast: Cast, held: Held, name: str) -> tuple[UUID, UUID]:
    """A company that is a customer: its account and the company."""
    tag = f"{name}-{held.run[:8]}"
    with cast.staff("desk", _COMPANY_RIGHTS) as ctx:
        account = new_customer(
            ctx, company=f"Company {tag}", email=f"{tag}@example.com"
        ).account
        return account.id, account.party_id


def _person(cast: Cast, held: Held, name: str) -> UUID:
    tag = f"{name}-{held.run[:8]}"
    with cast.staff("desk", _COMPANY_RIGHTS) as ctx:
        return directory.make_person(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=ctx.can,
            actor=ctx.actor.id,
            person=NewPerson(
                "Walk",
                tag,
                (Reach("email", f"{tag}@example.com"),),
                confirmed_new=True,
            ),
        )


def _theirs(cast: Cast, held: Held, company: UUID, person: UUID, at: str) -> str:
    """A contact of the company, made on Party's page."""
    with cast.staff("desk", _COMPANY_RIGHTS) as ctx:
        return make(
            ctx,
            held,
            f"walk:{held.run}:{at}",
            at,
            "company_contact",
            given={
                "company_party_id": str(company),
                "existing_person": str(person),
            },
        )


def _right(cast: Cast, held: Held, account: UUID, person: UUID) -> UUID:
    with cast.staff("desk", _COMPANY_RIGHTS) as ctx:
        return UUID(
            make(
                ctx,
                held,
                f"walk:{held.run}:give",
                "right",
                "portal_role",
                given={
                    "account_id": str(account),
                    "person_party_id": str(person),
                    "role": "money",
                },
            )
        )


def _end_theirs(cast: Cast, held: Held, contact: str) -> None:
    with cast.staff("desk", _COMPANY_RIGHTS) as ctx:
        item = kind("company_contact")
        seen = item.kind.declared.spec.version.read(ctx, contact)
        save(
            ctx,
            item,
            contact,
            {"active": ""},
            {},
            seen,
            key=f"walk:{held.run}:end:{contact}",
        )


def _stands(cast: Cast, right: UUID) -> None:
    with cast.staff("desk", _COMPANY_RIGHTS) as ctx:
        assert str(ctx.db.get(PortalRole, right).status) == "active"


def test_the_right_stays_while_another_row_of_the_person_stands(cast: Cast) -> None:
    held = Held()
    account, company = _company(cast, held, "two")
    _, elsewhere = _company(cast, held, "else")
    person, other = _person(cast, held, "one"), _person(cast, held, "other")
    first = _theirs(cast, held, company, person, "first")
    second = _theirs(cast, held, company, person, "second")
    # neither of these holds anything back
    _theirs(cast, held, company, other, "somebody")
    _theirs(cast, held, elsewhere, person, "elsewhere")
    right = _right(cast, held, account, person)
    _end_theirs(cast, held, first)
    _stands(cast, right)
    _end_theirs(cast, held, second)
    _ended(cast, right, "Contact ended", by_hand=False)


@pytest.mark.parametrize("first", ["company", "customer"])
def test_the_right_ends_with_the_last_of_both_kinds(cast: Cast, first: str) -> None:
    held = Held()
    account, company = _company(cast, held, "both")
    person = _person(cast, held, "both")
    theirs = _theirs(cast, held, company, person, "theirs")
    with cast.staff("desk", _COMPANY_RIGHTS) as ctx:
        own = add_contact(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=ctx.can,
            actor=ctx.actor.id,
            account_id=account,
            person=person,
        ).id
    right = _right(cast, held, account, person)

    def end_own() -> None:
        with cast.staff("desk", _COMPANY_RIGHTS) as ctx:
            _press(
                ctx,
                pages.CONTACTS.declared.spec,
                "end",
                own,
                f"walk:{held.run}:own",
            )

    ends = [lambda: _end_theirs(cast, held, theirs), end_own]
    if first == "customer":
        ends.reverse()
    ends[0]()
    _stands(cast, right)
    ends[1]()
    # the customer's own page names who pressed; Party's names nobody
    _ended(cast, right, "Contact ended", by_hand=first == "company")


def test_a_customer_with_portal_people_is_closed(cast: Cast) -> None:
    given = _given(cast, signs_in=True)
    with cast.staff("desk", _RIGHTS) as ctx:
        assert _signs_in(ctx, given.person) == [True]
        _press(
            ctx,
            lists.LIST_SPEC,
            "close",
            given.account,
            f"walk:{given.held.run}:close",
            why="Moved away",
        )
    _ended(cast, given.right, "Account closed")
    with cast.staff("desk", _RIGHTS) as ctx:
        assert str(ctx.db.get(CustomerAccount, given.account).status) == "closed"
        # the sign-in that served nothing else ended in the same save
        assert _signs_in(ctx, given.person) == [False]


def test_withdrawing_the_sign_ins_ends_what_was_given(cast: Cast) -> None:
    given = _given(cast, signs_in=True)
    with cast.staff("desk", _RIGHTS) as ctx:
        _press(
            ctx,
            lists.LIST_SPEC,
            "withdraw_sign_in",
            given.account,
            f"walk:{given.held.run}:withdraw",
        )
    _ended(cast, given.right, "Sign-in withdrawn")
    with cast.staff("desk", _RIGHTS) as ctx:
        assert _signs_in(ctx, given.person) == [False]
