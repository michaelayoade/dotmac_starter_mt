"""The causes of the steps of a file a duty sends by itself."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from dotmac_compliance_reporting import duty_file, sent
from dotmac_compliance_reporting.models import SentFile
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing import samples
from dotmac_kernel.testing.kind_conformance import World, rights_of_kind

from tests.causes_kit import Recipe


def _queued(ctx: ListContext) -> SentFile:
    """A file being prepared, handed to the mail by the duty's own sending."""
    item = samples.resource_of_kind("sent_file")
    assert item is not None
    made = samples.make_record(ctx, item)
    row = ctx.db.get(SentFile, UUID(made))
    assert row is not None
    sent.queue(
        ctx.db,
        row,
        dispatch_id=uuid.uuid4(),
        actor_id=UUID(ctx.actor_id),
        how="E-mail to kit@example.net",
        by_duty="By the duty",
    )
    ctx.db.flush()
    return row


def _rights() -> frozenset[str]:
    item = samples.resource_of_kind("sent_file")
    assert item is not None
    return rights_of_kind(item)


def _handed_over(world: World) -> str:
    with world.context(world.organisation, _rights()) as ctx:
        return str(_queued(ctx).id)


def _mail_says(state: str) -> Callable[[World], str]:
    """What the mail answers about the message is answered here."""

    def make(world: World) -> str:
        with world.context(world.organisation, _rights()) as ctx:
            row = _queued(ctx)
            mail = SimpleNamespace(state=lambda *a: state)
            with patch.object(duty_file, "_maker", lambda: mail):
                duty_file.settle(ctx.db, ctx.tenant_id, row.id, ctx.now)
            ctx.db.flush()
            return str(row.id)

    return make


RECIPES: tuple[Recipe, ...] = (
    ("sent_file", "queue", "duty", _handed_over),
    ("sent_file", "arrived", "duty", _mail_says("sent")),
    ("sent_file", "not_arrived", "duty", _mail_says("failed")),
)
