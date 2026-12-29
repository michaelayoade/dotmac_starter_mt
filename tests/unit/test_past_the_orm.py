"""The one way a case writes a recorded table without the ORM (D-1625).

Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import date

import pytest
import sqlalchemy as sa
from dotmac_kernel.audit_record import UnrecordedWriteError
from dotmac_money_flows.charging_switch import ChargingSwitch  # makes it recorded
from sqlalchemy.orm import Session

from tests.past_the_orm import write_past_the_orm

SWITCHES = sa.table(
    ChargingSwitch.__tablename__,
    sa.column("id", sa.Uuid()),
    sa.column("from_day", sa.Date()),
    schema=ChargingSwitch.__table__.schema,
)


def _database() -> Session:
    db = Session(sa.create_engine("sqlite://"))
    db.execute(sa.text("ATTACH DATABASE ':memory:' AS mod_mflows"))
    db.execute(
        sa.text(
            "CREATE TABLE mod_mflows.charging_switches "
            "(id CHAR(32) PRIMARY KEY, from_day DATE)"
        )
    )
    return db


def test_the_guard_still_refuses_and_the_helper_writes_what_reads_back() -> None:
    db = _database()
    row = {"id": uuid.uuid4(), "from_day": date(2026, 12, 27)}
    with pytest.raises(UnrecordedWriteError):
        db.execute(SWITCHES.insert().values(**row))
    assert write_past_the_orm(db, SWITCHES.insert().values(**row)).rowcount == 1
    assert db.execute(sa.select(SWITCHES)).one()._asdict() == row
    with pytest.raises(sa.exc.IntegrityError):
        write_past_the_orm(db, SWITCHES.insert().values(**row))
