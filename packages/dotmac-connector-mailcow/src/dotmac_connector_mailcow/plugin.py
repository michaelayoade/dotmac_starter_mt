"""Mailboxes on a Mailcow server: make, set the first password, suspend.

Mailcow has no key for one domain, so this connector is the fence: it knows only
these calls, refuses any other domain, never takes a mailbox or alias that
exists already, and before a password or a suspend reads the mailbox and asks
for the mark this application put on it. Nothing is deleted.

``NotSent``: the server cannot have acted, so the engine repeats the step.
``Lost``: it may have, so the engine only looks (`observe`) afterwards.
No answer carries the server's own text.
"""

from __future__ import annotations

import secrets
from collections.abc import Mapping
from dataclasses import replace
from typing import Any, Final
from urllib.parse import quote

import httpx
from dotmac_integration.spi import (
    CapabilityDeclaration,
    ConnectorManifest,
    ConnectorMode,
    Diagnostic,
    EgressDeclaration,
    ProvisionApplyRequest,
    ProvisionCancelRequest,
    ProvisioningHandler,
    ProvisioningResult,
    ProvisionObserveRequest,
    ProvisionPlanRequest,
    ProvisionPlanResult,
    ProvisionResultStatus,
    SecretBindingDeclaration,
    SpiRange,
)
from dotmac_integration.typed_connection import (
    REFUSED,
    http_transport,
    was_refused,
)

CONNECTOR_KEY: Final = "mailcow"
CAPABILITY_ID: Final = "mail.account.v1"
#: The published contract this connector claims to implement (ADR-0024 10).
CONTRACT: Final = "821ce9843eaf8bd358d8257e0cde80b313b06d4b04fb29633e003ab9bf17e217"
API_KEY: Final = "api_key"
MAKE: Final = "make"
FIRST_SIGN_IN: Final = "first_password"
SUSPEND: Final = "suspend"
TIMEOUT: Final = 30.0
#: Whoever reads these can get a certificate for the company's domain.
RESERVED: Final = frozenset(
    {
        "postmaster",
        "hostmaster",
        "webmaster",
        "admin",
        "administrator",
        "abuse",
        "security",
        "root",
    }
)

_OK: Final = ProvisionResultStatus.SUCCEEDED
_NO: Final = ProvisionResultStatus.TERMINAL
_LATER: Final = ProvisionResultStatus.RETRYABLE
_UNSURE: Final = ProvisionResultStatus.AMBIGUOUS


class NotSent(Exception):
    """The server cannot have acted on it."""


def _not_sent(error: Exception) -> NotSent:
    """With the code where it was the typed address that was refused."""
    return NotSent(REFUSED) if was_refused(error) else NotSent()


class Lost(Exception):
    """It may have been acted on and the answer is not known."""


