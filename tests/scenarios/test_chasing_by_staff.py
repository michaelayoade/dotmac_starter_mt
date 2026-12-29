"""Overdue and reminders, postpaid: an unpaid invoice is noticed, the reminder
leaves by mail, staff send one more, stop chasing over the ticked cases and take
it up again. In a case of its own the service is stopped for what stays unpaid.

The invoice is charged by the run with charging switched on. The mail server is a
stand-in and the days are passed by telling the job it is later. There is no
"close" by hand: a case closes itself when nothing is owed, and Pause is how
staff stop chasing. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import dotmac_kernel.settings_crypto as sc
import pytest
from dotmac_billing.models import BillingDocument
from dotmac_collections import chasing_job, settings
from dotmac_collections.chasing_models import (
    ChasingCase,
    Handling,
    ReachedStep,
)
from dotmac_connector_smtp.bounces import BounceConnector
from dotmac_connector_smtp.plugin import SEND_CAPABILITY, SmtpConnector
from dotmac_customers import contacts
from dotmac_integration import connector_source, engine_context, messages, tasks
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_integration.planes import deliveries
from dotmac_integration.task_args import SendArgs
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.list_bulk import preview_bulk
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party.directory import NewPerson, Reach
from dotmac_subscriptions.models import SubscriptionContract
from dotmac_template_studio.models import NoticeMessage
from sqlalchemy import select

from tests.scenarios.charging_pressed import periods, waiting_is_paid
from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, Missing, carry_out, gap, kind
from tests.scenarios.people import Cast
from tests.scenarios.roles import CHASER, OFFICE, SETUP, of
from tests.scenarios.service_of import make_service
from tests.scenarios.test_email_delivery import FROM, _connect, _Server
from tests.scenarios.test_overdue_and_cut_off import chase, chasing_on, overdue_are
from tests.test_integration_organisation_pg import _activate, _key

_WORD = "made-up-word"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    key = _key("ak-walk")  # a made-up app key, to seal the password
    sc.install_app_keys([key])
    _activate(database["super"], key.key_id)
    yield made
    sc.clear_app_keys()
    made.close()


@pytest.mark.journey("J37")
def test_overdue_reminders_and_chasing_by_staff(
    cast: Cast, reaches_nobody: None
) -> None:
    _with_mail(cast, _walk)


def _with_mail(
    cast: Cast,
    walk: Callable[[Cast, Held, ConnectorRegistry, _Server], None],
) -> None:
    """``walk`` with the made-up mail server installed."""
    server = _Server()
    registry = ConnectorRegistry(
        (SmtpConnector(transport=server), BounceConnector())  # type: ignore[arg-type]
    )

    def installed() -> ConnectorRegistry:
        return registry

    connector_source.install_connector_source(installed)
    try:
        with (
            planted(tasks, "discover", installed),
            planted(connector_source, "discover", installed),
        ):
            walk(cast, Held(), registry, server)
    finally:
        connector_source.install_connector_source(None)


def _owing_company(
    cast: Cast, held: Held, registry: ConnectorRegistry, *, told: bool = True
) -> str:
    """A postpaid customer with a service, its invoice charged by the run, who
    is told by mail at the address returned."""
    key = f"walk:{held.run}"
    address = f"payer-{held.run[:8]}@example.com"
    invoiced(cast, held, key, "postpaid", service=True, by_run=True)
    waiting_is_paid(cast)  # both runs, as a company that charges has them
    make_service(cast, held, key)
    cast.run_job("services", "run_services")
    if told:
        _who_is_told(cast, held, address)
    with cast.staff("setup", SETUP) as ctx:
        sender, _ = _connect(
            ctx,
            registry,
            "smtp",
            SEND_CAPABILITY,
            {
                "host": "mail.example.net",
                "address": "192.0.2.25",
                "port": "587",
                "username": "mailer",
                "from_address": f"office@{FROM}",
            },
            {"smtp_password": _WORD},
            reaches="test",
        )
        messages.set_used_for(
            ctx.db, sender, kinds=[], rest=True, actor_party_id=UUID(ctx.actor_id)
        )
    return address


def _case_of(held: Held):  # type: ignore[no-untyped-def]
    account = UUID(held.ids["account_of_customer"])

    def case_of(ctx):  # type: ignore[no-untyped-def]
        return ctx.db.scalars(
            select(ChasingCase).where(
                ChasingCase.tenant_id == ctx.tenant_id,
                ChasingCase.account_id == account,
            )
        ).one()

    return case_of


def _chase_without_stops(cast: Cast, days: int) -> None:
    """The day's chasing, ``days`` from today, at ten: stops stay unoffered."""
    at_ten = datetime.now(UTC).replace(hour=10, minute=0, second=0, microsecond=0)
    later = at_ten + timedelta(days=days)
    with planted(chasing_job, "_now", lambda _db: later):
        cast.run_job("collections", "chase_overdue")


