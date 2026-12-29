"""Lines fetched from a bank through a connection: a made-up bank stands behind
the integrator's own connector, the account is tied on its page, the flow is on,
one read brings two lines, the task runner holds them, and a second read adds
nothing. On the statement pages the day and the suggestions open, and the
charge is booked to an account. Nothing leaves this process. Written new, not
run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from dotmac_banking import statement_feed
from dotmac_banking.day_view import day_section
from dotmac_banking.matching import suggestions_section
from dotmac_banking.models import BankStatement, BankStatementLine
from dotmac_connector_mono import API_SECRET_KEY, CAPABILITY_ID, MonoPlugin
from dotmac_durable_timers import worker
from dotmac_durable_timers.models import SCHEMA as TIMERS_SCHEMA
from dotmac_integration import (
    CapabilityRegistry,
    ConnectorRegistry,
    NetworkTarget,
    add_binding,
    create_draft,
    enable,
    ensure_polling_checkpoint,
    flows,
    put_config_revision,
    put_connector_secret,
    set_binding_enabled,
    tasks,
)
from dotmac_integration.models import TenantInboxReceipt
from dotmac_kernel import settings_crypto as sc
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select, text, update

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, carry_out, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import SETUP
from tests.test_integration_organisation_pg import _activate, _key

_THEIRS = "made-up-account"


#: The super administrator, who holds every right.
BOSS = ("first administrator", "staff")
#: Who may change a bank account ties it to its feed (D-1371).
MONEY = ("the head of finance", "head_of_finance")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def app_key(database: dict[str, str]) -> Iterator[None]:
    """The key the connection's secret is sealed with, made for this run."""
    key = _key("ak-walk")
    sc.install_app_keys([key])
    _activate(database["super"], key.key_id)
    yield
    sc.clear_app_keys()


