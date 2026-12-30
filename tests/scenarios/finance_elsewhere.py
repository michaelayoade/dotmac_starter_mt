"""Supplier money leaves from another application, set up as a person sets it up:
a connection to that application whose list "What finance did with contractors'
visits" has been read once, then the press on "Where supplier money leaves
from".

The other application is a stand-in on this computer that has nothing to say
yet, so plain HTTP is a developer's setting, switched on only for the read.
What it says later arrives through the flow's own entry in the walk. Written
from the rules; not run.
"""

from __future__ import annotations

import json
import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

from dotmac_connector_app_feed import CAPABILITY
from dotmac_connector_app_feed.client import KEY_BINDING
from dotmac_connector_app_feed.plugin import AppFeedPlugin
from dotmac_integration import (
    ConnectorRegistry,
    NetworkTarget,
    add_binding,
    create_draft,
    enable,
    ensure_polling_checkpoint,
    flows,
    put_config_revision,
    put_connector_secret,
    set_binding_enabled,
    tasks,
)
from dotmac_integration.app_feed import (
    FEED_FORMAT,
    FORMAT_HEADER,
    RESOURCE_HEADER,
    SOURCE_HEADER,
)
from dotmac_kernel import settings_crypto as sc
from dotmac_kernel.config import settings
from dotmac_kernel.list_action import run_action
from dotmac_kernel.testing import samples
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_payables.contractor_answers import FLOW

from tests.scenarios.journey import kind
from tests.scenarios.people import Cast
from tests.test_integration_organisation_pg import _activate, _key

_READ_KEY = "made-up-read-" + "key"


class _Answers(BaseHTTPRequestHandler):
    application = ""

    def do_GET(self) -> None:
        body = json.dumps(
            {
                "items": [],
                "next_cursor": None,
                "has_more": False,
                "horizon": datetime.now(UTC).isoformat(),
                "fence": "complete",
            }
        ).encode()
        self.send_response(200)
        for name, value in (
            (FORMAT_HEADER, FEED_FORMAT),
            (SOURCE_HEADER, self.application),
            (RESOURCE_HEADER, FLOW),
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(body))),
        ):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        return None


@contextmanager
def _serving(application: str) -> Iterator[tuple[str, int]]:
    handler = type("_Named", (_Answers,), {"application": application})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[:2]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(10)


def _connect_and_read(
    cast: Cast, application: str, run: str, where: tuple[str, int]
) -> None:
    def connect(address: tuple[str, int], timeout: float) -> socket.socket:
        return socket.create_connection(where, timeout)

    registry = ConnectorRegistry((AppFeedPlugin(connect=connect),))

    def session():  # type: ignore[no-untyped-def]
        return tenant_session(cast.engine, cast.organisation)

    with session() as db:
        connection = create_draft(
            db,
            registry=registry,
            connector_key="app_feed",
            name=f"{application} {run[:8]}",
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
                "source_application": application,
            },
            secret_refs={KEY_BINDING: "read-key"},
            network_targets=targets,
        )
        enable(db, connection, registry=registry, secrets={KEY_BINDING: _READ_KEY})
        set_binding_enabled(db, connection, binding, registry=registry, enabled=True)
        checkpoint = ensure_polling_checkpoint(
            db,
            capability_binding_id=binding.id,
            job_key=FLOW,
            registry=registry,
            tenant_id=cast.organisation,
        ).checkpoint.id
        connection_id = connection.id
    with cast.acting("administrator", "admin") as ctx:
        flows.set_flow_settings(
            ctx.db,
            tenant_id=ctx.tenant_id,
            connection_id=connection_id,
            flow_code=FLOW,
            given={
                "enabled": True,
                "interval_seconds": 0,
                "batch_limit": 50,
                "max_retry_wait_seconds": 900,
                "max_lag_minutes": 15,
            },
            actor_party_id=ctx.actor_id,
        )

    class _Sessions:
        transaction = staticmethod(session)

    with planted(tasks, "connector_registry", lambda: registry):
        said = tasks.poll(
            _Sessions(),
            tasks.PollArgs(checkpoint_id=checkpoint),
            SimpleNamespace(tenant_id=cast.organisation),
        )
    assert (said["outcome"], said["set_aside"]) == ("read", 0), said


def send_supplier_money_there(
    cast: Cast,
    database: dict[str, str],
    head: tuple[str, str],
    *,
    application: str,
    key: str,
) -> None:
    """``head`` presses it, with what their role gives."""
    sealing = _key("ak-finance")  # a made-up app key, to seal the read key
    sc.install_app_keys([sealing])
    try:
        _activate(database["super"], sealing.key_id)
        with (
            planted(settings, "environment", "development"),
            _serving(application) as where,
        ):
            _connect_and_read(cast, application, key.split(":")[-1], where)
        with cast.acting(*head) as ctx:
            spec = kind("contractor_work_money").kind.declared.spec
            values = {"paid_from": application}
            offered, needed = samples.list_action_boxes(
                ctx, spec.action("send_to"), None
            )
            samples.pressed(
                f"{spec.code}.send_to", offered=offered, needed=needed, given=values
            )
            run_action(ctx, spec, "send_to", "", values, None, key=key)
    finally:
        sc.clear_app_keys()
