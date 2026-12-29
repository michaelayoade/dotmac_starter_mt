"""The other application of a walk, at the integrator's edge. It reads our
lists with a key made for the connection, or keeps a list of its own that is
read from here over plain HTTP on this computer, with the files its records
name. Only the secrets keys are hashed and sealed with are made up.
"""

from __future__ import annotations

import hashlib
import json
import socket
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from dotmac_app_sync.feed import (
    FEED_FORMAT,
    FORMAT_HEADER,
    KEY_HEADER,
    RESOURCE_HEADER,
    SOURCE_HEADER,
    feed_path,
)
from dotmac_connector_app_feed import CAPABILITY
from dotmac_connector_app_feed.client import KEY_BINDING
from dotmac_connector_app_feed.plugin import FILE_CAPABILITY, AppFeedPlugin
from dotmac_integration import (
    ConnectorRegistry,
    NetworkTarget,
    add_binding,
    connector_source,
    create_draft,
    enable,
    ensure_polling_checkpoint,
    flows,
    put_config_revision,
    put_connector_secret,
    set_binding_enabled,
    tasks,
)
from dotmac_kernel import machine_auth
from dotmac_kernel.config import settings
from dotmac_kernel.list_action import run_action
from dotmac_kernel.record_actions import ShownOnce, taking
from dotmac_kernel.resource_api import CHECKSUM_HEADER
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_staff_workspace.access.access_lists import KEYS_LIST

from tests.scenarios.access import ADMIN
from tests.scenarios.browser import browsers
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.second_step import own_code

_APPLICATION = "made_up_sub"
_READ_KEY = "made-up-read-" + "key"


@contextmanager
def hashing_keys() -> Iterator[None]:
    """The installation's secret for hashing keys."""
    held = machine_auth.get_secret

    def secret(name: str) -> str | None:
        if name == machine_auth.MACHINE_KEY_SECRET_NAME:
            return "made-up-key-hashing-secret"
        return held(name)

    with planted(machine_auth, "get_secret", secret):
        yield


def connection_key(
    cast: Cast, held: Held, key: str, *rights: str, application: str = ""
) -> str:
    """The administrator makes a key for a connection on the keys page, on their
    own code; the page shows it once. ``application``: which connected
    application reads with it, asked where a list tells callers apart."""
    code = own_code(cast, ADMIN)
    with cast.app_key(), cast.acting(*ADMIN) as ctx, taking() as shown:
        run_action(
            ctx,
            KEYS_LIST,
            "make_key",
            "",
            {
                "name": f"Other application {held.run[:8]}",
                "days": "30",
                "rights": json.dumps(list(rights)),
                "for_connection": "1",
                **({"application": application} if application else {}),
            },
            None,
            key=key,
            own_code=code,
        )
    (given,) = shown
    assert isinstance(given, ShownOnce)
    return given.value


class Reader:
    """What the other application does: it asks for changes since its cursor."""

    def __init__(self, browser: Any, resource: str, key: str) -> None:
        self.browser, self.resource, self.key = browser, resource, key
        self.cursor: str | None = None

    def ask(self, key: str | None = None) -> Any:
        said = {} if self.cursor is None else {"after": self.cursor}
        return self.browser.client.get(
            feed_path(self.resource),
            params=said,
            headers={KEY_HEADER: self.key if key is None else key},
        )

    def changes(self) -> list[dict[str, Any]]:
        """The records changed since the last read; the cursor moves on."""
        answer = self.ask()
        assert answer.status_code == 200, (answer.status_code, answer.text)
        assert answer.headers[SOURCE_HEADER], "the answer doesn't say who it is from"
        page = answer.json()
        assert not page["has_more"], "more than one page"
        self.cursor = page["next_cursor"]
        return [item["record"] for item in page["items"] if "record" in item]


@contextmanager
def reading(cast: Cast, resource: str, key: str) -> Iterator[Reader]:
    with browsers(cast) as another:
        yield Reader(another(), resource, key)


@contextmanager
def sealing(cast: Cast) -> Iterator[None]:
    """The installation's app key, to seal a connection's read key."""
    with cast.app_key():
        yield


