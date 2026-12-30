"""PARITY: installation lifecycle, manifest adoption, delivery, installation API.

This file is the local evidence for the four suites `EXTRACTION.toml` marks as
porting. Each test names its source suite, so `ported_to` in the dossier points
at something real rather than at a promise.

  dotmac_sub:tests/test_integration_installations.py      -> Lifecycle
  dotmac_sub:tests/test_integration_manifest_adoption.py  -> Adoption
  dotmac_sub:tests/test_integration_delivery.py           -> Delivery
  dotmac_sub:tests/test_integration_installation_api.py   -> ApiServiceBehaviour

The installation-API suite is ported as SERVICE behaviour only: the HTTP surface
belongs to the `dotmac_integrator` assembly, which owns its own transport tests.
What ports is what the routes would call.
"""

from __future__ import annotations

import pytest
from dotmac_integration import (
    CapabilityBinding,
    CapabilityDeclaration,
    ConnectorConfigRevision,
    ConnectorInstallation,
    ConnectorManifest,
    DeliveryAttempt,
    EgressDeclaration,
    ExecutionPolicy,
    FleetPortRange,
    FleetTargetDeclaration,
    LifecycleError,
    LostClaim,
    NetworkTarget,
    NetworkTargetError,
    Outcome,
    OutcomeStatus,
    SecretValueError,
    add_binding,
    adopt_manifest,
    create_draft,
    current_network_targets,
    disable,
    enable,
    enqueue_delivery,
    invoke,
    prepare,
    preview_adoption,
    put_config_revision,
    quarantine,
    retire,
    set_binding_enabled,
    settle,
)
from dotmac_integration import module as integration_module
from dotmac_integration.conformance import (
    FAKE_CAPABILITY,
    fake_manifest,
    fake_plugin,
    fake_registry,
)
from dotmac_integration.sealed_store import ConnectorSecret
from dotmac_integration.spi import InvalidManifestError
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.models_platform import PlatformAdmin, PlatformAuditEvent
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from tests.integration_engine_reader import with_reader
from tests.integration_secret_rows import list_stored
from tests.record_app_key import record_app_key

invoke = with_reader(invoke)

OTHER_CAPABILITY = "ticket.observation.v1"


@pytest.fixture(autouse=True)
def _installed_integration_audit_actions() -> None:
    """Containment transitions write to the kernel's platform ledger, and
    `write_platform_audit_event` refuses an undeclared action. The standalone
    module tests install this module's declaration registry rather than route
    around that refusal."""
    install_audit_actions(AuditActionRegistry.from_manifests([integration_module]))


@pytest.fixture()
def db() -> Session:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_intg": None}},
    )
    for model in (
        ConnectorInstallation,
        ConnectorSecret,
        ConnectorConfigRevision,
        CapabilityBinding,
        DeliveryAttempt,
    ):
        model.__table__.create(engine)
    # The kernel's ONE platform audit ledger — `quarantine` and
    # `release_quarantine` write to it.
    PlatformAdmin.__table__.create(engine)
    PlatformAuditEvent.__table__.create(engine)
    record_app_key(engine)
    with Session(engine) as session:
        yield session


@pytest.fixture()
def registry():
    return fake_registry()


def _schema_registry():
    manifest = ConnectorManifest(
        connector_key="conformance_fake",
        version="1.0.0",
        spi_range=fake_manifest().spi_range,
        capabilities=(
            CapabilityDeclaration(
                capability_id=FAKE_CAPABILITY,
                config_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["region"],
                    "properties": {
                        "region": {"type": "string", "minLength": 1},
                    },
                },
            ),
        ),
        secret_bindings=(),
        egress=EgressDeclaration(),
        fleet_targets=FleetTargetDeclaration(),
    )
    return fake_registry(plugins=[fake_plugin(manifest_=manifest)])


# ── Lifecycle (test_integration_installations.py) ───────────────────────────


