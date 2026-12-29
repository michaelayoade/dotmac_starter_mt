"""A code to a new address. Written, not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import address_confirmation as confirm
from dotmac_kernel.models import Tenant
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy.orm import Session


@pytest.fixture
def book(monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
    kept: list[tuple] = []
    monkeypatch.setattr(
        confirm,
        "_BOOK",
        [
            confirm.AddressBook(
                numbers=lambda db, tenant_id: confirm.Numbers(10, 2, 3, 3),
                confirmed=lambda db, tenant_id, party, channel, at: kept.append(
                    (channel, at)
                ),
            )
        ],
    )
    monkeypatch.setattr(confirm, "public_page_over_limit", lambda *_: False)
    monkeypatch.setattr(confirm.secrets, "randbelow", lambda _: 123456)
    monkeypatch.setattr(
        confirm,
        "create_dispatch",
        stand_in(confirm.create_dispatch, lambda *_, **__: None),
    )
    return kept


def _send(db: Session, tenant_id, party_id) -> str:
    return confirm.send(
        db,
        SimpleNamespace(),  # type: ignore[arg-type]
        tenant_id=tenant_id,
        party_id=party_id,
        channel="email",
        address="own@example.test",
    )


def test_only_the_person_with_the_code_confirms(
    db: Session, tenant_row: Tenant, book: list[tuple]
) -> None:
    mine, other = uuid4(), uuid4()
    sent = _send(db, tenant_row.id, mine)
    given = {"tenant_id": tenant_row.id, "sent": sent}
    assert not confirm.take(db, party_id=other, code="123456", **given)
    assert confirm.take(db, party_id=mine, code="123456", **given)
    assert not confirm.take(db, party_id=mine, code="123456", **given)  # used
    assert book == [("email", "own@example.test")]


def test_the_wrong_tries_end_the_code(
    db: Session, tenant_row: Tenant, book: list[tuple]
) -> None:
    party = uuid4()
    sent = _send(db, tenant_row.id, party)
    given = {"tenant_id": tenant_row.id, "party_id": party, "sent": sent}
    assert not confirm.take(db, code="000000", **given)
    assert not confirm.take(db, code="000000", **given)
    assert not confirm.take(db, code="123456", **given)
    assert book == []
