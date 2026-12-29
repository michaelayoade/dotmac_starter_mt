"""At-rest encryption for secret domain settings.

`DomainSetting.value_text` is a plain `Text` column, so without this every
secret the settings table holds — provider keys, SMTP passwords, webhook
signing secrets — sits in the database in plaintext and `is_secret` is only a
display hint. The settings admin API masks such a value on the way out, which
protects the screen and nothing else: a database dump, a replica, or a backup
still carries the plaintext.

Encryption is applied at the THREE call sites in
`dotmac_kernel.settings_resolver` — one reader (`_extract_raw`) and two writers
(`upsert_by_key`, `ensure_by_key`). All three are in one module, so a mapper
listener would hide the behaviour without removing any real risk of a missed
path.

**Fail closed on write, tolerant on read.** Writing a secret with no usable key
RAISES `SettingsEncryptionError`: an operator storing a credential gets a clean
error at that moment rather than a plaintext row and a log line nobody reads.
Reading tolerates plaintext, so rows written before a key existed keep resolving
and the next write converts them.

## Keyring and rotation

The stored form is `enc:<key_id>:<token>`. **The key id is in the ciphertext
because a Fernet token does not carry one**, and without it rotation is not an
operation: the new key cannot read old values, and this module's read path
degrades an unreadable value to the spec default — which would silently
substitute a default for a credential.

Keys are a keyring with the same rotation semantics as
`dotmac_kernel.licensing`'s verification keys, deliberately, so there is one
mental model for rotation in this codebase:

* `active` — decrypts, and is what new writes use. **Exactly one**, or writing
  would have to guess which key to encrypt with.
* `retired` — still decrypts (the rotation overlap, for rows not yet rewritten)
  but encrypts nothing new.
* `revoked` — decrypts nothing. For key material believed compromised: values
  under it become unreadable ON PURPOSE, which is the point.

Rotation is therefore: add a new `active` key and mark the old one `retired`,
run `reencrypt_secrets`, then drop the retired key. `reencrypt_secrets` is
resumable and idempotent — it rewrites only rows not already on the active key.

A value written by `dotmac_erp`'s scheme has no key id (`enc:<token>`). Those
are tried against every non-revoked key, so a deployment adopting this reads
rows its own code wrote, and the next write moves them onto the keyring.

## Where key material comes from

An encryption key protects other data, so it must never live in the database it
protects — storing it beside the ciphertext defeats encryption at rest entirely.
That rules out `domain_settings` for key material and leaves two sources.

**By default, the environment** (`SETTINGS_ENCRYPTION_KEYS`, or
`SETTINGS_ENCRYPTION_KEY` / `SETTINGS_ENCRYPTION_KEY_FILE` for the single-key
case). Every secret manager (OpenBao Agent templates, Kubernetes mounted
secrets, cloud secret CSI drivers, Docker secrets) can render to an environment
variable or a file, so env-or-file is the one contract that excludes no
deployment profile. Read fresh on each call, so a rotated variable takes effect.

**Or a `KeyProvider` the product installs** — for a deployment whose keys live
in a secret store it wants to read directly. The kernel ships no such provider
and no client library for one: `KeyProvider` is a structural protocol, the
product supplies the implementation, and the dependency stays in the product.

The provider is loaded ONCE, by `install_key_provider`, and the result is held
in memory. This is what makes reading keys from a network store safe when
reading *values* from one would not be: settings resolution is a per-request
read path, and putting a store on it turns that store's outage into a total
outage — but a key fetched at startup is already in the process, so the same
outage an hour later is invisible. Rotation is therefore an explicit
`refresh_keys()`, never a side effect of a read.

A provider that fails to load raises, and a caller that installs one has said
keys are expected — so the failure is loud rather than a process that starts
with no keys and silently degrades every secret to its spec default. There is
deliberately no "start anyway" knob: that is the flag that gets switched on
during an incident and never switched back.

## App keys and the sealed form

An application with ONE main key (`dotmac_kernel.app_keys`, the `dotmac-app-key`
command) derives two things from it and installs them here with
`install_app_keys`:

* a settings key, which joins the keyring above as the deployment's `active`
  key. Every other deployment key is demoted to `retired`, so existing values
  stay readable and `rewrite` moves them over.
* an X25519 pair for the SEALED form, used for provider credentials. Any process
  holding the public half can `seal_secret`; only one holding the private half
  can `open_secret`. A web process holds no private half.

### The sealing choice

1. HPKE, RFC 9180, base mode, single shot (`dotmac_kernel._hpke`).
2. DHKEM(X25519, HKDF-SHA256), HKDF-SHA256, ChaCha20-Poly1305.
3. Primitives from `cryptography`; checked against the RFC's A.2.1 vector.
4. Stored as `sealed:v1:<key_id>:<base64(enc || ct)>.<base64(tag)>`.
5. HPKE `info` (no additional data, so a library HPKE can replace ours): key id,
   organisation, connection, name, allowed hosts, port, encryption mode.
6. The caller rebuilds that from the row, never from the stored value.
7. A fresh ephemeral key per value; nothing to reuse or count.
8. `tag` is HMAC-SHA256 over the stored text and place, under a key derived from
   the settings key: only a holder of the key files can create a value. It does
   not stop a broken-into web process.
9. Private half: HKDF-SHA256 of the main key, never stored in the database.
10. Unreadable is an error. There is no default and no plaintext pass-through.

A secret SETTING under an app key is ChaCha20-Poly1305 with a random nonce,
`enc:<key_id>:b1.<base64>`, bound to key id, organisation, scope, domain and
setting name (`SettingPlace`): copied to another row it does not open.

Dependency: Fernet needs the `cryptography` package, installed by the
`settings-crypto` extra. The import is LAZY, exactly as
`dotmac_kernel.licensing` imports Ed25519, so a deployment that declares no
`is_secret` spec — the reference assembly declares none — carries no compiled
crypto stack for a path it never reaches. Absence is not silent: writing a
secret without it raises `SettingsEncryptionError` naming the extra.
"""

