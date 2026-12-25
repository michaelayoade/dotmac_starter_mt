"""The on-disk bundle and its custody record.

Layout under the bundle root (root-owned 0700; every file 0600)::

    <root>/<manifest-digest-hex>/
        manifest.json            canonical `PostgresRecoveryBundle.v1` manifest
        custody.json             `RecoveryBundleCustody.v1` (below)
        components/<stem>.age    one age ciphertext per required component

Every ciphertext holds the plaintext whose SHA-256 the manifest names as that
component's digest. The custody record adds what the manifest deliberately does
not carry: the ciphertext digest of each file, the image digests the target must
be built from, the tool versions and the capture time.

The bundle is located ONLY by manifest digest under the configured root. A
manifest that does not equal the stored one is refused: Foundation hands the
session factory a parsed manifest and no path, so equality with the stored
bytes is the check that a hand-edited manifest cannot pass.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, Final

from dotmac_deployment_foundation.recovery import (
    REQUIRED_COMPONENTS,
    BundleComponent,
    CatalogEvidence,
    RecoveryBundleManifestV1,
    load_manifest,
)
from dotmac_deployment_foundation.secrets_guard import require_no_secrets

from . import errors
from .age import Age
from .catalog import COMPONENT_FILES, components_to_evidence

__all__ = [
    "CUSTODY_SCHEMA",
    "BundleLocation",
    "Custody",
    "component_path",
    "load_custody",
    "locate_bundle",
    "read_source_evidence",
    "verify_bundle",
    "write_custody",
]

CUSTODY_SCHEMA: Final = "RecoveryBundleCustody.v1"
_HEX64: Final = re.compile(r"^[0-9a-f]{64}$")
_DIGEST: Final = re.compile(r"^sha256:[0-9a-f]{64}$")


@dataclasses.dataclass(frozen=True, slots=True)
class Custody:
    content: dict[str, Any]

    @property
    def db_image_id(self) -> str:
        return str(self.content["db_image_id"])

    @property
    def source_database(self) -> str:
        return str(self.content["source_database"])

    @property
    def postgres_major(self) -> int:
        return int(self.content["postgres_major"])

    def ciphertext_sha256(self, component: BundleComponent) -> str:
        return str(self.content["ciphertext"][component.value]["sha256"])


@dataclasses.dataclass(frozen=True, slots=True)
class BundleLocation:
    directory: Path
    manifest: RecoveryBundleManifestV1
    custody: Custody

    def mapping(self) -> Mapping[str, Any]:
        """The opaque `RecoverySession.bundle` Foundation passes to the effects."""
        return {
            "directory": str(self.directory),
            "manifest_digest": self.manifest.sha256_digest(),
            "components": {
                component.value: str(component_path(self.directory, component))
                for component in REQUIRED_COMPONENTS
            },
        }


def directory_name(manifest: RecoveryBundleManifestV1) -> str:
    digest = manifest.sha256_digest()
    hexpart = digest.split(":", 1)[1]
    if not _HEX64.fullmatch(hexpart):  # pragma: no cover - Digest guarantees it
        raise errors.refuse(errors.BUNDLE_ABSENT, "manifest digest is malformed")
    return hexpart


def component_path(directory: Path, component: BundleComponent) -> Path:
    return directory / "components" / f"{COMPONENT_FILES[component]}.age"


def write_custody(directory: Path, content: dict[str, Any]) -> None:
    require_no_secrets(content, source="recovery bundle custody record")
    path = directory / "custody.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(
            json.dumps(content, sort_keys=True, indent=2).encode("utf-8") + b"\n"
        )


def load_custody(directory: Path) -> Custody:
    try:
        content = json.loads((directory / "custody.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise errors.refuse(
            errors.CUSTODY_INVALID, "custody record unreadable"
        ) from exc
    if not isinstance(content, dict) or content.get("schema") != CUSTODY_SCHEMA:
        raise errors.refuse(errors.CUSTODY_INVALID, f"expected {CUSTODY_SCHEMA}")
    ciphertext = content.get("ciphertext")
    if not isinstance(ciphertext, dict):
        raise errors.refuse(
            errors.CUSTODY_INVALID, "custody carries no ciphertext table"
        )
    for component in REQUIRED_COMPONENTS:
        entry = ciphertext.get(component.value)
        if not isinstance(entry, dict) or not _HEX64.fullmatch(
            str(entry.get("sha256"))
        ):
            raise errors.refuse(
                errors.CUSTODY_INVALID,
                f"custody has no ciphertext digest for {component.value}",
            )
    if not _DIGEST.fullmatch(str(content.get("db_image_id"))):
        raise errors.refuse(errors.CUSTODY_INVALID, "custody db_image_id is malformed")
    for key in ("source_database", "postgres_major", "manifest_digest"):
        if key not in content:
            raise errors.refuse(errors.CUSTODY_INVALID, f"custody lacks {key}")
    return Custody(content=content)


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def locate_bundle(root: Path, manifest: RecoveryBundleManifestV1) -> BundleLocation:
    """Find the bundle for `manifest` under `root`, or refuse. Hashes ciphertext.

    Refuses: no directory for this digest; a stored manifest that is not the
    given one; a custody record naming another manifest; any ciphertext whose
    SHA-256 differs from custody. Nothing is decrypted here.
    """
    directory = root / directory_name(manifest)
    if directory.is_symlink() or not directory.is_dir():
        raise errors.refuse(
            errors.BUNDLE_ABSENT,
            "no bundle for this manifest digest under the bundle root",
        )
    try:
        stored = load_manifest((directory / "manifest.json").read_bytes())
    except Exception as exc:  # any unreadable or unparsable manifest is a refusal
        raise errors.refuse(
            errors.BUNDLE_MANIFEST_MISMATCH, "stored manifest unreadable"
        ) from exc
    if stored.canonical_bytes() != manifest.canonical_bytes():
        raise errors.refuse(
            errors.BUNDLE_MANIFEST_MISMATCH,
            "the manifest handed to the rehearsal is not the stored manifest",
        )
    custody = load_custody(directory)
    if custody.content["manifest_digest"] != manifest.sha256_digest():
        raise errors.refuse(
            errors.CUSTODY_INVALID, "the custody record names a different manifest"
        )
    for component in REQUIRED_COMPONENTS:
        path = component_path(directory, component)
        if path.is_symlink() or not path.is_file():
            raise errors.refuse(
                errors.BUNDLE_TAMPERED, f"ciphertext for {component.value} is missing"
            )
        if _file_sha256(path) != custody.ciphertext_sha256(component):
            raise errors.refuse(
                errors.BUNDLE_TAMPERED,
                f"ciphertext for {component.value} differs from the custody record",
            )
    return BundleLocation(directory=directory, manifest=manifest, custody=custody)


def iter_plaintext(
    age: Age, identity: Path, location: BundleLocation, component: BundleComponent
) -> Iterator[bytes]:
    yield from age.decrypt_chunks(
        identity, component_path(location.directory, component)
    )


def verify_bundle(
    age: Age, identity: Path, location: BundleLocation
) -> dict[BundleComponent, bytes]:
    """Decrypt every component as a stream, re-hash against the manifest.

    Returns the small JSON/SQL components (the dump is hashed and discarded; the
    restore streams it again). A mismatch on ANY component refuses: this runs
    before a rehearsal creates its first container.
    """
    kept: dict[BundleComponent, bytes] = {}
    for component in REQUIRED_COMPONENTS:
        digest = hashlib.sha256()
        chunks: list[bytes] = []
        for chunk in iter_plaintext(age, identity, location, component):
            digest.update(chunk)
            if component is not BundleComponent.DATABASE_DUMP:
                chunks.append(chunk)
        expected = location.manifest.component_digest(component)
        if f"sha256:{digest.hexdigest()}" != str(expected):
            raise errors.refuse(
                errors.BUNDLE_TAMPERED,
                f"plaintext of {component.value} does not match the manifest digest",
            )
        if component is not BundleComponent.DATABASE_DUMP:
            kept[component] = b"".join(chunks)
    return kept


def read_source_evidence(documents: Mapping[BundleComponent, bytes]) -> CatalogEvidence:
    return components_to_evidence(documents)
