"""AB10-A: the generic host attester and presentation (sweep s2.3, A10-A).

Foundation admits a host for ONE dispatch only with (a) the a2 candidate attestation,
(b) an installed-host attestation with `observation_id == dispatch_id`, signed by the
enrolled per-host attester key (K-att), and (c) a host-admission presentation signed
by the enrolled presentation key (K-pres). Nothing produced (b) and (c) for a
persistent host. This module does, for the dispatch in hand, in two halves:

* `prepare` (before any lease): reads and verifies what is local and static.
  The candidate attestation's signature under the pinned candidate root; the retained
  wheel file's raw-byte sha256 against the installed Foundation's PEP 610 archive
  hash (read from `direct_url.json`, no installed code executed) and against the
  candidate subject; the K-pres seed against its pinned public key; the credentials'
  presence. A host whose Foundation is not the attested candidate is refused here,
  costing nothing.
* `attest` (after the installs, before `executed.record`): renders the
  `TrustedHostAttestation.v2` installed-host document for THIS dispatch, has the
  non-exportable transit key sign it through the sign-only attester AppRole, verifies
  the signature locally against the pinned public key, signs the presentation with
  K-pres and returns the closed `HOST_ADMISSION_MATERIALS` document.

Honest limit (design s2.3): under W-c the agent uid is root-equivalent, so this
attests what the host reports; the value is binding the exact wheel to the exact
dispatch, with an audited signature. Control and Foundation re-verify everything;
`observation_id` joins to the Control-signed dispatch and consume is exactly-once.

The wire forms are Foundation's (`trusted_host_source.py`) and Control's
(`host_admission.py`), restated here because the agent may import neither; a
Starter conformance test replays this module's output through Foundation's
`verify_attestation_pair` and Control's presentation parser where installed.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final, cast

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .attest_sign import TransitSigner
from .attester_config import AttesterConfig
from .canon import canonical_json
from .config import AgentConfig
from .files import ensure_private_dir, write_private
from .foundation_argv import INBOX_NAMES, foundation_inputs
from .refusal import Refusal
from .systemd_creds import read_credential
from .transport import Transport
from .wire import PopSigner
from .wire import b64url_decode as wire_decode

ATTESTATION_SCHEMA: Final = "TrustedHostAttestation.v2"
CANDIDATE_PURPOSE: Final = "dotmac.foundation.candidate-artifact.v2"
INSTALLED_PURPOSE: Final = "dotmac.foundation.installed-host.v2"
CANDIDATE_CUSTODY: Final = "candidate_release_signer"
INSTALLED_CUSTODY: Final = "host_attester"
EXPECTED_PACKAGE: Final = "dotmac-deployment-foundation"
PRESENTATION_SCHEMA: Final = "dotmac.control.host-admission-presentation"
PRESENTATION_PURPOSE: Final = "dotmac.control.host-admission-presentation.v1"
PRESENTATION_AUDIENCE: Final = "dotmac.deployment-control"
MAX_ATTESTATION_BYTES: Final = 64 * 1024
MAX_WHEEL_BYTES: Final = 512 * 1024 * 1024
MIN_REMAINING: Final = timedelta(seconds=60)
_ENVELOPE_FIELDS: Final = frozenset(
    {
        "schema", "purpose", "issuer", "key_id", "algorithm", "public_key_fingerprint",
        "custody_domain", "trust_root_version", "issued_at", "expires_at", "audience",
        "observation_id", "subject", "signature",
    }
)  # fmt: skip
_CANDIDATE_SUBJECT_FIELDS: Final = frozenset(
    {
        "package", "version", "wheel_sha256", "source_revision", "repository",
        "run_id", "artifact_id",
    }
)  # fmt: skip
_UTC: Final = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z")
_REVISION: Final = re.compile(r"[0-9a-f]{40}")
_DIGEST: Final = re.compile(r"sha256:[0-9a-f]{64}")
_HEX64: Final = re.compile(r"[0-9a-f]{64}")
_UUID: Final = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)
_NAME_LINE: Final = re.compile(r"^Name: (\S+)$", re.MULTILINE)
_VERSION_LINE: Final = re.compile(r"^Version: (\S+)$", re.MULTILINE)


def _refused() -> Refusal:
    return Refusal("host_attestation_refused")


@dataclass(frozen=True)
class CandidateEvidence:
    """The verified candidate half. Public values only."""

    envelope: Mapping[str, Any]
    subject: Mapping[str, str]
    subject_digest: str
    wheel_sha256: str
    package: str
    version: str
    #: Secrets and signing handles never reach a repr, a log or an observation.
    k_pres: PopSigner = field(repr=False)
    role_id: str = field(repr=False)
    secret_id: str = field(repr=False)

    def as_details(self) -> dict[str, object]:
        return {
            "package": self.package,
            "version": self.version,
            "wheel_sha256": self.wheel_sha256,
            "candidate_subject_digest": self.subject_digest,
        }


def _instant(value: object) -> datetime:
    if not isinstance(value, str) or not _UTC.fullmatch(value):
        raise _refused()
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        raise _refused() from None


def _format(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_bytes(
    path: Path, *, limit: int, root_uid: int, hash_only: bool = False
) -> tuple[bytes, str]:
    """A regular, non-symlink, root-owned, not g/o-writable file. Returns `(data,
    sha256 hex)`; `hash_only` streams the digest and returns no bytes (the wheel)."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise _refused() from None
    digest = hashlib.sha256()
    chunks: list[bytes] = []
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != root_uid
            or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
            or info.st_size > limit
        ):
            raise _refused()
        total = 0
        while block := stream.read(1024 * 1024):
            total += len(block)
            if total > limit:
                raise _refused()
            digest.update(block)
            if not hash_only:
                chunks.append(block)
    return b"".join(chunks), digest.hexdigest()


