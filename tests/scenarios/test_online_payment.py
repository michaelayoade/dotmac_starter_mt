"""A customer pays an invoice online: asked, pays on the provider's page, the
provider calls with its signature, is asked what really came in, and the money
is booked.

The connectors are the real Paystack ones. Only their transport is replaced:
what Paystack would answer is made up here and nothing is contacted. The
connections are set up by the integrator's own services and the call goes
through its held calls. What the job runner would run is run here, one task
after the other. Written new, not run.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import dotmac_kernel.settings_crypto as sc
import httpx
import pytest
from dotmac_connector_paystack.checkout import PaystackCheckoutConnector
from dotmac_connector_paystack.plugin import PaystackConnector
from dotmac_integration import (
    checks,
    connections,
    connector_source,
    engine_context,
    held_calls,
    lifecycle,
    payments,
    tasks,
)
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_integration.ingress import EndpointAddress
from dotmac_integration.planes import bindings, deliveries
from dotmac_integration.spi import IngressRequest
from dotmac_integration.task_args import ReceiveArgs, SendArgs
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_money_flows.provider_money import (
    INTENT_CAPABILITY,
    NOTICE_CAPABILITY,
    AskArgs,
    provider_payment,
)
from dotmac_payments.models import PaymentAsk
from sqlalchemy import select

from tests.scenarios.invoiced import TOTAL, _typed_invoice, invoiced
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.queued import money_settles
from tests.scenarios.roles import ASKER, FINANCE, SETUP
from tests.scenarios.test_transfer_proof import invoice_of
from tests.test_integration_organisation_pg import _activate, _key

PAGE = "https://pay.example/made-up"

#: What the made-up provider keeps.
FEE = Decimal("1.50")
PAYOUTS = frozenset({"payments.payout.read", "payments.payout.record"})

# made up, and built so that no scanner takes them for real ones
_API_KEY = "sk_" + "live_" + "madeup"
_SIGNING = "made-up-signing-" + "value"


class _Paystack:
    """What the provider's server would answer; no network."""

    def __init__(self, down: int, total: Decimal) -> None:
        self.total = total
        #: how many times it fails before it takes a new payment
        self.down = down
        self.paid = False
        self.asked_to_start = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.paystack.co", request.url
        assert request.headers["authorization"] == f"Bearer {_API_KEY}"
        if request.url.path == "/transaction/initialize":
            self.asked_to_start += 1
            wanted = Decimal(str(json.loads(request.content)["amount"]))
            assert wanted == self.total * 100, f"asked for {wanted}"
            if self.down:
                self.down -= 1
                return httpx.Response(503, json={"status": False})
            answer = {"authorization_url": PAGE}
            return httpx.Response(200, json={"status": True, "data": answer})
        head, _, reference = request.url.path.rpartition("/")
        assert head == "/transaction/verify", request.url
        if not self.paid:
            said = {"status": False, "message": "Transaction reference not found"}
            return httpx.Response(404, json=said)
        return httpx.Response(
            200, json={"status": True, "data": _transaction(reference, self.total)}
        )


def _transaction(reference: str, total: Decimal) -> dict[str, object]:
    return {
        "id": 4001,
        "domain": "live",
        "status": "success",
        "reference": reference,
        "amount": int(total * 100),
        "fees": int(FEE * 100),
        "currency": "NGN",
        "paid_at": datetime.now(UTC).isoformat(),
    }


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    key = _key("ak-walk")  # a made-up app key, to seal what the provider sends
    sc.install_app_keys([key])
    _activate(database["super"], key.key_id)
    yield made
    sc.clear_app_keys()
    made.close()


@pytest.mark.journey("E16", "J34")
@pytest.mark.journey("J80")
@pytest.mark.journey("E29")
def test_an_invoice_is_paid_online(cast: Cast) -> None:
    paid_online(cast, _desk_asks)


