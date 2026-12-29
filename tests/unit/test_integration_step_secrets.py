"""Secrets an owner supplies with a plan: sealed before any row, never clear.

Input shapes are those of the RouterOS and GenieACS connectors. Values are made
by the test; assertions compare booleans.
"""

from __future__ import annotations

import base64
import itertools
import json
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from urllib.parse import quote, quote_plus

import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from dotmac_integration import (
    CapabilityBinding,
    CapabilityContract,
    CapabilityOwner,
    CapabilityRegistry,
    ConnectorConfigRevision,
    ConnectorInstallation,
    SchemaGrace,
    equipment,
)
from dotmac_integration import module as integration_module
from dotmac_integration.conformance import FAKE_CAPABILITY, FakePlugin, fake_registry
from dotmac_integration.lifecycle import (
    LifecycleError,
    add_binding,
    create_draft,
    enable,
    put_config_revision,
    set_binding_enabled,
)
from dotmac_integration.provisioning import (
    ProvisionConflict,
    ProvisionOperation,
    ProvisionStepAttempt,
    invoke_provision,
    prepare_provision,
    request_provision_cancel,
    settle_provision,
    submit_provision_operation,
)
from dotmac_integration.sealed_inputs import (
    ProvisionStepSecret,
    _Store,
    destination_of,
)
from dotmac_integration.sealed_store import (
    ConnectorSecret,
    put_connector_secret,
)
from dotmac_integration.secret_refs import SecretValueError
from dotmac_integration.spi import (
    InvalidManifestError,
    ProvisioningResult,
    ProvisionPlanResult,
    ProvisionResultStatus,
    ProvisionStep,
)
from dotmac_kernel import settings_crypto as sc
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.models_platform import PlatformAdmin, PlatformAuditEvent
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from tests.integration_engine_reader import with_reader
from tests.integration_secret_rows import list_stored
from tests.record_app_key import record_app_key

invoke_provision = with_reader(invoke_provision)

MODELS = (
    ConnectorInstallation,
    ConnectorConfigRevision,
    CapabilityBinding,
    ProvisionOperation,
    ProvisionStepAttempt,
    ProvisionStepSecret,
    ConnectorSecret,
    PlatformAdmin,
    PlatformAuditEvent,
)


@pytest.fixture(autouse=True)
def _may_send(monkeypatch):
    """The send gate has its own tests; here the engine is what is tested."""
    monkeypatch.setattr(equipment, "why_not", lambda *a: "")


def _key(key_id: str, active: bool = True) -> sc.AppKey:
    private = X25519PrivateKey.generate()
    return sc.AppKey(
        key_id=key_id,
        active=active,
        settings_key=Fernet.generate_key().decode(),
        outside_public=private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        ),
        outside_private=private.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        ),
    )


@pytest.fixture(autouse=True)
def _setup():
    install_audit_actions(AuditActionRegistry.from_manifests([integration_module]))
    sc.install_app_keys([_key("ak-test")])
    yield
    sc.clear_app_keys()


@pytest.fixture()
def db() -> Session:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_intg": None}},
    )
    for model in MODELS:
        model.__table__.create(engine)
    record_app_key(engine)
    with Session(engine) as session:
        yield session


CONTRACTS = CapabilityRegistry(
    (
        CapabilityContract(
            capability_id=FAKE_CAPABILITY,
            owner=CapabilityOwner(application="alpha", module="network"),
            summary="synthetic provisioning contract",
            schema_grace=SchemaGrace(
                reason="fixtures publish no payload schema",
                retire_after=date(2099, 12, 31),
                tracked_by="tests/unit/test_integration_step_secrets.py",
            ),
        ),
    )
)


