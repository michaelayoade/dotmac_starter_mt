"""Sub's staff access follows what ERP says about its staff. A person says which
user each one is; a Super administrator switches the closing on; the job acts
the day after the last day. Written new, not run.

Stood in: ERP. Its list arrives as the integrator hands each change to the flow
(``feed.take``); the connection itself is made by the ordinary connection
commands, with a made-up key. Switched on inside the walk: automatic closing.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import dotmac_kernel.settings_crypto as sc
import pytest
from dotmac_connector_app_feed.client import KEY_BINDING
from dotmac_connector_app_feed.plugin import CAPABILITY, PLUGIN
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_kernel import one_time_links
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.models import Party
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.waiting import FREE
from dotmac_staff_workspace.access import people
from dotmac_staff_workspace.signin import service as signin
from dotmac_staff_workspace.staff_feed import actions, differences, feed
from dotmac_staff_workspace.staff_feed.records import StaffOffer
from sqlalchemy import select

from tests.scenarios.access import (
    ADMIN,
    PASSWORD,
    SIGN_IN_PAGE,
    acting_party,
    addressed,
    mail,
    next_code,
    own_second_step,
)
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP
from tests.scenarios.test_online_payment import _connect
from tests.test_integration_organisation_pg import _activate, _key

STAFF_FACET = "web.portal.staff.access"
#: The pack gives no role the feed's rights: a Super administrator works it.
BOSS = ("first administrator", "staff")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    key = _key("ak-staff-feed")  # a made-up app key, to seal the read key
    sc.install_app_keys([key])
    _activate(database["super"], key.key_id)
    yield made
    sc.clear_app_keys()
    made.close()


@pytest.mark.journey("J69")
def test_a_leaver_at_erp_loses_access_here(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    worker, email = addressed(cast, "worker", "staff", held.run)
    contractor, _ = addressed(cast, "contractor", "staff", held.run)
    boss_secret = own_second_step(cast, *BOSS)
    admin_secret = own_second_step(cast, *ADMIN)

    # the worker signs in here, by the ordinary invitation
    for person in (worker, contractor):
        with mail() as sent, cast.acting(*ADMIN) as ctx:
            tenant, admin = acting_party(ctx)
            people.send_link(
                ctx.db,
                tenant,
                admin,
                person,
                purpose=one_time_links.INVITATION,
                sign_in_url=SIGN_IN_PAGE,
            )
        ((_, link),) = sent
        with cast.staff("the sign-in page", frozenset()) as ctx:
            tenant, _ = acting_party(ctx)
            assert signin.set_password(ctx.db, tenant, link, PASSWORD)

    def enters() -> bool:
        with cast.staff("the sign-in page", frozenset()) as ctx:
            tenant, _ = acting_party(ctx)
            found = signin.sign_in(
                ctx.db, tenant, email, PASSWORD, admission_permission=STAFF_FACET
            )
            return found is not None

    def roles() -> list[str]:
        with cast.acting(*BOSS) as ctx:
            return people.role_slugs(ctx.db, ctx.tenant_id, worker)

    assert enters()

    # 1. the connection ERP's list comes over, set up by its page's commands
    with cast.staff("setup", SETUP) as ctx:
        connection, _ = _connect(
            ctx,
            ConnectorRegistry((PLUGIN,)),
            "app_feed",
            given={
                "address": "192.0.2.10",
                "port": "443",
                "source_application": "made_up_erp",
            },
            passwords={KEY_BINDING: "made-up-read-" + "key"},
            wanted=(CAPABILITY,),
        )
        installation = connection.id  # type: ignore[attr-defined]

    started = (datetime.now(UTC) - timedelta(days=400)).date().isoformat()

    def erp_says(version: int, standing: str, last_day: str | None = None) -> None:
        with cast.staff("integrator", frozenset()) as ctx:
            feed.take(
                ctx.db,
                SimpleNamespace(
                    tenant_id=ctx.tenant_id,
                    installation_id=installation,
                    payload={
                        "id": "erp-employee-7",
                        "version": version,
                        "record": {
                            "name": "Made-up Worker",
                            "email": email,
                            "department": "Made-up Support",
                            "standing": standing,
                            "period": started,
                            "last_day": last_day,
                        },
                    },
                ),
            )

    def offer() -> StaffOffer:
        with cast.acting(*BOSS) as ctx:
            row = ctx.db.scalars(
                select(StaffOffer).where(StaffOffer.tenant_id == ctx.tenant_id)
            ).one()
            ctx.db.expunge(row)
            return row

    def differs() -> list[tuple[str, str]]:
        """The administrator's list, as (difference, person)."""
        with cast.acting(*BOSS) as ctx:
            found = differences.LIST_SPEC.reader.rows(
                ctx, SimpleNamespace(sort_dir="asc"), limit=200
            )
        return [(row["difference"], row["person"]["label"]) for row in found]

    def said() -> set[str]:
        return {what for what, _ in differs()}

    def press(who: tuple[str, str], action: str, code: str, **values: str) -> None:
        with cast.acting(*who) as ctx:
            spec = kind("staff_offer").kind.declared.spec
            run_action(
                ctx,
                spec,
                action,
                held.ids["offer"],
                values,
                spec.version.read(ctx, held.ids["offer"]),
                key=f"{key}:{action}",
                own_code=code,
            )

    # 2. it arrives as an offer; nobody is matched by name or e-mail
    erp_says(1, "employed")
    arrived = offer()
    held.ids["offer"] = str(arrived.id)
    assert arrived.user_party_id is None, "matched without a person"
    assert arrived.department == "Made-up Support"
    assert differences.NOT_LINKED.fallback in said()
    with cast.acting(*BOSS) as ctx:
        act(
            ctx,
            held,
            f"{key}:link",
            "offer",
            "staff_offer",
            "link",
            values={"user": str(worker)},
        )
    assert offer().user_party_id == worker

    # 3. who here has no record there, to look at before switching on
    with cast.acting(*BOSS) as ctx:
        free = actions.UNLINKED.rows(ctx, FREE, lambda _: True, None)  # type: ignore[arg-type]
        listed = {item.record_id for item in free}
    assert str(contractor) in listed and str(worker) not in listed
    # nothing has compared ERP's whole list: nobody is called unknown there
    assert differences.NOT_WHOLE.fallback in said()
    assert differences.UNKNOWN.fallback not in said()
    assert differences.NOT_LINKED.fallback not in said()

    # 4. closing starts off: a leaving closes nobody until it is switched on
    gone_on = (datetime.now(UTC) - timedelta(days=2)).date().isoformat()
    erp_says(2, "left", gone_on)
    cast.run_job("staff_workspace", "staff_closing")
    assert enters(), "closed while the closing is off"
    assert differences.STILL_SIGNS_IN.fallback in said()
    with cast.acting(*BOSS) as ctx:
        make(
            ctx,
            held,
            f"{key}:closing",
            "closing",
            "staff_closing",
            given={"name": "Follow ERP"},
        )
    with cast.acting(*BOSS) as ctx:
        act(ctx, held, f"{key}:on", "closing", "staff_closing", "turn_on")

    # 5. the job closes the sign-in and takes the roles, and keeps them to offer
    cast.run_job("staff_workspace", "staff_closing")
    assert not enters(), "a leaver still signs in"
    assert roles() == [], "a leaver keeps roles"
    assert "staff" in (offer().ended_roles or "")
    assert differences.STILL_SIGNS_IN.fallback not in said()

    # 6. ERP was wrong: not a leaver, on the person's own code; roles given back
    with cast.acting(*BOSS) as ctx:
        code = next_code(boss_secret, ctx)
    press(BOSS, "not_a_leaver", code, why="Left was entered for the wrong person")
    with cast.acting(*BOSS) as ctx:
        assert ctx.db.get(Party, worker).is_active, "not let back in"
    assert roles() == [], "roles came back without being confirmed"
    with cast.acting(*ADMIN) as ctx:
        code = next_code(admin_secret, ctx)
    press(ADMIN, "give_back", code)
    assert "staff" in roles()
    assert enters(), "they can't sign in again with their password"
    with pytest.raises(ActionRefused) as refused, cast.acting(*ADMIN) as ctx:
        spec = kind("staff_offer").kind.declared.spec
        run_action(
            ctx,
            spec,
            "close_held",
            held.ids["offer"],
            {},
            spec.version.read(ctx, held.ids["offer"]),
            key=f"{key}:close:nobody-held",
        )
    assert refused.value.word == actions._GONE, refused.value

    # 7. suspended there is held here, and lifted when they are back
    erp_says(3, "suspended")
    assert differences.SUSPENDED.fallback in said()
    cast.run_job("staff_workspace", "staff_closing")
    assert offer().pause_id is not None, "a suspension holds nothing"
    assert differences.SUSPENDED.fallback not in said()
    erp_says(4, "employed")
    cast.run_job("staff_workspace", "staff_closing")
    assert offer().pause_id is None
    assert enters()
