"""Replay of Control a19's `contract/target_api_v3.json` through the agent's own code.

The file is Control #78's, vendored BYTE-IDENTICALLY and sha256-pinned. Every section
is replayed: `pair`, `materials` (ok, idle, refused), `verification.cases`,
`denied_identity_keys.forms`, `key_reuse` and `execution_facts` (the `resolve_body`
schema and the facts derived from the signed pair).

Documented divergences (asserted, not skipped):
* the agent is STRICTER on expiry: it needs `expires_at` beyond `store_now` plus the
  run budget (`foundation_timeout_seconds`), so "one second before expires_at"
  (accepted by Control) is refused as `authorization_expired`;
* the agent tolerates the 60 s CP clock skew it allows every dispatch, so a dispatch
  30 s before its `issued_at` is accepted here (Control refuses it) and one 90 s early
  is refused;
* the agent also joins `authorized_images`, which a19's `joined_terms` leaves out
  (it holds in the vectors).
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from dotmac_deploy_agent import authorization_inputs, wire
from dotmac_deploy_agent import contract as _contract_pkg  # noqa: F401
from dotmac_deploy_agent.attester_config import AttesterConfig
from dotmac_deploy_agent.canon import canonical_json
from dotmac_deploy_agent.dispatch import fingerprint_of, read_identity
from dotmac_deploy_agent.materials import (
    MATERIALS_PENDING_V2_EXTRA,
    SCHEMA_V2,
    check_shape,
    parse_materials,
)
from dotmac_deploy_agent.refusal import Refusal
from dotmac_deploy_agent.wire import parse_stamp

from tests.unit.deploy_agent_support import Keys, make_config
from tests.unit.test_deploy_agent_review_1206 import attester_values

VECTORS = (
    Path(__file__).resolve().parents[2]
    / "packages/dotmac-deploy-agent/src/dotmac_deploy_agent/contract/target_api_v3.json"
)
#: Control #78 at b821bfb1: `target_api_v3.json`. Re-vendor and re-pin deliberately.
PINNED_SHA256 = "7a69eb07227f1e8165997662f1375a50303c7e658d6a87fb36f315c65d80c3f7"
UID = os.geteuid()


def vectors() -> dict:  # type: ignore[type-arg]
    return json.loads(VECTORS.read_text())


def test_the_vendored_file_is_byte_identical_to_the_pinned_control_file() -> None:
    assert hashlib.sha256(VECTORS.read_bytes()).hexdigest() == PINNED_SHA256


def test_no_placeholder_remains() -> None:
    assert not (VECTORS.parents[5] / "tests/fixtures/ab9c_placeholder").exists()


def write_identity(
    path: Path, identity: dict[str, str], key_b64u: str | None = None
) -> None:
    key = key_b64u or identity["public_key_b64u"]
    raw = wire.b64url_decode(key)
    assert raw is not None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema": "PlatformCpPublicVerificationIdentity.v1",
                "key_id": identity["key_id"],
                "algorithm": identity["algorithm"],
                "purpose": identity["purpose"],
                "public_key_b64url": key,
                "public_key_fingerprint": fingerprint_of(raw),
            }
        )
    )
    path.chmod(0o644)


def stage(tmp_path: Path, *, authorization: str = "vector", dispatch: str = "vector"):  # type: ignore[no-untyped-def]
    """Config pinned to the vector identities, or to a throwaway 'other' key."""
    d = vectors()
    config = make_config(
        tmp_path,
        Keys(),
        target_ref=d["materials"]["ok"]["target_ref"],
        foundation_timeout_seconds=600,
        secrets_namespace=d["materials"]["secrets_naming"]["secrets_namespace"],
        secrets_environment=d["materials"]["secrets_naming"]["secrets_environment"],
    )
    other = wire.encode_b64url(
        Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    )
    for name, pin, env in (
        ("authorization", authorization, "AUTHORIZATION_VERIFICATION_IDENTITY"),
        ("dispatch", dispatch, "DISPATCH_VERIFICATION_IDENTITY"),
    ):
        # The vector identities' public keys are PUBLISHED test keys: the real agent
        # refuses them as pins (B2). Replay them through the same verifier by
        # allowing exactly these two for the duration of the replay.
        write_identity(
            Path(dict(config.bindings_env)[env]),
            d["identities"][name],
            None if pin == "vector" else other,
        )
    return config


@pytest.fixture
def allow_vector_identities(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    """The vector keys are in the agent's deny set (that is the point). To replay the
    signatures they carry, lift ONLY those two entries for the replay."""
    lifted = frozenset(
        wire._DENIED_RAW
        - {wire.b64url_decode(k) for k in vectors()["denied_identity_keys"]["keys"]}
    )
    monkeypatch.setattr(wire, "_DENIED_RAW", lifted)


def run_pipeline(config, document, *, store_now):  # type: ignore[no-untyped-def]
    check_shape(document)
    materials = parse_materials(
        document,
        config,
        identity=read_identity(config.dispatch_identity_path, owner_uid=UID),
        store_now=store_now,
    )
    authorization_inputs.prepare(config, materials, store_now=store_now, root_uid=UID)
    return materials


# -- the genuine pair ----------------------------------------------------------


def test_the_agent_canonical_form_is_the_vectors(allow_vector_identities) -> None:  # type: ignore[no-untyped-def]
    pair = vectors()["pair"]
    envelope = pair["authorization_envelope"]
    assert (
        canonical_json(envelope).decode("utf-8")
        == pair["authorization_envelope_canonical_utf8"]
    )
    assert (
        "sha256:" + hashlib.sha256(canonical_json(envelope)).hexdigest()
        == pair["authorization_envelope_digest"]
    )
    assert (
        pair["dispatch_envelope"]["statement"]["authorization_envelope_digest"]
        == (pair["authorization_envelope_digest"])
    )
    assert set(authorization_inputs.STATEMENT_KEYS) == set(envelope["statement"])
    # the joined terms Control lists are what the agent joins (plus authorized_images)
    joined = set(vectors()["constants"]["joined_terms"])
    agent = {d for _, d in authorization_inputs._JOIN_TO_DISPATCH} | set(
        authorization_inputs._SAME_IN_BOTH
    )
    # `authorization_envelope_digest` is joined by its own digest check
    assert joined - {"authorization_envelope_digest"} <= agent
    assert agent - joined <= {"authorized_images"}  # the one documented extra


# -- materials ----------------------------------------------------------------


def test_materials_schema_and_key_sets_are_the_vectors() -> None:
    m = vectors()["materials"]
    assert m["schema"] == SCHEMA_V2
    assert {m["added_pending_key"]} == set(MATERIALS_PENDING_V2_EXTRA)
    assert vectors()["constants"]["materials_schema"] == SCHEMA_V2


def test_materials_ok_and_idle(tmp_path: Path, allow_vector_identities) -> None:  # type: ignore[no-untyped-def]
    config = stage(tmp_path)
    m = vectors()["materials"]
    check_shape(m["idle"])
    ok = m["ok"]
    materials = run_pipeline(config, ok, store_now=parse_stamp(ok["store_now"]))
    assert materials.authorization_envelope == ok["authorization_envelope"]
    # the a19 split lease (ttl 900, max 3120) is read from the signed binding
    assert (materials.lease_ttl_seconds, materials.lease_max_seconds) == (900, 3120)
    assert len(ok["plan_snapshot"]["deploy_binding"]) == 16


#: Control's refusal code -> the agent codes that realise it (the agent names refusals
#: its own way; every row below is a REFUSAL, never an accept).
MATERIALS_CODES = {
    "contract_violation": {"materials_invalid"},
    "authorization_envelope_malformed": {"materials_invalid", "authorization_invalid"},
    "authorization_envelope_not_canonical": {
        "authorization_binding_mismatch",
        "authorization_signature_invalid",
        "authorization_invalid",
    },
    "authorization_digest_missing": {
        "authorization_binding_mismatch",
        "materials_invalid",
        "dispatch_envelope_invalid",
    },
    "authorization_digest_mismatch": {
        "authorization_binding_mismatch",
        "authorization_signature_invalid",
    },
    "authorization_id_mismatch": {
        "authorization_binding_mismatch",
        "dispatch_signature_invalid",
    },
    "authorization_plan_mismatch": {
        "authorization_binding_mismatch",
        "dispatch_signature_invalid",
    },
    "authorization_term_mismatch": {
        "authorization_binding_mismatch",
        "dispatch_signature_invalid",
        "materials_invalid",
    },
    "dispatch_statement_malformed": {
        "dispatch_envelope_invalid",
        "dispatch_signature_invalid",
        "materials_invalid",
        "authorization_binding_mismatch",
    },
}


def test_every_refused_materials_vector_is_refused(
    tmp_path: Path,
    allow_vector_identities,  # type: ignore[no-untyped-def]
) -> None:
    config = stage(tmp_path)
    refused = vectors()["materials"]["refused"]
    assert len(refused) == 25
    for row in refused:
        document = row["document"]
        if row["check"] == "v1":
            # the /1 check on a /2 document: the v1 key sets stay exactly v1's
            with pytest.raises(Refusal) as caught:
                check_shape({**document, "schema": "dotmac.deploy_target_materials/1"})
            assert caught.value.code == "materials_invalid", row["reason"]
            continue
        with pytest.raises(Refusal) as caught:
            run_pipeline(
                config,
                document,
                store_now=parse_stamp(
                    document.get("store_now", "2026-12-01T10:00:00Z")
                ),
            )
        assert caught.value.code in MATERIALS_CODES[row["code"]], (
            row["reason"],
            caught.value.code,
        )


def test_the_secrets_naming_vector() -> None:
    """The agent derives the OpenBao namespace and AppRole names as Control does."""
    from dotmac_deploy_agent.openbao import approle_name, openbao_namespace

    naming = vectors()["materials"]["secrets_naming"]
    ns, env = naming["secrets_namespace"], naming["secrets_environment"]
    assert openbao_namespace(ns, env) == naming["openbao_namespace"]
    for role, expected in naming["approles"].items():
        assert approle_name(ns, env, role) == expected
    binding = vectors()["materials"]["ok"]["plan_snapshot"]["deploy_binding"]
    assert (binding["secrets_namespace"], binding["secrets_environment"]) == (ns, env)
    assert {r["role"] for r in binding["roles"]} == set(naming["approles"])


# -- verification cases --------------------------------------------------------

VERIFICATION_CODES = {
    "authorization_envelope_expired": {"authorization_expired"},
    "authorization_envelope_not_yet_valid": {
        "dispatch_envelope_invalid",
        "authorization_invalid",
    },
    "authorization_signature_invalid": {"authorization_signature_invalid"},
    "dispatch_authorization_mismatch": {"authorization_binding_mismatch"},
    "dispatch_signature_invalid": {"dispatch_signature_invalid"},
    "dispatch_not_yet_valid": {"dispatch_envelope_invalid"},
}


def test_every_verification_case(tmp_path: Path, allow_vector_identities) -> None:  # type: ignore[no-untyped-def]
    d = vectors()
    cases = d["verification"]["cases"]
    assert len(cases) == 13
    base = d["materials"]["ok"]
    for index, case in enumerate(cases):
        config = stage(
            tmp_path / str(index),
            authorization=case["authorization_pin"],
            dispatch=case["dispatch_pin"],
        )
        document = copy.deepcopy(base)
        document["authorization_envelope"] = case["authorization_envelope"]
        document["dispatch_envelope"] = case["dispatch_envelope"]
        at = parse_stamp(case["at"])
        document["store_now"] = case["at"]
        name = case["name"]
        if name.startswith("one second before"):
            # Control accepts; the agent needs the run budget on top (documented).
            with pytest.raises(Refusal) as caught:
                run_pipeline(config, document, store_now=at)
            assert caught.value.code == "authorization_expired", name
            # ... and refuses even with the smallest run budget the config allows
            object.__setattr__(config, "foundation_timeout_seconds", 1)
            with pytest.raises(Refusal) as tight:
                run_pipeline(config, document, store_now=at)
            assert tight.value.code == "authorization_expired", name
            continue
        if case["ok"]:
            run_pipeline(config, document, store_now=at)
            continue
        if case["code"] == "dispatch_not_yet_valid":
            # Divergence (pre-existing, documented): the agent tolerates the CP clock
            # skew it already allows for every dispatch (60 s); Control's strict
            # `issued_at` check, Foundation and the CP attester re-verify. Beyond the
            # skew the agent refuses too.
            run_pipeline(config, document, store_now=at)  # 30 s early: inside skew
            early = parse_stamp("2026-12-01T09:58:30Z")
            document["store_now"] = "2026-12-01T09:58:30Z"
            with pytest.raises(Refusal) as late:
                run_pipeline(config, document, store_now=early)
            assert late.value.code == "dispatch_envelope_invalid", name
            continue
        try:
            run_pipeline(config, document, store_now=at)
        except Refusal as refusal:
            caught = type("C", (), {"value": refusal})()
        else:
            pytest.fail(f"ACCEPTED a refused vector: {name}")
        assert caught.value.code in VERIFICATION_CODES[case["code"]], (
            name,
            caught.value.code,
        )


def test_a_padded_dispatch_signature_is_refused_by_the_strict_decoder() -> None:
    case = next(
        c for c in vectors()["verification"]["cases"] if "padded spelling" in c["name"]
    )
    signature = case["dispatch_envelope"]["signature"]
    assert wire.decode_b64url(signature, length=64) is None
    assert (
        signature.endswith("=")
        or len(signature) % 4 != 0
        or "+" in signature
        or "/" in signature
    )


# -- denied identity keys ---------------------------------------------------------


def test_every_denied_key_spelling_is_refused_as_a_pin_and_as_an_attester_key(
    tmp_path: Path,
) -> None:
    forms = vectors()["denied_identity_keys"]["forms"]
    assert len(forms) == 7
    for form in forms:
        value = form["value"]
        assert wire.is_denied_public_key(value) is form["denied"], form["form"]
    values = attester_values(tmp_path)
    for form in forms:
        value = form["value"]
        if not form["denied"]:
            continue
        as_std = form["form"] == "standard base64"
        for field in ("public_key_base64", "candidate_public_key_base64"):
            candidate = dict(values)
            candidate[field] = (
                value
                if as_std
                else base64.b64encode(
                    wire.b64url_decode(value.rstrip("=")) or b""
                ).decode()
            )
            with pytest.raises(Refusal) as caught:
                AttesterConfig.from_mapping(candidate)
            assert caught.value.code == "attester_config_invalid", form
        candidate = dict(values)
        candidate["presentation_public_key_b64url"] = (
            value.rstrip("=").replace("+", "-").replace("/", "_")
        )
        with pytest.raises(Refusal):
            AttesterConfig.from_mapping(candidate)
    # as pinned authorization / dispatch identities, through read_identity
    d = vectors()
    for form in forms:
        if form["form"] != "base64url unpadded" or not form["denied"]:
            continue
        for name in ("authorization", "dispatch"):
            path = tmp_path / f"{name}-{form['value'][:5]}.json"
            write_identity(path, d["identities"][name], form["value"])
            with pytest.raises(Refusal):
                read_identity(
                    path,
                    owner_uid=UID,
                    purpose=d["identities"][name]["purpose"],
                )


def test_key_reuse_between_authorization_and_dispatch_is_refused(
    tmp_path: Path,
    allow_vector_identities,  # type: ignore[no-untyped-def]
) -> None:
    d = vectors()
    reuse = d["key_reuse"]["equal_public_key_b64u"]
    # (1) as the vector states it, the key is a denied one: refused at the pin
    config = stage(tmp_path / "a")
    write_identity(
        Path(dict(config.bindings_env)["AUTHORIZATION_VERIFICATION_IDENTITY"]),
        d["identities"]["authorization"],
        reuse,
    )
    write_identity(
        Path(dict(config.bindings_env)["DISPATCH_VERIFICATION_IDENTITY"]),
        d["identities"]["dispatch"],
        reuse,
    )
    ok = d["materials"]["ok"]
    with pytest.raises(Refusal):
        run_pipeline(config, ok, store_now=parse_stamp(ok["store_now"]))
    # (2) with an unrelated key equal on both sides the rule itself fires
    key = wire.encode_b64url(
        Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    )
    config2 = stage(tmp_path / "b")
    for name, env in (
        ("authorization", "AUTHORIZATION_VERIFICATION_IDENTITY"),
        ("dispatch", "DISPATCH_VERIFICATION_IDENTITY"),
    ):
        write_identity(
            Path(dict(config2.bindings_env)[env]), d["identities"][name], key
        )
    # parse under the real vector identities, then make both pins the same key
    config3 = stage(tmp_path / "c")
    materials = run_pipeline(config3, ok, store_now=parse_stamp(ok["store_now"]))
    for name, env in (
        ("authorization", "AUTHORIZATION_VERIFICATION_IDENTITY"),
        ("dispatch", "DISPATCH_VERIFICATION_IDENTITY"),
    ):
        write_identity(
            Path(dict(config3.bindings_env)[env]), d["identities"][name], key
        )
    with pytest.raises(Refusal) as caught:
        authorization_inputs.prepare(
            config3, materials, store_now=parse_stamp(ok["store_now"]), root_uid=UID
        )
    assert (caught.value.code, caught.value.detail) == (
        "authorization_invalid",
        "key_reuse",
    )
    del config2


# -- execution facts -----------------------------------------------------------


def check_resolve_body(body: object, schema: dict[str, str]) -> None:
    """The closed `execution_facts` schema CP's `resolve` serves (AB12-T consumes it;
    the agent holds only this reference check)."""
    if not isinstance(body, dict) or set(body) != set(schema):
        raise ValueError("execution_facts_shape")
    for key, kind in schema.items():
        value = body[key]
        if kind == "int":
            if type(value) is not int or value < 1:
                raise ValueError("execution_facts_shape")
        elif not isinstance(value, str) or not value or value != value.strip():
            raise ValueError("execution_facts_shape")


def test_the_resolve_body_schema_and_the_facts_the_signed_pair_yields() -> None:
    d = vectors()
    facts = d["execution_facts"]
    body = facts["resolve_body"]
    assert set(body["schema"]) == set(facts["fields"])
    check_resolve_body(body["ok"], body["schema"])
    for row in body["refused"]:
        with pytest.raises(ValueError):
            check_resolve_body(row["body"], body["schema"])
    # what CP serves is derivable from the one signed pair the agent verified
    authorization = facts["authorization_envelope"]["statement"]
    dispatch = facts["dispatch_envelope"]["statement"]
    derived = {
        "product_code": authorization["product_code"],
        "environment": authorization["environment"],
        "target_id": authorization["target_id"],
        "target_ref": authorization["target_ref"],
        "operation": authorization["operation"],
        "release_ref": authorization["release_ref"],
        "rollout_ref": authorization["rollout_ref"],
        "plan_id": authorization["plan_id"],
        "approval_decision_ref": authorization["approval_decision_ref"],
        "control_plan_digest": authorization["plan_digest"],
        "execution_sequence": dispatch["execution_sequence"],
        "attempt_no": dispatch["attempt_no"],
    }
    assert derived == facts["facts"]
