# ruff: noqa: F811 - pytest fixtures imported from the sibling modules
"""An organisation's polling, as app_user, and the address ranges it is bound to."""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from dotmac_integration import poll_schedule, polling, spi
from dotmac_integration.conformance import (
    FAKE_CAPABILITY,
    FakePlugin,
    fake_capability_registry,
)
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_integration.engine_context import running_in_task
from dotmac_integration.execution import payload_digest
from dotmac_integration.models import (
    TenantCapabilityBinding,
    TenantConnectorConfigRevision,
    TenantConnectorInstallation,
)
from dotmac_integration.spi import InboundEvent, NetworkTarget, NetworkTargetError
from sqlalchemy import text

from tests.test_integration_isolation import migrated_scratch  # noqa: F401
from tests.test_integration_organisation_pg import (  # noqa: F401
    _audit_wiring,
    _count,
    app,
    keys,
    organisations,
)

RANGE = [
    {"cidr": "192.0.2.0/24", "protocol": "tcp", "first_port": 443, "last_port": 443}
]


def _answers(*addresses: str):
    """A resolver that answers with these addresses, for any name."""

    def resolve(host, port, **_):
        return [(2, 1, 6, "", (address, port)) for address in addresses]

    return resolve


class _Fetches:
    """A poll handler that checks the address before it would connect."""

    def __init__(self) -> None:
        self.addresses = ["192.0.2.10"]
        self.connected: list[str] = []

    def poll(self, cursor, *, config, secrets):
        self.connected.append(
            spi.checked_address(
                spi.bound_network_targets(config),
                "fleet.example",
                443,
                resolve=_answers(*self.addresses),
            )
        )
        event = InboundEvent(
            provider_event_id=f"e{len(self.connected)}",
            event_type="made.up",
            payload={"n": len(self.connected)},
        )
        return (event,), f"after-{len(self.connected)}"


def _job(app, tenant_id, handler) -> tuple[ConnectorRegistry, uuid.UUID]:
    """A saved, enabled connection with bound ranges and one polling job."""

    class _Plugin(FakePlugin):
        def poll_handler_for(self, capability_id):
            return handler

    plugin = _Plugin()
    registry = ConnectorRegistry((plugin,))
    with app(tenant_id) as db:
        installation = TenantConnectorInstallation(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            connector_key=plugin.manifest.connector_key,
            connector_version=plugin.manifest.version,
            spi_range=str(plugin.manifest.spi_range),
            manifest_digest=plugin.manifest.digest,
            name=uuid.uuid4().hex,
            state="enabled",
        )
        db.add(installation)
        db.flush()
        revision = TenantConnectorConfigRevision(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            installation_id=installation.id,
            revision=1,
            schema_version="1",
            config_json={},
            secret_refs={},
            network_targets_json=RANGE,
            config_digest=payload_digest(
                {
                    "config": {},
                    "secret_refs": {},
                    "schema_version": "1",
                    "network_targets": RANGE,
                }
            ),
        )
        db.add(revision)
        db.flush()
        installation.current_config_revision_id = revision.id
        binding = TenantCapabilityBinding(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            installation_id=installation.id,
            capability_id=FAKE_CAPABILITY,
            state="enabled",
        )
        db.add(binding)
        db.flush()
        made = polling.ensure_polling_checkpoint(
            db,
            capability_binding_id=binding.id,
            job_key="tail",
            registry=registry,
            tenant_id=tenant_id,
        )
        db.commit()
    return registry, made.checkpoint.id


def _unit_of_work(app, tenant_id):
    @contextmanager
    def unit():
        with app(tenant_id) as db:
            yield db
            db.commit()

    return unit


def _poll(app, tenant_id, registry, checkpoint_id):
    with running_in_task():
        return polling.poll_once(
            checkpoint_id=checkpoint_id,
            registry=registry,
            unit_of_work=_unit_of_work(app, tenant_id),
            capabilities=fake_capability_registry(),
            tenant_id=tenant_id,
        )


def _state(app, tenant_id, checkpoint_id):
    with app(tenant_id) as db:
        return poll_schedule.retry_state(
            db, checkpoint_id=checkpoint_id, tenant_id=tenant_id
        )


def _receipts(app, tenant_id, checkpoint_id) -> int:
    with app(tenant_id) as db:
        return db.scalar(
            text(
                "SELECT count(*) FROM mod_intg.tenant_inbox_receipts r"
                " JOIN mod_intg.tenant_polling_checkpoints c"
                " ON c.capability_binding_id = r.capability_binding_id"
                " WHERE c.id = :c"
            ),
            {"c": checkpoint_id},
        )