from __future__ import annotations

import base64
import enum
import hmac
import json
import logging
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, runtime_checkable
from uuid import UUID

if TYPE_CHECKING:  # the runtime import is lazy — see the module docstring
    from cryptography.fernet import Fernet
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# Marks a stored value as ciphertext. Shared with `dotmac_erp`'s scheme.
ENCRYPTED_PREFIX = "enc:"

KEYRING_ENV_VAR = "SETTINGS_ENCRYPTION_KEYS"
KEY_ENV_VAR = "SETTINGS_ENCRYPTION_KEY"
KEY_FILE_ENV_VAR = "SETTINGS_ENCRYPTION_KEY_FILE"

# `key_id` is a ciphertext field delimited by ":", so it may not contain one.
# Restricted further to characters that survive a log line, an env var and a
# migration script unambiguously.
_KEY_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

# The id given to a key supplied through the single-key variables. Stable,
# because it is written into every value those deployments encrypt.
DEFAULT_KEY_ID = "default"


class KeyStatus(enum.StrEnum):
    """Rotation state of an encryption key — see the module docstring."""

    ACTIVE = "active"
    RETIRED = "retired"
    REVOKED = "revoked"


class SettingsEncryptionError(RuntimeError):
    """A secret setting cannot be encrypted, so it must not be written."""


class KeyringError(ValueError):
    """The configured keyring is not usable as configured."""


class KeyProviderError(KeyringError):
    """An installed `KeyProvider` could not supply keys."""


@dataclass(frozen=True)
class EncryptionKey:
    key_id: str
    # `repr=False` because a dataclass repr is reached from places nobody
    # audits: an exception traceback, a debug log, a test failure diff. The key
    # id identifies a key well enough for every one of those; the material
    # would be the whole secret, printed.
    material: str = field(repr=False)
    status: KeyStatus = KeyStatus.ACTIVE
    # The tenant this key belongs to, or None for the deployment's own key.
    # A customer that requires its own key material (BYOK) gets an entry with
    # its tenant id; everything else keeps using the deployment key, so the
    # common case is unchanged.
    #
    # This works without a format change because `enc:<key_id>:<token>` already
    # names the key that wrote a value — which is the same property that made
    # rotation possible.
    tenant_id: UUID | None = None


