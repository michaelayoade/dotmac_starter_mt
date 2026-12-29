"""A change to the plant, asked and recorded: what, why, when and by whom.

Whoever may change the plant makes one. With approval on (a setting that starts
off) it waits for the organisation's approval process, and the plant is changed
in no other way. One's own change may be approved, with a reason, and both are
recorded; the process's own setting can require somebody else (starts off).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Final
from uuid import UUID, uuid4

from dotmac_kernel.contributions import ContributionError, partner
from dotmac_kernel.display import company_day
from dotmac_kernel.module_choice import ModuleSwitchedOff
from dotmac_kernel.semantic_encoding import digest_of, encode_fields
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_fiber_plant import service, settings
from dotmac_fiber_plant.contracts import RegisterCable
from dotmac_fiber_plant.models import Cable, Change, Design, SplitterPort, Structure

#: who asks and decides, where approvals is installed (`approval_link`)
APPROVAL_POINT: Final = "fiber_plant.change_approval"
CHANGE_PERMISSION: Final = "fiber_plant.plant_change.change"
ASSETS: Final[Mapping[str, type]] = {
    "fibre_point": Structure,
    "cable": Cable,
    "splitter_port": SplitterPort,
}
CHANGE: Final = "change"
RETIRE: Final = "retire"
#: A cable that was built to an issued design and is taken into the plant.
BUILD: Final = "build"
_PENDING: Final = "proposed"


class PlantChangeError(service.FiberPlantError):
    pass


def approval_on(db: Session, tenant_id: UUID) -> bool:
    return bool(
        resolve_value(
            db,
            settings.FIBER_DOMAIN,
            settings.CHANGE_APPROVAL.key,
            tenant_id=tenant_id,
        )
    )


def digest(row: Change) -> str:
    content = encode_fields(
        [
            ("id", str(row.id)),
            ("asset", f"{row.asset_kind}:{row.asset_id}"),
            ("operation", str(row.operation)),
            ("why", row.summary),
            *sorted((row.payload or {}).items()),
        ]
    )
    return f"sha256:{digest_of('fiber_plant.change.v1', content)[-64:]}"


def ask(
    db: Session,
    *,
    tenant_id: UUID,
    change_id: UUID,
    asset_kind: str,
    asset_id: UUID,
    operation: str,
    new: Mapping[str, str],
    why: str,
    actor_ref: str,
    actor: UUID | None,
    now: datetime,
) -> Change:
    model = ASSETS.get(asset_kind)
    if model is None or operation not in (CHANGE, RETIRE) or not why.strip():
        raise PlantChangeError("say what, of which record, and why")
    held = db.scalar(
        select(model).where(model.tenant_id == tenant_id, model.id == asset_id)
    )
    if held is None or held.retired_on is not None:
        raise PlantChangeError("that record is not there")
    payload = {name: value for name, value in new.items() if value}
    if operation == CHANGE and not payload:
        raise PlantChangeError("nothing would change")
    if operation == RETIRE:
        payload = {}
    name = str(getattr(held, "name", "") or getattr(held, "label", ""))
    said = [f"{operation} {name}"] + [
        f"{field}: {getattr(held, field, '') or ''} -> {value}"
        for field, value in sorted(payload.items())
        if hasattr(held, field)
    ]
    if unknown := sorted(field for field in payload if not hasattr(held, field)):
        raise PlantChangeError(f"{unknown} is not of that record")
    row = Change(
        id=change_id,
        tenant_id=tenant_id,
        code=f"PC-{change_id.hex[:10]}",
        summary=why.strip()[:240],
        subject_refs=[f"{asset_kind}:{asset_id}"],
        state="proposed",
        desired_fingerprint="",
        requested_by_ref=actor_ref[:200],
        requested_at=now,
        asset_kind=asset_kind,
        asset_id=asset_id,
        operation=operation,
        payload=payload,
        what="\n".join(said)[:1000],
    )
    row.desired_fingerprint = digest(row)
    db.add(row)
    db.flush()
    _put_through(db, row, actor, now)
    return row


def ask_as_built(
    db: Session,
    *,
    tenant_id: UUID,
    change_id: UUID,
    design_id: UUID,
    new: Mapping[str, str],
    why: str,
    actor_ref: str,
    actor: UUID | None,
    now: datetime,
) -> Change:
    """The cable of an issued design's route, taken into the plant the way any
    plant change is: asked, approved where approval is on, then applied."""
    design = db.scalar(
        select(Design).where(Design.tenant_id == tenant_id, Design.id == design_id)
    )
    if design is None or design.state != "issued" or not design.route_path:
        raise PlantChangeError("only an issued design with a route is built to")
    payload = {name: value.strip() for name, value in new.items() if value.strip()}
    if missing := {"code", "name", "start", "end", "strands"} - set(payload):
        raise PlantChangeError(f"say also {sorted(missing)}")
    code = payload["code"]
    # looked at now: an approval must not end in a cable that cannot be made
    ends = {UUID(payload["start"]), UUID(payload["end"])}
    standing = db.scalars(
        select(Structure.id).where(
            Structure.tenant_id == tenant_id,
            Structure.id.in_(ends),
            Structure.retired_on.is_(None),
        )
    ).all()
    if len(ends) != 2 or len(standing) != 2 or int(payload["strands"]) <= 0:
        raise PlantChangeError("two points that stand and one strand or more")
    taken = db.scalar(
        select(Cable.id).where(Cable.tenant_id == tenant_id, Cable.code == code)
    ) or any(
        (row.payload or {}).get("code") == code
        for row in db.scalars(
            select(Change).where(
                Change.tenant_id == tenant_id,
                Change.operation == BUILD,
                Change.state == _PENDING,
            )
        )
    )
    if taken:
        raise PlantChangeError("that cable code is taken")
    payload["route_path"] = design.route_path
    cable_id = uuid4()
    row = Change(
        id=change_id,
        tenant_id=tenant_id,
        code=f"PC-{change_id.hex[:10]}",
        summary=(why.strip() or f"Built to {design.code} v{design.version}")[:240],
        subject_refs=[f"cable:{cable_id}"],
        state=_PENDING,
        desired_fingerprint="",
        requested_by_ref=actor_ref[:200],
        requested_at=now,
        asset_kind="cable",
        asset_id=cable_id,
        operation=BUILD,
        payload=payload,
        what=f"build cable {code} {payload['name']}, {payload['strands']} strands,"
        f" as design {design.code} v{design.version}"[:1000],
        design_id=design.id,
    )
    row.desired_fingerprint = digest(row)
    db.add(row)
    db.flush()
    _put_through(db, row, actor, now)
    return row


def _put_through(db: Session, row: Change, actor: UUID | None, now: datetime) -> None:
    """Applied at once, or sent to the approval process where approval is on."""
    if not approval_on(db, row.tenant_id):
        apply_change(db, row, now)
        return
    try:
        submit = partner(APPROVAL_POINT) if actor is not None else None
    except (ContributionError, ModuleSwitchedOff):
        submit = None
    if submit is None:
        # asked for and not available is refused, never skipped
        raise PlantChangeError("approval is on and can't be asked here")
    submit(db, row, actor, now)


def apply_change(db: Session, row: Change, now: datetime) -> None:
    from dotmac_fiber_plant.ends import retire_record

    model = ASSETS[str(row.asset_kind)]
    if row.operation == BUILD:
        held = dict(row.payload or {})
        service.register_cable(
            db,
            tenant_id=row.tenant_id,
            command=RegisterCable(
                held["code"],
                held["name"],
                int(held["strands"]),
                UUID(held["start"]),
                UUID(held["end"]),
            ),
            cable_id=row.asset_id,
            route_path=held["route_path"],
        )
    elif row.operation == RETIRE:
        retire_record(
            db,
            row.tenant_id,
            model,
            row.asset_id,
            company_day(db, row.tenant_id, now),
            company_day(db, row.tenant_id, now),
        )
    else:
        service.revise(
            db,
            tenant_id=row.tenant_id,
            model=model,
            record_id=row.asset_id,
            changes=dict(row.payload or {}),
        )
    row.state = "accepted"
    row.as_built_fingerprint = row.desired_fingerprint
    row.accepted_at = now
    db.flush()


__all__ = [
    "APPROVAL_POINT",
    "ASSETS",
    "CHANGE_PERMISSION",
    "PlantChangeError",
    "apply_change",
    "approval_on",
    "ask",
    "digest",
]
