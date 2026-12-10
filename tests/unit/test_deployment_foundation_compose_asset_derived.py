"""AB5-F: the opt-in `compose_asset = "derived"` Compose asset (ADR-0070, 2026-11-30).

Design 7d29690f; Q-AB5-1 (derived, opt-in), W-AB5-1 (opted-in descriptors skip the
independently produced retained file, forward deploys only), Q-AB5-2 (no new plan
field). Descriptors WITHOUT the key must behave exactly as before, so most of this
file proves the old behaviour is unchanged.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from dotmac_deployment_foundation.document import build_canonical_document
from dotmac_deployment_foundation.engine.plan import build_plan
from dotmac_deployment_foundation.engine.run import CommandResult
from dotmac_deployment_foundation.errors import PreconditionFailed, SpecError
from dotmac_deployment_foundation.providers.compose_host import ComposeHostEffects
from dotmac_deployment_foundation.render.compose import (
    render_compose,
    render_compose_digest,
)
from dotmac_deployment_foundation.spec import ProductDeploymentSpec

from tests.unit import test_deployment_foundation_compose_host as host_fixture
from tests.unit import test_deployment_foundation_compose_topology as topo

_IMAGE = topo._IMAGE
_OPT_IN = topo.DESCRIPTOR.replace(
    "[compose_topology]\n", '[compose_topology]\ncompose_asset = "derived"\n', 1
)


def _derived() -> ProductDeploymentSpec:
    return ProductDeploymentSpec.loads(_OPT_IN)


def _plan_fingerprint(spec: ProductDeploymentSpec) -> str:
    steps = [(s.kind.value, s.target, s.phase.value) for s in build_plan(spec).steps]
    return hashlib.sha256(repr(steps).encode()).hexdigest()


# ── digest stability: descriptors without the key are byte-identical ────────
# The expected values were taken from the integration tip 20e14366, before any
# AB5-F change, over the existing v1 (compose_host) and v3 (compose_topology)
# fixtures.

_BASELINE = {
    "v3": (
        topo.DESCRIPTOR,
        "2bc2ef18d828d6efe55b9d0a23ea514e70f895d676131311c2592962016b033d",
        "9524143e164a370d12ed783ae9e134e36b1e59b302de2ad7b596799645e144fd",
        "sha256:1e01df7f7bf39378a9f5664ff4128662041ff759ce9fe03cc98a9412ff913af7",
    ),
    "v1": (
        host_fixture.DESCRIPTOR,
        "7bdb51f2359ded23383b3463b7eec9410c2ce5af43ac9584b062575fb5fdf035",
        "2033026e69345b8c6ef8d3dc947bde67eb4fbb19dcd5860e4a4cab07908c0e53",
        "sha256:e09711afedcc7cf6696b0421875efdbfad147558b37a5058b5d1101e01178510",
    ),
}


#: The pins above were taken when the package declared `0.4.0a1`, and the
#: canonical bytes embed `foundation_version`. They are NOT edited: the current
#: output is normalised back to that one field (and the descriptor digest the
#: rendered Compose carries is mapped back with it) before it is compared.
_PINNED_FOUNDATION_VERSION = "0.4.0a1"


def _as_pinned(spec: ProductDeploymentSpec) -> tuple[str, str, str]:
    """(canonical sha256, rendered Compose sha256) of the current output with
    exactly the `foundation_version` field restored to the pinned value, plus
    the current canonical sha256 for the self-consistency check."""
    from dotmac_deployment_foundation.version import VERSION

    current = build_canonical_document(spec).canonical_bytes()
    field = f'"foundation_version":"{VERSION}"'.encode()
    assert current.count(field) == 1
    pinned = current.replace(
        field, f'"foundation_version":"{_PINNED_FOUNDATION_VERSION}"'.encode()
    )
    current_digest = hashlib.sha256(current).hexdigest()
    pinned_digest = hashlib.sha256(pinned).hexdigest()
    compose = (
        render_compose(spec)
        .encode()
        .replace(current_digest.encode(), pinned_digest.encode())
    )
    return pinned_digest, hashlib.sha256(compose).hexdigest(), current_digest


@pytest.mark.parametrize("name", sorted(_BASELINE))
def test_digest_stability_existing_fixture_digests_and_plan_steps_unchanged(
    name: str,
) -> None:
    text, canonical, steps, render = _BASELINE[name]
    spec = ProductDeploymentSpec.loads(text)
    document = build_canonical_document(spec)
    pinned_digest, pinned_render, current_digest = _as_pinned(spec)
    assert document.sha256_digest() == "sha256:" + current_digest
    assert pinned_digest == canonical
    assert _plan_fingerprint(spec) == steps
    assert "sha256:" + pinned_render == render
    assert render_compose_digest(spec) != render


def test_digest_stability_absent_key_is_omitted_from_canonical_bytes() -> None:
    plain = build_canonical_document(ProductDeploymentSpec.loads(topo.DESCRIPTOR))
    assert b"compose_asset" not in plain.canonical_bytes()
    assert topo._parse().compose_topology.compose_asset is None  # type: ignore[union-attr]
    opted = build_canonical_document(_derived())
    assert b"compose_asset" in opted.canonical_bytes()
    assert opted.sha256_digest() != plain.sha256_digest()


def test_digest_stability_opt_in_changes_no_plan_step() -> None:
    assert _plan_fingerprint(_derived()) == _BASELINE["v3"][2]


# ── parsing ─────────────────────────────────────────────────────────────────


def test_parse_accepts_only_derived() -> None:
    assert _derived().compose_topology.compose_asset == "derived"  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "value",
    ['"retained"', '""', '"Derived"', '"derived "', "true", "1", '["derived"]'],
)
def test_parse_refuses_every_other_value(value: str) -> None:
    text = topo.DESCRIPTOR.replace(
        "[compose_topology]\n", f"[compose_topology]\ncompose_asset = {value}\n", 1
    )
    with pytest.raises(SpecError):
        ProductDeploymentSpec.loads(text)


def test_parse_unknown_value_names_the_stable_code() -> None:
    text = topo.DESCRIPTOR.replace(
        "[compose_topology]\n", '[compose_topology]\ncompose_asset = "retained"\n', 1
    )
    with pytest.raises(SpecError, match=r"compose_asset_unknown"):
        ProductDeploymentSpec.loads(text)


# ── behaviour without the key is unchanged ──────────────────────────────────


def test_without_the_key_a_retained_asset_is_still_required(tmp_path: Path) -> None:
    with pytest.raises(SpecError, match="retained Compose asset"):
        ComposeHostEffects(topo._parse(), tmp_path)


def test_without_the_key_a_supplied_tampered_asset_is_still_refused(
    tmp_path: Path,
) -> None:
    topo._staged_host(tmp_path)
    assets = topo._retained_asset(tmp_path)
    assets[_IMAGE].path.write_text("services: {}\n")
    effects = ComposeHostEffects(
        topo._parse(), tmp_path, retained_compose_assets=assets
    )
    with pytest.raises(PreconditionFailed, match="differ from supplied digest"):
        effects.run_support_job("manifest-init", timeout_seconds=120, image=_IMAGE)


# ── opt-in behaviour ────────────────────────────────────────────────────────


def _recording_runner(
    calls: list[list[str]], seen: list[bytes], heads: str = ""
) -> object:
    def runner(argv: list[str], **kwargs: object) -> CommandResult:
        calls.append(argv)
        if "-f" in argv:
            path = Path(argv[argv.index("-f") + 1])
            if path.exists():
                seen.append(path.read_bytes())
        return CommandResult(0, heads, "")

    return runner


def test_opt_in_constructs_without_an_asset(tmp_path: Path) -> None:
    effects = ComposeHostEffects(_derived(), tmp_path)
    assert effects._derived_compose_digest == render_compose_digest(_derived())


def test_opt_in_switch_installs_exactly_the_render_with_mode_0600(
    tmp_path: Path,
) -> None:
    topo._staged_host(tmp_path)
    calls: list[list[str]] = []
    seen: list[bytes] = []
    effects = ComposeHostEffects(
        _derived(),
        tmp_path,
        runner=_recording_runner(calls, seen),  # type: ignore[arg-type]
    )
    effects.switch(timeout_seconds=120, image=_IMAGE)
    target = tmp_path / "docker-compose.yml"
    assert target.read_bytes() == render_compose(_derived()).encode("utf-8")
    assert (target.stat().st_mode & 0o777) == 0o600


def test_opt_in_candidate_operations_run_on_the_rendered_bytes(tmp_path: Path) -> None:
    topo._staged_host(tmp_path)
    heads = list(_derived().migration.expected_heads)  # type: ignore[union-attr]
    calls: list[list[str]] = []
    seen: list[bytes] = []
    effects = ComposeHostEffects(
        _derived(),
        tmp_path,
        runner=_recording_runner(calls, seen, "\n".join(heads) + "\n"),  # type: ignore[arg-type]
    )
    assert effects.run_migration_command(
        ["dotmac-platform", "admin", "migrate"], timeout_seconds=120, image=_IMAGE
    ).ok
    assert effects.migration_heads(image=_IMAGE) == heads
    effects.run_support_job("manifest-init", timeout_seconds=120, image=_IMAGE)
    expected = render_compose(_derived()).encode("utf-8")
    assert seen and all(blob == expected for blob in seen)
    assert not list(tmp_path.glob(".foundation-candidate-*"))


def test_opt_in_never_uses_a_planted_host_compose_file(tmp_path: Path) -> None:
    topo._staged_host(tmp_path)
    planted = tmp_path / "docker-compose.yml"
    planted.write_text("services: {hostile: {image: evil}}\n")
    calls: list[list[str]] = []
    seen: list[bytes] = []
    effects = ComposeHostEffects(
        _derived(),
        tmp_path,
        runner=_recording_runner(calls, seen, "\n"),  # type: ignore[arg-type]
    )
    effects.run_migration_command(["x"], timeout_seconds=120, image=_IMAGE)
    effects.migration_heads(image=_IMAGE)
    assert seen
    assert all(b"hostile" not in blob for blob in seen)
    assert all(argv[argv.index("-f") + 1] != str(planted) for argv in calls)


def test_opt_in_reads_nothing_from_disk_or_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    topo._staged_host(tmp_path)
    effects = ComposeHostEffects(_derived(), tmp_path)
    reads: list[object] = []
    original = Path.read_bytes

    def spy(self: Path) -> bytes:
        reads.append(self)
        return original(self)

    monkeypatch.setattr(Path, "read_bytes", spy)
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: reads.append(self))
    path, text = effects._retained_v3_compose(_IMAGE)
    assert reads == []
    assert path == tmp_path / "docker-compose.yml"
    assert text == render_compose(_derived())


def test_opt_in_supplied_asset_wins_and_is_still_byte_checked(tmp_path: Path) -> None:
    topo._staged_host(tmp_path)
    assets = topo._retained_asset(tmp_path)
    assets[_IMAGE].path.write_text("services: {}\n")
    effects = ComposeHostEffects(_derived(), tmp_path, retained_compose_assets=assets)
    with pytest.raises(PreconditionFailed, match="differ from supplied digest"):
        effects.run_support_job("manifest-init", timeout_seconds=120, image=_IMAGE)


def test_opt_in_rollback_is_still_refused(tmp_path: Path) -> None:
    topo._staged_host(tmp_path)
    effects = ComposeHostEffects(_derived(), tmp_path)
    with pytest.raises(PreconditionFailed, match="separately authorized"):
        effects.switch(timeout_seconds=120, image=topo._POSTGRES)
    with pytest.raises(PreconditionFailed, match="separately authorized"):
        effects.run_support_job(
            "manifest-init", timeout_seconds=120, image=topo._POSTGRES
        )


def test_opt_in_handwritten_host_compose_mode_is_still_refused(
    tmp_path: Path,
) -> None:
    with pytest.raises(SpecError, match="Foundation-managed Compose asset"):
        ComposeHostEffects(_derived(), tmp_path, manage_compose_file=False)


def test_opt_in_mutated_renderer_state_is_refused_by_the_digest_recheck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dotmac_deployment_foundation.providers import compose_host

    topo._staged_host(tmp_path)
    effects = ComposeHostEffects(_derived(), tmp_path)
    real = render_compose

    def leaky(spec: ProductDeploymentSpec, **kwargs: object) -> str:
        return real(spec, **kwargs).replace(_IMAGE, topo._POSTGRES)  # type: ignore[arg-type]

    monkeypatch.setattr(compose_host, "render_compose", leaky)
    with pytest.raises(PreconditionFailed, match="differ from the validated"):
        effects._retained_v3_compose(_IMAGE)
    with pytest.raises(PreconditionFailed, match="differ from the validated"):
        effects.switch(timeout_seconds=120, image=_IMAGE)
