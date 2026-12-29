"""Two calls that were hidden behind a value are calls of the entry, so the
point can say what each does (MF17). Written new, not run.

Stand-ins: no database; the other module's entry is given by each case.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_assets import sale
from dotmac_billing import documents


def test_storing_the_tax_is_a_call_of_the_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stored: list[tuple[Any, ...]] = []
    previewed = documents.Taxed(1, 0, 1, None, None, "what was previewed")  # type: ignore[arg-type]
    giver = SimpleNamespace(
        of=lambda *a, **k: previewed,
        determine=lambda *a: stored.append(a),
    )
    monkeypatch.setattr(documents, "taxes", lambda: giver)
    tenant, at = uuid.uuid4(), datetime(2026, 4, 1)
    found = documents.taxed_of(
        None,  # type: ignore[arg-type]
        tenant,
        "usual",
        None,  # type: ignore[arg-type]
        date(2026, 4, 1),
        source_ref="r",
        customer_id=None,
        price_includes_tax=False,
    )
    assert stored == []  # asking the tax stores nothing
    found.determine(at, None)
    assert stored == [(None, tenant, "what was previewed", at, None)]


def test_the_buyers_are_asked_one_named_call_each(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    billing = SimpleNamespace(
        accounts=lambda ctx: "all",
        accounts_named=lambda ctx, values: "named",
        accounts_find=lambda ctx, words: "found",
        accounts_more=lambda ctx: True,
    )
    monkeypatch.setattr(sale, "partner", lambda: billing)
    asked = sale._Accounts()
    assert asked(None) == "all"  # type: ignore[arg-type]
    assert asked.named(None, ()) == "named"  # type: ignore[arg-type]
    assert asked.find(None, "a") == "found"  # type: ignore[arg-type]
    assert asked.more(None)  # type: ignore[arg-type]
