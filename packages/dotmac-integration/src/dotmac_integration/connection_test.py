"""Test a connection with its stored password: a real read, in the worker.

The first declared flow of the connection is read once, from the beginning, by
the connector itself; what comes back is discarded and no position is stored.
The result is written on the configuration that was read, as a code. With
``activate`` a passed test turns the connection on.

A connection with no declared flow is read by what its connector declares:

``test_question`` ``(capability, payload)``: a request that only reads;
``test_poll`` ``(capability, settings)``: one read of its list with those
settings added, discarded;
``validate_asks(config)``: ``validate_connection`` has itself asked the
provider, so passing it is the test;
``untested_because(config)``: nothing harmless can be asked, in words for the
page; it is saved as not tested and a person may switch it on.

One that declares none of these and that nothing here takes calls from, sends
by or asks does not pass.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from pydantic import BaseModel

from dotmac_integration import connections, lifecycle, sealed_store
from dotmac_integration.admission import admit_outside
from dotmac_integration.connector_source import connector_registry
from dotmac_integration.developer_mode import developer_mode
from dotmac_integration.flows import declared_callbacks, flows_of
from dotmac_integration.operations import record_operation
from dotmac_integration.outstanding import dont_send_all
from dotmac_integration.planes import bindings
from dotmac_integration.spi import (
    DEVELOPER_CONFIG_KEY,
    NETWORK_TARGETS_CONFIG_KEY,
    ConnectorMode,
    QueryRequest,
    QueryStatus,
)

TASK: Final = "integration:connection_test"
_CODE: Final = re.compile(r"[a-z][a-z0-9_.]{0,79}")


class ConnectionTestArgs(BaseModel):
    connection: UUID
    activate: bool = False
    #: :func:`dotmac_integration.connections.stamp` when the test was asked for.
    stamp: str
    #: with ``activate``: close what waits, with this reason, by this person
    drop_reason: str = ""
    drop_by: UUID | None = None


#: The result of a test whose connection is no longer what was asked about.
CHANGED: Final = "changed_during_test"


def _code_of(exc: Exception) -> str:
    """A stable code and nothing of the message, which may quote the other side."""
    code = getattr(exc, "code", None)
    if isinstance(code, str) and _CODE.fullmatch(code):
        return code
    return "read_failed"


_NOTHING_TO_ASK: Final = ""


def _asked(
    plugin: Any, *, config: Mapping[str, object], secrets: dict[str, str]
) -> str | None:
    """Ask the question a connector names for its test, if it names one: a real
    read with the stored password, whose answer is discarded."""
    question = getattr(plugin, "test_question", None)
    if question is None:
        return _NOTHING_TO_ASK
    capability_id, payload = question
    try:
        answer = plugin.request_handler_for(capability_id).query(
            QueryRequest(
                installation_id=UUID(int=0),
                capability_id=capability_id,
                payload=dict(payload),
                config=dict(config),
                secrets=dict(secrets),
            )
        )
    except Exception as exc:  # any failure is the answer of the test
        return _code_of(exc)
    reached = (QueryStatus.SUCCEEDED, QueryStatus.NOT_FOUND)
    return None if answer.status in reached else answer.status.value


def _polled(
    plugin: Any, *, config: Mapping[str, object], secrets: dict[str, str]
) -> str | None:
    """One read of the list the connector names for its test; nothing is kept."""
    named = getattr(plugin, "test_poll", None)
    if named is None:
        return _NOTHING_TO_ASK
    capability_id, added = named
    try:
        plugin.poll_handler_for(capability_id).poll(
            None, config={**config, **added}, secrets=dict(secrets)
        )
    except Exception as exc:  # any failure is the answer of the test
        return _code_of(exc)
    return None


def untested_reason(plugin: Any, config: Mapping[str, object]) -> str:
    """Why nothing can be asked of this connection, or ""."""
    said = getattr(plugin, "untested_because", None)
    return "" if said is None else said(config)


def idle(plugin: Any, key: str, config: Mapping[str, object]) -> bool:
    """A connector that reads for its own test, while nothing in this
    application takes its list or its calls."""
    if not (hasattr(plugin, "test_poll") or hasattr(plugin, "validate_asks")):
        return False
    capabilities = plugin.manifest.capability_ids
    return not (flows_of(key, config, capabilities) or _receives(plugin, key))


def _shared(plugin: Any, config: Mapping[str, object]) -> bool:
    """A connection for a group of devices: saved without an address, and
    called only with a listed device's."""
    manifest = plugin.manifest
    return bool(
        manifest.fleet_port_ranges
        and not config.get("address")
        and any(f.name == "address" for f in connections.fields_of(manifest))
    )


