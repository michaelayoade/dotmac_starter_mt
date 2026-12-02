"""AB6-A: the attended release drop is verified before any lease and installed for
Foundation (design f1b527e1 s3.3, s6).

Every refusal below asserts `assert_nothing_spent`: no lease, transfer, mint,
executed.record, runner start or installed file. Throwaway keys, documentation
ranges only.
"""

from __future__ import annotations

import json
import os
import stat
import tomllib
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from dotmac_deploy_agent import release_inputs
from dotmac_deploy_agent.refusal import Refusal
from dotmac_deploy_agent.wire import encode_b64url

from tests.unit.deploy_agent_support import (
    EVIDENCE_KEY_ID,
    EVIDENCE_REPOSITORY,
    MANIFEST_BYTES,
    MANIFEST_DIGEST,
    REVISION,
    Rig,
    assert_nothing_spent,
    base_images,
    bound_toml,
    make_materials,
    make_rig,
    release_ref_of,
    signed_evidence,
    stage_release_drop,
)

PLANNED = "127.0.0.1:5000/org/app@sha256:" + "a" * 64


def rig_without_drop(tmp_path: Path) -> Rig:
    rig = make_rig(tmp_path, stage_release=False)
    rig.cp.materials = make_materials()
    return rig


def drop(rig: Rig, **kw: object) -> None:
    assert rig.cp.materials is not None
    stage_release_drop(rig.config, rig.cp.materials, **kw)


def run(rig: Rig) -> tuple[str, str | None]:
    result = rig.launcher.run_once()
    return result.outcome, result.reason


def refused_with(rig: Rig, code: str) -> None:
    assert run(rig) == ("refused", code)
    assert_nothing_spent(rig)


def release_dir(rig: Rig) -> Path:
    return rig.config.run_dir / "release"


def toml_name(rig: Rig) -> str:
    assert rig.cp.materials is not None
    binding = rig.cp.materials["plan_snapshot"]["deploy_binding"]  # type: ignore[index]
    return f"product-{binding['product_toml_sha256'].removeprefix('sha256:')}.toml"


def test_a_good_drop_installs_three_files_and_the_candidate_differs_in_one_value(
    tmp_path: Path,
) -> None:
    rig = rig_without_drop(tmp_path)
    drop(rig)
    assert run(rig) == ("completed", None)
    descriptor = rig.config.deploy_dir / "deploy/product.toml"
    manifest = rig.config.deploy_dir / "deploy/product-manifest.json"
    evidence = rig.config.deploy_dir / "release-evidence.json"
    for path in (descriptor, manifest, evidence):
        assert stat.S_IMODE(path.stat().st_mode) == 0o400
    assert manifest.read_bytes() == MANIFEST_BYTES
    bound = tomllib.loads(bound_toml(release_ref_of(base_images())))
    candidate = tomllib.loads(descriptor.read_text())
    assert candidate["image"]["reference"] == PLANNED
    bound["image"]["reference"] = PLANNED
    assert candidate == bound
    assert list(json.loads(evidence.read_text())) == [REVISION]
    details = rig.cp.observations[-1]["details"]["release_inputs"]
    assert details["evidence_key_id"] == EVIDENCE_KEY_ID
    assert details["manifest_digest"] == MANIFEST_DIGEST


def test_a_hostile_preexisting_descriptor_is_replaced_and_never_read(
    tmp_path: Path,
) -> None:
    rig = rig_without_drop(tmp_path)
    drop(rig)
    hostile = rig.config.deploy_dir / "deploy/product.toml"
    hostile.parent.mkdir()
    hostile.write_text(
        '[image]\nreference = "evil.invalid/x@sha256:' + "f" * 64 + '"\n'
    )
    assert run(rig) == ("completed", None)
    assert "evil.invalid" not in hostile.read_text()


def test_a_hostile_symlink_at_the_descriptor_is_replaced_not_followed(
    tmp_path: Path,
) -> None:
    rig = rig_without_drop(tmp_path)
    drop(rig)
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    link = rig.config.deploy_dir / "deploy/product.toml"
    link.parent.mkdir()
    link.symlink_to(victim)
    assert run(rig) == ("completed", None)
    assert victim.read_text() == "keep"
    assert not link.is_symlink()


