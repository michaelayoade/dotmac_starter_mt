# ruff: noqa: F811 - pytest fixtures imported from the sibling modules
"""An application that moved keeps its connection, and "Read again" works after
a change (D-1154, D-1192, D-1213). PostgreSQL as ``app_user``; the page,
``tasks.poll``, the feed connector and the applying are real. Each made-up
application is a small server here, reached by its own address."""

from __future__ import annotations

import json
import re
import socket
import threading
import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from dotmac_app_sync import (
    FEED_FORMAT,
    FORMAT_HEADER,
    RESOURCE_HEADER,
    SOURCE_HEADER,
)
from dotmac_connector_app_feed import AppFeedPlugin
from dotmac_integration import tasks
from dotmac_integration.app_feed import FIELDS_HEADER, RESTORE_HEADER
from dotmac_integration.connector_source import install_connector_source
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_integration.task_args import PollArgs

from tests.test_integration_connection_page_flows_pg import _declare
from tests.test_integration_connection_page_pg import (  # noqa: F401
    FLOW,
    Env,
    _add,
    _form,
    _work,
    composed,
    env,
    other_app,
    urls,
)
from tests.test_integration_connection_page_settings_pg import (  # noqa: F401
    _engine,
    _save,
)

OLD, NEW, COPY = "127.0.0.1", "127.0.0.2", "127.0.0.3"
WAITING_WORDS = "Records of another or a restored other_app wait here."


