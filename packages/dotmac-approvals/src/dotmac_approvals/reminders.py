"""Reminders of waiting approvals and tasks, by the messages road, for every
process of every module.

An application that has the templates module composes
``module_with_reminders`` in place of ``module``. Each person who could act is
told, or the one who stands in for them today (a delegation)."""

from __future__ import annotations

import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import access_holds
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.doctype import kind_named
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.page_addresses import NoticePage, notice_page
from dotmac_kernel.person_now import holders
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.work_calendar import calendar_for
from dotmac_template_studio import NOTICE_POINT, OWN_MONEY, NoticeType, raise_notice
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_approvals import registry
from dotmac_approvals import web as _web  # noqa: F401  (has the runs page)
from dotmac_approvals.grants import KernelPeople
from dotmac_approvals.manage import PROCESS_READ
from dotmac_approvals.manifest import module
from dotmac_approvals.models import ProcessRun, ProcessRunStep
from dotmac_approvals.process_contracts import (
    MANAGE_RUNS_PERMISSION,
    MANAGE_SETTINGS_PERMISSION,
    RunState,
    StepState,
)
from dotmac_approvals.processes import asked_of, stuck_steps, waited_steps
from dotmac_approvals.settings import REMINDER_DAYS, TELL_WITHIN_DAYS

_KEY: Final = "approvals.waiting"
#: The runs that wait for someone to choose who approves.
STUCK_RUNS: Final = notice_page("approvals.runs", query="view=stuck")

GROUP_TITLE: Final = LocalizedText("approvals.group_settings", "Approvals")
PAGE_TITLE: Final = LocalizedText("approvals.page_settings", "Approvals")
SECTION_TITLE: Final = LocalizedText("approvals.section_reminders", "Reminders")


def _still_waiting(db: Session, tenant_id: UUID, key: str) -> str | None:
    """Asked just before sending: a step decided meanwhile is not reminded of."""
    _, run_id, position, *_ = key.split(":")
    waiting = db.scalar(
        select(ProcessRunStep.id)
        .join(
            ProcessRun,
            (ProcessRun.tenant_id == ProcessRunStep.tenant_id)
            & (ProcessRun.id == ProcessRunStep.run_id),
        )
        .where(
            ProcessRun.tenant_id == tenant_id,
            ProcessRun.id == UUID(run_id),
            ProcessRun.state == RunState.OPEN,
            ProcessRunStep.position == int(position),
            ProcessRunStep.state == StepState.OPEN,
        )
    )
    return None if waiting is not None else "no longer waiting"


WAITING: Final = NoticeType(
    code=_KEY,
    label="Approval waiting",
    variables=("title", "step", "days", "link"),
    audiences=("approver",),
    outside=(),
    sample={"title": "Claim CL-1", "step": "Manager", "days": "3", "link": "/"},
    still_valid=_still_waiting,
    must_check=True,
)


def remind(db: Session, tenant_id: UUID, now: datetime) -> int:
    """Raise what is due today. Raising again adds nothing."""
    every = resolve(db, REMINDER_DAYS, tenant_id=tenant_id)
    if every <= 0:
        return 0
    calendar = calendar_for(db, tenant_id)
    today = now.astimezone(calendar.zone).date()
    if not calendar.is_working(today):
        return 0
    declarations = {
        code: process.declaration
        for code, process in registry.registered_processes().items()
    }
    made = 0
    for item in waited_steps(
        db,
        tenant_id=tenant_id,
        declarations=declarations,
        people=KernelPeople(db, tenant_id),
    ):
        first = item.since.astimezone(calendar.zone).date() + timedelta(days=1)
        waited = len(calendar.working_days(first, today))
        mark = waited // every  # one message a stretch
        if mark < 1:
            continue
        declaration = declarations[item.run.process_code]
        link = _link(declaration, item.run.subject_id)
        for person in item.people:
            made += raise_notice(
                db,
                tenant_id,
                WAITING,
                key=f"{_KEY}:{item.run.id}:{item.step.position}:{person}:{mark}",
                values={
                    "title": item.run.title or declaration.title or declaration.code,
                    "step": item.step.label,
                    "days": str(waited),
                    "link": link,
                },
                audiences={"approver": [person]},
            )
        made += _in_their_place(
            db,
            tenant_id,
            item,
            declaration,
            WAITING,
            {
                "title": item.run.title or declaration.title or declaration.code,
                "step": item.step.label,
                "days": str(waited),
                "link": link,
            },
            key=f"{_KEY}:{item.run.id}:{item.step.position}:{mark}",
            days=waited,
        )
    return made


def _still_open(db: Session, tenant_id: UUID, key: str) -> str | None:
    _, run_id, position, *_ = key.split(":")
    return _still_waiting(db, tenant_id, f"{_KEY}:{run_id}:{position}")


