"""A stop rests only on a warning that reached the customer, for an invoice still
chased since: X1 to X4."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_collections import chasing, chasing_screens, settings
from dotmac_kernel.testing.stand_ins import stand_in

TODAY = date(2027, 3, 10)


def _case(**warned: str) -> SimpleNamespace:
    return SimpleNamespace(
        warned=dict(warned),
        waited=dict(warned),
        tries={},
        stopped_at=None,
        stopped_for=[],
        needs_person=None,
        free_since=datetime(2027, 3, 1, tzinfo=UTC),
    )


def test_a_settled_invoice_loses_its_warning_and_its_wait() -> None:
    case = _case(paid="2027-03-01", open="2027-03-01")
    chasing._forget_settled(case, [SimpleNamespace(ref="open")])
    assert case.warned == case.waited == {"open": "2027-03-01"}


def _asked(
    monkeypatch, state: str, handed: date | None = None, *, anyway=False, **kept
):
    case = _case(one="2027-03-01")
    vars(case).update(kept)
    monkeypatch.setattr(
        chasing, "notice_state", stand_in(chasing.notice_state, lambda *a: state)
    )
    at = None if handed is None else datetime.combine(handed, datetime.min.time(), UTC)
    monkeypatch.setattr(
        chasing,
        "notice_accepted_at",
        stand_in(chasing.notice_accepted_at, lambda *a: at),
    )
    monkeypatch.setattr(chasing, "company_day", lambda db, t, when: when.date())
    debt = SimpleNamespace(ref="one", customer_id=uuid4(), account_id=uuid4())
    plan = SimpleNamespace(stop_when_not_reached=anyway)
    now = datetime.combine(TODAY, datetime.min.time(), UTC)
    found = chasing._warned_on(None, uuid4(), plan, case, debt, TODAY, now)
    return found[0], case


def test_the_days_count_from_the_handover(monkeypatch) -> None:
    counted, _ = _asked(monkeypatch, "accepted", date(2027, 3, 8))
    assert counted == date(2027, 3, 8)


def test_a_waiting_warning_counts_for_nothing_yet(monkeypatch) -> None:
    counted, case = _asked(monkeypatch, "")
    assert counted is None and case.warned and case.needs_person is None


@pytest.mark.parametrize("anyway", [False, True])
def test_no_message_behind_it_means_it_is_given_again(monkeypatch, anyway) -> None:
    counted, case = _asked(monkeypatch, "unknown", anyway=anyway)
    assert counted is None and case.warned == {} and case.needs_person


def test_a_failed_warning_is_listed_and_given_again(monkeypatch) -> None:
    counted, case = _asked(monkeypatch, "failed")
    assert counted is None and case.warned == {} and case.needs_person


def test_a_warning_from_before_something_blocked_the_stop_no_longer_counts(
    monkeypatch,
) -> None:
    resumed = datetime(2027, 3, 9, tzinfo=UTC)
    counted, case = _asked(
        monkeypatch, "accepted", date(2027, 3, 2), free_since=resumed
    )
    assert counted is None and case.warned == {}


def test_a_stop_already_made_keeps_its_day(monkeypatch) -> None:
    counted, _ = _asked(
        monkeypatch,
        "accepted",
        date(2027, 3, 9),
        stopped_at=datetime(2027, 3, 9, tzinfo=UTC),
        stopped_for=["one"],
    )
    assert counted == date(2027, 3, 1)


@pytest.mark.parametrize(("queued", "listed"), [(9, False), (1, True)])
def test_a_warning_waiting_more_than_a_day_is_listed(
    monkeypatch, queued, listed
) -> None:
    said = {"one": date(2027, 3, queued).isoformat()}
    _, case = _asked(monkeypatch, "", warned=said)
    assert bool(case.needs_person) is listed


def test_each_refusal_is_counted_until_no_more_are_sent(monkeypatch) -> None:
    _, case = _asked(monkeypatch, "rejected", tries={"one": {"failed": 2}})
    assert chasing._failed(case, "one") == chasing.MOST_FAILED


@pytest.mark.parametrize(("state", "refused"), [("unknown", False), ("", True)])
def test_the_stop_switch_is_refused_while_a_warning_cannot_be_followed(
    monkeypatch, state, refused
) -> None:
    with pytest.raises(ValueError, match="not said yes"):
        settings._may_stop(None, uuid4(), True)
    monkeypatch.setattr(settings, "STOPS_READY", True)
    monkeypatch.setattr(
        settings, "notice_state", stand_in(settings.notice_state, lambda *a: state)
    )
    if refused:
        with pytest.raises(ValueError, match="can't be switched on"):
            settings._may_stop(None, uuid4(), True)
    else:
        settings._may_stop(None, uuid4(), True)
    settings._may_stop(None, uuid4(), False)  # switching off is always taken
    with pytest.raises(ValueError, match="for itself"):
        settings._may_stop(None, None, True)


@pytest.mark.parametrize(
    ("state", "handed", "counted"),
    [
        ("failed", None, None),
        ("", None, None),
        ("accepted", date(2027, 3, 9), date(2027, 3, 9)),
    ],
    ids=["failed", "waiting", "handed over"],
)
def test_an_invoice_warned_after_the_stop_needs_a_warning_that_arrived(
    monkeypatch, state, handed, counted
) -> None:
    stopped = datetime(2027, 3, 2, tzinfo=UTC)
    said, _ = _asked(
        monkeypatch,
        state,
        handed,
        stopped_at=stopped,
        warned={"one": "2027-03-05"},
    )
    assert said == counted


@pytest.mark.parametrize(
    ("state", "failures"), [("failed", 0), ("rejected", 1), ("suppressed", 1)]
)
def test_only_a_refusal_of_the_address_counts(monkeypatch, state, failures) -> None:
    _, case = _asked(monkeypatch, state)
    assert case.warned == {} and chasing._failed(case, "one") == failures


@pytest.mark.parametrize(("state", "kept"), [("", True), ("failed", False)])
def test_stopping_anyway_counts_only_a_warning_that_could_not_be_sent(
    monkeypatch, state, kept
) -> None:
    counted, case = _asked(monkeypatch, state, anyway=True)
    assert (counted is None) is kept
    # full days run from when it was first seen not to have gone
    assert ("unsent" in case.tries.get("one", {})) is not kept
    assert counted == (None if kept else TODAY)


def test_the_run_is_never_further_apart_than_it_may_look_away() -> None:
    jobs = chasing_screens.module_with_chasing.jobs
    job = next(j for j in jobs if j.code == "chase_overdue")
    assert timedelta(seconds=job.max_interval_seconds) < chasing._LOOKED_AWAY
