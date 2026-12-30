"""A move to an address not confirmed as served goes to a person.
Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_service_changes import ports, requests


@pytest.mark.parametrize(
    ("said", "kept", "served"),
    [
        (None, None, True),
        (("yes", ""), "yes", True),
        (("no", "No fibre there"), "no: No fibre there", False),
        (("unknown", "Not checked"), "unknown: Not checked", False),
    ],
)
def test_what_is_kept_and_who_decides(
    monkeypatch: pytest.MonkeyPatch, said: object, kept: str | None, served: bool
) -> None:
    monkeypatch.setattr(ports, "_partner", lambda point: lambda *a: said)
    found = ports.coverage(None, uuid4(), None, str(uuid4()))  # type: ignore[arg-type]
    assert (found, requests._served(found)) == (kept, served)
    monkeypatch.setattr(requests, "_beyond", stand_in(requests._beyond, lambda *a: ""))
    row = SimpleNamespace(
        service_id=uuid4(),
        tenant_id=uuid4(),
        requested_offer_reference=None,
        coverage_said=found,
    )
    limit = requests._limit_of(None, row)  # type: ignore[arg-type]
    assert limit == ("" if served else requests.NOT_SERVED)
