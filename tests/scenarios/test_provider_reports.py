"""What the mail provider calls in about two messages: one arrived, one came
back. A call it did not sign changes nothing, a repeated call counts once, and
the Administrator opens the bounced address again from the list, with a reason.

The provider is made up and stands at the address the connection's page gave;
the connectors are the real SMTP and report ones. The two messages are queued
straight: they are not the journey's subject. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import uuid4

import pytest
from dotmac_kernel import consent
from dotmac_kernel.consent_models import CommunicationSuppression
from dotmac_kernel.delivery_dispatch import CommunicationDispatch, create_dispatch
from dotmac_kernel.delivery_models import CommunicationDelivery
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import counted_seal
from dotmac_kernel.testing.kind_conformance import World
from dotmac_template_studio import blocked
from sqlalchemy import select

from tests.scenarios.journey import Held
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J80")
def test_the_providers_reports_come_in_and_a_bounce_is_opened_again(
    cast: Cast, database: dict[str, str]
) -> None:
    held = Held()
    arrives = f"here-{held.run[:8]}@example.com"
    bounces = f"gone-{held.run[:8]}@example.com"

    def queue(address: str, which: str = "first") -> None:
        with cast.staff("setup", SETUP) as ctx:
            create_dispatch(
                ctx.db,
                ctx.tenant_id,
                idempotency_key=f"walk:{held.run}:{which}:{address}",
                on_conflict="raise_if_different",
                channel="email",
                category="transactional",
                address=address,
                subject="Your statement",
                text="It is ready.",
                template_provenance="walk",
            )

    def said(address: str) -> list[str]:
        with cast.staff("setup", SETUP) as ctx:
            return sorted(
                ctx.db.scalars(
                    select(CommunicationDelivery.status).where(
                        CommunicationDelivery.tenant_id == ctx.tenant_id,
                        CommunicationDelivery.address == address,
                    )
                )
            )

    def blocks(address: str) -> str | None:
        with cast.staff("setup", SETUP) as ctx:
            return consent.suppression_reason(
                ctx.db,
                ctx.tenant_id,
                channel="email",
                address=address,
                category="transactional",
            )

    with mail_server(cast, database, reports=True) as mail:
        queue(arrives)
        queue(bounces)
        sent = {one.address: one.reference for one in mail.deliver()}

        # somebody else's signature: refused when checked, nothing kept
        mail.says("hardbounce", sent[bounces], key="somebody-else")
        assert mail.heard()["rejected"] == 1
        assert said(bounces) == ["accepted"] and blocks(bounces) is None

        # twice over, one fact
        for _ in range(2):
            mail.says("delivered", sent[arrives])
            mail.heard()
        assert said(arrives) == ["accepted", "delivered"]

        # a stranger's guess is answered as any call is, and stores no message
        assert mail.says("hardbounce", str(uuid4())) == mail.says(
            "hardbounce", sent[bounces]
        )
        mail.heard()
        assert said(bounces) == ["accepted", "bounced"]
        assert blocks(bounces), "the bounced address is still written to"

        # nothing more goes there
        queue(bounces, "second")
        assert not [one for one in mail.deliver() if one.address == bounces]

    with cast.staff("setup", SETUP) as ctx:
        statuses = ctx.db.scalars(
            select(CommunicationDispatch.status).where(
                CommunicationDispatch.tenant_id == ctx.tenant_id,
                CommunicationDispatch.address == bounces,
            )
        ).all()
        assert "failed" in statuses, "the message does not read as failed"

    with cast.acting("administrator", "admin") as ctx:
        row = ctx.db.scalars(
            select(CommunicationSuppression).where(
                CommunicationSuppression.tenant_id == ctx.tenant_id,
                CommunicationSuppression.address == bounces,
            )
        ).one()
        record_id = str(row.id)
        shown = blocked.LIST.reader.records(ctx, [record_id])[record_id]
        action = blocked.LIST.action("write_again")
        run_action(
            ctx,
            blocked.LIST,
            "write_again",
            record_id,
            {"reason": "The customer's mailbox was repaired"},
            shown["version"],
            key=f"walk:{held.run}:again",
            counted=counted_seal(
                ctx, "write_again", record_id, action.counts(ctx, shown)
            ),
        )
    assert blocks(bounces) is None, "still blocked after it was opened again"