def test_a_draft_pins_the_connector_installed_right_now(db: Session, registry) -> None:
    """Capturing the digest at draft time is what makes a later upgrade a
    visible ADOPTION decision rather than a silent change underneath."""
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    assert installation.state == "draft"
    assert installation.manifest_digest == registry.get("conformance_fake").digest
    assert installation.spi_range == str(registry.get("conformance_fake").spi_range)


def test_an_identical_configuration_does_not_mint_a_second_revision(
    db: Session, registry
) -> None:
    """Otherwise every reconcile inflates the history until "when did this last
    change?" stops being answerable."""
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    first, new_first = put_config_revision(
        db, installation, registry=registry, config={"a": 1}
    )
    second, new_second = put_config_revision(
        db, installation, registry=registry, config={"a": 1}
    )

    assert new_first and not new_second
    assert first.id == second.id
    assert first.revision == 1


def test_a_changed_configuration_mints_the_next_revision(db: Session, registry) -> None:
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    put_config_revision(db, installation, registry=registry, config={"a": 1})
    second, is_new = put_config_revision(
        db, installation, registry=registry, config={"a": 2}
    )

    assert is_new
    assert second.revision == 2
    assert installation.current_config_revision_id == second.id


def test_schema_version_is_part_of_configuration_identity(
    db: Session, registry
) -> None:
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    first, _ = put_config_revision(
        db, installation, registry=registry, config={"a": 1}, schema_version="1"
    )
    second, is_new = put_config_revision(
        db, installation, registry=registry, config={"a": 1}, schema_version="2"
    )

    assert is_new
    assert first.config_digest != second.config_digest


def test_bound_capability_schema_is_enforced_before_a_revision_is_written(
    db: Session,
) -> None:
    registry = _schema_registry()
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    add_binding(db, installation, registry=registry, capability_id=FAKE_CAPABILITY)

    with pytest.raises(LifecycleError, match="config_required"):
        put_config_revision(db, installation, registry=registry, config={})

    assert installation.current_config_revision_id is None


def test_binding_validates_an_existing_revision_before_it_mutates(
    db: Session,
) -> None:
    registry = _schema_registry()
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    revision, _ = put_config_revision(
        db,
        installation,
        registry=registry,
        config={"must-never-reach-the-error": True},
    )

    with pytest.raises(LifecycleError) as refused:
        add_binding(db, installation, registry=registry, capability_id=FAKE_CAPABILITY)

    assert "must-never-reach-the-error" not in str(refused.value)
    assert revision.validation_status == "pending"
    assert db.query(CapabilityBinding).count() == 0


def test_a_new_configuration_invalidates_activation_until_revalidated(
    db: Session, registry
) -> None:
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    binding = add_binding(
        db, installation, registry=registry, capability_id=FAKE_CAPABILITY
    )
    first, _ = put_config_revision(db, installation, registry=registry, config={"a": 1})
    enable(db, installation, registry=registry)
    set_binding_enabled(db, installation, binding, registry=registry, enabled=True)
    assert first.validation_status == "valid"

    second, _ = put_config_revision(
        db, installation, registry=registry, config={"a": 2}
    )

    assert second.validation_status == "pending"
    assert installation.state == "draft"
    assert installation.state_reason == "configuration_changed"
    assert installation.validated_at is None
    assert binding.state == "disabled"
    assert binding.enabled_at is None


def test_rebinding_is_idempotent_and_invalidates_activation(
    db: Session, registry
) -> None:
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    first = add_binding(
        db,
        installation,
        registry=registry,
        capability_id=FAKE_CAPABILITY,
        scope={"account": "one"},
    )
    second = add_binding(
        db,
        installation,
        registry=registry,
        capability_id=FAKE_CAPABILITY,
        scope={"account": "two"},
    )

    assert second.id == first.id
    assert second.scope_json == {"account": "two"}
    assert second.state == "disabled"
    assert installation.state == "draft"
    assert installation.state_reason == "capability_binding_changed"


def test_a_literal_secret_never_reaches_a_revision(db: Session, registry) -> None:
    """Refused before the write, because a revision is immutable and ends up in
    every backup."""
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    with pytest.raises(SecretValueError):
        put_config_revision(
            db,
            installation,
            registry=registry,
            config={"auth": {"api_key": "sk_live_x"}},
        )