def _bank(
    day: str,
    more: list[dict[str, object]],
    changed: dict[str, dict[str, object]],
) -> httpx.MockTransport:
    def answer(request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith("/transactions"):
            return httpx.Response(200, json={"data": {"id": _THEIRS}})
        lines = [
            {"id": "t-1", "amount": 4000, "type": "credit", "date": day},
            {"id": "t-2", "amount": 1500, "type": "debit", "date": day},
        ]
        said = [{**x, **changed.get(str(x["id"]), {})} for x in lines + more]
        return httpx.Response(200, json={"data": said, "meta": {}})

    return httpx.MockTransport(answer)


@pytest.mark.journey("E27")
@pytest.mark.journey("E26", part=True)
def test_lines_are_fetched_through_a_connection(cast: Cast, app_key: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    #: what the bank says later
    more: list[dict[str, object]] = []
    #: what the bank says otherwise of a line it has said
    changed: dict[str, dict[str, object]] = {}
    day = f"{today.isoformat()}T09:00:00Z"
    tomorrow = f"{(today + timedelta(days=1)).isoformat()}T09:00:00Z"
    registry = ConnectorRegistry((MonoPlugin(transport=_bank(day, more, changed)),))
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        ledger = open_account(ctx, held, "bank", "asset")
        charges = open_account(ctx, held, "charges", "cost")
    with cast.acting("treasury", "head_of_finance") as ctx:
        given = {"currency_code": "NGN", "cash_account_ref": ledger}
        make(ctx, held, f"{key}:bank", "bank", "bank_account", given=given)
    account = UUID(held.ids["bank"])

    def session():  # type: ignore[no-untyped-def]
        return tenant_session(cast.engine, cast.organisation)

    with session() as db:
        connection = create_draft(
            db,
            registry=registry,
            connector_key="mono",
            name=f"bank {held.run[:8]}",
            tenant_id=cast.organisation,
        )
        targets = (NetworkTarget("192.0.2.0/24", "tcp", 443, 443),)
        put_connector_secret(
            db, connection, "bank-key", "made-up-secret", network_targets=targets
        )
        binding = add_binding(
            db, connection, registry=registry, capability_id=CAPABILITY_ID
        )
        put_config_revision(
            db,
            connection,
            registry=registry,
            config={
                "account_id": _THEIRS,
                "currency": "NGN",
                "page_size": 50,
                "start_date": today.strftime("%d-%m-%Y"),
            },
            secret_refs={API_SECRET_KEY: "bank-key"},
            network_targets=targets,
        )
        enable(
            db,
            connection,
            registry=registry,
            secrets={API_SECRET_KEY: "made-up-secret"},
        )
        set_binding_enabled(db, connection, binding, registry=registry, enabled=True)
        checkpoint = ensure_polling_checkpoint(
            db,
            capability_binding_id=binding.id,
            job_key="transactions",
            registry=registry,
            tenant_id=cast.organisation,
        ).checkpoint.id
        connection_id = connection.id

    with cast.acting(*MONEY) as ctx:
        carry_out(
            ctx,
            kind("bank_account").model,
            "tie_feed",
            account,
            key=f"{key}:tie",
            values={"connection": str(connection_id)},
        )
    with cast.acting(*BOSS) as ctx:
        flows.set_flow_settings(
            ctx.db,
            tenant_id=ctx.tenant_id,
            connection_id=connection_id,
            flow_code=statement_feed.BANK_LINES.code,
            given={
                "enabled": True,
                "interval_seconds": 0,
                "batch_limit": 50,
                "max_retry_wait_seconds": 900,
                "max_lag_minutes": 15,
            },
            actor_party_id=ctx.actor_id,
        )

    class _Sessions:
        transaction = staticmethod(session)

    class _Runtime:
        def tenant_session(self, tenant_id: UUID):  # type: ignore[no-untyped-def]
            return tenant_session(cast.engine, tenant_id)

    contract = statement_feed.feed_contract("example")

    def fetch(waiting_over: int = 0) -> None:
        """``waiting_over``: how many records this read has to set aside."""
        with (
            planted(tasks, "connector_registry", lambda: registry),
            planted(
                tasks, "capability_registry", lambda: CapabilityRegistry((contract,))
            ),
        ):
            said = tasks.poll(
                _Sessions(),
                tasks.PollArgs(checkpoint_id=checkpoint),
                SimpleNamespace(tenant_id=cast.organisation),
            )
        assert (said["outcome"], said["set_aside"]) == ("read", waiting_over), said
        _run_queued(cast, _Runtime(), account)

    def lines() -> dict[str, BankStatementLine]:
        with cast.acting("reconciler", "accountant") as ctx:
            found = ctx.db.scalars(
                select(BankStatementLine)
                .join(
                    BankStatement,
                    BankStatement.id == BankStatementLine.statement_id,
                )
                .where(BankStatement.account_id == account)
            ).all()
            return {f"{one.amount:.2f}": one for one in found}

    fetch()
    held_lines = lines()
    assert sorted(held_lines) == ["15.00", "40.00"], sorted(held_lines)
    fetch()
    assert len(lines()) == 2, "the same lines were taken twice"

    # untied: a new line waits at the connection and is given up
    with cast.acting(*MONEY) as ctx:
        carry_out(
            ctx,
            kind("bank_account").model,
            "untie_feed",
            account,
            key=f"{key}:untie",
        )
    more.append({"id": "t-3", "amount": 700, "type": "credit", "date": day})
    fetch(waiting_over=1)
    assert len(lines()) == 2

    def waiting() -> list[str]:
        with session() as db:
            return list(
                db.scalars(
                    select(TenantInboxReceipt.state).where(
                        TenantInboxReceipt.installation_id == connection_id,
                        TenantInboxReceipt.state != "processed",
                    )
                )
            )

    assert waiting() == ["retryable"]
    with session() as db:  # stands in for the give-up time passing
        db.execute(
            update(TenantInboxReceipt)
            .where(
                TenantInboxReceipt.installation_id == connection_id,
                TenantInboxReceipt.state == "retryable",
            )
            .values(state="dead_letter", next_attempt_at=None)
        )
    with cast.acting(*MONEY) as ctx:
        carry_out(
            ctx,
            kind("bank_account").model,
            "tie_feed",
            account,
            key=f"{key}:tie-again",
            values={"connection": str(connection_id)},
        )
    assert waiting() == ["verified"]
    fetch()
    assert sorted(lines()) == ["15.00", "40.00", "7.00"], sorted(lines())

    charge = held_lines["15.00"]
    with cast.acting("reconciler", "accountant") as ctx:
        assert day_section(ctx, str(charge.statement_id), limit=20, offset=0)
        suggestions_section(ctx, str(charge.statement_id), limit=20, offset=0)
    with cast.acting("finance", "head_of_finance") as ctx:
        carry_out(
            ctx,
            BankStatementLine,
            "book_to_account",
            charge.id,
            key=f"{key}:charge",
            values={"ledger_account": charges},
        )
    with cast.acting("accounts", "accountant") as ctx:
        assert balance(ctx, charges) == Decimal("15.00")

    # said again with a category filled in: kept, and nothing is set aside
    changed["t-2"] = {"category": "bank_charges"}
    fetch()
    before = lines()["15.00"]
    assert before.is_matched and len(lines()) == 3
    # said again with another amount, another day, other words: each is set
    # aside and shown at the connection; the held line and its match stay
    for otherwise in (
        {"amount": 150000},
        {"date": tomorrow},
        {"narration": "Another payer"},
    ):
        changed["t-2"] = {"category": "bank_charges", **otherwise}
        fetch(waiting_over=1)
        now = lines()
        assert sorted(now) == ["15.00", "40.00", "7.00"], sorted(now)
        line = now["15.00"]
        assert (line.id, line.transaction_date, line.description, line.is_matched) == (
            before.id,
            before.transaction_date,
            before.description,
            True,
        )

    # untied on the account's page: no more lines come by the connection, and
    # what came in stays
    with cast.acting(*MONEY) as ctx:
        carry_out(
            ctx,
            kind("bank_account").model,
            "untie_feed",
            account,
            key=f"{key}:untie-page",
        )
    assert len(lines()) == 3


def _run_queued(cast: Cast, runtime: object, account: UUID) -> None:
    """What the task runner does with the lines one read queued."""
    wanted = f"%banking.feed:{account}:%"
    while True:
        token = uuid4()
        with tenant_session(cast.engine, cast.organisation) as db:
            found = db.execute(
                text(
                    f"UPDATE {TIMERS_SCHEMA}.task_runs SET status = 'running',"  # noqa: S608
                    " run_token = :token, wake_event_id = NULL,"
                    " lease_until = now() + interval '90 seconds'"
                    f" WHERE id = (SELECT id FROM {TIMERS_SCHEMA}.task_runs"
                    " WHERE dedupe_key LIKE :key AND status NOT IN"
                    " ('succeeded', 'failed', 'running') LIMIT 1)"
                    " RETURNING id, args"
                ),
                {"token": token, "key": wanted},
            ).first()
        if found is None:
            return
        outcome = worker.execute(
            runtime,
            None,
            tenant_id=cast.organisation,
            run_id=found.id,
            token=token,
            attempt=1,
            kind="task",
            task="banking:take_feed_line",
            args=dict(found.args),
        )
        assert outcome["outcome"] == "succeeded", outcome