class Application:
    """One publisher: its records, restore mark and offered fields."""

    def __init__(self, *ids: str, mark: str = "real") -> None:
        self.ids, self.mark, self.fields = list(ids), mark, ""
        self.asked: list[str] = []
        application = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                application.answer(self)

            def log_message(self, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def answer(self, request: BaseHTTPRequestHandler) -> None:
        self.asked.append(request.path)
        _, _, query = request.path.partition("?")
        after = dict(part.split("=", 1) for part in query.split("&")).get("after")
        start = 0 if after is None else int(after.removeprefix("at-"))
        items = [
            {
                "id": one,
                "version": 1,
                "deleted": False,
                "updated_at": f"2026-01-01T00:00:{number:02d}+00:00",
                "record": {"fields": self.fields},
            }
            for number, one in enumerate(self.ids)
        ][start:]
        body = json.dumps(
            {
                "items": items,
                "next_cursor": f"at-{len(self.ids)}" if items else after,
                "has_more": False,
                "horizon": datetime.now(UTC).isoformat(),
                "fence": "complete",
            }
        ).encode()
        request.send_response(200)
        for name, value in (
            (FORMAT_HEADER, FEED_FORMAT),
            (SOURCE_HEADER, "other_app"),
            (RESOURCE_HEADER, request.path.split("/")[3]),
            (RESTORE_HEADER, self.mark),
            (FIELDS_HEADER, self.fields),
            ("Content-Length", str(len(body))),
        ):
            request.send_header(name, value)
        request.end_headers()
        request.wfile.write(body)


@pytest.fixture
def places(env: Env) -> Iterator[dict[str, Application]]:
    """What answers at each address. ``OLD`` and ``NEW`` are one application."""
    real = Application("a", "b")
    copy = Application("copy-x", mark="copy")
    found = {OLD: real, NEW: real, COPY: copy}

    def connect(address, timeout):
        return socket.create_connection(
            found[address[0]].server.server_address, timeout
        )

    registry = ConnectorRegistry((AppFeedPlugin(connect=connect),))
    install_connector_source(lambda: registry)
    try:
        yield found
    finally:
        for application in (real, copy):
            application.server.shutdown()
            application.server.server_close()


@pytest.fixture
def given(env: Env, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """``(id, offered fields)`` of every record the module was handed."""
    found: list[tuple[str, str]] = []

    def apply(db, record):
        found.append((record.payload["id"], record.payload["record"]["fields"]))

    _declare(monkeypatch, replace(FLOW, apply=apply))
    return found


def _turn_on(env: Env, connection_id: uuid.UUID) -> None:
    path = f"/connections/{connection_id}/test"
    assert env.post("admin", path, {"activate": "on"}).status_code == 303
    _work(env)


def _connection(env: Env, **changes: str) -> uuid.UUID:
    connection_id = _add(env, **changes)
    _turn_on(env, connection_id)
    _save(env, connection_id)
    return connection_id


def _list_of(env: Env, connection_id: uuid.UUID):
    (row,) = env.rows(
        "SELECT c.id, c.paused_code FROM mod_intg.tenant_polling_checkpoints c "
        "JOIN mod_intg.tenant_capability_bindings b "
        "ON b.id = c.capability_binding_id WHERE b.installation_id = :i",
        i=connection_id,
    )
    return row


def _poll(env: Env, connection_id: uuid.UUID) -> dict[str, object]:
    tenant = env.people["admin"][0]
    return tasks.poll(
        SimpleNamespace(transaction=lambda: env.session(tenant)),
        PollArgs(checkpoint_id=_list_of(env, connection_id).id),
        SimpleNamespace(tenant_id=tenant),
    )


def _change(env: Env, connection_id: uuid.UUID, **changes: str):
    return env.post("admin", f"/connections/{connection_id}", _form(**changes))


def _read_again(env: Env, connection_id: uuid.UUID) -> None:
    path = f"/connections/{connection_id}/flows/{FLOW.code}/again"
    assert env.post("admin", path).status_code == 303


def test_read_again_after_a_change_of_settings_brings_nothing_new(
    env: Env, places, given
) -> None:
    connection_id = _connection(env)
    assert _poll(env, connection_id)["outcome"] == "read"
    assert _change(env, connection_id, c_timeout_seconds="31").status_code == 303
    _turn_on(env, connection_id)
    _read_again(env, connection_id)

    assert _poll(env, connection_id)["outcome"] == "read"
    assert given == [("a", ""), ("b", "")]
    assert _poll(env, connection_id)["outcome"] == "read"
    assert "after=at-2" in places[OLD].asked[-1]


def test_a_moved_application_goes_on_by_itself(env: Env, places, given) -> None:
    connection_id = _connection(env)
    _poll(env, connection_id)

    assert _change(env, connection_id, c_address=NEW).status_code == 303
    _turn_on(env, connection_id)
    places[NEW].asked.clear()
    assert _poll(env, connection_id)["outcome"] == "read"

    assert "after=" not in places[NEW].asked[0]
    assert given == [("a", ""), ("b", "")]
    places[NEW].ids.append("c")
    assert _poll(env, connection_id)["outcome"] == "read"
    assert given == [("a", ""), ("b", ""), ("c", "")]


def test_moving_back_to_an_earlier_address_starts_the_lists_again(
    env: Env, places, given
) -> None:
    connection_id = _connection(env)
    _poll(env, connection_id)
    assert _change(env, connection_id, c_address=NEW).status_code == 303
    _turn_on(env, connection_id)
    _poll(env, connection_id)

    assert _change(env, connection_id, c_address=OLD).status_code == 303
    _turn_on(env, connection_id)
    places[OLD].asked.clear()
    assert _poll(env, connection_id)["outcome"] == "read"

    assert "after=" not in places[OLD].asked[0]
    assert given == [("a", ""), ("b", "")]


def test_a_move_lifts_a_restore_pause_and_the_mark_still_stops(
    env: Env, places, given
) -> None:
    connection_id = _connection(env)
    _poll(env, connection_id)
    places[OLD].mark = "restored"
    assert _poll(env, connection_id)["outcome"] == "failed"
    assert _list_of(env, connection_id).paused_code == "source_restored"

    assert _change(env, connection_id, c_address=NEW).status_code == 303
    assert _list_of(env, connection_id).paused_code is None
    _turn_on(env, connection_id)
    places[NEW].ids.append("after-restore")
    assert _poll(env, connection_id)["outcome"] == "read"

    assert given == [("a", ""), ("b", "")]  # held until a person confirms
    ((stopped,),) = env.rows(
        "SELECT count(*) FROM mod_intg.tenant_source_marks "
        "WHERE stopped_at IS NOT NULL AND tenant_id = :t",
        t=env.people["admin"][0],
    )
    assert stopped == 1


def _mark(env: Env):
    """The mark taken of the application, and whether a person must confirm."""
    ((mark, left, stopped),) = env.rows(
        "SELECT mark, left_mark, stopped_at IS NOT NULL "
        "FROM mod_intg.tenant_source_marks WHERE tenant_id = :t",
        t=env.people["admin"][0],
    )
    return mark, left, stopped


def _waits(env: Env, connection_id: uuid.UUID) -> str:
    """The page says why, and offers the press; what that press sends back."""
    page = env.client("admin").get(f"/connections/{connection_id}").text
    assert "Paused: source restored" in page and "Confirm it is right" in page
    form = page.partition(f"/flows/{FLOW.code}/confirm")[2]
    found = re.search(r'name="seen" value="([^"]+)"', form)
    assert found is not None
    return found.group(1)


def test_a_restored_sender_is_confirmed_on_the_page_and_its_list_goes_on(
    env: Env, places, given
) -> None:
    """D-2508. Each pause here is the connector's own raise through the task."""
    connection_id = _connection(env)
    _poll(env, connection_id)
    before = [("a", ""), ("b", "")]
    places[OLD].mark = "restored"
    places[OLD].ids.append("c")
    assert _poll(env, connection_id)["outcome"] == "failed"
    page = f"/connections/{connection_id}"
    flow = f"{page}/flows/{FLOW.code}"
    seen = _waits(env, connection_id)
    assert "Confirm it is right" not in env.client("viewer").get(page).text

    # "Resume" alone doesn't get past it: read once, and it waits again
    assert env.post("admin", f"{flow}/resume").status_code == 303
    assert _list_of(env, connection_id).paused_code is None
    assert _poll(env, connection_id)["outcome"] == "failed"
    assert _waits(env, connection_id) == seen
    assert env.post("viewer", f"{flow}/confirm", {"seen": seen}).status_code == 403
    other = env.post("admin", f"{flow}/confirm", {"seen": "stopped:another"})
    assert other.status_code == 409
    assert _list_of(env, connection_id).paused_code == "source_restored"
    assert (given, _mark(env)) == (before, ("real", None, False))

    assert env.post("admin", f"{flow}/confirm", {"seen": seen}).status_code == 303
    assert _list_of(env, connection_id).paused_code is None
    assert _mark(env) == (None, "real", False)  # the next record brings it
    assert _poll(env, connection_id)["outcome"] == "read"
    again = [("a", ""), ("b", ""), ("c", "")]
    assert (given, _mark(env)) == (before + again, ("restored", "real", False))
    places[OLD].ids.append("d")
    assert _poll(env, connection_id)["outcome"] == "read"
    assert given == [*before, *again, ("d", "")]

    assert "Confirm it is right" not in env.client("admin").get(page).text
    second = env.post("admin", f"{flow}/confirm", {"seen": seen})
    assert second.status_code == 409
    assert _mark(env) == ("restored", "real", False)
    assert len(env.audit(env.people["admin"][0], "integration.source.confirmed")) == 1


def test_read_again_and_resume_do_not_get_past_a_restore(
    env: Env, places, given
) -> None:
    """D-2508. From the beginning the connector has no mark to compare: the records
    come in and wait themselves, for the same press."""
    connection_id = _connection(env)
    _poll(env, connection_id)
    places[OLD].mark = "restored"
    assert _poll(env, connection_id)["outcome"] == "failed"
    _waits(env, connection_id)

    _read_again(env, connection_id)
    assert _list_of(env, connection_id).paused_code == "source_restored"
    path = f"/connections/{connection_id}/flows/{FLOW.code}/resume"
    assert env.post("admin", path).status_code == 303
    assert _poll(env, connection_id)["outcome"] == "read"

    assert (given, _mark(env)) == ([("a", ""), ("b", "")], ("real", None, True))
    page = env.client("admin").get(f"/connections/{connection_id}").text
    assert "Confirm it is right" in page


def test_a_wrong_address_is_left_behind_with_its_records(
    env: Env, places, given
) -> None:
    real = _connection(env)
    _poll(env, real)
    wrong = _connection(env, name="Second", c_address=COPY)
    _poll(env, wrong)
    assert given == [("a", ""), ("b", "")]

    refused = _change(env, wrong, name="Second", c_address=NEW)
    assert refused.status_code == 200 and WAITING_WORDS in refused.text

    assert env.post("admin", f"/connections/{wrong}/pause").status_code == 303
    right = _connection(env, name="Third", c_address=NEW)
    places[NEW].ids.append("d")
    assert _poll(env, right)["outcome"] == "read"

    # "Third" is a new connection, so it takes "a" and "b" in once more
    assert [one for one, _ in given] == ["a", "b", "a", "b", "d"]


def test_the_application_is_not_changed_after_a_record(env: Env, places, given) -> None:
    connection_id = _connection(env)
    _poll(env, connection_id)

    refused = _change(env, connection_id, c_source_application="third_app")

    assert refused.status_code == 200
    assert "Another application: add a new connection." in refused.text


def test_one_more_offered_field_read_again_is_applied_once(
    env: Env, places, given
) -> None:
    connection_id = _connection(env)
    _poll(env, connection_id)
    places[OLD].fields = "phone"

    _read_again(env, connection_id)
    assert _poll(env, connection_id)["outcome"] == "read"
    _read_again(env, connection_id)
    assert _poll(env, connection_id)["outcome"] == "read"

    assert given == [("a", ""), ("b", ""), ("a", "phone"), ("b", "phone")]


def test_compared_and_ready_is_offered_refused_and_pressed(
    env: Env, places, given
) -> None:
    """D-2057. After the confirm of a restore; the button is for who manages
    connections, and is refused until the lists are read."""
    connection_id = _connection(env)
    _poll(env, connection_id)
    places[OLD].mark = "restored"
    assert _poll(env, connection_id)["outcome"] == "failed"
    page = f"/connections/{connection_id}"
    flow = f"{page}/flows/{FLOW.code}"
    shown = env.client("admin").get(page).text
    assert "Compared and ready" not in shown
    seen = re.search(r'name="seen" value="([^"]+)"', shown).group(1)
    assert env.post("admin", f"{flow}/confirm", {"seen": seen}).status_code == 303

    shown = env.client("admin").get(page).text
    assert "Compared and ready" in shown
    seen = re.search(r'name="seen" value="([^"]+)"', shown).group(1)
    assert "Compared and ready" not in env.client("viewer").get(page).text
    refused = env.post("viewer", f"{flow}/compared", {"seen": seen})
    assert refused.status_code == 403
    unread = env.post("admin", f"{flow}/compared", {"seen": seen})
    assert unread.status_code != 303 and f"{FLOW.resource} of" in unread.text

    assert _poll(env, connection_id)["outcome"] == "read"
    old = env.post("admin", f"{flow}/compared", {"seen": "2000-01-01T00:00:00+00:00"})
    assert old.status_code != 303
    assert env.post("admin", f"{flow}/compared", {"seen": seen}).status_code == 303
    assert "Compared and ready" not in env.client("admin").get(page).text
    tenant, party = env.people["admin"]
    ((when, who),) = env.rows(
        "SELECT compared_at, compared_by FROM mod_intg.tenant_source_marks "
        "WHERE tenant_id = :t",
        t=tenant,
    )
    assert when is not None and who == party
    assert len(env.audit(tenant, "integration.source.compared")) == 1
