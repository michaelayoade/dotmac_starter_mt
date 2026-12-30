"""One page per poll; anything wrong raises a verdict and returns no cursor.

The other application is a real HTTP server here; ``connect`` is the seam that
sends the checked address to it. How a connection is made and bounded is tested
with ``checked_connection`` itself.
"""

from __future__ import annotations

import base64
import json
import logging
import socket
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from dotmac_connector_app_feed import (
    CAPABILITY,
    DELETED_EVENT,
    FILE_CAPABILITY,
    PLUGIN,
    RECORD_EVENT,
    AppFeedPlugin,
    FeedError,
    FeedNeedsPerson,
    FeedSourceUnfinished,
    FeedStop,
    FeedTryAgain,
)
from dotmac_integration.app_feed import (
    CHECKSUM_HEADER,
    FEED_FORMAT,
    FIELDS_HEADER,
    FORMAT_HEADER,
    RESOURCE_HEADER,
    RESTORE_HEADER,
    SOURCE_HEADER,
)
from dotmac_integration.outcomes import poll_outcome
from dotmac_integration.polling import PollConnectorRaised
from dotmac_integration.spi import (
    JobPollHandler,
    PollPlugin,
    QueryRequest,
    QueryStatus,
)

KEY = "made-up-read-key"
SECRETS = {"app_feed_key": KEY}
ADDRESS = "127.0.0.1"  # plain HTTP is a developer's, to this computer only


def _config(**changes):
    config = {
        "address": ADDRESS,
        "port": 443,
        "source_application": "alpha",
        "page_size": 3,
        "_developer_mode": True,  # what the engine of a developer hands over
        "_network_targets": [
            {
                "cidr": "127.0.0.0/8",
                "protocol": "tcp",
                "first_port": 443,
                "last_port": 443,
            }
        ],
    }
    config.update(changes)
    return config


def _stamp(second: int) -> str:
    return f"2026-01-02T03:04:{second:02d}.000000+00:00"


def _item(ident="a", version=1, second=1, **changes):
    item = {
        "id": ident,
        "version": version,
        "deleted": False,
        "updated_at": _stamp(second),
        "record": {"name": "Made Up Person"},
    }
    item.update(changes)
    return item


def _deletion(ident="b", version=2, second=2):
    return {
        "id": ident,
        "version": version,
        "deleted": True,
        "updated_at": _stamp(second),
        "deleted_at": _stamp(second),
    }


def _page(items, cursor, **changes):
    page = {
        "items": items,
        "next_cursor": cursor,
        "has_more": False,
        "horizon": datetime.now(UTC).isoformat(),
        "fence": "complete",
    }
    page.update(changes)
    return page


def _headers(**changes):
    headers = {
        FORMAT_HEADER: FEED_FORMAT,
        SOURCE_HEADER: "alpha",
        RESOURCE_HEADER: "things",
    }
    headers.update(changes)
    return {k: v for k, v in headers.items() if v is not None}


def _reply(body=b"", status=200, headers=None):
    return status, _headers() if headers is None else headers, body