class Refused(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class _Server:
    """The calls, and no others."""

    def __init__(
        self,
        config: Mapping[str, object],
        secrets_: Mapping[str, object],
        transport: httpx.BaseTransport | None,
    ) -> None:
        server = str(config.get("server") or "").rstrip("/")
        self.domain = str(config.get("domain") or "").strip().lower()
        self.quota = int(str(config.get("quota_mb") or 0))
        key = str(secrets_.get(API_KEY) or "")
        if not server.startswith("https://") or not self.domain or not key:
            raise NotSent
        self._client = httpx.Client(
            base_url=f"{server}/api/v1",
            headers={"X-API-Key": key},
            timeout=TIMEOUT,
            transport=transport or http_transport(),
            follow_redirects=False,
        )

    def close(self) -> None:
        self._client.close()

    def local_part(self, address: str) -> str:
        local, _, domain = address.partition("@")
        if domain != self.domain:
            raise Refused("other_domain")
        if not local:
            raise Refused("bad_address")
        return local

    def _read(self, path: str) -> Any:
        try:
            answer = self._client.get(path)
            if answer.status_code == 404:
                return None
            answer.raise_for_status()
            return answer.json()
        except (httpx.HTTPError, ValueError) as error:
            raise _not_sent(error) from None  # a read changes nothing

    def box(self, address: str) -> Mapping[str, Any] | None:
        found = self._read(f"/get/mailbox/{quote(address, safe='@')}")
        if isinstance(found, list):
            found = found[0] if found else None
        if isinstance(found, Mapping) and found.get("username"):
            return found
        if found in (None, {}, []):
            return None
        raise NotSent  # an answer we can't read is no "there is none"

    def aliased(self, address: str) -> bool:
        found = self._read("/get/alias/all")
        if found in (None, {}):
            return False
        if not isinstance(found, list):
            raise NotSent
        return any(
            str(one.get("address") or "").lower() == address
            for one in found
            if isinstance(one, Mapping)
        )

    def post(self, path: str, body: Mapping[str, object]) -> bool:
        """Whether the server did it; False is a plain refusal."""
        try:
            answer = self._client.post(path, json=dict(body))
        except (httpx.ConnectError, httpx.ConnectTimeout) as error:
            raise _not_sent(error) from None
        except httpx.HTTPError:
            raise Lost from None
        if answer.status_code in (401, 403, 429):
            raise NotSent  # the key or the allowed address: a person mends it
        if answer.status_code != 200:
            raise Lost
        try:
            said = answer.json()
        except ValueError:
            raise Lost from None
        items = said if isinstance(said, list) else [said]
        kinds = {
            str(i.get("type", "")).lower() for i in items if isinstance(i, Mapping)
        }
        if kinds and kinds <= {"success", "info"}:
            return True
        if kinds & {"danger", "error"}:
            return False
        raise Lost


def _marked(box: Mapping[str, Any], mark: str) -> bool:
    tags = box.get("tags")
    return bool(mark) and isinstance(tags, list) and mark in tags


def _open(box: Mapping[str, Any]) -> bool:
    return str(box.get("active_int", box.get("active", ""))) != "0"


def _password() -> str:
    """For a box nobody can read yet; the person's own replaces it."""
    return secrets.token_urlsafe(32) + "aA1!"


def _make(server: _Server, address: str, mark: str, name: str) -> None:
    local = server.local_part(address)
    if local in RESERVED:
        raise Refused("reserved_name")
    box = server.box(address)
    if box is not None:
        # ours only by the mark of this very record, else somebody's
        if not _marked(box, mark):
            raise Refused("address_taken")
        if not _open(box) and not server.post(
            "/edit/mailbox", {"items": [address], "attr": {"active": "1"}}
        ):
            raise Refused("mail_server_refused")
        return
    if server.aliased(address):
        raise Refused("address_taken")
    password = _password()
    if not server.post(
        "/add/mailbox",
        {
            "local_part": local,
            "domain": server.domain,
            "name": name,
            "quota": server.quota,
            "password": password,
            "password2": password,
            "active": "1",
            "force_pw_update": "0",
            "tags": [mark],
        },
    ):
        raise Refused("mail_server_refused")


def _ours(server: _Server, address: str, mark: str) -> Mapping[str, Any] | None:
    server.local_part(address)
    box = server.box(address)
    if box is not None and not _marked(box, mark):
        raise Refused("not_ours")
    return box


def _first_password(server: _Server, address: str, mark: str, password: str) -> None:
    box = _ours(server, address, mark)
    if box is None or not _open(box):
        raise Refused("box_closed")
    if not password:
        raise Refused("password_missing")
    # the password and nothing else: never reopens a suspended box
    if not server.post(
        "/edit/mailbox",
        {"items": [address], "attr": {"password": password, "password2": password}},
    ):
        raise Refused("password_refused")


def _suspend(server: _Server, address: str, mark: str) -> None:
    box = _ours(server, address, mark)
    if box is None:
        return  # nothing to close
    if _open(box) and not server.post(
        "/edit/mailbox", {"items": [address], "attr": {"active": "0"}}
    ):
        raise Refused("mail_server_refused")


class MailcowChanges:
    def __init__(self, transport: httpx.BaseTransport | None) -> None:
        self._transport = transport

    def plan(self, request: ProvisionPlanRequest) -> ProvisionPlanResult:
        return ProvisionPlanResult(plan_hash=request.plan_hash, steps=request.steps)

    def _result(self, status: Any, code: str | None = None) -> ProvisioningResult:
        return ProvisioningResult(status=status, error_code=code)

    def apply(self, request: ProvisionApplyRequest) -> ProvisioningResult:
        given = request.step.input
        operation = str(given.get("operation") or "")
        address = str(given.get("address") or "").strip().lower()
        mark = str(given.get("mark") or "")
        server = None
        try:
            if operation != request.step.endpoint_code or not mark:
                raise Refused("invalid_step")
            server = _Server(request.config, request.secrets, self._transport)
            if operation == MAKE:
                _make(server, address, mark, str(given.get("name") or ""))
            elif operation == FIRST_SIGN_IN:
                password = str(request.secrets.get("password") or "")
                _first_password(server, address, mark, password)
            elif operation == SUSPEND:
                _suspend(server, address, mark)
            else:
                raise Refused("invalid_step")
            return self._result(_OK)
        except Refused as exc:
            return self._result(_NO, exc.code)
        except NotSent as error:
            return self._result(_LATER, str(error) or "mail_server_not_reached")
        except Lost:
            return self._result(_UNSURE, "answer_lost")
        finally:
            if server is not None:
                server.close()

    def observe(self, request: ProvisionObserveRequest) -> ProvisioningResult:
        """After a lost answer: look, never send. "No" lets the caller ask anew."""
        given = request.target
        operation = str(given.get("operation") or "")
        address = str(given.get("address") or "").strip().lower()
        mark = str(given.get("mark") or "")
        if operation == FIRST_SIGN_IN:
            # a password cannot be read back
            return self._result(_NO, "not_confirmed")
        server = None
        try:
            server = _Server(request.config, request.secrets, self._transport)
            box = _ours(server, address, mark)
            if operation == MAKE:
                if box is None:
                    return self._result(_NO, "not_made")
                return self._result(_OK)
            if box is None or not _open(box):
                return self._result(_OK)
            return self._result(_NO, "still_open")
        except Refused as exc:
            code = "address_taken" if operation == MAKE else exc.code
            return self._result(_NO, code)
        except NotSent as error:
            return self._result(_LATER, str(error) or "mail_server_not_reached")
        finally:
            if server is not None:
                server.close()

    def cancel(self, request: ProvisionCancelRequest) -> ProvisioningResult:
        """Nothing waits on the server: what was done stands."""
        return self._result(_UNSURE, "not_withdrawn")


_CONFIG: Final[dict[str, object]] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["server", "domain", "quota_mb"],
    "properties": {
        "server": {"type": "string", "pattern": r"^https://[^\s/?#@]{1,250}/?$"},
        "domain": {
            "type": "string",
            "pattern": r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9-]+)+$",
            "maxLength": 253,
        },
        "quota_mb": {"type": "integer", "minimum": 100, "maximum": 1048576},
    },
}

MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version="0.1.0a1",
    spi_range=SpiRange.parse(">=1.6,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            capability_id=CAPABILITY_ID,
            config_schema=_CONFIG,
            modes=frozenset({ConnectorMode.PROVISION}),
            claims_contract_digest=CONTRACT,
        ),
    ),
    secret_bindings=(
        SecretBindingDeclaration(
            name=API_KEY,
            description=(
                "A key only for this connection. It can change every mailbox on "
                "the server: allow only this application's address there."
            ),
        ),
    ),
    egress=EgressDeclaration(hosts=(), typed_address=True),
)
#: As connections made before it said so are pinned.
_BEFORE: Final = replace(MANIFEST, egress=EgressDeclaration(hosts=()))


class MailcowPlugin:
    """Process-global; ``transport`` is a seam for tests."""

    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = (_BEFORE,)
    modes: frozenset[ConnectorMode] = frozenset({ConnectorMode.PROVISION})

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._changes = MailcowChanges(transport)

    def provisioning_handler_for(self, capability_id: str) -> ProvisioningHandler:
        self.manifest.require_declares(capability_id)
        return self._changes

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        """Shape and key presence only: no I/O."""
        if not str(config.get("server") or "").startswith("https://"):
            return (Diagnostic(ok=False, code="server_not_https"),)
        if not secrets.get(API_KEY):
            return (Diagnostic(ok=False, code="key_missing"),)
        return (Diagnostic(ok=True, code="config_valid"),)


PLUGIN: Final = MailcowPlugin()

__all__ = [
    "API_KEY",
    "CAPABILITY_ID",
    "CONTRACT",
    "MANIFEST",
    "PLUGIN",
    "RESERVED",
    "MailcowPlugin",
]
