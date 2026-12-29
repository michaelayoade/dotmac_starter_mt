"""What a period of tax comes to, and whether its return is filed."""

from __future__ import annotations

import uuid
from datetime import date

from dotmac_tax import models
from dotmac_tax.proofs import returns_filed
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()


def _db() -> Session:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_tax": None}},
    )
    models.TaxFilingObligation.__table__.create(engine)
    return Session(engine)


def _period(db: Session, ref: str, status: str) -> None:
    db.add(
        models.TaxFilingObligation(
            tenant_id=TENANT,
            definition_id=uuid.uuid4(),
            obligation_ref=ref,
            period_start=date(2026, 1, 1),
            period_end=date(2026, 1, 31),
            due_on=date(2026, 2, 21),
            taxpayer_ref="made-up",
            status=status,
        )
    )
    db.flush()


def test_a_duty_is_done_only_when_every_return_of_the_days_is_filed() -> None:
    db = _db()
    asked = (db, TENANT, uuid.uuid4(), date(2026, 1, 1), date(2026, 1, 31))
    assert returns_filed(*asked) == "cant_tell"
    _period(db, "one", "filed")
    assert returns_filed(*asked) == "done"
    _period(db, "two", "open")
    assert returns_filed(*asked) == "not_done"
