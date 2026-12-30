"""A vehicle: entered, its kilometres read, in for maintenance and back; its
papers, service and fuel kept; what a supplier bills for it stands on it; the
ending paper and the service due are told of. It is booked, taken out and
brought back, and an accident is followed to its end. Where it is:
test_vehicle_positions.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_assets.models import VehiclePaper
from dotmac_assets.reminders import PAPER_ENDING, SERVICE_DUE
from dotmac_assets.vehicle_costs import vehicle_costs
from dotmac_kernel.testing.kind_conformance import World
from dotmac_template_studio.models import NoticeMessage
from dotmac_template_studio.notice_service import Rule, save_rule
from dotmac_template_studio.notices import installed_channels
from sqlalchemy import select

from tests.scenarios import roles
from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.named_for_notices import named_for, queued_to
from tests.scenarios.people import Cast, balance, pressable
from tests.scenarios.roles import BILL_CLERK, SETUP
from tests.scenarios.supplying import new_supplier

RIGHTS = frozenset(
    {
        "assets.vehicle.read",
        "assets.vehicle.change",
        "assets.vehicle.mileage",
        "assets.vehicle.status",
    }
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E44")
def test_a_vehicle_is_looked_after(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("fleet", RIGHTS) as ctx:
        make(
            ctx,
            held,
            f"{key}:car",
            "car",
            "vehicle",
            given={
                "code": f"V{held.run[:6]}",
                "make": "Made",
                "model": "Up",
                "year": "2024",
                "asset_id": "",
                "driver_id": "",
            },
        )
    with cast.staff("fleet", RIGHTS) as ctx:
        read = {
            "set_odometer_km": "1200",
            "set_odometer_read_on": ctx.now.date().isoformat(),
        }
        act(ctx, held, f"{key}:km", "car", "vehicle", "record_mileage", values=read)
    with cast.staff("fleet", RIGHTS) as ctx:
        row = ctx.db.get(kind("vehicle").model, UUID(held.ids["car"]))
        assert row.odometer_km == 1200
        act(ctx, held, f"{key}:in", "car", "vehicle", "start_maintenance")
    with cast.staff("fleet", RIGHTS) as ctx:
        assert "start_maintenance" not in pressable(ctx, "vehicle", held.ids["car"])
        act(ctx, held, f"{key}:done", "car", "vehicle", "finish_maintenance")
    with cast.staff("fleet", RIGHTS) as ctx:
        assert "start_maintenance" in pressable(ctx, "vehicle", held.ids["car"])

    records = RIGHTS | {
        f"assets.{name}.{right}"
        for name in ("vehicle_paper", "vehicle_service", "vehicle_fuel")
        for right in ("read", "change")
    }
    with cast.staff("fleet", records) as ctx:
        day = ctx.now.date()
        car = held.ids["car"]
        for name, code, given in (
            (
                "paper",
                "vehicle_paper",
                {
                    "paper": "Insurance",
                    "number": f"P-{held.run[:6]}",
                    "valid_until": (day + timedelta(days=7)).isoformat(),
                },
            ),
            (
                "service",
                "vehicle_service",
                {
                    "summary": "Oil",
                    "done_on": str(day),
                    "next_on": str(day + timedelta(days=7)),
                },
            ),
            ("fuel", "vehicle_fuel", {"filled_on": str(day), "litres": "40"}),
        ):
            given = {"vehicle_id": car, **given}
            make(ctx, held, f"{key}:{name}", name, code, given=given)

    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    with cast.staff("setup", SETUP) as ctx:
        owed = open_account(ctx, held, "owed", "owed")
        spent = open_account(ctx, held, "expense", "cost")
    supplier = new_supplier(cast, held, f"{key}:supplier", "Made-up Garage")
    with cast.staff("bill clerk", frozenset(roles.TYPE_BILL)) as ctx:
        line = {
            "description": "Brakes",
            "billed": "1",
            "unit_price": "500.00",
            "tax": "",
            "expense_account": spent,
            "vehicle_id": held.ids["car"],
        }
        make(
            ctx,
            held,
            f"{key}:bill",
            "bill",
            "supplier_bill",
            given={"supplier": supplier, "liability_account": owed},
            lines={"supplier_bill_line": [line]},
        )
    with cast.staff("bill booker", frozenset(roles.BOOK_BILL)) as ctx:
        act(ctx, held, f"{key}:book", "bill", "supplier_bill", "book")
    reader = records | {"payables.supplier_bill.read"}
    with cast.staff("fleet", reader) as ctx:
        assert balance(ctx, spent) == Decimal("500.00"), "not in the books"
        said = {
            (line.who, line.text)
            for line in vehicle_costs(ctx, held.ids["car"], limit=20, offset=0)
        }
        assert ("All costs", "NGN 500.00") in said, said
        assert ("Fuel filled", "40.0 l") in said, said

    # whoever the administrator named is told that the insurance ends
    told = cast.hired("fleet manager", "admin")
    with cast.staff("setup", SETUP) as ctx:
        for notice in (PAPER_ENDING, SERVICE_DUE):
            save_rule(
                ctx.db,
                ctx.tenant_id,
                notice,
                Rule(
                    enabled=True,
                    channels={"email": notice.default_template_slug},
                    audiences=(),
                    roles=("admin",),
                ),
                channels=installed_channels(),
                actor_party_id=ctx.actor.id,
            )
    cast.run_job("assets", "assets.paper_reminders")
    with cast.staff("fleet", records) as ctx:
        messaged = set(
            ctx.db.execute(
                select(NoticeMessage.notice_code, NoticeMessage.party_id).where(
                    NoticeMessage.tenant_id == ctx.tenant_id
                )
            ).tuples()
        )
        for notice in (PAPER_ENDING, SERVICE_DUE):
            assert (notice.code, told) in messaged, f"nobody told: {notice.label}"


@pytest.mark.journey("E44")
def test_a_vehicle_is_booked_and_has_an_accident(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    borrower = cast.hired("borrower", "staff")
    fleet = RIGHTS | {
        f"assets.{name}.{right}"
        for name in ("vehicle_booking", "vehicle_incident")
        for right in ("read", "change")
    }
    fleet |= {"assets.vehicle_booking.approve"}
    with cast.staff("fleet", fleet) as ctx:
        make(
            ctx,
            held,
            f"{key}:car",
            "car",
            "vehicle",
            given={
                "code": f"V{held.run[:6]}",
                "make": "Made",
                "model": "Up",
                "year": "2024",
                "asset_id": "",
                "driver_id": "",
            },
        )

    def press(name: str, code: str, action: str, **values: str) -> str:
        with cast.staff("fleet", fleet) as ctx:
            act(
                ctx,
                held,
                f"{key}:{name}:{action}",
                name,
                code,
                action,
                values=values or None,
            )
        with cast.staff("fleet", fleet) as ctx:
            row = ctx.db.get(kind(code).model, UUID(held.ids[name]))
            return str(row.status.value)

    with cast.staff("fleet", fleet) as ctx:
        starts = ctx.now + timedelta(days=2)
        make(
            ctx,
            held,
            f"{key}:booking",
            "booking",
            "vehicle_booking",
            given={
                "vehicle_id": held.ids["car"],
                "person_id": str(borrower),
                "starts_at": starts.strftime("%Y-%m-%dT%H:%M"),
                "ends_at": (starts + timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M"),
                "purpose": "Site visit",
            },
        )
    assert press("booking", "vehicle_booking", "approve") == "approved"
    assert press("booking", "vehicle_booking", "take_out") == "out"
    back = press("booking", "vehicle_booking", "bring_back", set_end_km="80")
    assert back == "returned"
    with cast.staff("fleet", fleet) as ctx:
        car = ctx.db.get(kind("vehicle").model, UUID(held.ids["car"]))
        assert car.odometer_km == 80, "the kilometres did not come back with it"

    with cast.staff("fleet", fleet) as ctx:
        make(
            ctx,
            held,
            f"{key}:accident",
            "accident",
            "vehicle_incident",
            given={
                "vehicle_id": held.ids["car"],
                "what": "accident",
                "severity": "minor",
                "happened_on": ctx.now.date().isoformat(),
                "description": "A dented door",
                "reported_by_id": str(borrower),
                "driver_id": str(borrower),
            },
        )
    kept = "vehicle_incident"
    assert press("accident", kept, "investigate") == "investigating"
    filed = press("accident", kept, "file_claim", set_claim_number="C-1")
    assert filed == "insurance_filed"
    press(
        "accident",
        kept,
        "record_costs",
        set_currency_code="NGN",
        set_actual_repair="200.00",
        why="The workshop's figure",
    )
    assert press("accident", kept, "resolve", set_resolution="Repaired") == "resolved"
    assert press("accident", kept, "close") == "closed"


def test_a_paper_falls_due_and_a_cost_reaches_the_books_once(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("fleet", RIGHTS) as ctx:
        make(
            ctx,
            held,
            f"{key}:car",
            "car",
            "vehicle",
            given={
                "code": f"V{held.run[:6]}",
                "make": "Made",
                "model": "Up",
                "year": "2024",
                "asset_id": "",
                "driver_id": "",
            },
        )
        car = UUID(held.ids["car"])
        today = ctx.now.date()
        ctx.db.add(
            VehiclePaper(
                tenant_id=ctx.tenant_id,
                vehicle_id=car,
                paper="Insurance",
                number="P-1",
                valid_until=today + timedelta(days=7),
            )
        )
        ctx.db.flush()
        paper = ctx.db.scalars(
            select(VehiclePaper.id).where(
                VehiclePaper.tenant_id == ctx.tenant_id,
                VehiclePaper.vehicle_id == car,
            )
        ).one()
    reader = named_for(cast, held, key, PAPER_ENDING.code)
    with cast.app_key():
        cast.run_job("assets", "assets.paper_reminders")
    sent = queued_to(cast, reader, PAPER_ENDING.code, f"assets.paper:{paper}:")
    assert sent == 1, "a paper about to end is nobody's to know"

    # what was spent stands on the supplier's bill that names the vehicle
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    with cast.staff("setup", SETUP) as ctx:
        cost = open_account(ctx, held, "cost", "cost")
        owed = open_account(ctx, held, "owed", "owed")
    supplier = new_supplier(cast, held, f"{key}:supplier", "Made-up")
    with cast.staff("accounts", BILL_CLERK) as ctx:
        line = {
            "description": "Fuel and service",
            "billed": "1",
            "unit_price": "100.00",
            "tax": "",
            "expense_account": cost,
            "vehicle_id": held.ids["car"],
        }
        make(
            ctx,
            held,
            f"{key}:bill",
            "bill",
            "supplier_bill",
            given={"supplier": supplier, "liability_account": owed},
            lines={"supplier_bill_line": [line]},
        )
    with cast.staff("accounts", BILL_CLERK) as ctx:
        act(ctx, held, f"{key}:book", "bill", "supplier_bill", "book")
    with cast.staff("accounts", BILL_CLERK | RIGHTS) as ctx:
        assert balance(ctx, cost) == Decimal("100.00")
        said = {
            entry.text
            for entry in vehicle_costs(ctx, held.ids["car"], limit=20, offset=0)
        }
        assert "NGN 100.00" in said, "the vehicle does not show what it cost"
