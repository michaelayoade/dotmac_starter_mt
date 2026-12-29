"""Coverage areas, checks and building requests as definitions."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final, cast
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Use,
    action,
    choice,
    existing,
    flag,
    kept,
    kind,
    lets_go,
    link_outside,
    map_area,
    moment,
    none,
    quantity,
    steps,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.record_kind import action as record_action
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select

from dotmac_qualification import coverage, open_page
from dotmac_qualification.contracts import QualificationError
from dotmac_qualification.models import (
    BuildingRequest,
    BuildingStatus,
    CoverageAnswer,
    CoverageArea,
    CoverageCheck,
    CoverageReason,
    NetworkState,
)

__all__ = ["AREA", "BUILDING", "CHECK", "PROJECTS_POINT", "RESOURCES"]

#: ``Partner`` of ``(db, tenant_id, actor_id, request_id, name) -> str | None``:
#: a project for this wish, its code; ``None`` where one is there already.
PROJECTS_POINT: Final = "qualification.projects"
_PROJECT_RIGHT: Final = "projects.project.change"
_NO_PROJECT: Final = T(
    "qualification.project_there", "A project for this wish is there already"
)

_BORDER: Final = T("qualification.border_wrong", "The border cannot be read")


def _said(code: str, name: str, **more: Any) -> Any:
    more.setdefault("sees", EVERYONE_WITH_THE_RIGHT)
    return kind(
        code,
        name,
        read=f"qualification.{code}.read",
        change=f"qualification.{code}.change",
        **more,
    )


_EDIT: Final = Use.LIST | Use.CREATE | Use.CHANGE
existing(
    CoverageArea,
    _said(
        "coverage_area",
        "Coverage area",
        lifecycle=none("switched on and off"),
        ends="is_active",
        same_record=("code",),
    ),
    forms=True,
    name=text("Name", 160, uses=Use.SEARCH | _EDIT),
    code=text("Code", 60, uses=Use.SEARCH | _EDIT),
    place_id=link_outside(
        "kernel", "place", "Place", prerequisite="places.v1", uses=_EDIT | Use.FILTER
    ),
    zone=text("Zone", 60, uses=_EDIT | Use.FILTER),
    serviceable=flag("We sell here", True, uses=_EDIT | Use.FILTER),
    network=choice("Network", NetworkState, uses=_EDIT | Use.FILTER),
    expected_installation=text("Expected installation", 160, uses=_EDIT),
    technologies=text("Technologies", 500, uses=Use.CREATE | Use.CHANGE),
    has_room=flag("Room for more customers", True, uses=_EDIT),
    max_km=quantity("At most km from the centre", uses=Use.CREATE | Use.CHANGE),
    priority=whole("Goes first", uses=_EDIT),
    notes=text("Notes", uses=Use.CREATE | Use.CHANGE),
    is_active=flag("On", True, uses=_EDIT | Use.FILTER),
    border=map_area("Border"),
)

existing(
    CoverageCheck,
    _said(
        "coverage_check",
        "Coverage check",
        title="checked_at",
        lifecycle=none("never changed"),
        fixed="A new check is made instead.",
        ends=kept("What was answered then; a new check is made instead."),
    ),
    forms=True,
    latitude=quantity("Latitude", minimum=None, uses=Use.LIST | Use.CREATE),
    longitude=quantity("Longitude", minimum=None, uses=Use.LIST | Use.CREATE),
    technology=text("Technology asked", 80, uses=Use.LIST | Use.CREATE),
    answer=choice("Answer", CoverageAnswer, uses=Use.LIST | Use.FILTER),
    reason=choice("Why", CoverageReason, uses=Use.LIST | Use.FILTER),
    expected_installation=text("Expected installation", 160, uses=Use.PAGE),
    fibre_distance_m=whole("Metres to fibre", uses=Use.PAGE),
    checked_at=moment("Checked on", uses=Use.LIST | Use.SORT),
)


def _step(code: str, label: str, start: tuple[str, ...], to: str, **more: Any) -> Any:
    right = f"qualification.building_request.{code}"
    return action(code, label, right=right, from_states=start, to=to, **more)


existing(
    BuildingRequest,
    _said(
        "building_request",
        "Building request",
        title="asked_by",
        lifecycle=steps(
            "status",
            start="asked",
            running=("asked",),
            actions=(
                _step(
                    "approve",
                    "Approve",
                    ("asked",),
                    "approved",
                    decides=True,
                    undone_by="cancel",
                ),
                lets_go(
                    _step(
                        "reject",
                        "Reject",
                        ("asked",),
                        "rejected",
                        decides=True,
                        undone_by="can't be undone, because it is asked again",
                    )
                ),
                lets_go(
                    _step(
                        "cancel",
                        "Cancel",
                        ("asked", "approved"),
                        "cancelled",
                        undone_by="can't be undone, because it is asked again",
                    )
                ),
            ),
        ),
        ends=kept("A request is rejected or cancelled; it stays."),
    ),
    forms=True,
    asked_by=text("Asked by", 200, uses=Use.LIST | Use.SEARCH),
    notes=text("Notes", uses=Use.CREATE | Use.CHANGE),
    status=choice("Status", BuildingStatus, uses=Use.LIST | Use.FILTER),
)


_ASKED: Final = T(
    "qualification.build_here.asked", "Building is asked for this check already."
)


def _ask_to_build(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """A request that carries the check, with its area and address."""
    check = ctx.db.scalar(
        select(CoverageCheck)
        .where(CoverageCheck.tenant_id == ctx.tenant_id, CoverageCheck.id == record_id)
        .with_for_update()
    )
    held = ctx.db.scalar(
        select(BuildingRequest).where(
            BuildingRequest.tenant_id == ctx.tenant_id,
            BuildingRequest.check_id == record_id,
            BuildingRequest.status.in_((BuildingStatus.ASKED, BuildingStatus.APPROVED)),
        )
    )
    if check is None:
        raise ActionRefused(_ASKED)
    if held is not None:
        named = str(values.get("who") or "").strip()[:200]
        if held.asked_by != "system" or not named:
            raise ActionRefused(_ASKED)
        held.asked_by = named
        held.notes = (
            "; ".join(
                part
                for key in ("reach", "notes")
                if (part := str(values.get(key) or "").strip())
            )
            or held.notes
        )
        return
    who = str(values.get("who") or "").strip()[:200]
    notes = "; ".join(
        part
        for part in (
            str(values.get("reach") or "").strip(),
            str(values.get("notes") or "").strip(),
        )
        if part
    )
    asked = uuid4()
    made = coverage.ask_building(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        asked_by=who or ctx.actor_id,
        check=check,
        notes=notes or None,
        request_id=asked,
    )
    if made.id != asked:  # already asked for this area and address, elsewhere
        raise ActionRefused(_ASKED)


ASK_TO_BUILD: Final = record_action(
    "ask_to_build",
    T("qualification.action.ask_to_build", "Ask to build here"),
    "qualification.building_request.change",
    _ask_to_build,
    ask=(
        # for somebody who is no user here; empty: the person pressing asks
        ActionField("who", T("qualification.wish.who", "Who asks")),
        ActionField("reach", T("qualification.wish.reach", "How to reach them")),
        ActionField("notes", T("qualification.build_here.notes", "Notes"), "textarea"),
    ),
    applies_to=lambda row: row.get("answer") != CoverageAnswer.YES,
    refusals=(_ASKED,),
)


def _make_area(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    held = dict(values)
    typed = str(held.pop("border_points", "") or "")
    try:
        # a place needs no border
        border = (
            []
            if held.get("place_id") and not typed.strip()
            else coverage.read_border(typed)
        )
    except QualificationError:
        raise ActionRefused(_BORDER) from None
    ctx.db.add(
        CoverageArea(id=record_id, tenant_id=ctx.tenant_id, border=border, **held)
    )
    return record_id


def _make_check(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    coverage.check_place(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        latitude=values["latitude"],
        longitude=values["longitude"],
        technology=values.get("technology") or None,
        check_id=record_id,
    )
    return record_id


def _make_request(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    row = coverage.ask_building(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        asked_by=ctx.actor_id,
        notes=values.get("notes") or None,
        request_id=record_id,
    )
    return row.id


def _projects(ctx: ListContext) -> Any:
    try:
        entries: Any = active_contributions(PROJECTS_POINT)
    except ContributionError:
        return None
    return entries[0].target if entries else None


def _build_name(asked_by: str) -> str:
    """A user's id and "system" are no name to show."""
    try:
        UUID(asked_by)
    except ValueError:
        if asked_by != "system":
            return f"Build for {asked_by}"
    return "Build for a building request"