@dataclass(frozen=True)
class Keyring:
    """Every configured key, by id, with at most one `active`.

    Construction IS validation, the same posture as the declaration registries:
    a duplicate id, a malformed id, or two active keys raise here rather than at
    the write that trips over them.
    """

    keys: tuple[EncryptionKey, ...]

    def __repr__(self) -> str:
        """Key ids and statuses only — never material. See `EncryptionKey`."""
        described = ", ".join(
            f"{key.key_id}:{key.status.value}"
            + (f"@{key.tenant_id}" if key.tenant_id else "")
            for key in self.keys
        )
        return f"Keyring({described})"

    def __post_init__(self) -> None:
        seen: set[str] = set()
        for key in self.keys:
            if not _KEY_ID.fullmatch(key.key_id):
                raise KeyringError(
                    f"key_id {key.key_id!r} must match {_KEY_ID.pattern} — it is "
                    "written into every value this key encrypts"
                )
            if key.key_id in seen:
                raise KeyringError(f"duplicate key_id in keyring: {key.key_id!r}")
            seen.add(key.key_id)
        # At most one active key PER OWNER: one for the deployment, and one for
        # each tenant that brings its own. More than one for an owner leaves no
        # rule for which encrypts a new value.
        by_owner: dict[UUID | None, list[str]] = {}
        for key in self.keys:
            if key.status is KeyStatus.ACTIVE:
                by_owner.setdefault(key.tenant_id, []).append(key.key_id)
        for owner, ids in by_owner.items():
            if len(ids) > 1:
                whose = "the deployment" if owner is None else f"tenant {owner}"
                raise KeyringError(
                    f"keyring has more than one active key for {whose} "
                    f"({sorted(ids)}) — exactly one key encrypts new values; "
                    "mark the others `retired`"
                )

    def active(self, tenant_id: UUID | None = None) -> EncryptionKey | None:
        """The key that ENCRYPTS for this tenant.

        A tenant's own active key wins; otherwise the deployment's. Falling back
        is deliberate — a tenant without its own key is the normal case, not an
        error — but the fallback is one way only: a tenant key never encrypts
        another tenant's value, because it is only ever selected by exact match.
        """
        if tenant_id is not None:
            for key in self.keys:
                if key.status is KeyStatus.ACTIVE and key.tenant_id == tenant_id:
                    return key
        for key in self.keys:
            if key.status is KeyStatus.ACTIVE and key.tenant_id is None:
                return key
        return None

    def get(self, key_id: str) -> EncryptionKey | None:
        for key in self.keys:
            if key.key_id == key_id:
                return key
        return None

    def decrypting(self) -> tuple[EncryptionKey, ...]:
        """Keys permitted to decrypt: everything not revoked."""
        return tuple(key for key in self.keys if key.status is not KeyStatus.REVOKED)


@runtime_checkable
class KeyProvider(Protocol):
    """Where a deployment's encryption keys come from, when not the environment.

    One method, because a provider has one job. The kernel builds the `Keyring`
    from what is returned, so a provider cannot skip the duplicate-id, malformed
    -id and one-active-key-per-owner checks by constructing its own.

    Implementations live in the PRODUCT, not here — that is what keeps the
    kernel free of any secret-store client library. A typical one reads a path
    in OpenBao and maps each field to an `EncryptionKey`.

    It is called once by `install_key_provider` and again only on an explicit
    `refresh_keys()`, so it may be slow and may do I/O.
    """

    def load_keys(self) -> Iterable[EncryptionKey]:
        """Every key this deployment should decrypt with, including retired
        ones. Raise to signal the store could not be reached — do not return an
        empty sequence for that, which is indistinguishable from "no keys are
        configured" and would silently degrade every secret to its default."""
        ...


SEALED_PREFIX = "sealed:v1:"
_SEAL_INFO = b"dotmac/sealed-secret/v1"
# Marks a setting token bound to its place. "." is not in the Fernet alphabet.
_BOUND = "b1."


def looks_encrypted(value: object) -> bool:
    """Stored ciphertext in either form. A writer refuses it from a user."""
    return isinstance(value, str) and value.startswith((ENCRYPTED_PREFIX, "sealed:"))


def _subkey(settings_key: str, purpose: str) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    info = f"dotmac/settings-key/v1/{purpose}".encode()
    return HKDF(hashes.SHA256(), 32, None, info).derive(settings_key.encode())