def _days_to_due(cast: Cast, held: Held) -> int:
    """From today to the day the invoice of the period is due."""
    [first] = periods(cast, held)
    with cast.staff("setup", SETUP) as ctx:
        due = ctx.db.scalars(
            select(BillingDocument.due_at).where(BillingDocument.id == first.invoice_id)
        ).one()
        return (due.date() - ctx.now.date()).days


def _walk(cast: Cast, held: Held, registry, server: _Server) -> None:  # type: ignore[no-untyped-def]
    key = f"walk:{held.run}"
    address = _owing_company(cast, held, registry)
    with cast.staff("setup", SETUP) as ctx:
        spec = settings.ON  # chasing on, and nothing about stops
        upsert_by_key(ctx.db, spec.domain, spec.key, "true", tenant_id=ctx.tenant_id)
    case_of = _case_of(held)

    # the invoice is overdue: a case opens and the customer is written to. Three
    # days are played, so that a day off moves the reminder onto one of them.
    due_in = _days_to_due(cast, held)
    for days in range(due_in + 1, due_in + 4):
        _chase_without_stops(cast, days)
    overdue_are(cast, 1, Decimal("107.50"))
    with cast.staff("chaser", of(CHASER)) as ctx:
        assert case_of(ctx).step == ReachedStep.OVERDUE, case_of(ctx).step
        automatic = _mails_of(ctx)
    assert len(automatic) == 1, "not one reminder was queued for the customer"
    _leave(cast, server, list(automatic.values()))
    assert server.taken == [address], "the reminder did not leave"

    # a person sends one more from the ticked case, seeing it first
    spec = kind("chasing_case").kind.declared.spec
    with cast.acting("receivables clerk", "receivables_clerk") as ctx:
        later = replace(ctx, now=ctx.now + timedelta(days=due_in + 5))
        case = str(case_of(ctx).id)
        shown = preview_bulk(later, spec, "remind", [case], key=held.run.encode())
        assert shown.lines, "the invoice to be named is not shown"
        carry_out(later, ChasingCase, "remind", case_of(ctx).id, key=f"{key}:remind")
        added = [d for row, d in _mails_of(ctx).items() if row not in automatic]
    assert added, "no further reminder was made"
    _leave(cast, server, added[:1])
    assert server.taken == [address, address], "the second reminder did not leave"

    # staff stop chasing over the ticked cases: nothing is sent meanwhile
    pausing = of((*CHASER, "collections.chasing_case.pause"))
    why = {"why": "The customer asked for a few days"}
    _bulk(cast, case_of, pausing, held, key, "pause", why)
    with cast.staff("chaser", of(CHASER)) as ctx:
        sent = _mails_of(ctx)
    for days in range(due_in + 6, due_in + 9):
        _chase_without_stops(cast, days)
    with cast.staff("chaser", of(CHASER)) as ctx:
        assert case_of(ctx).handling == Handling.PAUSED, "not paused"
        assert case_of(ctx).step == ReachedStep.OVERDUE, case_of(ctx).step
        assert _mails_of(ctx) == sent, "written to while chasing was paused"
    # and a person can't send one either
    with (
        pytest.raises(ActionRefused, match=r"collections\.reminder\.paused"),
        cast.acting("receivables clerk", "receivables_clerk") as ctx,
    ):
        later = replace(ctx, now=ctx.now + timedelta(days=due_in + 8))
        carry_out(later, ChasingCase, "remind", case_of(ctx).id, key=f"{key}:paused")
    _bulk(cast, case_of, pausing, held, key, "resume", None)
    with cast.staff("chaser", of(CHASER)) as ctx:
        assert case_of(ctx).handling == Handling.CHASING, "not taken up again"


def _mails_of(ctx) -> dict[UUID, UUID]:  # type: ignore[no-untyped-def]
    """Chasing's queued mails: notice row to its dispatch."""
    rows = ctx.db.execute(
        select(NoticeMessage.id, NoticeMessage.dispatch_id).where(
            NoticeMessage.tenant_id == ctx.tenant_id,
            NoticeMessage.notice_code.like("collections.%"),
            NoticeMessage.channel == "email",
            NoticeMessage.dispatch_id.is_not(None),
        )
    )
    return dict(rows.tuples().all())


