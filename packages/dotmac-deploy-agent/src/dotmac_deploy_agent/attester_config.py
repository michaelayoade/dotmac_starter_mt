"""AB10-A: the root-owned `[attester]` table of the agent config.

Optional. Absent means this agent writes no host-admission document (Foundation then
refuses admission, closed). Present means every value below is required: the
agent never infers an identity, a key name or a path.

Everything here is PUBLIC or a NAME: no key material, no secret value. The attester
AppRole's `role_id`/`secret_id` and the presentation key seed arrive as systemd
credentials (`LoadCredential=`), never through this file.

* `host_id`, `issuer`, `key_id`, `trust_root_version`, `public_key_base64` describe
  the installed-host trust root Control holds for this target (K-att). The agent signs
  with transit key `transit_key` and verifies every signature locally against
  `public_key_base64` before use, so a rotated or substituted key refuses.
* `candidate_*`: where the a2 `CandidateArtifact` attestation lives on the host, the
  candidate root's pinned public key, and the retained wheel file whose raw-byte
  sha256 must equal the installed distribution's recorded archive hash.
* `presentation_*`: K-pres, the host-admission presentation key (a separate key from
  the PoP key, Q-W3).
"""

from __future__ import annotations

import base64
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from .refusal import Refusal
from .wire import is_denied_public_key

_NAME: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")
_SEGMENT: Final = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_CRED: Final = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_B64URL: Final = re.compile(r"[A-Za-z0-9_-]{43}")
_INSTANT: Final = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
#: Control's `target_api_v2.json` attestation_pair vector roots (public test roots):
#: never an enrolled K-att, candidate root or K-pres. (They are not in the global deny
#: set because that file lists one of them as an ACCEPTED PoP-key example.)
_VECTOR_ROOTS: Final = frozenset(
    {
        "JUO5L_EJVRFHatyDadtt3JM2ZaEZeN2hQE7hBmypVZ0",
        "F0VTtFbd38aQjsqxwQH-arIeK6oGF3lbfUOmNIKZP9U",
    }
)
_KNOWN: Final = frozenset(
    {
        "host_id", "issuer", "key_id", "trust_root_version", "public_key_base64",
        "namespace", "transit_mount", "transit_key", "approle_mount",
        "role_id_credential", "secret_id_credential", "not_after",
        "candidate_attestation_path", "candidate_public_key_base64", "retained_wheel",
        "presentation_key_credential", "presentation_key_id",
        "presentation_public_key_b64url", "max_validity_seconds",
        "presentation_lifetime_seconds",
    }
)  # fmt: skip


def _is_vector_root(text: str) -> bool:
    try:
        try:
            raw = base64.b64decode(text, validate=True)
        except ValueError:
            raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except ValueError:  # malformed text is not a vector root (refused by shape later)
        return False
    return base64.urlsafe_b64encode(raw).decode().rstrip("=") in _VECTOR_ROOTS


def _std_b64_32(value: object) -> str:
    """Standard padded base64 of exactly 32 bytes (Foundation's attestation form)."""
    if not isinstance(value, str):
        raise Refusal("attester_config_invalid")
    try:
        raw = base64.b64decode(value, validate=True)
    except ValueError:
        raise Refusal("attester_config_invalid") from None
    if len(raw) != 32 or base64.b64encode(raw).decode("ascii") != value:
        raise Refusal("attester_config_invalid")
    return value


