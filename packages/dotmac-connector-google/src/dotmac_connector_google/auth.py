"""Google's sign-in for reading: a kept refresh token buys a short access."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

import httpx
from dotmac_integration.reads import asked, refused, text, unusable
from dotmac_integration.spi import SecretBindingDeclaration

TOKEN_HOST: Final = "www.googleapis.com"
_TOKEN_URL: Final = f"https://{TOKEN_HOST}/oauth2/v3/token"  # nosec B105
CLIENT_ID: Final = "client_id"
CLIENT_SECRET: Final = "client_secret"  # nosec B105
REFRESH_TOKEN: Final = "refresh_token"  # nosec B105

SIGN_IN: Final = tuple(
    SecretBindingDeclaration(name=name, required=False, description=said)
    for name, said in (
        (CLIENT_ID, "The Google app's client id, for reading."),
        (CLIENT_SECRET, "The Google app's client secret."),
        (REFRESH_TOKEN, "The refresh token of the person who allowed the reading."),
    )
)


def signed_in(client: httpx.Client, secrets: Mapping[str, str]) -> dict[str, str]:
    """The header of a signed-in call."""
    held = {name: secrets.get(name) or "" for name in (CLIENT_ID, CLIENT_SECRET)}
    held[REFRESH_TOKEN] = secrets.get(REFRESH_TOKEN) or ""
    if not all(held.values()):
        raise refused("access_material_unavailable")
    answer = asked(
        client, "POST", _TOKEN_URL, form={**held, "grant_type": "refresh_token"}
    )
    token = text(answer.get("access_token"))
    if not token:
        raise unusable("no_access_given")
    return {"authorization": f"Bearer {token}"}