def test_a_binding_starts_disabled(db: Session, registry) -> None:
    """Binding states intent; enabling is a live decision. Collapsing them would
    enable a capability the moment someone wrote it down."""
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    binding = add_binding(
        db, installation, registry=registry, capability_id=FAKE_CAPABILITY
    )
    assert binding.state == "disabled"


def test_binding_an_undeclared_capability_is_refused(db: Session, registry) -> None:
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    with pytest.raises(InvalidManifestError, match="does not declare capability"):
        add_binding(db, installation, registry=registry, capability_id=OTHER_CAPABILITY)


def test_enabling_requires_a_configuration_revision(db: Session, registry) -> None:
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    with pytest.raises(LifecycleError, match="no configuration revision"):
        enable(db, installation, registry=registry)


def test_enablement_is_gated_on_a_live_connection_check(db: Session) -> None:
    """Static validation cannot tell a wrong credential from a right one.

    Without this the failure surfaces on the first real event, after the
    operator was told the integration was live.
    """
    unhealthy = fake_registry(plugins=[fake_plugin(healthy=False)])
    installation = create_draft(
        db, registry=unhealthy, connector_key="conformance_fake", name="primary"
    )
    put_config_revision(db, installation, registry=unhealthy, config={"a": 1})

    with pytest.raises(LifecycleError, match="connection validation failed"):
        enable(db, installation, registry=unhealthy)
    assert installation.state == "validating"
    assert "unreachable" in installation.state_reason
    revision = db.get(ConnectorConfigRevision, installation.current_config_revision_id)
    assert revision is not None
    assert revision.validation_status == "invalid"
    assert revision.validation_errors == ["unreachable"]
    assert installation.state_reason == "unreachable"
    assert "fake is set unhealthy" not in installation.state_reason


def test_a_raising_connection_check_cannot_render_connector_material(
    db: Session,
) -> None:
    material = "must-never-reach-state-or-exception"
    registry = fake_registry(
        plugins=[fake_plugin(validation_raises=RuntimeError(material))]
    )
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    put_config_revision(db, installation, registry=registry, config={"a": 1})

    with pytest.raises(LifecycleError) as refused:
        enable(db, installation, registry=registry)

    assert material not in str(refused.value)
    assert refused.value.__cause__ is None
    assert material not in (installation.state_reason or "")
    revision = db.get(ConnectorConfigRevision, installation.current_config_revision_id)
    assert revision is not None
    assert revision.validation_errors == ["connection_validation_failed"]


def test_a_healthy_connection_enables(db: Session, registry) -> None:
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    put_config_revision(db, installation, registry=registry, config={"a": 1})
    enable(db, installation, registry=registry)

    assert installation.state == "enabled"
    assert installation.enabled_at is not None
    assert installation.state_reason is None


def test_disable_and_quarantine_are_distinct_states(db: Session, registry) -> None:
    """A disabled installation is waiting for a person; a quarantined one is
    waiting for an explanation. They need different responses."""
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    disable(db, installation, reason="operator paused")
    assert installation.state == "disabled"

    quarantine(db, installation, reason="repeated auth failures")
    assert installation.state == "quarantined"


def test_retiring_keeps_the_configuration_history(db: Session, registry) -> None:
    """Retiring an integration must not destroy the evidence of what it did."""
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    revision, _ = put_config_revision(
        db, installation, registry=registry, config={"a": 1}
    )
    retire(db, installation, reason="replaced")

    assert installation.state == "retired"
    assert db.get(ConnectorConfigRevision, revision.id) is not None


def test_a_retired_installation_takes_no_more_configuration(
    db: Session, registry
) -> None:
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    retire(db, installation, reason="done")
    with pytest.raises(LifecycleError, match="retired"):
        put_config_revision(db, installation, registry=registry, config={"a": 1})


# ── Manifest adoption (test_integration_manifest_adoption.py) ───────────────


def _upgraded(capabilities=(FAKE_CAPABILITY,)):
    """The same connector key at a newer version, with the old manifest kept
    inside it as the adoption window."""
    return fake_plugin(
        manifest_=fake_manifest(version="2.0.0", capabilities=capabilities),
        historical=(fake_manifest(version="1.0.0"),),
    )


