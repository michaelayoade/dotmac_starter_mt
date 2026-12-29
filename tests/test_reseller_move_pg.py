"""D-1931 on PostgreSQL: moving a customer away from a reseller ends the open
request, which the table's check must take. Written for the hosted database;
not run. Made-up figures.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from dotmac_kernel.audit_record import set_audit_actor
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.models import Tenant
from dotmac_reseller_management import (
    BindCustomerAccount,
    CreateResellerAccount,
    bind_customer_account,
    create_account,
    service,
)
from dotmac_reseller_management.models import ResellerRequest
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session

from tests.past_the_orm import write_past_the_orm
from tests.test_every_kind import made_database

_NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def database() -> Iterator[dict[str, str]]:
    yield from made_database()


def test_an_open_request_ends_when_its_customer_moves(
    database: dict[str, str],
) -> None:
    engine = create_engine(database["super"])
    scope = TenantScope(uuid.uuid4())
    try:
        with Session(engine) as db:
            set_audit_actor(
                db, actor_type="system", actor_id="case", tenant_id=scope.tenant_id
            )
            db.add(Tenant(id=scope.tenant_id, slug="moved", name="Moved"))
            db.flush()
            account = create_account(
                db,
                scope=scope,
                command=CreateResellerAccount("MOVE", "Move", "party-role:move"),
                recorded_at=_NOW,
            )
            bind_customer_account(
                db,
                scope=scope,
                command=BindCustomerAccount(account.id, "customer:moved", "a:1"),
                recorded_at=_NOW,
            )
            asked = ResellerRequest(
                tenant_id=scope.tenant_id,
                number="RR-1",
                account_id=account.id,
                sent_by_ref="party-person:1",
                customer_account_ref="customer:moved",
            )
            db.add(asked)
            db.flush()
            write_past_the_orm(
                db,
                update(ResellerRequest)
                .where(ResellerRequest.id == asked.id)
                .values(status="reviewing"),
            )
            db.commit()
            service.end_customer_binding(
                db,
                scope=scope,
                customer_account_ref="customer:moved",
                evidence_ref="a:2",
                ended_at=_NOW,
            )
            db.commit()
        with Session(engine) as db:
            assert db.scalars(
                select(ResellerRequest.status).where(
                    ResellerRequest.tenant_id == scope.tenant_id
                )
            ).all() == ["ended"]
    finally:
        engine.dispose()
