"""The causes of a rating request's steps: it is answered, its time passes, or
what was to be rated is gone. Invitations keep no history."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.kind_conformance import World
from dotmac_surveys import ratings
from dotmac_surveys.contracts import (
    AnswerRating,
    AskRating,
    RatingFacts,
    RatingSettings,
    RatingSubject,
)

from tests.causes_kit import Recipe


@contextmanager
def _rating_on() -> Iterator[None]:
    """The company's rating settings, read here so that nothing is saved."""
    said = RatingSettings(enabled=True, subjects=("kit",), expires_days=1)
    with patch.object(ratings, "read_rating_settings", lambda *a: said):
        yield


def _asked(ctx: ListContext) -> tuple[RatingSubject, str, datetime]:
    subject = RatingSubject("kit", uuid.uuid4().hex)
    now = datetime.now(UTC)
    made: UUID | None = ratings.ask_rating(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        command=AskRating(
            subject=subject,
            cycle_key="1",
            at=now,
            finished_at=now,
            facts=RatingFacts(customer_ref="kit"),
        ),
    )
    assert made is not None, "nothing was asked"
    return subject, str(made), now


def _answered(world: World) -> str:
    with world.context(world.organisation, frozenset()) as ctx, _rating_on():
        subject, made, now = _asked(ctx)
        ratings.answer_rating(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=AnswerRating(rating=5, at=now, subject=subject, via="portal"),
        )
        return made


def _ended(world: World) -> str:
    with world.context(world.organisation, frozenset()) as ctx, _rating_on():
        _subject, made, now = _asked(ctx)
        ratings.expire_due(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            now=now + timedelta(days=2),
            limit=1000,
        )
        return made


def _subject_gone(world: World) -> str:
    with world.context(world.organisation, frozenset()) as ctx, _rating_on():
        subject, made, now = _asked(ctx)
        ratings.withdraw_rating(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            subject_type=subject.subject_type,
            subject_id=subject.subject_id,
            at=now,
        )
        return made


RECIPES: tuple[Recipe, ...] = (
    ("survey_invitation", "answered", "response_received", _answered),
    ("survey_invitation", "expired", "link_ended", _ended),
    ("survey_invitation", "withdrawn", "subject_ended", _subject_gone),
)
