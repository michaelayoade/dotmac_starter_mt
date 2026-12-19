"""`build_recovery_session(spec, manifest)` for Foundation's `restore-rehearsal`.

Foundation hands this factory a parsed descriptor and a parsed manifest and
nothing else (no path, no option). It therefore:

1. loads the root-owned installation config from its FIXED path;
2. refuses a descriptor for another product than the manifest's;
3. locates the bundle ONLY under the configured root, by manifest digest, and
   refuses a manifest that is not byte-equal to the stored one;
4. hashes every ciphertext against custody, then decrypts every component as a
   stream and re-hashes the plaintext against the manifest;
5. parses the SOURCE `CatalogEvidence` out of the bundle's own components;
6. returns the effects bound to this run's label set and the descriptor's
   digest-pinned image as `product_image`.

Every refusal here happens before a single container exists.
"""

from __future__ import annotations

import secrets
import subprocess  # nosec B404 -- only a type and a default; argv lists
from collections.abc import Callable
from pathlib import Path
from typing import Any

from dotmac_deployment_foundation.recovery import RecoveryBundleManifestV1
from dotmac_deployment_foundation.recovery_execution import RecoverySession

from . import errors
from .age import Age
from .bundle import locate_bundle, read_source_evidence, verify_bundle
from .config import (
    DEFAULT_CONFIG_PATH,
    RecoveryConfig,
    load_config,
    require_private_directory,
    require_private_parent,
    require_trusted_file,
)
from .docker_guard import DockerGuard, Runner, default_runner
from .effects import DockerRecoveryEffects

__all__ = ["build_recovery_session", "session_factory"]


def _runtime_role(spec: Any) -> str:
    database = getattr(spec, "database", None)
    roles = [r for r in getattr(database, "roles", ()) if r.kind == "tenant_app"]
    if len(roles) != 1:
        raise errors.refuse(
            errors.ROLE_AMBIGUOUS,
            "the descriptor must declare exactly one tenant_app role: step 9 "
            "reaches readiness only as that role",
        )
    return str(roles[0].name)


def build_recovery_session(
    spec: Any,
    manifest: RecoveryBundleManifestV1,
    *,
    config: RecoveryConfig | None = None,
    config_path: Path | str = DEFAULT_CONFIG_PATH,
    trusted_uid: int = 0,
    runner: Runner = default_runner,
    run_id: str | None = None,
    age: Age | None = None,
    popen: Callable[..., subprocess.Popen[bytes]] = subprocess.Popen,
) -> RecoverySession:
    cfg = config or load_config(config_path, trusted_uid=trusted_uid)
    declared_product = getattr(spec, "product", None)
    if not declared_product or declared_product != manifest.product:
        raise errors.refuse(
            errors.BUNDLE_PRODUCT_MISMATCH,
            "the descriptor's product is not the bundle's product",
        )
    if not cfg.readiness_command:
        raise errors.refuse(
            errors.CONFIG_INVALID,
            "readiness_command is required: step 9 needs a probe that prints "
            "the database role it connected as",
        )
    if cfg.identity_file is None or not cfg.identity_file.is_file():
        raise errors.refuse(
            errors.CONFIG_INVALID, "identity_file is required and must exist"
        )
    require_trusted_file(
        cfg.identity_file, trusted_uid=trusted_uid, what="identity file", private=True
    )
    require_private_parent(
        cfg.identity_file, trusted_uid=trusted_uid, what="identity directory"
    )
    require_private_directory(
        cfg.bundle_root, trusted_uid=trusted_uid, what="bundle root"
    )
    tool = age or Age(cfg.age_binary)
    location = locate_bundle(cfg.bundle_root, manifest)
    documents = verify_bundle(tool, cfg.identity_file, location)
    evidence = read_source_evidence(documents)
    runtime_role = _runtime_role(spec)
    login_roles = sorted(
        r.name
        for r in evidence.roles
        if r.can_login and r.name in manifest.role_closure
    )
    if runtime_role not in login_roles:
        raise errors.refuse(
            errors.ROLE_AMBIGUOUS,
            "the descriptor's runtime role is not a login role in the bundle",
        )
    docker = _resolve(cfg.docker_binary)
    guard = DockerGuard(
        docker,
        run_id=run_id or secrets.token_hex(6),
        denied=cfg.denied_names,
        runner=runner,
        env_dir=cfg.run_dir / "dotmac-recovery-postgres",
    )
    bundle = location.mapping()
    effects = DockerRecoveryEffects(
        config=cfg,
        guard=guard,
        age=tool,
        spec=spec,
        manifest=manifest,
        location=location,
        bundle=bundle,
        identity_file=cfg.identity_file,
        runtime_role=runtime_role,
        login_roles=login_roles,
        popen=popen,
        trusted_uid=trusted_uid,
    )
    return RecoverySession(
        effects=effects,
        source_evidence=evidence,
        product_image=str(spec.image),
        bundle=bundle,
    )


def _resolve(binary: str) -> str:
    import shutil

    found = shutil.which(binary)
    if found is None:
        raise errors.refuse(errors.TOOL_MISSING, f"{binary!r} is not installed")
    return found


def session_factory(
    **fixed: Any,
) -> Callable[[Any, RecoveryBundleManifestV1], RecoverySession]:
    """A factory with its keyword arguments fixed (tests, in-process embedding)."""

    def factory(spec: Any, manifest: RecoveryBundleManifestV1) -> RecoverySession:
        return build_recovery_session(spec, manifest, **fixed)

    return factory