@pytest.mark.journey("J38")
def test_what_stays_unpaid_stops_the_service(cast: Cast, reaches_nobody: None) -> None:
    _with_mail(cast, _stopped)


def _stopped(cast: Cast, held: Held, registry, server: _Server) -> None:  # type: ignore[no-untyped-def]
    key = f"walk:{held.run}"
    # nobody can be told; the company stops then too (STOP_WHEN_NOT_REACHED)
    _owing_company(cast, held, registry, told=False)
    chasing_on(cast)
    case_of = _case_of(held)
    subscription = UUID(held.ids["subscription"])
    pausing = of((*CHASER, "collections.chasing_case.pause"))

    # paused, nothing is stopped
    due_in = _days_to_due(cast, held)
    chase(cast, due_in + 1)
    why = {"why": "The customer asked for a few days"}
    _bulk(cast, case_of, pausing, held, key, "pause", why)
    for days in range(due_in + 2, 21):
        chase(cast, days)
    with cast.staff("chaser", of(CHASER)) as ctx:
        assert case_of(ctx).handling == Handling.PAUSED, "not paused"
        assert case_of(ctx).stopped_at is None, "stopped while chasing was paused"
    _bulk(cast, case_of, pausing, held, key, "resume", None)

    # still unpaid: the service is stopped. A case nobody looked at for days is
    # warned anew first, so every day is played.
    for days in range(21, 36):
        chase(cast, days)
    with cast.staff("chaser", of(CHASER)) as ctx:
        assert case_of(ctx).stopped_at, "never stopped"
        service = ctx.db.get(SubscriptionContract, subscription)
        assert str(service.status) != "active", "the case stops, the service runs on"
    raise Missing(
        gap(
            "network",
            "stopping for non-payment isn't offered yet (STOPS_READY: D-537, "
            "D-563, D-564, D-567, D-568)",
        )
    )


def _bulk(
    cast: Cast, case_of, rights, held: Held, key: str, action: str, values
) -> None:  # type: ignore[no-untyped-def]
    """The press over the ticked cases: seen first, then done."""
    spec = kind("chasing_case").kind.declared.spec
    with cast.staff(f"{action} presser", rights) as ctx:
        case = case_of(ctx)
        shown = preview_bulk(
            ctx, spec, action, [str(case.id)], key=held.run.encode(), values=values
        )
        assert shown.lines and not shown.skipped, "what it would do is not shown"
        # the page asks "why" of a pause; the record's own road takes it as the reason
        carry_out(
            ctx,
            ChasingCase,
            action,
            case.id,
            key=f"{key}:{action}",
            reason=(values or {}).get("why", ""),
        )


def _who_is_told(cast: Cast, held: Held, address: str) -> None:
    """A contact with a mail address, marked for invoices and payments."""
    with cast.staff("desk", OFFICE) as ctx:
        contact = contacts.add_contact(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=ctx.can,
            actor=UUID(ctx.actor_id),
            account_id=UUID(held.ids["customer"]),
            person=NewPerson(
                "Made-up",
                "Payer",
                reach=(Reach("email", address),),
                confirmed_new=True,
            ),
        )
        contacts.set_mark(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            actor=UUID(ctx.actor_id),
            contact_id=contact.id,
            mark="money",
            on=True,
        )


def _leave(cast: Cast, server: _Server, dispatches: list[UUID]) -> None:
    """The relay's and the sender's work on the day the messages are due."""
    sessions = type(
        "Sessions",
        (),
        {"transaction": lambda _: tenant_session(cast.engine, cast.organisation)},
    )()
    context = type("Task", (), {"tenant_id": cast.organisation})()
    for dispatch in dispatches:
        with cast.staff("setup", SETUP) as ctx:
            sent = deliveries(ctx.tenant_id)
            before = set(ctx.db.scalars(select(sent.id)))
            event = type(
                "Event",
                (),
                {
                    "tenant_id": ctx.tenant_id,
                    "payload": {"dispatch_id": str(dispatch)},
                },
            )()
            messages.hand_over(event, ctx.db)
            (delivery,) = set(ctx.db.scalars(select(sent.id))) - before
        with engine_context.running_in_task():
            result = tasks.send(sessions, SendArgs(delivery_id=delivery), context)
        assert result["outcome"] == "delivered", result