def test_an_organisations_job_is_polled_into_its_own_inbox(app, organisations) -> None:
    mine, other = organisations
    handler = _Fetches()
    registry, job = _job(app, mine, handler)
    with app(mine) as db:
        due = poll_schedule.due_polling_jobs(db, tenant_id=mine)
        assert job in [item.checkpoint_id for item in due]

    result = _poll(app, mine, registry, job)

    assert (result.recorded, result.checkpoint_version) == (1, 2)
    assert handler.connected == ["192.0.2.10"]
    assert _receipts(app, mine, job) == 1
    with app(other) as db:
        assert poll_schedule.due_polling_jobs(db, tenant_id=other) == ()
        with pytest.raises(polling.PollUnavailable):
            polling.prepare_poll(
                db, checkpoint_id=job, registry=registry, tenant_id=other
            )
        for table in ("tenant_inbox_receipts", "tenant_polling_checkpoints"):
            assert _count(db, table) == 0


def test_a_name_that_changes_to_an_address_outside_the_range_is_refused(
    app, organisations
) -> None:
    mine, other = organisations
    handler = _Fetches()
    registry, job = _job(app, mine, handler)
    _poll(app, mine, registry, job)
    handler.addresses = ["198.51.100.7"]

    with pytest.raises(polling.PollConnectorRaised, match="NetworkTargetError"):
        _poll(app, mine, registry, job)

    assert handler.connected == ["192.0.2.10"]
    assert _receipts(app, mine, job) == 1
    state = _state(app, mine, job)
    assert (state.version, state.attempt_count) == (2, 1)
    with app(mine) as db:
        history = poll_schedule.poll_failure_history(
            db, checkpoint_id=job, tenant_id=mine
        )
        assert [item.failure_code for item in history] == ["connector_raised"]
    with app(other) as db:
        assert _count(db, "tenant_polling_attempt_failures") == 0
    with app(mine) as db:
        removed = poll_schedule.prune_poll_failure_history(
            db, older_than=datetime.now(UTC) + timedelta(days=1), tenant_id=mine
        )
        assert removed >= 1
        db.commit()


def test_an_address_inside_the_range_is_the_one_returned() -> None:
    targets = [NetworkTarget("192.0.2.0/24", "tcp", 443, 443)]
    assert (
        spi.checked_address(
            targets, "a.example", 443, resolve=_answers("192.0.2.1", "192.0.2.2")
        )
        == "192.0.2.1"
    )


@pytest.mark.parametrize(
    ("port", "addresses"),
    [
        (443, ["198.51.100.1"]),
        (443, ["192.0.2.1", "198.51.100.1"]),  # one stray answer refuses all
        (80, ["192.0.2.1"]),  # a redirect to another port
        (443, []),
    ],
)
def test_an_address_outside_the_range_is_refused(port, addresses) -> None:
    targets = [NetworkTarget("192.0.2.0/24", "tcp", 443, 443)]
    with pytest.raises(NetworkTargetError):
        spi.checked_address(targets, "b.example", port, resolve=_answers(*addresses))


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "169.254.169.254",
        "0.0.0.0",  # noqa: S104 - an address to refuse, not one to bind
        "::1",
        "::ffff:127.0.0.1",
        "fd00:ec2::254",
    ],
)
def test_some_addresses_are_refused_whatever_the_range_says(address) -> None:
    everything = [
        NetworkTarget("0.0.0.0/0", "tcp", 443, 443),
        NetworkTarget("::/0", "tcp", 443, 443),
    ]
    with pytest.raises(NetworkTargetError, match="never"):
        spi.checked_address(everything, "c.example", 443, resolve=_answers(address))


@pytest.mark.parametrize(
    "address",
    [
        "::ffff:127.0.0.1",
        "::127.0.0.1",
        "64:ff9b::7f00:1",
        "64:ff9b::a9fe:a9fe",
        "64:ff9b:1::a00:1",
        "2002:7f00:1::",
        "2001:0:4136:e378:8000:63bf:80ff:fffe",
        "0.1.2.3",
        "168.63.129.16",
    ],
)
def test_a_hidden_or_reserved_address_is_refused_under_the_widest_ranges(address):
    wide = tuple(
        NetworkTarget(cidr=cidr, protocol="tcp", first_port=443, last_port=443)
        for cidr in ("0.0.0.0/0", "::/0")
    )
    with pytest.raises(NetworkTargetError, match="never"):
        spi.checked_address(wide, "fleet.example", 443, resolve=_answers(address))


@pytest.mark.parametrize(
    "address", ["2001:db8::1", "64:ff9b::c000:20a", "2002:c000:20a::"]
)
def test_a_carried_public_address_is_still_allowed(address):
    wide = (NetworkTarget(cidr="::/0", protocol="tcp", first_port=1, last_port=65535),)
    assert (
        spi.checked_address(wide, "fleet.example", 443, resolve=_answers(address))
        == address
    )
