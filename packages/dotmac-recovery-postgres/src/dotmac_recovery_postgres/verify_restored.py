"""Read-only `verify-restored`: is this restored database the bundle's database?

RESTORE-S2D (iv). It runs the SAME catalogue SQL against a named database inside
the serving container, as a read-only session, and hands the result to
Foundation's `verify_recovery` together with the bundle's SOURCE evidence. It
decides nothing itself: zero findings or a list.

It is not a restore tool. It has no code path that writes to a database, and the
session forces `default_transaction_read_only`.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from typing import Any

from dotmac_deployment_foundation.recovery import (
    RecoveryBundleManifestV1,
    verify_recovery,
)

from . import errors
from .age import Age
from .bundle import locate_bundle, read_source_evidence, verify_bundle
from .capture import READ_ONLY_ENV, psql_argv
from .catalog import read_catalog, shape_evidence
from .config import (
    RecoveryConfig,
    require_private_directory,
    require_private_parent,
    require_trusted_file,
    validate_name,
)
from .runtime import ContainerExec, PsqlSession

__all__ = ["VerifyResult", "verify_restored"]


@dataclasses.dataclass(frozen=True, slots=True)
class VerifyResult:
    findings: tuple[str, ...]
    migration_heads: tuple[str, ...]
    baseline_heads: tuple[str, ...]

    @property
    def clean(self) -> bool:
        return not self.findings


def verify_restored(
    config: RecoveryConfig,
    manifest: RecoveryBundleManifestV1,
    *,
    database: str,
    exec_: ContainerExec,
    age: Age,
    isolation: Sequence[Any] = (),
    trusted_uid: int = 0,
) -> VerifyResult:
    # A database name is an argv element, never spliced into SQL, but it must
    # still be a plain name: a leading dash would be read as a psql option.
    validate_name(database, what="database")
    require_private_directory(
        config.bundle_root, trusted_uid=trusted_uid, what="bundle root"
    )
    if config.identity_file is None:
        raise errors.refuse(errors.CONFIG_INVALID, "identity_file is required")
    require_trusted_file(
        config.identity_file,
        trusted_uid=trusted_uid,
        what="identity file",
        private=True,
    )
    require_private_parent(
        config.identity_file, trusted_uid=trusted_uid, what="identity directory"
    )
    location = locate_bundle(config.bundle_root, manifest)
    source = read_source_evidence(verify_bundle(age, config.identity_file, location))
    session = PsqlSession(
        exec_.popen(
            config.serving_container, psql_argv(config, database), env=READ_ONLY_ENV
        )
    )
    try:
        raw = read_catalog(
            session.query,
            version_tables=config.migration_version_tables,
            roles_for_effective=lambda facts: manifest.role_closure,
        )
    finally:
        session.close()
    restored = shape_evidence(
        raw.facts, raw.effective, closure=frozenset(manifest.role_closure)
    ).evidence
    findings = verify_recovery(
        manifest=manifest, source=source, restored=restored, isolation=tuple(isolation)
    )
    return VerifyResult(
        findings=tuple(findings),
        migration_heads=restored.migration_heads,
        baseline_heads=tuple(manifest.migration_heads),
    )
