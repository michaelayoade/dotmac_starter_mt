"""What several cause recipes of `every_kind_causes` share."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party, PartyType
from dotmac_kernel.settings_resolver import resolve, upsert_by_key
from dotmac_kernel.testing.kind_conformance import World

#: (kind, action, cause, recipe)
Recipe = tuple[str, str, str, Callable[[World], str]]


@contextmanager
def setting(ctx: ListContext, spec: Any, value: object) -> Iterator[None]:
    """A company setting while the cause happens; then as it was, since every
    case shares the company."""
    before = resolve(ctx.db, spec, tenant_id=ctx.tenant_id)
    upsert_by_key(ctx.db, spec.domain, spec.key, value, tenant_id=ctx.tenant_id)
    try:
        yield
    finally:
        upsert_by_key(ctx.db, spec.domain, spec.key, before, tenant_id=ctx.tenant_id)


def a_person(ctx: ListContext) -> UUID:
    row = Party(
        tenant_id=ctx.tenant_id,
        party_type=PartyType.person,
        display_name="Kit",
        email=f"{uuid.uuid4().hex}@example.net",
    )
    ctx.db.add(row)
    ctx.db.flush()
    return row.id
