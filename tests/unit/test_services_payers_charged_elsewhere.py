"""Nobody here pays the extra use, bought data or moving fee of a service
another system charges: the one place both ask who pays answers nobody.

Not run: testing is off."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

from dotmac_services.payers_link import Payers


def test_nobody_pays_here_for_a_service_charged_elsewhere() -> None:
    service = SimpleNamespace(subscription_id=uuid.uuid4())
    contract = SimpleNamespace(billing_account_id=uuid.uuid4(), charged_elsewhere=True)
    db = SimpleNamespace(
        get=lambda model, _id: (
            service if model.__name__ == "ServiceInstance" else contract
        )
    )

    assert Payers().payer(db, uuid.uuid4(), uuid.uuid4()) is None
