"""The provider's call never comes. Its own list is read by the connection, the
payment on it is asked about and booked once; the payout is then recorded, the
difference shows on the bank account's page with its cause, and naming the bank
books it: the fee is a cost and nothing is left unexplained.

Stood in: what the provider's server answers. Nothing is contacted. What the job
runner would run is run here. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import dotmac_kernel.settings_crypto as sc
import httpx
import pytest
from dotmac_banking.ledger_compare import account_section
from dotmac_connector_paystack.checkout import PaystackCheckoutConnector
from dotmac_connector_paystack.plugin import PaystackConnector
from dotmac_durable_timers.models import SCHEMA as TIMERS_SCHEMA
from dotmac_integration import (
    checks,
    connections,
    connector_source,
    engine_context,
    flows,
    payments,
    tasks,
)
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_integration.planes import checkpoints
from dotmac_kernel.booking import Compared
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_money_flows.ledger_compare import compared
from dotmac_money_flows.provider_money import (
    INTENT_CAPABILITY,
    LISTED,
    NOTICE_CAPABILITY,
    AskArgs,
    provider_payment,
)
from dotmac_payments.models import PaymentAsk, ProviderReport
from sqlalchemy import select, text

from tests.scenarios import books
from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.queued import money_settles
from tests.scenarios.test_online_payment import (
    _API_KEY,
    _SIGNING,
    FEE,
    PAGE,
    _connect,
    _Paystack,
    _sender,
    _transaction,
    say_same_account,
)
from tests.scenarios.test_transfer_proof import invoice_of
from tests.test_integration_organisation_pg import _activate, _key

ADMIN = ("the administrator", "admin")
#: The first administrator holds every right; the books' set-up is theirs.
BOSS = ("first administrator", "staff")
CLERK = ("the clerk", "receivables_clerk")
HEAD = ("finance head", "head_of_finance")
BOOKS = ("reconciler", "accountant")
_SOURCE = "payments:PAYSTACK"


class _Listing(_Paystack):
    """The same made-up provider, which also lists what it took."""

    reference = ""
    listed = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path != "/transaction":
            return super().__call__(request)
        assert request.url.host == "api.paystack.co", request.url
        assert request.headers["authorization"] == f"Bearer {_API_KEY}"
        self.listed += 1
        found = [_transaction(self.reference, self.total)] if self.paid else []
        return httpx.Response(
            200, json={"status": True, "data": found, "meta": {"pageCount": 1}}
        )


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    key = _key("ak-walk-list")  # a made-up app key, to seal the provider's lines
    sc.install_app_keys([key])
    _activate(database["super"], key.key_id)
    yield made
    sc.clear_app_keys()
    made.close()


@pytest.mark.journey("E29")
def test_a_payment_only_the_providers_list_tells_of(cast: Cast) -> None:
    paystack = _Listing(0, Decimal(TOTAL))
    transport = httpx.MockTransport(paystack)
    registry = ConnectorRegistry(
        (
            PaystackCheckoutConnector(transport=transport),
            PaystackConnector(transport=transport),
        )
    )

    def installed() -> ConnectorRegistry:
        return registry

    connector_source.install_connector_source(installed)
    try:
        with (
            planted(tasks, "discover", installed),
            planted(connector_source, "discover", installed),
        ):
            _walk(cast, paystack, registry)
    finally:
        connector_source.install_connector_source(None)


def _connected(cast: Cast, registry: ConnectorRegistry) -> UUID:
    """Both of the provider's connections, and the list switched on."""
    with cast.acting(*ADMIN) as ctx:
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
        notices, _ = _connect(
            ctx,
            registry,
            "paystack",
            given={"mode": "live"},
            passwords={
                "api_secret_key": _API_KEY,
                "webhook_signing_secret": _SIGNING,
            },
            wanted=(NOTICE_CAPABILITY, payments.REFERENCE_STATUS),
        )
        # the connection page's "Payments the provider lists", switched on
        flows.set_flow_settings(
            ctx.db,
            tenant_id=ctx.tenant_id,
            connection_id=notices.id,
            flow_code=LISTED.code,
            given={
                "enabled": True,
                "interval_seconds": 3600,
                "batch_limit": 50,
                "max_retry_wait_seconds": 900,
                "max_lag_minutes": 15,
            },
            actor_party_id=me,
        )
        connections.ready_lists(ctx.db, notices, registry=registry)
        held = checkpoints(ctx.tenant_id)
        return ctx.db.scalars(
            select(held.id).where(held.job_key == LISTED.resource)
        ).one()


def _asked_from_the_list(ctx: ListContext) -> list[dict[str, object]]:
    return [
        dict(row.args)
        for row in ctx.db.execute(
            text(
                f"SELECT args FROM {TIMERS_SCHEMA}.task_runs"  # noqa: S608
                " WHERE dedupe_key LIKE :key"
            ),
            {"key": "%money_flows.ask:%"},
        )
    ]


def _held_by_the_provider(
    ctx: ListContext, bank_account: str
) -> tuple[list[str], Compared]:
    """The lines of the bank account's page about the provider, and the figures
    they are made of."""
    lines = [
        entry.text
        for entry in account_section(ctx, bank_account, limit=50, offset=0)
        if entry.text.startswith("Held by PAYSTACK (NGN)")
    ]
    assert lines, "the page doesn't say what the provider holds"
    assert not any("not compared" in line for line in lines), lines
    found = [
        one
        for one in compared(ctx.db, ctx.tenant_id, datetime.now(UTC).date())
        if one.name == "Held by PAYSTACK"
    ]
    assert len(found) == 1, found
    return lines, found[0]


