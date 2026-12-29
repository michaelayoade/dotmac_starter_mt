"""A push address belongs to a sign-in (J57, J58). Not yet run."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import channels, push_addresses


def test_push_is_answered_by_the_kernel_and_by_no_contact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(push_addresses, "addresses", lambda *a: ["device-one"])
    monkeypatch.setattr(channels, "_ADDRESSES", [lambda *a: pytest.fail("a contact")])
    held = channels.person_addresses(None, uuid4(), uuid4(), "push")
    assert [one.value for one in held] == ["device-one"]


def test_forgetting_no_sign_in_touches_nothing() -> None:
    db = SimpleNamespace(execute=lambda *a: pytest.fail("a statement"))
    push_addresses.forget(db, tenant_id=uuid4(), session_ids=[])
