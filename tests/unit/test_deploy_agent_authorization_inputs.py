"""AB9-A: receive, verify and write Foundation's `--authorization` pair.

Refusal matrix: every row asserts `assert_nothing_spent` (no lease, transfer, mint,
executed.record, runner start or installed file). Throwaway keys only.
"""
# ruff: noqa: E501

from __future__ import annotations

import copy
import json
import stat
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from dotmac_deploy_agent.refusal import Refusal

from tests.unit.deploy_agent_support import (
    AUTH_KEY_ID,
    FakeRunner,
    Rig,
    assert_nothing_spent,
    envelope_digest,
    make_materials,
    make_rig,
)


def run(rig: Rig) -> tuple[str, str | None]:
    result = rig.launcher.run_once()
    return result.outcome, result.reason


def refused(tmp_path: Path, code: str, **kw: object) -> Rig:
    rig = make_rig(tmp_path)
    rig.cp.materials = make_materials(**kw)
    assert run(rig) == ("refused", code), kw
    assert_nothing_spent(rig)
    return rig


def auth_path(rig: Rig) -> Path:
    return rig.config.run_dir / "deploy" / "authorization.json"


def test_the_pair_is_installed_0400_for_foundation_and_removed_after_the_run(
    tmp_path: Path,
) -> None:
    seen: dict[str, object] = {}
    rig: Rig

    def effect(spec: object) -> None:
        path = auth_path(rig)
        seen["mode"] = stat.S_IMODE(path.stat().st_mode)
        seen["document"] = json.loads(path.read_text())

    rig = make_rig(tmp_path, runner=FakeRunner(effect=effect))
    document = make_materials()
    rig.cp.materials = document
    assert run(rig) == ("completed", None)
    assert seen["mode"] == 0o400
    pair = seen["document"]
    assert isinstance(pair, dict)
    # exactly what Foundation's `_require_grant` demands, and nothing else
    assert set(pair) == {"authorization_material", "dispatch_material"}
    assert pair["authorization_material"] == document["authorization_envelope"]
    assert pair["dispatch_material"] == document["dispatch_envelope"]
    assert not auth_path(rig).exists()  # one grant, one execution
    details = rig.cp.observations[-1]["details"]["authorization"]
    assert details["authorization_envelope_digest"] == envelope_digest(
        document["authorization_envelope"]  # type: ignore[arg-type]
    )


def test_a_hostile_preexisting_pair_is_replaced_never_read(tmp_path: Path) -> None:
    seen: dict[str, str] = {}
    rig: Rig

    def effect(spec: object) -> None:
        seen["text"] = auth_path(rig).read_text()

    rig = make_rig(tmp_path, runner=FakeRunner(effect=effect))
    rig.cp.materials = make_materials()
    rig.config.run_dir.mkdir(exist_ok=True, mode=0o700)
    (rig.config.run_dir / "deploy").mkdir(exist_ok=True, mode=0o700)
    auth_path(rig).write_text('{"authorization_material": "evil"}')
    assert run(rig) == ("completed", None)
    assert "evil" not in seen["text"]


