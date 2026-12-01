"""AB6-A: verify the attended release drop and install it for Foundation.

(Design f1b527e1, section 3.3.)

Before any lease, transfer, credential mint or `executed.record`, `prepare` checks
three public files that Michael copied into the release inbox
(`<run_dir>/release/`) against values the Control-signed dispatch already carries:

* the release-bound `product.toml`: `sha256 == deploy_binding.product_toml_sha256`;
* the product manifest: `sha256 == [assembly].manifest_digest` inside those bytes;
* the release evidence: Ed25519 under the pinned `platform_release_evidence`
  identity, for this revision and repository, from a non-fork `refs/heads/main` run.

The candidate descriptor is then DERIVED, never read: exactly one value changes,
`[image].reference`, from `<release_repository>@<digest>` to
`<planned_repository>@<digest>`, both taken from the signed plan.

`install` (after `params.env`, before `executed.record`) writes the verified bytes
from memory, atomically, mode 0400, to the paths the root-owned `foundation_argv`
names. The agent is the only writer of those paths. This is a pre-spend check, not
the control: Foundation checks the canonical descriptor digest, the manifest and
the evidence policy again before any mutation.

File names are derived from signed values, never chosen by the drop; nothing else in
the inbox is read.
"""

from __future__ import annotations

import json
import os
import re
import stat
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, cast

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .canon import DIGEST, sha256_hex
from .config import AgentConfig
from .dispatch import read_identity
from .files import ensure_private_dir, write_private
from .foundation_argv import foundation_inputs
from .materials import Materials
from .refusal import Refusal
from .wire import decode_b64url

INBOX_NAME: Final = "release"
EVIDENCE_PURPOSE: Final = "platform_release_evidence"
EVIDENCE_SCHEMA: Final = "ReleaseEvidence.v1"
EVIDENCE_FILE: Final = "release-evidence.json"
MAX_TOML: Final = 256 * 1024
MAX_MANIFEST: Final = 4 * 1024 * 1024
MAX_EVIDENCE: Final = 64 * 1024
_REVISION: Final = re.compile(r"[0-9a-f]{40}")
_ZERO_DIGEST: Final = "sha256:" + "0" * 64
_ENVELOPE_KEYS: Final = frozenset({"document", "signature", "key_id"})
_DOCUMENT_KEYS: Final = frozenset(
    {
        "schema", "conclusion", "head_repository_id", "ref", "repository",
        "repository_id", "revision", "run_id", "workflow",
    }
)  # fmt: skip


@dataclass(frozen=True)
class ReleaseInputs:
    """Verified bytes held in memory; nothing is re-read from the inbox."""

    product_toml_sha256: str
    candidate: bytes
    candidate_sha256: str
    manifest: bytes
    manifest_digest: str
    manifest_path: str
    evidence: bytes
    evidence_revision: str
    evidence_key_id: str

    def as_details(self) -> dict[str, object]:
        """Observation `details.release_inputs` (names and digests only)."""
        return {
            "product_toml_sha256": self.product_toml_sha256,
            "candidate_sha256": self.candidate_sha256,
            "manifest_digest": self.manifest_digest,
            "evidence_revision": self.evidence_revision,
            "evidence_key_id": self.evidence_key_id,
        }


def inbox_dir(config: AgentConfig) -> Path:
    return config.run_dir / INBOX_NAME


def read_inbox_file(directory: Path, name: str, *, limit: int) -> bytes:
    """A regular, non-symlink, agent-owned file of at most `limit` bytes.

    Missing is `release_input_missing` (the operator has not dropped it yet);
    anything else wrong with it is `release_input_unsafe`."""
    path = directory / name
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        raise Refusal("release_input_missing") from None
    except OSError:
        raise Refusal("release_input_unsafe") from None
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
            or info.st_size > limit
        ):
            raise Refusal("release_input_unsafe")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise Refusal("release_input_unsafe")
    return data


def _contained_relative(path: object) -> str:
    if (
        not isinstance(path, str)
        or not path
        or path.startswith("/")
        or "\\" in path
        or "\x00" in path
        or os.path.normpath(path) != path
        or path.split("/")[0] == ".."
        or ".." in path.split("/")
    ):
        raise Refusal("release_input_mismatch", "manifest_path")
    return path


def _table(document: dict[str, Any], name: str) -> dict[str, Any]:
    value = document.get(name)
    if not isinstance(value, dict):
        raise Refusal("release_input_mismatch", name)
    return value


