"""How a module's migration keeps its own outbox events for itself.

A relay claiming everything (``claim_outbox_batch``,
``claim_platform_outbox_batch``) leaves out every event type under a kept prefix;
only a claim naming the type takes it. Needs ``outbox_kept_families.v1``.
"""

from __future__ import annotations

import re
from typing import Final

from alembic import op

# Dot-separated words ending in a dot: a family, never a single bare letter run.
_FAMILY: Final = re.compile(r"^([a-z][a-z0-9_]*\.)+$")


def _family(prefix: str) -> str:
    if not _FAMILY.fullmatch(prefix):
        raise ValueError(f"not an event family ending in a dot: {prefix!r}")
    return prefix


def keep_event_family(prefix: str) -> None:
    op.execute(
        # A checked family: lower-case words and dots only.
        "INSERT INTO public.claimed_event_prefixes (prefix) "  # noqa: S608
        f"VALUES ('{_family(prefix)}') ON CONFLICT DO NOTHING;"
    )


def release_event_family(prefix: str) -> None:
    op.execute(
        "DELETE FROM public.claimed_event_prefixes "  # noqa: S608
        f"WHERE prefix = '{_family(prefix)}';"
    )


__all__ = ["keep_event_family", "release_event_family"]