@dataclass(frozen=True)
class SettingPlace:
    """The row a secret setting is stored in; its value is bound to all of it."""

    tenant_id: UUID | None
    scope_kind: str
    scope_id: UUID | None
    domain: str
    key: str

    def _additional_data(self, key_id: str) -> bytes:
        parts = [self.tenant_id, self.scope_kind, self.scope_id, self.domain, self.key]
        return json.dumps(
            [
                key_id,
                *(None if p is None else str(getattr(p, "value", p)) for p in parts),
            ],
            separators=(",", ":"),
        ).encode()

    @classmethod
    def of(cls, row: object) -> SettingPlace:
        """The place of a stored settings row (model, snapshot or result row)."""
        return cls(
            *(
                getattr(row, name)
                for name in ("tenant_id", "scope_kind", "scope_id", "domain", "key")
            )
        )


def _is_app_key(key_id: str) -> bool:
    return any(key.key_id == key_id for key in _app_keys)


class SealedValueError(RuntimeError):
    """A sealed value cannot be written or opened. Never a default instead."""


@dataclass(frozen=True)
class AppKey:
    """What this PROCESS holds of one main key. See `dotmac_kernel.app_keys`."""

    key_id: str
    active: bool
    settings_key: str = field(repr=False)
    outside_public: bytes = field(repr=False)
    outside_private: bytes | None = field(default=None, repr=False)


@dataclass(frozen=True)
class SealContext:
    """What a sealed value is bound to: whose, what, and where it may be sent."""

    organisation_id: UUID
    connection_id: UUID
    name: str
    allowed_hosts: tuple[str, ...]
    port: int
    mode: str

    def __post_init__(self) -> None:
        hosts = tuple(
            sorted({host.strip().rstrip(".").lower() for host in self.allowed_hosts})
        )
        if not self.name or not hosts or "" in hosts:
            raise SealedValueError(
                "a sealed value needs a name and at least one allowed host"
            )
        if not 0 < self.port < 65536 or not self.mode:
            raise SealedValueError("a sealed value needs a port and an encryption mode")
        object.__setattr__(self, "allowed_hosts", hosts)

    def _additional_data(self, key_id: str) -> bytes:
        # A JSON list: every field is delimited, so no two contexts collide.
        return json.dumps(
            [
                key_id,
                str(UUID(str(self.organisation_id))),
                str(UUID(str(self.connection_id))),
                self.name,
                list(self.allowed_hosts),
                self.port,
                self.mode,
            ],
            separators=(",", ":"),
        ).encode()


_app_keys: tuple[AppKey, ...] = ()


def install_app_keys(keys: Iterable[AppKey]) -> None:
    """Hold this process's derived keys. Exactly one must be active."""
    global _app_keys
    loaded = tuple(keys)
    if sum(key.active for key in loaded) != 1:
        raise KeyringError("app keys need exactly one active key")
    _app_keys = loaded


def clear_app_keys() -> None:
    global _app_keys
    _app_keys = ()


def seal_secret(value: str, context: SealContext) -> str:
    """Seal a provider credential to the active app key's PUBLIC half."""
    from dotmac_kernel import _hpke

    active = next((key for key in _app_keys if key.active), None)
    if active is None:
        raise SealedValueError(
            "cannot store a secret: no app key is installed (dotmac-app-key)"
        )
    if not value:
        raise SealedValueError("cannot seal an empty value")
    place = context._additional_data(active.key_id)
    box = _hpke.seal(
        active.outside_public,
        info=_SEAL_INFO + b"\x00" + place,
        aad=b"",
        plaintext=value.encode(),
    )
    stored = f"{SEALED_PREFIX}{active.key_id}:{base64.b64encode(box).decode()}"
    return f"{stored}.{base64.b64encode(_tag(active, stored, place)).decode()}"


def _tag(key: AppKey, stored: str, place: bytes) -> bytes:
    message = json.dumps([stored, place.decode()]).encode()
    return hmac.digest(_subkey(key.settings_key, "sealed-mac"), message, "sha256")


def sealed_key_id(value: str | None) -> str | None:
    if not value or not value.startswith(SEALED_PREFIX):
        return None
    return value[len(SEALED_PREFIX) :].partition(":")[0] or None


