"""What the signer refuses, and that the web side holds nothing that signs."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_deployment_control import DeployHost, signer


def _order(**said: object) -> SimpleNamespace:
    values = {
        "id": uuid4(),
        "ordered_by": "platform-admin:a",
        "requested_by": "platform-admin:a",
        "second_person": False,
        "order": SimpleNamespace(operation="deploy", image="image@sha256:1"),
    }
    return SimpleNamespace(**{**values, **said})


def _releases(*images: str) -> SimpleNamespace:
    return SimpleNamespace(listed=lambda db: [SimpleNamespace(image=i) for i in images])


@pytest.fixture
def approver_is_fine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(signer, "approver_problem", lambda db, ref: None)


def test_an_approver_problem_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(signer, "approver_problem", lambda db, ref: "not an operator")
    assert signer.refusal(None, _order(), _releases("image@sha256:1")) == (
        "not an operator"
    )


@pytest.mark.usefixtures("approver_is_fine")
def test_a_second_person_and_a_listed_version_are_asked() -> None:
    listed = _releases("image@sha256:1")
    assert signer.refusal(None, _order(), listed) is None
    assert signer.refusal(None, _order(second_person=True), listed)
    other = _order(second_person=True, requested_by="platform-admin:b")
    assert signer.refusal(None, other, listed) is None
    assert signer.refusal(None, _order(), _releases()) == "its version is not listed"


@pytest.mark.usefixtures("approver_is_fine")
def test_the_orders_of_an_hour_are_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    signed: list[object] = []
    refused: list[object] = []
    waiting = tuple(
        _order(order=SimpleNamespace(operation="report", image=None, as_mapping=dict))
        for _ in range(3)
    )
    monkeypatch.setattr(signer.service, "unsigned_orders", lambda db: waiting)
    monkeypatch.setattr(signer.service, "signed_since", lambda db, moment: 1)
    monkeypatch.setattr(
        signer.service, "record_signature", lambda db, i, p, s: signed.append(i)
    )
    monkeypatch.setattr(
        signer.service, "refuse_unsigned", lambda db, i, why: refused.append(i)
    )
    key = SimpleNamespace(load=lambda db: SimpleNamespace(sign=lambda m: b"s"))
    monkeypatch.setattr(signer, "ORDER_KEY", key)
    assert signer.sign_waiting(None, _releases(), per_hour=3) == 2
    assert signed == [waiting[0].id, waiting[1].id]
    assert not refused


def test_a_listed_version_that_nobody_ordered_is_never_signed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Being in the list of versions is never a go to roll anything out."""
    monkeypatch.setattr(signer.service, "unsigned_orders", lambda db: ())
    monkeypatch.setattr(signer, "ORDER_KEY", None)  # not even the key is opened
    assert signer.sign_waiting(None, _releases("image@sha256:1"), per_hour=3) == 0


def test_the_web_host_has_only_the_public_half() -> None:
    fields = set(DeployHost.__dataclass_fields__)
    assert "order_public" in fields
    assert not {"order_seal", "order_key", "order_private"} & fields
