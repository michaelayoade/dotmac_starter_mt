"""A customer's message waits too long: the administrator has switched the
warning on on the Escalations page, so the supervisors are told; the agent
answers and the case ends.

The message comes in as the integrator hands it over, ten days old. Written new,
not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID

import pytest
from dotmac_inbox.models import Conversation
from dotmac_inbox.screens.receive import receive
from dotmac_kernel.branding import reset_brand_cache
from dotmac_kernel.testing.kind_conformance import World
from dotmac_operational_escalations.contracts import EscalationStatus
from dotmac_operational_escalations.models import EscalationInstance
from dotmac_template_studio import mine
from sqlalchemy import select

from tests.scenarios.browser import browsers
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.staff_browser import signs_in

PAGE = "/admin/escalations"
_LATE = "operational_escalations.late"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def own_address(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("BRAND_APP_URL", "https://walk.example.org")
    reset_brand_cache()
    yield
    reset_brand_cache()


def _cases(cast: Cast, conversation: str) -> list[EscalationStatus]:
    with cast.acting("floor", "supervisor") as ctx:
        found = ctx.db.scalars(
            select(EscalationInstance).where(
                EscalationInstance.tenant_id == ctx.tenant_id,
                EscalationInstance.subject_reference == conversation,
            )
        )
        return [row.status for row in found]


def _told(cast: Cast) -> list[str]:
    person = cast.hired("floor", "supervisor")
    with cast.acting("floor", "supervisor") as ctx:
        return [
            message.notice_code
            for message in mine.messages_of(ctx.db, ctx.tenant_id, person)
            if message.notice_code == _LATE
        ]


def _jobs(cast: Cast) -> None:
    cast.run_job("inbox", "silence")
    cast.run_job("operational_escalations", "tell_escalations")


@pytest.mark.journey("J4")
def test_an_unanswered_conversation_warns(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    cast.hired("floor", "supervisor")
    with browsers(cast) as another:
        office = another()
        signs_in(cast, held, office, f"administrator {held.run[:12]}", "admin")
        page = office.open(PAGE)
        saved = office.send(
            page,
            f"{PAGE}/conversation.silence",
            after="0",
            roles="supervisor",
            people="",
            repeat="24",
            clock="working",
            on="true",
        )
        assert saved.status_code == 303, "the policy was not saved"
        assert "refused=" not in saved.headers["location"]

    before = len(_told(cast))
    with mail_server(cast, database):
        with cast.staff("provider", frozenset()) as ctx:
            chat = receive(
                ctx.db,
                tenant_id=ctx.tenant_id,
                channel="email",
                account_scope="walk",
                contact=f"waiting-{held.run[:8]}@example.com",
                body="Is anybody there?",
                event_ref=held.run,
                occurred_at=ctx.now - timedelta(days=10),
            )
            conversation = str(chat.id)
        _jobs(cast)
        assert _cases(cast, conversation) == [EscalationStatus.OPEN], (
            "nobody was warned"
        )
        assert len(_told(cast)) == before + 1, "the supervisor was not told"

        with cast.acting("desk", "agent") as ctx:
            carry_out(
                ctx,
                Conversation,
                "reply",
                UUID(conversation),
                key=f"{key}:reply",
                values={"body": "Yes, we are on it."},
            )
        assert _cases(cast, conversation) == [EscalationStatus.CANCELLED]
        _jobs(cast)
        assert _cases(cast, conversation) == [EscalationStatus.CANCELLED], (
            "raised again"
        )
        assert len(_told(cast)) == before + 1, "told again after the answer"