def test_a_pair_left_by_a_crashed_run_is_removed_at_start(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    rig.config.run_dir.mkdir(exist_ok=True, mode=0o700)
    (rig.config.run_dir / "deploy").mkdir(exist_ok=True, mode=0o700)
    auth_path(rig).write_text("{}")
    assert rig.launcher.run_once().outcome == "idle"
    assert not auth_path(rig).exists()


def test_authorization_absent_from_a_v1_materials_document(tmp_path: Path) -> None:
    refused(tmp_path, "authorization_absent", authorization=False)


def test_a_v1_document_may_not_smuggle_the_authorization_key(tmp_path: Path) -> None:
    rig = make_rig(tmp_path)
    document = make_materials()
    document["schema"] = "dotmac.deploy_target_materials/1"
    rig.cp.materials = document
    assert run(rig) == ("refused", "materials_invalid")
    assert_nothing_spent(rig)


def test_a_v2_document_without_the_envelope_or_with_a_non_object_is_invalid(
    tmp_path: Path,
) -> None:
    for change in ("missing", "string", "list", "null"):
        rig = make_rig(tmp_path / change)
        document = make_materials()
        if change == "missing":
            del document["authorization_envelope"]
        else:
            document["authorization_envelope"] = {
                "string": "x",
                "list": [],
                "null": None,
            }[change]
        rig.cp.materials = document
        assert run(rig) == ("refused", "materials_invalid"), change
        assert_nothing_spent(rig)


def mutated(tmp_path: Path, code: str, mutate) -> None:  # type: ignore[no-untyped-def]
    rig = make_rig(tmp_path)
    document = make_materials()
    document["authorization_envelope"] = copy.deepcopy(
        document["authorization_envelope"]
    )
    mutate(document["authorization_envelope"])
    rig.cp.materials = document
    assert run(rig) == ("refused", code)
    assert_nothing_spent(rig)


@pytest.mark.parametrize(
    ("name", "mutate", "code"),
    [
        ("extra_envelope_key", lambda e: e.update(extra=1), "authorization_invalid"),
        ("no_signature", lambda e: e.pop("signature"), "authorization_invalid"),
        ("no_statement", lambda e: e.pop("statement"), "authorization_invalid"),
        (
            "statement_not_object",
            lambda e: e.update(statement="x"),
            "authorization_invalid",
        ),
        (
            "extra_statement_key",
            lambda e: e["statement"].update(extra="x"),
            "authorization_invalid",
        ),
        (
            "missing_statement_key",
            lambda e: e["statement"].pop("expires_at"),
            "authorization_invalid",
        ),
        (
            "wrong_version",
            lambda e: e["statement"].update(version=1),
            "authorization_invalid",
        ),
        (
            "bool_version",
            lambda e: e["statement"].update(version=True),
            "authorization_invalid",
        ),
        (
            "wrong_schema",
            lambda e: e["statement"].update(schema="x"),
            "authorization_invalid",
        ),
        (
            "wrong_purpose",
            lambda e: e["statement"].update(purpose="deployment_dispatch"),
            "authorization_invalid",
        ),
        (
            "signature_padded",
            lambda e: e.update(signature=e["signature"] + "=="),
            "authorization_signature_invalid",
        ),
        (
            "signature_garbage",
            lambda e: e.update(signature="AAAA"),
            "authorization_signature_invalid",
        ),
        (
            "signature_not_text",
            lambda e: e.update(signature=7),
            "authorization_signature_invalid",
        ),
        (
            "changed_after_signing",
            lambda e: e["statement"].update(expires_at="2099-01-01T00:00:00Z"),
            "authorization_signature_invalid",
        ),
        (
            "unpinned_key_id",
            lambda e: e["statement"].update(key_id="someone-else"),
            "authorization_signature_invalid",
        ),
        (
            "other_fingerprint",
            lambda e: e["statement"].update(
                public_key_fingerprint="sha256:" + "7" * 64
            ),
            "authorization_signature_invalid",
        ),
        (
            "other_algorithm",
            lambda e: e["statement"].update(algorithm="rsa"),
            "authorization_signature_invalid",
        ),
    ],
)
def test_a_malformed_or_tampered_envelope_is_refused(
    tmp_path: Path,
    name: str,
    mutate,
    code: str,  # type: ignore[no-untyped-def]
) -> None:
    mutated(tmp_path / name, code, mutate)


def test_an_envelope_signed_by_another_key_is_refused(tmp_path: Path) -> None:
    refused(
        tmp_path,
        "authorization_signature_invalid",
        authorization_fields={"key": Ed25519PrivateKey.generate()},
    )


def test_the_pinned_identity_must_declare_the_authorization_purpose(
    tmp_path: Path,
) -> None:
    rig = make_rig(tmp_path)
    path = Path(dict(rig.config.bindings_env)["AUTHORIZATION_VERIFICATION_IDENTITY"])
    document = json.loads(path.read_text())
    document["purpose"] = "deployment_dispatch"
    path.write_text(json.dumps(document))
    rig.cp.materials = make_materials()
    assert run(rig) == ("refused", "authorization_invalid")
    assert_nothing_spent(rig)
    path.unlink()  # an absent identity file refuses too
    assert run(rig) == ("refused", "authorization_invalid")
    assert_nothing_spent(rig)


@pytest.mark.parametrize(
    ("name", "kwargs", "code"),
    [
        (
            "dispatch_names_another_envelope_digest",
            {"statement": {"authorization_envelope_digest": "sha256:" + "9" * 64}},
            "authorization_binding_mismatch",
        ),
        (
            "authorization_id_differs",
            {"statement": {"authorization_id": "auth-other"}},
            "authorization_binding_mismatch",
        ),
        (
            "authorization_plan_id_differs",
            {"statement": {"authorization_plan_id": "plan-other"}},
            "authorization_binding_mismatch",
        ),
        (
            "authorization_control_version_differs",
            {"statement": {"authorization_control_version": "9.9.9"}},
            "authorization_binding_mismatch",
        ),
        (
            "authorization_key_id_differs",
            {"statement": {"authorization_key_id": "other-key"}},
            "authorization_binding_mismatch",
        ),
        (
            "authorization_fingerprint_differs",
            {"statement": {"authorization_public_key_fingerprint": "sha256:" + "8" * 64}},
            "authorization_binding_mismatch",
        ),
        ("plan_digest_differs", {"authorization_fields": {"plan_digest": "sha256:" + "9" * 64}}, "authorization_binding_mismatch"),
        ("descriptor_digest_differs", {"authorization_fields": {"descriptor_digest": "sha256:" + "9" * 64}}, "authorization_binding_mismatch"),
        ("execution_plan_digest_differs", {"authorization_fields": {"execution_plan_digest": "sha256:" + "9" * 64}}, "authorization_binding_mismatch"),
        ("target_ref_differs", {"authorization_fields": {"target_ref": "erp/staging/host-b"}}, "authorization_binding_mismatch"),
        ("environment_differs", {"authorization_fields": {"environment": "production"}}, "authorization_binding_mismatch"),
        ("product_differs", {"authorization_fields": {"product_code": "crm"}}, "authorization_binding_mismatch"),
        ("operation_differs", {"authorization_fields": {"operation": "rollback"}}, "authorization_binding_mismatch"),
        ("release_ref_differs", {"authorization_fields": {"release_ref": "release-2"}}, "authorization_binding_mismatch"),
        ("rollout_ref_differs", {"authorization_fields": {"rollout_ref": "rollout-2"}}, "authorization_binding_mismatch"),
        ("target_id_differs", {"authorization_fields": {"target_id": "target-2"}}, "authorization_binding_mismatch"),
        ("execution_sequence_differs", {"authorization_fields": {"execution_sequence": 7}}, "authorization_binding_mismatch"),
        ("images_differ", {"authorization_fields": {"authorized_images": [{"x": 1}]}}, "authorization_binding_mismatch"),
        ("authorized_before_its_issue_instant", {"authorization_fields": {"issued_at": "2027-01-06T11:59:30Z"}}, "authorization_binding_mismatch"),
        ("expires_before_it_is_issued", {"authorization_fields": {"expires_at": "2027-01-06T11:00:00Z"}}, "authorization_binding_mismatch"),
        ("expires_inside_the_run_budget", {"authorization_fields": {"expires_at": "2027-01-06T12:30:00Z"}}, "authorization_expired"),
        ("already_expired_after_dispatch", {"authorization_fields": {"expires_at": "2027-01-06T11:59:30Z"}}, "authorization_expired"),
        ("approval_revoked", {"authorization_fields": {"approval_decision_status": "revoked"}}, "authorization_invalid"),
        ("approval_pending", {"authorization_fields": {"approval_decision_status": "pending"}}, "authorization_invalid"),
        ("timestamp_without_zone", {"authorization_fields": {"expires_at": "2027-01-06T20:00:00"}}, "authorization_invalid"),
        ("timestamp_garbage", {"authorization_fields": {"issued_at": "yesterday"}}, "authorization_invalid"),
    ],
)  # fmt: skip
def test_binding_and_lifetime_refusals(
    tmp_path: Path, name: str, kwargs: dict[str, object], code: str
) -> None:
    refused(tmp_path / name, code, **kwargs)


def test_an_old_authorization_replayed_with_a_new_dispatch_is_refused(
    tmp_path: Path,
) -> None:
    """The dispatch statement is Control-signed and names ONE envelope digest."""
    rig = make_rig(tmp_path)
    old = make_materials(dispatch_id="dispatch-1")["authorization_envelope"]
    document = make_materials(dispatch_id="dispatch-2")
    document["authorization_envelope"] = old
    rig.cp.materials = document
    assert run(rig) == ("refused", "authorization_binding_mismatch")
    assert_nothing_spent(rig, "dispatch-2")


def test_the_run_job_path_needs_the_authorization_too(tmp_path: Path) -> None:
    from tests.unit.test_deploy_agent_jobs import (
        job_rig,
        mint_bodies,
        run_job_materials,
    )

    rig = job_rig(tmp_path)
    rig.cp.materials = run_job_materials(authorization=False)
    assert run(rig) == ("refused", "authorization_absent")
    assert rig.runner.specs == [] and mint_bodies(rig) == []
    assert not any(e == "lease/acquire" for e, _ in rig.cp.lease_log)
    assert not rig.launcher.executed.seen("dispatch-1")
    assert not auth_path(rig).exists()


def test_a_symlinked_authorization_parent_is_refused_before_the_lease(
    tmp_path: Path,
) -> None:
    rig = make_rig(tmp_path)
    rig.cp.materials = make_materials()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    rig.config.run_dir.mkdir(exist_ok=True, mode=0o700)
    (rig.config.run_dir / "deploy").symlink_to(elsewhere)
    with pytest.raises(Refusal) as caught:
        rig.launcher.run_once()
    assert caught.value.code == "runtime_dir_unsafe"
    assert list(elsewhere.iterdir()) == []
    assert not any(e == "lease/acquire" for e, _ in rig.cp.lease_log)


def test_the_agents_canonical_form_is_controls_for_the_envelope() -> None:
    """Control's `canonical_json` (a18 `digests.py:109`): sorted keys, tight
    separators, UTF-8. The agent's differs only by also escaping non-ASCII, and the
    envelope is ASCII; both digests are over the same bytes."""
    import hashlib

    from dotmac_deploy_agent.canon import canonical_json

    document = make_materials()["authorization_envelope"]
    control = json.dumps(document, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    assert canonical_json(document) == control
    assert envelope_digest(document) == "sha256:" + hashlib.sha256(control).hexdigest()  # type: ignore[arg-type]


def test_the_envelope_digest_is_the_one_control_computes() -> None:
    """Runs where Control a18 or later is importable (hosted CI installs only the
    Starter copy, which predates `authorization.py`, so it skips there)."""
    pytest.importorskip("dotmac_deployment_control.authorization")
    from dotmac_deployment_control.authorization import AuthorizationEnvelopeV2
    from dotmac_deployment_control.digests import AuthorizationEnvelopeDigestV1

    document = make_materials()
    envelope = AuthorizationEnvelopeV2.parse(document["authorization_envelope"])
    assert (
        AuthorizationEnvelopeDigestV1.over_bytes(envelope.canonical_bytes).canonical
        == envelope_digest(document["authorization_envelope"])  # type: ignore[arg-type]
    )
    assert AUTH_KEY_ID == envelope.statement.key_id
