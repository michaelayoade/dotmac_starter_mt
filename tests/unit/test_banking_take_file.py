"""Taking a bank file is an action whose answer is the file."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_banking import bankfile, reports_link
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.stand_ins import stand_in


def _made(warnings: tuple[str, ...]) -> SimpleNamespace:
    result = SimpleNamespace(
        filename="pay.csv", headers={"Content-Type": "text/csv"}, body=b"a,b"
    )
    return SimpleNamespace(result=result, warnings=warnings)


@pytest.mark.parametrize("accepted", [False, True])
def test_warnings_must_be_accepted_before_the_file_is_given(
    monkeypatch, accepted
) -> None:
    monkeypatch.setattr(reports_link, "_viewer", lambda ctx: (None, None, None))
    monkeypatch.setattr(
        bankfile,
        "take_bank_file",
        stand_in(bankfile.take_bank_file, lambda *a, **k: _made(("No name checked",))),
    )
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    values = {"layout": "pay:1", "accept_warnings": accepted}
    if not accepted:
        with pytest.raises(ConflictError, match="No name checked"):
            reports_link.take_file(ctx, uuid4(), values)
        return
    given = reports_link.take_file(ctx, uuid4(), values)
    assert (given.name, given.body) == ("pay.csv", b"a,b")
