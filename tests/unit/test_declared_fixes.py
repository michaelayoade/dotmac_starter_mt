"""The two faults the declared-records contract names, fixed at their owner.

1. A ticket status command checks its own permission (it was switched off by a
   ``holds=lambda code: True`` at the call site).
2. A customer edit carries a version that covers every field it changes, so two
   people editing at once cannot both win.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from dotmac_customers import commands, models, service
from dotmac_customers.contracts import (
    AccountStatus,
    Conflict,
    CreateCustomerAccount,
    SetCustomerProfile,
)
from dotmac_customers.models import TENANT_TABLES
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.models import Tenant
from dotmac_ticketing import actions
from dotmac_ticketing.contracts import TicketActor
from dotmac_ticketing.lifecycle import Status
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
SCOPE = TenantScope(TENANT)
ACTOR = uuid.uuid4()


@pytest.fixture(autouse=True)
def _audit_actions() -> Iterator[None]:
    from dotmac_customers.manifest import module
    from dotmac_kernel import audit_actions as aa

    saved = aa._active_registry
    aa.install_audit_actions(aa.AuditActionRegistry.from_manifests([module]))
    yield
    aa._active_registry = saved


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_customers": None}},
    )
    Tenant.__table__.create(engine)
    AuditEvent.__table__.create(engine)
    for table_name in TENANT_TABLES:
        models.metadata_table(table_name).create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="alpha", name="Alpha"))
        session.flush()
        yield session
    engine.dispose()


def _account(db: Session):
    account = service.create_account(
        db,
        scope=SCOPE,
        command=CreateCustomerAccount("8000000001", "Ada", AccountStatus.ACTIVE),
    )
    service.set_profile(
        db, scope=SCOPE, command=SetCustomerProfile(account.id, "retail", "first note")
    )
    return account


def _edit(db, account, version, **kw):
    values = {"display_name": "Ada", "segment": "retail", "notes": "first note", **kw}
    return commands.edit_customer(
        db,
        scope=SCOPE,
        actor_party_id=ACTOR,
        account_id=account.id,
        expected_version=version,
        **values,
    )


def test_two_people_editing_one_customer_the_second_is_told(db: Session) -> None:
    account = _account(db)
    seen = commands.read_customer_version(db, scope=SCOPE, account_id=account.id)
    assert seen and len(seen) == 16
    first = _edit(db, account, seen, display_name="Ada Obi")
    assert first.changed
    with pytest.raises(Conflict, match="stale"):
        _edit(db, account, seen, display_name="Ada Eze")  # same version, now stale
    assert (
        service.get_account(db, scope=SCOPE, account_id=account.id).display_name
        == "Ada Obi"
    )
    fresh = commands.read_customer_version(db, scope=SCOPE, account_id=account.id)
    assert fresh != seen
    assert _edit(db, account, fresh, display_name="Ada Eze").changed


def test_the_version_covers_name_status_segment_and_notes(db: Session) -> None:
    account = _account(db)
    base = commands.read_customer_version(db, scope=SCOPE, account_id=account.id)
    changes = {
        "name": lambda: service.rename_account(
            db, scope=SCOPE, account_id=account.id, display_name="Other"
        ),
        "segment": lambda: service.set_profile(
            db,
            scope=SCOPE,
            command=SetCustomerProfile(account.id, "wholesale", "first note"),
        ),
        "notes": lambda: service.set_profile(
            db,
            scope=SCOPE,
            command=SetCustomerProfile(account.id, "retail", "other note"),
        ),
        "status": lambda: service.transition_account(
            db, scope=SCOPE, account_id=account.id, target=AccountStatus.SUSPENDED
        ),
    }
    versions = {base}
    for field, change in changes.items():
        change()
        now = commands.read_customer_version(db, scope=SCOPE, account_id=account.id)
        assert now not in versions, f"changing the {field} left the version unchanged"
        versions.add(now)
    assert (
        commands.read_customer_version(db, scope=SCOPE, account_id=uuid.uuid4()) is None
    )


def test_an_edit_without_a_version_is_refused_not_skipped(db: Session) -> None:
    account = _account(db)
    with pytest.raises(Conflict):
        _edit(db, account, "", display_name="Plain")


def _holds(*codes: str):
    return lambda code: code in codes


def test_a_ticket_status_command_checks_its_own_permission() -> None:
    # The refusal comes before any read: no session is needed to prove it.
    for target in (Status.RESOLVED, Status.CLOSED, Status.CANCELLED):
        with pytest.raises(ForbiddenError, match="work permission"):
            actions.move_ticket(
                None,  # type: ignore[arg-type]
                scope=SCOPE,
                actor=TicketActor.staff(ACTOR),
                holds=_holds(),
                ticket_id=uuid.uuid4(),
                expected_version=1,
                target=target,
            )
    with pytest.raises(ForbiddenError, match="administer"):
        actions.move_ticket(
            None,  # type: ignore[arg-type]
            scope=SCOPE,
            actor=TicketActor.staff(ACTOR),
            holds=_holds(actions.WORK),
            ticket_id=uuid.uuid4(),
            expected_version=1,
            target=Status.CANCELLED,
        )
