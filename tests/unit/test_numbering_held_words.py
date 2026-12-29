"""Who reads what while a number is held after a restore (ACCESS 161, A1).
Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_kernel.commands import HELD_BY_COMPANY
from dotmac_kernel.web_surfaces import STAFF
from dotmac_numbering import service


@pytest.mark.parametrize(
    ("audience", "said"),
    [
        (None, service.RESTORE_HELD),
        (STAFF, service.RESTORE_HELD),
        ("customer", HELD_BY_COMPANY),
        ("reseller", HELD_BY_COMPANY),
    ],
)
def test_the_sentence_is_for_who_reads_it(monkeypatch, audience, said) -> None:
    monkeypatch.setattr(service, "audience_asking", lambda db: audience)
    refused = service._held(SimpleNamespace(), "billing.invoice")
    assert said in str(refused)
    assert refused.code == "numbering.restore_not_answered"
