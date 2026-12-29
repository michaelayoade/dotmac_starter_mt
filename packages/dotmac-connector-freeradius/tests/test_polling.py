"""Poll cursor, event mapping and fingerprint stability."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from dotmac_connector_freeradius.polling import (
    FreeRadiusPollError,
    FreeRadiusPollHandler,
)
from dotmac_connector_freeradius.ports import AccountingRow, PostAuthRow

NOW = datetime(2026, 10, 27, 10, 0, tzinfo=UTC)


def _row(row_id: int, *, stopped=None, updated=NOW, user="user@dotmac", **said):
    return AccountingRow(
        row_id,
        user,
        "10.0.0.1",
        f"sess-{row_id}",
        f"u-{row_id}",
        10,
        20,
        60,
        NOW,
        updated,
        stopped,
        **said,
    )


def _changed(row):
    said = (row.started_at, row.updated_at, row.stopped_at)
    return max(at for at in said if at is not None)


class FakeDb:
    def __init__(self, postauth=(), acct=()) -> None:
        self._postauth = postauth
        self.acct = list(acct)

    def poll_postauth(self, *, after_id, limit):
        return tuple(r for r in self._postauth if r.row_id > after_id)[:limit]

    def changed_accounting(self, *, after, upto, limit):
        found = sorted(self.acct, key=lambda r: (_changed(r), r.row_id))
        return tuple(
            r
            for r in found
            if (after is None or (_changed(r), r.row_id) > after)
            and (upto is None or _changed(r) <= upto)
        )[:limit]

    def accounting_after(self, *, after_id, limit):
        found = sorted(self.acct, key=lambda r: r.row_id)
        return tuple(r for r in found if r.row_id > after_id)[:limit]

    def open_accounting(self, *, after_id, limit):
        return tuple(
            r for r in self.acct if r.stopped_at is None and r.row_id > after_id
        )[:limit]


POSTAUTH = (
    PostAuthRow(1, "user@dotmac", "Access-Accept", NOW, "10.0.0.1"),
    PostAuthRow(2, "", "Access-Accept", NOW, "10.0.0.1"),
    PostAuthRow(3, "bad@dotmac", "Access-Reject", NOW, "10.0.0.1"),
)
ACCT = (
    _row(1),
    _row(2, stopped=NOW + timedelta(minutes=1), terminate_cause="NAS-Reboot"),
    _row(3, user=""),
)


def _handler(db: FakeDb | None = None) -> FreeRadiusPollHandler:
    held = db or FakeDb(POSTAUTH, ACCT)
    return FreeRadiusPollHandler(
        db_factory=lambda config, secrets: held,
        now=lambda: NOW + timedelta(minutes=2),
    )


def _accounting(events):
    return [e for e in events if e.event_type == "accounting"]


def test_poll_maps_events_skips_junk_and_advances_past_it() -> None:
    events, cursor = _handler().poll(None, config={}, secrets={})
    kinds = [
        (e.event_type, e.payload.get("outcome") or e.payload.get("event_kind"))
        for e in events
    ]
    assert kinds == [
        ("authentication", "accepted"),
        ("authentication", "rejected"),
        ("accounting", "start"),
        ("accounting", "stop"),
    ]
    assert _accounting(events)[1].payload["reason_code"] == "server-restarted"
    assert '"postauth_id":3' in cursor
    # read again, unchanged rows are the same events
    again, _ = _handler().poll(cursor, config={}, secrets={})
    assert {e.provider_event_id for e in again} == {
        e.provider_event_id for e in _accounting(events)
    }


def test_an_open_session_that_changed_is_a_new_event() -> None:
    db = FakeDb(acct=[_row(1)])
    (first,), cursor = _handler(db).poll(None, config={}, secrets={})
    db.acct = [_row(1, updated=NOW - timedelta(days=9))]  # behind the cursor
    (again,), _ = _handler(db).poll(cursor, config={}, secrets={})
    assert again.provider_event_id != first.provider_event_id


def test_the_event_id_follows_what_the_engine_says_it_was_read_with() -> None:
    def ids(**config: object) -> set[str]:
        events, _ = _handler().poll(None, config=config, secrets={})
        return {e.provider_event_id for e in _accounting(events)}

    assert ids(_read_as="one") != ids(_read_as="two")
    # the engine's word, not the settings: id and origin change together
    assert ids(_read_as="one") == ids(_read_as="one", poll_limit=999)


def test_the_cursor_never_passes_the_present() -> None:
    ahead = NOW + timedelta(days=30)
    db = FakeDb(acct=[_row(1), _row(2, updated=ahead)])
    result = _handler(db).poll_job("", None, config={}, secrets={})
    assert result.unread == ("server_clock_off",)
    assert ahead.isoformat() not in result.next_cursor


def test_a_report_read_under_a_flagged_clock_says_so_and_is_another_report() -> None:
    off = FakeDb(acct=[_row(1), _row(2, updated=NOW + timedelta(seconds=300))])
    flagged = _accounting(_handler(off).poll(None, config={}, secrets={})[0])
    good = _accounting(
        _handler(FakeDb(acct=[_row(1)])).poll(None, config={}, secrets={})[0]
    )
    assert [e.payload.get("clock_off") for e in flagged] == [True]
    assert "clock_off" not in good[0].payload
    assert good[0].payload["fingerprint"] != flagged[0].payload["fingerprint"]


def test_a_row_with_a_negative_counter_is_refused_by_itself() -> None:
    bad = replace(_row(1), input_octets=-1)
    result = _handler(FakeDb(acct=[bad, _row(2)])).poll_job(
        "", None, config={}, secrets={}
    )
    assert [e.payload["session_ref"] for e in _accounting(result.events)] == ["sess-2"]
    assert result.unread == ("row_1_negative_counter",)


def test_a_row_dated_ahead_waits_for_its_time() -> None:
    db = FakeDb(acct=[_row(1), _row(2, updated=NOW + timedelta(days=1))])
    events, _ = _handler(db).poll(None, config={}, secrets={})
    assert [e.payload["session_ref"] for e in _accounting(events)] == ["sess-1"]


def test_fingerprints_are_stable_across_polls() -> None:
    first, _ = _handler().poll(None, config={}, secrets={})
    second, _ = _handler().poll(None, config={}, secrets={})
    assert [e.payload["fingerprint"] for e in first] == [
        e.payload["fingerprint"] for e in second
    ]


def test_a_partial_cursor_is_refused() -> None:
    with pytest.raises(FreeRadiusPollError, match="exactly"):
        _handler().poll('{"postauth_id": 1}', config={}, secrets={})
    with pytest.raises(FreeRadiusPollError, match="canonical JSON"):
        _handler().poll("not-json", config={}, secrets={})


def test_a_stop_left_on_a_row_used_again_hides_no_later_update() -> None:
    again = replace(
        _row(1),
        started_at=NOW,
        updated_at=NOW + timedelta(minutes=1),
        stopped_at=NOW - timedelta(hours=1),
    )
    (event,) = _accounting(
        _handler(FakeDb(acct=[again])).poll(None, config={}, secrets={})[0]
    )
    said = event.payload
    assert said["observed_at"] == again.updated_at.isoformat()
    assert (said["started_at"], said["updated_at"], said["stopped_at"]) == (
        NOW.isoformat(),
        again.updated_at.isoformat(),
        again.stopped_at.isoformat(),
    )