def open_secret(value: str, context: SealContext) -> str:
    """Open a sealed value. Needs the private half, so only a worker can."""
    from dotmac_kernel import _hpke

    key_id = sealed_key_id(value)
    if key_id is None:
        raise SealedValueError("not a sealed value")
    key = next((key for key in _app_keys if key.key_id == key_id), None)
    if key is None:
        raise SealedValueError(f"no installed app key has id {key_id!r}")
    if key.outside_private is None:
        raise SealedValueError(
            "this process holds no private key and cannot open a sealed value"
        )
    place = context._additional_data(key_id)
    stored, _, tag = value.partition(".")
    try:
        if not hmac.compare_digest(
            base64.b64decode(tag, validate=True), _tag(key, stored, place)
        ):
            raise ValueError
        box = base64.b64decode(stored.rsplit(":", 1)[1], validate=True)
        return _hpke.open_(
            key.outside_private,
            box,
            info=_SEAL_INFO + b"\x00" + place,
            aad=b"",
        ).decode()
    except ValueError:  # includes HpkeError; nothing of the value is quoted
        raise SealedValueError(
            f"the value sealed under {key_id!r} does not open for this "
            "organisation, connection, name, hosts, port and mode; type it again"
        ) from None


# The installed provider and the snapshot it produced. Held together so that
# "a provider is installed" and "we have its keys" cannot disagree.
_provider: KeyProvider | None = None
_provided: Keyring | None = None


def _load_from(provider: KeyProvider) -> Keyring:
    try:
        keys = tuple(provider.load_keys())
    except KeyringError:
        raise
    except Exception as exc:
        # Deliberately not `exc` in the message: a store client's error can
        # quote the payload it failed on, and that payload is key material.
        raise KeyProviderError(
            f"{type(provider).__name__} could not load encryption keys: "
            f"{type(exc).__name__}"
        ) from exc
    return Keyring(keys)


def install_key_provider(provider: KeyProvider) -> Keyring:
    """Install `provider` as the source of key material and load it NOW.

    Loading eagerly is the point: the keys are in memory from this moment, so a
    later outage of whatever the provider reads cannot affect request handling.
    It also puts any failure at a place with a stack trace naming the product's
    provider, rather than at some unrelated write hours later.

    Raises `KeyProviderError` if the provider fails, or `KeyringError` if what
    it returns is not a usable keyring. Both are loud on purpose — see the
    module docstring on why there is no degraded-start option.

    Returns the loaded keyring so a caller can log what it got (ids and
    statuses; the repr carries no material).
    """
    global _provider, _provided
    loaded = _load_from(provider)
    _provider, _provided = provider, loaded
    logger.info("Installed settings key provider %s", loaded)
    return loaded


def refresh_keys() -> Keyring:
    """Re-read the installed provider — the rotation operation.

    Explicit rather than a TTL, because a key rotation should take effect when
    an operator says so, not when a timer happens to fire. Nothing else re-reads
    a provider.

    The previous keyring is kept if the reload fails, so a store that is briefly
    unreachable during a rotation attempt leaves a working process working.
    """
    global _provided
    if _provider is None:
        raise KeyProviderError(
            "no key provider is installed — nothing to refresh. Keys are read "
            "from the environment, which is re-read on every use already"
        )
    _provided = _load_from(_provider)
    logger.info("Refreshed settings encryption keys: %s", _provided)
    return _provided


def clear_key_provider() -> None:
    """Uninstall the provider and fall back to the environment."""
    global _provider, _provided
    _provider, _provided = None, None


def _keyring_from_env() -> Keyring:
    """Build the keyring from the environment. Empty when nothing is configured.

    Read on every call rather than captured at import, so a rotated variable and
    a test that sets one both take effect. `_fernet` memoises the expensive part.
    """
    raw = os.environ.get(KEYRING_ENV_VAR, "").strip()
    if raw:
        try:
            entries = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise KeyringError(f"{KEYRING_ENV_VAR} is not valid JSON") from exc
        if not isinstance(entries, list):
            raise KeyringError(f"{KEYRING_ENV_VAR} must be a JSON list")
        keys: list[EncryptionKey] = []
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                raise KeyringError(f"{KEYRING_ENV_VAR}[{index}] must be an object")
            missing = {"key_id", "key"} - entry.keys()
            if missing:
                raise KeyringError(
                    f"{KEYRING_ENV_VAR}[{index}] missing {sorted(missing)}"
                )
            try:
                status = KeyStatus(str(entry.get("status", "active")))
            except ValueError as exc:
                raise KeyringError(
                    f"{KEYRING_ENV_VAR}[{index}].status must be one of "
                    f"{[member.value for member in KeyStatus]}"
                ) from exc
            owner = entry.get("tenant_id")
            try:
                tenant = UUID(str(owner)) if owner else None
            except ValueError as exc:
                raise KeyringError(
                    f"{KEYRING_ENV_VAR}[{index}].tenant_id is not a UUID"
                ) from exc
            keys.append(
                EncryptionKey(
                    key_id=str(entry["key_id"]),
                    material=str(entry["key"]),
                    status=status,
                    tenant_id=tenant,
                )
            )
        return Keyring(tuple(keys))

    single = os.environ.get(KEY_ENV_VAR, "").strip()
    if not single:
        path = os.environ.get(KEY_FILE_ENV_VAR, "").strip()
        if path:
            try:
                single = Path(path).read_text(encoding="utf-8").strip()
            except OSError as exc:
                logger.error("Cannot read %s at %s: %s", KEY_FILE_ENV_VAR, path, exc)
                single = ""
    if not single:
        return Keyring(())
    return Keyring((EncryptionKey(key_id=DEFAULT_KEY_ID, material=single),))


