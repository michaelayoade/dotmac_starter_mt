"""Asking everybody in a group at once: the groups messages can be sent to,
where Message templates is composed (teams of staff, those on duty)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final
from uuid import uuid4

from dotmac_kernel.contributions import ContributionError, partner
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.page_addresses import ADDRESS_NOT_SET, app_address
from dotmac_kernel.web_surfaces import LocalizedText as T

from dotmac_surveys.screens.group_source import GROUPS
from dotmac_surveys.sending import ask_person

#: More than this many is not asked by one press.
_MOST: Final = 500
REFUSED: Final = {
    "group": T("surveys.refused.group", "That group is not there."),
    "large": T("surveys.refused.group_large", "That group is too large."),
    "nobody": T(
        "surveys.refused.group_nobody",
        "Nobody was asked: no address, asked recently, or they said no.",
    ),
}


def _source() -> Any:
    try:
        return partner(GROUPS)
    except ContributionError:
        return None


def groups(ctx: ListContext) -> list[tuple[str, str]]:
    source = _source()
    return [] if source is None else source.choices(ctx.db, ctx.tenant_id)


def any_group(ctx: ListContext) -> bool:
    return bool(groups(ctx))


def invite_group(ctx: ListContext, survey: Any, values: Mapping[str, Any]) -> None:
    chosen = str(values.get("group") or "")
    if chosen not in {value for value, _ in groups(ctx)}:
        raise ActionRefused(REFUSED["group"])
    source = _source()
    members = None if source is None else source.members(ctx.db, ctx.tenant_id, chosen)
    if members is None:
        raise ActionRefused(REFUSED["group"])
    people = sorted(set(members), key=str)
    if len(people) > _MOST:
        raise ActionRefused(REFUSED["large"])
    if not app_address(ctx.db, ctx.tenant_id):
        raise ActionRefused(ADDRESS_NOT_SET)
    press = str(ctx.key or uuid4())
    asked = 0
    for party_id in people:
        asked += ask_person(
            ctx.db,
            tenant_id=ctx.tenant_id,
            survey=survey,
            party_id=party_id,
            source="manual",
            event=f"{press}:{party_id}",
            at=ctx.now,
        )
    if not asked:
        raise ActionRefused(REFUSED["nobody"])


__all__ = ["REFUSED", "any_group", "groups", "invite_group"]