def test_preview_changes_nothing(db: Session, registry) -> None:
    """An operator needs to see the consequence BEFORE the decision."""
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    before = installation.manifest_digest
    upgraded = fake_registry(plugins=[_upgraded()])

    preview = preview_adoption(db, installation, registry=upgraded)

    assert preview.adoption_required
    assert installation.manifest_digest == before


def test_the_adoption_window_honours_a_previously_pinned_digest(
    db: Session, registry
) -> None:
    """The historical manifest lives INSIDE the superseding distribution, so the
    pin an installed revision was adopted against travels with it."""
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    upgraded = fake_registry(plugins=[_upgraded()])
    assert preview_adoption(db, installation, registry=upgraded).honours_current_pin


def test_adoption_is_refused_when_it_would_strand_a_bound_capability(
    db: Session, registry
) -> None:
    """Applying it anyway leaves a binding pointing at a contract the connector
    no longer implements — an integration that reports healthy and cannot run."""
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    add_binding(db, installation, registry=registry, capability_id=FAKE_CAPABILITY)

    narrowed = fake_registry(
        plugins=[
            fake_plugin(
                manifest_=fake_manifest(
                    version="2.0.0", capabilities=("conformance.other.v1",)
                )
            )
        ]
    )
    preview = preview_adoption(db, installation, registry=narrowed)
    assert preview.blocked
    with pytest.raises(LifecycleError, match="would strand"):
        adopt_manifest(db, installation, registry=narrowed)


def test_adoption_is_idempotent(db: Session, registry) -> None:
    """Adoption is exactly the operation someone retries after a timeout, so a
    second attempt must succeed rather than error."""
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    upgraded = fake_registry(plugins=[_upgraded()])

    first = adopt_manifest(db, installation, registry=upgraded)
    second = adopt_manifest(db, installation, registry=upgraded)

    assert first.adoption_required
    assert not second.adoption_required
    assert installation.connector_version == "2.0.0"


# ── Delivery through the fake plugin (test_integration_delivery.py) ─────────


def _enabled(db: Session, registry) -> tuple:
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    binding = add_binding(
        db, installation, registry=registry, capability_id=FAKE_CAPABILITY
    )
    list_stored(db, installation, "x-token")
    put_config_revision(
        db,
        installation,
        registry=registry,
        config={"a": 1},
        secret_refs={"token": "x-token"},
    )
    enable(db, installation, registry=registry)
    set_binding_enabled(db, installation, binding, registry=registry, enabled=True)
    return installation, binding


def test_a_dispatch_reaches_the_plugin_with_materialized_secrets(
    db: Session, registry
) -> None:
    """The invoke phase resolves references to values for ONE call. Nothing
    persists them."""
    installation, binding = _enabled(db, registry)
    delivery, _ = enqueue_delivery(
        db,
        installation_id=installation.id,
        capability_binding_id=binding.id,
        event_type="message.send",
        idempotency_key="k1",
        payload={"text": "hi"},
    )
    plugin = registry.plugin("conformance_fake")

    prepared = prepare(db, delivery, registry=registry)
    assert prepared is not None
    outcome = invoke(
        prepared,
        registry=registry,
        resolve_secrets=lambda refs: {k: "resolved" for k in refs},
    )
    settle(db, delivery, outcome, prepared=prepared)

    assert delivery.state == "delivered"
    assert plugin.seen[0].secrets == {"token": "resolved"}
    assert plugin.seen[0].payload == {"text": "hi"}


def test_invoke_cannot_be_given_a_database_session() -> None:
    """The boundary is enforced by what a caller CANNOT pass.

    A transaction held across provider I/O holds row locks, blocks the
    dispatcher and eventually exhausts the pool — integrations die of this far
    more often than of bad payloads.
    """
    import inspect

    parameters = set(inspect.signature(invoke).parameters)
    assert "db" not in parameters and "session" not in parameters