# Constructing a Fernet derives and validates key material; memoised on the key
# STRING so rotation is picked up while a hot read path is not re-deriving per
# call. Bounded by how many distinct keys a process sees — one or two in
# practice, more only across tests.
_FERNET_CACHE: dict[str, Fernet] = {}


def _fernet(key: EncryptionKey) -> Fernet | None:
    cached = _FERNET_CACHE.get(key.material)
    if cached is not None:
        return cached
    try:
        from cryptography.fernet import Fernet as _Fernet
    except ImportError:
        logger.error(
            "A settings encryption key is configured but `cryptography` is not "
            "installed — install the `settings-crypto` extra"
        )
        return None
    try:
        fernet = _Fernet(key.material.encode())
    except (ValueError, TypeError):
        logger.error(
            "Settings encryption key %r is not a valid Fernet key (expect 32 "
            "url-safe base64-encoded bytes, as `Fernet.generate_key()` produces)",
            key.key_id,
        )
        return None
    _FERNET_CACHE[key.material] = fernet
    return fernet


def keyring() -> Keyring:
    """The configured keyring, or an empty one. Raises `KeyringError` on a
    keyring that is configured but malformed — a typo must not read as
    "encryption is off".

    An installed provider's snapshot wins and is NOT re-read here; that is what
    keeps this a pure in-memory call on the per-request read path. Without one,
    the environment is read fresh each time so a rotated variable takes effect.
    """
    base = _provided if _provided is not None else _keyring_from_env()
    if not _app_keys:
        return base
    from_app = tuple(
        EncryptionKey(
            key_id=key.key_id,
            material=key.settings_key,
            status=KeyStatus.ACTIVE if key.active else KeyStatus.RETIRED,
        )
        for key in _app_keys
    )
    # One deployment key encrypts. A tenant's own key (BYOK) is left as it is.
    return Keyring(
        from_app
        + tuple(
            (
                replace(key, status=KeyStatus.RETIRED)
                if key.tenant_id is None and key.status is KeyStatus.ACTIVE
                else key
            )
            for key in base.keys
        )
    )


def encryption_configured() -> bool:
    """True when a key exists that can encrypt a new value."""
    try:
        active = keyring().active()
    except KeyringError:
        return False
    return active is not None and _fernet(active) is not None


def is_encrypted(value: str | None) -> bool:
    return bool(value) and str(value).startswith(ENCRYPTED_PREFIX)


def _split(value: str) -> tuple[str | None, str]:
    """`enc:<key_id>:<token>` -> (key_id, token); `enc:<token>` -> (None, token).

    A Fernet token is url-safe base64 and never contains ":", so the presence of
    one is an unambiguous discriminator between this format and the id-less form
    `dotmac_erp` writes.
    """
    body = value[len(ENCRYPTED_PREFIX) :]
    key_id, separator, token = body.partition(":")
    return (key_id, token) if separator else (None, body)


def encrypted_key_id(value: str | None) -> str | None:
    """Which key a stored value is under, or None (plaintext, or id-less)."""
    if not is_encrypted(value):
        return None
    return _split(str(value))[0]


