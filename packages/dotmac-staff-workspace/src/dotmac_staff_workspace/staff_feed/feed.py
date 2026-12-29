"""The staff another application keeps, read through the integrator.

An application that receives them composes ``with_staff(module)``
(``composed``). This file is
the link to the integrator: nothing else here knows it. Each arrives as an
offer; a person says which user it is. Nothing here gives a role, makes a user
or matches by name or e-mail.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Final
from uuid import UUID

from dotmac_integration import connections, copying
from dotmac_integration.flows import FLOW_POINT, FlowSpec
from dotmac_integration.planes import installations
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_staff_workspace.staff_feed import closing
from dotmac_staff_workspace.staff_feed.composed import with_staff
from dotmac_staff_workspace.staff_feed.records import StaffOffer

_STANDINGS: Final = ("employed", "suspended", "left")
#: A connection in one of these states says nothing any more.
_OUT_OF_USE: Final = ("draft", "disabled", "retired")


def _in_use(db: Any, tenant_id: UUID) -> set[UUID]:
    held = installations(tenant_id)
    query = select(held.id).where(held.state.not_in(_OUT_OF_USE))
    if hasattr(held, "tenant_id"):
        query = query.where(held.tenant_id == tenant_id)
    return set(db.scalars(query))


def _source_of(db: Any, tenant_id: UUID, installation_id: UUID) -> str:
    installation = db.get(installations(tenant_id), installation_id)
    revision = (
        None if installation is None else connections.current_revision(db, installation)
    )
    config = {} if revision is None else revision.config_json or {}
    return str(config.get("source_application") or "")


def _whole(db: Any, tenant_id: UUID, installation_id: UUID) -> bool:
    installation = db.get(installations(tenant_id), installation_id)
    return installation is not None and copying.agrees(db, installation, STAFF)


closing.install_integrator(_in_use, _source_of, _whole)


def _day(value: Any) -> date | None:
    return date.fromisoformat(value) if value else None


def take(db: Any, record: Any) -> None:
    """The flow's ``apply``. An older message changes nothing: somebody who came
    back is never closed by what was said before. A newer one is always taken,
    also with an earlier start day, which may be a correction. A row that can't be read
    raises, and the integrator sets that one aside."""
    said = record.payload
    offer = db.scalar(
        select(StaffOffer)
        .where(
            StaffOffer.tenant_id == record.tenant_id,
            StaffOffer.installation_id == record.installation_id,
            StaffOffer.other_id == str(said["id"]),
        )
        .with_for_update()
    )
    if said.get("deleted"):
        # a missing record closes nothing; a person is told
        if offer is not None:
            offer.standing = "gone"
            if offer.user_party_id is not None:
                closing.tell(
                    db, record.tenant_id, closing.GONE, offer, offer.sent_version
                )
        return
    version = int(said["version"])
    if offer is not None and version <= offer.sent_version:
        return
    sent = said["record"]
    standing = sent["standing"]
    if standing not in _STANDINGS:
        raise ValueError("unknown standing")
    period = _day(sent.get("period"))
    values = {
        "name": str(sent.get("name") or "")[:200] or "Unnamed",
        "standing": standing,
        "period": period,
        "last_day": _day(sent.get("last_day")),
        "sent_version": version,
    }
    if "email" in sent:  # a key without the contacts scope says nothing of it
        values["email"] = str(sent["email"] or "")[:320] or None
    if "department" in sent:  # an application that says none keeps what was said
        values["department"] = str(sent["department"] or "")[:100] or None
    # the other side stops saying a leaver's name after a while; a link keeps it
    if offer is not None and offer.user_party_id and not sent.get("name"):
        del values["name"]
        values.pop("department", None)
    if offer is None:
        db.add(
            StaffOffer(
                tenant_id=record.tenant_id,
                installation_id=record.installation_id,
                other_id=str(said["id"]),
                **values,
            )
        )
        return
    # a start day corrected while they stay "left" is the same leaving: what was
    # answered or done about it goes along. A start on or after the last day known
    # until now can be a new employment (nobody is hired again from an earlier
    # day), so that one is asked again
    answered = (
        offer.standing == standing == "left"
        and offer.acted_for == closing.key_of(offer)
        and period is not None
        and offer.last_day is not None
        and period < offer.last_day
    )
    for field, value in values.items():
        setattr(offer, field, value)
    if answered:
        offer.acted_for = closing.key_of(offer)


STAFF: Final = FlowSpec(
    code="staff",
    label=LocalizedText("access_admin.flow.staff", "Staff"),
    connector_key="app_feed",
    capability_id="app.feed.changes.v1",
    resource="staff",
    source_application="",
    apply=take,
    record_kinds=(),
)


module: Final = ModuleManifest(
    code="staff_workspace_feed",
    version="0.1.0",
    joins=("staff_workspace", "integration"),
    effects=("none",),
    contributions=(Contribution(FLOW_POINT, STAFF),),
)

__all__ = ["STAFF", "module", "take", "with_staff"]