@pytest.mark.parametrize("name", ["toml", "manifest", "evidence"])
def test_a_missing_file_is_refused(tmp_path: Path, name: str) -> None:
    rig = rig_without_drop(tmp_path)
    drop(rig)
    victim = {
        "toml": toml_name(rig),
        "manifest": f"manifest-{MANIFEST_DIGEST.removeprefix('sha256:')}.json",
        "evidence": f"release-evidence-{REVISION}.json",
    }[name]
    (release_dir(rig) / victim).unlink()
    refused_with(rig, "release_input_missing")


def test_no_drop_at_all_is_refused(tmp_path: Path) -> None:
    refused_with(rig_without_drop(tmp_path), "release_input_missing")


def test_a_symlink_in_the_inbox_is_refused(tmp_path: Path) -> None:
    rig = rig_without_drop(tmp_path)
    drop(rig)
    real = tmp_path / "elsewhere.toml"
    path = release_dir(rig) / toml_name(rig)
    real.write_bytes(path.read_bytes())
    path.unlink()
    path.symlink_to(real)
    refused_with(rig, "release_input_unsafe")


def test_a_fifo_in_the_inbox_is_refused_without_blocking(tmp_path: Path) -> None:
    rig = rig_without_drop(tmp_path)
    drop(rig)
    path = release_dir(rig) / toml_name(rig)
    path.unlink()
    os.mkfifo(path)
    refused_with(rig, "release_input_unsafe")


def test_a_group_writable_file_is_refused(tmp_path: Path) -> None:
    rig = rig_without_drop(tmp_path)
    drop(rig)
    (release_dir(rig) / toml_name(rig)).chmod(0o660)
    refused_with(rig, "release_input_unsafe")


def test_a_foreign_owned_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = rig_without_drop(tmp_path)
    drop(rig)
    monkeypatch.setattr(release_inputs.os, "geteuid", lambda: os.getuid() + 12345)
    with pytest.raises(Refusal) as caught:
        release_inputs.read_inbox_file(
            release_dir(rig), toml_name(rig), limit=release_inputs.MAX_TOML
        )
    assert caught.value.code == "release_input_unsafe"


def test_an_oversize_file_is_refused(tmp_path: Path) -> None:
    rig = rig_without_drop(tmp_path)
    drop(rig, toml=bound_toml(release_ref_of(base_images())) + "#" * 300_000)
    refused_with(rig, "release_input_unsafe")


def test_a_toml_whose_sha_is_not_the_signed_one_is_refused(tmp_path: Path) -> None:
    rig = rig_without_drop(tmp_path)
    drop(rig, toml=bound_toml(release_ref_of(base_images()), extra="# edited\n"))
    refused_with(rig, "release_input_mismatch")


def swapped(text_edit) -> tuple[str, str]:  # type: ignore[no-untyped-def]
    """Return a `product.toml` text and re-sign the plan's sha over it."""
    text = text_edit(bound_toml(release_ref_of(base_images())))
    return text, "sha256:" + __import__("hashlib").sha256(text.encode()).hexdigest()


def with_toml(tmp_path: Path, text: str) -> Rig:
    """A plan that signs THIS toml's sha (so only the content checks can refuse)."""
    import hashlib

    rig = make_rig(tmp_path, stage_release=False)
    rig.cp.materials = make_materials(
        product_toml_sha256="sha256:" + hashlib.sha256(text.encode()).hexdigest()
    )
    drop(rig, toml=text)
    return rig