def probe(
    plugin: Any,
    flows: tuple[Any, ...],
    *,
    config: Mapping[str, object],
    targets: object,
    secrets: dict[str, str],
    receives: bool = False,
) -> str | None:
    """``None`` when the other side was read and answered as it should,
    ``NOT_TESTED`` when what was entered is accepted and nothing was read, else
    the code of the failure."""
    for diagnostic in plugin.validate_connection(
        config=dict(config), secrets=dict(secrets)
    ):
        if not diagnostic.ok:
            return diagnostic.code
    handed = {**config, NETWORK_TARGETS_CONFIG_KEY: targets or []}
    handed.pop(DEVELOPER_CONFIG_KEY, None)  # the engine's alone to say
    if developer_mode():
        handed[DEVELOPER_CONFIG_KEY] = True
    if not flows:
        if _shared(plugin, config):  # no device of its own to ask
            return connections.NOT_TESTED
        for ask in (_asked, _polled):
            asked = ask(plugin, config=handed, secrets=secrets)
            if asked is not _NOTHING_TO_ASK:
                return asked
        asks = getattr(plugin, "validate_asks", None)
        if asks is not None and asks(config):  # it passed above
            return None
        if untested_reason(plugin, config):
            return connections.NOT_TESTED
        # Takes calls, sends messages or answers questions: it can be turned
        # on, and says it was not tested until a real answer has come.
        usable = (
            receives
            or getattr(plugin, "check_capabilities", ())
            or getattr(plugin, "payment_capabilities", ())
            or getattr(plugin, "report_list", None)
            or getattr(plugin, "message_channels", {})
            or ConnectorMode.PROVISION in getattr(plugin, "modes", ())
        )
        return connections.NOT_TESTED if usable else "no_flow_declared"
    flow = flows[0]
    try:
        handler = plugin.poll_handler_for(flow.capability_id)
        read = getattr(handler, "poll_job", None)
        if read is None:
            handler.poll(None, config=handed, secrets=secrets)
        else:
            read(flow.resource, None, config=handed, secrets=secrets)
    except Exception as exc:  # any failure is the answer of the test
        return _code_of(exc)
    return None


def _receives(plugin: Any, key: str) -> bool:
    """A module here takes this connector's calls, by name or by capability."""
    declared = {c.capability_id for c in plugin.manifest.capabilities}
    return any(
        c.connector_key == key or (not c.connector_key and c.capability_id in declared)
        for c in declared_callbacks()
    )


def run(sessions: Any, args: ConnectionTestArgs, context: Any) -> None:
    tenant_id = context.tenant_id
    registry = connector_registry()
    with sessions.transaction() as db:
        if not admit_outside(db).admitted:
            return
        installation = connections.get(db, tenant_id, args.connection)
        if installation is None or installation.state not in lifecycle.LIVE_STATES:
            return
        revision = connections.current_revision(db, installation)
        if revision is None:
            return
        if connections.stamp(db, installation) != args.stamp:
            _changed(db, installation, revision, context)
            return
        key = installation.connector_key
        config = dict(revision.config_json or {})
        targets = revision.network_targets_json
        refs = dict(revision.secret_refs or {})
        opened = sealed_store.open_all(db, installation.id, tenant_id=tenant_id)
    secrets = {asked: opened[name] for asked, name in refs.items() if name in opened}
    opened.clear()
    if set(secrets) != set(refs):
        failed: str | None = "password_not_readable"
    else:
        failed = probe(
            registry.plugin(key),
            flows_of(key, config),
            config=config,
            targets=targets,
            secrets=secrets,
            receives=_receives(registry.plugin(key), key),
        )
    with sessions.transaction() as db:
        installation = connections.get(db, tenant_id, args.connection)
        if installation is None:
            return
        # Held, so that nothing changes between the comparison and the save.
        connections.lock(db, installation)
        revision = connections.current_revision(db, installation)
        if (
            installation.state not in lifecycle.LIVE_STATES
            or connections.stamp(db, installation) != args.stamp
        ):
            secrets.clear()
            _changed(db, installation, revision, context)
            return
        passed = failed in (None, connections.NOT_TESTED)
        revision.validation_status = "valid" if passed else "invalid"
        revision.validation_errors = None if failed is None else [failed]
        if passed and args.activate and args.drop_reason and args.drop_by:
            # in the save that turns it on, so a failed test changes nothing
            dont_send_all(
                db,
                installation,
                reason=args.drop_reason,
                actor_party_id=args.drop_by,
            )
        if passed and args.activate:
            lifecycle.enable(
                db,
                installation,
                registry=registry,
                secrets=dict(secrets),
                actor=context_actor(db, context),
            )
            held = bindings(tenant_id)
            for binding in db.execute(
                sa.select(held).where(held.installation_id == installation.id)
            ).scalars():
                lifecycle.set_binding_enabled(
                    db, installation, binding, registry=registry, enabled=True
                )
            connections.ready_lists(db, installation, registry=registry, started=True)
            if failed is not None:  # enabling clears it; keep it said
                revision.validation_errors = [failed]
        _tested(
            db,
            installation,
            context,
            result="saved_not_tested"
            if failed == connections.NOT_TESTED
            else failed or "passed",
            turned_on=passed and args.activate,
        )
    secrets.clear()


def _changed(db: Any, installation: Any, revision: Any, context: Any) -> None:
    """Say that the test says nothing; nothing is turned on."""
    if revision is not None and revision.validation_status != "valid":
        revision.validation_status = "invalid"
        revision.validation_errors = [CHANGED]
    _tested(db, installation, context, result=CHANGED, turned_on=False)


def _tested(
    db: Any, installation: Any, context: Any, *, result: str, turned_on: bool
) -> None:
    record_operation(
        db,
        action="connection.tested",
        entity_type="connector_installation",
        entity_id=str(installation.id),
        details={
            "actor": context_actor(db, context),
            "result": result,
            "turned_on": turned_on,
        },
        tenant_id=installation.tenant_id,
    )


def context_actor(db: Any, context: Any) -> str | None:
    """Who asked for the run."""
    from dotmac_durable_timers import get_run

    found = get_run(db, tenant_id=context.tenant_id, run_id=context.run_id)
    return None if found is None else found.requested_by