def _dist_info(config: AgentConfig, *, root_uid: int) -> Path:
    """The installed Foundation's dist-info in the `foundation_argv` venv."""
    executable = Path(config.foundation_argv[0])
    venv = executable.parent.parent
    found = sorted(
        venv.glob(
            "lib/python3.*/site-packages/dotmac_deployment_foundation-*.dist-info"
        )
    )
    if len(found) != 1:
        raise _refused()
    directory = found[0]
    try:
        info = directory.lstat()
    except OSError:
        raise _refused() from None
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != root_uid
        or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
    ):
        raise _refused()
    return directory


def _installed_artifact(config: AgentConfig, *, root_uid: int) -> tuple[str, str, str]:
    """`(package, version, wheel sha256 hex)` as the installer recorded them (PEP 610),
    read without executing anything from the installed distribution."""
    directory = _dist_info(config, root_uid=root_uid)
    metadata, _ = _safe_bytes(
        directory / "METADATA", limit=256 * 1024, root_uid=root_uid
    )
    record, _ = _safe_bytes(
        directory / "RECORD", limit=4 * 1024 * 1024, root_uid=root_uid
    )
    raw, _ = _safe_bytes(
        directory / "direct_url.json", limit=64 * 1024, root_uid=root_uid
    )
    text = metadata.decode("utf-8", errors="replace")
    name, version = _NAME_LINE.search(text), _VERSION_LINE.search(text)
    if (
        name is None
        or version is None
        or name[1] != EXPECTED_PACKAGE
        or not record.strip()
    ):
        raise _refused()
    try:
        document = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise _refused() from None
    if not isinstance(document, dict) or isinstance(document.get("dir_info"), dict):
        raise _refused()  # a directory or editable install has no artifact digest
    archive = document.get("archive_info")
    if not isinstance(archive, dict):
        raise _refused()
    recorded = ""
    hashes = archive.get("hashes")
    if isinstance(hashes, dict) and isinstance(hashes.get("sha256"), str):
        recorded = hashes["sha256"].strip()
    elif isinstance(archive.get("hash"), str):
        algorithm, _, body = archive["hash"].strip().partition("=")
        recorded = body if algorithm.lower() == "sha256" else ""
    if not _HEX64.fullmatch(recorded):
        raise _refused()
    return name[1], version[1], recorded