class Other:
    """The other application: the queued answers, and what it was asked."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.seen: list[tuple[str, dict[str, str]]] = []
        self.asked: list[tuple[str, int]] = []

    def connect(self, address, timeout):
        self.asked.append(address)
        other = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                other.seen.append((self.path, dict(self.headers)))
                answer = other.answers.pop(0)
                if isinstance(answer, dict):
                    answer = _reply(json.dumps(answer).encode())
                status, headers, body = answer
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)

        def serve_one():
            server.handle_request()
            server.server_close()

        threading.Thread(target=serve_one, daemon=True).start()
        return socket.create_connection(server.server_address, timeout)


def _handler(other: Other, **seams):
    plugin = AppFeedPlugin(connect=other.connect, **seams)
    return plugin.poll_handler_for(CAPABILITY)


def _poll(other: Other, cursor=None, *, config=None, secrets=None, job="things"):
    page = _handler(other).poll_job(
        job,
        cursor,
        config=config or _config(),
        secrets=SECRETS if secrets is None else secrets,
    )
    return page.events, page.next_cursor


def test_the_plugin_is_a_poll_connector() -> None:
    assert isinstance(PLUGIN, PollPlugin)
    handler = PLUGIN.poll_handler_for(CAPABILITY)
    assert isinstance(handler, JobPollHandler)
    with pytest.raises(FeedStop):  # the list is the job's: none without one
        handler.poll(None, config=_config(), secrets=SECRETS)


def test_each_job_reads_its_own_list_and_has_more_is_carried() -> None:
    page = _page([_item()], "after-a", has_more=True)
    staff = _reply(
        json.dumps(page).encode(), headers=_headers(**{RESOURCE_HEADER: "staff"})
    )
    other = Other(staff)
    found = _handler(other).poll_job("staff", None, config=_config(), secrets=SECRETS)

    assert found.has_more is True
    assert found.events[0].provider_event_id == "staff:a:1"
    assert found.events[0].payload["resource"] == "staff"
    assert other.seen[0][0] == "/api/v1/staff/changes?limit=3"


def test_a_job_key_cannot_choose_a_path() -> None:
    other = Other()
    with pytest.raises(FeedStop) as caught:
        _poll(other, job="../x")
    assert caught.value.code == "job_key_invalid" and other.asked == []


def test_records_and_deletions_become_events_and_the_cursor_moves() -> None:
    other = Other(
        _page([_item("a"), _deletion("b")], "after-b"),
        _page([_item("a", version=2, second=3)], "after-a2"),
        _page([], "after-a2"),
    )
    events, cursor = _poll(other)
    assert [(e.provider_event_id, e.event_type) for e in events] == [
        ("things:a:1", RECORD_EVENT),
        ("things:b:2", DELETED_EVENT),
    ]
    assert events[0].payload["source_application"] == "alpha"
    assert events[1].payload["deleted"] is True and "record" not in events[1].payload
    events, cursor = _poll(other, cursor)
    assert [e.provider_event_id for e in events] == ["things:a:2"]
    assert _poll(other, cursor) == ((), cursor)

    (first, headers), (second, _), _ = other.seen
    assert first == "/api/v1/things/changes?limit=3"
    assert headers["X-Api-Key"] == KEY
    assert parse_qs(urlsplit(second).query)["after"] == ["after-b"]
    assert other.asked == [(ADDRESS, 443)] * 3


def test_an_empty_list_stays_at_the_beginning() -> None:
    assert _poll(Other(_page([], None))) == ((), None)


def _accepted_once():
    return _poll(Other(_page([_item("b", second=5)], "after-b")))[1]


@pytest.mark.parametrize(
    ("page", "code"),
    [
        (_page([_item("c", second=6)], "after-b"), "cursor_stands_still"),
        (_page([], "somewhere-else"), "cursor_moved_without_items"),
        (_page([_item("c", second=4)], "after-c"), "cursor_went_back"),
        (
            _page([_item("c", second=7), _item("d", second=6)], "after-d"),
            "cursor_went_back",
        ),
        (_page([_item("b", second=5)], "after-c"), "repeated_item"),
        (_page([_item("c", second=6), _item("c", second=6)], "x"), "repeated_item"),
        (
            _page([_item(str(n), second=6) for n in range(4)], "after-3"),
            "too_many_items",
        ),
        (
            _page([_item("c", second=6)], "x", fence="pg_stat_activity"),
            "incomplete_fence",
        ),
    ],
)
def test_a_list_that_looks_wrong_asks_a_person(page, code) -> None:
    cursor = _accepted_once()
    with pytest.raises(FeedNeedsPerson) as caught:
        _poll(Other(page), cursor)
    assert caught.value.code == code
    assert _engine_says(caught.value) == ("ask_person", "answer_unusable")


def _engine_says(raised: FeedError) -> tuple[str, str]:
    """What the engine makes of it, from the pair it keeps of an exception."""
    kept = PollConnectorRaised(type(raised).__name__, raised.engine_outcome)
    return poll_outcome(kept)


@pytest.mark.parametrize("mark", ["restored", None])
def test_another_restore_mark_reaches_the_engine_as_itself(mark) -> None:
    """D-2508: under another word nobody is offered "Confirm it is right"."""

    def page(items: list, cursor: str, said: str | None) -> tuple:
        return _reply(
            json.dumps(_page(items, cursor)).encode(),
            headers=_headers(**{RESTORE_HEADER: said}),
        )

    other = Other(
        page([_item("b", second=5)], "after-b", "real"),
        page([_item("c", second=6)], "after-c", mark),
    )
    _, cursor = _poll(other)
    with pytest.raises(FeedNeedsPerson) as caught:
        _poll(other, cursor)
    assert _engine_says(caught.value) == ("ask_person", "source_restored")


@pytest.mark.parametrize(
    ("answer", "verdict", "code"),
    [
        (_reply(status=401), FeedStop, "login_refused"),
        (_reply(status=403), FeedStop, "login_refused"),
        (_reply(status=404), FeedStop, "no_such_list"),
        (_reply(status=409), FeedTryAgain, "http_409"),
        (_reply(status=429), FeedTryAgain, "http_429"),
        (_reply(status=500), FeedTryAgain, "http_500"),
        (_reply(status=503), FeedTryAgain, "http_503"),
        (_reply(status=400), FeedNeedsPerson, "request_refused"),
        (
            _reply(status=302, headers={"Location": "https://192.0.2.99/"}),
            FeedStop,
            "redirect_refused",
        ),
        (_reply(b'{"items": [{"id"'), FeedTryAgain, "cut_off_page"),
        (_reply(b'{"items": []}'), FeedStop, "unknown_shape"),
        (_reply(b" " * 2048), FeedNeedsPerson, "answer_too_large"),
    ],
)
def test_each_failure_has_its_verdict(answer, verdict, code) -> None:
    other = Other(answer)
    with pytest.raises(verdict) as caught:
        _poll(other, config=_config(max_response_bytes=1024))
    assert caught.value.code == code
    assert len(other.seen) == 1  # no retry, no redirect followed


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({SOURCE_HEADER: "beta"}, "wrong_application"),
        ({SOURCE_HEADER: None}, "wrong_application"),
        ({RESOURCE_HEADER: "others"}, "wrong_resource"),
        ({RESOURCE_HEADER: None}, "wrong_resource"),
        ({FORMAT_HEADER: "2"}, "unknown_format"),
        ({FORMAT_HEADER: None}, "unknown_format"),
    ],
)
def test_a_page_from_elsewhere_or_of_another_format_is_refused(changes, code) -> None:
    body = json.dumps(_page([_item()], "after-a")).encode()
    with pytest.raises(FeedStop) as caught:
        _poll(Other(_reply(body, headers=_headers(**changes))))
    assert caught.value.code == code


@pytest.mark.parametrize(
    ("config", "code"),
    [
        (_config(_network_targets=[]), "target_refused"),
        ({k: v for k, v in _config().items() if k[0] != "_"}, "target_refused"),
        (_config(address="203.0.113.7"), "target_refused"),
        (_config(port=8443), "target_refused"),
        (_config(tls=False), "config_invalid"),
        (_config(url="https://example.org"), "config_invalid"),
        (_config(resource="things"), "config_invalid"),
        (_config(page_size=True), "config_invalid"),
    ],
)
def test_nothing_is_sent_outside_the_connection(config, code) -> None:
    other = Other()
    with pytest.raises(FeedStop) as caught:
        _poll(other, config=config)
    assert caught.value.code == code and other.asked == []


def test_without_the_key_nothing_is_sent() -> None:
    other = Other()
    with pytest.raises(FeedStop):
        _poll(other, secrets={})
    assert other.asked == []


def test_a_damaged_stored_cursor_asks_a_person() -> None:
    other = Other()
    with pytest.raises(FeedNeedsPerson):
        _poll(other, "not-a-cursor")
    assert other.asked == []


def test_neither_errors_nor_logs_carry_records_or_the_key(caplog) -> None:
    caplog.set_level(logging.DEBUG)
    bad = _page([_item(extra="Made Up Person")], "x")
    with pytest.raises(FeedStop) as caught:
        _poll(Other(bad))
    assert caught.value.__cause__ is None
    for text in (repr(caught.value), caplog.text):
        assert "Made Up" not in text and KEY not in text


def test_the_connection_check_does_no_io() -> None:
    other = Other()
    plugin = AppFeedPlugin(connect=other.connect)
    ok = plugin.validate_connection(config=_config(), secrets=SECRETS)
    assert [d.code for d in ok] == ["config_valid", "plain_tcp_unencrypted"]
    missing = plugin.validate_connection(config=_config(), secrets={})
    assert [d.ok for d in missing] == [False]
    assert other.asked == []


def _resolver(*addresses):
    def resolve(host, port, **kwargs):
        return [(2, 1, 6, "", (address, port)) for address in addresses]

    return resolve


def _poll_name(other, resolve, **changes):
    return _handler(other, resolve=resolve).poll_job(
        "things",
        None,
        config=_config(address="localhost", **changes),
        secrets=SECRETS,
    )


def test_a_name_is_checked_again_at_every_poll() -> None:
    other = Other(_page([], None))
    _poll_name(other, _resolver("127.0.0.1"))
    assert other.asked == [("127.0.0.1", 443)]

    for answers in (("203.0.113.7",), ("127.0.0.1", "203.0.113.7")):
        with pytest.raises(FeedStop) as caught:
            _poll_name(other, _resolver(*answers))
        assert caught.value.code == "target_refused"
    assert len(other.asked) == 1


def test_a_name_that_does_not_resolve_is_tried_again() -> None:
    with pytest.raises(FeedTryAgain) as caught:
        _poll_name(Other(), _resolver())
    assert caught.value.code == "name_not_resolved"


def _behind(minutes: int) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat()


@pytest.mark.parametrize(
    ("lag", "minutes", "held"),
    [
        (None, 14, False),
        (None, 16, True),
        (60, 45, False),
        (5, 6, True),
    ],
)
def test_a_list_far_behind_counts_as_failed(lag, minutes, held) -> None:
    since = _behind(minutes)
    other = Other(_page([], None, horizon=since))
    config = _config() if lag is None else _config(_max_lag_minutes=lag)
    if not held:
        assert _poll(other, config=config)[0] == ()
        return
    with pytest.raises(FeedSourceUnfinished) as caught:
        _poll(other, config=config)
    assert isinstance(caught.value, FeedTryAgain)  # a normal retry, no pause
    assert caught.value.code == "source_save_unfinished"
    assert str(caught.value) == f"other app hasn't finished saving since {since}"


@pytest.mark.parametrize("item", [_item(), _deletion()])
def test_records_are_taken_in_however_far_behind_the_list_is(item) -> None:
    other = Other(_page([item], "after-a", horizon=_behind(600)))
    events, cursor = _poll(other)
    assert len(events) == 1
    assert json.loads(cursor)["after"] == "after-a"


@pytest.mark.parametrize(
    "changes",
    [
        {"flows": {}},
        {"_max_lag_minutes": 0},
        {"_max_lag_minutes": "5"},
        {"_page_size": 0},
        {"_page_size": True},
    ],
)
def test_run_settings_of_another_shape_stop_before_anything_is_sent(changes) -> None:
    other = Other()
    with pytest.raises(FeedStop) as caught:
        _poll(other, config=_config(**changes))
    assert caught.value.code == "config_invalid" and other.asked == []


@pytest.mark.parametrize("said", [None, False, "true", 1])
def test_nothing_is_sent_unencrypted_unless_the_engine_says_developer(said) -> None:
    config = _config(_developer_mode=said)
    if said is None:
        del config["_developer_mode"]
    other = Other()
    with pytest.raises(FeedStop) as caught:
        _poll(other, config=config)
    assert caught.value.code == "target_refused" and other.asked == []


def test_another_host_is_read_over_tls_even_by_a_developer() -> None:
    first: list[bytes] = []
    listener = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        connection, _ = listener.accept()
        first.append(connection.recv(1))
        connection.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    plugin = AppFeedPlugin(
        connect=lambda address, timeout: socket.create_connection(
            listener.getsockname(), timeout
        )
    )
    config = _config(
        address="192.0.2.10",
        _network_targets=[
            {
                "cidr": "192.0.2.0/24",
                "protocol": "tcp",
                "first_port": 443,
                "last_port": 443,
            }
        ],
    )
    with pytest.raises(FeedError):
        plugin.poll_handler_for(CAPABILITY).poll_job(
            "things", None, config=config, secrets=SECRETS
        )
    thread.join(5)
    listener.close()
    assert first == [b"\x16"]  # a TLS handshake, never the request with the key


@pytest.mark.parametrize("address", ["::1", "localhost"])
def test_a_developer_reaches_this_computer_however_it_is_named(address: str) -> None:
    other = Other(_page([], None))
    config = _config(
        address=address,
        _network_targets=[
            {
                "cidr": "::1/128" if address == "::1" else "127.0.0.0/8",
                "protocol": "tcp",
                "first_port": 443,
                "last_port": 443,
            }
        ],
    )
    found = _handler(
        other, resolve=_resolver("::1" if address == "::1" else "127.0.0.1")
    ).poll_job("things", None, config=config, secrets=SECRETS)
    assert found.events == () and len(other.seen) == 1


@pytest.mark.parametrize(
    ("offered", "suffix"),
    [(None, False), ("", False), ("name", True)],
    ids=["no header", "nothing offered", "a field offered"],
)
def test_what_is_offered_is_part_of_the_event_id(offered, suffix) -> None:
    body = json.dumps(_page([_item()], "after-a")).encode()
    headers = _headers(**{FIELDS_HEADER: offered})
    (event,), _ = _poll(Other(_reply(body, headers=headers)))

    assert event.provider_event_id.startswith("things:a:1")
    assert (event.provider_event_id != "things:a:1") is suffix
    assert "fields" not in event.payload


def test_one_more_offered_field_gives_the_record_another_id() -> None:
    ids = []
    for offered in ("name", "name", "name,phone"):
        body = json.dumps(_page([_item()], "after-a")).encode()
        headers = _headers(**{FIELDS_HEADER: offered})
        (event,), _ = _poll(Other(_reply(body, headers=headers)))
        ids.append(event.provider_event_id)

    assert ids[0] == ids[1] != ids[2]


def _file(other: Other, **changes):
    asked = {"resource": "things", "record": "r1", "file": "f1", "max_bytes": 100}
    asked.update(changes)
    handler = AppFeedPlugin(connect=other.connect).request_handler_for(FILE_CAPABILITY)
    return handler.query(
        QueryRequest(
            installation_id=uuid4(),
            capability_id=FILE_CAPABILITY,
            payload=asked,
            config=_config(),
            secrets=SECRETS,
        )
    )


def test_a_file_arrives_with_the_publishers_checksum() -> None:
    other = Other(_reply(b"a page", headers=_headers(**{CHECKSUM_HEADER: "c0ffee"})))
    found = _file(other)

    assert found.status is QueryStatus.SUCCEEDED
    assert found.observation == {
        "content_base64": base64.b64encode(b"a page").decode(),
        "sha256": "c0ffee",
    }
    assert other.seen[0][0] == "/api/v1/things/r1/files/f1"


@pytest.mark.parametrize(("status", "why"), [(410, "gone"), (413, "too_large")])
def test_a_final_refusal_of_a_file_is_said(status: int, why: str) -> None:
    found = _file(Other(_reply(status=status)))
    assert found.observation == {"refused": why}


def test_more_bytes_than_asked_for_are_too_large() -> None:
    found = _file(Other(_reply(b"x" * 11)), max_bytes=10)
    assert found.observation == {"refused": "too_large"}


@pytest.mark.parametrize("status", [403, 404, 500])
def test_any_other_answer_is_tried_again_not_taken_as_gone(status: int) -> None:
    found = _file(Other(_reply(status=status)))
    assert found.status is QueryStatus.PROVIDER_UNAVAILABLE


def test_a_file_from_another_application_is_not_taken() -> None:
    other = Other(_reply(b"a page", headers=_headers(**{SOURCE_HEADER: "beta"})))
    assert _file(other).status is QueryStatus.PROVIDER_UNAVAILABLE


@pytest.mark.parametrize("name", ["record", "file"])
def test_an_id_cannot_choose_a_path(name: str) -> None:
    other = Other()
    found = _file(other, **{name: "../x"})
    assert found.status is QueryStatus.PROVIDER_UNAVAILABLE and other.asked == []
