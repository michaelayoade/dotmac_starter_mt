"""Saving without changing anything ends no round: values are compared as they
are stored, not as typed (D-1057). The record is a small model of this file."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotmac_approvals import RunState, get_run, registry, rounds
from sqlalchemy import Numeric, Uuid
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from tests.unit.test_approvals_processes import (
    DIGEST,
    JOURNAL,
    TENANT,
    Organisation,
    _journal,
    db,  # noqa: F401
    org,  # noqa: F401
)


class _Base(DeclarativeBase):
    pass


class _Line(_Base):
    __tablename__ = "made_up_lines"

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid())
    subject: Mapped[str]
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 6))


def test_a_typed_2_is_the_stored_2_000000(
    db: Session,  # noqa: F811
    org: Organisation,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _journal(db, org)
    _Base.metadata.create_all(db.connection())
    line = _Line(id=uuid4(), tenant_id=TENANT, subject="j1", amount=Decimal("2"))
    db.add(line)
    db.flush()

    def stands(found: Session, *_: object) -> str:
        held = found.get(_Line, line.id)
        assert held is not None
        return DIGEST if str(held.amount) == "2.000000" else "sha256:" + "f" * 64

    process = registry.RegisteredProcess(
        JOURNAL.code,
        JOURNAL,
        lambda *_: None,
        stands=stands,
        watched=((_Line, "subject"),),
        ends_on_change=True,
    )
    monkeypatch.setattr(
        registry, "registered_processes", lambda: {JOURNAL.code: process}
    )
    line.amount = Decimal("2")  # typed again, as it was
    db.info[rounds.TOUCHED] = {(TENANT, JOURNAL.code, "j1")}

    rounds.settle(db)

    assert get_run(db, tenant_id=TENANT, run_id=run.id).state == RunState.OPEN
