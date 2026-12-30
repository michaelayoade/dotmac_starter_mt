"""The requester approves their own disposal unless the company says another
person does."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_assets import actions, manifest
from dotmac_assets.models import AssetDisposal


@pytest.mark.parametrize(
    ("switched_on", "own", "why"),
    [(False, True, ""), (True, True, "Another person"), (True, False, "")],
)
def test_the_action_follows_the_setting(monkeypatch, switched_on, own, why) -> None:
    requester = uuid4()
    disposal = SimpleNamespace(tenant_id=uuid4(), requested_by_id=requester)
    locked = SimpleNamespace(
        actor_id=str(requester if own else uuid4()),
        tenant_id=disposal.tenant_id,
        one=lambda model: SimpleNamespace(),
    )
    monkeypatch.setattr(actions, "_session", lambda row: None)
    monkeypatch.setattr(actions, "resolve", lambda *a, **k: switched_on)
    monkeypatch.setattr(actions, "_without_books", False)
    monkeypatch.setattr(actions, "_values", lambda *a: True)

    refused = actions._may_approve(locked, disposal) or ""

    assert ("Another person" in refused) is bool(why)


def test_the_list_bars_nothing_while_the_setting_is_off(monkeypatch) -> None:
    monkeypatch.setattr(manifest, "resolve", lambda *a, **k: False)

    assert str(manifest._own_request(None, uuid4(), uuid4())) == "false"


def test_a_disposal_only_asked_for_is_not_completed() -> None:
    book = next(a for a in AssetDisposal.__kind__.lifecycle.actions if a.code == "book")

    assert book.from_states == ("approved",)