class _List:
    """One list of the other application, a page for each cursor."""

    def __init__(self, resource: str, application: str = _APPLICATION) -> None:
        self.resource = resource
        #: whom its pages say they come from
        self.application = application
        #: the cursor asked from -> (the page's items, the cursor after it)
        self.pages: dict[str, tuple[list[dict[str, Any]], str]] = {}
        self.end = ""
        #: (their record's id, the file's id) -> the file's bytes
        self.files: dict[tuple[str, str], bytes] = {}

    def attach(self, record_id: str, file_id: str, content: bytes) -> dict[str, Any]:
        """Holds a file of a record, and how the record names it."""
        self.files[record_id, file_id] = content
        return {
            "id": file_id,
            "name": f"{file_id}.png",
            "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }

    def publish(self, *records: tuple[str, int, dict[str, Any]]) -> None:
        """``(their id, version, record)``: what changed since the last page."""
        now = datetime.now(UTC)
        items = [
            {
                "id": other_id,
                "version": version,
                "deleted": False,
                "updated_at": (now + timedelta(microseconds=at)).isoformat(),
                "record": record,
            }
            for at, (other_id, version, record) in enumerate(records)
        ]
        following = f"after-{len(self.pages) + 1}"
        self.pages[self.end] = (items, following)
        self.end = following

    def page(self, after: str) -> dict[str, Any]:
        items, following = self.pages.get(after, ([], after))
        return {
            "items": items,
            "next_cursor": following or None,
            "has_more": False,
            "horizon": datetime.now(UTC).isoformat(),
            "fence": "complete",
        }


@contextmanager
def _serving(*lists: _List) -> Iterator[tuple[str, int]]:
    held = {listed.resource: listed for listed in lists}
    application = lists[0].application

    class _Answers(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parts = urlsplit(self.path).path.split("/")
            if parts[-2] == "files":  # /api/v1/{list}/{record}/files/{file}
                self._file(parts[-4], parts[-3], parts[-1])
                return
            after = parse_qs(urlsplit(self.path).query).get("after", [""])[0]
            # any list may be asked for (a connection's test); others are empty
            resource = urlsplit(self.path).path.split("/")[-2]
            asked = held.get(resource) or _List(resource, application)
            body = json.dumps(asked.page(after)).encode()
            self._send(resource, asked.application, body, "application/json")

        def _file(self, resource: str, record_id: str, file_id: str) -> None:
            listed = held.get(resource)
            content = listed and listed.files.get((record_id, file_id))
            if listed is None or content is None:
                self.send_error(404)
                return
            digest = hashlib.sha256(content).hexdigest()
            self._send(
                resource,
                listed.application,
                content,
                "application/octet-stream",
                (CHECKSUM_HEADER, digest),
            )

        def _send(
            self,
            resource: str,
            application: str,
            body: bytes,
            content_type: str,
            *more: tuple[str, str],
        ) -> None:
            self.send_response(200)
            for name, value in (
                (FORMAT_HEADER, FEED_FORMAT),
                (SOURCE_HEADER, application),
                (RESOURCE_HEADER, resource),
                ("Content-Type", content_type),
                ("Content-Length", str(len(body))),
                *more,
            ):
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Answers)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[:2]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(10)


@contextmanager
def keeping(
    cast: Cast,
    held: Held,
    resource: str,
    flow_code: str,
    *,
    name: str = "sub",
    source: str = _APPLICATION,
    files: bool = False,
) -> Iterator[tuple[_List, Any]]:
    """``(their list, read)``: a connection to it, the list switched on for
    ``flow_code``, and ``read()``, one run of what the task runner polls;
    ``set_aside``: how many of its records can't be taken in.
    ``files``: the connection also fetches the files their records name, and the
    tasks run inside reach their application."""
    flow = {resource: flow_code}
    with keeping_lists(cast, held, flow, name=name, source=source, files=files) as all_:
        yield all_[resource]


@contextmanager
def keeping_lists(
    cast: Cast,
    held: Held,
    of: Mapping[str, str],
    *,
    name: str = "sub",
    source: str = _APPLICATION,
    files: bool = False,
) -> Iterator[dict[str, tuple[_List, Any]]]:
    """The same for several lists of one connection. ``of``: list -> flow code."""
    lists = {resource: _List(resource, source) for resource in of}
    with (
        planted(settings, "environment", "development"),  # plain HTTP to here
        _serving(*lists.values()) as where,
    ):

        def connect(address: tuple[str, int], timeout: float) -> socket.socket:
            return socket.create_connection(where, timeout)

        registry = ConnectorRegistry((AppFeedPlugin(connect=connect),))

        def session() -> Any:
            return tenant_session(cast.engine, cast.organisation)

        with session() as db:
            connection = create_draft(
                db,
                registry=registry,
                connector_key="app_feed",
                name=f"{name} {held.run[:8]}",
                tenant_id=cast.organisation,
            )
            targets = (NetworkTarget("127.0.0.0/8", "tcp", 443, 443),)
            put_connector_secret(
                db, connection, "read-key", _READ_KEY, network_targets=targets
            )
            binding = add_binding(
                db, connection, registry=registry, capability_id=CAPABILITY
            )
            put_config_revision(
                db,
                connection,
                registry=registry,
                config={
                    "address": "127.0.0.1",
                    "port": 443,
                    "source_application": source,
                },
                secret_refs={KEY_BINDING: "read-key"},
                network_targets=targets,
            )
            enable(db, connection, registry=registry, secrets={KEY_BINDING: _READ_KEY})
            set_binding_enabled(
                db, connection, binding, registry=registry, enabled=True
            )
            if files:  # switched on as on the connection's page
                fetching = add_binding(
                    db, connection, registry=registry, capability_id=FILE_CAPABILITY
                )
                set_binding_enabled(
                    db, connection, fetching, registry=registry, enabled=True
                )
            checkpoints = {
                resource: ensure_polling_checkpoint(
                    db,
                    capability_binding_id=binding.id,
                    job_key=resource,
                    registry=registry,
                    tenant_id=cast.organisation,
                ).checkpoint.id
                for resource in of
            }
            connection_id = connection.id
        with cast.acting(*ADMIN) as ctx:
            for flow_code in of.values():
                flows.set_flow_settings(
                    ctx.db,
                    tenant_id=ctx.tenant_id,
                    connection_id=connection_id,
                    flow_code=flow_code,
                    given={
                        "enabled": True,
                        "interval_seconds": 0,
                        "batch_limit": 50,
                        "max_retry_wait_seconds": 900,
                        "max_lag_minutes": 15,
                    },
                    actor_party_id=UUID(ctx.actor_id),
                )
        sessions = SimpleNamespace(transaction=session)

        def read(checkpoint: Any, outcome: str = "read", *, set_aside: int = 0) -> None:
            with planted(tasks, "connector_registry", lambda: registry):
                said = tasks.poll(
                    sessions,
                    tasks.PollArgs(checkpoint_id=checkpoint),
                    SimpleNamespace(tenant_id=cast.organisation),
                )
            assert said["outcome"] == outcome, said
            assert said.get("set_aside", 0) == set_aside, said

        found = {
            resource: (listed, partial(read, checkpoints[resource]))
            for resource, listed in lists.items()
        }
        if not files:
            yield found
            return
        connector_source.install_connector_source(lambda: registry)
        try:
            yield found
        finally:
            connector_source.install_connector_source(None)