def _verify_candidate_signature(
    attester: AttesterConfig, document: Mapping[str, Any]
) -> None:
    key = base64.b64decode(attester.candidate_public_key_base64, validate=True)
    if (
        document["algorithm"] != "ed25519"
        or document["public_key_fingerprint"]
        != "sha256:" + hashlib.sha256(key).hexdigest()
    ):
        raise _refused()
    try:
        signature = base64.b64decode(str(document["signature"]), validate=True)
        if len(signature) != 64:
            raise ValueError
        unsigned = {k: v for k, v in document.items() if k != "signature"}
        Ed25519PublicKey.from_public_bytes(key).verify(
            signature,
            json.dumps(
                unsigned, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode(),
        )
    except (InvalidSignature, ValueError):
        raise _refused() from None


def prepare(
    config: AgentConfig,
    *,
    dispatch_id: str,
    environ: Mapping[str, str],
    now: datetime,
    root_uid: int = 0,
) -> CandidateEvidence | None:
    """Pre-lease, read-only. None when no `[attester]` is configured."""
    attester = config.attester
    if attester is None:
        return None
    # The CP bindings parse `attempt_id` as a UUID: only a UUID dispatch is admissible.
    if not _UUID.fullmatch(dispatch_id):
        raise _refused()
    raw, _ = _safe_bytes(
        attester.candidate_attestation_path,
        limit=MAX_ATTESTATION_BYTES,
        root_uid=root_uid,
    )
    try:
        document = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise _refused() from None
    if (
        not isinstance(document, dict)
        or set(document) != _ENVELOPE_FIELDS
        or not all(
            isinstance(document[k], str) and document[k]
            for k in _ENVELOPE_FIELDS - {"subject"}
        )
        or document["schema"] != ATTESTATION_SCHEMA
        or document["purpose"] != CANDIDATE_PURPOSE
        or document["custody_domain"] != CANDIDATE_CUSTODY
    ):
        raise _refused()
    subject = document["subject"]
    if (
        not isinstance(subject, dict)
        or set(subject) != _CANDIDATE_SUBJECT_FIELDS
        or not all(
            isinstance(v, str) and v and v == v.strip() for v in subject.values()
        )
        or subject["package"] != EXPECTED_PACKAGE
        or not _REVISION.fullmatch(subject["source_revision"])
        or not _DIGEST.fullmatch(subject["wheel_sha256"])
    ):
        raise _refused()
    _verify_candidate_signature(attester, document)
    issued, expires = _instant(document["issued_at"]), _instant(document["expires_at"])
    if not issued <= now < expires:
        raise _refused()

    package, version, recorded = _installed_artifact(config, root_uid=root_uid)
    _, wheel_hex = _safe_bytes(
        attester.retained_wheel,
        limit=MAX_WHEEL_BYTES,
        root_uid=root_uid,
        hash_only=True,
    )
    # Three independent readings of the same artifact must agree: the retained wheel's
    # raw bytes, the installer's recorded archive hash, the candidate subject.
    if not (
        recorded == wheel_hex
        and subject["wheel_sha256"] == "sha256:" + wheel_hex
        and subject["version"] == version
        and subject["package"] == package
    ):
        raise _refused()

    try:
        role_id = (
            read_credential(
                environ, attester.role_id_credential, code="attester_unavailable"
            )
            .decode("utf-8")
            .strip()
        )
        secret_id = (
            read_credential(
                environ, attester.secret_id_credential, code="attester_unavailable"
            )
            .decode("utf-8")
            .strip()
        )
        seed = read_credential(
            environ, attester.presentation_key_credential, code="attester_unavailable"
        )
    except UnicodeDecodeError:
        raise Refusal("attester_unavailable") from None
    if not role_id or not secret_id:
        raise Refusal("attester_unavailable")
    # Q-W3: K-pres is a SEPARATE key from the PoP key, and the attester credentials
    # are not the delivery identity's (purpose separation).
    reserved = {config.pop_key_credential, config.delivery_role_id_credential,
                config.delivery_secret_id_credential}  # fmt: skip
    if (
        len(
            reserved
            & {
                attester.presentation_key_credential,
                attester.role_id_credential,
                attester.secret_id_credential,
            }
        )
        or len(
            {
                attester.presentation_key_credential,
                attester.role_id_credential,
                attester.secret_id_credential,
            }
        )
        != 3
    ):
        raise Refusal("attester_config_invalid", "credential_reuse")
    k_pres = PopSigner.from_seed(attester.presentation_key_id, seed)
    k_pres.check_admissible()
    if k_pres.public_key_b64url != attester.presentation_public_key_b64url:
        raise Refusal("attester_config_invalid")
    # An unreadable PoP key must not silently skip the separation check.
    try:
        pop = PopSigner.from_seed(
            config.credential_id,
            read_credential(environ, config.pop_key_credential, code="config_invalid"),
        )
    except Refusal:
        raise Refusal("config_invalid", "pop_key_unreadable") from None
    if pop.public_key_b64url == k_pres.public_key_b64url:
        raise Refusal("attester_config_invalid", "presentation_key_is_pop_key")
    for root in (attester.public_key_base64, attester.candidate_public_key_base64):
        if base64.b64decode(root, validate=True) == wire_decode(
            k_pres.public_key_b64url
        ):
            raise Refusal("attester_config_invalid", "presentation_key_is_a_root")
    return CandidateEvidence(
        envelope=document,
        subject=subject,
        subject_digest="sha256:" + hashlib.sha256(canonical_json(subject)).hexdigest(),
        wheel_sha256=subject["wheel_sha256"],
        package=package,
        version=version,
        k_pres=k_pres,
        role_id=role_id,
        secret_id=secret_id,
    )


def materials_path(config: AgentConfig) -> Path:
    return Path(dict(config.bindings_env)["HOST_ADMISSION_MATERIALS"])


def owned_path(config: AgentConfig) -> Path | None:
    """`HOST_ADMISSION_MATERIALS` when the agent may write it: inside its own run
    directory's `deploy/`, never in an inbox, never the authorization file. Else None
    (the agent then writes and removes nothing there)."""
    if config.attester is None:
        return None
    path = materials_path(config)
    run_dir = config.run_dir
    if (
        run_dir not in path.parents
        or any(run_dir / n == path or run_dir / n in path.parents for n in INBOX_NAMES)
        or path == foundation_inputs(config).authorization
        or os.path.normpath(path) != str(path)
        or path.parent != config.deploy_run_dir
    ):
        return None
    return path


def check_target(config: AgentConfig) -> None:
    """Refuse (before any lease) an attester host whose admission path is not ours."""
    if config.attester is not None and owned_path(config) is None:
        raise Refusal("attester_config_invalid")


def _installed_document(
    attester: AttesterConfig,
    evidence: CandidateEvidence,
    *,
    dispatch_id: str,
    issued: datetime,
    expires: datetime,
) -> dict[str, Any]:
    subject = {
        "host_identity": attester.host_id,
        "package": evidence.package,
        "version": evidence.version,
        "wheel_sha256": evidence.wheel_sha256,
        "candidate_subject_digest": evidence.subject_digest,
    }
    key = base64.b64decode(attester.public_key_base64, validate=True)
    return {
        "schema": ATTESTATION_SCHEMA,
        "purpose": INSTALLED_PURPOSE,
        "issuer": attester.issuer,
        "key_id": attester.key_id,
        "algorithm": "ed25519",
        "public_key_fingerprint": "sha256:" + hashlib.sha256(key).hexdigest(),
        "custody_domain": INSTALLED_CUSTODY,
        "trust_root_version": attester.trust_root_version,
        "issued_at": _format(issued),
        "expires_at": _format(expires),
        "audience": attester.host_id,
        "observation_id": dispatch_id,
        "subject": subject,
    }


def _digest_of(document: Mapping[str, Any]) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(document)).hexdigest()


