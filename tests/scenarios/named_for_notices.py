"""Somebody the administrator names on the notices page for a message, taken on
by the pages so that they have an address, and what was queued for them."""

from __future__ import annotations

from uuid import UUID

from dotmac_template_studio.models import NoticeMessage
from dotmac_template_studio.notice_service import QUEUED, Rule, save_rule
from dotmac_template_studio.notices import installed_channels, installed_notices
from sqlalchemy import select

from tests.scenarios.company import reporting_line
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast

ROLE = "head_of_finance"


def named_for(cast: Cast, held: Held, key: str, *codes: str) -> UUID:
    """A new member of staff with the finance head's role, and each message of
    ``codes`` switched on by e-mail for that role. Gives their person."""
    person = reporting_line(cast, held, f"{key}:told", ("message reader", ROLE))[
        "message reader"
    ]
    with cast.acting("administrator", "admin") as ctx:
        for code in codes:
            notice = installed_notices()[code]
            save_rule(
                ctx.db,
                ctx.tenant_id,
                notice,
                Rule(
                    enabled=True,
                    channels={"email": notice.default_template_slug},
                    audiences=(),
                    roles=(ROLE,),
                ),
                channels=installed_channels(),
                actor_party_id=UUID(ctx.actor_id),
            )
    return person


def queued_to(cast: Cast, person: UUID, code: str, about: str) -> int:
    """How many messages of ``code`` wait to be sent to ``person`` whose key
    begins with ``about``: the record they are about."""
    with cast.staff("setup", frozenset()) as ctx:
        return len(
            ctx.db.scalars(
                select(NoticeMessage.id).where(
                    NoticeMessage.tenant_id == ctx.tenant_id,
                    NoticeMessage.notice_code == code,
                    NoticeMessage.party_id == person,
                    NoticeMessage.status == QUEUED,
                    NoticeMessage.dedupe_key.startswith(about),
                )
            ).all()
        )
