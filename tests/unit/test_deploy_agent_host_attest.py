"""AB10-A: the generic host attester and presentation (sweep s2.3, A10-A).

Refusal matrix. Two classes, stated honestly:

* every refusal below is PRE-LEASE: `assert_nothing_spent` -- zero lease, transfer,
  mint, record, run and nothing installed in `deploy_dir`.
* OpenBao refusals (login/sign): review H1 moved the transit signature before the
  lease too, so they are the same full gate. Only the local K-pres presentation is late.

Throwaway keys, documentation values only.
"""
# ruff: noqa: E501

from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from dotmac_deploy_agent import host_attest
from dotmac_deploy_agent.attester_config import AttesterConfig
from dotmac_deploy_agent.canon import canonical_json
from dotmac_deploy_agent.refusal import Refusal
from dotmac_deploy_agent.wire import encode_b64url

from tests.unit.deploy_agent_support import (
    AUTH_EXPIRES,
    FakeRunner,
    Rig,
    assert_nothing_spent,
    governed_argv,
    make_materials,
    make_rig,
)

DISPATCH = "00000000-0000-4000-8000-000000000001"
WHEEL = b"throwaway wheel bytes"
WHEEL_HEX = hashlib.sha256(WHEEL).hexdigest()
VERSION = "0.4.0a1"
NOW = datetime(2027, 1, 6, 12, 0, 0, tzinfo=UTC)


def raw_public(key: Ed25519PrivateKey) -> bytes:
    return key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


@dataclass
class Fixture:
    rig: Rig
    k_att: Ed25519PrivateKey
    candidate_key: Ed25519PrivateKey
    k_pres: Ed25519PrivateKey
    attester: AttesterConfig
    venv: Path
    dist_info: Path
    candidate_path: Path
    wheel_path: Path


def candidate_document(
    key: Ed25519PrivateKey, *, wheel_hex: str = WHEEL_HEX, **overrides: object
) -> dict[str, object]:
    subject: dict[str, object] = {
        "package": "dotmac-deployment-foundation",
        "version": VERSION,
        "wheel_sha256": "sha256:" + wheel_hex,
        "source_revision": "cd" * 20,
        "repository": "example/foundation",
        "run_id": "1",
        "artifact_id": "2",
    }
    subject.update(overrides.pop("subject", {}))  # type: ignore[arg-type]
    document: dict[str, object] = {
        "schema": "TrustedHostAttestation.v2",
        "purpose": "dotmac.foundation.candidate-artifact.v2",
        "issuer": "issuer-candidate",
        "key_id": "candidate-key",
        "algorithm": "ed25519",
        "public_key_fingerprint": "sha256:"
        + hashlib.sha256(raw_public(key)).hexdigest(),
        "custody_domain": "candidate_release_signer",
        "trust_root_version": "candidate-root-1",
        "issued_at": "2027-01-06T10:00:00Z",
        "expires_at": "2027-01-07T10:00:00Z",
        "audience": "candidate-audience",
        "observation_id": "candidate-observation",
        "subject": subject,
    }
    document.update(overrides)
    document["signature"] = base64.b64encode(
        key.sign(json.dumps(document, sort_keys=True, separators=(",", ":")).encode())
    ).decode()
    return document


def write_dist_info(
    venv: Path,
    *,
    hash_text: str | None = None,
    name: str = "dotmac-deployment-foundation",
    directory_install: bool = False,
    drop: tuple[str, ...] = (),
) -> Path:
    site = venv / "lib/python3.12/site-packages"
    info = site / f"dotmac_deployment_foundation-{VERSION}.dist-info"
    info.mkdir(parents=True, exist_ok=True)
    files = {
        "METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {VERSION}\n",
        "RECORD": "dotmac_deployment_foundation/__init__.py,sha256=abc,1\n",
        "direct_url.json": json.dumps(
            {"url": "file:///x", "dir_info": {}}
            if directory_install
            else {
                "url": "file:///x/foundation.whl",
                "archive_info": {"hashes": {"sha256": hash_text or WHEEL_HEX}},
            }
        ),
    }
    for filename, content in files.items():
        if filename in drop:
            continue
        (info / filename).write_text(content)
        (info / filename).chmod(0o644)
    return info


