"""The payment provider fails twice: the request waits, is sent again by the
same task, and the payment then goes through once. A forged call changes
nothing and the same call twice adds no money. Old events then lose their
content by the company's setting, and the same call again is still known.

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

import pytest
from dotmac_integration.planes import receipts
from dotmac_integration.retention import is_redacted
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.settings_pages import field_token
from dotmac_settings_admin import workspace
from dotmac_settings_admin.access import Access
from dotmac_settings_admin.router import may_approve
from dotmac_settings_admin.service import Actor
from sqlalchemy import select, text

from app.example.main import app as web
from tests.scenarios.people import Cast
from tests.scenarios.test_online_payment import _desk_asks, paid_online
from tests.scenarios.test_online_payment import cast as online_cast

cast = online_cast

ADMIN = ("administrator", "admin")
#: The setting that says how old a finished event's content may get.
_AFTER = ("integration", "content.clear_after_days")


def _keep_one_day(cast: Cast) -> None:
    """The integrator's settings page, saved with a reason."""
    registry = web.state.settings_page_registry
    page = registry.page_of(*_AFTER)
    with cast.acting(*ADMIN) as ctx:
        tenant = ctx.db.get(Tenant, ctx.tenant_id)
        party = ctx.db.get(Party, UUID(ctx.actor_id))
        workspace.bind(registry)
        words = workspace.Words(
            getattr(web.state, "wording_registry", None), ctx.db, ctx.tenant_id
        )
        saved = workspace.save_page(
            ctx.db,
            tenant,
            party,
            registry,
            page,
            words,
            {
                "version": str(workspace.version_of(ctx.db, ctx.tenant_id, page)),
                "reason": "Old messages are not needed",
                f"v_{field_token(*_AFTER)}": "1",
            },
            Actor(party_id=party.id, access=Access(registry, ctx.can)),
            may_approve(ctx.db, tenant, party),
        )
        assert saved.saved, saved


def _old_content_goes(cast: Cast, again: Callable[[], int]) -> None:
    _keep_one_day(cast)
    with cast.admin.begin() as connection:  # stand-in for three days passing
        # the database keeps a finished event as it is; only time may pass here
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        connection.execute(
            text(
                "UPDATE mod_intg.tenant_inbox_receipts "
                "SET received_at = received_at - interval '3 days' "
                "WHERE tenant_id = :t"
            ),
            {"t": cast.organisation},
        )
    cast.run_job("integration", "organisation_held_call_clearing")

    inbox = receipts(cast.organisation)
    with cast.staff("reader", frozenset()) as ctx:
        taken = ctx.db.scalars(
            select(inbox).where(
                inbox.tenant_id == cast.organisation, inbox.state == "processed"
            )
        ).all()
        assert taken, "nothing was taken in"
        assert all(is_redacted(one) for one in taken), "old content stayed"
        assert all(one.payload_digest for one in taken), "the fingerprint went"
        kept = len(taken)
    again()
    with cast.staff("reader", frozenset()) as ctx:
        now = ctx.db.scalars(
            select(inbox).where(inbox.tenant_id == cast.organisation)
        ).all()
        assert len(now) == kept, "a cleared event was taken in as a new one"


@pytest.mark.journey("J82")
def test_an_event_is_sent_again(cast: Cast) -> None:
    paid_online(cast, _desk_asks, down=2, then=_old_content_goes)