def _walk(cast: Cast, paystack: _Listing, registry: ConnectorRegistry) -> None:
    held = Held()
    key = f"walk:{held.run}"
    sessions = SimpleNamespace(
        transaction=lambda: tenant_session(cast.engine, cast.organisation)
    )
    context = SimpleNamespace(tenant_id=cast.organisation)
    checkpoint = _connected(cast, registry)
    invoiced(cast, held, key, "postpaid")

    # the books: the provider's own account, its fee, the bank
    with cast.acting(*BOSS) as ctx:
        provider = books.open_account(ctx, held, "paystack", "asset")
        act(
            ctx,
            held,
            f"{key}:provider-cash",
            "own:paystack",
            "account",
            "cash",
            values={"counts": "yes"},
        )
        books.use_for(
            ctx,
            held,
            f"{key}:provider-account",
            "own:paystack",
            "cash",
            "source",
            _SOURCE,
        )
        bank = books.open_account(ctx, held, "bank", "asset")
        fees = books.open_account(ctx, held, "provider fees", "cost")
        books.use_for(
            ctx, held, f"{key}:fee-rule", "own:provider fees", "provider_fee", "source"
        )
    with cast.acting(*HEAD) as ctx:
        make(
            ctx,
            held,
            f"{key}:bank-account",
            "bank_account",
            "bank_account",
            given={"currency_code": "NGN", "cash_account_ref": bank},
        )

    # the invoice is asked for and paid on the provider's page
    with cast.acting(*CLERK) as ctx:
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
    with cast.acting(*CLERK) as ctx:
        _sender(paystack, sessions, context)(ctx)
    with cast.acting(*CLERK) as ctx:
        act(ctx, held, f"{key}:link", "ask", "payment_ask", "get_link")
        ctx.db.flush()
        assert ctx.db.get(PaymentAsk, UUID(held.ids["ask"])).checkout_url == PAGE

    def read_the_list() -> None:
        with engine_context.running_in_task():
            said = tasks.poll(
                sessions, tasks.PollArgs(checkpoint_id=checkpoint), context
            )
        assert said["outcome"] == "read", said

    # nothing paid yet: the list is empty and leads to no question
    read_the_list()
    with cast.acting(*BOOKS) as ctx:
        assert not _asked_from_the_list(ctx)

    # paid; the call never comes
    paystack.reference, paystack.paid = reference, True
    read_the_list()
    with cast.acting(*BOOKS) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == Decimal(TOTAL)
        assert balance(ctx, provider) == 0, "the list itself booked money"
        questions = _asked_from_the_list(ctx)
    assert len(questions) == 1, questions
    with engine_context.running_in_task():
        first = provider_payment(sessions, AskArgs(**questions[0]), context)
    money_settles(cast)
    read_the_list()
    assert paystack.listed == 3
    with cast.acting(*BOOKS) as ctx:
        assert len(_asked_from_the_list(ctx)) == 1, "the same line asked again"
        assert balance(ctx, held.ids["account:receivable"]) == 0, first
        assert balance(ctx, provider) == Decimal(TOTAL), first
        assert balance(ctx, held.ids["account:cash"]) == 0
        _, figures = _held_by_the_provider(ctx, held.ids["bank_account"])
        assert figures.ledger == figures.said == Decimal(TOTAL), figures
        assert figures.unexplained == 0, figures

    # the second connection is the same merchant account: a person says so,
    # else payouts wait
    say_same_account(cast, held, key)

    # the payout, less the fee, before anybody says which bank got it
    with cast.acting(*HEAD) as ctx:
        run_action(
            ctx,
            kind("payout").kind.declared.spec,
            "record",
            "",
            {
                "provider": "PAYSTACK",
                "reference": f"po-{held.run[:8]}",
                "currency": "NGN",
                "net": str(Decimal(TOTAL) - FEE),
                "day": datetime.now(UTC).date().isoformat(),
                "lines": f"{reference} {TOTAL}",
                "bank_account": "",
            },
            None,
            key=f"{key}:payout",
        )
        row = ctx.db.scalars(select(kind("payout").model)).one()
        held.ids["payout"] = str(row.id)
        assert row.not_booked_why == "say the bank account", row.not_booked_why
        assert balance(ctx, bank) == 0 and balance(ctx, fees) == 0
    with cast.acting(*BOOKS) as ctx:
        lines, figures = _held_by_the_provider(ctx, held.ids["bank_account"])
        assert any("payouts recorded, not booked" in line for line in lines), lines
        assert figures.difference != 0 and figures.unexplained == 0, figures

    with cast.acting(*HEAD) as ctx:
        act(
            ctx,
            held,
            f"{key}:book",
            "payout",
            "payout",
            "book",
            values={"bank_account": held.ids["bank_account"]},
        )
    with cast.acting(*BOOKS) as ctx:
        row = ctx.db.get(kind("payout").model, UUID(held.ids["payout"]))
        assert row.not_booked_why in ("", None), row.not_booked_why
        assert balance(ctx, bank) == Decimal(TOTAL) - FEE
        assert balance(ctx, fees) == FEE
        assert balance(ctx, provider) == 0, "the provider holds nothing now"
        _, figures = _held_by_the_provider(ctx, held.ids["bank_account"])
        assert figures.difference == 0 and figures.unexplained == 0, figures
        open_reports = select(ProviderReport).where(ProviderReport.closed_at.is_(None))
        assert not ctx.db.scalars(open_reports).all()