def attester_rig(
    tmp_path: Path,
    *,
    wheel: bytes = WHEEL,
    hash_text: str | None = None,
    candidate_wheel_hex: str = WHEEL_HEX,
    candidate_overrides: dict[str, object] | None = None,
    attester_overrides: dict[str, object] | None = None,
    host_admission_path: Path | None = None,
    runner: FakeRunner | None = None,
    factory: object = None,
    **dist: object,
) -> Fixture:
    keys = [Ed25519PrivateKey.generate() for _ in range(3)]
    k_att, candidate_key, k_pres = keys
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    dist_info = write_dist_info(venv, hash_text=hash_text, **dist)  # type: ignore[arg-type]
    bindings = tmp_path / "bindings"
    bindings.mkdir()
    candidate_path = bindings / "candidate-attestation.json"
    candidate_path.write_text(
        json.dumps(
            candidate_document(
                candidate_key,
                wheel_hex=candidate_wheel_hex,
                **(candidate_overrides or {}),
            )
        )
    )
    candidate_path.chmod(0o644)
    wheel_path = bindings / "foundation.whl"
    wheel_path.write_bytes(wheel)
    wheel_path.chmod(0o644)
    values: dict[str, object] = {
        "host_id": "host-1",
        "issuer": "issuer-host",
        "key_id": "attester-key",
        "trust_root_version": "11111111-1111-4111-8111-111111111111",
        "public_key_base64": base64.b64encode(raw_public(k_att)).decode(),
        "namespace": "staging",
        "transit_key": "host-att",
        "not_after": "2027-04-01T00:00:00Z",
        "candidate_attestation_path": str(candidate_path),
        "candidate_public_key_base64": base64.b64encode(
            raw_public(candidate_key)
        ).decode(),
        "retained_wheel": str(wheel_path),
        "presentation_key_id": "presentation-key-1",
        "presentation_public_key_b64url": encode_b64url(raw_public(k_pres)),
    }
    values.update(attester_overrides or {})
    attester = AttesterConfig.from_mapping(values)
    app, runtime = tmp_path / "app", tmp_path / "run"
    extra: dict[str, object] = {}
    if host_admission_path is not None:
        extra["host_admission_path"] = host_admission_path
    rig = (factory or make_rig)(  # type: ignore[operator]
        tmp_path,
        runner=runner,
        attester=attester,
        foundation_argv=governed_argv(
            target_ref="erp/staging/host-a",
            deploy_dir=app,
            runtime_root=runtime,
            executable=str(venv / "bin/dotmac-deploy"),
        ),
        **extra,
    )
    creds = Path(rig.environ["CREDENTIALS_DIRECTORY"])
    (creds / "attester-role-id").write_text("attester-role-id-value")
    (creds / "attester-secret-id").write_text("attester-secret-id-value")
    (creds / "presentation-key").write_bytes(
        encode_b64url(
            k_pres.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
        ).encode()
    )
    rig.bao.attester_key = k_att
    rig.cp.materials = make_materials(dispatch_id=DISPATCH)
    return Fixture(
        rig,
        k_att,
        candidate_key,
        k_pres,
        attester,
        venv,
        dist_info,
        candidate_path,
        wheel_path,
    )


def run(fx: Fixture) -> tuple[str, str | None]:
    result = fx.rig.launcher.run_once()
    return result.outcome, result.reason


def admission_path(rig: Rig) -> Path:
    return Path(dict(rig.config.bindings_env)["HOST_ADMISSION_MATERIALS"])


def refused_before_the_lease(fx: Fixture, code: str) -> None:
    assert run(fx) == ("refused", code)
    assert_nothing_spent(fx.rig, DISPATCH)
    assert not admission_path(fx.rig).exists()
    assert fx.rig.bao.attester_log == []  # OpenBao was never asked


def no_mint_record_run_or_document(fx: Fixture) -> None:
    """Review H1/(e): the transit signature is taken BEFORE the lease, so an OpenBao
    refusal is the full gate (zero lease, transfer, mint, record, run, install)."""
    assert_nothing_spent(fx.rig, DISPATCH)
    assert not admission_path(fx.rig).exists()
    assert fx.rig.cp.lease_log == []


# -- the happy path and what it produces --------------------------------------


