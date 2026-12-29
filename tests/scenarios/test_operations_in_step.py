"""Operations kept in step: a project and its work order go out, the other
application takes them, buys for the project, and the purchase comes back under
it. Written new, not run.

Both applications are this one: the sending half and the receiving half each
take their own part. What travels between them is written out here from what
the sending half says, under the other side's ids.

Stand-ins: the other application's lists (its stock among them), served on this
computer to the real feed connector, and its reader in this process; the secrets
keys are hashed and sealed with are made up; the list jobs are started by the
walk. A supplier is added as the picker's "new company" adds one.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID

import pytest
from dotmac_inventory.models import OtherStock
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.commands import refused_saying, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party.directory import NewCompany, make_company
from dotmac_procurement import order_share
from dotmac_procurement.approvals_link import ASKED
from dotmac_procurement.models import OrderShare, TheirOrder
from dotmac_projects import project_share
from dotmac_projects.models import Project, ProjectShare
from dotmac_projects.project_offers import ProjectOffer
from dotmac_work_orders import visit_share
from dotmac_work_orders.models import TheirVisit, VisitShare, WorkOrder
from sqlalchemy import select, update

from tests.scenarios.books import open_books
from tests.scenarios.company import approved_by
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.other_app import (
    connection_key,
    hashing_keys,
    keeping,
    reading,
    sealing,
)
from tests.scenarios.people import Cast, sees

_BOSS = ("first administrator", "staff")
_PLANNER = ("planner", "planner")
_BUYER = ("buyer", "purchasing")
_HEAD = ("finance head", "head_of_finance")
_STORE = ("storekeeper", "stores")
#: The id the other application knows the project by.
_THEIRS = "s-1"
#: The name its lists are read under (``other_app``).
_OTHER = "made_up_sub"
_NEVER = ("title", "name", "customer", "address", "supplier", "price", "amount")
#: One row of the other application's stock list, in the sender's field names.
_THEIR_LEVEL = {
    "kind": "level",
    "sku": "RT-1",
    "name": "Made-up router",
    "unit": "each",
    "category": "Routers",
    "place_code": "MAIN",
    "place_name": "Main store",
    "serial_number": None,
    "stocked": True,
    "serial_tracked": False,
    "free": True,
    "active": True,
    "quantity": "3",
    "as_at": None,
}


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    with sealing(made), hashing_keys():
        yield made
    made.close()


@pytest.mark.journey("J77")
def test_operations_are_kept_in_step(cast: Cast) -> None:
    held, visits, orders, stock = Held(), Held(), Held(), Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date().isoformat()
    number = f"EXT-{held.run[:6]}"
    with cast.acting(*_BOSS) as ctx:
        open_books(ctx, held, f"{key}:books")

    # 1. the sending half: its own project and a work order for it
    with cast.acting(*_PLANNER) as ctx:
        make(
            ctx,
            held,
            f"{key}:own",
            "own",
            "project",
            given={"name": "Mast at the estate"},
        )
        make(
            ctx,
            held,
            f"{key}:visit",
            "visit",
            "visit",
            given={
                "title": "Climb at the house of a made-up person",
                "project_id": held.ids["own"],
                "warehouse_id": "",
            },
        )
    cast.run_job("projects", "project_share")
    cast.run_job("work_orders", "visit_share")
    # nothing changed, so the job writes nothing
    own_row = (ProjectShare, ProjectShare.id == UUID(held.ids["own"]))
    own_told = _told(cast, *own_row)
    cast.run_job("projects", "project_share")
    assert _told(cast, *own_row) == own_told
    visit_row = (VisitShare, VisitShare.id == UUID(held.ids["visit"]))
    visit_told = _told(cast, *visit_row)
    cast.run_job("work_orders", "visit_share")
    assert _told(cast, *visit_row) == visit_told

    # 2. the receiving half takes the other side's project
    with keeping(cast, held, "projects", "projects") as (theirs, read):
        theirs.publish(
            (
                _THEIRS,
                1,
                {
                    "number": number,
                    "name": "Mast at the estate",
                    "status": "active",
                    "starts_on": today,
                    "due_on": today,
                    "completed_on": None,
                },
            )
        )
        read()
    with cast.acting(*_PLANNER) as ctx:
        offer = ctx.db.scalars(
            select(ProjectOffer).where(ProjectOffer.tenant_id == ctx.tenant_id)
        ).one()
        held.ids["offer"] = str(offer.id)
        act(ctx, held, f"{key}:accept", "offer", "project_offer", "take_new")
        ctx.db.expire_all()
        held.ids["project"] = str(
            ctx.db.scalars(
                select(Project.id).where(
                    Project.tenant_id == ctx.tenant_id, Project.code == number
                )
            ).one()
        )

    # 3. it buys for that project: ordered, approved, received
    cast.hired(*_HEAD)
    approved_by(cast, ASKED["purchase_order"].process, "head_of_finance")
    with cast.acting(*_BUYER) as ctx:
        company = NewCompany(f"Made-up Supplies {held.run[:8]}", confirmed_new=True)
        supplier = str(
            make_company(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                can=ctx.can,
                actor=UUID(ctx.actor_id),
                company=company,
            )
        )
        make(
            ctx,
            held,
            f"{key}:order",
            "order",
            "purchase_order",
            given={
                "supplier_party_id": supplier,
                "ordered_on": today,
                "currency_code": "NGN",
                "project_id": held.ids["project"],
            },
            lines={
                "purchase_order_line": [
                    {
                        "description": "Climbing gear",
                        "quantity_ordered": "1",
                        "unit": "each",
                        "unit_price": "50.00",
                    }
                ]
            },
        )
        _step(ctx, held, key, "purchase_order", "order", "submit")
    with cast.acting(*_HEAD) as ctx:
        _step(ctx, held, key, "purchase_order", "order", "approve")
    cast.run_job("procurement", "order_share")
    order_row = (OrderShare, OrderShare.order_id == UUID(held.ids["order"]))
    order_told = _told(cast, *order_row)
    cast.run_job("procurement", "order_share")
    assert _told(cast, *order_row) == order_told

    read_key = connection_key(
        cast,
        held,
        f"{key}:key",
        project_share.READ_SCOPE,
        visit_share.READ_SCOPE,
    )
    with reading(cast, project_share.RESOURCE, read_key) as other:
        sent = other.changes()
        assert [row["name"] for row in sent] == ["Mast at the estate"], (
            "a received project was published again"
        )
    with reading(cast, visit_share.RESOURCE, read_key) as other:
        (work,) = other.changes()
    assert work["project"] == held.ids["own"]
    assert not [field for field in work for no in _NEVER if no in field]
    assert "made-up person" not in str(work)
    # the orders are one application's: a key that names none can't be made
    with refused_saying("Choose the application these rights are read by"):
        connection_key(cast, Held(), f"{key}:nobody", order_share.READ_SCOPE)
    order_key = connection_key(
        cast,
        orders,
        f"{key}:orders",
        order_share.READ_SCOPE,
        application=_OTHER,
    )
    with reading(cast, order_share.RESOURCE, order_key) as other:
        (bought,) = other.changes()
        assert bought["project"] == _THEIRS and bought["status"] == "approved"
        assert not [field for field in bought for no in _NEVER if no in field]

        with cast.acting(*_STORE) as ctx:
            line = kind("purchase_order_line").model
            ordered = ctx.db.scalars(
                select(line.id).where(line.tenant_id == ctx.tenant_id)
            ).one()
            make(
                ctx,
                held,
                f"{key}:receipt",
                "receipt",
                "goods_receipt",
                given={
                    "purchase_order": held.ids["order"],
                    "received_on": today,
                    "warehouse_id": "",
                },
                lines={
                    "goods_receipt_line": [
                        {"order_line": str(ordered), "received": "1", "refused": "0"}
                    ]
                },
            )
            _step(ctx, held, key, "goods_receipt", "receipt", "accept")
        cast.run_job("procurement", "order_share")
        (received,) = other.changes()
        assert received["status"] == "received"
        assert _told(cast, *order_row) == (order_told[0] + 1, None)

    # 4. the work order arrives under the project taken above
    with keeping(cast, visits, "work_orders", "their_work_orders") as (theirs, read):
        theirs.publish((held.ids["visit"], 1, {**work, "project": _THEIRS}))
        read()
    with cast.acting(*_PLANNER) as ctx:
        row = ctx.db.scalars(
            select(TheirVisit).where(TheirVisit.tenant_id == ctx.tenant_id)
        ).one()
        sees(ctx, "their_visit", str(row.id))
        assert str(row.project_id) == held.ids["project"]
        assert row.number == work["number"]

    # 5. the purchase comes back under the sending half's own project
    with keeping(cast, orders, "purchase_orders", "their_purchasing") as (theirs, read):
        theirs.publish((held.ids["order"], 2, {**received, "project": held.ids["own"]}))
        read()
    with cast.acting(*_PLANNER) as ctx:
        bought_here = ctx.db.scalars(
            select(TheirOrder).where(TheirOrder.tenant_id == ctx.tenant_id)
        ).one()
        sees(ctx, "their_order", str(bought_here.id))
        assert str(bought_here.project_id) == held.ids["own"]
        assert bought_here.their_status == "received"

    # 6. a changed row gets a new version; one that's brought back isn't gone
    visit = (WorkOrder, UUID(held.ids["visit"]))
    version, _ = _told(cast, *visit_row)
    # STAND-IN: the visit's own columns are written directly
    _write(cast, *visit, work_type="made_up_sort")
    cast.run_job("work_orders", "visit_share")
    assert _told(cast, *visit_row) == (version + 1, None)
    _write(cast, *visit, active=False)
    cast.run_job("work_orders", "visit_share")
    assert _told(cast, *visit_row)[1] is not None
    _write(cast, *visit, active=True)
    cast.run_job("work_orders", "visit_share")
    assert _told(cast, *visit_row)[1] is None
    own = (Project, UUID(held.ids["own"]))
    version, _ = _told(cast, *own_row)
    # STAND-IN: the project's own columns are written directly
    _write(cast, *own, name="Mast at the estate, renamed")
    cast.run_job("projects", "project_share")
    assert _told(cast, *own_row) == (version + 1, None)
    _write(cast, *own, is_active=False)
    cast.run_job("projects", "project_share")
    assert _told(cast, *own_row)[1] is not None
    _write(cast, *own, is_active=True)
    cast.run_job("projects", "project_share")
    assert _told(cast, *own_row)[1] is None
    # STAND-IN: the integrator says no project is the other application's
    with pytest.MonkeyPatch.context() as unmatched:
        unmatched.setattr(order_share, "_MATCHES", [])
        cast.run_job("procurement", "order_share")
    assert _told(cast, *order_row)[1] is not None
    cast.run_job("procurement", "order_share")
    assert _told(cast, *order_row)[1] is None

    # 7. the other application's stock is read here and seen by the storekeeper
    with keeping(cast, stock, "stock", "other_stock") as (theirs, read):
        theirs.publish(("level-1", 1, _THEIR_LEVEL))
        read()
    with cast.acting(*_STORE) as ctx:
        kept = ctx.db.scalars(
            select(OtherStock).where(OtherStock.tenant_id == ctx.tenant_id)
        ).one()
        assert (kept.name, kept.quantity) == ("Made-up router", 3)
        sees(ctx, "other_stock", str(kept.id))


def _told(cast: Cast, model, which) -> tuple:  # type: ignore[no-untyped-def]
    """The one row told: its version and since when it is gone."""
    with tenant_session(cast.engine, cast.organisation) as db:
        row = db.execute(select(model.version, model.deleted_at).where(which)).one()
    return tuple(row)


def _write(cast: Cast, model, record_id: UUID, **values) -> None:  # type: ignore[no-untyped-def]
    with tenant_session(cast.engine, cast.organisation) as db:
        db.execute(update(model).where(model.id == record_id).values(**values))


def _step(ctx, held: Held, key: str, code: str, name: str, action: str) -> None:  # type: ignore[no-untyped-def]
    sees(ctx, code, held.ids[name])
    carry_out(
        ctx,
        kind(code).model,
        action,
        UUID(held.ids[name]),
        key=f"{key}:{name}:{action}",
    )