@dataclass(frozen=True)
class AttesterConfig:
    host_id: str
    issuer: str
    key_id: str
    trust_root_version: str
    public_key_base64: str
    namespace: str
    transit_key: str
    not_after: str
    candidate_attestation_path: Path
    candidate_public_key_base64: str
    retained_wheel: Path
    presentation_key_id: str
    presentation_public_key_b64url: str
    transit_mount: str = "transit"
    approle_mount: str = "approle-attester"
    role_id_credential: str = "attester-role-id"
    secret_id_credential: str = "attester-secret-id"  # nosec B105 - a credential NAME
    presentation_key_credential: str = "presentation-key"
    #: Upper bound of an installed attestation (Gate 2 used two hours).
    max_validity_seconds: int = 7200
    #: Control refuses a presentation living longer than five minutes.
    presentation_lifetime_seconds: int = 300

    def __post_init__(self) -> None:
        for value in (
            self.host_id, self.issuer, self.key_id, self.trust_root_version,
            self.presentation_key_id,
        ):  # fmt: skip
            if not _NAME.fullmatch(value):
                raise Refusal("attester_config_invalid")
        for value in (self.namespace,):
            if not re.fullmatch(r"[a-z0-9][a-z0-9._/-]{0,127}", value):
                raise Refusal("attester_config_invalid")
        for value in (self.transit_key, self.transit_mount, self.approle_mount):
            if not _SEGMENT.fullmatch(value):
                raise Refusal("attester_config_invalid")
        for value in (
            self.role_id_credential,
            self.secret_id_credential,
            self.presentation_key_credential,
        ):
            if not _CRED.fullmatch(value):
                raise Refusal("attester_config_invalid")
        _std_b64_32(self.public_key_base64)
        _std_b64_32(self.candidate_public_key_base64)
        if not _B64URL.fullmatch(self.presentation_public_key_b64url):
            raise Refusal("attester_config_invalid")  # shape before any decode
        # Published test keys authenticate nobody: never an enrolled root or K-pres.
        if any(
            is_denied_public_key(k) or _is_vector_root(k)
            for k in (
                self.public_key_base64,
                self.candidate_public_key_base64,
                self.presentation_public_key_b64url,
            )
        ):
            raise Refusal("attester_config_invalid", "denied_public_key")
        if self.public_key_base64 == self.candidate_public_key_base64:
            raise Refusal("attester_config_invalid")  # two roots, two keys
        if not _B64URL.fullmatch(self.presentation_public_key_b64url):
            raise Refusal("attester_config_invalid")
        if not _INSTANT.fullmatch(self.not_after):
            raise Refusal("attester_config_invalid")
        if not (
            self.candidate_attestation_path.is_absolute()
            and self.retained_wheel.is_absolute()
        ):
            raise Refusal("attester_config_invalid")
        if not 60 <= self.max_validity_seconds <= 7200:
            raise Refusal("attester_config_invalid")
        if not 60 <= self.presentation_lifetime_seconds <= 300:
            raise Refusal("attester_config_invalid")

    @classmethod
    def from_mapping(cls, values: object) -> AttesterConfig:
        if not isinstance(values, Mapping) or not set(values) <= _KNOWN:
            raise Refusal("attester_config_invalid")

        def text(name: str, *, required: bool = True) -> str:
            value = values.get(name)
            if value is None and not required:
                return ""
            if not isinstance(value, str):
                raise Refusal("attester_config_invalid")
            return value

        extra: dict[str, object] = {}
        for name in (
            "transit_mount", "approle_mount", "role_id_credential",
            "secret_id_credential", "presentation_key_credential",
        ):  # fmt: skip
            if name in values:
                extra[name] = text(name)
        for name in ("max_validity_seconds", "presentation_lifetime_seconds"):
            if name in values:
                number = values[name]
                if type(number) is not int:
                    raise Refusal("attester_config_invalid")
                extra[name] = number
        return cls(
            host_id=text("host_id"),
            issuer=text("issuer"),
            key_id=text("key_id"),
            trust_root_version=text("trust_root_version"),
            public_key_base64=text("public_key_base64"),
            namespace=text("namespace"),
            transit_key=text("transit_key"),
            not_after=text("not_after"),
            candidate_attestation_path=Path(text("candidate_attestation_path")),
            candidate_public_key_base64=text("candidate_public_key_base64"),
            retained_wheel=Path(text("retained_wheel")),
            presentation_key_id=text("presentation_key_id"),
            presentation_public_key_b64url=text("presentation_public_key_b64url"),
            **extra,  # type: ignore[arg-type]
        )