def _primary_row(materials: Materials) -> tuple[str, str]:
    """`(release_ref, planned_ref)` of the plan's primary service."""
    rows = [i for i in materials.images if i.service == materials.primary_service]
    if len(rows) != 1:
        raise Refusal("release_input_mismatch", "primary_image")
    row = rows[0]
    return (
        f"{row.release_repository}@{row.release_digest}",
        f"{row.planned_repository}@{row.planned_digest}",
    )


def _derive(
    text: str, parsed: dict[str, Any], release_ref: str, planned_ref: str
) -> bytes:
    needle = f'"{release_ref}"'
    if text.count(needle) != 1 or release_ref == planned_ref:
        raise Refusal("release_input_derivation_refused")
    derived = text.replace(needle, f'"{planned_ref}"')
    try:
        reparsed = tomllib.loads(derived)
    except tomllib.TOMLDecodeError:
        raise Refusal("release_input_derivation_refused") from None
    try:  # a TOML datetime is not JSON: refused, not a crash (review L4)
        expected = json.loads(json.dumps(parsed))
        expected["image"]["reference"] = planned_ref
        same = json.loads(json.dumps(reparsed)) == expected
    except (TypeError, ValueError):
        raise Refusal("release_input_derivation_refused") from None
    if not same:
        raise Refusal("release_input_derivation_refused")
    return derived.encode("utf-8")


def _verify_evidence(
    config: AgentConfig, raw: bytes, *, revision: str, root_uid: int
) -> tuple[bytes, str]:
    """Pre-spend check of the signed release evidence. Foundation's
    `accept_release_evidence` stays the authority."""
    refused = Refusal("release_evidence_invalid")
    try:
        document = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise refused from None
    if not isinstance(document, dict) or set(document) != {revision}:
        raise refused
    envelope = document[revision]
    if not isinstance(envelope, dict) or set(envelope) != _ENVELOPE_KEYS:
        raise refused
    evidence = envelope["document"]
    if (
        not isinstance(evidence, dict)
        or set(evidence) != _DOCUMENT_KEYS
        or not all(isinstance(v, str) and v for v in evidence.values())
    ):
        raise refused
    identity = read_identity(
        Path(dict(config.bindings_env)["RELEASE_EVIDENCE_VERIFICATION_IDENTITY"]),
        owner_uid=root_uid,
        purpose=EVIDENCE_PURPOSE,
        code="release_evidence_invalid",
    )
    key_id = envelope["key_id"]
    signature = decode_b64url(envelope["signature"], length=64)
    if key_id != identity.key_id or signature is None:
        raise refused
    try:
        Ed25519PublicKey.from_public_bytes(identity.public_key).verify(
            signature,
            json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode(),
        )
    except (InvalidSignature, ValueError):
        raise refused from None
    if (
        evidence["schema"] != EVIDENCE_SCHEMA
        or evidence["revision"] != revision
        or evidence["repository"]
        != dict(config.bindings_env)["RELEASE_EVIDENCE_REPOSITORY"]
        or evidence["repository_id"] != evidence["head_repository_id"]
        or evidence["ref"] != "refs/heads/main"
        or evidence["conclusion"] != "success"
    ):
        raise refused
    verified = json.dumps({revision: envelope}, sort_keys=True, separators=(",", ":"))
    return verified.encode("utf-8"), cast("str", key_id)


