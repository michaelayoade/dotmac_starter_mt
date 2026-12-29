"""The files of received messages: only the provider's host, no redirect, never
more than asked for."""

from __future__ import annotations

import base64
from uuid import uuid4

import httpx
from dotmac_connector_meta_social import PLUGIN as META
from dotmac_connector_whatsapp.media_fetch import WhatsAppMediaFetchHandler
from dotmac_integration.spi import QueryRequest, QueryStatus

FETCH = "messaging.media.fetch.v1"
SIGNED = "https://lookaside.fbsbx.com/file?key=example"


def _ask(handler, payload, *, config=None, secrets=None):
    return handler.query(
        QueryRequest(
            installation_id=uuid4(),
            capability_id=FETCH,
            payload={"provider_account_scope": "100", "max_bytes": 10, **payload},
            config=config or {"graph_api_version": "v1.0", "timeout_seconds": 5},
            secrets=secrets or {},
        )
    )


_PAGE = {
    "graph_api_version": "v1.0",
    "auth_mode": "individual",
    "facebook_page_id": "100",
    "timeout_seconds": 5,
}
_TOKEN = {"facebook_page_access_token": "x"}


def _meta(answer, url=SIGNED):
    """The Graph API answers with ``url``; the file host with ``answer``."""
    seen: list[httpx.Request] = []

    def provider(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "graph.facebook.com":
            data = {"data": [{"image_data": {"url": url}}]}
            return httpx.Response(200, json={"attachments": data})
        return answer

    handler = type(META)(httpx.MockTransport(provider)).request_handler_for(FETCH)
    return handler, seen


def _of_message(handler, **payload):
    payload = {"provider_message_id": "m_1", **payload}
    return _ask(handler, payload, config=_PAGE, secrets=_TOKEN)


def test_the_file_is_read_without_access_material() -> None:
    handler, seen = _meta(
        httpx.Response(200, content=b"abc", headers={"content-type": "image/png"})
    )
    found = _of_message(handler)
    assert found.observation["content_base64"] == base64.b64encode(b"abc").decode()
    assert "authorization" in seen[0].headers
    assert "authorization" not in seen[1].headers


def test_an_address_in_the_request_is_never_read() -> None:
    handler, seen = _meta(httpx.Response(200, content=b"abc"))
    found = _ask(handler, {"source_url": SIGNED}, config=_PAGE, secrets=_TOKEN)
    assert found.observation["refused"] == "not_allowed"
    assert not seen


def test_another_host_is_never_asked() -> None:
    for url in (
        "https://files.example.com/a",
        "http://lookaside.fbsbx.com/a",
        "https://lookaside.fbsbx.com.example.com/a",
        "https://user@lookaside.fbsbx.com/a",
        "https://lookaside.fbsbx.com:8443/a",
    ):
        handler, seen = _meta(httpx.Response(200, content=b"abc"), url)
        assert _of_message(handler).observation["refused"] == "not_allowed"
        assert len(seen) == 1


def test_a_redirect_is_not_followed() -> None:
    handler, seen = _meta(
        httpx.Response(302, headers={"location": "https://files.example.com/a"})
    )
    assert _of_message(handler).observation["refused"] == "not_allowed"
    assert len(seen) == 2


def test_more_than_asked_for_is_refused_and_a_missing_file_is_gone() -> None:
    handler, _ = _meta(httpx.Response(200, content=b"x" * 11))
    assert _of_message(handler).observation["refused"] == "too_large"
    handler, _ = _meta(httpx.Response(404))
    assert _of_message(handler).observation["refused"] == "gone"
    assert _of_message(handler, attachment_position=1).observation["refused"] == "gone"


def test_whatsapp_reads_by_id_and_refuses_an_address_elsewhere() -> None:
    seen: list[httpx.Request] = []

    def provider(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"url": "https://files.example.com/a"})

    handler = WhatsAppMediaFetchHandler(httpx.MockTransport(provider))
    token = {"access_token": "x"}
    found = _ask(handler, {"provider_media_id": "77"}, secrets=token)
    assert found.observation["refused"] == "not_allowed"
    assert len(seen) == 1  # the other host never saw the token
    assert _ask(handler, {"source_url": SIGNED}, secrets=token).observation[
        "refused"
    ] == ("not_allowed")
    assert _ask(handler, {"provider_media_id": "77"}).status is (
        QueryStatus.UNAUTHORIZED_PROVIDER_SESSION
    )
