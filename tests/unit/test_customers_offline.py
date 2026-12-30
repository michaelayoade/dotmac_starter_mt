"""Offline customers: the message starts off, and unknown is never offline."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from dotmac_customers import offline
from dotmac_customers.manifest import module
from dotmac_kernel import point_calls
from dotmac_kernel.notice_road import NoticeDeclaration
from dotmac_network_access import settings
from dotmac_network_access.offline import SESSIONS, FeedSilent


def test_the_message_is_off_and_limited_by_default():
    assert offline.MESSAGE_ON.default is False
    assert offline.MESSAGE_EVERY_DAYS.default >= 1


def test_no_channel_is_named_by_the_notice():
    standard = NoticeDeclaration.__dataclass_fields__["channels"].default

    assert offline.DECLARATION.channels == standard


def test_network_and_services_are_not_dependencies():
    assert not {"services", "network_access", "subscriptions"} & set(
        module.dependencies
    )


def test_without_a_network_module_nobody_is_offline():
    from dotmac_services import offline as services_offline

    assert services_offline.OFFLINE.found(None, None, None) == []  # type: ignore[arg-type]


def test_switched_off_monitoring_gives_no_list_and_tells_nobody(monkeypatch):
    class Unseen:
        def unknown(self):
            return True

    monkeypatch.setattr(offline, "_sources", lambda point=None: [Unseen()])
    assert offline.refresh(None, uuid4(), _NOW) is False  # type: ignore[arg-type]
    assert offline._no_list(None).compare(offline.sa.true())  # type: ignore[arg-type]
    assert offline.NO_LIST in point_calls.left_out_said()


class _Db:
    def __init__(self, *answers):
        self.answers = list(answers)

    def execute(self, _statement):
        return self.answers.pop(0)


_NOW = datetime(2027, 1, 2, 12, tzinfo=UTC)


def _ago(minutes):
    return _NOW - timedelta(minutes=minutes)


def test_one_silent_access_server_does_not_make_its_customers_offline(monkeypatch):
    monkeypatch.setattr(settings, "same_start_seconds", lambda *a: 120)
    a, b = uuid4(), uuid4()
    db = _Db(
        [("north", _ago(1)), ("south", _ago(300))],
        [(str(a), "north", _ago(200), 0), (str(b), "south", _ago(300), 0)],
    )

    found = SESSIONS.offline_since(db, uuid4(), (a, b), now=_NOW, quiet_minutes=60)

    assert found == {a: _ago(200)}


def test_with_every_server_silent_nothing_is_known():
    db = _Db([("north", _ago(300))])

    with pytest.raises(FeedSilent):
        SESSIONS.offline_since(db, uuid4(), (), now=_NOW, quiet_minutes=60)


def test_there_is_an_upper_limit_and_a_most_per_run():
    assert offline.MESSAGE_NOT_AFTER_DAYS.default >= 1
    assert offline.MESSAGE_MOST.default >= 1