class _Seen:
    """A connector that records what it was given and echoes what it is told."""

    def __init__(self, echo: str = "", answer=None) -> None:
        self.secrets: dict[str, dict] = {}
        self.echo = echo
        self.answer = answer

    def plan(self, request):
        self.secrets["plan"] = dict(request.secrets)
        return ProvisionPlanResult(
            plan_hash=request.plan_hash, steps=request.steps, evidence={}
        )

    def observe(self, request):
        return ProvisioningResult(status=ProvisionResultStatus.SUCCEEDED)

    def cancel(self, request):
        return ProvisioningResult(status=ProvisionResultStatus.CANCELLED)

    def apply(self, request):
        self.secrets["apply"] = dict(request.secrets)
        value = request.secrets.get(self.echo, "")
        evidence = {"said": f"applied {value}"} if value else {}
        if self.answer is not None:
            evidence = self.answer(value)
        return ProvisioningResult(
            status=ProvisionResultStatus.SUCCEEDED, evidence=evidence
        )


@dataclass(frozen=True)
class _Plugin(FakePlugin):
    handler: object = None
    answer_fields: object = None

    def provisioning_handler_for(self, capability_id: str):
        return self.handler


def _enabled(db: Session, handler: _Seen):
    plugin = _Plugin(
        handler=handler, answer_fields={FAKE_CAPABILITY: ("said", "before")}
    )
    registry = fake_registry(plugins=[plugin])
    installation = create_draft(
        db, registry=registry, connector_key="conformance_fake", name="primary"
    )
    binding = add_binding(
        db, installation, registry=registry, capability_id=FAKE_CAPABILITY
    )
    put_config_revision(db, installation, registry=registry, config={})
    enable(db, installation, registry=registry)
    set_binding_enabled(db, installation, binding, registry=registry, enabled=True)
    return registry, installation, binding


ROUTEROS = {
    "device": "router-1",
    "resource": "wireguard_peer",
    "values": {"interface": "wg0", "preshared-key": {"secret": "wg"}},
}
GENIEACS = {
    "device": "cpe-1",
    "expect": {},
    "set_by_ref": [
        {
            "path": "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1"
            ".PreSharedKey.1.PreSharedKey",
            "secret_ref": "wifi",
            "type": "xsd:string",
        }
    ],
}


def _steps(*inputs: dict) -> list[ProvisionStep]:
    return [
        ProvisionStep(
            step_key=f"s{i}", endpoint_code="device.change", depends_on=(), input=body
        )
        for i, body in enumerate(inputs)
    ]


def _submit(db, registry, binding, inputs, secrets=None, command="c1"):
    return submit_provision_operation(
        db,
        capability_binding_id=binding.id,
        command_id=command,
        steps=_steps(*inputs),
        registry=registry,
        contracts=CONTRACTS,
        secrets=secrets,
    )


def _dump(db: Session) -> str:
    """Every value of every table."""
    out = []
    for model in MODELS:
        rows = db.execute(text(f"SELECT * FROM {model.__tablename__}")).all()  # noqa: S608
        out.extend(repr(tuple(row)) for row in rows)
    return "".join(out)


_CLOCK = itertools.count(1)


def _drive(db, registry, operation, rounds: int = 3, resolve=None) -> None:
    for _ in range(rounds):
        moment = datetime.now(UTC) + next(_CLOCK) * timedelta(hours=1)
        prepared = prepare_provision(db, operation, registry=registry, now=moment)
        if prepared is None:
            return
        result = invoke_provision(
            prepared,
            registry=registry,
            resolve_secrets=resolve,
        )
        settle_provision(db, prepared=prepared, result=result, now=moment)


