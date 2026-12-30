"""An invoice of the run is made into its paper and sent. The mail itself is for
phase 13.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_billing.models import BillingDocument
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast
from tests.scenarios.test_transfer_proof import invoice_of


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


RIGHTS = frozenset({"billing.invoice.read", "billing.invoice.issue"})


@pytest.mark.journey("J33")
def test_an_invoice_is_sent(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    for step in ("pdf", "send"):
        with cast.staff("finance", RIGHTS) as ctx:
            carry_out(
                ctx,
                BillingDocument,
                step,
                invoice_of(ctx, held),
                key=f"{key}:{step}",
            )
