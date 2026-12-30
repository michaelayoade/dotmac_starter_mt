"""Reading identity details: closed records open them under the same right, a
Super administrator always reads, writing is unchanged."""

from __future__ import annotations

from uuid import uuid4

from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_party import openers


def test_a_super_administrator_reads_whatever_the_records(monkeypatch) -> None:
    person, party = uuid4(), uuid4()
    monkeypatch.setattr(
        openers,
        "is_super_administrator",
        stand_in(openers.is_super_administrator, lambda *_: True),
    )
    monkeypatch.setattr(openers, "loaded_openers", lambda: {})
    seen = openers.identity_visible(
        None, uuid4(), {party}, lambda _: False, person=person
    )
    assert seen == {party}
    assert openers.identity_visible(None, uuid4(), {party}, lambda _: True) == set()