@pytest.mark.parametrize(
    ("body", "name"), [(ROUTEROS, "wg"), (GENIEACS, "wifi")], ids=["routeros", "acs"]
)
def test_a_supplied_secret_reaches_the_connector_and_no_table_or_log(
    db, body: dict, name: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    value = "generated-" + uuid.uuid4().hex
    handler = _Seen()
    registry, _, binding = _enabled(db, handler)
    operation, _ = _submit(db, registry, binding, [body], {name: value})
    stored = db.execute(select(ProvisionStepSecret)).scalars().one()
    assert stored.sealed_value.startswith("sealed:v1:ak-test:")
    assert (value in _dump(db)) is False
    _drive(db, registry, operation, rounds=1)  # plan
    assert (handler.secrets["plan"] == {name: value}) is True
    _drive(db, registry, operation, rounds=1)
    assert (handler.secrets["apply"] == {name: value}) is True
    assert operation.state == "succeeded"
    assert db.execute(select(ProvisionStepSecret)).scalars().all() == []  # erased
    assert (value in _dump(db)) is False
    assert (value in caplog.text) is False


@pytest.mark.parametrize(
    "body",
    [
        {"values": {"preshared-key": "CLEAR"}},
        {"values": {"preshared-key": {"secret": "CLEAR"}}},
        {"values": {"passphrase": "CLEAR"}},
        {"values": {"wps-pre-shared-key": 12345678}},
        {"set": {GENIEACS["set_by_ref"][0]["path"]: {"value": "CLEAR", "type": "x"}}},
        {"set": {"X.WLANConfiguration.1.KeyPassphrase": {"value": "CLEAR"}}},
        {"expect": {"X.PreSharedKey.1.PreSharedKey": "CLEAR"}},
        {"set_by_ref": [{"path": "p", "secret_ref": "CLEAR", "type": "x"}]},
    ],
)
def test_a_clear_value_is_refused_before_any_row(db, body: dict) -> None:
    registry, _, binding = _enabled(db, _Seen())
    with pytest.raises(SecretValueError) as caught:
        _submit(db, registry, binding, [body])
    assert "CLEAR" not in str(caught.value) and "12345678" not in str(caught.value)
    assert db.execute(select(ProvisionOperation)).scalars().all() == []


def test_supplied_values_are_checked_before_any_row(db) -> None:
    value = "generated-" + uuid.uuid4().hex
    registry, _, binding = _enabled(db, _Seen())
    for inputs, secrets in (
        ([{"note": value, "a": {"secret": "wg"}}], {"wg": value}),  # also in clear
        ([{"a": 1}], {"wg": value}),  # named by no step
    ):
        with pytest.raises(SecretValueError) as caught:
            _submit(db, registry, binding, inputs, secrets)
        assert (value in str(caught.value)) is False
    sc.clear_app_keys()  # no key: refused, nothing stored
    with pytest.raises(sc.SealedValueError):
        _submit(db, registry, binding, [ROUTEROS], {"wg": value})
    db.rollback()
    assert (value in _dump(db)) is False


def test_each_step_gets_only_its_own(db) -> None:
    handler = _Seen()
    registry, _, binding = _enabled(db, handler)
    operation, _ = _submit(
        db, registry, binding, [ROUTEROS, GENIEACS], {"wg": "one-1", "wifi": "two-2"}
    )
    _drive(db, registry, operation, rounds=2)
    assert handler.secrets["apply"] == {"wg": "one-1"}
    with pytest.raises(ProvisionConflict):
        _submit(db, registry, binding, [ROUTEROS], {"wg": "one-1"})
    with pytest.raises(SecretValueError):  # a replay must supply its secrets
        _submit(db, registry, binding, [ROUTEROS, GENIEACS])


def _list(db, registry, installation, **refs: str) -> None:
    """The operator stores, then lists, the connection's own secrets."""
    list_stored(db, installation, *refs.values())
    put_config_revision(
        db, installation, registry=registry, config={}, secret_refs=refs
    )
    enable(db, installation, registry=registry, secrets=dict.fromkeys(refs, "x-ok"))
    for binding in db.execute(select(CapabilityBinding)).scalars().all():
        set_binding_enabled(db, installation, binding, registry=registry, enabled=True)


@pytest.mark.parametrize(
    ("body", "name"), [(ROUTEROS, "wg"), (GENIEACS, "wifi")], ids=["routeros", "acs"]
)
def test_a_step_names_a_secret_the_connection_lists(db, body: dict, name: str) -> None:
    value = "generated-" + uuid.uuid4().hex
    handler = _Seen()
    registry, installation, binding = _enabled(db, handler)
    with pytest.raises(SecretValueError):
        _submit(db, registry, binding, [body])  # not listed yet
    _list(db, registry, installation, **{name: "stored-one"})
    operation, _ = _submit(db, registry, binding, [body])
    assert db.execute(select(ProvisionStepSecret)).scalars().all() == []
    _drive(db, registry, operation, rounds=2, resolve=lambda r: dict.fromkeys(r, value))
    assert (handler.secrets["apply"] == {name: value}) is True
    assert (value in _dump(db)) is False


@pytest.mark.parametrize(
    "where",
    ["file:///etc/dotmac/app-keys/a/worker/worker.keys", "env://X", "bao://other"],
)
def test_a_caller_never_says_where_a_secret_is_read_from(db, where: str) -> None:
    registry, _, binding = _enabled(db, _Seen())
    for body in ({"secret_ref": where}, {"secret": where}):
        with pytest.raises(SecretValueError):
            _submit(db, registry, binding, [{"values": {"psk": body}}])
    with pytest.raises(TypeError):
        submit_provision_operation(
            db,
            capability_binding_id=binding.id,
            command_id="c9",
            steps=_steps(ROUTEROS),
            registry=registry,
            contracts=CONTRACTS,
            secret_refs={"wg": where},
        )
    assert db.execute(select(ProvisionOperation)).scalars().all() == []


def test_a_name_no_longer_listed_sends_nothing(db) -> None:
    handler = _Seen()
    registry, installation, binding = _enabled(db, handler)
    _list(db, registry, installation, wg="stored-one")
    operation, _ = _submit(db, registry, binding, [ROUTEROS])
    _list(db, registry, installation, other="stored-two")
    _drive(
        db, registry, operation, rounds=1, resolve=lambda r: dict.fromkeys(r, "v-123")
    )
    assert handler.secrets == {}
    assert operation.error_code == "secret_missing"


def test_a_short_value_is_refused(db) -> None:
    registry, _, binding = _enabled(db, _Seen())
    with pytest.raises(SecretValueError, match="4 characters"):
        _submit(db, registry, binding, [ROUTEROS], {"wg": "abc"})
    assert db.execute(select(ProvisionOperation)).scalars().all() == []


def test_a_connector_that_hands_a_secret_back_stores_none_of_it(db) -> None:
    value = "generated-" + uuid.uuid4().hex
    handler = _Seen(echo="wg")
    registry, _, binding = _enabled(db, handler)
    operation, _ = _submit(db, registry, binding, [ROUTEROS], {"wg": value})
    _drive(db, registry, operation, rounds=2)
    step = db.execute(select(ProvisionStepAttempt)).scalars().one()
    assert (step.state, step.error_code) == ("ambiguous", "secret_in_result")
    assert (value in _dump(db)) is False


def test_a_sealed_value_copied_from_another_operation_sends_nothing(db) -> None:
    handler = _Seen()
    registry, _, binding = _enabled(db, handler)
    first, _ = _submit(db, registry, binding, [ROUTEROS], {"wg": "one-1"})
    other, _ = _submit(db, registry, binding, [ROUTEROS], {"wg": "two-2"}, "c2")
    rows = {
        r.operation_id: r for r in db.execute(select(ProvisionStepSecret)).scalars()
    }
    rows[other.id].sealed_value = rows[first.id].sealed_value
    db.flush()
    _drive(db, registry, other, rounds=3)
    assert "apply" not in handler.secrets
    assert other.state in ("failed", "reconciliation_required")


def test_the_binding_names_the_destination() -> None:
    target = {"cidr": "192.0.2.0/24", "protocol": "tcp", "last_port": 9}
    one = destination_of([{**target, "first_port": 1}])
    two = destination_of([{**target, "first_port": 2}])
    assert one != two != destination_of(None)


def test_the_key_command_moves_sealed_rows(db) -> None:
    old = _key("ak-test")
    sc.clear_app_keys()
    sc.install_app_keys([old])
    handler = _Seen()
    registry, _, binding = _enabled(db, handler)
    operation, _ = _submit(
        db,
        registry,
        binding,
        [ROUTEROS],
        {"wg": "one-1"},
    )
    new = _key("ak-next")
    retired = sc.AppKey(
        key_id=old.key_id,
        active=False,
        settings_key=old.settings_key,
        outside_public=old.outside_public,
        outside_private=old.outside_private,
    )
    sc.clear_app_keys()
    sc.install_app_keys([new, retired])
    assert _Store().rewrite(db.connection(), "ak-next") == 1
    db.expire_all()
    sc.clear_app_keys()
    sc.install_app_keys([new])  # the old key is retired
    _drive(
        db,
        registry,
        operation,
        rounds=2,
        resolve=lambda refs: dict.fromkeys(refs, "w-2"),
    )
    assert handler.secrets["apply"] == {"wg": "one-1"}


def test_the_key_command_passes_over_a_database_without_the_table() -> None:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_intg": None}},
    )
    record_app_key(engine)
    with engine.begin() as connection:
        assert _Store().rewrite(connection, "ak-test") == 0


