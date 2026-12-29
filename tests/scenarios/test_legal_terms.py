"""The company publishes its terms and a customer accepts them, once. Then the
whole road: a paper on the draft, the public page and its download, the
customer asked by mail, a new version asked again, and the page taken down.
The mail server is made up. Written new, not run.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest
from dotmac_customers import legal
from dotmac_kernel.branding import reset_brand_cache
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.testing.kind_conformance import World
from dotmac_staff_workspace.access import people
from sqlalchemy import select

from tests.scenarios.browser import Browser, browsers, said
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.outgoing_mail import MailServer, mail_server
from tests.scenarios.people import Cast, pressable
from tests.scenarios.portal_open import opens_the_customer_portal
from tests.scenarios.portal_person import press as portal_press
from tests.scenarios.roles import FRONT
from tests.scenarios.selling import new_customer

RIGHTS = frozenset(
    {
        "customers.read",
        "customers.legal",
    }
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J61")
def test_terms_are_published_and_accepted(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("legal", RIGHTS) as ctx:
        make(
            ctx,
            held,
            f"{key}:terms",
            "terms",
            "legal_version",
            given={
                "page": "terms",
                "title": "Terms",
                "body": "Made up.",
                "effective_from": ctx.now.date().isoformat(),
                "asks_acceptance": "true",
            },
        )
    with cast.staff("front", FRONT) as ctx:
        opened = new_customer(
            ctx,
            "Walk",
            f"Reader {held.run[:8]}",
            email=f"reader-{held.run[:8]}@example.com",
        )
        account, party = opened.account.id, opened.account.party_id

    def agree(ctx: ListContext) -> None:
        legal.accept(
            ctx.db,
            ctx.tenant_id,
            party,
            account,
            UUID(held.ids["terms"]),
            how="portal",
        )

    # a draft cannot be accepted
    with (
        cast.outside("customer", party) as ctx,
        pytest.raises(ActionRefused, match=r"customers\.legal\.not_published"),
    ):
        agree(ctx)
    with cast.staff("legal", RIGHTS) as ctx:
        act(ctx, held, f"{key}:publish", "terms", "legal_version", "publish")
    for _ in range(2):  # saying it twice is once
        with cast.outside("customer", party) as ctx:
            agree(ctx)
    with cast.staff("legal", RIGHTS) as ctx:
        rows = ctx.db.scalars(select(kind("legal_acceptance").model)).all()
        assert len(rows) == 1, len(rows)
        assert "publish" not in pressable(ctx, "legal_version", held.ids["terms"])


PAPER = b"%PDF-1.4\n% the terms on paper\nstartxref\n0\n%%EOF\n"
ADMINS = frozenset({"access_admin.users.manage", "customers.read"})


@pytest.mark.journey("J61")
def test_terms_are_read_by_anyone_and_asked_again(
    cast: Cast, database: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BRAND_APP_URL", "https://walk.example.org")
    reset_brand_cache()
    with mail_server(cast, database) as mail, browsers(cast) as another:
        _published_read_and_asked(cast, mail, another())
    reset_brand_cache()


def _published_read_and_asked(cast: Cast, mail: MailServer, anyone: Browser) -> None:
    opens_the_customer_portal(cast)
    held = Held()
    key = f"walk:{held.run}"
    page = f"terms-{held.run[:8]}"
    email = f"reader-{held.run[:8]}@example.com"

    def draft(name: str, title: str) -> UUID:
        with cast.staff("legal", RIGHTS) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "legal_version",
                given={
                    "page": page,
                    "title": title,
                    "body": f"{title}: made up.",
                    "effective_from": ctx.now.date().isoformat(),
                    "asks_acceptance": "true",
                    "anyone_reads": "true",
                },
            )
        return UUID(held.ids[name])

    def press(name: str, action: str) -> None:
        with cast.staff("legal", RIGHTS) as ctx:
            act(ctx, held, f"{key}:{name}:{action}", name, "legal_version", action)

    def public() -> Any:
        return anyone.client.get("/legal", params={"page": page})

    first = draft("first", "Terms of service")
    with cast.staff("legal", RIGHTS) as ctx:
        road = record_files_road()
        assert road is not None and road.staff_add is not None
        code = kind("legal_version").code
        road.staff_add(ctx, code, first, [PAPER], lambda _lock: None)
    assert public().status_code == 404, "a draft is public"

    # a customer who can sign in, invited from "Portal sign-ins"
    with cast.staff("desk", FRONT) as ctx:
        opened = new_customer(ctx, "Walk", f"Reader {held.run[:8]}", email=email)
        party = opened.account.party_id
    with cast.staff("administrator", ADMINS) as ctx:
        tenant = ctx.db.get(Tenant, ctx.tenant_id)
        actor = ctx.db.get(Party, UUID(ctx.actor_id))
        people.invite_to_portal(
            ctx.db,
            tenant,
            actor,
            audience="customer",
            email=email,
            sign_in_url="https://walk.example.org/portal/login",
        )
    mail.deliver()

    press("first", "publish")
    shown = public()
    assert shown.status_code == 200 and said(shown, "Terms of service")
    found = re.search(r'href="(/legal/file\?[^"]+)"', shown.text)
    assert found, "the paper is not offered"
    given = anyone.client.get(html.unescape(found.group(1)))
    assert given.status_code == 200 and given.content == PAPER

    def asked_and_accepted(title: str) -> None:
        cast.run_job("customers", "customers.terms")
        letters = [one for one in mail.deliver() if one.address == email]
        assert [one.subject for one in letters] == [f"Please accept: {title}"]
        model = kind("legal_acceptance").model
        with cast.staff("legal", RIGHTS) as ctx:
            waiting = ctx.db.scalars(
                select(model.id).where(
                    model.tenant_id == ctx.tenant_id, model.status == "waiting"
                )
            ).one()
        with cast.outside("customer", party) as ctx:
            pressed = portal_press(
                ctx, kind("legal_acceptance").code, waiting, "accept"
            )
            assert pressed.status_code == 303, bytes(pressed.body).decode()

    asked_and_accepted("Terms of service")
    draft("second", "Terms of service, changed")
    press("second", "publish")
    assert said(public(), "Terms of service, changed")
    asked_and_accepted("Terms of service, changed")
    press("second", "take_down")
    assert public().status_code == 404, "taken down and still public"
