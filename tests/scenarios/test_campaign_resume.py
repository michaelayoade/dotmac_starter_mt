"""A mailing that failed or was paused goes on by its own buttons, and what was
given up goes again only by "Send again to those not reached".

Every step a person takes is the declared action, by a hired commercial manager,
whose right the product asks again when the mail goes; a message is given up by
the integrator's own function, standing in for a provider that could not be
reached.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_campaigns import approval_link, sending
from dotmac_campaigns.models import Campaign, CampaignRecipientStep
from dotmac_campaigns.settings import FAIL_AFTER
from dotmac_integration.messages import give_up
from dotmac_kernel.delivery_models import DISPATCH_PENDING, CommunicationDispatch
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_sales.public_intake import LEAD_HAND_IN
from dotmac_template_studio import service as templates
from dotmac_template_studio.models import NoticeMessage
from sqlalchemy import select

from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.outgoing_mail import MailServer, mail_server
from tests.scenarios.people import Cast

#: Hired: the sender's rights are asked again when the mail goes.
SENDER = ("campaigner", "commercial_manager")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def mail(cast: Cast, database: dict[str, str]) -> Iterator[MailServer]:
    """The channel a mailing chooses is a connection that is set up."""
    with mail_server(cast, database) as server:
        yield server


class _Walk:
    def __init__(self, cast: Cast, mail: MailServer) -> None:
        self.cast, self.held, self.mail = cast, Held(), mail
        self.key = f"resume:{self.held.run}"
        self.slug = f"resume-{self.held.run[:8]}"
        with cast.acting(*SENDER) as ctx:
            text = templates.create_template(
                ctx.db,
                ctx.tenant_id,
                slug=self.slug,
                channel="email",
                context=sending.MESSAGES["email"].code,
                name="Walk news",
            )
            version = templates.create_version(
                ctx.db, ctx.tenant_id, text.id, subject="News", body="Made-up news"
            )
            templates.publish_version(ctx.db, ctx.tenant_id, text.id, version.version)

    def agreed(self, address: str) -> None:
        with self.cast.staff("form", frozenset()) as ctx:
            LEAD_HAND_IN.take(
                ctx.db,
                tenant_id=ctx.tenant_id,
                actor=UUID(ctx.actor_id),
                submission_id=uuid4(),
                form_name="contact",
                answers={"name": "Walk Reader", "email": address, "message": "Hi"},
                consent="Yes, write to me",
                received_at=ctx.now,
            )

    def mailing(self, name: str, **more: str) -> UUID:
        with self.cast.acting(*SENDER) as ctx:
            make(
                ctx,
                self.held,
                f"{self.key}:{name}",
                name,
                "campaign",
                given={
                    "code": f"{name}-{self.held.run[:8]}",
                    "name": "Walk mailing",
                    "purpose": "marketing",
                    "message_channel": str(self.mail.connection),
                    "template": self.slug,
                    **more,
                },
            )
        return UUID(self.held.ids[name])

    def press(self, record: UUID, action: str) -> None:
        with self.cast.acting(*SENDER) as ctx:
            carry_out(ctx, Campaign, action, record, key=f"{self.key}:{uuid4()}")

    def status(self, record: UUID) -> str:
        with self.cast.acting(*SENDER) as ctx:
            row = ctx.db.get(Campaign, record)
            assert row is not None
            return str(row.status)

    def send(self, record: UUID, later: timedelta = timedelta(minutes=1)) -> None:
        with self.cast.staff("job", frozenset()) as ctx:
            sending.send_due(ctx.db, ctx.tenant_id, datetime.now(UTC) + later)

    def waiting(self, record: UUID) -> list[UUID]:
        with self.cast.staff("job", frozenset()) as ctx:
            return list(
                ctx.db.scalars(
                    select(CommunicationDispatch.dispatch_id)
                    .join(
                        NoticeMessage,
                        NoticeMessage.dispatch_id == CommunicationDispatch.dispatch_id,
                    )
                    .where(
                        CommunicationDispatch.status == DISPATCH_PENDING,
                        NoticeMessage.dedupe_key.startswith(f"campaigns:{record}:"),
                    )
                )
            )

    def give_up(self, dispatch_id: UUID, *, may_have_arrived: bool = False) -> None:
        with self.cast.staff("job", frozenset()) as ctx:
            give_up(
                ctx.db,
                SimpleNamespace(
                    tenant_id=ctx.tenant_id,
                    payload_json={"dispatch_id": str(dispatch_id)},
                ),
                connector_key="walk",
                reason="walk",
                may_have_arrived=may_have_arrived,
            )

    def heard(self, limit: int = 500) -> None:
        with self.cast.staff("job", frozenset()) as ctx:
            sending.record_outcomes(ctx.db, ctx.tenant_id, datetime.now(UTC), limit)

    def finish(self) -> None:
        with self.cast.staff("job", frozenset()) as ctx:
            sending.finish_idle(ctx.db, ctx.tenant_id, datetime.now(UTC))


def test_a_failed_mailing_resumes_finishes_and_is_sent_again(
    cast: Cast, mail: MailServer
) -> None:
    walk = _Walk(cast, mail)
    for who in ("one", "two"):
        walk.agreed(f"{who}-{walk.held.run[:8]}@example.com")
    record = walk.mailing("failed")
    walk.press(record, "choose")

    # what the approver reads: the words themselves, not only their names
    with cast.acting(*SENDER) as ctx:
        shown = dict(approval_link._explain(ctx.db, ctx.tenant_id, str(record)))
    assert "Made-up news" in shown[f"Message 1: {walk.slug}"]
    assert "Covers" not in shown

    walk.press(record, "send_now")
    walk.send(record)
    first, second = walk.waiting(record)

    # one is given up and heard, and the mailing fails while the other waits
    walk.give_up(first)
    walk.heard(limit=1)
    real = sending.resolve
    one = lambda db, spec, **k: 1 if spec is FAIL_AFTER else real(db, spec, **k)  # noqa: E731
    with planted(sending, "resolve", one):
        with cast.staff("job", frozenset()) as ctx:
            assert sending.fail_refused(ctx.db, ctx.tenant_id, datetime.now(UTC)) == 1
    walk.give_up(second)
    walk.heard()
    assert walk.status(record) == "failed"

    # nothing is left to send: "Resume" must still work, and the job finishes it
    walk.press(record, "resume")
    assert walk.status(record) == "sending"
    assert walk.waiting(record) == [], "Resume sent what was given up"
    walk.finish()
    assert walk.status(record) == "completed"

    with cast.acting(*SENDER) as ctx:
        assert sending.count_unsent(ctx.db, ctx.tenant_id, record) == (2, 0)
    walk.press(record, "try_unsent")
    assert len(walk.waiting(record)) == 2, "not what was said before the press"


def test_a_paused_mailing_on_peoples_dates_goes_on(
    cast: Cast, mail: MailServer
) -> None:
    walk = _Walk(cast, mail)
    record = walk.mailing("birthdays", date_of="birthday")
    walk.press(record, "plan")
    walk.press(record, "pause")
    walk.press(record, "back_to_plan")
    assert walk.status(record) == "scheduled"
    walk.finish()
    assert walk.status(record) == "scheduled", "it has no people of its own"


def test_unknown_messages_are_left_only_after_the_days(
    cast: Cast, mail: MailServer
) -> None:
    walk = _Walk(cast, mail)
    walk.agreed(f"maybe-{walk.held.run[:8]}@example.com")
    record = walk.mailing("unknown")
    walk.press(record, "choose")
    walk.press(record, "send_now")
    walk.send(record)
    (only,) = walk.waiting(record)
    walk.give_up(only, may_have_arrived=True)
    walk.heard()

    def left(after: timedelta) -> int:
        with cast.staff("job", frozenset()) as ctx:
            return sending.leave_old_unknown(
                ctx.db, ctx.tenant_id, datetime.now(UTC) + after
            )

    assert left(timedelta(days=13)) == 0
    assert walk.status(record) == "sending"
    assert left(timedelta(days=15)) == 1
    assert walk.status(record) == "completed"
    with cast.staff("job", frozenset()) as ctx:
        states = ctx.db.scalars(
            select(CampaignRecipientStep.delivery_state).where(
                CampaignRecipientStep.campaign_id == record
            )
        ).all()
    assert states == ["unknown"]