_AWKWARD = 'pa ss"/w?rd+\u00e9&' + "0123"


def _written(form: str, value: str) -> str:
    raw = value.encode()
    return {
        "json": json.dumps(value),
        "json-ascii-twice": json.dumps(json.dumps({"k": value})),
        "url": quote(value, safe=""),
        "url-lower": quote(value).lower().replace("pa%20", "pa%20"),
        "form": quote_plus(value),
        "base64": base64.b64encode(raw).decode(),
        "base64-unpadded": base64.urlsafe_b64encode(raw).decode().rstrip("="),
        "basic-auth": "Basic " + base64.b64encode(b"admin:" + raw).decode(),
        "hex": raw.hex(),
    }[form]


@pytest.mark.parametrize(
    "form",
    ["json", "json-ascii-twice", "url", "form", "base64", "base64-unpadded",
     "basic-auth", "hex"],
)  # fmt: skip
def test_a_secret_written_another_way_is_still_found(db, form: str) -> None:
    handler = _Seen(echo="wg", answer=lambda v: {"said": _written(form, v)})
    registry, _, binding = _enabled(db, handler)
    operation, _ = _submit(db, registry, binding, [ROUTEROS], {"wg": _AWKWARD})
    _drive(db, registry, operation, rounds=2)
    step = db.execute(select(ProvisionStepAttempt)).scalars().one()
    assert (step.error_code, step.evidence_json) == ("secret_in_result", None)