def test_one_cycle_writes_the_admission_document_and_signs_exactly_once(
    tmp_path: Path,
) -> None:
    seen: dict[str, object] = {}
    holder: list[Fixture] = []

    def effect(spec: object) -> None:
        path = admission_path(holder[0].rig)
        seen["mode"] = stat.S_IMODE(path.stat().st_mode)
        seen["document"] = json.loads(path.read_text())

    fx = attester_rig(tmp_path, runner=FakeRunner(effect=effect))
    holder.append(fx)
    assert run(fx) == ("completed", None)
    assert seen["mode"] == 0o400
    document = seen["document"]
    assert isinstance(document, dict)
    # the CP bindings' closed document
    assert set(document) == {"attempt_id", "presentation", "candidate", "installed"}
    assert document["attempt_id"] == DISPATCH
    installed = document["installed"]
    assert installed["observation_id"] == DISPATCH  # the per-dispatch join
    assert installed["audience"] == "host-1"
    assert installed["custody_domain"] == "host_attester"
    assert installed["subject"]["host_identity"] == "host-1"
    assert installed["subject"]["wheel_sha256"] == "sha256:" + WHEEL_HEX
    # sign-only: login, one transit sign, revoke, and nothing else
    paths = [p for p, _ in fx.rig.bao.attester_log]
    assert paths == [
        "/v1/auth/approle-attester/login",
        "/v1/transit/sign/host-att",
        "/v1/auth/token/revoke-self",
    ]
    assert fx.rig.bao.attester_revoked
    assert len(fx.rig.bao.attester_signed) == 1
    unsigned = {k: v for k, v in installed.items() if k != "signature"}
    assert fx.rig.bao.attester_signed[0] == canonical_json(unsigned)
    # expires no later than the authorization, the root and the cap
    assert installed["expires_at"] <= AUTH_EXPIRES
    assert installed["expires_at"] <= "2027-01-06T14:00:00Z"
    # the presentation: K-pres, five minutes, over both envelope digests
    statement = document["presentation"]["statement"]
    assert statement["dispatch_id"] == DISPATCH
    assert statement["key_id"] == "presentation-key-1"
    assert statement["issued_at"] == "2027-01-06T12:00:00Z"
    assert statement["expires_at"] == "2027-01-06T12:05:00Z"
    for key, envelope in (
        ("candidate_attestation_envelope_digest", document["candidate"]),
        ("installed_attestation_envelope_digest", installed),
    ):
        assert (
            statement[key]
            == "sha256:" + hashlib.sha256(canonical_json(envelope)).hexdigest()
        )
    signature = base64.urlsafe_b64decode(document["presentation"]["signature"] + "==")
    fx.k_pres.public_key().verify(signature, canonical_json(statement))
    assert not admission_path(fx.rig).exists()  # one admission, one execution
    # no secret in the observation: names and public digests only
    observation = json.dumps(fx.rig.cp.observations[-1])
    for secret in (
        "attester-secret-id-value",
        "attester-role-id-value",
        "attester-token-1",
    ):
        assert secret not in observation
    assert fx.rig.cp.observations[-1]["details"]["host_admission"]["wheel_sha256"] == (
        "sha256:" + WHEEL_HEX
    )


