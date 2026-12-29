"""Teams, skills, shifts and availability as declared kinds: lists, record
pages and forms come from these words. The tables are the module's own and
unchanged; where the module has a command of its own, the form runs it."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import role_rights
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.datasets import Use
from dotmac_kernel.display import load_display, said
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    day,
    existing,
    flag,
    kept,
    link,
    moment,
    none,
    text,
    whole,
)
from dotmac_kernel.doctype import kind as declare_kind
from dotmac_kernel.doctype_resource import Resource, resource
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.record_kind import action
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select

from dotmac_workforce import service, skill_offers
from dotmac_workforce.contracts import (
    AddTeamMember,
    CertifyWorkerSkill,
    Conflict,
    CreateShift,
    RecordAvailability,
)
from dotmac_workforce.models import (
    SkillOffer,
    TeamMembership,
    WorkerSkill,
    WorkforceAvailability,
    WorkforceShift,
    WorkforceSkill,
    WorkforceTeam,
)
from dotmac_workforce.ports import TEAM_NAMED_POINT

_PAGE: Final = Use.LIST | Use.PAGE
_FOUND: Final = _PAGE | Use.SEARCH | Use.FILTER
_PICKED: Final = _PAGE | Use.FILTER
_WRITTEN: Final = Use.CREATE | Use.CHANGE
_ONCE: Final = _PAGE | Use.CREATE
#: A record the sources of availability own; only these are withdrawn here.
_OWN_SOURCE: Final = "workforce.availability:"


def _plain(code: str, kind: str, name: str, **more: Any) -> Any:
    return declare_kind(
        kind,
        name,
        read=f"workforce.{code}.read",
        change=f"workforce.{code}.change",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        **more,
    )


existing(
    WorkforceTeam,
    _plain(
        "team",
        "workforce_team",
        "Work team",
        ends="active",
    ),
    forms=True,
    code=text("Code", 80, uses=_FOUND | Use.CREATE),
    name=text("Name", 160, uses=_FOUND | _WRITTEN),
    description=text("About", uses=Use.PAGE | _WRITTEN),
    auto_assign=flag("Takes work by rules", True, uses=_PICKED | _WRITTEN),
    active=flag("Active", True, uses=_PICKED | _WRITTEN),
)
existing(
    WorkforceSkill,
    _plain(
        "skill",
        "workforce_skill",
        "Work skill",
        ends="ended_on",
    ),
    forms=True,
    code=text("Code", 80, uses=_FOUND | Use.CREATE),
    name=text("Name", 160, uses=_FOUND | _WRITTEN),
    ended_on=day("Ended", uses=_PICKED),
)
existing(
    TeamMembership,
    _plain(
        "member",
        "workforce_member",
        "Team member",
        title="joined_at",
        ends="left_at",
    ),
    forms=True,
    team_id=link("workforce_team", "Team", uses=_ONCE),
    role=text("Role", 40, uses=_PICKED | Use.CHANGE),
    weight=whole("Share of work", minimum=0, uses=Use.PAGE | Use.CHANGE),
    available=flag("Takes work now", True, uses=_PICKED | Use.CHANGE),
    active=flag("In the team", True, uses=_PICKED),
    joined_at=moment("Joined", uses=Use.PAGE),
    left_at=moment("Left", uses=Use.PAGE),
)
existing(
    WorkerSkill,
    _plain(
        "worker_skill",
        "workforce_worker_skill",
        "Skill held",
        title="proficiency",
        ends="ended_on",
    ),
    forms=True,
    skill_id=link("workforce_skill", "Skill", uses=_ONCE),
    proficiency=whole("Level, 1 to 5", minimum=1, uses=_PICKED | _WRITTEN),
    verified_at=moment("Checked", uses=Use.PAGE),
    ended_on=day("Ended", uses=_PICKED),
)
existing(
    WorkforceShift,
    _plain(
        "shift",
        "workforce_shift",
        "Team shift",
        title="starts_at",
        ends="ended_on",
    ),
    forms=True,
    team_id=link("workforce_team", "Team", uses=_ONCE),
    starts_at=moment("Starts", uses=_PICKED | Use.CREATE),
    ends_at=moment("Ends", uses=_PICKED | Use.CREATE),
    capacity=whole("People wanted", minimum=1, uses=Use.PAGE | Use.CREATE),
    ended_on=day("Cancelled", uses=_PICKED),
)
existing(
    WorkforceAvailability,
    _plain(
        "availability",
        "workforce_availability",
        "Availability",
        title="starts_at",
        ends="withdrawn_at",
    ),
    forms=True,
    # names whose absence it came from, a suspension among them: read nowhere
    private=("source_reference",),
    starts_at=moment("From", uses=_PICKED | Use.CREATE),
    ends_at=moment("Until", uses=_PICKED | Use.CREATE),
    available=flag("Available", True, uses=_PICKED | Use.CREATE),
    withdrawn_at=moment("Withdrawn", uses=_PAGE),
)


def _blocked(why: str) -> ConflictError:
    return ConflictError(why, code="blocked")


def _run(call: Callable[..., Any], ctx: ListContext, command: Any) -> Any:
    try:
        return call(ctx.db, scope=TenantScope(ctx.tenant_id), command=command)
    except (Conflict, ValueError) as exc:
        raise _blocked(str(exc)) from exc


def _people(ctx: ListContext) -> list[tuple[str, str]]:
    found = ctx.db.execute(
        role_rights.current_staff(ctx.db, ctx.tenant_id)
        .order_by(Party.display_name)
        .limit(500)
    ).all()
    return [(str(key), name) for key, name in found]


def _ask_person(name: str = "person", label: str = "Person") -> ActionField:
    return ActionField(
        name,
        T(f"workforce.field.{name}", label),
        "select",
        required=True,
        options=_people,
        from_file=True,
    )


def _person(ctx: ListContext, values: Mapping[str, Any], name: str = "person") -> str:
    chosen = str(values[name])
    if chosen not in {key for key, _ in _people(ctx)}:
        raise _blocked("Choose a person.")
    return chosen


def _mine(ctx: ListContext, model: Any, record_id: Any) -> Any:
    row = ctx.db.get(model, UUID(str(record_id)), with_for_update=True)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise _blocked("This record was not found.")
    return row


def _named(model: Any, column: str) -> Any:
    """The name of the person a row's reference holds, else the reference."""

    def read(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
        held = db.execute(
            select(model.id, getattr(model, column)).where(model.id.in_(ids))
        ).all()
        keys: dict[Any, UUID] = {}
        for record, reference in held:
            try:
                keys[record] = UUID(reference or "")
            except ValueError:
                continue
        names = dict(
            db.execute(
                select(Party.id, Party.display_name).where(
                    Party.id.in_(set(keys.values()))
                )
            ).all()
        )
        return {
            record: names.get(keys.get(record), reference or "")
            for record, reference in held
        }

    return read


def _said_by(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
    """Where it was said, in words that give no reason for an absence."""
    held = db.execute(
        select(WorkforceAvailability.id, WorkforceAvailability.source_reference).where(
            WorkforceAvailability.id.in_(ids)
        )
    ).all()
    return {
        record: "Said here"
        if source.startswith(_OWN_SOURCE)
        else "From the staff records"
        for record, source in held
    }


#: From this year on an end stands for one that is still open (an absence that
#: runs until it is lifted is kept with the last day there is).
_OPEN_END_YEAR: Final = 9998


def _until(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
    held = db.execute(
        select(
            WorkforceAvailability.id,
            WorkforceAvailability.tenant_id,
            WorkforceAvailability.ends_at,
        ).where(WorkforceAvailability.id.in_(ids))
    ).all()
    if not held:
        return {}
    shown = load_display(db, held[0].tenant_id)
    return {
        record: "not known yet"
        if ends.year >= _OPEN_END_YEAR
        else str(said(ends, shown))
        for record, _tenant, ends in held
    }


def _add_member(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """A person who left a team comes back on the same line."""
    person = _person(ctx, values)
    team_id = UUID(str(values["team_id"]))
    row = ctx.db.scalar(
        select(TeamMembership).where(
            TeamMembership.tenant_id == ctx.tenant_id,
            TeamMembership.team_id == team_id,
            TeamMembership.worker_reference == person,
        )
    )
    if row is None:
        command = AddTeamMember(team_id, person, ctx.now)
        return _run(service.add_team_member, ctx, command).id
    if row.active:
        raise _blocked("This person is already in the team.")
    row.active, row.joined_at, row.left_at = True, ctx.now, None
    ctx.db.flush()
    return row.id


def _change_member(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    row = _mine(ctx, TeamMembership, record_id)
    weight = values.get("weight", row.weight)
    if weight is None or not 0 <= int(weight) <= 100:
        raise _blocked("A share of work is 0 to 100.")
    row.weight = int(weight)
    if "role" in values:
        row.role = values["role"] or None
    if "available" in values:
        row.available = bool(values["available"])


def _remove_member(ctx: ListContext, record_id: str, values: Any) -> None:
    row = _mine(ctx, TeamMembership, record_id)
    if not row.active:
        raise _blocked("This person has already left the team.")
    row.active, row.left_at = False, ctx.now


def _level(values: Mapping[str, Any]) -> int:
    level = values.get("proficiency")
    if level is None or not 1 <= int(level) <= 5:
        raise _blocked("A level is 1 to 5.")
    return int(level)


def _certify(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    person = _person(ctx, values)
    skill = UUID(str(values["skill_id"]))
    held = ctx.db.scalar(
        select(WorkerSkill).where(
            WorkerSkill.tenant_id == ctx.tenant_id,
            WorkerSkill.worker_reference == person,
            WorkerSkill.skill_id == skill,
        )
    )
    if held is not None:
        if held.ended_on is None:
            raise _blocked("This person has the skill already: change its level.")
        # Held again: the same line, its end kept in the history.
        held.proficiency, held.verified_at = _level(values), ctx.now
        held.ended_on = None
        ctx.db.flush()
        return held.id
    command = CertifyWorkerSkill(person, skill, _level(values), ctx.now)
    return _run(service.certify_worker_skill, ctx, command).id


def _relevel(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = _mine(ctx, WorkerSkill, record_id)
    row.proficiency, row.verified_at = _level(values), ctx.now


def _new_shift(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    command = CreateShift(
        UUID(str(values["team_id"])),
        values["starts_at"],
        values["ends_at"],
        int(values.get("capacity") or 0),
    )
    return _run(service.create_shift, ctx, command).id


def _say_availability(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    person = _person(ctx, values)
    starts: datetime = values["starts_at"]
    ends: datetime = values["ends_at"]
    if ctx.db.scalar(
        select(WorkforceAvailability.id).where(
            WorkforceAvailability.tenant_id == ctx.tenant_id,
            WorkforceAvailability.worker_reference == person,
            WorkforceAvailability.starts_at == starts,
            WorkforceAvailability.ends_at == ends,
            WorkforceAvailability.withdrawn_at.is_(None),
        )
    ):
        raise _blocked("These times are said already.")
    command = RecordAvailability(
        person,
        starts,
        ends,
        bool(values.get("available")),
        f"{_OWN_SOURCE}{record_id}",
    )
    return _run(service.record_availability, ctx, command).id


def _withdraw(ctx: ListContext, record_id: str, values: Any) -> None:
    row = _mine(ctx, WorkforceAvailability, record_id)
    if not row.source_reference.startswith(_OWN_SOURCE):
        # Leave and rotas own theirs: it is withdrawn where it was said.
        raise _blocked("This is withdrawn where it came from.")
    if row.withdrawn_at is not None:
        raise _blocked("This is withdrawn already.")
    service.withdraw_availability(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        source_reference=row.source_reference,
    )


def _end(model: Any) -> Any:
    """Ends on a day; the record and its history stay."""

    def run(ctx: ListContext, record_id: str, values: Any) -> None:
        row = _mine(ctx, model, record_id)
        if row.ended_on is not None:
            raise _blocked("This has an end already.")
        row.ended_on = date.fromisoformat(str(values["end_day"]))

    return run


def _ends(kind: str, model: Any, label: str = "End") -> Any:
    return action(
        "end",
        T(f"workforce.action.end_{kind}", label),
        f"workforce.{kind}.change",
        _end(model),
        ask=(
            ActionField(
                "end_day",
                T("workforce.field.end_day", "Last day"),
                "date",
                required=True,
            ),
        ),
    )


def _use_again(ctx: ListContext, record_id: str, values: Any) -> None:
    row = _mine(ctx, WorkforceSkill, record_id)
    if row.ended_on is None:
        raise _blocked("This skill has not ended.")
    row.ended_on = None


def _set_lead(ctx: ListContext, record_id: str, values: Any) -> None:
    team = _mine(ctx, WorkforceTeam, record_id)
    team.lead_reference = _person(ctx, values, "new_lead")


def _person_column(model: Any, column: str, label: str) -> Any:
    return computed(
        f"{column.removesuffix('_reference')}_name", label, _named(model, column)
    )


existing(
    SkillOffer,
    _plain(
        "skill_offer",
        "workforce_skill_offer",
        "Skill from a course",
        title="course",
        ends=kept("What a course offered, and what was decided, stays said."),
    ),
    skill_id=link("workforce_skill", "Skill", uses=_PICKED),
    course=text("Course", 200, uses=_FOUND),
    earned_on=day("Finished on", uses=_PAGE),
    status=text("Status", 12, uses=_PICKED),
)


def _team_still_named(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """A team that something still names is not switched off."""
    if values.get("active") is not False:
        return
    named = [
        words
        for source in active_contributions(TEAM_NAMED_POINT)
        for words in source.by(ctx.db, ctx.tenant_id, record_id)  # type: ignore[attr-defined]
    ]
    if named:
        raise ConflictError(
            f"Still named by {', '.join(named)}: take the team off there first.",
            code="blocked",
        )


RESOURCES: Final[tuple[Resource, ...]] = (
    resource(
        WorkforceTeam,
        check=_team_still_named,
        computed=(_person_column(WorkforceTeam, "lead_reference", "Lead"),),
        actions=(
            action(
                "set_lead",
                T("workforce.action.set_lead", "Set lead"),
                "workforce.team.change",
                _set_lead,
                ask=(_ask_person("new_lead", "Lead"),),
            ),
        ),
    ),
    resource(
        WorkforceSkill,
        actions=(
            _ends("skill", WorkforceSkill),
            action(
                "use_again",
                T("workforce.action.use_again", "Use again"),
                "workforce.skill.change",
                _use_again,
                confirm=T("workforce.action.use_again.effect", "It counts again."),
            ),
        ),
    ),
    resource(
        TeamMembership,
        create=_add_member,
        change=_change_member,
        ask=(_ask_person(),),
        computed=(_person_column(TeamMembership, "worker_reference", "Member"),),
        actions=(
            action(
                "remove",
                T("workforce.action.remove", "Remove from team"),
                "workforce.member.change",
                _remove_member,
                confirm=T(
                    "workforce.action.remove.effect", "They get no more of its work."
                ),
            ),
        ),
    ),
    resource(
        WorkerSkill,
        create=_certify,
        change=_relevel,
        ask=(_ask_person(),),
        computed=(_person_column(WorkerSkill, "worker_reference", "Held by"),),
        actions=(_ends("worker_skill", WorkerSkill),),
    ),
    resource(
        SkillOffer,
        changes=False,
        computed=(_person_column(SkillOffer, "worker_reference", "Who"),),
        actions=(
            action(
                "confirm",
                T("workforce.action.confirm_skill", "Confirm the skill"),
                "workforce.skill_offer.change",
                skill_offers.confirm,
                ask=(
                    ActionField(
                        "proficiency",
                        T("workforce.field.proficiency", "Level, 1 to 5"),
                        "number",
                        required=True,
                        value_type="integer",
                    ),
                ),
                confirm=T(
                    "workforce.action.confirm_skill.effect",
                    "They hold the skill; one already held stays as it is.",
                ),
            ),
            action(
                "decline",
                T("workforce.action.decline_skill", "Don't count it"),
                "workforce.skill_offer.change",
                skill_offers.decline,
                confirm=T("workforce.action.decline_skill.effect", "Nothing is added."),
            ),
        ),
    ),
    resource(
        WorkforceShift,
        create=_new_shift,
        changes=False,
        actions=(_ends("shift", WorkforceShift, "Cancel"),),
    ),
    resource(
        WorkforceAvailability,
        create=_say_availability,
        changes=False,
        ask=(_ask_person(),),
        form_only=("ends_at",),
        computed=(
            _person_column(WorkforceAvailability, "worker_reference", "Who"),
            computed("until", "Until", _until, uses=Use.LIST | Use.PAGE),
            computed("said_by", "Said by", _said_by, uses=Use.PICK | Use.PAGE),
        ),
        actions=(
            action(
                "withdraw",
                T("workforce.action.withdraw", "Withdraw"),
                "workforce.availability.change",
                _withdraw,
                confirm=T("workforce.action.withdraw.effect", "It no longer counts."),
            ),
        ),
    ),
)

__all__ = ["RESOURCES"]