def test_only_declared_answer_fields_are_stored(db) -> None:
    old = "generated-" + uuid.uuid4().hex  # the device's old value: unknown here
    handler = _Seen(answer=lambda _: {"said": "done", "device_dump": old})
    registry, _, binding = _enabled(db, handler)
    operation, _ = _submit(db, registry, binding, [ROUTEROS], {"wg": "one-1"})
    _drive(db, registry, operation, rounds=2)
    step = db.execute(select(ProvisionStepAttempt)).scalars().one()
    assert (step.state, step.evidence_json) == ("succeeded", {"said": "done"})
    assert (old in _dump(db)) is False and "device_dump" not in _dump(db)


@pytest.mark.parametrize("name", ["preshared-key", "psk", "snmp_community"])
def test_a_secret_field_inside_a_declared_one_drops_the_answer(db, name: str) -> None:
    old = "generated-" + uuid.uuid4().hex
    handler = _Seen(answer=lambda _: {"said": "done", "before": {name: old}})
    registry, _, binding = _enabled(db, handler)
    operation, _ = _submit(db, registry, binding, [ROUTEROS], {"wg": "one-1"})
    _drive(db, registry, operation, rounds=2)
    step = db.execute(select(ProvisionStepAttempt)).scalars().one()
    assert (step.error_code, step.evidence_json) == ("secret_in_result", None)
    assert (old in _dump(db)) is False


@pytest.mark.parametrize("field", ["psk", "wpa-psk", "pin", "community", "password"])
def test_a_connector_declaring_a_secret_answer_field_is_not_registered(field) -> None:
    with pytest.raises(InvalidManifestError, match=field):
        fake_registry(
            plugins=[
                _Plugin(handler=_Seen(), answer_fields={FAKE_CAPABILITY: (field,)})
            ]
        )


@pytest.mark.parametrize("name", ["psk", "wpa-psk", "pin", "community", "pwd"])
def test_an_unmarked_secret_by_another_name_is_refused(db, name: str) -> None:
    registry, _, binding = _enabled(db, _Seen())
    with pytest.raises(SecretValueError):
        _submit(db, registry, binding, [{"values": {name: "clear-value"}}])
    assert _submit(db, registry, binding, [{"ping": "yes", "mapping": "a"}])[1]


