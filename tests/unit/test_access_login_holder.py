"""A customer sees the login of their own started service, nobody else's, and a
service that changes hands takes no password or note along."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import dotmac_customers.models  # noqa: F401  the table a service points to
import dotmac_network_access.definitions  # noqa: F401
import dotmac_services.definitions  # noqa: F401
import pytest
from dotmac_kernel.doctype_resource import _named
from dotmac_kernel.models import Tenant
from dotmac_network_access import logins
from dotmac_network_access.models import AccessLogin
from dotmac_services import models, ports
from dotmac_services.contracts import ServiceStatus
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
MINE, THEIRS = uuid.uuid4(), uuid.uuid4()


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {
                "mod_services": None,
                "mod_customers": None,
                "mod_netaccess": None,
            }
        },
    )
    Tenant.__table__.create(engine)
    for name in models.TENANT_TABLES:
        models.metadata_table(name).create(engine)
    AccessLogin.__table__.create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="a", name="A"))
        session.flush()
        yield session
    ports.bind_holder_changed(None)
    engine.dispose()


def _service(db: Session, status: ServiceStatus) -> models.ServiceInstance:
    row = models.ServiceInstance(
        tenant_id=TENANT,
        customer_id=MINE,
        customer_reference=f"customer:{MINE}",
        specification_reference="spec",
        label="Home",
        status=status,
    )
    db.add(row)
    db.flush()
    db.add(
        AccessLogin(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            # this database writes an id without its hyphens; Postgres with them
            service_ref=row.id.hex,
            username=uuid.uuid4().hex,
            state="active",
            pending_note="for the old holder",
        )
    )
    db.flush()
    return row


def _seen(db: Session, account: uuid.UUID) -> int:
    through = next(said.through for said in AccessLogin.__kind__.shown if said.through)
    condition = _named(AccessLogin, through)([account], uuid.uuid4())
    return len(db.scalars(select(AccessLogin.id).where(condition)).all())


@pytest.mark.parametrize(
    "status", [ServiceStatus.ACTIVE, ServiceStatus.PAUSED, ServiceStatus.SUSPENDED]
)
def test_the_holder_sees_the_login_and_nobody_else(
    db: Session, status: ServiceStatus
) -> None:
    _service(db, status)
    assert _seen(db, MINE) == 1
    assert _seen(db, THEIRS) == 0


@pytest.mark.parametrize("status", [ServiceStatus.ORDERED, ServiceStatus.TERMINATED])
def test_no_login_before_the_start_or_after_the_end(
    db: Session, status: ServiceStatus
) -> None:
    _service(db, status)
    assert _seen(db, MINE) == 0


def test_a_new_holder_gets_neither_password_nor_note(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    replaced: list[str] = []
    told: list[str] = []
    monkeypatch.setattr(
        logins, "put_secret", lambda row, column, value: replaced.append(value)
    )
    logins.bind_login_changed(lambda db, tenant, service: told.append(service))
    ports.bind_holder_changed(
        lambda db, tenant, service: logins.hand_over(
            db, tenant_id=tenant, service_ref=uuid.UUID(service).hex
        )
    )
    row = _service(db, ServiceStatus.ACTIVE)
    db.commit()
    told.clear()
    row.customer_id = THEIRS
    db.commit()
    login = db.scalars(select(AccessLogin)).one()
    assert len(replaced) == 1 and replaced[0]
    assert login.pending_note is None
    assert told == [row.id.hex]
    assert (_seen(db, THEIRS), _seen(db, MINE)) == (1, 0)
    logins.bind_login_changed(None)