@dataclass(frozen=True)
class SignedInstalled:
    """The installed-host attestation for ONE dispatch, signed. Public values only."""

    document: Mapping[str, Any]
    expires_at: datetime


def sign_installed(
    config: AgentConfig,
    evidence: CandidateEvidence,
    *,
    dispatch_id: str,
    authorization_expires_at: datetime,
    now: datetime,
    transport: Transport | None,
    min_remaining_seconds: int | None = None,
) -> SignedInstalled:
    """Sign the installed-host attestation through the transit key. Runs BEFORE the
    lease (review H1): an OpenBao failure then costs nothing."""
    attester = config.attester
    if attester is None or transport is None:
        raise Refusal("attester_unavailable")
    now = now.astimezone(UTC).replace(microsecond=0)
    expires = min(
        now + timedelta(seconds=attester.max_validity_seconds),
        authorization_expires_at.astimezone(UTC),
        _instant(attester.not_after),
    ).replace(microsecond=0)
    floor = max(MIN_REMAINING, timedelta(seconds=min_remaining_seconds or 0))
    if expires - now < floor:  # before any OpenBao call
        raise _refused()
    unsigned = _installed_document(
        attester, evidence, dispatch_id=dispatch_id, issued=now, expires=expires
    )
    signer = TransitSigner(transport, attester, evidence.role_id, evidence.secret_id)
    try:
        signer.login()
        signature = signer.sign(canonical_json(unsigned))
    finally:
        signer.revoke()
    return SignedInstalled({**unsigned, "signature": signature}, expires)


