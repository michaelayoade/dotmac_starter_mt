"""Persistence-owner behavior for reusable durable assets."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import FrozenInstanceError
from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_assets import (
    AssetCondition,
    AssetConflict,
    AssetCreate,
    AssetState,
    AssignmentCreate,
    AssignmentEnd,
    AssignmentStatus,
    AssignmentTransfer,
    DisposalMethod,
    DisposalRequest,
    DisposalStatus,
    MaintenanceComplete,
    MaintenanceKind,
    MaintenanceSchedule,
    MaintenanceStatus,
    assign_asset,
    complete_maintenance,
    create_asset,
    create_asset_snapshot,
    end_assignment,
    move_asset,
    request_disposal,
    schedule_maintenance,
    start_maintenance,
    transfer_asset,
)
from dotmac_assets.models import (
    Asset,
    AssetAssignment,
    AssetDisposal,
    AssetLifecycleEvent,
    AssetMaintenance,
)
from dotmac_kernel.audit_record import (
    StatusByAction,
    _steps_by_action,
    set_audit_person,
)
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.models import Base, Tenant
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session


@pytest.fixture
def db() -> Session:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_assets": None}},
    )
    Base.metadata.create_all(
        engine,
        tables=[
            Tenant.__table__,
            Asset.__table__,
            AssetAssignment.__table__,
            AssetMaintenance.__table__,
            AssetDisposal.__table__,
            AssetLifecycleEvent.__table__,
        ],
    )
    session = Session(engine)
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@contextmanager
def _as_action():
    """What an action opens while it runs: a status is written by an action only,
    so the services under an action are exercised inside this."""
    with _steps_by_action(
        [Asset.__table__, AssetMaintenance.__table__, AssetDisposal.__table__]
    ):
        yield


def _put_in(db: Session, asset: Asset, state: AssetState) -> None:
    with _as_action():
        asset.state = state.value
        db.flush()


def _tenant(db: Session) -> Tenant:
    row = Tenant(slug=f"tenant-{uuid4().hex[:8]}", name="Tenant")
    db.add(row)
    db.flush()
    return row


def _asset(db: Session, tenant_id, *, code: str = "AST-0001") -> Asset:
    return create_asset(
        db,
        tenant_id=tenant_id,
        request=AssetCreate(
            code=code,
            name="Core router",
            kind="network-equipment",
            serial_number=f"SN-{code}",
            condition=AssetCondition.GOOD,
            acquired_on=date(2026, 8, 1),
            actor_id=uuid4(),
        ),
    )


def test_asset_identity_is_tenant_local_and_creation_is_evidenced(db: Session) -> None:
    first_tenant = _tenant(db)
    second_tenant = _tenant(db)

    first = _asset(db, first_tenant.id)
    second = _asset(db, second_tenant.id)

    assert first.code == second.code == "AST-0001"
    assert first.state == AssetState.REGISTERED.value
    events = db.scalars(
        select(AssetLifecycleEvent).where(AssetLifecycleEvent.asset_id == first.id)
    ).all()
    assert [event.event_type for event in events] == ["asset_created"]


def test_asset_registration_exposes_an_immutable_network_handoff(db: Session) -> None:
    tenant = _tenant(db)

    snapshot = create_asset_snapshot(
        db,
        tenant_id=tenant.id,
        request=AssetCreate(
            code="AST-HANDOFF",
            name="Access switch",
            kind="network-equipment",
            serial_number="SWITCH-0001",
            source_ref="stock-issue:opaque-1",
        ),
    )

    assert snapshot.tenant_id == tenant.id
    assert snapshot.serial_number == "SWITCH-0001"
    assert snapshot.source_ref == "stock-issue:opaque-1"
    assert snapshot.state is AssetState.REGISTERED
    with pytest.raises(FrozenInstanceError):
        snapshot.code = "changed"  # type: ignore[misc]


def test_asset_rejects_a_future_acquisition_date(db: Session) -> None:
    tenant = _tenant(db)

    with pytest.raises(ValueError, match="cannot be in the future"):
        create_asset(
            db,
            tenant_id=tenant.id,
            request=AssetCreate(
                code="AST-FUTURE",
                name="Unreceived router",
                kind="network-equipment",
                acquired_on=date(2999, 1, 1),
            ),
        )


@_as_action()
def test_assignment_has_one_active_owner_and_transfer_preserves_history(
    db: Session,
) -> None:
    tenant = _tenant(db)
    asset = _asset(db, tenant.id)
    first_holder = uuid4()
    second_holder = uuid4()
    actor = uuid4()
    first = assign_asset(
        db,
        tenant_id=tenant.id,
        request=AssignmentCreate(
            asset_id=asset.id,
            custodian_id=first_holder,
            starts_on=date(2026, 8, 2),
            condition_on_issue=AssetCondition.GOOD,
            actor_id=actor,
        ),
    )

    with pytest.raises(AssetConflict, match="already has an active assignment"):
        assign_asset(
            db,
            tenant_id=tenant.id,
            request=AssignmentCreate(
                asset_id=asset.id,
                custodian_id=second_holder,
                starts_on=date(2026, 8, 3),
                actor_id=actor,
            ),
        )

    second = transfer_asset(
        db,
        tenant_id=tenant.id,
        request=AssignmentTransfer(
            assignment_id=first.id,
            new_custodian_id=second_holder,
            transferred_on=date(2026, 8, 4),
            condition_on_issue=AssetCondition.GOOD,
            actor_id=actor,
        ),
    )

    assert first.status == AssignmentStatus.TRANSFERRED.value
    assert first.ended_on == date(2026, 8, 4)
    assert second.status == AssignmentStatus.ACTIVE.value
    assert second.preceding_assignment_id == first.id
    assert asset.state == AssetState.IN_SERVICE.value


@_as_action()
def test_returning_custody_does_not_erase_the_assignment(db: Session) -> None:
    tenant = _tenant(db)
    asset = _asset(db, tenant.id)
    assignment = assign_asset(
        db,
        tenant_id=tenant.id,
        request=AssignmentCreate(
            asset_id=asset.id,
            custodian_id=uuid4(),
            starts_on=date(2026, 8, 2),
            actor_id=uuid4(),
        ),
    )

    returned = end_assignment(
        db,
        tenant_id=tenant.id,
        request=AssignmentEnd(
            assignment_id=assignment.id,
            expected=AssignmentStatus.ACTIVE,
            requested=AssignmentStatus.RETURNED,
            ended_on=date(2026, 8, 5),
            condition_on_return=AssetCondition.FAIR,
            actor_id=uuid4(),
        ),
    )

    assert returned is assignment
    assert returned.status == AssignmentStatus.RETURNED.value
    assert db.get(AssetAssignment, assignment.id) is assignment


@_as_action()
def test_assignment_transfer_uses_the_atomic_transfer_command(db: Session) -> None:
    tenant = _tenant(db)
    asset = _asset(db, tenant.id)
    assignment = assign_asset(
        db,
        tenant_id=tenant.id,
        request=AssignmentCreate(
            asset_id=asset.id,
            custodian_id=uuid4(),
            starts_on=date(2026, 8, 2),
        ),
    )

    with pytest.raises(ValueError, match="returned or lost"):
        end_assignment(
            db,
            tenant_id=tenant.id,
            request=AssignmentEnd(
                assignment_id=assignment.id,
                expected=AssignmentStatus.ACTIVE,
                requested=AssignmentStatus.TRANSFERRED,
                ended_on=date(2026, 8, 3),
            ),
        )


def test_location_move_changes_only_the_opaque_location_projection(
    db: Session,
) -> None:
    tenant = _tenant(db)
    asset = _asset(db, tenant.id)
    destination = uuid4()

    moved = move_asset(
        db,
        tenant_id=tenant.id,
        asset_id=asset.id,
        location_id=destination,
        actor_id=uuid4(),
        occurred_at=datetime(2026, 8, 18, 10, tzinfo=UTC),
    )

    assert moved.location_id == destination
    event = db.scalars(
        select(AssetLifecycleEvent).where(
            AssetLifecycleEvent.asset_id == asset.id,
            AssetLifecycleEvent.event_type == "asset_location_changed",
        )
    ).first()
    assert event is not None
    assert event.event_type == "asset_location_changed"
    assert event.new_location_id == destination


@_as_action()
def test_maintenance_owns_status_and_temporarily_takes_asset_out_of_service(
    db: Session,
) -> None:
    tenant = _tenant(db)
    asset = _asset(db, tenant.id)
    _put_in(db, asset, AssetState.IN_SERVICE)
    maintenance = schedule_maintenance(
        db,
        tenant_id=tenant.id,
        request=MaintenanceSchedule(
            asset_id=asset.id,
            kind=MaintenanceKind.PREVENTIVE,
            summary="Quarterly inspection",
            scheduled_for=date(2026, 8, 20),
            actor_id=uuid4(),
        ),
    )

    started = start_maintenance(
        db,
        tenant_id=tenant.id,
        maintenance_id=maintenance.id,
        expected=MaintenanceStatus.SCHEDULED,
        actor_id=uuid4(),
        started_at=datetime(2026, 8, 20, 8, tzinfo=UTC),
    )
    assert started.status == MaintenanceStatus.IN_PROGRESS.value
    assert asset.state == AssetState.OUT_OF_SERVICE.value

    completed = complete_maintenance(
        db,
        tenant_id=tenant.id,
        request=MaintenanceComplete(
            maintenance_id=maintenance.id,
            expected=MaintenanceStatus.IN_PROGRESS,
            completed_on=date(2026, 8, 20),
            work_performed="Inspected and cleaned",
            return_to_service=True,
            actor_id=uuid4(),
        ),
    )
    assert completed.status == MaintenanceStatus.COMPLETED.value
    assert asset.state == AssetState.IN_SERVICE.value


@_as_action()
def test_only_one_maintenance_record_can_be_in_progress(db: Session) -> None:
    tenant = _tenant(db)
    asset = _asset(db, tenant.id)
    _put_in(db, asset, AssetState.IN_SERVICE)
    first = schedule_maintenance(
        db,
        tenant_id=tenant.id,
        request=MaintenanceSchedule(
            asset_id=asset.id,
            kind=MaintenanceKind.PREVENTIVE,
            summary="Inspect power supply",
            scheduled_for=date(2026, 8, 20),
        ),
    )
    second = schedule_maintenance(
        db,
        tenant_id=tenant.id,
        request=MaintenanceSchedule(
            asset_id=asset.id,
            kind=MaintenanceKind.CORRECTIVE,
            summary="Replace failed fan",
            scheduled_for=date(2026, 8, 20),
        ),
    )
    start_maintenance(
        db,
        tenant_id=tenant.id,
        maintenance_id=first.id,
        expected=MaintenanceStatus.SCHEDULED,
        actor_id=uuid4(),
    )

    with pytest.raises(AssetConflict, match="maintenance already in progress"):
        start_maintenance(
            db,
            tenant_id=tenant.id,
            maintenance_id=second.id,
            expected=MaintenanceStatus.SCHEDULED,
            actor_id=uuid4(),
        )


def _signed_in(db: Session, tenant_id) -> object:
    person = SimpleNamespace(id=uuid4(), audience="staff")
    set_audit_person(
        db,
        person_id=person.id,
        name="Test Person",
        tenant_id=tenant_id,
        signed_in=person,
    )
    return person


def _disposal(asset_id) -> DisposalRequest:
    return DisposalRequest(
        asset_id=asset_id,
        method=DisposalMethod.SCRAP,
        requested_on=date(2026, 8, 21),
        reason="Beyond economic repair",
    )


@pytest.mark.parametrize(
    "state",
    [AssetState.REGISTERED, AssetState.IN_STORE, AssetState.UNDER_REPAIR],
)
def test_no_disposal_from_not_in_use_in_store_or_under_repair(
    db: Session, state: AssetState
) -> None:
    tenant = _tenant(db)
    asset = _asset(db, tenant.id)
    _put_in(db, asset, state)
    _signed_in(db, tenant.id)
    with pytest.raises(AssetConflict, match="cannot be disposed"):
        request_disposal(
            db, tenant_id=tenant.id, request=_disposal(asset.id)
        )


def test_a_requested_disposal_leaves_the_asset_as_it_is(db: Session) -> None:
    tenant = _tenant(db)
    asset = _asset(db, tenant.id)
    _put_in(db, asset, AssetState.IN_SERVICE)
    person = _signed_in(db, tenant.id)
    row = request_disposal(
        db, tenant_id=tenant.id, request=_disposal(asset.id)
    )
    assert row.status == DisposalStatus.REQUESTED.value
    assert row.requested_by_id == person.id
    assert asset.state == AssetState.IN_SERVICE.value


def test_a_status_is_written_by_an_action_only(db: Session) -> None:
    """D-271: no road retires or disposes of an asset past its actions."""
    tenant = _tenant(db)
    asset = _asset(db, tenant.id)
    for state in (AssetState.RETIRED, AssetState.DISPOSED):
        with pytest.raises(StatusByAction):
            asset.state = state.value
            db.flush()
        db.rollback()


@_as_action()
def test_disposal_refuses_active_custody(db: Session) -> None:
    tenant = _tenant(db)
    asset = _asset(db, tenant.id)
    assign_asset(
        db,
        tenant_id=tenant.id,
        request=AssignmentCreate(
            asset_id=asset.id,
            custodian_id=uuid4(),
            starts_on=date(2026, 8, 2),
            actor_id=uuid4(),
        ),
    )
    _signed_in(db, tenant.id)
    with pytest.raises(AssetConflict, match="active assignment"):
        request_disposal(
            db, tenant_id=tenant.id, request=_disposal(asset.id)
        )


def test_nobody_signed_in_asks_no_disposal(db: Session) -> None:
    tenant = _tenant(db)
    asset = _asset(db, tenant.id)
    _put_in(db, asset, AssetState.IN_SERVICE)
    with pytest.raises(ForbiddenError):
        request_disposal(db, tenant_id=tenant.id, request=_disposal(asset.id))