def _told(code: str, label: str, variables: tuple[str, ...], who: str, **more: Any):
    return NoticeType(
        code=code,
        label=label,
        variables=variables,
        audiences=(who,),
        outside=(),
        channels=("screen", "email"),
        sample={name: "Claim CL-1" if name == "title" else "-" for name in variables},
        **more,
    )


TO_DECIDE: Final = _told(
    "approvals.to_decide",
    "Something waits for your decision",
    ("title", "step", "link"),
    "approver",
    still_valid=_still_open,
    must_check=True,
)
DECIDED: Final = _told(
    "approvals.decided",
    "What you asked for is decided",
    ("title", "outcome", "link"),
    "asker",
    needs_link=False,
)
WITHDRAWN: Final = _told(
    "approvals.withdrawn",
    "A request you were asked to decide was withdrawn",
    ("title", "link"),
    "approver",
    needs_link=False,
)
NOBODY: Final = _told(
    "approvals.nobody_can_approve",
    "Something waits that nobody can approve",
    ("title", "step", "why", "link"),
    "chooser",
    still_valid=_still_open,
    must_check=True,
)

STAND_IN_GONE: Final = _told(
    "approvals.stand_in_cannot_act",
    "A stand-in for an approval cannot act",
    ("title", "step", "link"),
    "chooser",
    still_valid=_still_open,
    must_check=True,
)

#: To who manages runs, where every approver of a step is suspended and they may
#: not read the item: its number and its age, nothing of what it says.
ABSENT: Final = _told(
    "approvals.approver_suspended",
    "An approval waits for an approver who cannot act",
    ("number", "days", "link"),
    "chooser",
    still_valid=_still_open,
    must_check=True,
)

LOWERED: Final = _told(
    "approvals.lowered",
    "Less than you asked for was allowed",
    ("title", "amounts", "link"),
    "asker",
    needs_link=False,
)


def tell_lowered(
    db: Session,
    tenant_id: UUID,
    run_id: UUID,
    position: int,
    actor_id: UUID,
    amounts: str,
) -> None:
    """The claimant and who sent it in are told what was lowered, and why."""
    run = db.get(ProcessRun, run_id)
    process = (
        None if run is None else registry.registered_processes().get(run.process_code)
    )
    if run is None or run.tenant_id != tenant_id or process is None:
        return
    declaration = process.declaration
    people = {run.submitted_by, *(UUID(one) for one in run.own_people)}
    raise_notice(
        db,
        tenant_id,
        LOWERED,
        # the same lowering is the same message, whenever it is said again
        key=f"lowered:{run.id}:{position}:{actor_id}:{sha256(amounts.encode()).hexdigest()[:16]}",
        values={
            "title": run.title or declaration.title or declaration.code,
            "amounts": amounts,
            "link": _link(declaration, run.subject_id),
        },
        audiences={"asker": sorted(people - {actor_id}, key=str)},
        instead=OWN_MONEY if declaration.own_money else None,
    )


registry.install_lowering_teller(tell_lowered)

TEXTS: Final = tuple(
    MessageText(notice.code, subject, body, channel)
    for notice, subject, body in (
        (WAITING, "Still waiting: {title}", "{title} ({step}) waits {days} days."),
        (TO_DECIDE, "For your decision: {title}", "{title} ({step}): {link}"),
        (
            NOBODY,
            "Nobody can approve: {title}",
            "{title} ({step}) waits until you choose who approves it. {why} {link}",
        ),
        (
            STAND_IN_GONE,
            "Stand-in cannot act: {title}",
            "{title} ({step}): the stand-in named for it cannot act, so it waits "
            "for the person themselves. {link}",
        ),
        (
            ABSENT,
            "{number} waits for an approver",
            "{number} has waited {days} days for an approver who cannot act. {link}",
        ),
        (DECIDED, "{title}: {outcome}", "{title}: {outcome}. {link}"),
        (WITHDRAWN, "Withdrawn: {title}", "{title} needs no decision any more."),
        (LOWERED, "Lowered: {title}", "{title}: {amounts}. {link}"),
    )
    for channel in notice.channels
)
_OUTCOMES: Final = {
    RunState.COMPLETED.value: "approved",
    RunState.REJECTED.value: "refused",
    RunState.SENT_BACK.value: "sent back to you",
}


def _link(declaration: Any, subject_id: str) -> NoticePage:
    """The item's page; delivery makes the address."""
    return NoticePage(
        kind=declaration.kind, link=declaration.link or "", record=subject_id
    )


