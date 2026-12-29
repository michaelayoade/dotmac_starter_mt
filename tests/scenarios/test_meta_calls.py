"""Meta calls in: a WhatsApp message from somebody outside reaches the inbox by
Meta's own signed call.

The connection is added, tested and turned on at its page, and the address Meta
calls is made there. Meta asks its question and then calls over HTTP, signing
with the connection's key (made up, as Meta's rule describes); what the worker
would run is run here; the agent reads the message on the conversation's page.
The same call twice keeps one message and a call signed with another key keeps
none. Nothing is contacted. Written new, not run.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from urllib.parse import urlsplit
from uuid import UUID

import httpx
import pytest
from dotmac_connector_whatsapp.plugin import WhatsAppConnector
from dotmac_inbox import Message
from dotmac_inbox.models import Conversation
from dotmac_integration import ConnectorRegistry, connector_source
from dotmac_integration.held_calls import held_calls_of
from dotmac_kernel import settings_crypto as sc
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import func, select

from tests.scenarios.browser import Browser, browsers, said
from tests.scenarios.connection_page import added_on_page
from tests.scenarios.hired_staff import own_address
from tests.scenarios.journey import Held
from tests.scenarios.meta_provider import signed, whatsapp_message
from tests.scenarios.people import Cast
from tests.scenarios.queued import run_queued
from tests.scenarios.staff_browser import signs_in
from tests.test_integration_organisation_pg import _activate, _key

__all__ = ["own_address"]

#: Made up; the number of the company that is called, too.
_SIGNING = "made-up-" + "signing"
_VERIFY = "made-up-" + "question"
_ACCOUNT = "100"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def app_key(database: dict[str, str]) -> Iterator[None]:
    """The key the connection's secrets and the held calls are sealed with."""
    key = _key("ak-walk-meta-calls")
    sc.install_app_keys([key])
    _activate(database["super"], key.key_id)
    yield
    sc.clear_app_keys()


def _nothing_leaves(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"something was sent to Meta: {request.url.path}")


@pytest.mark.journey("J80")
def test_meta_s_signed_call_reaches_the_inbox(
    cast: Cast, app_key: None, own_address: None
) -> None:
    held = Held()
    number = f"234{int(held.run[:8], 16):010d}"[:13]
    advert = f"3{int(held.run[:8], 16)}"
    text = f"I saw your advert {held.run[:8]}"
    registry = ConnectorRegistry(
        (WhatsAppConnector(transport=httpx.MockTransport(_nothing_leaves)),)
    )
    connector_source.install_connector_source(lambda: registry)
    try:
        with browsers(cast) as another:
            office = another()
            signs_in(cast, held, office, f"connector admin {held.run[:12]}", "admin")
            path = _address(cast, held, office)
            meta = another()  # no cookie, no sign-in: only the address

            question = {"hub.mode": "subscribe", "hub.challenge": "1158201444"}
            echoed = meta.client.get(
                path, params=question | {"hub.verify_token": _VERIFY}
            )
            assert (echoed.status_code, echoed.text) == (200, "1158201444")
            refused = meta.client.get(
                path, params=question | {"hub.verify_token": "made-up-other"}
            )
            assert refused.status_code == 404, "answered a wrong word"

            def calls(body: bytes, key: str) -> None:
                told = meta.client.post(path, content=body, headers=signed(body, key))
                assert told.status_code == 200, "the call was not taken"
                assert run_queued(
                    cast, "integration:receive", "intg.receive", outcome=None
                ), "no check was queued"
                with cast.staff("setup", frozenset()) as ctx:
                    waiting = ctx.db.scalar(
                        select(func.count()).select_from(held_calls_of(ctx.tenant_id))
                    )
                    assert waiting == 0, "the call still waits to be checked"

            ref = f"wamid.{held.run}"
            body = whatsapp_message(
                account=_ACCOUNT, number=number, ref=ref, text=text, advert=advert
            )
            calls(body, _SIGNING)
            conversation = _kept_once(cast, ref)
            with cast.acting("agent", "agent") as ctx:
                row = ctx.db.get(Conversation, conversation)
                assert row.channel == "whatsapp", row.channel
                assert row.advert_ref == advert, "the advert is not kept"

            # the same call again, byte for byte
            calls(body, _SIGNING)
            assert _kept_once(cast, ref) == conversation

            # somebody else's key: nothing of it is kept
            forged = whatsapp_message(
                account=_ACCOUNT,
                number=number,
                ref=f"{ref}.forged",
                text="Made-up forged words",
                advert=advert,
            )
            calls(forged, "made-up-other-key")
            with cast.acting("agent", "agent") as ctx:
                found = ctx.db.scalars(
                    select(Message.id).where(
                        Message.tenant_id == ctx.tenant_id,
                        Message.supplied_message_ref == f"{ref}.forged",
                    )
                ).all()
                assert not found, "a wrongly signed call was applied"

            desk = another()
            signs_in(cast, Held(), desk, f"agent screen {held.run[:12]}", "agent")
            page = desk.open(f"/admin/records/conversation/{conversation}")
            assert said(page, text), "the agent does not read the message"
            assert not said(page, "Made-up forged words")
    finally:
        connector_source.install_connector_source(None)


def _address(cast: Cast, held: Held, office: Browser) -> str:
    """WhatsApp added on the Connections page, and "Create address" pressed
    there. The path of the address the page then shows."""
    connection = added_on_page(
        cast,
        held,
        office,
        "meta_whatsapp",
        reaches="real",
        c_phone_number_id=_ACCOUNT,
        c_graph_api_version="v21.0",
        c_timeout_seconds="5",
        c_waba_id="200",
        p_access_token="made-up-" + "access",
        p_webhook_signing_secret=_SIGNING,
        p_webhook_verify_token=_VERIFY,
    )
    page = office.open(connection)
    button = re.search(
        rf'action="[^"]*({re.escape(connection)}/callbacks/[0-9a-f-]+)"', page.text
    )
    assert button, "the page offers no address to call"
    made = office.send(page, button.group(1))
    assert made.status_code == 200, "no address was made"
    shown = re.search(r'name="callback_address"[^>]*value="([^"]+)"', made.text)
    assert shown, "the address is not shown"
    return urlsplit(shown.group(1)).path


def _kept_once(cast: Cast, ref: str) -> UUID:
    """The one conversation that holds this message, once."""
    with cast.acting("agent", "agent") as ctx:
        found = ctx.db.scalars(
            select(Message.conversation_id).where(
                Message.tenant_id == ctx.tenant_id,
                Message.supplied_message_ref == ref,
            )
        ).all()
    assert len(found) == 1, f"the message is kept {len(found)} times"
    return found[0]