@pytest.mark.parametrize(
    ("edit", "code"),
    [
        (
            lambda t: t.replace(
                release_ref_of(base_images()), "other.invalid/x@sha256:" + "9" * 64
            ),
            "release_input_mismatch",
        ),
        (lambda t: t.replace(REVISION, "0" * 40), "release_input_mismatch"),
        (lambda t: t.replace(REVISION, "AB" * 20), "release_input_mismatch"),
        (
            lambda t: t.replace(MANIFEST_DIGEST, "sha256:" + "0" * 64),
            "release_input_mismatch",
        ),
        (
            lambda t: t.replace('"deploy/product-manifest.json"', '"/etc/passwd"'),
            "release_input_mismatch",
        ),
        (
            lambda t: t.replace('"deploy/product-manifest.json"', '"../escape.json"'),
            "release_input_mismatch",
        ),
        (
            lambda t: t.replace(
                '"deploy/product-manifest.json"', '"a/../../escape.json"'
            ),
            "release_input_mismatch",
        ),
        (
            lambda t: t.replace('"deploy/product-manifest.json"', '"a\\\\b.json"'),
            "release_input_mismatch",
        ),
        (
            lambda t: t + '# "' + release_ref_of(base_images()) + '"\n',
            "release_input_derivation_refused",
        ),
        (
            lambda t: t + '[extra]\nagain = "' + release_ref_of(base_images()) + '"\n',
            "release_input_derivation_refused",
        ),
        (lambda t: "not = toml = at all", "release_input_mismatch"),
    ],
)
def test_content_refusals(tmp_path: Path, edit, code) -> None:  # type: ignore[no-untyped-def]
    text = edit(bound_toml(release_ref_of(base_images())))
    refused_with(with_toml(tmp_path, text), code)


def test_a_reference_in_single_quotes_is_not_derived(tmp_path: Path) -> None:
    ref = release_ref_of(base_images())
    text = bound_toml(ref).replace(f'"{ref}"', f"'{ref}'")
    refused_with(with_toml(tmp_path, text), "release_input_derivation_refused")


def test_a_manifest_that_is_not_the_bound_digest_is_refused(tmp_path: Path) -> None:
    rig = rig_without_drop(tmp_path)
    drop(rig)
    path = release_dir(rig) / f"manifest-{MANIFEST_DIGEST.removeprefix('sha256:')}.json"
    path.chmod(0o600)
    path.write_bytes(b"{}")
    path.chmod(0o400)
    refused_with(rig, "release_input_mismatch")


def evidence_rig(tmp_path: Path, evidence: bytes) -> Rig:
    rig = rig_without_drop(tmp_path)
    drop(rig, evidence=evidence)
    return rig


@pytest.mark.parametrize(
    "overrides",
    [
        {"repository": "someone/else"},
        {"ref": "refs/heads/feature"},
        {"conclusion": "failure"},
        {"head_repository_id": "2"},  # a fork
        {"schema": "ReleaseEvidence.v2"},
    ],
)
def test_evidence_facts_that_are_not_ours_are_refused(
    tmp_path: Path, overrides: dict[str, object]
) -> None:
    refused_with(
        evidence_rig(tmp_path, signed_evidence(**overrides)), "release_evidence_invalid"
    )


def test_evidence_for_another_revision_is_refused(tmp_path: Path) -> None:
    other = "cd" * 20
    # signed correctly, but it names a revision the bound toml does not
    rig = rig_without_drop(tmp_path)
    drop(rig, evidence=signed_evidence(revision=other))
    # the inbox file for THIS revision holds the other revision's envelope
    path = release_dir(rig) / f"release-evidence-{REVISION}.json"
    path.chmod(0o600)
    path.write_bytes(signed_evidence(revision=other))
    path.chmod(0o400)
    refused_with(rig, "release_evidence_invalid")


def test_a_bad_signature_is_refused(tmp_path: Path) -> None:
    document = json.loads(signed_evidence())
    document[REVISION]["signature"] = encode_b64url(b"x" * 64)
    refused_with(
        evidence_rig(tmp_path, json.dumps(document).encode()),
        "release_evidence_invalid",
    )


def test_a_signature_by_another_key_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tests.unit.deploy_agent_support as support

    rig = rig_without_drop(tmp_path)  # the pinned identity is the real evidence key
    monkeypatch.setattr(support, "EVIDENCE_KEY", Ed25519PrivateKey.generate())
    drop(rig, evidence=signed_evidence())
    refused_with(rig, "release_evidence_invalid")


def test_an_unpinned_key_id_is_refused(tmp_path: Path) -> None:
    document = json.loads(signed_evidence())
    document[REVISION]["key_id"] = "someone-elses-key"
    refused_with(
        evidence_rig(tmp_path, json.dumps(document).encode()),
        "release_evidence_invalid",
    )


