"""Stable refusal codes for this package.

Every refusal is a Foundation `PreconditionFailed` carrying one of these codes,
so a test (and an operator's log search) reads WHICH refusal fired and never
matches prose. Messages carry names, counts and codes only: no row data, no
credential and no secret value ever reaches an exception string.
"""

from __future__ import annotations

from typing import Final

from dotmac_deployment_foundation.errors import PreconditionFailed

__all__ = [
    "CODES",
    "RecoveryRefused",
    "refuse",
]

# configuration and environment
CONFIG_INVALID: Final = "recovery_postgres.config.invalid"
CONFIG_UNTRUSTED: Final = "recovery_postgres.config.untrusted"
ENVIRONMENT_NOT_DEDICATED: Final = "recovery_postgres.environment.not_dedicated"
TOOL_MISSING: Final = "recovery_postgres.tool.missing"
BUNDLE_ROOT_UNSAFE: Final = "recovery_postgres.bundle_root.unsafe"

# capture preconditions
NOT_QUIESCENT: Final = "recovery_postgres.capture.not_quiescent"
DISK_INSUFFICIENT: Final = "recovery_postgres.capture.disk_insufficient"
SUPERUSER_REFERENCED: Final = "recovery_postgres.capture.superuser_referenced"
TABLESPACE_UNSUPPORTED: Final = "recovery_postgres.capture.tablespace_unsupported"
GLOBALS_UNSUPPORTED: Final = "recovery_postgres.capture.globals_unsupported"
GLOBALS_MISMATCH: Final = "recovery_postgres.capture.globals_mismatch"
IDENTITY_STRIPPED: Final = "recovery_postgres.capture.identity_stripped"
BUNDLE_EXISTS: Final = "recovery_postgres.capture.bundle_exists"
CAPTURE_FAILED: Final = "recovery_postgres.capture.failed"
SQL_FAILED: Final = "recovery_postgres.sql.failed"

# bundle and custody
BUNDLE_ABSENT: Final = "recovery_postgres.bundle.absent"
BUNDLE_TAMPERED: Final = "recovery_postgres.bundle.tampered"
BUNDLE_MANIFEST_MISMATCH: Final = "recovery_postgres.bundle.manifest_mismatch"
BUNDLE_PRODUCT_MISMATCH: Final = "recovery_postgres.bundle.product_mismatch"
CUSTODY_INVALID: Final = "recovery_postgres.custody.invalid"
AGE_FAILED: Final = "recovery_postgres.age.failed"

# effects
OBJECT_NOT_OURS: Final = "recovery_postgres.effects.object_not_ours"
OBJECT_DENIED: Final = "recovery_postgres.effects.object_denied"
IMAGE_ABSENT: Final = "recovery_postgres.effects.image_absent"
MAJOR_MISMATCH: Final = "recovery_postgres.effects.major_mismatch"
TARGET_FAILED: Final = "recovery_postgres.effects.target_failed"
ROLE_AMBIGUOUS: Final = "recovery_postgres.effects.runtime_role_ambiguous"

CODES: Final[frozenset[str]] = frozenset(
    value
    for name, value in tuple(globals().items())
    if name.isupper()
    and isinstance(value, str)
    and value.startswith("recovery_postgres.")
)


class RecoveryRefused(PreconditionFailed):
    """A refusal of this package. Nothing was changed on a serving system."""


def refuse(code: str, message: str) -> RecoveryRefused:
    """Build a refusal. Always `raise refuse(...)` so the call site reads as one."""
    return RecoveryRefused(message, code=code)
