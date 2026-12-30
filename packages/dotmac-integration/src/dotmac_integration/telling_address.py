"""What a page may show of an outside address, and who is told when a change of
address stops tellings."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import datetime
from typing import Any, Final
from urllib.parse import urlsplit
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.models import Party, PartyRoleGrant, Role
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from dotmac_kernel.role_rights import roles_with

STOPPED: Final = "integration.tellings_stopped"
KEEPS: Final = "integration.connections.manage"
NOTICE: Final = NoticeDeclaration(
    code=STOPPED,
    label="Tellings stopped: an address was changed",
    variables=("connection", "count"),
    audiences=("staff",),
    outside=(),
    channels=("screen", "email"),
    sample={"connection": "Accounts", "count": "2"},
)
TEXT: Final = MessageText(
    STOPPED,
    "Tellings of {connection} stopped",
    "The address of {connection} was changed. {count} tellings stopped until "
    "somebody confirms the new address.",
)
SCREEN_TEXT: Final = replace(TEXT, channel="screen")

#: A part of a path that is shown: a plain word or a version. Anything else may
#: be a key.
_PLAIN: Final = re.compile(r"[a-z]{1,15}|v\d{1,3}")
_NAME: Final = re.compile(r"[a-z][a-z_]{0,14}")
_HIDDEN: Final = "hidden"


def shown(old: str, new: str) -> str:
    """The new address with every value after "?" and every part of the path
    that could be a key hidden, saying which parts changed."""
    before, after = urlsplit(old), urlsplit(new)

    def changed(a: object, b: object) -> str:
        return "" if a == b else " (changed)"

    host = after.netloc.rpartition("@")[2]
    out = f"{after.scheme}://{host}{changed(before.netloc, after.netloc)}"
    was = before.path.split("/")
    for place, part in enumerate(after.path.split("/")):
        if place:
            word = part if not part or _PLAIN.fullmatch(part) else _HIDDEN
            earlier = was[place] if place < len(was) else None
            out += f"/{word}{changed(earlier, part) if part else ''}"
    old_values = _query(before.query)
    said = [
        f"{name}={_HIDDEN}{changed(old_values.get(name), value)}"
        for name, value in _query(after.query).items()
    ]
    said += [f"{n} (removed)" for n in old_values if n not in _query(after.query)]
    if said:
        out += "?" + " & ".join(said)
    return out[:300]


def masked(address: str) -> str:
    """An address as the edit page shows it: nothing that could be a key."""
    return shown(address, address) if address else ""


def _query(query: str) -> dict[str, str]:
    """Each part by the name that may be shown. A part with no "=" is all value,
    and a name that does not look like a name is not shown either."""
    out: dict[str, str] = {}
    for place, part in enumerate(filter(None, query.split("&")), 1):
        name, equals, value = part.partition("=")
        if not equals:
            name, value = f"part {place}", part
        elif not _NAME.fullmatch(name):
            name, value = f"part {place}", part
        out[name] = value
    return out


def tell_stopped(
    db: Any, tenant_id: UUID, installation: Any, count: int, now: datetime
) -> None:
    """Once per change, to whoever keeps connections and whoever may tell
    outside. The waiting list shows it besides, with no rule to switch off."""
    roles = {
        role
        for right in (KEEPS, "integration.record_subscription.change")
        for role in roles_with(db, tenant_id, right)
    }
    people = db.scalars(
        sa.select(Party.id)
        .join(PartyRoleGrant, PartyRoleGrant.party_id == Party.id)
        .join(Role, Role.id == PartyRoleGrant.role_id)
        .where(
            Party.tenant_id == tenant_id,
            Party.is_active.is_(True),
            Role.slug.in_(roles),
        )
        .distinct()
    ).all()
    raise_notice(
        db,
        tenant_id,
        STOPPED,
        key=f"{STOPPED}:{installation.id}:{now.isoformat()}",
        values={"connection": installation.name, "count": str(count)},
        audiences={"staff": list(people)},
        now=now,
    )
