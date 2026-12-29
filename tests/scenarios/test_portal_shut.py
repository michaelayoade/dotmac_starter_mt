"""The outside portals of a new organisation are shut; the administrator opens
the customers' one alone, and shuts it again, which ends an open visit; the
contractor's and the reseller's are entered by their own pages too. The
migration step keeps a portal in use open. "My records" switched off is gone
for staff, page and menu. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from importlib import import_module
from uuid import UUID

import pytest
from dotmac_customers.contracts import CustomerCategory
from dotmac_customers.lists import LIST_SPEC
from dotmac_kernel.branding import reset_brand_cache
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.delivery_dispatch import CommunicationDispatch
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import LISTS_DOMAIN, PORTAL_OPEN
from dotmac_kernel.models import Party, PortalAccess, Tenant
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party import directory
from dotmac_portal.settings import OWN_SHOWN
from dotmac_staff_workspace.access import people
from sqlalchemy import Connection, delete, select, text

from alembic.migration import MigrationContext
from alembic.operations import Operations
from app.example.main import app
from tests.scenarios.browser import browsers
from tests.scenarios.contractor_sign_in import contractor_signed_in
from tests.scenarios.journey import Held
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.portal_open import (
    opens_the_customer_portal,
    shuts_the_customer_portal,
    switches,
)
from tests.scenarios.portal_signin import invited_and_signed_in
from tests.scenarios.reseller_sign_in import reseller_signed_in
from tests.scenarios.staff_browser import signs_in

_ROW = "WHERE tenant_id IS NULL AND domain = 'lists' AND key = :k"
DESK = ("desk", "agent")
CUSTOMERS = "/portal/login"
OTHERS = ("/reseller/login", "/installer/login")


def _platform_says(connection: Connection, key: str, value: str) -> None:
    """The row an earlier start stored for the platform."""
    connection.execute(
        text(f"DELETE FROM public.domain_settings {_ROW}"),  # noqa: S608
        {"k": key},
    )
    connection.execute(
        text(
            "INSERT INTO public.domain_settings (id, tenant_id, scope_kind, "
            "domain, key, value_type, value_text) VALUES (gen_random_uuid(), "
            "NULL, 'platform', 'lists', :k, 'boolean', :v)"
        ),
        {"k": key, "v": value},
    )


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def own_address(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("BRAND_APP_URL", "https://walk.example.org")
    reset_brand_cache()
    yield
    reset_brand_cache()


def test_a_portal_answers_only_while_it_is_open(cast: Cast) -> None:
    with browsers(cast) as another:

        def found(path: str) -> int:
            return int(another().client.get(path).status_code)

        assert [found(path) for path in (CUSTOMERS, *OTHERS)] == [404, 404, 404]
        opens_the_customer_portal(cast)
        assert found(CUSTOMERS) == 200
        assert [found(path) for path in OTHERS] == [404, 404]
        shuts_the_customer_portal(cast)
        assert found(CUSTOMERS) == 404


def test_the_step_keeps_a_portal_in_use_open(cast: Cast) -> None:
    step = import_module(
        "dotmac_kernel.migrations.versions.20261227_0078_customer_portal_kept"
    )
    party = cast.person("portal customer")
    key = PORTAL_OPEN["customer"].key

    def after_the_step(platform: str | None = None) -> str | None:
        """What the organisation has chosen once the step ran; undone again."""
        with cast.admin.connect() as connection:
            transaction = connection.begin()
            if platform is not None:
                _platform_says(connection, key, platform)
            with Operations.context(MigrationContext.configure(connection)):
                step.upgrade()
            chosen = connection.execute(
                text(
                    "SELECT value_text FROM public.domain_settings "
                    "WHERE tenant_id = :t AND domain = 'lists' AND key = :k"
                ),
                {"t": cast.organisation, "k": key},
            ).scalar_one_or_none()
            if platform is not None:
                left = connection.execute(
                    text(f"SELECT value_text FROM public.domain_settings {_ROW}"),  # noqa: S608
                    {"k": key},
                ).scalar_one_or_none()
                assert left == (None if platform == "true" else "false")
            transaction.rollback()
        return None if chosen is None else str(chosen)

    assert after_the_step() is None, "nobody can sign in: it stays shut"
    assert after_the_step("true") is None, "the stored default no longer opens it"
    with tenant_session(cast.engine, cast.organisation) as db:
        db.add(
            PortalAccess(
                tenant_id=cast.organisation,
                party_id=party,
                audience="customer",
                email="kept@example.com",
                is_active=True,
            )
        )
    assert after_the_step() == "true"
    assert after_the_step("true") == "true"
    assert after_the_step("false") is None, "shut by the platform: nothing written"
    with tenant_session(cast.engine, cast.organisation) as db:
        upsert_by_key(db, LISTS_DOMAIN, key, False, tenant_id=cast.organisation)
    assert after_the_step() == "false", "a chosen shut stays shut"
    with tenant_session(cast.engine, cast.organisation) as db:
        db.execute(delete(PortalAccess).where(PortalAccess.party_id == party))
        upsert_by_key(db, LISTS_DOMAIN, key, True, tenant_id=cast.organisation)
    assert after_the_step("true") == "true", "a chosen open stays open"


def test_shutting_the_portal_ends_an_open_visit(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    address = f"visitor-{held.run[:8]}@example.com"
    with cast.acting(*DESK) as ctx:
        account = run_action(
            ctx,
            LIST_SPEC,
            "create",
            "",
            {
                "kind": "person",
                "category": next(iter(CustomerCategory)).value,
                "first_name": "Made-up",
                "last_name": f"Visitor {held.run[:8]}",
                "phone": f"0800{int(held.run[:6], 16):08d}"[:11],
                "email": address,
            },
            None,
            key=f"walk:{held.run}:customer",
        ).record_id
    home = app.url_path_for("web:customer_portal:portal_customer:customer:home")
    with mail_server(cast, database) as mail, browsers(cast) as another:
        customer = another()
        invited_and_signed_in(
            cast, held, customer, mail, DESK, UUID(str(account)), address
        )
        assert customer.client.get(home).status_code == 200
        shuts_the_customer_portal(cast)
        assert customer.client.get(home).status_code == 404


def test_an_address_changed_on_a_shut_portal_mails_no_link(cast: Cast) -> None:
    shuts_the_customer_portal(cast)
    party = cast.person("moved customer")
    held = Held()
    old, new = (f"{word}-{held.run[:8]}@example.com" for word in ("old", "new"))
    with cast.acting(*DESK) as ctx:
        directory.record_own_confirmation(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            party_id=party,
            channel="email",
            value=new,
        )
        access = PortalAccess(
            tenant_id=ctx.tenant_id,
            party_id=party,
            audience="customer",
            email=old,
            is_active=True,
        )
        ctx.db.add(access)
        ctx.db.flush()
        held_back = people.change_portal_address(
            ctx.db,
            ctx.db.get(Tenant, ctx.tenant_id),
            ctx.db.get(Party, UUID(ctx.actor_id)),
            access.id,
            email=new,
            sign_in_url="https://walk.example.org/portal/login",
        )
        assert held_back and access.email == new
        assert not ctx.db.scalars(
            select(CommunicationDispatch.dispatch_id).where(
                CommunicationDispatch.address == new,
                CommunicationDispatch.template_provenance == "kernel:portal_link",
            )
        ).all(), "a link to a shut portal"


def test_the_contractor_and_reseller_portals_are_entered_and_shut(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    switches(cast, PORTAL_OPEN["installer"], True)
    with browsers(cast) as another:
        contractor, partner = another(), another()
        contractor_signed_in(cast, database, held, key, browser=contractor)
        reseller_signed_in(cast, database, held, key, partner)
        for audience, person in (("installer", contractor), ("reseller", partner)):
            account = f"/{audience}/account"
            with cast.app_key():
                assert person.client.get(account).status_code == 200, account
            switches(cast, PORTAL_OPEN[audience], False)
            with cast.app_key():
                assert person.client.get(account).status_code == 404, account


def test_my_records_switched_off_is_gone_from_page_and_menu(
    cast: Cast, own_address: None
) -> None:
    held = Held()
    mine = app.url_path_for("web:staff_admin:portal:own:home")
    entry = f'{mine}"'
    with browsers(cast) as another:
        office = another()
        signs_in(cast, held, office, f"own reader {held.run[:12]}", "agent")
        assert office.client.get(mine).status_code == 200
        assert entry in office.open("/admin/account").text
        switches(cast, OWN_SHOWN, False)
        assert office.client.get(mine).status_code == 404
        assert entry not in office.open("/admin/account").text
        switches(cast, OWN_SHOWN, True)
        assert office.client.get(mine).status_code == 200
        assert entry in office.open("/admin/account").text