def paid_online(
    cast: Cast,
    asks: Callable[[Cast, Held, str, Callable[[ListContext], None]], str],
    *,
    down: int = 0,
    then: Callable[[Cast, Callable[[], int]], None] | None = None,
    invoices: int = 1,
) -> None:
    """A payment at the provider, whoever asks for it, of 107.50 for each of
    ``invoices``; the provider fails
    ``down`` times before it takes the request. ``then`` goes on inside the walk
    with a press that makes the provider call again, word for word."""
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    for more in range(2, invoices + 1):
        _typed_invoice(cast, held, f"{key}:{more}")
    paystack = _Paystack(down, Decimal(TOTAL) * invoices)
    transport = httpx.MockTransport(paystack)
    registry = ConnectorRegistry(
        (
            PaystackCheckoutConnector(transport=transport),
            PaystackConnector(transport=transport),
        )
    )

    def installed() -> ConnectorRegistry:
        return registry

    sessions = SimpleNamespace(
        transaction=lambda: tenant_session(cast.engine, cast.organisation)
    )
    context = SimpleNamespace(tenant_id=cast.organisation)
    connector_source.install_connector_source(installed)
    try:
        # the worker reads the installed connectors itself, past the source
        with (
            planted(tasks, "discover", installed),
            planted(connector_source, "discover", installed),
        ):
            _walk(cast, held, key, paystack, registry, sessions, context, asks, then)
    finally:
        connector_source.install_connector_source(None)


def _sender(
    paystack: _Paystack, sessions: SimpleNamespace, context: SimpleNamespace
) -> Callable[[ListContext], None]:
    """What was queued for the provider by the ask of ``ctx``'s organisation,
    sent again by the same task for as long as the provider fails."""

    def queued(ctx: ListContext) -> None:
        sent = deliveries(ctx.tenant_id)
        delivery = ctx.db.scalars(
            select(sent.id).where(sent.event_type == payments.PAYMENT_EVENT)
        ).one()
        times = paystack.down + 1
        for attempt in range(1, times + 1):
            with engine_context.running_in_task():
                result = tasks.send(sessions, SendArgs(delivery_id=delivery), context)
            assert (result["outcome"] == "delivered") == (attempt == times), result
        assert paystack.asked_to_start == times

    return queued


def _desk_asks(
    cast: Cast, held: Held, key: str, send: Callable[[ListContext], None]
) -> str:
    with cast.staff("desk", ASKER) as ctx:
        make(
            ctx,
            held,
            f"{key}:ask",
            "ask",
            "payment_ask",
            given={
                "invoice": str(invoice_of(ctx, held)),
                "payer_contact": "payer@example.com",
            },
        )
        reference = ctx.db.get(PaymentAsk, UUID(held.ids["ask"])).reference
    with cast.staff("desk", ASKER) as ctx:
        send(ctx)
    with cast.staff("desk", ASKER) as ctx:
        act(ctx, held, f"{key}:link", "ask", "payment_ask", "get_link")
        ctx.db.flush()
        assert ctx.db.get(PaymentAsk, UUID(held.ids["ask"])).checkout_url == PAGE
    return reference


def _connect(
    ctx: ListContext,
    registry: ConnectorRegistry,
    connector: str,
    *,
    given: dict[str, str],
    passwords: dict[str, str],
    wanted: tuple[str, ...],
    reaches: str = "real",
) -> tuple[object, dict[str, object]]:
    """One connection, enabled with the capabilities wanted."""
    connection = connections.save(
        ctx.db,
        tenant_id=ctx.tenant_id,
        registry=registry,
        connection_id=None,
        connector_key=connector,
        name=f"Made-up {connector}",
        given=given,
        allowed_range="",
        passwords=passwords,
        actor_party_id=UUID(ctx.actor_id),
        reaches=reaches
        if connections.asks_reaches(registry.plugin(connector).manifest)
        else "",
    )
    lifecycle.enable(ctx.db, connection, registry=registry, actor=ctx.actor_id)
    bound = bindings(ctx.tenant_id)
    rows = {
        row.capability_id: row
        for row in ctx.db.scalars(
            select(bound).where(bound.installation_id == connection.id)
        )
    }
    assert set(wanted) <= set(rows), "not every capability was set up"
    for capability in wanted:
        lifecycle.set_binding_enabled(
            ctx.db,
            connection,
            rows[capability],
            registry=registry,
            enabled=True,
            actor=ctx.actor_id,
        )
    return connection, rows


def say_same_account(cast: Cast, held: Held, key: str) -> None:
    """The one open question about a connection, answered "same" by a person."""
    with cast.acting("first administrator", "staff") as ctx:
        model = kind("provider_report_account").model
        row = ctx.db.scalars(select(model).where(model.answer.is_(None))).one()
        held.ids["account_question"] = str(row.id)
        act(
            ctx,
            held,
            f"{key}:same-account",
            "account_question",
            "provider_report_account",
            "same",
            values={"why": "The same merchant account."},
        )


