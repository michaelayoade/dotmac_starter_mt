"""AB10-A: the sign-only OpenBao transit client for the per-host attester key (K-att).

The key is non-exportable and lives in OpenBao transit; the host never holds it.
This module logs in as the SEPARATE attester AppRole (CIDR-bound to the tunnel,
policy `update` on `transit/sign/<key>` only), asks for one signature, and revokes
its 5-minute token. It has no read, list, rotate, export or key-create call, and it
verifies every signature locally against the pinned public key before returning it.

Plain HTTP over the WireGuard leg is the ruled OpenBao transport (DESIGN-rev3 s3.2),
as for the delivery identity.
"""

from __future__ import annotations

import base64
import json
import re
from typing import Final, cast

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .attester_config import AttesterConfig
from .refusal import Refusal
from .transport import Transport

_TRANSIT_SIGNATURE: Final = re.compile(r"vault:v[1-9][0-9]{0,5}:([A-Za-z0-9+/]+={0,2})")


class TransitSigner:
    """One signing session. Not reusable across dispatches: login, sign, revoke."""

    def __init__(
        self, transport: Transport, config: AttesterConfig, role_id: str, secret_id: str
    ) -> None:
        self._transport = transport
        self._config = config
        self._role_id = role_id
        self._secret_id = secret_id
        self._token: str | None = None

    def __repr__(self) -> str:
        return f"TransitSigner(key={self._config.transit_key!r})"

    def _call(self, path: str, body: dict[str, object], *, token: str | None) -> object:
        headers = {
            "X-Vault-Namespace": self._config.namespace,
            "Content-Type": "application/json",
        }
        if token is not None:
            headers["X-Vault-Token"] = token
        try:
            reply = self._transport.request(
                "POST",
                f"/v1/{path}",
                headers,
                json.dumps(body, sort_keys=True).encode(),
            )
        except Refusal:
            raise Refusal("attester_unavailable") from None
        if reply.status == 204:
            return {}
        if reply.status != 200:
            raise Refusal("attester_unavailable")
        try:
            return json.loads(reply.body)
        except ValueError:
            raise Refusal("attester_unavailable") from None

    def login(self) -> None:
        document = self._call(
            f"auth/{self._config.approle_mount}/login",
            {"role_id": self._role_id, "secret_id": self._secret_id},
            token=None,
        )
        auth = document.get("auth") if isinstance(document, dict) else None
        token = auth.get("client_token") if isinstance(auth, dict) else None
        if not isinstance(token, str) or not token or len(token) > 4096:
            raise Refusal("attester_unavailable")
        self._token = token

    def revoke(self) -> None:
        """Best effort, never raises: the token is short-lived anyway."""
        token, self._token = self._token, None
        if token is None:
            return
        try:
            self._call("auth/token/revoke-self", {}, token=token)
        except Refusal:
            pass

    def sign(self, message: bytes) -> str:
        """Standard base64 of the raw 64-byte Ed25519 signature, verified locally."""
        if self._token is None:
            raise Refusal("attester_unavailable")
        document = self._call(
            f"{self._config.transit_mount}/sign/{self._config.transit_key}",
            {"input": base64.b64encode(message).decode("ascii")},
            token=self._token,
        )
        data = document.get("data") if isinstance(document, dict) else None
        text = data.get("signature") if isinstance(data, dict) else None
        found = _TRANSIT_SIGNATURE.fullmatch(text) if isinstance(text, str) else None
        if found is None:
            raise Refusal("attester_signature_invalid")
        try:
            raw = base64.b64decode(found[1], validate=True)
            key = base64.b64decode(self._config.public_key_base64, validate=True)
            if len(raw) != 64:
                raise ValueError
            Ed25519PublicKey.from_public_bytes(key).verify(raw, message)
        except (InvalidSignature, ValueError):
            raise Refusal("attester_signature_invalid") from None
        return cast("str", base64.b64encode(raw).decode("ascii"))
