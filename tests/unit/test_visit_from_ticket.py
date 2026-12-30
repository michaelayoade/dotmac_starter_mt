"""D-588, D-589: a planned visit is told, and one made from a ticket is for the
ticket's customer and service."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_work_orders import records
from dotmac_work_orders.ticket_link import of_ticket

TENANT, ACCOUNT, PERSON = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
TICKET, SERVICE = uuid.uuid4(), uuid.uuid4()


class _Db:
    def get(self, _model: object, key: uuid.UUID) -> object:
        if key == TICKET:
            return SimpleNamespace(
                tenant_id=TENANT, customer_id=ACCOUNT, service_id=SERVICE
            )
        return None

    def scalar(self, query: object) -> object:
        """The person of the account, asked of customers."""
        assert ACCOUNT in query.compile().params.values()
        return PERSON


def test_a_ticket_says_the_person_and_the_service() -> None:
    assert of_ticket(_Db(), TENANT, TICKET) == (PERSON, SERVICE)
    assert of_ticket(_Db(), uuid.uuid4(), TICKET) == (None, None)


def test_what_was_typed_on_the_visit_is_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(records, "partner", lambda _point: of_ticket)
    ctx = SimpleNamespace(db=_Db(), tenant_id=TENANT)
    typed = uuid.uuid4()
    given: dict[str, object] = {"customer_id": typed}
    records._from_ticket(ctx, TICKET, given)
    assert given == {
        "customer_id": typed,
        "service_id": SERVICE,
        "service_ref": str(SERVICE),
    }