def test_foundations_verifier_admits_what_the_agent_produced(tmp_path: Path) -> None:
    pytest.importorskip("dotmac_deployment_foundation")
    from dotmac_deployment_foundation.trusted_host_source import (
        AttestationEnvelopeV2,
        AttestationTrustPolicy,
        AttestationTrustRootV2,
        verify_attestation_pair,
    )

    class Verifier:
        def verify(self, *, public_key, algorithm, message, signature):  # type: ignore[no-untyped-def]
            try:
                Ed25519PrivateKey  # noqa: B018
                from cryptography.hazmat.primitives.asymmetric.ed25519 import (
                    Ed25519PublicKey,
                )

                Ed25519PublicKey.from_public_bytes(public_key).verify(
                    base64.b64decode(signature, validate=True), message
                )
            except Exception:
                return False
            return algorithm == "ed25519"

    fx = attester_rig(tmp_path)
    evidence = host_attest.prepare(
        fx.rig.config,
        dispatch_id=DISPATCH,
        environ=fx.rig.environ,
        now=NOW,
        root_uid=os.geteuid(),
    )
    assert evidence is not None
    document = json.loads(
        host_attest.attest(
            fx.rig.config,
            evidence,
            dispatch_id=DISPATCH,
            authorization_expires_at=datetime(2027, 1, 6, 20, tzinfo=UTC),
            now=NOW,
            transport=fx.rig.bao,
        )
    )
    candidate = AttestationEnvelopeV2.from_mapping(document["candidate"])
    installed = AttestationEnvelopeV2.from_mapping(document["installed"])
    att = fx.attester

    def root(
        public_b64: str, envelope: AttestationEnvelopeV2, custody: str
    ) -> AttestationTrustRootV2:
        return AttestationTrustRootV2(
            public_key_fingerprint=envelope.public_key_fingerprint,
            public_key_base64=public_b64,
            issuer=envelope.issuer,
            key_id=envelope.key_id,
            purpose=envelope.purpose,
            custody_domain=custody,
            algorithm="ed25519",
            trust_root_version=envelope.trust_root_version,
            not_before="2027-01-01T00:00:00Z",
            not_after="2027-12-31T00:00:00Z",
        )

    policy = AttestationTrustPolicy(
        candidate_roots=(
            root(
                att.candidate_public_key_base64, candidate, "candidate_release_signer"
            ),
        ),
        installed_roots=(root(att.public_key_base64, installed, "host_attester"),),
        candidate_audience=candidate.audience,
        installed_audience=att.host_id,
    )
    result = verify_attestation_pair(
        candidate=candidate,
        installed=installed,
        verifier=Verifier(),
        trust_policy=policy,
        expected_host_identity=att.host_id,
        expected_observation_id=DISPATCH,
        expected_package="dotmac-deployment-foundation",
        verification_context_digest="context-digest-placeholder",
        now=NOW,
    )
    assert result is not None
    # a different dispatch id is refused: the attestation is per dispatch
    with pytest.raises(Exception):  # noqa: B017 - Foundation's PreconditionFailed
        verify_attestation_pair(
            candidate=candidate,
            installed=installed,
            verifier=Verifier(),
            trust_policy=policy,
            expected_host_identity=att.host_id,
            expected_observation_id="00000000-0000-4000-8000-000000000002",
            expected_package="dotmac-deployment-foundation",
            verification_context_digest="context-digest-placeholder",
            now=NOW,
        )


def test_control_parses_the_presentation_where_it_is_installed(tmp_path: Path) -> None:
    pytest.importorskip("dotmac_deployment_control.host_admission")
    from dotmac_deployment_control.host_admission import HostAdmissionPresentationV1

    fx = attester_rig(tmp_path)
    evidence = host_attest.prepare(
        fx.rig.config,
        dispatch_id=DISPATCH,
        environ=fx.rig.environ,
        now=NOW,
        root_uid=os.geteuid(),
    )
    assert evidence is not None
    document = json.loads(
        host_attest.attest(
            fx.rig.config,
            evidence,
            dispatch_id=DISPATCH,
            authorization_expires_at=datetime(2027, 1, 6, 20, tzinfo=UTC),
            now=NOW,
            transport=fx.rig.bao,
        )
    )
    HostAdmissionPresentationV1.parse(document["presentation"])


