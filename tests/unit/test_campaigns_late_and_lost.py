"""A late answer, a connection removed during a mailing, and a second try."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_campaigns import service
from dotmac_campaigns.contracts import CampaignStatus
from dotmac_integration import messages
from dotmac_kernel.delivery import DeliveryDeferred
from dotmac_kernel.delivery_models import DISPATCH_PENDING
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_template_studio import notice_service


class _Cancelled:
    """Holds only the cancelled mailing: reading anything further fails."""

    def get(self, _model: type, _key: object) -> object:
        return SimpleNamespace(status=CampaignStatus.CANCELLED.value)


def test_a_late_answer_on_a_cancelled_mailing_plans_nothing() -> None:
    service._materialize_successor(
        _Cancelled(),  # type: ignore[arg-type]
        tenant_id=uuid4(),
        current=SimpleNamespace(campaign_id=uuid4(), step_id=uuid4()),  # type: ignore[arg-type]
        timers=None,  # type: ignore[arg-type]
        occurred_at=datetime.now(UTC),
    )


class _Row:
    def __init__(self, row: object) -> None:
        self.row = row

    def scalar_one_or_none(self) -> object:
        return self.row


class _Queued:
    def __init__(self, status: str) -> None:
        self.status = status

    def execute(self, _statement: object) -> _Row:
        return _Row(SimpleNamespace(status=self.status))


def _handed(status: str, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    done: list[str] = []
    message = SimpleNamespace(
        channel="email",
        address="a@example.test",
        category="marketing",
        connection=None,
    )
    monkeypatch.setattr(
        messages,
        "load_for_sending",
        stand_in(
            messages.load_for_sending, lambda *a: SimpleNamespace(message=message)
        ),
    )
    monkeypatch.setattr(messages.consent, "suppression_reason", lambda *a, **k: None)
    monkeypatch.setattr(
        messages, "_sender", stand_in(messages._sender, lambda *a: None)
    )
    for name in ("settle_dispatch", "enqueue_delivery"):
        monkeypatch.setattr(messages, name, lambda *a, _n=name, **k: done.append(_n))
    event: Any = SimpleNamespace(
        tenant_id=uuid4(), payload={"dispatch_id": str(uuid4())}
    )
    messages.hand_over(event, _Queued(status))
    return done


def test_with_the_connection_removed_the_message_waits_unsettled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(DeliveryDeferred):
        _handed(DISPATCH_PENDING, monkeypatch)


def test_a_message_handled_already_is_not_sent_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _handed("sent", monkeypatch) == []


@pytest.mark.parametrize(("unknown", "sends"), [(True, 0), (False, 1)])
def test_only_a_message_that_surely_never_left_is_sent_again(
    monkeypatch: pytest.MonkeyPatch, unknown: bool, sends: int
) -> None:
    asked: list[object] = []

    def requeue(*_a: object, **said: Any) -> None:
        # the kernel refuses a maybe-arrived message unless a person accepts it
        assert (
            "acknowledge_possible_duplicate" not in said
            or not said["acknowledge_possible_duplicate"]
        )
        if unknown:
            raise notice_service.CannotSendAgain("may have arrived")
        asked.append(said)

    monkeypatch.setattr(
        notice_service,
        "_raised",
        stand_in(
            notice_service._raised, lambda *a: [(SimpleNamespace(id=uuid4()), "dead")]
        ),
    )
    monkeypatch.setattr(
        notice_service, "send_again", stand_in(notice_service.send_again, requeue)
    )
    assert (
        notice_service.send_raised_again(
            None,  # type: ignore[arg-type]
            uuid4(),
            "campaigns.email",
            "campaigns:k",
            actor_party_id=uuid4(),
        )
        == sends
    )
    assert len(asked) == sends


@pytest.mark.parametrize(
    ("state", "audits", "receipts"),
    [("dead_letter", 0, 1), ("reconciliation_required", 1, 0)],
)
def test_a_give_up_in_the_integrator_comes_back_to_the_message(
    monkeypatch: pytest.MonkeyPatch, state: str, audits: int, receipts: int
) -> None:
    done: dict[str, list[Any]] = {"settled": [], "audit": [], "receipt": []}
    message = SimpleNamespace(channel="email", address="a", request_fingerprint="f")
    monkeypatch.setattr(
        messages,
        "load_dispatch",
        stand_in(messages.load_dispatch, lambda *a: SimpleNamespace(message=message)),
    )
    monkeypatch.setattr(
        messages,
        "settle_dispatch",
        stand_in(
            messages.settle_dispatch, lambda *a: done["settled"].append(a[-1]) or True
        ),
    )
    monkeypatch.setattr(
        messages, "write_audit_event", lambda *a, **k: done["audit"].append(k)
    )
    monkeypatch.setattr(
        messages,
        "record_receipt",
        stand_in(messages.record_receipt, lambda *a, **k: done["receipt"].append(k)),
    )
    delivery = SimpleNamespace(
        tenant_id=uuid4(), payload_json={"dispatch_id": str(uuid4())}, state=state
    )
    outcome: Any = SimpleNamespace(error_code="timeout", status=None)
    messages.record(None, delivery, outcome, connector_key="any")
    assert done["settled"] == ["dead"]
    assert (len(done["audit"]), len(done["receipt"])) == (audits, receipts)
    assert all(found["response_code"] == "timeout" for found in done["receipt"])


@pytest.mark.parametrize(
    ("dispatch", "said"), [("pending", ""), ("dead", "failed"), ("failed", "failed")]
)
def test_a_message_sent_again_waits_whatever_its_old_receipt_says(
    monkeypatch: pytest.MonkeyPatch, dispatch: str, said: str
) -> None:
    row = SimpleNamespace(dispatch_id=uuid4(), status="queued")
    db: Any = SimpleNamespace(scalars=lambda q: [row], scalar=lambda q: dispatch)
    monkeypatch.setattr(
        notice_service,
        "latest_receipt_for_dispatch",
        stand_in(
            notice_service.latest_receipt_for_dispatch,
            lambda *a, **k: SimpleNamespace(status="failed"),
        ),
    )
    assert notice_service.message_state(db, uuid4(), "made.up", "key") == said
