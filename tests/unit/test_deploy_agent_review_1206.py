"""Security review of #1206 (architect, 2026-12-01): B2, M2, L1, L3 rows.

Throwaway keys and published TEST public keys only (the denied ones are Control #78's
published identity seeds' public halves, which authenticate nobody).
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
)
from dotmac_deploy_agent import host_attest, wire
from dotmac_deploy_agent.attester_config import AttesterConfig
from dotmac_deploy_agent.dispatch import fingerprint_of, read_identity
from dotmac_deploy_agent.refusal import Refusal

from tests.unit.deploy_agent_support import (
    assert_nothing_spent,
    make_materials,
    make_rig,
)
from tests.unit.test_deploy_agent_host_attest import (
    DISPATCH,
    attester_rig,
)

#: Control #78 `DENIED_IDENTITY_KEYS_B64U`.
DENIED_IDENTITY = (
    "T9CZzNR9eJPf6ewkQU7LDZtUICMqrTDZHEZb4zy-ZcQ",
    "zRSzf5VulTGU_3-3Oz2B3MVh1hp1OAlLfD4aZD7l86o",
)
#: Control `target_api_v2.json` attestation_pair roots (standard base64).
VECTOR_ROOTS_STD = (
    "JUO5L/EJVRFHatyDadtt3JM2ZaEZeN2hQE7hBmypVZ0=",
    "F0VTtFbd38aQjsqxwQH+arIeK6oGF3lbfUOmNIKZP9U=",
)


def spellings(key_b64u: str) -> list[str]:
    raw = base64.urlsafe_b64decode(key_b64u + "=" * (-len(key_b64u) % 4))
    return [
        key_b64u,  # unpadded base64url
        key_b64u + "=",  # padded base64url
        base64.b64encode(raw).decode(),  # standard, padded
        base64.b64encode(raw).decode().rstrip("="),  # standard, unpadded
    ]


# -- B2 -----------------------------------------------------------------------


@pytest.mark.parametrize("key", DENIED_IDENTITY)
def test_the_published_identity_keys_are_denied_in_every_encoding(key: str) -> None:
    for spelling in spellings(key):
        assert wire.is_denied_public_key(spelling), spelling


def identity_file(path: Path, key_b64u: str, purpose: str) -> None:
    raw = base64.urlsafe_b64decode(key_b64u + "=" * (-len(key_b64u) % 4))
    path.write_text(
        json.dumps(
            {
                "schema": "PlatformCpPublicVerificationIdentity.v1",
                "key_id": "k",
                "algorithm": "ed25519",
                "purpose": purpose,
                "public_key_b64url": key_b64u,
                "public_key_fingerprint": fingerprint_of(raw),
            }
        )
    )
    path.chmod(0o644)


@pytest.mark.parametrize("key", DENIED_IDENTITY)
@pytest.mark.parametrize(
    ("purpose", "code"),
    [
        ("deployment_dispatch", "dispatch_identity_invalid"),
        ("deployment_authorization", "authorization_invalid"),
    ],
)
def test_a_pinned_identity_with_a_published_key_is_refused(
    tmp_path: Path, key: str, purpose: str, code: str
) -> None:
    path = tmp_path / "id.json"
    identity_file(path, key, purpose)
    with pytest.raises(Refusal) as caught:
        read_identity(path, owner_uid=os.geteuid(), purpose=purpose, code=code)
    assert caught.value.code == code


@pytest.mark.parametrize("key", DENIED_IDENTITY)
def test_a_cycle_with_a_published_authorization_identity_spends_nothing(
    tmp_path: Path, key: str
) -> None:
    rig = make_rig(tmp_path)
    path = Path(dict(rig.config.bindings_env)["AUTHORIZATION_VERIFICATION_IDENTITY"])
    identity_file(path, key, "deployment_authorization")
    rig.cp.materials = make_materials()
    result = rig.launcher.run_once()
    assert (result.outcome, result.reason) == ("refused", "authorization_invalid")
    assert_nothing_spent(rig)


@pytest.mark.parametrize("key", DENIED_IDENTITY)
def test_a_cycle_with_a_published_dispatch_identity_spends_nothing(
    tmp_path: Path, key: str
) -> None:
    rig = make_rig(tmp_path)
    identity_file(rig.config.dispatch_identity_path, key, "deployment_dispatch")
    rig.cp.materials = make_materials()
    result = rig.launcher.run_once()
    assert (result.outcome, result.reason) == ("refused", "dispatch_identity_invalid")
    assert_nothing_spent(rig)


def attester_values(fx_tmp: Path) -> dict[str, object]:
    fx = attester_rig(fx_tmp)
    a = fx.attester
    return {
        "host_id": a.host_id,
        "issuer": a.issuer,
        "key_id": a.key_id,
        "trust_root_version": a.trust_root_version,
        "public_key_base64": a.public_key_base64,
        "namespace": a.namespace,
        "transit_key": a.transit_key,
        "not_after": a.not_after,
        "candidate_attestation_path": str(a.candidate_attestation_path),
        "candidate_public_key_base64": a.candidate_public_key_base64,
        "retained_wheel": str(a.retained_wheel),
        "presentation_key_id": a.presentation_key_id,
        "presentation_public_key_b64url": a.presentation_public_key_b64url,
    }


def std_of(key_b64u: str) -> str:
    return base64.b64encode(
        base64.urlsafe_b64decode(key_b64u + "=" * (-len(key_b64u) % 4))
    ).decode()


@pytest.mark.parametrize("field", ["public_key_base64", "candidate_public_key_base64"])
@pytest.mark.parametrize("denied", [*DENIED_IDENTITY, *VECTOR_ROOTS_STD])
def test_published_keys_are_never_an_attester_root(
    tmp_path: Path, field: str, denied: str
) -> None:
    values = attester_values(tmp_path)
    values[field] = denied if "=" in denied else std_of(denied)
    with pytest.raises(Refusal) as caught:
        AttesterConfig.from_mapping(values)
    assert caught.value.code == "attester_config_invalid"


@pytest.mark.parametrize(
    "denied", [*DENIED_IDENTITY, "JUO5L_EJVRFHatyDadtt3JM2ZaEZeN2hQE7hBmypVZ0"]
)
def test_a_published_key_is_never_k_pres(tmp_path: Path, denied: str) -> None:
    values = attester_values(tmp_path)
    values["presentation_public_key_b64url"] = denied
    with pytest.raises(Refusal) as caught:
        AttesterConfig.from_mapping(values)
    assert caught.value.code == "attester_config_invalid"


# -- M2: Q-W3 purpose separation -----------------------------------------------


def test_k_pres_may_not_be_the_pop_key(tmp_path: Path) -> None:
    fx = attester_rig(tmp_path)
    creds = Path(fx.rig.environ["CREDENTIALS_DIRECTORY"])
    pop_seed = (creds / "pop-key").read_bytes()
    (creds / "presentation-key").write_bytes(pop_seed)  # a kit slip: the PoP key reused
    pop_public = wire.PopSigner.from_seed("c", pop_seed).public_key_b64url
    # even with the pin updated to match, the reuse is refused
    values = attester_values(tmp_path / "again")
    values["presentation_public_key_b64url"] = pop_public
    config = fx.rig.config
    object.__setattr__(config, "attester", AttesterConfig.from_mapping(values))
    with pytest.raises(Refusal) as caught:
        host_attest.prepare(
            config,
            dispatch_id=DISPATCH,
            environ=fx.rig.environ,
            now=__import__("datetime").datetime(
                2027, 1, 6, 12, tzinfo=__import__("datetime").UTC
            ),
            root_uid=os.geteuid(),
        )
    assert (caught.value.code, caught.value.detail) == (
        "attester_config_invalid",
        "presentation_key_is_pop_key",
    )


@pytest.mark.parametrize(
    "change",
    [
        {"presentation_key_credential": "pop-key"},
        {"role_id_credential": "delivery-role-id"},
        {"secret_id_credential": "delivery-secret-id"},
        {"secret_id_credential": "attester-role-id"},
        {"presentation_key_credential": "attester-role-id"},
    ],
)
def test_attester_credentials_are_not_the_pop_or_delivery_credentials(
    tmp_path: Path, change: dict[str, object]
) -> None:
    fx = attester_rig(tmp_path, attester_overrides=change)
    creds = Path(fx.rig.environ["CREDENTIALS_DIRECTORY"])
    for name in change.values():
        (creds / str(name)).touch(exist_ok=True)
    result = fx.rig.launcher.run_once()
    assert (result.outcome, result.reason) == ("refused", "attester_config_invalid")
    assert_nothing_spent(fx.rig, DISPATCH)


# -- L1 / L3 -----------------------------------------------------------------


def test_candidate_evidence_never_prints_its_secrets(tmp_path: Path) -> None:
    fx = attester_rig(tmp_path)
    evidence = host_attest.prepare(
        fx.rig.config,
        dispatch_id=DISPATCH,
        environ=fx.rig.environ,
        now=__import__("datetime").datetime(
            2027, 1, 6, 12, tzinfo=__import__("datetime").UTC
        ),
        root_uid=os.geteuid(),
    )
    text = repr(evidence)
    for secret in ("attester-role-id-value", "attester-secret-id-value"):
        assert secret not in text
    seed = (
        base64.urlsafe_b64encode(
            fx.k_pres.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
        )
        .decode()
        .rstrip("=")
    )
    assert seed not in text and "k_pres" not in text


def test_a_fifo_at_the_identity_path_refuses_instead_of_hanging(tmp_path: Path) -> None:
    path = tmp_path / "fifo"
    os.mkfifo(path)
    with pytest.raises(Refusal):
        read_identity(path, owner_uid=os.geteuid())


def test_the_unrelated_random_key_is_not_denied() -> None:
    raw = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    assert not wire.is_denied_public_key(wire.encode_b64url(raw))


V1_DENIED = (
    "A6EHv_POEL4dcN0Y50vAmWfk1jCbpQ1fHdyGZBJVMbg",
    "Kay64UG8yvCyLhqU000LxzYeUm0L_hLIl5S8kyKWbdc",
)


@pytest.mark.parametrize("key", [*V1_DENIED, *DENIED_IDENTITY])
def test_the_v1_and_v3_denylists_are_one_combined_set(tmp_path: Path, key: str) -> None:
    for spelling in spellings(key):
        assert wire.is_denied_public_key(spelling), spelling
    for purpose in ("deployment_dispatch", "deployment_authorization"):
        path = tmp_path / f"{purpose}-{key[:4]}.json"
        identity_file(path, key, purpose)
        with pytest.raises(Refusal):
            read_identity(path, owner_uid=os.geteuid(), purpose=purpose)
    values = attester_values(tmp_path / "attester")
    values["public_key_base64"] = std_of(key)
    with pytest.raises(Refusal):
        AttesterConfig.from_mapping(values)


# -- r2 --------------------------------------------------------------------


def test_a_malformed_k_pres_key_is_a_named_refusal_not_a_crash(tmp_path: Path) -> None:
    """R2-L2: shape is checked before any decode."""
    for bad in ("a b", "%%%", "x" * 42, "é" * 43, ""):
        values = attester_values(tmp_path / f"v{abs(hash(bad))}")
        values["presentation_public_key_b64url"] = bad
        with pytest.raises(Refusal) as caught:
            AttesterConfig.from_mapping(values)
        assert caught.value.code == "attester_config_invalid", bad


def test_an_unreadable_pop_key_makes_the_k_pres_separation_check_refuse(
    tmp_path: Path,
) -> None:
    """R2-L3: a missing or malformed PoP key must not silently skip the check."""
    import datetime

    for how in ("missing", "malformed"):
        fx = attester_rig(tmp_path / how)
        pop = Path(fx.rig.environ["CREDENTIALS_DIRECTORY"]) / "pop-key"
        if how == "missing":
            pop.unlink()
        else:
            pop.write_text("not a key")
        with pytest.raises(Refusal) as caught:
            host_attest.prepare(
                fx.rig.config,
                dispatch_id=DISPATCH,
                environ=fx.rig.environ,
                now=datetime.datetime(2027, 1, 6, 12, tzinfo=datetime.UTC),
                root_uid=os.geteuid(),
            )
        assert (caught.value.code, caught.value.detail) == (
            "config_invalid",
            "pop_key_unreadable",
        ), how


def test_deploy_dir_is_untouched_until_the_last_step_before_the_record(
    tmp_path: Path,
) -> None:
    """R2-H1: both `deploy_dir` installs are the last step before `executed.record`:
    empty during the transfer, complete at the instant of the record."""
    rig = make_rig(tmp_path)
    rig.cp.materials = make_materials()
    deploy = rig.config.deploy_dir
    seen: dict[str, list[str]] = {}

    def listing() -> list[str]:
        return sorted(str(p.relative_to(deploy)) for p in deploy.rglob("*"))

    original_transfer = rig.transfer.transfer_all
    original_record = rig.launcher.executed.record

    def transfer(images, *, ttl_seconds):  # type: ignore[no-untyped-def]
        seen["transfer"] = listing()
        return original_transfer(images, ttl_seconds=ttl_seconds)

    def record(dispatch_id, sequence=None):  # type: ignore[no-untyped-def]
        seen["record"] = listing()
        seen["authorization_present"] = [
            str((rig.config.deploy_run_dir / "authorization.json").exists())
        ]
        return original_record(dispatch_id, sequence)

    rig.transfer.transfer_all = transfer  # type: ignore[method-assign]
    rig.launcher.executed.record = record  # type: ignore[method-assign]
    assert rig.launcher.run_once().outcome == "completed"
    assert seen["transfer"] == []
    assert set(seen["record"]) == {
        "deploy",
        "deploy/product.toml",
        "deploy/product-manifest.json",
        "release-evidence.json",
    }
    assert seen["authorization_present"] == ["True"]


@pytest.mark.parametrize("root", ["k_att", "candidate_key"])
def test_k_pres_may_not_be_an_attester_root(tmp_path: Path, root: str) -> None:
    """R3-L1: K-pres equal to the K-att key or the candidate root is refused."""
    import datetime

    fx = attester_rig(tmp_path)
    key = getattr(fx, root)
    (Path(fx.rig.environ["CREDENTIALS_DIRECTORY"]) / "presentation-key").write_bytes(
        wire.encode_b64url(
            key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
        ).encode()
    )
    a = fx.attester
    values: dict[str, object] = {
        "host_id": a.host_id,
        "issuer": a.issuer,
        "key_id": a.key_id,
        "trust_root_version": a.trust_root_version,
        "public_key_base64": a.public_key_base64,
        "namespace": a.namespace,
        "transit_key": a.transit_key,
        "not_after": a.not_after,
        "candidate_attestation_path": str(a.candidate_attestation_path),
        "candidate_public_key_base64": a.candidate_public_key_base64,
        "retained_wheel": str(a.retained_wheel),
        "presentation_key_id": a.presentation_key_id,
        "presentation_public_key_b64url": wire.encode_b64url(
            key.public_key().public_bytes_raw()
        ),
    }
    object.__setattr__(fx.rig.config, "attester", AttesterConfig.from_mapping(values))
    with pytest.raises(Refusal) as caught:
        host_attest.prepare(
            fx.rig.config,
            dispatch_id=DISPATCH,
            environ=fx.rig.environ,
            now=datetime.datetime(2027, 1, 6, 12, tzinfo=datetime.UTC),
            root_uid=os.geteuid(),
        )
    assert (caught.value.code, caught.value.detail) == (
        "attester_config_invalid",
        "presentation_key_is_a_root",
    )
