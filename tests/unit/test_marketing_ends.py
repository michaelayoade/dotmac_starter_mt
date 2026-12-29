"""How marketing records end, and what is said before old messages go again."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import dotmac_campaigns.definitions as mailing
import dotmac_campaigns.manifest  # noqa: F401  (declares the kinds)
import dotmac_content.manifest  # noqa: F401
import pytest
from dotmac_campaigns import sending
from dotmac_campaigns.settings import UNKNOWN_DAYS
from dotmac_integration import failed
from dotmac_integration.connections import ConnectionRefused
from dotmac_kernel import doctype
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_template_studio import notice_service


@pytest.mark.parametrize(
    "code", ["campaign", "marketing_campaign", "post", "content_plan"]
)
def test_these_records_are_never_removed(code: str) -> None:
    kind, _ = doctype._KINDS[code]
    assert isinstance(kind.ends, doctype.Kept)


@pytest.mark.parametrize("code", ["campaign_member", "campaign_advert", "post_text"])
def test_these_are_removed_for_good(code: str) -> None:
    kind, _ = doctype._KINDS[code]
    assert isinstance(kind.ends, doctype.RemovedOnly)


def test_how_many_go_again_is_said_before_the_press(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        mailing, "count_unsent", stand_in(mailing.count_unsent, lambda *a: (7, 0))
    )
    ctx: Any = SimpleNamespace(db=None, tenant_id=uuid4())
    said = mailing._goes_again(ctx, str(uuid4()), {})
    assert said.rows == (("Given up before, sent again now (at most)", "7"),)
    kind, _ = doctype._KINDS["campaign"]
    shown = {a.code for a in kind.lifecycle.actions if a.works_out}
    assert shown == {"try_unsent"}


def test_no_days_means_unknown_messages_are_never_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert UNKNOWN_DAYS.default == 14
    monkeypatch.setattr(sending, "resolve", lambda *a, **k: 0)
    # nothing is read: the stand-in has no query at all
    assert sending.leave_old_unknown(SimpleNamespace(), uuid4(), None) == 0  # type: ignore[arg-type]


def test_messages_made_with_other_words_are_left_out_and_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        mailing, "count_unsent", stand_in(mailing.count_unsent, lambda *a: (2, 3))
    )
    ctx: Any = SimpleNamespace(db=None, tenant_id=uuid4())
    said = mailing._goes_again(ctx, str(uuid4()), {})
    assert said.rows[1] == ("Left out: made with other words than approved", "3")


@pytest.mark.parametrize(("now", "goes"), [("3/", True), ("4/", False)])
def test_a_given_up_message_goes_again_only_with_the_approved_words(
    monkeypatch: pytest.MonkeyPatch, now: str, goes: bool
) -> None:
    sequence = SimpleNamespace(
        approved_words="3/", template_slug="t", template_channel="email"
    )
    found: Any = SimpleNamespace(context={})
    db: Any = SimpleNamespace(
        get=lambda model, key: sequence if model is sending.CampaignStep else found
    )
    monkeypatch.setattr(
        sending, "approval_on", stand_in(sending.approval_on, lambda *a: True)
    )
    monkeypatch.setattr(sending, "words", stand_in(sending.words, lambda *a: now))
    monkeypatch.setattr(
        sending.Templates,
        "render",
        stand_in(
            sending.Templates.render, lambda *a: SimpleNamespace(fingerprint_sha256="x")
        ),
    )
    step: Any = SimpleNamespace(step_id=uuid4(), recipient_id=uuid4())
    intent: Any = SimpleNamespace(rendered_fingerprint="x")
    assert sending._as_approved(db, uuid4(), step, intent) is goes


def test_a_message_waiting_on_another_connection_is_not_put_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        failed,
        "requeue_dead_dispatch",
        stand_in(
            failed.requeue_dead_dispatch,
            lambda *a, **k: SimpleNamespace(requeued=False),
        ),
    )
    row: Any = SimpleNamespace(payload_json={"dispatch_id": str(uuid4())})
    with pytest.raises(ConnectionRefused):
        failed._requeue(None, uuid4(), row, uuid4(), "again", False)


@pytest.mark.parametrize(
    ("status", "again_days_ago", "left"),
    [
        ("dead", None, True),
        ("dead", 30, True),
        ("dead", 1, False),
        ("pending", None, False),
    ],
)
def test_only_a_message_still_unknown_and_not_sent_again_lately_is_left(
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    again_days_ago: int | None,
    left: bool,
) -> None:
    now = datetime.now(UTC)
    again = None if again_days_ago is None else now - timedelta(days=again_days_ago)
    row = SimpleNamespace(dispatch_id=uuid4())
    monkeypatch.setattr(
        notice_service,
        "_raised",
        stand_in(notice_service._raised, lambda *a: [(row, status)]),
    )
    monkeypatch.setattr(
        notice_service,
        "outcome_is_unknown",
        stand_in(notice_service.outcome_is_unknown, lambda *a: True),
    )
    monkeypatch.setattr(
        notice_service,
        "requeued_at",
        stand_in(notice_service.requeued_at, lambda *a: again),
    )
    said = notice_service.message_unknown_before(
        SimpleNamespace(),
        uuid4(),
        "made.up",
        "key",
        now - timedelta(days=14),  # type: ignore[arg-type]
    )
    assert said is left