def _numbered(
    db: Session, tenant_id: UUID, declaration: Any, subject_id: str
) -> tuple[str, str]:
    """The item's number and the right that reads it. Unknown: what the kind of
    item is called, and no right, so nobody is taken to be a reader."""
    called = declaration.title or declaration.code
    found = kind_named(declaration.record or declaration.kind)
    if found is None:
        return called, ""
    said, table = found
    column = next(
        (table.c[name] for name in ("number", "reference") if name in table.c), None
    )
    number = None
    if column is not None:
        number = db.scalar(
            select(column).where(
                table.c.tenant_id == tenant_id, table.c.id == UUID(subject_id)
            )
        )
    return str(number or called), said.read


def _in_their_place(
    db: Session,
    tenant_id: UUID,
    item: Any,
    declaration: Any,
    notice: NoticeType,
    values: dict[str, Any],
    *,
    key: str,
    days: int,
) -> int:
    """Who manages runs, when a suspension leaves a step nobody: the message
    itself for who may read the item, its number and age for the others."""
    if not set(item.people) <= access_holds.suspended(db, tenant_id):
        return 0
    number, read = _numbered(db, tenant_id, declaration, item.run.subject_id)
    readers = {one.id for one in holders(db, tenant_id, read)} if read else set()
    made = 0
    for one in holders(db, tenant_id, MANAGE_RUNS_PERMISSION):
        if one.id in readers:
            made += raise_notice(
                db,
                tenant_id,
                notice,
                # the start of the key is what the send check reads
                key=f"{key}:{one.id}",
                values=values,
                audiences={"approver": [one.id]},
            )
        else:
            made += raise_notice(
                db,
                tenant_id,
                ABSENT,
                key=f"absent:{item.run.id}:{item.step.position}:{one.id}",
                values={
                    "number": number,
                    "days": str(days),
                    "link": notice_page("approvals.runs"),
                },
                audiences={"chooser": [one.id]},
            )
    return made


def tell(db: Session, tenant_id: UUID, now: datetime) -> int:
    """Each new step to who decides it, each outcome to who asked. Raising the
    same occurrence again adds nothing, so every road is caught by looking."""
    declarations = {
        code: process.declaration
        for code, process in registry.registered_processes().items()
    }
    made = 0
    people = KernelPeople(db, tenant_id)
    choosers: frozenset[UUID] | None = None
    for item in waited_steps(
        db,
        tenant_id=tenant_id,
        declarations=declarations,
        people=people,
    ):
        declaration = declarations[item.run.process_code]
        if item.unstood:
            if choosers is None:
                choosers = people.holders(MANAGE_RUNS_PERMISSION)
            for chooser in sorted(choosers, key=str):
                made += raise_notice(
                    db,
                    tenant_id,
                    STAND_IN_GONE,
                    key=f"stand_in:{item.run.id}:{item.step.position}:{chooser}",
                    values={
                        "title": item.run.title
                        or declaration.title
                        or declaration.code,
                        "step": item.step.label,
                        "link": notice_page("approvals.runs"),
                    },
                    audiences={"chooser": [chooser]},
                    now=now,
                )
        for person in item.people:
            made += raise_notice(
                db,
                tenant_id,
                TO_DECIDE,
                key=f"decide:{item.run.id}:{item.step.position}:{person}",
                values={
                    "title": item.run.title or declaration.title or declaration.code,
                    "step": item.step.label,
                    "link": _link(declaration, item.run.subject_id),
                },
                audiences={"approver": [person]},
                now=now,
            )
        made += _in_their_place(
            db,
            tenant_id,
            item,
            declaration,
            TO_DECIDE,
            {
                "title": item.run.title or declaration.title or declaration.code,
                "step": item.step.label,
                "link": _link(declaration, item.run.subject_id),
            },
            key=f"decide:{item.run.id}:{item.step.position}",
            days=(now - item.since).days,
        )
    made += _tell_nobody(db, tenant_id, declarations, now)
    within = timedelta(days=resolve(db, TELL_WITHIN_DAYS, tenant_id=tenant_id))
    finished = db.scalars(
        select(ProcessRun).where(
            ProcessRun.tenant_id == tenant_id,
            ProcessRun.process_code.in_(list(declarations)),
            ProcessRun.state.in_([*_OUTCOMES, RunState.CANCELLED.value]),
            ProcessRun.completed_at >= now - within,
        )
    ).all()
    for run in finished:
        declaration = declarations[run.process_code]
        if run.state == RunState.CANCELLED:
            for person in asked_of(db, run, declaration, KernelPeople(db, tenant_id)):
                made += raise_notice(
                    db,
                    tenant_id,
                    WITHDRAWN,
                    key=f"withdrawn:{run.id}:{person}",
                    values={
                        "title": run.title or declaration.title or declaration.code,
                        "link": _link(declaration, run.subject_id),
                    },
                    audiences={"approver": [person]},
                    now=now,
                )
            continue
        made += raise_notice(
            db,
            tenant_id,
            DECIDED,
            key=f"decided:{run.id}:{run.state}",
            values={
                "title": run.title or declaration.title or declaration.code,
                "outcome": _OUTCOMES[str(run.state)],
                "link": _link(declaration, run.subject_id),
            },
            audiences={"asker": [run.submitted_by]},
            now=now,
            # approval is told by the payment; this is for a refusal
            instead=OWN_MONEY
            if declaration.own_money and run.state != RunState.COMPLETED
            else None,
        )
    return made


