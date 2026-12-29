"""An organisation's connections, as a person sets one up.

Each command writes in the caller's transaction and leaves an audit line with
who did it and what changed. No password is returned, logged or recorded: only
that one was entered. The web process seals a password and cannot read it, so
testing a connection is the worker's (:mod:`dotmac_integration.connection_test`).
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from urllib.parse import urlsplit
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import staff_sign_in
from dotmac_kernel.config import in_production
from dotmac_kernel.source_applications import (
    InvalidSourceApplicationError,
    validate_source_application,
)
from sqlalchemy.exc import IntegrityError

from dotmac_integration import (
    handshake,
    lifecycle,
    record_telling,
    sealed_store,
    source_marks,
    telling_address,
    uses,
)
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_integration.flows import MAX_LAG, flow_settings, flows_of
from dotmac_integration.models import TenantAppliedRecord
from dotmac_integration.operations import record_operation
from dotmac_integration.outward import NOT_REAL
from dotmac_integration.planes import (
    bindings,
    checkpoints,
    installations,
    receipts,
    revisions,
)
from dotmac_integration.poll_schedule import resume_flow
from dotmac_integration.polling import ensure_polling_checkpoint
from dotmac_integration.spi import (
    ConnectorManifest,
    ConnectorMode,
    ModeNotDeclaredError,
    NetworkTarget,
    require_capability_mode,
)

_ENTITY: Final = "connector_installation"
#: Written here, by the worker's test and by the flow settings.
CONNECTION_AUDIT_ACTIONS: Final = (
    "connection.created",
    "connection.changed",
    "connection.paused",
    "connection.retired",
    "connection.tested",
    "flow.changed",
)
#: Shown and typed in this order; any other property follows by name.
_FIRST: Final = ("address", "port", "source_application")


class ConnectionRefused(ValueError):
    """``errors`` maps a form field to what is wrong; "" is the whole form."""

    def __init__(self, errors: Mapping[str, str]) -> None:
        self.errors = dict(errors)
        super().__init__("the connection was refused")


class ConnectionStale(ConnectionRefused):
    """Somebody else changed it since the form was drawn; show what is there."""

    def __init__(self) -> None:
        super().__init__({"": STALE})


STALE: Final = (
    "Somebody else changed this since you opened it. "
    "These are the present values: make your change again."
)
_NUL: Final = "This text holds a character that cannot be stored"
#: Where the stored password goes, and who it trusts there.
_DESTINATION: Final = (
    "address",
    "port",
    "server_name",
    "ca_certificate",
    "tls",  # off, the password goes readable over the same road
    # the same under the names connectors gave it
    "issuer",
    "server",
    "base_url",
    "host",
    # and whom it trusts there
    "host_key",
    "ssh_host_key",
    "certificate_fingerprint",
    "ssh_port",
    # a sender's address and where people are sent: asked again, to be safe
    "from_address",
    "people_address",
)
#: The records of another application's change lists, by their event.
_FEED_RECORDS: Final = "app.feed.%"
#: The capability whose lists another application publishes.
_CHANGE_LISTS: Final = "app.feed.changes.v1"
#: Where the other application is reached. A new certificate is not a move.
_MOVABLE: Final = ("address", "port", "server_name")
#: Received and not applied yet.
_WAITING_RECORDS: Final = ("verified", "processing", "retryable")


#: Settings that only say how the provider is read. Every other one, and any
#: key, may name another account.
_TUNING: Final = frozenset(
    {"timeout_seconds", "page_size", "reconcile_from", "read_again_days"}
)


def _account_part(config: Mapping[str, object]) -> dict[str, object]:
    return {key: value for key, value in config.items() if key not in _TUNING}


def account_mark(db: Any, tenant_id: UUID, connection_id: UUID) -> str | None:
    """Which account a connection speaks for now: its settings that name one
    and its stored keys, as one mark. It changes whenever either is changed, so
    what was begun under another mark is known to be. None: no connection."""
    installation = get(db, tenant_id, connection_id)
    if installation is None:
        return None
    revision = current_revision(db, installation)
    config = {} if revision is None else dict(revision.config_json or {})
    material = [
        _account_part(config),
        sealed_store.fingerprint(db, installation.id, tenant_id=tenant_id),
    ]
    written = json.dumps(material, sort_keys=True, default=str)
    return hashlib.sha256(written.encode()).hexdigest()


def lock(db: Any, installation: Any) -> None:
    """Hold this connection until the transaction ends, and read it again."""
    held = installations(installation.tenant_id)
    db.execute(
        sa.select(held)
        .where(held.id == installation.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()


def stamp(db: Any, installation: Any) -> str:
    """What the settings and the stored password are now. A form carries it, and
    a test belongs to it."""
    material = [
        installation.updated_at.astimezone(UTC).isoformat(),
        str(installation.current_config_revision_id),
        installation.state,
        sealed_store.fingerprint(db, installation.id, tenant_id=installation.tenant_id),
    ]
    return hashlib.sha256("|".join(material).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Field:
    name: str
    label: str
    #: "fixed": the connector says the value; shown, never typed
    kind: str  # "text" | "number" | "boolean" | "long" | "fixed"
    required: bool
    rule: Mapping[str, Any] = field(default_factory=dict)


def _label(name: str) -> str:
    words = {
        "tls": "TLS",
        "ca_certificate": "CA certificate",
        "read_again_days": "Read again (days before the last reading)",
        # money from before the take-over is in the opening balances
        "reconcile_from": "Read from (not before the day this application took "
        "over: older payments are in the opening balances)",
    }
    return words.get(name, name.replace("_", " ").capitalize())


def _words(rule: Mapping[str, Any]) -> bool:
    items = rule.get("items")
    return (
        rule.get("type") == "array"
        and isinstance(items, Mapping)
        and items.get("type") == "string"
    )


def _listed(raw: str, rule: Mapping[str, Any]) -> list[str] | None:
    """One word a line (commas too); ``None`` when the schema refuses them."""
    words = [w.strip() for w in raw.replace(",", "\n").splitlines() if w.strip()]
    pattern = rule["items"].get("pattern")
    if not rule.get("minItems", 0) <= len(words) <= rule.get("maxItems", len(words)):
        return None
    if rule.get("uniqueItems") and len(set(words)) != len(words):
        return None
    if pattern and not all(re.search(pattern, word) for word in words):
        return None
    return words


def fields_of(manifest: ConnectorManifest) -> tuple[Field, ...]:
    """The form of a connector: every plain property its schemas declare."""
    properties: dict[str, Mapping[str, Any]] = {}
    for capability in manifest.capabilities:
        properties.update((capability.config_schema or {}).get("properties", {}))
    # Required only if no capability can do without it: a capability whose own
    # settings are left empty is not set up, see `usable`.
    required = (
        set.intersection(
            *(set(_needs(capability)) for capability in manifest.capabilities)
        )
        if manifest.capabilities
        else set()
    )
    # A nested value is no form field; a list of words is one per line.
    properties = {
        name: rule
        for name, rule in properties.items()
        if (rule.get("type") not in ("object", "array") or _words(rule))
        # Left out where optional: "Records per run" is set per list. A setting
        # a capability requires is always on the form.
        and (
            name != "page_size"
            or any(name in _needs(item) for item in manifest.capabilities)
        )
    }
    kinds = {"boolean": "boolean", "integer": "number", "number": "number"}
    order = sorted(
        properties,
        key=lambda n: (_FIRST.index(n) if n in _FIRST else len(_FIRST), n),
    )
    return tuple(
        Field(
            name,
            _label(name),
            "fixed"
            if "const" in properties[name]
            else "long"
            if _words(properties[name])
            else kinds.get(str(properties[name].get("type")), "text"),
            name in required,
            properties[name],
        )
        for name in order
    )


def _needs(capability: Any) -> tuple[str, ...]:
    return tuple((capability.config_schema or {}).get("required", ()))


def usable(manifest: ConnectorManifest, config: Mapping[str, object]) -> list[str]:
    """The capabilities whose required settings were all entered. One that
    moves money declares what it needs, so it is set up only when asked for."""
    return [
        capability.capability_id
        for capability in manifest.capabilities
        if set(_needs(capability)) <= config.keys()
    ]


def _rule_text(rule: Mapping[str, Any]) -> str:
    if "minimum" in rule:
        return f"A number from {rule['minimum']} to {rule.get('maximum', '')}".strip()
    if "maxLength" in rule:
        return f"{rule.get('minLength', 0)} to {rule['maxLength']} characters"
    return "Not accepted"


def _config(
    manifest: ConnectorManifest, given: Mapping[str, str]
) -> tuple[dict[str, object], dict[str, str]]:
    config: dict[str, object] = {}
    errors: dict[str, str] = {}
    for item in fields_of(manifest):
        if item.kind == "fixed":  # its value, and type, are the constant's
            config[item.name] = item.rule["const"]
            continue
        raw = (given.get(item.name) or "").strip()
        if item.kind == "boolean":
            config[item.name] = raw in ("on", "true")
            continue
        if not raw:
            if item.required:
                errors[item.name] = "Required"
            continue
        if _words(item.rule):
            if (listed := _listed(raw, item.rule)) is None:
                errors[item.name] = "Not accepted"
            else:
                config[item.name] = listed
            continue
        value: object = raw
        if item.kind == "number":
            try:
                value = int(raw) if item.rule.get("type") == "integer" else float(raw)
            except ValueError:
                errors[item.name] = _rule_text(item.rule)
                continue
        low, high = item.rule.get("minimum"), item.rule.get("maximum")
        if isinstance(value, int | float):
            if (low is not None and not value >= low) or (
                high is not None and not value <= high
            ):
                errors[item.name] = _rule_text(item.rule)
                continue
        elif (
            not item.rule.get("minLength", 0)
            <= len(str(value))
            <= item.rule.get("maxLength", len(str(value)))
        ):
            errors[item.name] = _rule_text(item.rule)
            continue
        if _unreadable_address(value):
            errors[item.name] = _NOT_AN_ADDRESS
            continue
        config[item.name] = value
    return config, errors


_NOT_AN_ADDRESS: Final = "This is not an address: https://..."


def _unreadable_address(value: object) -> bool:
    """A web address with no host, or a port that is no number."""
    text = str(value)
    if not text.startswith(("http://", "https://")):
        return False
    try:
        parts = urlsplit(text)
        _ = parts.port  # raises for a port that is no number
    except ValueError:
        return True
    return not parts.hostname


def range_targets(
    plugin: Any, config: Mapping[str, object], cidr: str
) -> tuple[tuple[NetworkTarget, ...], str | None]:
    """The typed range, for the ports this connector says it binds: its
    ``range_ports(config)``, else the setting ``port``. No port, or one outside
    the declared ceiling: nothing is allowed."""
    spans = plugin.manifest.fleet_port_ranges
    protocol = "udp" if {span.protocol for span in spans} == {"udp"} else "tcp"
    said = getattr(plugin, "range_ports", None)
    ports = (config.get("port"),) if said is None else said(config)
    wrong = "A range such as 192.0.2.0/24" + ("" if said else ", and a port")
    try:
        network = ipaddress.ip_network(cidr.strip(), strict=True)
        if not ports or not all(isinstance(port, int) for port in ports):
            raise ValueError
        # in the order they are kept in, so that an unchanged range compares equal
        targets = tuple(
            NetworkTarget(str(network), protocol, port, port) for port in sorted(ports)
        )
    except ValueError:
        return (), wrong
    for port in sorted(ports):
        if not any(span.covers(protocol, port, port) for span in spans):
            return (), f"This connection does not use port {port}"
    return targets, None


#: On a configuration that was accepted without a real read.
NOT_TESTED: Final = "not_tested"


def mark_read(db: Any, tenant_id: UUID, connection_id: UUID) -> None:
    """A real answer came from the other side: no longer "not tested"."""
    installation = get(db, tenant_id, connection_id)
    if installation is None:
        return
    revision = current_revision(db, installation)
    if revision is not None and revision.validation_errors == [NOT_TESTED]:
        revision.validation_errors = None
        db.flush()


def get(db: Any, tenant_id: UUID, connection_id: UUID) -> Any:
    """One connection of this organisation, or ``None``."""
    held = installations(tenant_id)
    return db.execute(
        sa.select(held).where(held.id == connection_id, held.tenant_id == tenant_id)
    ).scalar_one_or_none()


def listed(db: Any, tenant_id: UUID) -> list[Any]:
    held = installations(tenant_id)
    return list(
        db.execute(
            sa.select(held)
            .where(held.tenant_id == tenant_id, held.state != "retired")
            .order_by(held.name)
        ).scalars()
    )


def current_revision(db: Any, installation: Any) -> Any:
    if installation.current_config_revision_id is None:
        return None
    return db.get(
        revisions(installation.tenant_id), installation.current_config_revision_id
    )


def _stopped_by(settings_changed: bool, same_account: bool) -> tuple[str, ...]:
    """Which open things refuse the change: other settings are never excused,
    a new key is where a person says it is for the same account."""
    if settings_changed:
        return ("account", "place")
    return () if same_account else ("account",)


def _other_mark_waits(db: Any, installation: Any, application: str) -> bool:
    """A change-list record waits here under another restore mark than the one
    taken for its application; every waiting one while none is taken yet."""
    row = source_marks.of(db, installation.tenant_id, application)
    held = receipts(installation.tenant_id)
    query = sa.select(held.id).where(
        held.tenant_id == installation.tenant_id,
        held.installation_id == installation.id,
        held.event_type.like(_FEED_RECORDS),
        held.state.in_(_WAITING_RECORDS),
    )
    if row is not None and row.mark is not None:
        said = sa.func.coalesce(held.payload_json["restore"].as_string(), "")
        query = query.where(said != row.mark)
    return db.scalar(query.limit(1)) is not None


def _has_received(db: Any, installation: Any) -> bool:
    """A change-list record ever came in here. What was applied stays noted
    after an old receipt is removed."""
    held = receipts(installation.tenant_id)
    applied = TenantAppliedRecord
    queries = (
        sa.select(held.id).where(
            held.tenant_id == installation.tenant_id,
            held.installation_id == installation.id,
            held.event_type.like(_FEED_RECORDS),
        ),
        sa.select(applied.installation_id).where(
            applied.tenant_id == installation.tenant_id,
            applied.installation_id == installation.id,
        ),
    )
    return any(db.scalar(query.limit(1)) is not None for query in queries)


def _start_change_lists_over(db: Any, installation: Any, actor: str) -> None:
    """The application moved: every change list of the connection is read from
    the beginning, and one its connector held as restored goes on. What was
    received is recognised; another database is stopped by its restore mark."""
    from dotmac_integration import copying

    tenant_id = installation.tenant_id
    held, lists = bindings(tenant_id), checkpoints(tenant_id)
    query = (
        sa.select(lists)
        .join(held, held.id == lists.capability_binding_id)
        .where(
            lists.tenant_id == tenant_id,
            held.installation_id == installation.id,
            held.capability_id == _CHANGE_LISTS,
        )
    )
    for checkpoint in db.execute(query).scalars().all():
        copying.start_over(db, tenant_id, checkpoint, actor=actor)
        if checkpoint.paused_code != source_marks.RESTORED:
            continue
        db.refresh(checkpoint)
        resume_flow(db, tenant_id=tenant_id, checkpoint_id=checkpoint.id, actor=actor)


#: "This connection reaches": the answer, and what is stored.
REACHES: Final = {"real": "production", "test": "test"}


def asks_reaches(manifest: ConnectorManifest) -> bool:
    """Whether adding one asks what it reaches: never in production, and not for
    one that only pays, whose own mode decides."""
    return not in_production() and any(
        not item.capability_id.startswith("payments.") for item in manifest.capabilities
    )


def save(
    db: Any,
    *,
    tenant_id: UUID,
    registry: ConnectorRegistry,
    connection_id: UUID | None,
    connector_key: str,
    name: str,
    given: Mapping[str, str],
    allowed_range: str,
    passwords: Mapping[str, str],
    actor_party_id: UUID,
    seen: str | None = None,
    same_account: bool = False,
    reaches: str = "",
) -> Any:
    """Create or change a connection. A blank password keeps the stored one.

    ``same_account``: a person says a new key is for the same account at the
    provider, so it may replace one while payments are open; a key that leaked
    must not wait. It is kept in the history. The mark still changes, so "not
    there" from the new key ends nothing and "paid" is still booked.

    A change of configuration or password puts the connection back to untested
    and stops it until the worker has tested it again.
    """
    actor = str(actor_party_id)
    installation = None
    if connection_id is not None:
        installation = get(db, tenant_id, connection_id)
        if installation is None:
            raise LookupError("no such connection")
        connector_key = installation.connector_key
        name = installation.name
    if connector_key not in registry.keys:
        raise ConnectionRefused({"connector_key": "Choose a kind"})
    manifest = registry.plugin(connector_key).manifest
    if installation is not None:
        lock(db, installation)
        if installation.state == "retired":
            raise ConnectionRefused({"": "This connection is retired"})
        if seen != stamp(db, installation):
            raise ConnectionStale()
    typed_fields = {**given, "name": name, "allowed_range": allowed_range}
    unstorable = {
        field: _NUL
        for field, value in {**typed_fields, **passwords}.items()
        if "\x00" in value
    }
    if unstorable:
        raise ConnectionRefused(unstorable)
    masked_back = ""
    if installation is not None and connector_key == record_telling.CONNECTOR_KEY:
        # the page shows the address with its keys hidden: sent back as shown,
        # it is the one kept
        kept = current_revision(db, installation)
        held_address = (
            str((kept.config_json or {}).get("address") or "") if kept else ""
        )
        typed = str(given.get("address") or "").strip()
        if held_address and typed == telling_address.masked(held_address):
            given = {**given, "address": held_address}
        elif "=hidden" in typed or "/hidden" in typed:
            masked_back = "Type the whole address: parts of it are hidden"
    config, errors = _config(manifest, given)
    if masked_back:
        errors["address"] = masked_back
    if installation is None and not 1 <= len(name.strip()) <= 120:
        errors["name"] = "1 to 120 characters"
    ready = usable(manifest, config)
    held_already: set[str] = set()
    if installation is not None:
        held = bindings(tenant_id)
        held_already = set(
            db.execute(
                sa.select(held.capability_id).where(
                    held.installation_id == installation.id
                )
            ).scalars()
        )
    # What the connection already does keeps needing its settings.
    for capability in manifest.capabilities:
        if capability.capability_id in held_already or not ready:
            for missing in _needs(capability):
                if missing not in config:
                    errors.setdefault(missing, "Required")
    targets: tuple[NetworkTarget, ...] | None = None
    if manifest.fleet_port_ranges:
        targets, wrong = range_targets(
            registry.plugin(connector_key), config, allowed_range
        )
        # an address nobody can read is answered at its own box only
        if wrong and "port" not in errors and _NOT_AN_ADDRESS not in errors.values():
            errors["allowed_range"] = wrong
    revision = None if installation is None else current_revision(db, installation)
    # a person's link means an account at this provider and this registration
    if (
        installation is not None
        and revision is not None
        and any(
            (revision.config_json or {}).get(part) != config.get(part)
            for part in ("issuer", "client_id")
        )
        and staff_sign_in.links_ever(db, tenant_id, str(installation.id))
    ):
        errors[""] = (
            "Staff have linked their accounts here: add a new connection for "
            "another provider or client id"
        )
    stored = (
        frozenset()
        if installation is None
        else sealed_store.stored_names(db, installation.id, tenant_id=tenant_id)
    )
    moved = (
        revision is not None
        and targets is not None
        and (lifecycle.current_network_targets(db, installation) != targets)
    )
    elsewhere = revision is not None and any(
        (revision.config_json or {}).get(part) != config.get(part)
        for part in _DESTINATION
    )
    # A sealed line can say where: a new one asks the other passwords again.
    said_where = getattr(registry.plugin(connector_key), "secrets_that_say_where", ())
    new_line = revision is not None and any(passwords.get(n) for n in said_where)
    for binding in manifest.secrets_asked:
        typed = passwords.get(binding.name) or ""
        if not typed and (binding.required or binding.name in stored):
            if binding.name not in stored:
                # The other application issues this key, and it can't make one
                # for this application before a connection names it. Without
                # the key the connection reads nothing and can't be turned on.
                if not config.get("source_application"):
                    errors[binding.name] = "Required"
            elif elsewhere:
                errors[binding.name] = "Enter it again: the address changed"
            elif moved:
                errors[binding.name] = "Enter it again: the address range changed"
            elif new_line:
                errors[binding.name] = "Enter it again: the sealed line changed"
    elsewhere_set = revision is not None and _account_part(
        revision.config_json or {}
    ) != _account_part(config)
    new_key = any(passwords.get(b.name) for b in manifest.secrets_asked)
    if revision is not None and (elsewhere_set or new_key):
        stopped_by = _stopped_by(elsewhere_set, same_account)
        open_on_it = [
            f"{use.count} {use.words}"
            for use in uses.of(db, tenant_id, installation.id)
            if use.holds in stopped_by
        ]
        if open_on_it:
            errors[""] = (
                f"Still open on this connection: {', '.join(open_on_it)}. Its "
                "account stays until they are finished. For a new key of the "
                "same account, say so below. For another account, add a new "
                "connection and choose it."
            )
    environment = "production"
    if installation is None and asks_reaches(manifest):
        if reaches in REACHES:
            environment = REACHES[reaches]
        else:
            errors["reaches"] = "Choose one"
    elif reaches:  # refused, so that nobody believes it was taken
        errors[""] = (
            "What a connection reaches is said only when it is added, and not in "
            "production."
        )
    # what was said about a test connection holds for what it was said about
    if revision is not None and installation.environment in NOT_REAL:
        if elsewhere or elsewhere_set or moved:
            errors[""] = (
                "This connection was added as a test one. Add a new connection "
                "for another address."
            )
        elif new_key and not same_account:
            errors[""] = (
                "This connection was added as a test one. A new key is for the "
                "same account: say so."
            )
    if installation is None and not errors:
        held = installations(tenant_id)
        if db.scalar(
            sa.select(held.id).where(
                held.tenant_id == tenant_id,
                held.connector_key == connector_key,
                held.name == name.strip(),
            )
        ):
            errors["name"] = "Already used"
    # An application that moved keeps its connection; a wrong one doesn't.
    before = {} if revision is None else dict(revision.config_json or {})
    application = str(before.get("source_application") or "")
    renamed = application != str(config.get("source_application") or "")
    if (
        application
        and (elsewhere or renamed)
        and _other_mark_waits(db, installation, application)
    ):
        errors[""] = (
            f"Records of another or a restored {application} wait here. If they "
            "are right, confirm them first. If the address was wrong, switch this "
            "connection off and add a new one."
        )
    # The application's name is in the content of every record received.
    if application and renamed and _has_received(db, installation):
        errors["source_application"] = "Another application: add a new connection."
    if errors:
        raise ConnectionRefused(errors)

    created = installation is None
    try:
        with db.begin_nested():
            if created:
                installation = lifecycle.create_draft(
                    db,
                    registry=registry,
                    connector_key=connector_key,
                    name=name,
                    environment=environment,
                    actor=actor,
                    tenant_id=tenant_id,
                )
            for capability_id in ready:
                if capability_id not in held_already:
                    lifecycle.add_binding(
                        db,
                        installation,
                        registry=registry,
                        capability_id=capability_id,
                        actor=actor,
                    )
            entered = []
            for binding in manifest.secrets_asked:
                if typed := passwords.get(binding.name):
                    sealed_store.put_connector_secret(
                        db,
                        installation,
                        binding.name,
                        typed,
                        network_targets=targets,
                        actor=actor,
                    )
                    entered.append(binding.name)
                    if binding.name in handshake.web_readable(
                        registry.plugin(manifest.connector_key)
                    ):
                        handshake.keep(
                            db,
                            tenant_id=tenant_id,
                            connection_id=installation.id,
                            name=binding.name,
                            value=typed,
                            actor_party_id=actor_party_id,
                        )
            names = sealed_store.stored_names(db, installation.id, tenant_id=tenant_id)
            written, new = lifecycle.put_config_revision(
                db,
                installation,
                registry=registry,
                config=config,
                secret_refs={
                    b.name: b.name for b in manifest.secrets_asked if b.name in names
                },
                network_targets=targets,
                actor=actor,
            )
            if entered and not new:
                if installation.state in lifecycle.LIVE_STATES:
                    lifecycle.disable(
                        db, installation, reason="password_changed", actor=actor
                    )
    except ConnectionRefused:
        raise
    except IntegrityError:  # two people adding the same name at once
        raise ConnectionRefused(
            {"name": "Already used"} if created else {"": STALE}
        ) from None
    except (lifecycle.LifecycleError, ValueError):
        # The engine's own refusals carry names and codes, never a value.
        raise ConnectionRefused({"": "The connection was not accepted"}) from None

    if entered and not created:
        _resume_password_pauses(db, installation, actor)
    # also on the way back to an earlier address, which makes no new revision
    if application and any(before.get(part) != config.get(part) for part in _MOVABLE):
        _start_change_lists_over(db, installation, actor)

    if (
        not created
        and connector_key == record_telling.CONNECTOR_KEY
        and before.get("address") != config.get("address")
    ):
        record_telling.address_changed(
            db,
            installation,
            str(before.get("address") or ""),
            str(config.get("address") or ""),
        )

    changed = sorted(k for k in {*before, *config} if before.get(k) != config.get(k))
    if created or new or entered:
        record_operation(
            db,
            action="connection.created" if created else "connection.changed",
            entity_type=_ENTITY,
            entity_id=str(installation.id),
            details={
                "actor": actor,
                "name": installation.name,
                "changed": changed,
                "allowed_range": allowed_range.strip(),
                "password_entered": bool(entered),
                "same_account_said": bool(entered) and same_account,
                **({"test": True} if created and environment in NOT_REAL else {}),
            },
            tenant_id=tenant_id,
        )
    return installation


def receiving(
    db: Any, installation: Any, *, registry: ConnectorRegistry
) -> list[tuple[Any, bool]]:
    """``(binding, has an address)`` for each capability a provider may call."""
    plugin = registry.plugin(installation.connector_key)
    held = bindings(installation.tenant_id)
    found = []
    for binding in db.execute(
        sa.select(held)
        .where(held.installation_id == installation.id)
        .order_by(held.capability_id)
    ).scalars():
        try:
            require_capability_mode(
                plugin, binding.capability_id, ConnectorMode.INGRESS
            )
        except ModeNotDeclaredError:
            continue
        found.append((binding, binding.ingress_endpoint_key is not None))
    return found


def new_callback_key(
    db: Any,
    installation: Any,
    binding_id: UUID,
    *,
    registry: ConnectorRegistry,
    actor_party_id: UUID,
) -> str:
    """Make, or replace, the address a provider calls. Shown once: a replaced
    address stops at once. ``LookupError``: nothing here receives under that id.
    """
    lock(db, installation)
    for binding, has_address in receiving(db, installation, registry=registry):
        if binding.id == binding_id:
            make = (
                lifecycle.rotate_ingress_endpoint
                if has_address
                else lifecycle.mint_ingress_endpoint
            )
            try:
                return make(db, binding, registry=registry, actor=str(actor_party_id))
            except lifecycle.LifecycleError:
                raise ConnectionRefused(
                    {"": "No address could be made for this connection"}
                ) from None
    raise LookupError(binding_id)


def pause(db: Any, installation: Any, *, actor_party_id: UUID) -> None:
    lock(db, installation)
    if installation.state not in lifecycle.LIVE_STATES:
        raise ConnectionRefused({"": f"This connection is {installation.state}"})
    lifecycle.disable(db, installation, reason="paused", actor=str(actor_party_id))
    # Changes the stamp even if it was off already: a waiting test is void.
    installation.updated_at = datetime.now(UTC)
    held = bindings(installation.tenant_id)
    for binding in db.execute(
        sa.select(held).where(held.installation_id == installation.id)
    ).scalars():
        binding.state = "disabled"
        binding.enabled_at = None
    db.flush()
    record_operation(
        db,
        action="connection.paused",
        entity_type=_ENTITY,
        entity_id=str(installation.id),
        details={"actor": str(actor_party_id), "name": installation.name},
        tenant_id=installation.tenant_id,
    )


def retire(db: Any, installation: Any, *, actor_party_id: UUID) -> None:
    """For good: it leaves every choice and is not switched on again. Refused
    while anything still needs it."""
    lock(db, installation)
    if installation.state == "retired":
        return
    needed = [
        f"{use.count} {use.words}"
        for use in uses.of(db, installation.tenant_id, installation.id)
    ]
    if needed:
        raise ConnectionRefused({"retire": f"Still needed: {', '.join(needed)}."})
    lifecycle.retire(db, installation, reason="retired", actor=str(actor_party_id))
    installation.updated_at = datetime.now(UTC)
    held = bindings(installation.tenant_id)
    for binding in db.execute(
        sa.select(held).where(held.installation_id == installation.id)
    ).scalars():
        binding.state = "disabled"
        binding.enabled_at = None
    db.flush()
    record_operation(
        db,
        action="connection.retired",
        entity_type=_ENTITY,
        entity_id=str(installation.id),
        details={"actor": str(actor_party_id), "name": installation.name},
        tenant_id=installation.tenant_id,
    )


def ready_lists(
    db: Any,
    installation: Any,
    *,
    registry: ConnectorRegistry,
    started: bool = False,
) -> None:
    """The list of each flow that is on: there, and with the time by which it
    must have succeeded. ``started`` counts that time from now, for a flow or a
    connection that has just been switched on; a flow that is off has none."""
    tenant_id = installation.tenant_id
    revision = current_revision(db, installation)
    config = {} if revision is None else dict(revision.config_json or {})
    held, lists = bindings(tenant_id), checkpoints(tenant_id)
    moment = datetime.now(UTC)
    _ready_report_list(db, installation, registry=registry)
    for flow in flows_of(
        installation.connector_key, config, capabilities_of(db, installation)
    ):
        settings = flow_settings(db, tenant_id, installation.id, flow.code)
        binding = db.execute(
            sa.select(held).where(
                held.installation_id == installation.id,
                held.capability_id == flow.capability_id,
            )
        ).scalar_one_or_none()
        if binding is None:
            continue
        found = db.execute(
            sa.select(lists).where(
                lists.tenant_id == tenant_id,
                lists.capability_binding_id == binding.id,
                lists.job_key == flow.resource,
            )
        ).scalar_one_or_none()
        if not settings["enabled"]:
            if found is not None:
                found.success_due_by = None
            continue
        if found is None:
            made = ensure_polling_checkpoint(
                db,
                capability_binding_id=binding.id,
                job_key=flow.resource,
                registry=registry,
                tenant_id=tenant_id,
            )
            found = db.get(lists, made.checkpoint.id)
        lag = timedelta(minutes=settings[MAX_LAG])
        if started or found.success_due_by is None:
            found.success_due_by = moment + lag
            if not found.attempt_count:
                found.next_attempt_at = moment
        else:  # the allowed lag may have changed
            since = found.last_success_at
            if since is not None:
                every = timedelta(seconds=settings["interval_seconds"])
                found.success_due_by = since + every + lag
            # A shorter interval counts at once.
            if not found.attempt_count:
                soonest = moment + timedelta(seconds=settings["interval_seconds"])
                found.next_attempt_at = min(found.next_attempt_at, soonest)
    db.flush()


def _ready_report_list(
    db: Any, installation: Any, *, registry: ConnectorRegistry
) -> None:
    """A connector that reads delivery reports has its list from the start."""
    wanted = getattr(registry.plugin(installation.connector_key), "report_list", None)
    if wanted is None:
        return
    capability_id, job_key = wanted
    held = bindings(installation.tenant_id)
    binding = db.execute(
        sa.select(held).where(
            held.installation_id == installation.id,
            held.capability_id == capability_id,
        )
    ).scalar_one_or_none()
    if binding is None or job_key in lists_of(db, installation):
        return
    made = ensure_polling_checkpoint(
        db,
        capability_binding_id=binding.id,
        job_key=job_key,
        registry=registry,
        tenant_id=installation.tenant_id,
    )
    # Due at once, and again after each read.
    found = db.get(checkpoints(installation.tenant_id), made.checkpoint.id)
    found.next_attempt_at = datetime.now(UTC)


def capabilities_of(db: Any, installation: Any) -> set[str]:
    """The capabilities bound on one connection."""
    held = bindings(installation.tenant_id)
    query = sa.select(held.capability_id).where(held.installation_id == installation.id)
    return set(db.execute(query).scalars())


def lists_of(db: Any, installation: Any) -> dict[str, Any]:
    """The list rows of one connection, by their name."""
    tenant_id = installation.tenant_id
    held, lists = bindings(tenant_id), checkpoints(tenant_id)
    query = (
        sa.select(lists)
        .join(held, held.id == lists.capability_binding_id)
        .where(lists.tenant_id == tenant_id, held.installation_id == installation.id)
    )
    return {row.job_key: row for row in db.execute(query).scalars()}


#: Why a list waits that a new password answers.
_PASSWORD_PAUSES: Final = ("access_refused", "secrets_unavailable")


def _resume_password_pauses(db: Any, installation: Any, actor: str) -> None:
    for checkpoint in lists_of(db, installation).values():
        if checkpoint.paused_code in _PASSWORD_PAUSES:
            resume_flow(
                db,
                tenant_id=installation.tenant_id,
                checkpoint_id=checkpoint.id,
                actor=actor,
            )


def applications(db: Any, tenant_id: UUID) -> dict[str, str]:
    """The applications the connections of this organisation read, each with why
    a key can't be made for it, "" where one can. Retired connections don't
    count; one that is paused or not yet switched on does."""
    where: dict[str, set[tuple[str, object]]] = {}
    for installation in listed(db, tenant_id):
        revision = current_revision(db, installation)
        config = {} if revision is None else revision.config_json or {}
        if name := str(config.get("source_application") or ""):
            address = str(config.get("address") or "").strip().casefold()
            where.setdefault(name, set()).add((address, config.get("port")))
    found = {}
    for name, addresses in where.items():
        try:
            validate_source_application(name)
        except InvalidSourceApplicationError:
            found[name] = "longer than 64 characters or not a name"
            continue
        # anybody can call itself anything: two places with one name, neither
        found[name] = "two connections name it at different addresses" * (
            len(addresses) > 1
        )
    return found


def reading_from(db: Any, tenant_id: UUID, application: str) -> list[UUID]:
    """The connections that read from this application."""
    Installation = installations(tenant_id)
    query = sa.select(Installation)
    if hasattr(Installation, "tenant_id"):
        query = query.where(Installation.tenant_id == tenant_id)
    found = []
    for installation in db.scalars(query):
        revision = current_revision(db, installation)
        config = {} if revision is None else revision.config_json or {}
        if config.get("source_application") == application:
            found.append(installation.id)
    return found