def prepare(
    config: AgentConfig, materials: Materials, *, root_uid: int = 0
) -> ReleaseInputs:
    """Read and verify the attended release drop. Writes nothing."""
    inbox = inbox_dir(config)
    ensure_private_dir(inbox)
    if not DIGEST.fullmatch(materials.product_toml_sha256):
        raise Refusal("release_input_mismatch", "product_toml_sha256")
    toml_hex = materials.product_toml_sha256.removeprefix("sha256:")
    raw = read_inbox_file(inbox, f"product-{toml_hex}.toml", limit=MAX_TOML)
    if sha256_hex(raw) != toml_hex:
        raise Refusal("release_input_mismatch", "product_toml_sha256")
    try:
        text = raw.decode("utf-8")
        parsed = tomllib.loads(text)
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        raise Refusal("release_input_mismatch", "product_toml") from None
    release_ref, planned_ref = _primary_row(materials)
    image, assembly = _table(parsed, "image"), _table(parsed, "assembly")
    if image.get("reference") != release_ref:
        raise Refusal("release_input_mismatch", "image_reference")
    revision = image.get("source_revision")
    if (
        not isinstance(revision, str)
        or not _REVISION.fullmatch(revision)
        or revision == "0" * 40
    ):
        raise Refusal("release_input_mismatch", "source_revision")
    manifest_digest = assembly.get("manifest_digest")
    if (
        not isinstance(manifest_digest, str)
        or not DIGEST.fullmatch(manifest_digest)
        or manifest_digest == _ZERO_DIGEST
    ):
        raise Refusal("release_input_mismatch", "manifest_digest")
    manifest_path = _contained_relative(assembly.get("manifest_path"))
    candidate = _derive(text, parsed, release_ref, planned_ref)
    manifest_hex = manifest_digest.removeprefix("sha256:")
    manifest = read_inbox_file(
        inbox, f"manifest-{manifest_hex}.json", limit=MAX_MANIFEST
    )
    if sha256_hex(manifest) != manifest_hex:
        raise Refusal("release_input_mismatch", "manifest_digest")
    evidence_raw = read_inbox_file(
        inbox, f"release-evidence-{revision}.json", limit=MAX_EVIDENCE
    )
    evidence, key_id = _verify_evidence(
        config, evidence_raw, revision=revision, root_uid=root_uid
    )
    inputs = ReleaseInputs(
        product_toml_sha256=materials.product_toml_sha256,
        candidate=candidate,
        candidate_sha256="sha256:" + sha256_hex(candidate),
        manifest=manifest,
        manifest_digest=manifest_digest,
        manifest_path=manifest_path,
        evidence=evidence,
        evidence_revision=revision,
        evidence_key_id=key_id,
    )
    # Read-only: a symlinked or foreign `deploy/` is refused HERE, before any lease.
    for path in install_paths(config, inputs):
        _check_chain(config.deploy_dir, path)
    return inputs


def _check_chain(root: Path, target: Path) -> None:
    _require_real_directory(root)
    current = root
    for part in target.parent.relative_to(root).parts:
        current = current / part
        if not os.path.lexists(current):
            return  # created later, under a parent just proven real and ours
        _require_real_directory(current)
    try:
        if stat.S_ISDIR(target.lstat().st_mode):
            raise Refusal("release_input_unsafe")
    except FileNotFoundError:
        pass
    except OSError:
        raise Refusal("release_input_unsafe") from None


def _require_real_directory(path: Path) -> None:
    """A real directory owned by the agent: never a symlink, never foreign."""
    try:
        info = path.lstat()
    except OSError:
        raise Refusal("release_input_unsafe") from None
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
    ):
        raise Refusal("release_input_unsafe")


def _ensure_chain(root: Path, target: Path) -> None:
    """Every directory from `root` (exclusive) to `target.parent` is real and ours;
    missing ones are created 0755 one level at a time."""
    _require_real_directory(root)
    current = root
    for part in target.parent.relative_to(root).parts:
        current = current / part
        try:
            current.mkdir(mode=0o755)
        except FileExistsError:
            pass
        except OSError:
            raise Refusal("release_input_unsafe") from None
        _require_real_directory(current)


def install_paths(
    config: AgentConfig, inputs: ReleaseInputs
) -> tuple[Path, Path, Path]:
    """`(descriptor, manifest, evidence)` as the root-owned argv names them."""
    descriptor = foundation_inputs(config).descriptor
    manifest = config.deploy_dir / inputs.manifest_path
    evidence = config.deploy_dir / EVIDENCE_FILE
    for path in (descriptor, manifest, evidence):
        if config.deploy_dir not in path.parents:
            raise Refusal("release_input_unsafe")
    if len({descriptor, manifest, evidence}) != 3:
        raise Refusal("release_input_unsafe")
    return descriptor, manifest, evidence


def install(config: AgentConfig, inputs: ReleaseInputs) -> None:
    """Write the verified bytes (from memory) at the argv-named paths, 0400."""
    paths = install_paths(config, inputs)
    for path in paths:  # every directory is proven before the first byte is written
        _ensure_chain(config.deploy_dir, path)
    for path, data in zip(
        paths, (inputs.candidate, inputs.manifest, inputs.evidence), strict=True
    ):
        write_private(path, data, 0o400)