def test_a_raising_plugin_requires_reconciliation(db: Session) -> None:
    """A throw tells us nothing about whether the effect LANDED.

    Corrected in review: this used to classify as RETRYABLE, which re-sends an
    effect the provider may already have applied. Only an explicit connector
    outcome may ask for a retry. Fully covered in
    `test_integration_dispatch_safety.py`; kept here because the delivery suite
    this file ports exercises the same path.
    """
    broken = fake_registry(
        plugins=[fake_plugin(raises=RuntimeError("provider exploded"))]
    )
    installation, binding = _enabled(db, broken)
    delivery, _ = enqueue_delivery(
        db,
        installation_id=installation.id,
        capability_binding_id=binding.id,
        event_type="e",
        idempotency_key="k",
        payload={},
    )

    prepared = prepare(db, delivery, registry=broken)
    outcome = invoke(prepared, registry=broken, resolve_secrets=lambda r: {})

    assert outcome.status is OutcomeStatus.RECONCILIATION_REQUIRED
    assert outcome.error_code == "connector_raised"

    settle(db, delivery, outcome, prepared=prepared)
    assert delivery.state == "reconciliation_required"
    assert delivery.next_attempt_at is None


def test_settle_refuses_to_overwrite_another_workers_outcome(
    db: Session, registry
) -> None:
    """A worker whose lease expired mid-call must not clobber the result of the
    worker that took over."""
    installation, binding = _enabled(db, registry)
    delivery, _ = enqueue_delivery(
        db,
        installation_id=installation.id,
        capability_binding_id=binding.id,
        event_type="e",
        idempotency_key="k",
        payload={},
    )
    prepared = prepare(db, delivery, registry=registry)

    # Another worker takes over: the attempt counter moves on.
    delivery.attempt_count += 1
    db.flush()

    with pytest.raises(LostClaim, match="no longer holds the claim"):
        settle(db, delivery, Outcome(status=OutcomeStatus.SUCCEEDED), prepared=prepared)


def test_a_contended_delivery_prepares_as_none(db: Session, registry) -> None:
    """A lost claim is not an error — the caller moves on."""
    installation, binding = _enabled(db, registry)
    delivery, _ = enqueue_delivery(
        db,
        installation_id=installation.id,
        capability_binding_id=binding.id,
        event_type="e",
        idempotency_key="k",
        payload={},
    )
    assert prepare(db, delivery, registry=registry) is not None
    assert prepare(db, delivery, registry=registry) is None


# ── Installation API, SERVICE behaviour only (test_integration_installation_api.py)


def test_the_service_never_commits_or_opens_a_session() -> None:
    """Transaction authority stays with the composing assembly.

    A service that committed would make it impossible to put several of these in
    one unit of work — the reason the host owns the transaction.
    """
    import inspect

    from dotmac_integration import lifecycle

    source = inspect.getsource(lifecycle)
    for forbidden in (
        "db.commit()",
        "db.rollback()",
        "sessionmaker(",
        "create_engine(",
    ):
        assert forbidden not in source, forbidden
    assert "db.flush()" in source


def test_the_service_surface_the_routes_would_call_is_complete(
    db: Session, registry
) -> None:
    """The HTTP layer belongs to the assembly; what ports is what it calls.

    Drives the whole operator journey end to end, which is what the API suite
    covered in the source.
    """
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    put_config_revision(db, installation, registry=registry, config={"a": 1})
    binding = add_binding(
        db, installation, registry=registry, capability_id=FAKE_CAPABILITY
    )
    enable(db, installation, registry=registry)
    set_binding_enabled(db, installation, binding, registry=registry, enabled=True)

    assert installation.state == "enabled"
    assert binding.state == "enabled"

    set_binding_enabled(db, installation, binding, registry=registry, enabled=False)
    disable(db, installation, reason="paused")
    assert binding.state == "disabled"
    assert installation.state == "disabled"


# ── Fleet network targets (SPI 1.7) ─────────────────────────────────────────


