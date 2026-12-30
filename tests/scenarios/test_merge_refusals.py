"""What stops a merge, and that the one kept is found afterwards.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotmac_customers.contracts import (
    PARTY_SYSTEM,
    CreateCustomerAccount,
    LinkPartyReference,
    PartyReferenceRole,
    PortalNeed,
)
from dotmac_customers.models import PortalRole
from dotmac_customers.service import create_account, link_party_reference
from dotmac_kernel import portal_auth, role_rights
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.models import Party
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party import contracts, directory, lists
from dotmac_party.directory import (
    NewCompany,
    NewPerson,
    Reach,
    make_company,
    make_person,
)
from dotmac_payables.records import SupplierVisit, VisitStanding
from dotmac_procurement.models import VendorPerson
from dotmac_sales.intake import capture_enquiry
from dotmac_sales.models import Lead, LeadEnquiry
from dotmac_work_orders.models import WorkOrder
from sqlalchemy import insert, update

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import DISPATCH, SETUP
from tests.scenarios.teams import technician_in_a_team


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    try:
        yield made
    finally:
        made.close()


def _made(ctx, shape):  # type: ignore[no-untyped-def]
    make = make_company if isinstance(shape, NewCompany) else make_person
    given = "company" if isinstance(shape, NewCompany) else "person"
    return make(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        can=lambda _right: True,
        actor=ctx.actor.id,
        **{given: shape},
    )


def _person(ctx, name: str, *ways: Reach):  # type: ignore[no-untyped-def]
    return _made(ctx, NewPerson(name, uuid4().hex[:8], ways, confirmed_new=True))


def _merge(cast: Cast, keep: UUID, drop: UUID) -> None:
    with cast.staff("setup", frozenset()) as ctx:
        directory.merge(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=lambda _right: True,
            actor=ctx.actor.id,
            keep_id=keep,
            drop_id=drop,
            reason="Kept twice",
        )


def _account(ctx, holder: UUID) -> UUID:  # type: ignore[no-untyped-def]
    scope = TenantScope(ctx.tenant_id)
    account = create_account(
        ctx.db,
        scope=scope,
        command=CreateCustomerAccount(f"M-{uuid4().hex[:8]}", "Made-up customer"),
    )
    link_party_reference(
        ctx.db,
        scope=scope,
        command=LinkPartyReference(
            account.id, PARTY_SYSTEM, str(holder), PartyReferenceRole.ACCOUNT_HOLDER
        ),
    )
    return account.id


def test_two_customers_stay_two(cast: Cast) -> None:
    with cast.staff("setup", frozenset()) as ctx:
        keep, drop = (_person(ctx, name) for name in ("Kept", "Gone"))
        _account(ctx, keep)
        _account(ctx, drop)
    with pytest.raises(contracts.PartyMergeRefused) as refused:
        _merge(cast, keep, drop)
    assert refused.value.why == contracts.BOTH_CUSTOMERS


def test_a_supplier_stops_it(cast: Cast) -> None:
    held = Held()
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"walk:{held.run}:books")
        owed = open_account(ctx, held, "owed", "owed")
        cost = open_account(ctx, held, "expense", "cost")
        keep, drop = (
            _made(ctx, NewCompany(f"{name} {held.run[:8]}", confirmed_new=True))
            for name in ("Kept", "Gone")
        )
    rights = SETUP | {"payables.supplier.read", "payables.supplier.change"}
    with cast.staff("buyer", rights) as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:supplier",
            "supplier",
            "supplier",
            given={
                "existing_supplier": str(drop),
                "payment_days": "30",
                "currency_code": "NGN",
                "expense_account": cost,
                "liability_account": owed,
            },
        )
    with pytest.raises(contracts.PartyStillHeld):
        _merge(cast, keep, drop)


def test_an_installers_visit_goes_to_the_one_kept(cast: Cast) -> None:
    held = Held()
    # only a technician in a team can be planned
    drop = technician_in_a_team(cast, held, f"walk:{held.run}", "merged installer")
    with cast.staff("setup", frozenset()) as ctx:
        keep = _person(ctx, "Kept")
        customer = _account(ctx, _person(ctx, "Customer"))
    with cast.staff("dispatch", DISPATCH) as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:visit",
            "visit",
            "visit",
            given={"customer_id": str(customer), "warehouse_id": ""},
        )
    with cast.staff("dispatch", DISPATCH) as ctx:
        carry_out(
            ctx,
            WorkOrder,
            "plan",
            UUID(held.ids["visit"]),
            key=f"walk:{held.run}:plan",
            values={
                "installer": str(drop),
                "scheduled_start": (ctx.now + timedelta(days=1)).isoformat(),
            },
        )
    visit = UUID(held.ids["visit"])
    # a role holds a merge: a merge gives nobody access
    with pytest.raises(contracts.PartyStillHeld) as refused:
        _merge(cast, keep, drop)
    assert "role (2)" in refused.value.held
    with cast.staff("setup", frozenset()) as ctx:
        assert ctx.db.get(WorkOrder, visit).installer_id == drop
    with cast.acting("administrator", "admin") as ctx:
        role_rights.take_staff(
            ctx.db,
            tenant_id=ctx.tenant_id,
            party_id=drop,
            why="They left",
            actor_party_id=ctx.actor.id,
        )
    _merge(cast, keep, drop)
    with cast.staff("setup", frozenset()) as ctx:
        assert ctx.db.get(WorkOrder, visit).installer_id == keep
        kept_ids = directory.what_was_merged(ctx.db, ctx.tenant_id, drop)
        assert str(visit) in kept_ids["moved mod_workorders.work_orders.installer_id"]


def test_a_portal_sign_in_the_kept_one_lacks_stops_it(cast: Cast) -> None:
    with cast.staff("setup", frozenset()) as ctx:
        keep, drop = (_person(ctx, name) for name in ("Kept", "Signs in"))
        portal_auth.give_access(
            ctx.db,
            tenant_id=ctx.tenant_id,
            audience="customer",
            party_id=drop,
            email=f"portal-{uuid4().hex[:8]}@example.com",
        )
    with pytest.raises(contracts.PartyAccessHeld) as refused:
        _merge(cast, keep, drop)
    assert refused.value.held == ("portal sign-in, customer (1)",)
    with cast.staff("setup", frozenset()) as ctx:
        assert ctx.db.get(Party, drop).is_active


def test_a_portal_right_the_kept_one_lacks_stops_it(cast: Cast) -> None:
    with cast.staff("setup", frozenset()) as ctx:
        keep, drop = (_person(ctx, name) for name in ("Kept", "Sees bills"))
        account = _account(ctx, _person(ctx, "Customer"))
        ctx.db.add(
            PortalRole(
                tenant_id=ctx.tenant_id,
                account_id=account,
                person_party_id=drop,
                role=next(iter(PortalNeed)).value,
            )
        )
    with pytest.raises(contracts.PartyAccessHeld) as refused:
        _merge(cast, keep, drop)
    assert refused.value.held == ("portal right (1)",)


def test_a_place_at_a_supplier_is_never_given_by_a_merge() -> None:
    assert VendorPerson.__table__.c.person_id.info["party_held"].merge == "holds"


def test_an_earlier_record_stays_under_the_one_kept_last(cast: Cast) -> None:
    with cast.staff("setup", frozenset()) as ctx:
        first, second, last = (_person(ctx, name) for name in ("A", "B", "C"))
    _merge(cast, second, first)
    _merge(cast, last, second)
    with cast.staff("setup", frozenset()) as ctx:
        under = lists._merged_into(TenantScope(ctx.tenant_id), str(last))
        assert set(ctx.db.scalars(under)) == {first, second}


def test_the_gone_ones_email_finds_the_kept_one(cast: Cast) -> None:
    email = f"gone-{uuid4().hex[:8]}@example.com"
    with cast.staff("setup", frozenset()) as ctx:
        keep = _person(ctx, "Kept")
        drop = _person(ctx, "Gone", Reach("email", email))
    _merge(cast, keep, drop)
    with cast.staff("intake", frozenset()) as ctx:
        enquiry = capture_enquiry(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=UUID(ctx.actor_id),
            enquiry_id=uuid4(),
            received_at=datetime.now(UTC),
            actor_type="user",
            name="Made-up Prospect",
            email=email,
            phone="",
            message="I want internet",
            method="form",
            source_kind="contact",
            source_ref=uuid4().hex,
            consent_how="public-form",
        )
        lead = ctx.db.get(Lead, ctx.db.get(LeadEnquiry, enquiry).lead_id)
        assert lead.party_id == keep


def _registered(
    cast: Cast, standing: VisitStanding, installer: UUID, supplier: UUID | None = None
) -> None:
    """One row of the register of visits to bill, as the register writes it."""
    with cast.admin.begin() as db:
        db.execute(
            insert(SupplierVisit).values(
                id=uuid4(),
                tenant_id=cast.organisation,
                visit_id=uuid4(),
                visit_number=f"WO-{uuid4().hex[:8]}",
                standing=standing,
                installer=installer,
                supplier=supplier,
                visit_day=date(2026, 12, 1),
                approved_at=datetime(2026, 12, 2, tzinfo=UTC),
                approved=Decimal(100),
                currency_code="NGN",
                by_hand=False,
            )
        )


def _retire(cast: Cast, party: UUID) -> None:
    with cast.staff("setup", frozenset()) as ctx:
        directory.retire(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=lambda _right: True,
            actor=ctx.actor.id,
            party_id=party,
        )


def test_an_installer_whose_visit_is_billed_can_be_retired(cast: Cast) -> None:
    with cast.staff("setup", frozenset()) as ctx:
        installer = _person(ctx, "Billed installer")
    _registered(cast, VisitStanding.BILLED, installer)
    _retire(cast, installer)
    with cast.staff("setup", frozenset()) as ctx:
        assert not ctx.db.get(Party, installer).is_active


def test_a_visit_with_no_company_said_holds_its_installer(cast: Cast) -> None:
    with cast.staff("setup", frozenset()) as ctx:
        installer = _person(ctx, "Waiting installer")
    _registered(cast, VisitStanding.NO_PAYEE, installer)
    with pytest.raises(contracts.PartyStillHeld) as refused:
        _retire(cast, installer)
    assert refused.value.held == ("visit with no company said yet (1)",)


def test_a_company_paid_for_a_visit_is_held_as_supplier_only(cast: Cast) -> None:
    """With the visit's payee said to stay under its name (D-1301)."""
    held = Held()
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"walk:{held.run}:books")
        owed = open_account(ctx, held, "owed", "owed")
        cost = open_account(ctx, held, "expense", "cost")
        company = _made(ctx, NewCompany(f"Paid {held.run[:8]}", confirmed_new=True))
        installer = _person(ctx, "Their installer")
        customer = _account(ctx, _person(ctx, "Customer"))
    rights = SETUP | {"payables.supplier.read", "payables.supplier.change"}
    with cast.staff("buyer", rights) as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:supplier",
            "supplier",
            "supplier",
            given={
                "existing_supplier": str(company),
                "payment_days": "30",
                "currency_code": "NGN",
                "expense_account": cost,
                "liability_account": owed,
            },
        )
    with cast.staff("dispatch", DISPATCH) as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:visit",
            "visit",
            "visit",
            given={"customer_id": str(customer), "warehouse_id": ""},
        )
    with cast.admin.begin() as db:
        db.execute(
            update(WorkOrder)
            .where(WorkOrder.id == UUID(held.ids["visit"]))
            .values(earning_payee_id=company)
        )
    _registered(cast, VisitStanding.BILLED, installer, supplier=company)
    with pytest.raises(contracts.PartyStillHeld) as refused:
        _retire(cast, company)
    assert any(word.startswith("supplier (") for word in refused.value.held)
    assert not any("work order" in word for word in refused.value.held)