def test_no_attester_table_means_nothing_is_written_or_asked(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    rig.cp.materials = make_materials()
    assert rig.launcher.run_once().outcome == "completed"
    assert rig.bao.attester_log == []
    assert not admission_path(rig).exists()


# -- pre-lease refusals: zero lease, mint, record, run, install ----------------


def test_a_dispatch_id_that_is_not_a_uuid_is_refused(tmp_path: Path) -> None:
    fx = attester_rig(tmp_path)
    fx.rig.cp.materials = make_materials(dispatch_id="dispatch-1")
    assert run(fx) == ("refused", "host_attestation_refused")
    assert_nothing_spent(fx.rig)


def rewrite_candidate(fx: Fixture, mutate) -> None:  # type: ignore[no-untyped-def]
    document = json.loads(fx.candidate_path.read_text())
    mutate(document)
    fx.candidate_path.write_text(json.dumps(document))


@pytest.mark.parametrize(
    ("name", "mutate"),
    [
        ("extra_field", lambda d: d.update(extra="x")),
        ("missing_field", lambda d: d.pop("audience")),
        ("wrong_schema", lambda d: d.update(schema="TrustedHostAttestation.v1")),
        (
            "installed_purpose",
            lambda d: d.update(purpose="dotmac.foundation.installed-host.v2"),
        ),
        ("wrong_custody", lambda d: d.update(custody_domain="host_attester")),
        ("other_package", lambda d: d["subject"].update(package="other-package")),
        ("subject_extra", lambda d: d["subject"].update(extra="x")),
        ("short_revision", lambda d: d["subject"].update(source_revision="abc")),
        (
            "fingerprint_not_the_pinned_key",
            lambda d: d.update(public_key_fingerprint="sha256:" + "7" * 64),
        ),
        (
            "signature_tampered",
            lambda d: d.update(signature=base64.b64encode(b"x" * 64).decode()),
        ),
        ("signature_not_base64", lambda d: d.update(signature="%%%")),
        ("changed_after_signing", lambda d: d.update(audience="another-audience")),
        ("expired", lambda d: d.update(expires_at="2027-01-06T11:00:00Z")),
        ("not_yet_valid", lambda d: d.update(issued_at="2027-01-06T13:00:00Z")),
    ],
)
def test_a_candidate_attestation_that_is_not_the_pinned_roots_is_refused(
    tmp_path: Path, name: str, mutate
) -> None:  # type: ignore[no-untyped-def]
    fx = attester_rig(tmp_path / name)
    rewrite_candidate(fx, mutate)
    refused_before_the_lease(fx, "host_attestation_refused")


def test_a_candidate_signed_by_another_key_is_refused(tmp_path: Path) -> None:
    fx = attester_rig(tmp_path)
    fx.candidate_path.write_text(
        json.dumps(candidate_document(Ed25519PrivateKey.generate()))
    )
    refused_before_the_lease(fx, "host_attestation_refused")


def test_a_candidate_that_is_not_json_or_absent_is_refused(tmp_path: Path) -> None:
    fx = attester_rig(tmp_path / "a")
    fx.candidate_path.write_text("{")
    refused_before_the_lease(fx, "host_attestation_refused")
    fx = attester_rig(tmp_path / "b")
    fx.candidate_path.unlink()
    refused_before_the_lease(fx, "host_attestation_refused")


@pytest.mark.parametrize(
    "target", ["candidate", "wheel", "direct_url", "metadata", "record"]
)
def test_an_unsafe_attestation_input_is_refused(tmp_path: Path, target: str) -> None:
    fx = attester_rig(tmp_path)
    path = {
        "candidate": fx.candidate_path,
        "wheel": fx.wheel_path,
        "direct_url": fx.dist_info / "direct_url.json",
        "metadata": fx.dist_info / "METADATA",
        "record": fx.dist_info / "RECORD",
    }[target]
    path.chmod(0o666)  # group/other-writable: anyone could have substituted it
    refused_before_the_lease(fx, "host_attestation_refused")


def test_a_symlinked_candidate_or_wheel_is_refused(tmp_path: Path) -> None:
    fx = attester_rig(tmp_path / "a")
    real = tmp_path / "a" / "real.json"
    real.write_bytes(fx.candidate_path.read_bytes())
    fx.candidate_path.unlink()
    fx.candidate_path.symlink_to(real)
    refused_before_the_lease(fx, "host_attestation_refused")
    fx = attester_rig(tmp_path / "b")
    real = tmp_path / "b" / "real.whl"
    real.write_bytes(WHEEL)
    fx.wheel_path.unlink()
    fx.wheel_path.symlink_to(real)
    refused_before_the_lease(fx, "host_attestation_refused")


def test_a_foreign_owner_is_refused(tmp_path: Path) -> None:
    fx = attester_rig(tmp_path)
    with pytest.raises(Refusal) as caught:
        host_attest._safe_bytes(
            fx.candidate_path, limit=1024 * 1024, root_uid=os.geteuid() + 4242
        )
    assert caught.value.code == "host_attestation_refused"


def test_a_wheel_other_than_the_one_installed_is_refused(tmp_path: Path) -> None:
    refused_before_the_lease(
        attester_rig(tmp_path, wheel=b"a different wheel"), "host_attestation_refused"
    )


def test_an_installed_hash_other_than_the_retained_wheel_is_refused(
    tmp_path: Path,
) -> None:
    refused_before_the_lease(
        attester_rig(tmp_path, hash_text="9" * 64), "host_attestation_refused"
    )


def test_a_candidate_for_another_wheel_is_refused(tmp_path: Path) -> None:
    refused_before_the_lease(
        attester_rig(tmp_path, candidate_wheel_hex="8" * 64), "host_attestation_refused"
    )


def test_a_candidate_version_that_is_not_the_installed_one_is_refused(
    tmp_path: Path,
) -> None:
    fx = attester_rig(tmp_path, candidate_overrides={"subject": {"version": "9.9.9"}})
    refused_before_the_lease(fx, "host_attestation_refused")


@pytest.mark.parametrize(
    "options",
    [
        {"directory_install": True},
        {"drop": ("direct_url.json",)},
        {"drop": ("RECORD",)},
        {"drop": ("METADATA",)},
        {"name": "other-distribution"},
        {"hash_text": "not-a-digest"},
    ],
)
def test_an_installation_with_no_artifact_provenance_is_refused(
    tmp_path: Path, options: dict[str, object]
) -> None:
    refused_before_the_lease(
        attester_rig(tmp_path, **options), "host_attestation_refused"
    )


def test_two_installed_foundation_distributions_are_refused(tmp_path: Path) -> None:
    fx = attester_rig(tmp_path)
    twin = fx.dist_info.with_name("dotmac_deployment_foundation-0.3.0.dist-info")
    twin.mkdir()
    refused_before_the_lease(fx, "host_attestation_refused")


def test_no_installed_foundation_is_refused(tmp_path: Path) -> None:
    fx = attester_rig(tmp_path)
    for child in fx.dist_info.iterdir():
        child.unlink()
    fx.dist_info.rmdir()
    refused_before_the_lease(fx, "host_attestation_refused")


@pytest.mark.parametrize(
    "name", ["attester-role-id", "attester-secret-id", "presentation-key"]
)
def test_a_missing_credential_is_refused(tmp_path: Path, name: str) -> None:
    fx = attester_rig(tmp_path)
    (Path(fx.rig.environ["CREDENTIALS_DIRECTORY"]) / name).unlink()
    refused_before_the_lease(fx, "attester_unavailable")


def test_a_presentation_key_that_is_not_the_pinned_one_is_refused(
    tmp_path: Path,
) -> None:
    fx = attester_rig(tmp_path)
    other = Ed25519PrivateKey.generate()
    (Path(fx.rig.environ["CREDENTIALS_DIRECTORY"]) / "presentation-key").write_bytes(
        encode_b64url(
            other.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
        ).encode()
    )
    refused_before_the_lease(fx, "attester_config_invalid")


@pytest.mark.parametrize(
    "where", ["outside", "release_inbox", "image_inbox", "other_dir"]
)
def test_the_admission_document_may_only_go_in_the_agents_own_run_directory(
    tmp_path: Path, where: str
) -> None:
    run_dir = tmp_path / "run" / "erp"
    target = {
        "outside": tmp_path / "bindings" / "host-admission.json",
        "release_inbox": run_dir / "release" / "x.json",
        "image_inbox": run_dir / "images" / "x.json",
        "other_dir": run_dir / "elsewhere" / "x.json",
    }[where]
    fx = attester_rig(tmp_path, host_admission_path=target)
    assert run(fx) == ("refused", "attester_config_invalid")
    assert_nothing_spent(fx.rig, DISPATCH)
    assert not target.exists()


def test_the_admission_document_may_not_be_the_authorization_file(
    tmp_path: Path,
) -> None:
    target = tmp_path / "run" / "erp" / "deploy" / "authorization.json"
    fx = attester_rig(tmp_path, host_admission_path=target)
    assert run(fx) == ("refused", "attester_config_invalid")
    assert_nothing_spent(fx.rig, DISPATCH)


@pytest.mark.parametrize(
    "change",
    [
        {"public_key_base64": "AAAA"},
        {"candidate_public_key_base64": "x"},
        {"not_after": "tomorrow"},
        {"transit_key": "../escape"},
        {"max_validity_seconds": 99999},
        {"presentation_lifetime_seconds": 301},
        {"unknown_key": "x"},
        {"host_id": ""},
    ],
)
def test_a_malformed_attester_table_is_refused_at_config(
    tmp_path: Path, change: dict[str, object]
) -> None:
    with pytest.raises(Refusal) as caught:
        attester_rig(tmp_path, attester_overrides=change)
    assert caught.value.code == "attester_config_invalid"


def test_the_two_roots_may_not_share_a_key(tmp_path: Path) -> None:
    fx = attester_rig(tmp_path)
    with pytest.raises(Refusal) as caught:
        AttesterConfig.from_mapping(
            {
                **{
                    k: getattr(fx.attester, k)
                    for k in (
                        "host_id",
                        "issuer",
                        "key_id",
                        "trust_root_version",
                        "namespace",
                        "transit_key",
                        "not_after",
                        "presentation_key_id",
                        "presentation_public_key_b64url",
                    )
                },
                "public_key_base64": fx.attester.public_key_base64,
                "candidate_public_key_base64": fx.attester.public_key_base64,
                "candidate_attestation_path": str(fx.candidate_path),
                "retained_wheel": str(fx.wheel_path),
            }
        )
    assert caught.value.code == "attester_config_invalid"


# -- OpenBao refusals: now ALSO before the lease (review H1a) ------------------


def sign_time(fx: Fixture, code: str) -> None:
    assert run(fx) == ("refused", code)
    no_mint_record_run_or_document(fx)


def test_openbao_login_denied_is_refused(tmp_path: Path) -> None:
    fx = attester_rig(tmp_path)
    fx.rig.bao.attester_deny_login = True
    sign_time(fx, "attester_unavailable")
    assert fx.rig.bao.attester_signed == []


def test_openbao_unreachable_is_refused(tmp_path: Path) -> None:
    fx = attester_rig(tmp_path)
    fx.rig.launcher.bao_transport = None
    sign_time(fx, "attester_unavailable")


def test_a_signature_by_another_key_is_never_used(tmp_path: Path) -> None:
    fx = attester_rig(tmp_path)
    fx.rig.bao.attester_wrong_signature = True
    sign_time(fx, "attester_signature_invalid")
    assert fx.rig.bao.attester_revoked  # the token is revoked even on a refusal


def test_a_transit_key_that_is_not_the_pinned_public_key_is_never_used(
    tmp_path: Path,
) -> None:
    fx = attester_rig(tmp_path)
    fx.rig.bao.attester_key = Ed25519PrivateKey.generate()  # rotated/substituted
    sign_time(fx, "attester_signature_invalid")


def test_a_root_that_expires_inside_the_run_is_refused(tmp_path: Path) -> None:
    fx = attester_rig(
        tmp_path, attester_overrides={"not_after": "2027-01-06T12:00:30Z"}
    )
    sign_time(fx, "host_attestation_refused")
    assert fx.rig.bao.attester_log == []  # nothing was asked of OpenBao


def test_the_run_job_path_attests_and_refuses_the_same_way(tmp_path: Path) -> None:
    from tests.unit.test_deploy_agent_jobs import (
        job_rig,
        mint_bodies,
        run_job_materials,
    )

    fx = attester_rig(tmp_path, factory=job_rig)
    job_id = "00000000-0000-4000-8000-000000000009"
    fx.rig.cp.materials = run_job_materials(dispatch_id=job_id)
    assert fx.rig.launcher.run_once().outcome == "completed"
    assert [p for p, _ in fx.rig.bao.attester_log].count(
        "/v1/transit/sign/host-att"
    ) == 1
    # and without the credential the job is refused before the lease and any mint
    fx2 = attester_rig(tmp_path / "second", factory=job_rig)
    (Path(fx2.rig.environ["CREDENTIALS_DIRECTORY"]) / "attester-secret-id").unlink()
    fx2.rig.cp.materials = run_job_materials(dispatch_id=job_id)
    result = fx2.rig.launcher.run_once()
    assert (result.outcome, result.reason) == ("refused", "attester_unavailable")
    assert fx2.rig.runner.specs == [] and mint_bodies(fx2.rig) == []
    assert not any(e == "lease/acquire" for e, _ in fx2.rig.cp.lease_log)
    assert not fx2.rig.launcher.executed.seen(job_id)


@pytest.mark.parametrize(
    "overrides",
    [
        {
            "not_after": "2027-01-06T12:03:20Z"
        },  # reviewer probe: the K-att root 200 s out
        {"max_validity_seconds": 90},  # reviewer probe: a valid but short validity
    ],
)
def test_an_attestation_that_cannot_outlive_the_lease_is_refused_before_it(
    tmp_path: Path, overrides: dict[str, object]
) -> None:
    """R2-M1: the signed attestation must have `lease_max - 120 s` of validity (780 s
    for a 900 s lease), checked BEFORE the lease and before any OpenBao call."""
    fx = attester_rig(tmp_path, attester_overrides=overrides)
    for _ in range(3):  # on every poll: no sign, no lease, nothing installed
        assert run(fx) == ("refused", "host_attestation_refused")
        assert_nothing_spent(fx.rig, DISPATCH)
        assert fx.rig.cp.lease_log == []
        assert fx.rig.bao.attester_log == []  # not even a login
        assert not admission_path(fx.rig).exists()


def test_the_floor_uses_the_plans_split_lease_max(tmp_path: Path) -> None:
    """lease_max 3120 needs 3000 s + 5 s slack: 3004 s is refused, 3005 s accepted."""
    for validity, expected in ((3004, "host_attestation_refused"), (3005, None)):
        fx = attester_rig(
            tmp_path / str(validity),
            attester_overrides={"max_validity_seconds": validity},
        )
        fx.rig.cp.materials = make_materials(
            dispatch_id=DISPATCH, lease_ttl_seconds=900, lease_max_seconds=3120
        )
        result = fx.rig.launcher.run_once()
        assert result.reason == expected, validity
        if expected:
            assert fx.rig.cp.lease_log == []


def slowed(fx: Fixture, *, ab8p: int, transfer: int) -> None:
    """Drive the agent's clocks from the rig: the lease clock, AB8-P (`execution-plan`)
    taking `ab8p` seconds and the transfer `transfer` seconds."""
    from dotmac_deploy_agent.lease import LeaseClient

    rig = fx.rig
    rig.launcher.lease = LeaseClient(
        rig.launcher.client, monotonic=lambda: rig.epoch[0], background=False
    )
    foundation = rig.foundation
    assert foundation is not None
    run_foundation = foundation.run

    def plan(argv, *, env, timeout):  # type: ignore[no-untyped-def]
        if "execution-plan" in argv:
            rig.epoch[0] += ab8p
        return run_foundation(argv, env=env, timeout=timeout)

    foundation.run = plan  # type: ignore[method-assign]
    original = rig.transfer.transfer_all

    def slow(images, *, ttl_seconds):  # type: ignore[no-untyped-def]
        rig.epoch[0] += transfer
        return original(images, ttl_seconds=ttl_seconds)

    rig.transfer.transfer_all = slow  # type: ignore[method-assign]


@pytest.mark.parametrize(
    ("ab8p", "transfer", "validity", "lease_max", "outcome"),
    [
        (0, 700, 785, None, ("completed", None)),  # control: nothing spent in between
        (30, 700, 785, None, ("refused", "host_attestation_refused")),  # reviewer probe
        (2, 719, 785, None, ("refused", "host_attestation_refused")),
        (200, 2800, 3005, 3120, ("refused", "host_attestation_refused")),  # probe 2
        (0, 2800, 3005, 3120, ("completed", None)),  # control at the split lease
    ],
)
def test_time_spent_after_the_signature_cannot_make_the_lapse_post_lease(
    tmp_path: Path,
    ab8p: int,
    transfer: int,
    validity: int,
    lease_max: int | None,
    outcome: tuple[str, str | None],
) -> None:
    """R3-M1: the floor is re-asserted immediately before `lease.acquire`, so AB8-P
    (and the legacy checks) spending time can only refuse BEFORE the lease: zero lease
    calls, zero transfers, nothing installed."""
    fx = attester_rig(tmp_path, attester_overrides={"max_validity_seconds": validity})
    fx.rig.cp.materials = make_materials(
        dispatch_id=DISPATCH,
        lease_ttl_seconds=900,
        **({"lease_max_seconds": lease_max} if lease_max else {}),
    )
    slowed(fx, ab8p=ab8p, transfer=transfer)
    assert run(fx) == outcome
    if outcome[0] == "refused":
        assert fx.rig.cp.lease_log == []
        assert_nothing_spent(fx.rig, DISPATCH)
        assert not admission_path(fx.rig).exists()


def test_when_the_floor_binds_the_lapse_is_unreachable_after_the_lease(
    tmp_path: Path,
) -> None:
    """With validity exactly at the floor (785 s of a 900 s lease), the longest
    transfer `run_budget` allows (720 s) still completes, and one second more is
    `lease_exhausted` (an inherent post-lease class): never an attestation lapse."""
    for transfer, expected in (
        (720, ("completed", None)),
        (721, ("refused", "lease_exhausted")),
    ):
        fx = attester_rig(
            tmp_path / str(transfer), attester_overrides={"max_validity_seconds": 785}
        )
        slowed(fx, ab8p=0, transfer=transfer)
        assert run(fx) == expected, transfer
        if expected[0] == "refused":
            log = fx.rig.cp.lease_log
            assert [e for e, _ in log].count("lease/acquire") == 1
            releases = [p for e, p in log if e == "lease/release"]
            assert len(releases) == 1 and releases[0]["host_mutated"] is False
            assert not (fx.rig.config.deploy_dir / "deploy").exists()
            assert not fx.rig.launcher.executed.seen(DISPATCH)
            assert not any(p.endswith("/secret-id") for p in fx.rig.bao.paths)
