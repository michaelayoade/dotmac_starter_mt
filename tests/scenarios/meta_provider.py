"""Meta behind a connection a person adds: graph.facebook.com is stood in under
the real connector; the connection, its test and its flow are the pages'.
Written new, not run.

Needs the app key the connection's secrets are sealed with, and the brand's
address (the administrator is invited by a link).

And the other way round: what Meta sends when it calls, signed by Meta's rule
(HMAC-SHA256 of the exact bytes) with a made-up key.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

import httpx
from dotmac_connector_meta_social.plugin import MetaSocialConnector
from dotmac_integration import ConnectorRegistry, connector_source

from tests.scenarios.browser import browsers, not_offered
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.queued import queues_a_run
from tests.scenarios.staff_browser import signs_in

LEADS = "leads_meta_social"
ADVERTS = "adverts_read"
PAGE, FORM = "100", "55"


def signed(body: bytes, key: str) -> dict[str, str]:
    """The headers of Meta's call: the signature over the bytes as sent."""
    found = hmac.new(key.encode(), body, hashlib.sha256).hexdigest()
    return {
        "content-type": "application/json",
        "x-hub-signature-256": f"sha256={found}",
    }


def whatsapp_message(
    *, account: str, number: str, ref: str, text: str, advert: str
) -> bytes:
    """A WhatsApp call with one text message, opened from an advert."""
    message = {
        "from": number,
        "id": ref,
        "timestamp": str(int(time.time())),
        "type": "text",
        "text": {"body": text},
        "referral": {"source_type": "ad", "source_id": advert},
    }
    value = {
        "messaging_product": "whatsapp",
        "metadata": {"phone_number_id": account},
        "contacts": [{"wa_id": number, "profile": {"name": "Walk Writer"}}],
        "messages": [message],
    }
    call = {
        "object": "whatsapp_business_account",
        "entry": [{"id": "200", "changes": [{"field": "messages", "value": value}]}],
    }
    return json.dumps(call).encode()


def graph(
    *,
    leads: tuple[Mapping[str, Any], ...] = (),
    adverts: tuple[Mapping[str, Any], ...] = (),
) -> Callable[[httpx.Request], httpx.Response]:
    """What Meta answers: one form of the page, its leads, the account's days."""

    def answer(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        assert request.method == "GET", "something was sent to Meta"
        if path.endswith("/leadgen_forms"):
            return httpx.Response(
                200, json={"data": [{"id": FORM, "name": "Walk form"}]}
            )
        if path.endswith(f"/{FORM}/leads"):
            return httpx.Response(200, json={"data": list(leads)})
        if path.endswith("/insights"):
            return httpx.Response(200, json={"data": list(adverts)})
        return httpx.Response(404, json={})

    return answer


@contextmanager
def meta_connection(
    cast: Cast,
    held: Held,
    *,
    flow: str,
    account: str,
    answers: Callable[[httpx.Request], httpx.Response],
    again: bool = False,
) -> Iterator[Callable[..., None]]:
    """An administrator adds the connection, tests it, turns it on and switches
    ``flow`` on. Yields one read, as the minute job and the worker make it. The
    connection is paused on its page afterwards. ``again``: after that pause it
    is turned on again, read once more and paused."""
    registry = ConnectorRegistry(
        (MetaSocialConnector(transport=httpx.MockTransport(answers)),)
    )
    connector_source.install_connector_source(lambda: registry)
    try:
        with browsers(cast) as another:
            office = another()
            signs_in(cast, held, office, f"connector admin {held.run[:12]}", "admin")
            new = office.open("/admin/connections/new?kind=meta_social")
            made = office.send(
                new,
                "/admin/connections/new",
                kind="meta_social",
                reaches="real",
                name=f"Walk Meta {held.run[:8]}",
                c_graph_api_version="v21.0",
                c_auth_mode="individual",
                c_timeout_seconds="5",
                c_facebook_page_id=PAGE,
                c_instagram_account_id="200",
                c_ad_account_id=account,
                p_webhook_signing_secret="made-up-signing",
                p_webhook_verify_token="made-up-verify",
                p_facebook_page_access_token="made-up-page",
                p_instagram_login_access_token="made-up-instagram",
                p_meta_oauth_access_token="made-up-adverts",
            )
            assert made.status_code == 303, "the connection was not added"
            address = made.headers["location"]

            def turn_on() -> None:
                with queues_a_run(
                    cast, "integration:connection_test", "connection_test:%"
                ):
                    tried = office.send(
                        office.open(address), f"{address}/test", activate="on"
                    )
                    assert tried.status_code == 303, "the test was not asked for"
                page = office.open(address)
                assert f'{address}/pause"' in page.text, "not turned on"
                drawn = re.search(rf'name="{flow}__version" value="([^"]+)"', page.text)
                assert drawn, f"the page offers no {flow} flow"
                saved = office.send(
                    page,
                    f"{address}/flows/{flow}",
                    **{
                        f"{flow}__version": drawn.group(1),
                        f"{flow}__enabled": "on",
                        f"{flow}__interval_seconds": "0",
                        f"{flow}__batch_limit": "50",
                        f"{flow}__max_retry_wait_seconds": "900",
                        f"{flow}__max_lag_minutes": "15",
                    },
                )
                assert saved.status_code == 303, "the flow was not switched on"

            turn_on()

            def read(outcome: str = "read") -> None:
                with queues_a_run(
                    cast, "integration:poll", "intg.poll:%", outcome=outcome
                ):
                    cast.run_job("integration", "engine_tick")

            def pause() -> None:
                paused = office.send(office.open(address), f"{address}/pause")
                assert paused.status_code == 303, "not paused"

            yield read
            pause()
            if again:
                off = office.open(address)
                not_offered(off, f"{address}/pause", there=f"{address}/test")
                turn_on()
                read()
                pause()
    finally:
        connector_source.install_connector_source(None)