def _fleet_registry(port: int = 3799):
    manifest = ConnectorManifest(
        connector_key="conformance_fake",
        version="1.0.0",
        spi_range=fake_manifest().spi_range,
        capabilities=(CapabilityDeclaration(capability_id=FAKE_CAPABILITY),),
        secret_bindings=(),
        egress=EgressDeclaration(),
        fleet_targets=FleetTargetDeclaration(
            port_ranges=(FleetPortRange("udp", port, port),)
        ),
    )
    return fake_registry(plugins=[fake_plugin(manifest_=manifest)])


def test_network_targets_are_validated_covered_and_readable(
    db: Session,
) -> None:
    registry = _fleet_registry()
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    target = NetworkTarget("10.20.0.0/16", "udp", 3799, 3799)
    revision, is_new = put_config_revision(
        db, installation, registry=registry, config={}, network_targets=[target]
    )
    assert is_new
    assert current_network_targets(db, installation) == (target,)

    # Targets are part of configuration identity.
    again, is_new_again = put_config_revision(
        db, installation, registry=registry, config={}, network_targets=[target]
    )
    assert not is_new_again and again.id == revision.id
    changed, is_new_changed = put_config_revision(
        db, installation, registry=registry, config={}, network_targets=[]
    )
    assert is_new_changed and changed.revision == 2
    assert current_network_targets(db, installation) == ()


def test_network_targets_exceeding_the_ceiling_are_refused_before_write(
    db: Session, registry
) -> None:
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    # The conformance fake declares an empty ceiling: deny-all.
    with pytest.raises(NetworkTargetError, match="deny-all"):
        put_config_revision(
            db,
            installation,
            registry=registry,
            config={},
            network_targets=[NetworkTarget("10.20.0.0/16", "udp", 3799, 3799)],
        )
    assert current_network_targets(db, installation) == ()


def test_adoption_is_blocked_when_the_new_ceiling_strands_targets(
    db: Session,
) -> None:
    wide = _fleet_registry(port=3799)
    installation = create_draft(
        db, registry=wide, connector_key="conformance_fake", name="primary"
    )
    put_config_revision(
        db,
        installation,
        registry=wide,
        config={},
        network_targets=[NetworkTarget("10.20.0.0/16", "udp", 3799, 3799)],
    )
    # Simulate the connector being replaced by a release whose manifest is a
    # historical pin for the old digest but whose new ceiling moved ports.
    old_manifest = wide.get("conformance_fake")
    narrow_manifest = ConnectorManifest(
        connector_key="conformance_fake",
        version="2.0.0",
        spi_range=fake_manifest().spi_range,
        capabilities=(CapabilityDeclaration(capability_id=FAKE_CAPABILITY),),
        secret_bindings=(),
        egress=EgressDeclaration(),
        fleet_targets=FleetTargetDeclaration(
            port_ranges=(FleetPortRange("udp", 1812, 1813),)
        ),
    )
    plugin = fake_plugin(manifest_=narrow_manifest, historical=(old_manifest,))
    narrow = fake_registry(plugins=[plugin])
    preview = preview_adoption(db, installation, registry=narrow)
    assert preview.network_targets_blocked
    assert preview.blocked
    with pytest.raises(LifecycleError, match="fleet network targets"):
        adopt_manifest(db, installation, registry=narrow)


def test_an_installation_name_is_unique_per_connector(db: Session, registry) -> None:
    """Two installations of one connector must be distinguishable by name, or an
    operator cannot say which one they are configuring."""
    from sqlalchemy.exc import IntegrityError

    create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    with pytest.raises(IntegrityError):
        create_draft(
            db, registry=registry, connector_key="conformance_fake", name="primary"
        )


def test_the_policy_is_injected_not_hardcoded(db: Session, registry) -> None:
    """Operational numbers are a deployment decision."""
    installation, binding = _enabled(db, registry)
    delivery, _ = enqueue_delivery(
        db,
        installation_id=installation.id,
        capability_binding_id=binding.id,
        event_type="e",
        idempotency_key="k",
        payload={},
    )
    prepared = prepare(
        db, delivery, registry=registry, policy=ExecutionPolicy(lease_seconds=1)
    )
    assert prepared is not None
    assert delivery.leased_until is not None