def encrypt_value(
    value: str,
    *,
    tenant_id: UUID | None = None,
    place: SettingPlace | None = None,
) -> str:
    """Encrypt a secret setting's value for storage under the active key.

    Idempotent only for a value ALREADY under the active key: a value under a
    retired key is re-encrypted onto the active one, which is what makes
    `reencrypt_secrets` a rewrite rather than a no-op.

    Raises `SettingsEncryptionError` when no usable active key is configured —
    see the module docstring for why this fails rather than storing plaintext.
    """
    if place is not None:
        tenant_id = place.tenant_id
    try:
        active = keyring().active(tenant_id)
    except KeyringError as exc:
        raise SettingsEncryptionError(f"cannot store a secret setting: {exc}") from exc
    if active is None:
        raise SettingsEncryptionError(
            "cannot store a secret setting: no active settings encryption key. "
            f"Set {KEY_ENV_VAR} (or {KEY_FILE_ENV_VAR}, or {KEYRING_ENV_VAR} "
            "with exactly one `active` entry) to a key from "
            "`Fernet.generate_key()`, and install the `settings-crypto` extra"
        )
    bound = _is_app_key(active.key_id)
    if bound and place is None:
        raise SettingsEncryptionError(
            "cannot store a secret under an app key without the setting's place"
        )
    if is_encrypted(value) and encrypted_key_id(value) == active.key_id:
        if bound and decrypt_value(value, place=place) is None:
            raise SettingsEncryptionError("that stored text belongs elsewhere")
        return value
    if is_encrypted(value):
        # Under a retired key: decrypt first so the rewrite is a real rotation
        # and not a nested encryption nobody can unwrap.
        plaintext = decrypt_value(value, tenant_id=tenant_id, place=place)
        if plaintext is None:
            raise SettingsEncryptionError(
                "cannot re-encrypt a value whose key is retired or revoked and "
                "no longer configured"
            )
        value = plaintext
    fernet = _fernet(active)
    if fernet is None:
        raise SettingsEncryptionError(
            f"cannot store a secret setting: key {active.key_id!r} is unusable "
            "(invalid material, or `cryptography` is not installed — install "
            "the `settings-crypto` extra)"
        )
    if bound and place is not None:
        from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

        nonce = os.urandom(12)
        box = ChaCha20Poly1305(_subkey(active.material, "setting")).encrypt(
            nonce, value.encode(), place._additional_data(active.key_id)
        )
        token = _BOUND + base64.urlsafe_b64encode(nonce + box).decode()
    else:
        token = fernet.encrypt(value.encode()).decode()
    return f"{ENCRYPTED_PREFIX}{active.key_id}:{token}"


def decrypt_value(
    value: str | None,
    *,
    tenant_id: UUID | None = None,
    place: SettingPlace | None = None,
) -> str | None:
    """Decrypt a stored value. Plaintext passes through; undecryptable is None.

    `None` rather than an exception, because the caller is the read path:
    `resolve_with_source` degrades a value it cannot read to the spec default,
    the same safe behaviour a corrupted plaintext value already gets. A rotated
    or missing key must not take down every request that touches settings.

    `tenant_id` is the tenant that OWNS the row. When given, a ciphertext naming
    a key belonging to a DIFFERENT tenant is refused rather than decrypted. RLS
    already stops one tenant reading another's row, so this should be
    unreachable — which is exactly why it is worth asserting: if it ever fires,
    something upstream has handed us the wrong row, and returning plaintext
    would turn that into a disclosure.
    """
    if place is not None:
        tenant_id = place.tenant_id
    if not value or not is_encrypted(value):
        # Written before a key existed, or on a deployment with none. Readable
        # as-is; the next write through `upsert_by_key` converts it.
        return value
    try:
        ring = keyring()
    except KeyringError as exc:
        logger.error("Cannot decrypt a settings value: %s", exc)
        return None

    key_id, token = _split(str(value))
    if key_id is not None:
        key = ring.get(key_id)
        if key is None:
            logger.error(
                "A settings value is encrypted under key %r, which is not in "
                "the configured keyring — add it, or the value is unreadable",
                key_id,
            )
            return None
        if (
            key.tenant_id is not None
            and tenant_id is not None
            and key.tenant_id != tenant_id
        ):
            logger.error(
                "A settings value for tenant %s names key %r, which belongs to "
                "tenant %s — refusing to decrypt",
                tenant_id,
                key_id,
                key.tenant_id,
            )
            return None
        if key.status is KeyStatus.REVOKED:
            logger.error(
                "A settings value is encrypted under REVOKED key %r; refusing "
                "to decrypt it",
                key_id,
            )
            return None
        if _is_app_key(key_id):
            return _open_bound(key, token, place)
        candidates: tuple[EncryptionKey, ...] = (key,)
    else:
        # `dotmac_erp`'s id-less form: try every key permitted to decrypt.
        candidates = ring.decrypting()
        if not candidates:
            logger.error(
                "A settings value is encrypted but no key is configured — set %s",
                KEY_ENV_VAR,
            )
            return None

    from cryptography.fernet import InvalidToken

    for candidate in candidates:
        fernet = _fernet(candidate)
        if fernet is None:
            continue
        try:
            return fernet.decrypt(token.encode()).decode()
        except InvalidToken:
            continue
    logger.error(
        "Could not decrypt a settings value: wrong key, or it was encrypted "
        "under a key that has since been rotated out of the keyring"
    )
    return None


