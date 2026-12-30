"""A customer follows the work done for them: closed until the company switches
it on and the project is marked, then the project and its stages under the name
written for them, and nobody else's. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from dotmac_customers.models import CustomerAccount
from dotmac_files.access import mark_file_for, may_see_file_as
from dotmac_files.contracts import PreparedFile
from dotmac_files.links import attach_file
from dotmac_files.service import stage_file
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import QueryRefused
from dotmac_kernel.doctype_resource import loaded_kinds
from dotmac_kernel.lists import FIELD_ERROR_WORDS, FieldErrors, ListContext
from dotmac_kernel.outside_switches import customer_switches
from dotmac_kernel.record_comments import CommentsRoad, record_comments_road
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_projects.models import Project
from dotmac_projects.records import change_project
from dotmac_projects.settings import CUSTOMERS_SEE, SHOW_SOLD
from dotmac_projects.sold import line_sold as project_for_line
from dotmac_sales.models import Quote, SalesOrder
from dotmac_services.models import ServiceInstance
from dotmac_work_orders.models import WorkOrder
from dotmac_work_orders.settings import SOLD_ITEMS_NEEDING_A_VISIT
from dotmac_work_orders.sold import line_sold as visit_for_line
from sqlalchemy import select

from tests.scenarios.books import open_books
from tests.scenarios.equipment import sends_to
from tests.scenarios.internet_service import _internet_plan
from tests.scenarios.journey import Held, Missing, carry_out, gap, make
from tests.scenarios.people import Cast, pressable, seen, sees
from tests.scenarios.quoted import (
    SOLD,
    order_is_paid,
    quoted,
    sale_starts_the_service,
)
from tests.scenarios.relaying import relay
from tests.scenarios.roles import DISPATCH, NETWORK, OFFICE, OPEN_CUSTOMER, SETUP
from tests.scenarios.running import paying_customer
from tests.scenarios.selling import _account, _tax_code, _terms, new_customer
from tests.scenarios.test_installation_project import PROJECTS

FOR_THEM = "Your new line"
STAFFS = "Staff name, job 7"
KIND = "projects.project"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _found(ctx: ListContext, code: str, record_id: str) -> dict[str, object] | None:
    return seen(ctx, code, record_id)


def _marked_for_them(ctx: ListContext, project: UUID) -> UUID:
    """A file and a comment staff add to the project and show to the customer."""
    scope, file_id = TenantScope(ctx.tenant_id), uuid4()
    stage_file(
        ctx.db,
        prepared=PreparedFile(
            id=file_id,
            scope=scope,
            provider_code="walk",
            storage_key=f"walk/{file_id}",
            original_filename="plan.pdf",
            size_bytes=10,
            declared_media_type="application/pdf",
            detected_media_type="application/pdf",
            checksum_sha256="sha256:" + "0" * 64,
            uploaded_by=UUID(ctx.actor_id),
        ),
    )
    attach_file(
        ctx.db,
        scope=scope,
        file_id=file_id,
        record_type=KIND,
        record_id=project,
        now=ctx.now,
    )
    mark_file_for(
        ctx.db,
        scope=scope,
        record_type=KIND,
        record_id=project,
        file_id=file_id,
        audiences={"customer"},
        actor_id=ctx.actor_id,
    )
    _comments().add(ctx, KIND, project, "Made-up note", ["customer"])
    return file_id


def _comments() -> CommentsRoad:
    road = record_comments_road()
    assert road is not None
    return road


def _reads(ctx: ListContext, project: UUID, file_id: UUID) -> tuple[bool, bool]:
    """Whether they get the file and the comment by their typed addresses."""
    seen = may_see_file_as(ctx, record_type=KIND, record_id=project, file_id=file_id)
    return seen, bool(_comments().listed(ctx, KIND, project, "customer"))


def _the_marks_go_with_the_customer(cast: Cast, held: Held, party: UUID) -> None:
    project = UUID(held.ids["shown"])
    with cast.staff("projects", PROJECTS) as ctx:
        file_id = _marked_for_them(ctx, project)
    with cast.outside("customer", party) as ctx:
        assert _reads(ctx, project, file_id) == (True, True)
    after = cast.person("the next customer")
    with cast.staff("projects", PROJECTS) as ctx:
        change_project(ctx, project, {"customer_id": after})
    # marked again, so only the withdrawn marks keep the two from the next one
    with cast.staff("projects", PROJECTS) as ctx:
        change_project(ctx, project, {"customer_sees": True, "customer_name": FOR_THEM})
    with cast.outside("customer", after) as ctx:
        sees(ctx, "project", held.ids["shown"])
        assert _reads(ctx, project, file_id) == (False, False)
    with cast.outside("customer", party) as ctx:
        assert _found(ctx, "project", held.ids["shown"]) is None
        assert not may_see_file_as(
            ctx, record_type=KIND, record_id=project, file_id=file_id
        )


@pytest.mark.journey("J48")
def test_a_customer_follows_their_project(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    paying_customer(cast, held, key)
    today = datetime.now(UTC).date().isoformat()
    with cast.staff("projects", PROJECTS) as ctx:
        account = ctx.db.get(CustomerAccount, UUID(held.ids["customer"]))
        party = account.party_id
    theirs = {"customer_id": str(party), "name": STAFFS}
    marked = {"customer_sees": "true", "customer_name": FOR_THEM}
    # marked needs a name for them
    with (
        pytest.raises(FieldErrors) as said,
        cast.staff("projects", PROJECTS) as ctx,
    ):
        make(
            ctx,
            held,
            f"{key}:nameless",
            "nameless",
            "project",
            given={**theirs, "code": f"N{held.run[:6]}", "customer_sees": "true"},
        )
    assert set(said.value.errors) == {"customer_name"}
    assert said.value.errors["customer_name"].word == FIELD_ERROR_WORDS["needed"]
    for name, code, mark in (("shown", "S", marked), ("unmarked", "U", {})):
        with cast.staff("projects", PROJECTS) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "project",
                given={**theirs, **mark, "code": f"{code}{held.run[:6]}"},
            )
        with cast.staff("projects", PROJECTS) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}:stage",
                f"{name} stage",
                "milestone",
                given={
                    "project_id": held.ids[name],
                    "name": "Cable laid",
                    "due_on": today,
                },
            )

    with (
        pytest.raises(QueryRefused),  # switched off
        cast.outside("customer", party) as ctx,
    ):
        _found(ctx, "project", held.ids["shown"])
    cast.switch_on(CUSTOMERS_SEE)
    with cast.outside("customer", party) as ctx:
        sees(ctx, "project", held.ids["shown"])
        sees(ctx, "milestone", held.ids["shown stage"])
        row = _found(ctx, "project", held.ids["shown"])
        assert row is not None
        assert FOR_THEM in row.values(), row
        assert STAFFS not in row.values(), "staff's own name is shown"
        assert _found(ctx, "project", held.ids["unmarked"]) is None
        assert _found(ctx, "milestone", held.ids["unmarked stage"]) is None
    with cast.outside("customer", cast.person("another customer")) as ctx:
        assert _found(ctx, "project", held.ids["shown"]) is None
        assert _found(ctx, "milestone", held.ids["shown stage"]) is None
    _the_marks_go_with_the_customer(cast, held, party)
    raise Missing(
        "a customer follows their project, not fully played:\n"
        + "\n".join(
            (gap("portal", "the people of a company see nothing of its projects"),)
        )
    )


def _customer_with_email(ctx: ListContext, held: Held, key: str) -> None:
    opened = new_customer(
        ctx, "Walk", f"Buyer {held.run[:8]}", email=f"buyer-{held.run[:8]}@example.com"
    )
    held.ids["customer"] = str(opened.account.id)


@pytest.mark.journey("J48")
def test_a_customer_follows_what_they_bought(cast: Cast) -> None:
    """The quote they accept, the project, the visit and the service: the sold
    line starts them, and no service order is made."""
    held = Held()
    key = f"walk:{held.run}"
    for name, rights, step in (
        ("books", SETUP, open_books),
        ("terms", SETUP, _terms),
        ("plan", SETUP | {"subscriptions.plan_family.write"}, _internet_plan),
        ("tax", SETUP, _tax_code),
        # with an e-mail address: a quote can't be sent to nobody
        ("customer", OFFICE | set(OPEN_CUSTOMER), _customer_with_email),
        ("account", OFFICE, _account),
    ):
        with cast.staff(f"walk {name}", rights) as ctx:
            step(ctx, held, f"{key}:{name}")
    with cast.staff("walk customer", OFFICE) as ctx:
        party = ctx.db.get(CustomerAccount, UUID(held.ids["customer"])).party_id

    # the company: a plan that starts a project and needs a visit; both views of
    # the portal that start off are switched on, and accepting quotes there
    with cast.acting("the planner", "planner") as ctx:
        make(
            ctx,
            held,
            f"{key}:type",
            "type",
            "project_type",
            given={"name": f"Installation {held.run[:8]}"},
        )
        make(
            ctx,
            held,
            f"{key}:template",
            "template",
            "project_template",
            given={
                "code": f"T{held.run[:6]}",
                "name": "Installation",
                "project_type_id": held.ids["type"],
                "sold_ref": held.ids["plan"],
            },
        )
    cast.switch_on(SHOW_SOLD)
    cast.switch_on(CUSTOMERS_SEE)
    for spec, rights in customer_switches(tuple(loaded_kinds())):
        if any(right.startswith("sales.quote.") for right in rights):
            cast.switch_on(spec)
    with tenant_session(cast.engine, cast.organisation) as db:
        upsert_by_key(
            db,
            SOLD_ITEMS_NEEDING_A_VISIT.domain,
            SOLD_ITEMS_NEEDING_A_VISIT.key,
            held.ids["plan"],
            tenant_id=cast.organisation,
        )

    # the quote: staff write it, the customer accepts it in the portal
    quoted(cast, held, key, held.ids["customer"])
    quote = UUID(held.ids["quote"])
    with cast.acting("the seller", "sales") as ctx:
        carry_out(ctx, Quote, "send", quote, key=f"{key}:send")
    with cast.outside("customer", party) as ctx:
        sees(ctx, "quote", quote)
        assert "agree" in pressable(ctx, "quote", quote)
        carry_out(ctx, Quote, "agree", quote, key=f"{key}:agree")

    # what the sale starts, each by its own handler
    with cast.acting("the seller", "sales") as ctx:
        held.ids["order"] = str(
            ctx.db.scalars(
                select(SalesOrder.id).where(SalesOrder.quote_id == quote)
            ).one()
        )
    order_is_paid(cast, held, key)
    sale_starts_the_service(cast, held)
    relay(cast, SOLD, visit_for_line)
    relay(cast, SOLD, project_for_line)
    with cast.staff("walk dispatch", DISPATCH) as ctx:
        visit = ctx.db.scalars(
            select(WorkOrder.id).where(WorkOrder.order_line_id.is_not(None))
        ).one()
    installer = cast.contractor("installer")
    start = datetime.now(UTC) + timedelta(days=1)
    with cast.staff("walk dispatch", DISPATCH) as ctx:
        carry_out(
            ctx,
            WorkOrder,
            "plan",
            visit,
            key=f"{key}:planned",
            values={
                "installer": str(installer),
                "scheduled_start": start.isoformat(),
                "scheduled_end": (start + timedelta(hours=2)).isoformat(),
            },
        )
    sends_to(cast, held, key, "radius-1")
    cast.run_job("services", "run_services")
    with cast.staff("walk network", NETWORK | {"services.service.read"}) as ctx:
        service = ctx.db.scalars(
            select(ServiceInstance.id).where(
                ServiceInstance.subscription_id == UUID(held.ids["subscription"])
            )
        ).one()

    # the project: the sale gives it its type's name, but no customer (the
    # handler reads the account's id as a person), so staff choose them
    with cast.staff("projects", PROJECTS) as ctx:
        project = ctx.db.scalars(
            select(Project).where(Project.order_line_id.is_not(None))
        ).one()
        held.ids["project"] = str(project.id)
        named, name = project.customer_id, project.customer_name
    assert name == f"Installation {held.run[:8]}", "not under its type's name"
    if named is None:
        with cast.staff("projects", PROJECTS) as ctx:
            change_project(ctx, UUID(held.ids["project"]), {"customer_id": party})
        with cast.staff("projects", PROJECTS) as ctx:
            change_project(
                ctx,
                UUID(held.ids["project"]),
                {"customer_sees": True, "customer_name": name},
            )

    with cast.outside("customer", party) as ctx:
        sees(ctx, "quote", quote)
        sees(ctx, "project", held.ids["project"])
        sees(ctx, "visit", visit)
        sees(ctx, "service", service)
    raise Missing(
        "a customer follows their installation, not fully played:\n"
        + gap(
            "projects",
            "the project a sale makes names no customer (dotmac_projects/sold.py "
            "reads the account's id as a person): nothing shows in the portal "
            "until staff choose them",
        )
    )