def build_document(
    config: AgentConfig,
    evidence: CandidateEvidence,
    signed: SignedInstalled,
    *,
    dispatch_id: str,
    now: datetime,
) -> bytes:
    """The closed `HOST_ADMISSION_MATERIALS` document with a FRESH K-pres presentation
    (local signature only; no OpenBao). Called as late as possible: the presentation
    lives at most five minutes."""
    attester = config.attester
    if attester is None:
        raise Refusal("attester_unavailable")
    now = now.astimezone(UTC).replace(microsecond=0)
    if signed.expires_at - now < MIN_REMAINING:
        raise _refused()
    installed = dict(signed.document)
    statement = {
        "schema": PRESENTATION_SCHEMA,
        "version": 1,
        "purpose": PRESENTATION_PURPOSE,
        "audience": PRESENTATION_AUDIENCE,
        "presentation_id": secrets.token_hex(16),
        "key_id": attester.presentation_key_id,
        "dispatch_id": dispatch_id,
        "candidate_attestation_envelope_digest": _digest_of(evidence.envelope),
        "installed_attestation_envelope_digest": _digest_of(installed),
        "issued_at": _format(now),
        "expires_at": _format(
            now + timedelta(seconds=attester.presentation_lifetime_seconds)
        ),
    }
    presentation = {
        "statement": statement,
        "signature": evidence.k_pres.sign(canonical_json(statement)),
    }
    document = {
        "attempt_id": dispatch_id,
        "presentation": presentation,
        "candidate": dict(evidence.envelope),
        "installed": installed,
    }
    return cast(
        "bytes", json.dumps(document, sort_keys=True, separators=(",", ":")).encode()
    )


def attest(
    config: AgentConfig,
    evidence: CandidateEvidence,
    *,
    dispatch_id: str,
    authorization_expires_at: datetime,
    now: datetime,
    transport: Transport | None,
) -> bytes:
    """Both halves at once (tests and tools); the launcher splits them."""
    signed = sign_installed(
        config,
        evidence,
        dispatch_id=dispatch_id,
        authorization_expires_at=authorization_expires_at,
        now=now,
        transport=transport,
    )
    return build_document(config, evidence, signed, dispatch_id=dispatch_id, now=now)


def install(config: AgentConfig, document: bytes) -> Path:
    """Write the document atomically, 0400, at `HOST_ADMISSION_MATERIALS`."""
    check_target(config)
    path = owned_path(config)
    if path is None:
        raise Refusal("attester_config_invalid")
    ensure_private_dir(path.parent)
    write_private(path, document, 0o400)
    return path
