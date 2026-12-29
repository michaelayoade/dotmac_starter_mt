"""A pin on an address; a reseller's place under another and what they may do."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_customers import pages
from dotmac_kernel.lists import ActionRefused
from dotmac_reseller_management import definitions

_CTX: Any = SimpleNamespace(
    db=None,
    tenant_id=uuid4(),
    actor_id=str(uuid4()),
    now=datetime(2026, 12, 26, tzinfo=UTC),
)


def _taken(
    monkeypatch: pytest.MonkeyPatch, owner: Any, name: str
) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(owner, name, lambda db, **kw: calls.append(kw))
    return calls


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        (("6.5", "3.25"), (Decimal("6.5"), Decimal("3.25"))),
        (("", ""), (None, None)),
    ],
)
def test_a_typed_pin_is_passed_on_and_an_empty_one_takes_it_away(
    monkeypatch: pytest.MonkeyPatch,
    typed: tuple[str, str],
    expected: tuple[Decimal | None, Decimal | None],
) -> None:
    calls = _taken(monkeypatch, pages.addresses, "set_pin")
    monkeypatch.setattr(pages, "_common", lambda ctx: {})
    monkeypatch.setattr(pages.place_changes, "waits", lambda *a: False)
    pages._set_pin(_CTX, uuid4(), {"map_latitude": typed[0], "map_longitude": typed[1]})
    assert (calls[0]["latitude"], calls[0]["longitude"]) == expected


def test_a_pin_that_is_no_number_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _taken(monkeypatch, pages.addresses, "set_pin")
    monkeypatch.setattr(pages.place_changes, "waits", lambda *a: False)
    with pytest.raises(ActionRefused):
        pages._set_pin(_CTX, uuid4(), {"map_latitude": "north"})
    assert calls == []


def test_an_empty_parent_takes_the_reseller_out_from_under(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _taken(monkeypatch, definitions.service, "set_parent")
    definitions._set_parent(_CTX, uuid4(), {"under": ""})
    assert calls[0]["command"].parent_account_id is None


def test_what_a_reseller_may_do_is_the_codes_typed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _taken(monkeypatch, definitions.service, "publish_authority")
    definitions._authority(_CTX, uuid4(), {"may_do": "sell, bill\nsupport"})
    assert tuple(calls[0]["command"].authority_codes) == ("bill", "sell", "support")
