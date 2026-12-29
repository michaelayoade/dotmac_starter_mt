"""A customer whose only e-mail is the one their employer noted is said so."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_customers import resource
from dotmac_party.directory import BY_EMPLOYER


def test_only_a_work_address() -> None:
    work, both = uuid4(), uuid4()
    rows = [(work, BY_EMPLOYER), (both, BY_EMPLOYER), (both, None)]
    db = SimpleNamespace(execute=lambda _query: rows)
    scope = SimpleNamespace(tenant_id=uuid4())
    said = resource._work_only(db, scope, [work, both], None)  # type: ignore[arg-type]
    assert said == {work: "Only a work address is known"}