def test_an_extra_field_is_refused(tmp_path: Path) -> None:
    envelope = json.loads(signed_evidence())
    envelope[REVISION]["document"]["extra"] = "x"
    refused_with(
        evidence_rig(tmp_path, json.dumps(envelope).encode()),
        "release_evidence_invalid",
    )
    envelope = json.loads(signed_evidence())
    envelope[REVISION]["unexpected"] = "x"
    rig = evidence_rig(tmp_path / "second", json.dumps(envelope).encode())
    refused_with(rig, "release_evidence_invalid")


def test_two_keys_or_garbage_in_the_evidence_file_are_refused(tmp_path: Path) -> None:
    document = json.loads(signed_evidence())
    document["cd" * 20] = document[REVISION]
    refused_with(
        evidence_rig(tmp_path, json.dumps(document).encode()),
        "release_evidence_invalid",
    )
    refused_with(evidence_rig(tmp_path / "b", b"not json"), "release_evidence_invalid")


def test_the_evidence_identity_must_declare_the_release_evidence_purpose(
    tmp_path: Path,
) -> None:
    rig = rig_without_drop(tmp_path)
    drop(rig)
    path = Path(dict(rig.config.bindings_env)["RELEASE_EVIDENCE_VERIFICATION_IDENTITY"])
    document = json.loads(path.read_text())
    document["purpose"] = "deployment_dispatch"
    path.write_text(json.dumps(document))
    refused_with(rig, "release_evidence_invalid")


@pytest.mark.parametrize("target", ["deploy", "deploy/product-manifest.json"])
def test_a_symlinked_deploy_subdirectory_is_refused_before_the_lease(
    tmp_path: Path, target: str
) -> None:
    rig = rig_without_drop(tmp_path)
    drop(rig)
    outside = tmp_path / "outside"
    outside.mkdir()
    link = rig.config.deploy_dir / "deploy"
    link.symlink_to(outside)
    if target != "deploy":
        link.unlink()
        link.mkdir()
        (link / "product-manifest.json").mkdir()  # a directory where a file belongs
    assert run(rig) == ("refused", "release_input_unsafe")
    assert list(outside.iterdir()) == []
    assert not any(e == "lease/acquire" for e, _ in rig.cp.lease_log)
    assert rig.transfer.calls == [] and not rig.launcher.executed.seen("dispatch-1")


def test_a_refused_drop_is_retried_clean_once_the_drop_is_fixed(tmp_path: Path) -> None:
    rig = rig_without_drop(tmp_path)
    assert run(rig) == ("refused", "release_input_missing")
    drop(rig)
    assert run(rig) == ("completed", None)


def test_the_run_job_path_is_covered(tmp_path: Path) -> None:
    from tests.unit.test_deploy_agent_jobs import job_rig, mint_bodies

    rig = job_rig(tmp_path)
    rig.cp.stage = None
    assert run(rig) == ("refused", "release_input_missing")
    assert rig.runner.specs == [] and mint_bodies(rig) == []
    assert not any(e == "lease/acquire" for e, _ in rig.cp.lease_log)
    assert not rig.launcher.executed.seen("dispatch-1")


def test_the_agent_and_foundation_canonical_evidence_bytes_agree() -> None:
    from dotmac_deploy_agent.canon import canonical_json

    pytest.importorskip("dotmac_deployment_foundation")
    from dotmac_deployment_foundation.evidence import ReleaseEvidenceV1

    document = {
        "schema": "ReleaseEvidence.v1", "conclusion": "success",
        "head_repository_id": "1", "ref": "refs/heads/main",
        "repository": EVIDENCE_REPOSITORY, "repository_id": "1",
        "revision": REVISION, "run_id": "99", "workflow": "image.yml",
    }  # fmt: skip
    assert (
        canonical_json(document)
        == ReleaseEvidenceV1.from_document(document).canonical_bytes()
    )


def test_a_toml_datetime_is_a_refusal_not_a_crash(tmp_path: Path) -> None:
    """Review L4: `tomllib` yields datetimes that `json.dumps` cannot encode."""
    text = bound_toml(
        release_ref_of(base_images()), extra="released = 2027-01-06T12:00:00Z\n"
    )
    refused_with(with_toml(tmp_path, text), "release_input_derivation_refused")