def _tell_nobody(
    db: Session, tenant_id: UUID, declarations: dict[str, Any], now: datetime
) -> int:
    """A step nobody can approve, once to each who may choose who."""
    people = KernelPeople(db, tenant_id)
    stuck = stuck_steps(
        db, tenant_id=tenant_id, declarations=declarations, people=people
    )
    if not stuck:
        return 0
    choosers = people.holders(MANAGE_RUNS_PERMISSION)
    runs = {
        run.id: run
        for run in db.scalars(
            select(ProcessRun).where(
                ProcessRun.tenant_id == tenant_id,
                ProcessRun.id.in_([step.run_id for step in stuck]),
            )
        )
    }
    made = 0
    for step in stuck:
        run = runs[step.run_id]
        declaration = declarations[run.process_code]
        for person in sorted(choosers, key=str):
            made += raise_notice(
                db,
                tenant_id,
                NOBODY,
                key=f"nobody:{run.id}:{step.position}:{person}",
                values={
                    "title": run.title or declaration.title or declaration.code,
                    "step": step.label,
                    "why": step.reason or "Nobody can take this step.",
                    "link": STUCK_RUNS,
                },
                audiences={"chooser": [person]},
                now=now,
            )
    return made


def telling_job(db: Session, scope: Any, run_context: Any) -> Any:
    made = tell(db, scope.tenant_id, datetime.now(UTC))
    runner = sys.modules[type(run_context).__module__]
    return runner.JobOutcome(detail="told", counters={"messages": made})


def reminders_job(db: Session, scope: Any, run_context: Any) -> Any:
    made = remind(db, scope.tenant_id, datetime.now(UTC))
    # The outcome class belongs to the runner, which a module never imports.
    runner = sys.modules[type(run_context).__module__]
    return runner.JobOutcome(detail="reminded", counters={"messages": made})


module_with_reminders = replace(
    module,
    dependencies=(*module.dependencies, "template_studio"),
    contributions=(
        *module.contributions,
        *(
            Contribution(NOTICE_POINT, one)
            for one in (
                WAITING,
                TO_DECIDE,
                DECIDED,
                WITHDRAWN,
                NOBODY,
                STAND_IN_GONE,
                LOWERED,
                ABSENT,
            )
        ),
        *(Contribution(MESSAGE_TEXTS_POINT, text) for text in TEXTS),
    ),
    jobs=(
        *module.jobs,
        JobSpec(
            code="approvals.waiting_reminders",
            handler="dotmac_approvals.reminders:reminders_job",
            plane="tenant",
            interval_seconds=86_400,
            max_interval_seconds=86_400,
            description="Remind of approvals and tasks that are waiting.",
        ),
        JobSpec(
            code="approvals.telling",
            handler="dotmac_approvals.reminders:telling_job",
            plane="tenant",
            interval_seconds=60,
            max_interval_seconds=3600,
            description="Tell who decides, and who asked.",
        ),
    ),
    setting_domains=(*module.setting_domains, "approvals"),
    settings_pages=(
        *module.settings_pages,
        SettingsPageSpec(
            code="approvals.general",
            title=PAGE_TITLE,
            group="approvals",
            fields=(
                SettingsField(
                    "approvals", REMINDER_DAYS.key, "number", section="reminders"
                ),
                SettingsField(
                    "approvals", TELL_WITHIN_DAYS.key, "number", section="reminders"
                ),
            ),
            sections=(SettingsSection("reminders", SECTION_TITLE),),
            search=("approval", "reminder"),
            read=PROCESS_READ,
            manage=MANAGE_SETTINGS_PERMISSION,
        ),
    ),
    settings_groups=(
        *module.settings_groups,
        SettingsGroup("approvals", GROUP_TITLE, order=40),
    ),
    words=(*module.words, GROUP_TITLE, PAGE_TITLE, SECTION_TITLE),
)

__all__ = [
    "DECIDED",
    "NOBODY",
    "STAND_IN_GONE",
    "TO_DECIDE",
    "WAITING",
    "WITHDRAWN",
    "module_with_reminders",
    "remind",
    "tell",
]