def _carry(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """A person carries an approved wish to a project."""
    row = ctx.db.get(BuildingRequest, record_id, with_for_update=True)
    side = _projects(ctx)
    if (
        row is None
        or row.tenant_id != ctx.tenant_id
        or row.status != BuildingStatus.APPROVED
        or side is None
        or not ctx.can(_PROJECT_RIGHT)
    ):
        raise ActionRefused(_NO_PROJECT)
    name = str(values.get("project_name") or "").strip() or _build_name(row.asked_by)
    if side(ctx.db, ctx.tenant_id, UUID(ctx.actor_id), row.id, name[:200]) is None:
        raise ActionRefused(_NO_PROJECT)


def _wishes(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """How many wishes stand open in each area; only to who may read them."""
    if not viewer.holds("qualification.building_request.read"):
        return {}
    rows = db.execute(
        sa.select(BuildingRequest.area_id, sa.func.count())
        .where(
            BuildingRequest.tenant_id == scope.tenant_id,
            BuildingRequest.area_id.in_(ids),
            BuildingRequest.status.in_((BuildingStatus.ASKED, BuildingStatus.APPROVED)),
        )
        .group_by(BuildingRequest.area_id)
    )
    return {area: str(count) for area, count in rows}


AREA: Final = resource(
    cast(Any, CoverageArea),
    create=_make_area,
    # the count of open wishes asks it, so it is looked up here
    asks_rights=lambda: ("qualification.building_request.read",),
    ask=(
        ActionField(
            "border_points",
            T("qualification.border", "Border"),
            "textarea",
        ),
    ),
    refusals=(_BORDER,),
    computed=(
        computed(
            "wishes",
            "Wishes waiting",
            _wishes,
            label_id="qualification.wishes_waiting",
            uses=Use.LIST,
        ),
    ),
    actions=(
        record_action(
            "open_link",
            T("qualification.area.open_link", "Make an open page link"),
            "qualification.coverage_area.change",
            open_page.make,
            confirm=T(
                "qualification.area.open_link.effect",
                "Whoever has the link can ask whether a place is served.",
            ),
            refusals=tuple(open_page.REFUSED.values()),
        ),
        record_action(
            "end_open_links",
            T("qualification.area.end_open_links", "End the open page links"),
            "qualification.coverage_area.change",
            open_page.end,
            confirm=T(
                "qualification.area.end_open_links.effect",
                "Every open page link of this area stops working.",
            ),
            refusals=tuple(open_page.REFUSED.values()),
        ),
    ),
)
#: "Check" is making one; it is never changed afterwards.
CHECK: Final = resource(
    cast(Any, CoverageCheck),
    create=_make_check,
    changes=False,
    actions=(ASK_TO_BUILD,),
)
BUILDING: Final = resource(
    cast(Any, BuildingRequest),
    create=_make_request,
    asks_rights=lambda: (_PROJECT_RIGHT,),
    actions=(
        record_action(
            "carry_to_project",
            T("qualification.carry", "Carry to a project"),
            "qualification.building_request.change",
            _carry,
            ask=(
                ActionField(
                    "project_name", T("qualification.wish.project_name", "Name")
                ),
            ),
            applies_to=lambda record: str(record.get("status")) == "approved",
            when=lambda ctx: _projects(ctx) is not None and ctx.can(_PROJECT_RIGHT),
            refusals=(_NO_PROJECT,),
        ),
    ),
)
RESOURCES: Final = (AREA, CHECK, BUILDING)