def test_a_supplied_value_in_an_endpoint_code_is_refused(db) -> None:
    registry, _, binding = _enabled(db, _Seen())
    step = ProvisionStep(
        step_key="s0", endpoint_code="change.abcd1234", depends_on=(), input=ROUTEROS
    )
    with pytest.raises(SecretValueError):
        submit_provision_operation(
            db,
            capability_binding_id=binding.id,
            command_id="c1",
            steps=[step],
            registry=registry,
            contracts=CONTRACTS,
            secrets={"wg": "abcd1234"},
        )


def test_a_connector_that_exits_leaves_only_the_type(
    db, caplog: pytest.LogCaptureFixture
) -> None:
    value = "generated-" + uuid.uuid4().hex

    def leave(seen: str) -> dict:
        raise SystemExit(seen)

    registry, _, binding = _enabled(db, _Seen(echo="wg", answer=leave))
    operation, _ = _submit(db, registry, binding, [ROUTEROS], {"wg": value})
    _drive(db, registry, operation, rounds=2)
    step = db.execute(select(ProvisionStepAttempt)).scalars().one()
    assert (step.state, step.error_code) == ("ambiguous", "connector_raised")
    assert (value in _dump(db)) is False and (value in caplog.text) is False


def test_the_sealed_store_is_where_a_listed_name_is_read_from(
    db, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    value = "generated-" + uuid.uuid4().hex
    handler = _Seen()
    registry, installation, binding = _enabled(db, handler)
    put_connector_secret(db, installation, "stored-one", value)
    _list(db, registry, installation, wg="stored-one")
    operation, _ = _submit(db, registry, binding, [ROUTEROS])
    _drive(
        db,
        registry,
        operation,
        rounds=2,
    )
    assert (handler.secrets["apply"] == {"wg": value}) is True
    assert (value in _dump(db)) is False and (value in caplog.text) is False


def test_an_old_row_naming_a_place_is_named_and_never_used(db) -> None:
    registry, installation, binding = _enabled(db, _Seen())
    _list(db, registry, installation, wg="stored-one")
    revision = db.get(ConnectorConfigRevision, installation.current_config_revision_id)
    operation, _ = _submit(db, registry, binding, [ROUTEROS])
    revision.secret_refs = {"wg": "file:///etc/dotmac/worker.keys"}  # before this
    db.flush()
    _drive(db, registry, operation, rounds=1)
    assert operation.error_code == "secret_reference_refused"
    with pytest.raises(LifecycleError, match="'wg'") as caught:
        enable(db, installation, registry=registry)
    assert "worker.keys" not in str(caught.value)


@pytest.mark.parametrize("known", ["step", "connection"])
def test_a_cancel_reason_holding_a_secret_is_withheld(db, known: str) -> None:
    value = "generated-" + uuid.uuid4().hex
    registry, installation, binding = _enabled(db, _Seen())
    secrets = None
    if known == "step":
        secrets = {"wg": value}
    else:
        put_connector_secret(db, installation, "stored-one", value)
        _list(db, registry, installation, wg="stored-one")
    operation, _ = _submit(db, registry, binding, [ROUTEROS], secrets)
    request_provision_cancel(db, operation, reason=f"wrong key {value} sent")
    _drive(db, registry, operation, rounds=1)
    assert operation.cancel_reason == "withheld: it held a secret"
    assert (value in _dump(db)) is False


def test_a_cancel_reason_assigning_a_secret_is_never_stored(db) -> None:
    registry, _, binding = _enabled(db, _Seen())
    operation, _ = _submit(db, registry, binding, [{"a": 1}])
    request_provision_cancel(db, operation, reason="psk: abcd1234 was wrong")
    assert operation.cancel_reason == "withheld: it held a secret"


def test_a_name_with_nothing_stored_is_not_listed(db) -> None:
    registry, installation, _ = _enabled(db, _Seen())
    for name in ("hunter2", "never-stored"):
        with pytest.raises(SecretValueError, match="nothing|no value") as caught:
            put_config_revision(
                db, installation, registry=registry, config={}, secret_refs={"wg": name}
            )
        assert name not in str(caught.value)
