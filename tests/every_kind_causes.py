"""What lets each cause of `follows=` happen, for `test_every_kind`.

Each recipe lets the owner's own code take the step. A record's status before it
is arranged where the road there is not what is proven.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from dotmac_campaigns import repeating, sending
from dotmac_campaigns import service as campaigns
from dotmac_campaigns.audience import take_agreed
from dotmac_campaigns.contracts import (
    CampaignKind,
    CreateCampaign,
    RenderedMessage,
    SequenceStep,
    fingerprint,
)
from dotmac_campaigns.models import Campaign
from dotmac_customers import legal, legal_jobs
from dotmac_customers.models import CustomerAccount
from dotmac_inbox.lifecycle import Direction
from dotmac_inbox.models import Conversation, LaterReply
from dotmac_inbox.screens import commands as inbox_commands
from dotmac_inbox.screens import due
from dotmac_inbox.service import create_conversation, record_message
from dotmac_inbox.threading import InboundIdentity
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing import samples
from dotmac_kernel.testing.kind_conformance import (
    World,
    arranged,
    caused,
    press,
    rights_of_kind,
)
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import waiting
from dotmac_money_flows.invoice_setup import WaitingCharge
from dotmac_party.openers import notify_contact_ended
from dotmac_procurement.models import VendorPerson
from dotmac_projects import finishing, sold
from dotmac_projects.contracts import ProjectCreate, TaskCreate
from dotmac_projects.service import cancel_rest, create_project, create_task
from dotmac_ticketing.confirmation import confirm, dispute
from dotmac_ticketing.contracts import TicketActor
from dotmac_ticketing.models import TenantTicket, TicketConfirmation
from dotmac_ticketing.screens import visits as ticket_visits
from dotmac_work_orders import sold as visits
from dotmac_work_orders.models import WorkOrder
from sqlalchemy import select

from tests import (
    causes_compliance,
    causes_customers,
    causes_network_access,
    causes_network_control,
    causes_party,
    causes_people,
    causes_performance,
    causes_projects,
    causes_publishing,
    causes_service_changes,
    causes_surveys,
    causes_work_orders,
)
from tests.causes_kit import a_person


def _vendor_contact_ended(world: World) -> str:
    """Party's page ends the vendor's contact."""
    with world.context(world.organisation, frozenset()) as ctx:
        row = VendorPerson(
            tenant_id=ctx.tenant_id,
            supplier_id=a_person(ctx),
            person_id=a_person(ctx),
        )
        ctx.db.add(row)
        ctx.db.flush()
        notify_contact_ended(ctx.db, ctx.tenant_id, row.supplier_id, row.person_id)
        return str(row.id)


def _campaign(ctx: ListContext, status: str = "scheduled") -> Campaign:
    now = datetime.now(UTC)
    made = campaigns.create_campaign(
        ctx.db,
        tenant_id=ctx.tenant_id,
        command=CreateCampaign(
            code=f"kit-{uuid.uuid4().hex[:8]}",
            name="Kit",
            kind=CampaignKind.ONE_TIME,
            channel="email",
            timezone=None,
            scheduled_at=now,
            send_window_start=None,
            send_window_end=None,
            sender_key="default",
            steps=(SequenceStep(0, timedelta(0), "kit", "email"),),
            evidence_expires_at=now + timedelta(days=30),
            pii_expires_at=now + timedelta(days=30),
        ),
        idempotency_key=f"kit:{uuid.uuid4().hex}",
        idempotency_expires_at=now + timedelta(days=1),
        recorded_at=now,
    )
    with arranged(Campaign):
        made.status = status
        ctx.db.flush()
    return made


def _held(world: World) -> str:
    with world.context(world.organisation, frozenset()) as ctx:
        row = _campaign(ctx)
        sending._hold(ctx.db, ctx.tenant_id, row, datetime.now(UTC))
        return str(row.id)


def _repeated(world: World) -> str:
    """The next time of a repeating campaign: who agreed and whether its sender
    may still send are answered here; consent and rights have their own tests."""
    now = datetime.now(UTC)
    someone = [(uuid.uuid4(), "kit@example.com")]
    with world.context(world.organisation, frozenset()) as ctx:
        source = _campaign(ctx)
        source.repeat_every = "day"
        source.repeat_anchor = now - timedelta(days=2)
        source.repeat_count = 1
        source.next_run_at = now - timedelta(hours=1)
        source.sent_by_party_id = uuid.uuid4()
        ctx.db.flush()
        with (
            patch.object(repeating, "agreed_addresses", lambda *a: someone),
            patch.object(
                repeating,
                "may_still_send",
                stand_in(repeating.may_still_send, lambda *a: True),
            ),
        ):
            repeating.repeat_due(ctx.db, ctx.tenant_id, now)
        made = ctx.db.scalar(
            select(Campaign.id).where(Campaign.repeated_from == source.id)
        )
        assert made is not None, "no next campaign was made"
        return str(made)


def _sent_due(world: World, answers: tuple[tuple[object, str, object], ...]) -> str:
    """The job's run for a planned campaign whose first message is due. Consent,
    the sender's right and the text are answered here, each has its own test,
    and ``answers`` is what else is answered this time."""
    now = datetime.now(UTC)
    with world.context(world.organisation, frozenset()) as ctx:
        row = _campaign(ctx, "draft")
        take_agreed(
            ctx.db,
            ctx.tenant_id,
            row.id,
            "email",
            [(uuid.uuid4(), "kit@example.com")],
            now,
        )
        text = RenderedMessage("kit", "Kit", "Kit", fingerprint(["Kit", "Kit"]))
        with (
            patch.object(campaigns, "agreed_to_marketing", lambda *a: True),
            patch.object(
                sending,
                "may_still_send",
                stand_in(sending.may_still_send, lambda *a: True),
            ),
            patch.object(
                sending.Templates,
                "render",
                stand_in(sending.Templates.render, lambda *a: text),
            ),
            # what carries the stop link may only leave where it is set
            patch.object(sending, "app_address", lambda *a: "https://example.net"),
        ):
            with arranged(Campaign):
                campaigns.schedule_campaign(
                    ctx.db,
                    tenant_id=ctx.tenant_id,
                    campaign_id=row.id,
                    timers=sending.Timers(),
                    idempotency_key=f"kit:plan:{row.id}",
                    idempotency_expires_at=now + timedelta(days=1),
                    recorded_at=now,
                )
            with _answering(answers):
                sending.send_due(ctx.db, ctx.tenant_id, now + timedelta(minutes=1))
        return str(row.id)


@contextmanager
def _answering(answers: tuple[tuple[object, str, object], ...]) -> Iterator[None]:
    with ExitStack() as stack:
        for target, name, value in answers:
            stack.enter_context(patch.object(target, name, value))
        yield


def _began(world: World) -> str:
    """The first message of a planned campaign leaves."""
    return _sent_due(world, ())


def _waits(*answers: tuple[object, str, object]) -> Callable[[World], str]:
    """The same run finds a reason to hold the mailing."""

    def make(world: World) -> str:
        return _sent_due(world, answers)

    return make


def _finished(world: World) -> str:
    """One with nobody left to send to."""
    with world.context(world.organisation, frozenset()) as ctx:
        row = _campaign(ctx, "sending")
        campaigns.reconcile_campaign(
            ctx.db,
            tenant_id=ctx.tenant_id,
            campaign_id=row.id,
            reconciled_at=datetime.now(UTC),
        )
        return str(row.id)


def _failed(world: World) -> str:
    with world.context(world.organisation, frozenset()) as ctx:
        row = _campaign(ctx)
        campaigns.fail_campaign(
            ctx.db,
            tenant_id=ctx.tenant_id,
            campaign_id=row.id,
            reason="kit",
            failed_at=datetime.now(UTC),
        )
        return str(row.id)


def _visit_cancelled(world: World) -> str:
    """A draft visit of a sold line; then the line goes."""
    line, item = uuid.uuid4(), samples.resource_of_kind("visit")
    assert item is not None
    with world.context(world.organisation, rights_of_kind(item)) as ctx:
        made = samples.make_record(ctx, item)
        row = ctx.db.get(WorkOrder, UUID(made))
        assert row is not None
        row.order_line_id = line
        ctx.db.flush()
        event = SimpleNamespace(tenant_id=ctx.tenant_id, payload={"line_id": str(line)})
        visits.line_cancelled(event, ctx.db)
        return made


def _waiting(ctx: ListContext, *codes: str) -> tuple[SimpleNamespace, str]:
    """One charge kept as waiting, refused for each of ``codes`` in turn."""
    key = SimpleNamespace(
        source_system="kit",
        source_kind="kit",
        source_fact_id=uuid.uuid4().hex,
        source_fact_version=1,
    )
    account = uuid.uuid4()
    for code in codes:
        refused = SimpleNamespace(code=code, said="Kit")
        waiting.keep(ctx.db, ctx.tenant_id, key, account, refused)
    made = ctx.db.scalar(
        select(WaitingCharge.id).where(
            WaitingCharge.source_fact_id == key.source_fact_id
        )
    )
    return key, str(made)


def _charge(*codes: str, then: str = "") -> Callable[[World], str]:
    def make(world: World) -> str:
        with world.context(world.organisation, frozenset()) as ctx:
            key, made = _waiting(ctx, *codes)
            if then:
                getattr(waiting, then)(ctx.db, ctx.tenant_id, key)
            return made

    return make


def _terms(ctx: ListContext) -> tuple[UUID, UUID]:
    """An account and one published version of a legal page."""
    account = CustomerAccount(
        tenant_id=ctx.tenant_id,
        account_number=f"KIT-{uuid.uuid4().hex[:8]}".upper(),
        display_name="Kit",
    )
    ctx.db.add(account)
    ctx.db.flush()
    return account.id, _published(ctx)


def _published(ctx: ListContext) -> UUID:
    item = samples.resource_of_kind("legal_version")
    assert item is not None
    made = samples.make_record(replace(ctx, permissions=rights_of_kind(item)), item)
    press(ctx, "legal_version", "publish", made)
    return UUID(made)


def _acceptance_of(ctx: ListContext, account: UUID, version: UUID) -> str:
    made = ctx.db.scalar(
        select(legal.LegalAcceptance.id).where(
            legal.LegalAcceptance.account_id == account,
            legal.LegalAcceptance.version_id == version,
        )
    )
    return str(made)


def _accepted_by_staff(world: World) -> str:
    with world.context(world.organisation, frozenset()) as ctx:
        account, version = _terms(ctx)
        staff = replace(ctx, actor=SimpleNamespace(id=uuid.uuid4()))
        legal._record_acceptance(staff, str(account), {"version": str(version)}, None)
        return _acceptance_of(ctx, account, version)


def _replaced(world: World) -> str:
    """Asked for one version; then a newer one of the page is published."""
    with world.context(world.organisation, frozenset()) as ctx:
        account, older = _terms(ctx)
        version = ctx.db.get(legal.LegalVersion, older)
        assert version is not None
        asked = legal._asked_of(ctx.tenant_id, account, version)
        ctx.db.add(asked)
        ctx.db.flush()
        _published(ctx)
        legal_jobs.ask(ctx.db, ctx.tenant_id, datetime.now(UTC))
        return str(asked.id)


def _taken_down(world: World) -> str:
    """Asked for one version; then the page is taken down."""
    with world.context(world.organisation, frozenset()) as ctx:
        account, version = _terms(ctx)
        row = ctx.db.get(legal.LegalVersion, version)
        assert row is not None
        asked = legal._asked_of(ctx.tenant_id, account, row)
        ctx.db.add(asked)
        ctx.db.flush()
        item = samples.resource_of_kind("legal_version")
        assert item is not None
        may = replace(ctx, permissions=rights_of_kind(item))
        press(may, "legal_version", "take_down", str(version))
        return str(asked.id)


def _sold_line_cancelled(ctx: ListContext) -> tuple[UUID, UUID]:
    """A project made for a sold line, with one step; then the line goes."""
    line = uuid.uuid4()
    project = create_project(
        ctx.db,
        tenant_id=ctx.tenant_id,
        command=ProjectCreate(code=f"kit-{uuid.uuid4().hex[:8]}", name="Kit"),
    )
    project.order_line_id = line
    task = create_task(
        ctx.db,
        tenant_id=ctx.tenant_id,
        command=TaskCreate(project_id=project.id, title="Kit"),
    )
    ctx.db.flush()
    event = SimpleNamespace(tenant_id=ctx.tenant_id, payload={"line_id": str(line)})
    sold.line_cancelled(event, ctx.db)
    return project.id, task.id


def _project_cancelled(world: World) -> str:
    with world.context(world.organisation, frozenset()) as ctx:
        return str(_sold_line_cancelled(ctx)[0])


def _task_cancelled(world: World) -> str:
    with world.context(world.organisation, frozenset()) as ctx:
        return str(_sold_line_cancelled(ctx)[1])


def _list_taken_back(of_task: bool) -> Callable[[World], str]:
    """A list taken back: the project and what is left on it are cancelled."""

    def make(world: World) -> str:
        with world.context(world.organisation, frozenset()) as ctx:
            project = create_project(
                ctx.db,
                tenant_id=ctx.tenant_id,
                command=ProjectCreate(code=f"kit-{uuid.uuid4().hex[:8]}", name="Kit"),
            )
            task = create_task(
                ctx.db,
                tenant_id=ctx.tenant_id,
                command=TaskCreate(project_id=project.id, title="Kit"),
            )
            cancel_rest(ctx.db, project)
            ctx.db.flush()
            return str(task.id if of_task else project.id)

    return make


def _task_done(world: World) -> str:
    with world.context(world.organisation, frozenset()) as ctx:
        task = create_task(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=TaskCreate(project_id=None, title="Kit"),
        )
        said = {"task_id": str(task.id)}
        finishing.visit_done(
            SimpleNamespace(tenant_id=ctx.tenant_id, payload=said), ctx.db
        )
        return str(task.id)


def _reopened(world: World) -> str:
    now = datetime.now(UTC)
    identity = InboundIdentity(
        channel="email",
        account_scope="support@example.net",
        contact=f"{uuid.uuid4().hex}@example.net",
        external_thread_id=uuid.uuid4().hex,
        external_message_id=uuid.uuid4().hex,
        subject="Hello",
        body="Can you help?",
    )
    with world.context(world.organisation, frozenset()) as ctx:
        row = create_conversation(ctx.db, tenant_id=ctx.tenant_id, identity=identity)
        with arranged(Conversation):
            row.status, row.resolved_at = "resolved", now
            ctx.db.flush()
        record_message(
            ctx.db,
            tenant_id=ctx.tenant_id,
            conversation_id=row.id,
            identity=identity,
            direction=Direction.INBOUND,
            occurred_at=now,
        )
        return str(row.id)


def _later(sent: bool) -> Callable[[World], str]:
    """A reply kept for later whose time has come. Whether the channel may still
    send, and the sending itself, are answered here; each has its own test."""

    def make(world: World) -> str:
        now = datetime.now(UTC)
        identity = InboundIdentity(
            channel="email",
            account_scope="support@example.net",
            contact=f"{uuid.uuid4().hex}@example.net",
            external_thread_id=uuid.uuid4().hex,
            external_message_id=uuid.uuid4().hex,
            subject="Hello",
            body="Can you help?",
        )
        with world.context(world.organisation, frozenset()) as ctx:
            conversation = create_conversation(
                ctx.db, tenant_id=ctx.tenant_id, identity=identity
            )
            if not sent:
                with arranged(Conversation):
                    conversation.status, conversation.resolved_at = "resolved", now
                    ctx.db.flush()
            row = LaterReply(
                id=uuid.uuid4(),
                tenant_id=ctx.tenant_id,
                body="Kit",
                conversation_id=conversation.id,
                send_at=now - timedelta(minutes=1),
                status="waiting",
            )
            ctx.db.add(row)
            ctx.db.flush()
            with (
                patch.object(
                    inbox_commands,
                    "why_not",
                    stand_in(inbox_commands.why_not, lambda *a: None),
                ),
                patch.object(
                    inbox_commands,
                    "send_reply",
                    stand_in(inbox_commands.send_reply, lambda *a, **k: None),
                ),
            ):
                due.send_due(ctx.db, ctx.tenant_id, now)
            return str(row.id)

    return make


def _answered(answer: Callable[..., object], **more: str) -> Callable[[World], str]:
    """A resolved ticket that was asked about; staff record the answer."""

    def make(world: World) -> str:
        item = samples.resource_of_kind("ticket")
        assert item is not None
        now = datetime.now(UTC)
        with world.context(world.organisation, rights_of_kind(item)) as ctx:
            made = samples.make_record(ctx, item)
            ticket = ctx.db.get(TenantTicket, UUID(made))
            assert ticket is not None
            with arranged(TenantTicket):
                ticket.status = "resolved"
                ctx.db.flush()
            ctx.db.add(
                TicketConfirmation(
                    tenant_id=ctx.tenant_id,
                    ticket_id=ticket.id,
                    round=1,
                    state="asked",
                    asked_at=now,
                    due_at=now + timedelta(days=1),
                    token_digest="0" * 64,
                    token_expires_at=now + timedelta(days=1),
                    created_at=now,
                    updated_at=now,
                )
            )
            ctx.db.flush()
            answer(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                actor=TicketActor(kind="staff", party_id=UUID(ctx.actor_id)),
                holds=lambda _right: True,
                ticket_id=ticket.id,
                expected_version=ticket.version,
                via="staff",
                proof=None,
                **more,
            )
            return made

    return make


def _ticket_visit_sent_back(world: World) -> str:
    """A resolved ticket whose visit is sent back, by the event of that."""
    item = samples.resource_of_kind("ticket")
    assert item is not None
    with world.context(world.organisation, rights_of_kind(item)) as ctx:
        ticket = ctx.db.get(TenantTicket, UUID(samples.make_record(ctx, item)))
        assert ticket is not None
        visit = uuid.uuid4()
        with arranged(TenantTicket):
            ticket.status, ticket.visit_id = "resolved", visit
            ctx.db.flush()
        ticket_visits.visit_sent_back(
            SimpleNamespace(tenant_id=ctx.tenant_id, payload={"visit_id": str(visit)}),
            ctx.db,
        )
        return str(ticket.id)


#: The recipes kept by module.
_BY_MODULE = (
    causes_work_orders,
    causes_people,
    causes_network_access,
    causes_service_changes,
    causes_customers,
    causes_compliance,
    causes_network_control,
    causes_surveys,
    causes_party,
    causes_performance,
    causes_projects,
    causes_publishing,
)


def register() -> None:
    for module in _BY_MODULE:
        for kind, action, cause, make in module.RECIPES:
            caused(kind, action, cause, make)
    for kind, action, cause, make in (
        ("ticket", "reopen", "visit_sent_back", _ticket_visit_sent_back),
        ("campaign", "pause", "sender_may_not_send", _held),
        ("campaign", "plan", "repeats", _repeated),
        (
            "campaign",
            "pause",
            "connection_off",
            _waits((sending, "_connection_off", lambda *a: "Kit")),
        ),
        (
            "campaign",
            "pause",
            "words_changed",
            _waits((sending, "words_stand", lambda *a: False)),
        ),
        (
            "campaign",
            "pause",
            "link_missing",
            _waits((sending.mailing_link, "missing", lambda *a: "Kit")),
        ),
        (
            "campaign",
            "pause",
            "address_not_set",
            _waits(
                (sending, "app_address", lambda *a: ""),
                (sending, "messages_of", lambda *a: sending.MESSAGES),
            ),
        ),
        (
            "campaign",
            "pause",
            "stop_missing",
            _waits((sending, "no_way_to_stop", lambda *a: "Kit")),
        ),
        ("vendor_person", "end", "contact_ended", _vendor_contact_ended),
        ("project", "cancel", "list_taken_back", _list_taken_back(of_task=False)),
        ("task", "cancel", "list_taken_back", _list_taken_back(of_task=True)),
        ("project", "cancel", "line_cancelled", _project_cancelled),
        ("task", "cancel", "line_cancelled", _task_cancelled),
        ("task", "done", "visit_done", _task_done),
        ("visit", "cancel", "line_cancelled", _visit_cancelled),
        ("campaign", "begins", "first_message", _began),
        ("campaign", "finished", "nothing_left", _finished),
        ("campaign", "failed", "sending_failed", _failed),
        # money-flows and customers: their steps join with their branches
        (
            "waiting_charge",
            "charged",
            "invoice_made",
            _charge("x", then="charged"),
        ),
        (
            "waiting_charge",
            "withdraw",
            "no_longer_asked",
            _charge("x", then="withdrawn"),
        ),
        ("waiting_charge", "lapse", "cannot_be_asked", _charge("x", "period_over")),
        ("waiting_charge", "wait_again", "asked_again", _charge("period_over", "x")),
        ("legal_acceptance", "accept", "recorded_by_staff", _accepted_by_staff),
        ("legal_acceptance", "replace", "newer_version", _replaced),
        ("legal_acceptance", "replace", "taken_down", _taken_down),
        ("conversation", "reopen", "message_received", _reopened),
        ("reply_later", "sent", "due", _later(True)),
        ("reply_later", "not_sent", "due", _later(False)),
        ("ticket", "close", "confirmation", _answered(confirm)),
        ("ticket", "reopen", "confirmation", _answered(dispute, note="Kit")),
    ):
        caused(kind, action, cause, make)
