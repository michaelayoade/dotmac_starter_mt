"""The `DeployHost` of a control plane whose values are entered on its pages.

The app hands in its list of versions; everything else is read from the
platform settings each time it is asked, so a saved page takes effect at once.
This runs in the web app and holds no private key: orders are signed by
`signer`, apart.
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Iterable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from dotmac_kernel.session_runtime import resolve_database_runtime
from dotmac_kernel.settings_resolver import SettingSpec, resolve

from dotmac_deployment_control import settings
from dotmac_deployment_control.host import DeployHost, Releases


def signed_in_platform(
    *, environments: Iterable[str] = (), names: Iterable[str] = ()
) -> bool:
    """The second step, for screens behind the kernel's platform sign-in: a
    platform session exists only once the second step was passed. Never give
    this to anything reached without that sign-in."""
    return True


def _read(spec: SettingSpec[str]) -> str:
    with resolve_database_runtime().platform_session() as db:
        return str(resolve(db, spec, tenant_id=None) or "")


def proves(public_key: str, message: bytes, proof: str) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(
            base64.b64decode(public_key, validate=True)
        ).verify(base64.b64decode(proof, validate=True), message)
    except (InvalidSignature, ValueError):
        return False
    return True


def stored_host(releases: Releases) -> Callable[[], DeployHost]:
    """For `install_deploy_host`."""

    def current() -> DeployHost:
        public = _read(settings.ORDER_PUBLIC_KEY)
        return DeployHost(
            releases=releases,
            second_step=signed_in_platform,
            order_public=base64.b64decode(public) if public else None,
            proves=proves,
            agent_door_hash=_read(settings.AGENT_DOOR_HASH),
            agent_address=_read(settings.AGENT_ADDRESS),
            environments=tuple(
                part.strip()
                for part in _read(settings.ENVIRONMENTS).split(",")
                if part.strip()
            ),
        )

    return current


__all__ = ["proves", "signed_in_platform", "stored_host"]
