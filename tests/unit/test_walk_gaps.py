"""Three gaps left after the walk finds. Written with the code; not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing.account_pages import _by_words
from dotmac_billing.manifest import module as billing
from dotmac_kernel import chosen
from dotmac_kernel.exceptions import ConflictError
from dotmac_projects import records


def test_accounts_are_found_by_the_holders_name() -> None:
    said = str(_by_words(uuid4(), "Ada").compile())
    assert "holder_name" in said
    # a box never asks the reference of whoever is not staff
    assert "external_account_ref" not in said
    data = next(d for d in billing.datasets if d.shown_as == "account_name")
    assert data.reader.named_search is _by_words


def test_who_may_not_read_an_account_is_told_no_name(monkeypatch) -> None:
    ctx = SimpleNamespace(
        actor_id=str(uuid4()),
        audience="staff",
        can=lambda _right: False,
        db=None,
        tenant_id=uuid4(),
    )
    data = next(d for d in billing.datasets if d.shown_as == "account_name")
    monkeypatch.setattr(chosen, "installed_datasets", lambda: (data,))
    table = SimpleNamespace(fullname=data.table)
    said = chosen.retired_said(ctx, table, uuid4(), "own:1234")
    assert said != "own:1234"
    assert said.startswith("That ")


def test_a_barred_supplier_is_refused_as_contractor(monkeypatch) -> None:
    barred, free = uuid4(), uuid4()
    partner = SimpleNamespace(
        why_not=lambda _db, _tenant, party: "Stopped." if party == barred else None
    )
    monkeypatch.setattr(
        records,
        "active_contributions",
        lambda _point: (SimpleNamespace(target=partner),),
    )
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    records.refuse_barred_contractor(ctx, free)
    records.refuse_barred_contractor(ctx, None)
    with pytest.raises(ConflictError):
        records.refuse_barred_contractor(ctx, barred)
