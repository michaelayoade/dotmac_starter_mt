"""Sign-in help and portal access: an invitation, a password chosen once, a
forgotten one and a lost phone. A customer and a company's contact confirm
their address by the link and code, choose a password at the browser, forget it
and are withdrawn.
Written new, not run.

| Step | Code |
|---|---|
| invite; never one's own account | access.people.send_link |
| the password chosen through the link, once | signin.service.set_password |
| sign in | signin.service.sign_in |
| forgot it | signin.service.request_password_reset |
| lost phone, on the administrator's own code | confirm_self, reset_second_step |
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_customers import invite
from dotmac_customers.contracts import CustomerCategory
from dotmac_customers.lists import LIST_SPEC
from dotmac_customers.models import CustomerAccount, CustomerContact
from dotmac_customers.pages import CONTACTS
from dotmac_kernel import one_time_links
from dotmac_kernel import second_factor as factor
from dotmac_kernel.branding import reset_brand_cache
from dotmac_kernel.confirm_self import confirm_self
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ActionRefused, ListContext, ListSpec
from dotmac_kernel.models import PortalAccess
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_staff_workspace.access import people
from dotmac_staff_workspace.signin import service as signin
from sqlalchemy import select

from tests.scenarios.access import (
    ADMIN,
    NEXT_PASSWORD,
    PASSWORD,
    SIGN_IN_PAGE,
    acting_party,
    addressed,
    mail,
    next_code,
    own_second_step,
)
from tests.scenarios.browser import browsers, said
from tests.scenarios.journey import Held, make
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.portal_link import CHOOSE, chooses, confirms, enters, letter
from tests.scenarios.portal_open import opens_the_customer_portal

USERS = "access_admin.users.manage"
STAFF_FACET = "web.portal.staff.access"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _entry(cast: Cast, email: str, password: str) -> object:
    with cast.staff("the sign-in page", frozenset()) as ctx:
        tenant, _ = acting_party(ctx)
        return signin.sign_in(
            ctx.db, tenant, email, password, admission_permission=STAFF_FACET
        )


def _choose(cast: Cast, link: str, password: str) -> bool:
    with cast.staff("the sign-in page", frozenset()) as ctx:
        tenant, _ = acting_party(ctx)
        return signin.set_password(ctx.db, tenant, link, password)


@pytest.mark.journey("J13")
def test_somebody_is_invited_forgets_and_loses_their_phone(cast: Cast) -> None:
    held = Held()
    newcomer, email = addressed(cast, "newcomer", "staff", held.run)
    admin_secret = own_second_step(cast, *ADMIN)

    # 1. invited by the administrator, who can't do it for themselves
    with mail() as sent, cast.acting(*ADMIN) as ctx:
        assert ctx.can(USERS), "the administrator may not manage users"
        tenant, admin = acting_party(ctx)
        people.send_link(
            ctx.db,
            tenant,
            admin,
            newcomer,
            purpose=one_time_links.INVITATION,
            sign_in_url=SIGN_IN_PAGE,
        )
    ((to, link),) = sent
    assert to == email
    with pytest.raises(ConflictError), cast.acting(*ADMIN) as ctx:
        tenant, admin = acting_party(ctx)
        people.send_link(
            ctx.db,
            tenant,
            admin,
            admin.id,
            purpose=one_time_links.PASSWORD_RESET,
            sign_in_url=SIGN_IN_PAGE,
        )
    with cast.acting("newcomer", "staff") as ctx:
        assert not ctx.can(USERS), "a newcomer manages users"

    # 2. the link chooses a password once
    assert _choose(cast, link, PASSWORD), "the invitation did not work"
    assert not _choose(cast, link, NEXT_PASSWORD), "the link worked twice"
    assert _entry(cast, email, PASSWORD) is not None, "they cannot sign in"
    assert _entry(cast, email, NEXT_PASSWORD) is None, "a wrong password enters"

    # 3. forgotten: asked from the sign-in page, silent for a stranger
    with mail() as sent, cast.staff("the sign-in page", frozenset()) as ctx:
        tenant, _ = acting_party(ctx)
        for address in (email, f"nobody-{held.run[:8]}@example.com"):
            signin.request_password_reset(
                ctx.db, tenant, address, sign_in_url=SIGN_IN_PAGE
            )
    ((to, link),) = sent
    assert to == email
    assert _choose(cast, link, NEXT_PASSWORD)
    assert _entry(cast, email, PASSWORD) is None, "the old password still enters"
    assert _entry(cast, email, NEXT_PASSWORD) is not None

    # 4. the phone is lost: the administrator resets on their own code
    own_second_step(cast, "newcomer", "staff")
    with pytest.raises(ActionRefused), cast.acting(*ADMIN) as ctx:
        confirm_self(ctx.tenant_id, ctx.actor_id, "000000")
    with cast.acting(*ADMIN) as ctx:
        tenant, admin = acting_party(ctx)
        said = next_code(admin_secret, ctx)
        confirm_self(ctx.tenant_id, ctx.actor_id, said)
        people.reset_second_step(ctx.db, tenant, admin, newcomer)
        assert people.enrolment_code(ctx.db, tenant, admin, newcomer)
    with cast.acting(*ADMIN) as ctx:
        assert not factor.enrolled(ctx.db, tenant_id=ctx.tenant_id, party_id=newcomer)


@pytest.fixture
def own_address(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("BRAND_APP_URL", "https://walk.example.org")
    reset_brand_cache()
    yield
    reset_brand_cache()


def _sign_ins(cast: Cast, address: str) -> list[bool]:
    with cast.acting("desk", "agent") as ctx:
        return list(
            ctx.db.scalars(
                select(PortalAccess.is_active).where(
                    PortalAccess.tenant_id == ctx.tenant_id,
                    PortalAccess.email == address,
                )
            )
        )


def _press(
    ctx: ListContext, spec: ListSpec, action: str, record: str, key: str
) -> None:
    version = spec.version
    seen = (
        None if version is None or version.read is None else version.read(ctx, record)
    )
    run_action(ctx, spec, action, record, {}, seen, key=key)


def _number(cast: Cast, account: UUID) -> str:
    with cast.acting("desk", "agent") as ctx:
        row = ctx.db.get(CustomerAccount, account)
        assert row is not None
        return str(row.account_number)


@pytest.mark.journey("J13")
def test_a_customer_is_let_into_the_portal(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    """A person is invited as they are added, confirms the address by the link
    and code, chooses a password, signs in, forgets it and is withdrawn. A
    company's contact goes the same road once the switch is on and they hold a
    part of the portal."""
    held = Held()
    key = f"walk:{held.run}"
    mine = f"owner-{held.run[:8]}@example.com"
    theirs = f"reader-{held.run[:8]}@example.com"
    company = f"Made-up Firm {held.run[:8]}"
    category = next(iter(CustomerCategory)).value

    def new_customer(press: str, values: dict[str, str]) -> UUID:
        with cast.acting("desk", "agent") as ctx:
            made = run_action(
                ctx,
                LIST_SPEC,
                "create",
                "",
                {"category": category, **values},
                None,
                key=f"{key}:{press}",
            )
        return UUID(str(made.record_id))

    opens_the_customer_portal(cast)
    with browsers(cast) as another, mail_server(cast, database) as mail:
        mail.deliver()
        # 1. added with the invite tick: asked first, no sign-in yet
        person = new_customer(
            "person",
            {
                "kind": "person",
                "first_name": "Walk",
                "last_name": f"Owner {held.run[:8]}",
                "email": mine,
                "confirmed_new": "1",
                "invite": '["yes"]',
            },
        )
        assert not _sign_ins(cast, mine), "a sign-in before they confirmed"
        number = _number(cast, person)
        public = another()
        confirms(public, mail, mine, number)
        assert _sign_ins(cast, mine) == [True]

        # 2. the password, once, and their own account only
        link = letter(mail, mine, CHOOSE)
        assert chooses(another(), link, PASSWORD) == 303, "no password was chosen"
        assert chooses(another(), link, NEXT_PASSWORD) != 303, "the link worked twice"
        assert enters(another, mine, NEXT_PASSWORD) is None, "a wrong password enters"
        other = new_customer(
            "company", {"kind": "company", "name": company, "confirmed_new": "1"}
        )
        portal = enters(another, mine, PASSWORD)
        assert portal is not None, "they cannot sign in"
        assert said(portal.open(f"/portal/records/customers.customer/{person}"), number)
        foreign = portal.client.get(f"/portal/records/customers.customer/{other}")
        assert foreign.status_code == 404, "they see somebody else"

        # 3. forgotten: asked on the sign-in page, silent for a stranger
        stranger = f"nobody-{held.run[:8]}@example.com"
        for address in (mine, stranger):
            public = another()
            asked = public.send(
                public.open("/portal/login?forgot=1"),
                "/portal/login",
                forgot="1",
                username=address,
            )
            assert asked.status_code == 200
        letters = mail.deliver()
        assert [one.address for one in letters] == [mine], "who was mailed"
        found = re.search(CHOOSE, letters[0].text)
        assert found, "no link to choose a new password"
        assert chooses(another(), found.group(1), NEXT_PASSWORD) == 303
        assert enters(another, mine, PASSWORD) is None, "the old password enters"
        assert enters(another, mine, NEXT_PASSWORD) is not None

        # 4. a company's contact: added on the contacts page, invited there
        with cast.acting("desk", "agent") as ctx:
            made = run_action(
                ctx,
                CONTACTS.declared.spec,
                "create",
                "",
                {
                    "customer": str(other),
                    "first_name": "Made-up",
                    "last_name": f"Reader {held.run[:8]}",
                    "email": theirs,
                    "confirmed_new": "1",
                },
                None,
                key=f"{key}:contact",
            )
        contact = str(made.record_id)

        def invites(press: str) -> None:
            with cast.acting("desk", "agent") as ctx:
                _press(ctx, CONTACTS.declared.spec, "invite", contact, f"{key}:{press}")

        with pytest.raises(ActionRefused) as refused:
            invites("off")
        assert refused.value.reason == invite.SWITCHED_OFF.message_id
        with cast.acting(*ADMIN) as ctx:
            upsert_by_key(
                ctx.db,
                SettingDomain("customers"),
                "portal_invite_contacts",
                "true",
                tenant_id=ctx.tenant_id,
            )
        with pytest.raises(ActionRefused) as refused:
            invites("no-part")
        assert refused.value.reason == invite.NO_PART.message_id
        with cast.acting("care lead", "supervisor") as ctx:
            row = ctx.db.get(CustomerContact, UUID(contact))
            assert row is not None
            make(
                ctx,
                held,
                f"{key}:part",
                "part",
                "portal_role",
                given={
                    "account_id": str(other),
                    "person_party_id": str(row.party_id),
                    "role": "requests",
                },
            )
        invites("asked")
        assert not _sign_ins(cast, theirs), "a sign-in before they confirmed"
        confirms(another(), mail, theirs, _number(cast, other))
        link = letter(mail, theirs, CHOOSE)
        assert chooses(another(), link, PASSWORD) == 303
        reader = enters(another, theirs, PASSWORD)
        assert reader is not None, "the contact cannot sign in"
        assert said(
            reader.open(f"/portal/records/customers.customer/{other}"),
            _number(cast, other),
        )
        foreign = reader.client.get(f"/portal/records/customers.customer/{person}")
        assert foreign.status_code == 404, "the contact sees somebody else"

        # 5. withdrawn on the customer: the password no longer enters
        with cast.acting("desk", "agent") as ctx:
            _press(ctx, LIST_SPEC, "withdraw_sign_in", str(person), f"{key}:withdraw")
        assert _sign_ins(cast, mine) == [False]
        assert enters(another, mine, NEXT_PASSWORD) is None, "still signs in"
        assert enters(another, theirs, PASSWORD) is not None, "the other one too"