def _walk(
    cast: Cast,
    held: Held,
    key: str,
    paystack: _Paystack,
    registry: ConnectorRegistry,
    sessions: SimpleNamespace,
    context: SimpleNamespace,
    asks: Callable[[Cast, Held, str, Callable[[ListContext], None]], str],
    then: Callable[[Cast, Callable[[], int]], None] | None,
) -> None:
    with cast.staff("setup", SETUP) as ctx:
        me = UUID(ctx.actor_id)
        checkout, _ = _connect(
            ctx,
            registry,
            "paystack_checkout",
            given={"mode": "live"},
            passwords={"api_secret_key": _API_KEY},
            wanted=(INTENT_CAPABILITY, payments.REFERENCE_STATUS),
        )
        checks.set_answers(
            ctx.db,
            checkout,
            offered=[INTENT_CAPABILITY],
            chosen=[INTENT_CAPABILITY],
            actor_party_id=me,
        )
        notices, rows = _connect(
            ctx,
            registry,
            "paystack",
            given={},
            passwords={"webhook_signing_secret": _SIGNING},
            wanted=(NOTICE_CAPABILITY,),
        )
        address = connections.new_callback_key(
            ctx.db,
            notices,
            rows[NOTICE_CAPABILITY].id,
            registry=registry,
            actor_party_id=me,
        )

    reference = asks(cast, held, key, _sender(paystack, sessions, context))

    def calls(body: bytes, signed_with: str) -> None:
        signature = hmac.new(signed_with.encode(), body, hashlib.sha512).hexdigest()
        held_calls.hold_call(
            sessions.transaction,
            endpoint=EndpointAddress(address),
            request=IngressRequest(
                raw_body=body,
                headers={"x-paystack-signature": signature},
                params={},
            ),
            registry=registry,
            tenant_id=cast.organisation,
        )

    def worked() -> int:
        with engine_context.running_in_task():
            return tasks.receive_callbacks(sessions, ReceiveArgs(), context)["applied"]

    # a call somebody else signed changes nothing
    paid = {"event": "charge.success", "data": _transaction(reference, paystack.total)}
    body = json.dumps(paid).encode()
    calls(body, "not-the-signing-value")
    assert worked() == 0, "a forged call was applied"

    # the payer pays on the provider's page: it calls, and can then be asked
    paystack.paid = True
    calls(body, _SIGNING)
    assert worked() == 1
    # the provider calls again with the same event: taken in, never money twice
    calls(body, _SIGNING)
    worked()

    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:cash"]) == 0, "a call is not money"
    asked = AskArgs(
        reference=reference,
        said_amount=paystack.total,
        said_currency="NGN",
        said_provider="PAYSTACK",
    )
    with engine_context.running_in_task():
        first = provider_payment(sessions, asked, context)
        again = provider_payment(sessions, asked, context)
    money_settles(cast)  # one payment, not two
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == 0, f"owing: {first}"
        assert balance(ctx, held.ids["account:cash"]) == paystack.total, again
    # the second connection is the same merchant account: a person says so,
    # else payouts wait
    say_same_account(cast, held, key)
    # the provider pays out what it took, less its fee; recording it asks the
    # person's own grant
    cast.hired("payouts clerk", "head_of_finance")
    with cast.staff("payouts clerk", PAYOUTS) as ctx:
        run_action(
            ctx,
            kind("payout").kind.declared.spec,
            "record",
            "",
            {
                "provider": "PAYSTACK",
                "reference": f"po-{held.run[:8]}",
                "currency": "NGN",
                "net": str(paystack.total - FEE),
                "day": datetime.now(UTC).date().isoformat(),
                "lines": f"{reference} {paystack.total}",
                "bank_account": "",
            },
            None,
            key=f"{key}:payout",
        )
    with cast.staff("finance", FINANCE) as ctx:
        row = ctx.db.scalars(select(kind("payout").model)).one()
        assert row.net_amount == paystack.total - FEE
    if then is not None:

        def again_word_for_word() -> int:
            calls(body, _SIGNING)
            return worked()

        then(cast, again_word_for_word)