def _open_bound(
    key: EncryptionKey, token: str, place: SettingPlace | None
) -> str | None:
    """Only the bound form is accepted under an app key."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

    if place is not None and token.startswith(_BOUND):
        try:
            raw = base64.urlsafe_b64decode(token[len(_BOUND) :])
            return (
                ChaCha20Poly1305(_subkey(key.material, "setting"))
                .decrypt(raw[:12], raw[12:], place._additional_data(key.key_id))
                .decode()
            )
        except (InvalidTag, ValueError):
            pass
    logger.error(
        "A settings value under app key %r does not belong to the row it is in "
        "(or no row was named); enter it again",
        key.key_id,
    )
    return None


def reencrypt_secrets(db: Session) -> tuple[int, int]:
    """Rewrite every secret row onto the ACTIVE key. Returns (rewritten, failed).

    The second half of a rotation: add a new `active` key, mark the old one
    `retired`, run this, then drop the retired key. Idempotent and resumable —
    rows already on the active key are skipped, so an interrupted run is
    continued by running it again.

    Failures are counted and logged, never raised: one row encrypted under a key
    nobody has any more must not stop the rest of the rotation. A non-zero
    second element means the rotation is INCOMPLETE and the retired key must
    stay configured.

    Callers hold the transaction. This flushes but never commits — the same rule
    every other writer in `settings_resolver` follows.
    """
    from sqlalchemy import select

    from dotmac_kernel.settings_models import DomainSetting

    ring = keyring()
    if ring.active() is None:
        raise SettingsEncryptionError(
            "cannot re-encrypt: no active settings encryption key configured"
        )

    rewritten = 0
    failed = 0
    rows = db.scalars(
        select(DomainSetting).where(DomainSetting.is_secret == True)  # noqa: E712
    ).all()
    for row in rows:
        stored = row.value_text
        # The target key depends on WHOSE row this is: a tenant that brought its
        # own key must be re-encrypted onto that key, not the deployment's.
        target = ring.active(row.tenant_id)
        if not stored or target is None or encrypted_key_id(stored) == target.key_id:
            continue
        try:
            row.value_text = encrypt_value(stored, place=SettingPlace.of(row))
        except SettingsEncryptionError as exc:
            failed += 1
            logger.error("Could not re-encrypt %s/%s: %s", row.domain, row.key, exc)
            continue
        rewritten += 1
    db.flush()
    logger.info(
        "Re-encrypted %d secret setting(s) onto their owners' active keys; "
        "%d failed",
        rewritten,
        failed,
    )
    return rewritten, failed


__all__ = [
    "AppKey",
    "DEFAULT_KEY_ID",
    "ENCRYPTED_PREFIX",
    "KEYRING_ENV_VAR",
    "KEY_ENV_VAR",
    "KEY_FILE_ENV_VAR",
    "EncryptionKey",
    "KeyProvider",
    "KeyProviderError",
    "KeyStatus",
    "Keyring",
    "KeyringError",
    "SEALED_PREFIX",
    "SealContext",
    "SealedValueError",
    "SettingsEncryptionError",
    "clear_app_keys",
    "clear_key_provider",
    "decrypt_value",
    "encrypt_value",
    "looks_encrypted",
    "SettingPlace",
    "encrypted_key_id",
    "encryption_configured",
    "install_app_keys",
    "install_key_provider",
    "is_encrypted",
    "keyring",
    "open_secret",
    "reencrypt_secrets",
    "refresh_keys",
    "seal_secret",
    "sealed_key_id",
]
