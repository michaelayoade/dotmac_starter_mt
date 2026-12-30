"""A technician on a visit sends a customer's identity paper (the record is
party's). Runs exactly when party, work orders and files all run.

While the visit is running a request stands open for the one person on it, for
the visit's customer only; it goes when they send or the visit ends. Off until
an administrator switches it on.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_files.links import list_file_links, release_file_link
from dotmac_kernel.audit_record import acting
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Follower, Partner, link_on
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.models import PartyPerson
from dotmac_kernel.modules import ModuleManifest, ModulePlane
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve_value,
)
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_party.identity_captures import (
    VISIT_GATE_POINT,
    CaptureProgress,
    IdentityCapture,
)
from dotmac_party.manifest import module as party_module
from sqlalchemy.orm import Session

from dotmac_work_orders.lifecycle import TERMINAL_STATUSES, Status
from dotmac_work_orders.models import WorkOrder

CODE: Final = "work_orders_identity_papers"
ON: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("work_orders_identity_papers"),
    key="identity_from_visits",
    value_type=SettingValueType.boolean,
    default=False,
    label="Technicians may send a customer's identity paper during a visit",
    description="A request stands open for the person on a running visit.",
)
#: How long a sent photo is kept is the accountant's or lawyer's to say; until
#: it is said nothing is asked of anybody.
KEEP_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("work_orders_identity_papers"),
    key="identity_paper_keep_days",
    value_type=SettingValueType.integer,
    default=0,
    min_value=0,
    max_value=36_500,
    label="Days a sent identity paper is kept (0: not chosen yet)",
    description="Choose before technicians may send papers. After these days the "
    "photo is taken off; the record of the visit stays.",
)
register_specs([ON, KEEP_DAYS])

#: A merge of two people must move their papers, by the general rule of who
#: still holds a person. Until that rule is in, nothing is asked of anybody.
MERGE_COVERED: Final = True

_RUNNING: Final = (Status.IN_PROGRESS.value, Status.PAUSED.value)
_ENDED: Final = tuple(status.value for status in TERMINAL_STATUSES)


def _visit(db: Session, tenant_id: UUID, visit_id: Any) -> WorkOrder | None:
    row = db.get(WorkOrder, visit_id) if visit_id else None
    return None if row is None or row.tenant_id != tenant_id else row


def _person_on(visit: WorkOrder) -> UUID | None:
    return visit.installer_id or visit.current_assignee_id


def _of_visit(db: Session, tenant_id: UUID, visit_id: UUID) -> list[IdentityCapture]:
    return list(
        db.scalars(
            sa.select(IdentityCapture).where(
                IdentityCapture.tenant_id == tenant_id,
                IdentityCapture.visit_id == visit_id,
            )
        )
    )


def _days(db: Session, tenant_id: UUID) -> int:
    value = resolve_value(db, KEEP_DAYS.domain, KEEP_DAYS.key, tenant_id=tenant_id)
    return int(value or 0)


def ready(db: Session, tenant_id: UUID) -> bool:
    """Switched on is not enough: how long a photo stays must be chosen, and a
    merge must take the papers along."""
    return MERGE_COVERED and _days(db, tenant_id) > 0


def _release(db: Session, tenant_id: UUID, record_id: UUID, now: datetime) -> None:
    scope = TenantScope(tenant_id)
    record_type = "party.identity_capture"
    for found in list_file_links(
        db, scope=scope, record_type=record_type, record_id=record_id
    ):
        release_file_link(
            db,
            scope=scope,
            file_id=found.file_id,
            record_type=record_type,
            record_id=record_id,
            now=now,
        )


def open_request(ctx: Any, model: type, code: str, record_id: UUID, key: Any) -> None:
    if model is not WorkOrder:
        return
    visit = _visit(ctx.db, ctx.tenant_id, record_id)
    if visit is None or visit.status not in _RUNNING or visit.customer_id is None:
        return
    if not ready(ctx.db, ctx.tenant_id):
        return
    person = _person_on(visit)
    # only a person has an identity to check
    if person is None or ctx.db.get(PartyPerson, visit.customer_id) is None:
        return
    # once per person and visit: what was sent is not asked again
    if any(
        row.holder_party_id == person
        for row in _of_visit(ctx.db, ctx.tenant_id, visit.id)
    ):
        return
    ctx.db.add(
        IdentityCapture(
            id=uuid4(),
            tenant_id=ctx.tenant_id,
            party_id=visit.customer_id,
            reference=visit.public_id,
            progress=CaptureProgress.ASKED,
            holder_party_id=person,
            visit_id=visit.id,
        )
    )
    ctx.db.flush()


def close_requests(ctx: Any, model: type, code: str, record_id: UUID, key: Any) -> None:
    """Runs also while the link is off: after its visit ended, or the visit went
    to somebody else, nothing stays open and nothing stays theirs to see. An
    unsent photo is taken off."""
    if model is IdentityCapture and code == "close":
        _release(ctx.db, ctx.tenant_id, record_id, ctx.now)
        return
    if model is not WorkOrder:
        return
    visit = _visit(ctx.db, ctx.tenant_id, record_id)
    if visit is None:
        return
    for found in _of_visit(ctx.db, ctx.tenant_id, visit.id):
        row: IdentityCapture = found
        if visit.status not in _ENDED and row.holder_party_id == _person_on(visit):
            continue
        if row.progress == CaptureProgress.ASKED:
            # the photo first: it comes off even if the rest fails
            _release(ctx.db, ctx.tenant_id, row.id, ctx.now)
            with acting(
                ctx.db, party_module, IdentityCapture, "close", cause="visit_over"
            ):
                row.progress = CaptureProgress.CLOSED
        elif row.progress == CaptureProgress.SENT:
            with acting(
                ctx.db, party_module, IdentityCapture, "file", cause="visit_over"
            ):
                row.progress = CaptureProgress.FILED
    ctx.db.flush()


def remove_old(db: Session, tenant_id: UUID, now: datetime) -> int:
    """Photos sent longer ago than the chosen days are taken off."""
    days = _days(db, tenant_id)
    if days <= 0:
        return 0
    old = db.scalars(
        sa.select(IdentityCapture.id).where(
            IdentityCapture.tenant_id == tenant_id,
            IdentityCapture.progress.in_((CaptureProgress.SENT, CaptureProgress.FILED)),
            IdentityCapture.sent_at < now - timedelta(days=days),
        )
    ).all()
    for record_id in old:
        _release(db, tenant_id, record_id, now)
    return len(old)


def age_job(db: Session, scope: Any, run_context: Any) -> Any:
    seen = remove_old(db, scope.tenant_id, datetime.now(UTC))
    # The outcome class belongs to the runner, which a module never imports.
    runner = sys.modules[type(run_context).__module__]
    return runner.JobOutcome(detail="read", counters={"past_their_days": seen})


def may_send(db: Session, tenant_id: UUID, visit_id: UUID, person_id: UUID) -> bool:
    """Asked at the press: switched on, the visit still running and this person
    still the one on it."""
    if not link_on(db, tenant_id, CODE) or not ready(db, tenant_id):
        return False
    visit = _visit(db, tenant_id, visit_id)
    return (
        visit is not None
        and visit.status in _RUNNING
        and _person_on(visit) == person_id
    )


_TITLE: Final = T("party.visit_identity", "Identity papers from visits")

module = ModuleManifest(
    code=CODE,
    version="0.1.0a1",
    core=False,
    joins=("party", "work_orders", "files"),
    job_package="dotmac_work_orders",
    effects=("gives_access",),
    switch=ON,
    setting_domains=("work_orders_identity_papers",),
    followers=(
        Follower(
            "action",
            open_request,
            held_because="it only opens a request; off, none is opened",
        ),
        Follower("action", close_requests, even_off=True),
    ),
    contributions=(Contribution(VISIT_GATE_POINT, Partner(CODE, may_send)),),
    jobs=(
        JobSpec(
            code="identity_paper_age",
            handler="dotmac_work_orders.identity_paper_link:age_job",
            plane=ModulePlane.TENANT,
            interval_seconds=86_400,
            even_off=True,
            description="Take off identity photos kept longer than chosen.",
        ),
    ),
    words=(_TITLE,),
    settings_pages=(
        SettingsPageSpec(
            code="party.visit_identity",
            title=_TITLE,
            group="party",
            fields=(
                SettingsField(
                    "work_orders_identity_papers", ON.key, "switch", section="visits"
                ),
                SettingsField(
                    "work_orders_identity_papers",
                    KEEP_DAYS.key,
                    "number",
                    section="visits",
                ),
            ),
            sections=(SettingsSection("visits", _TITLE),),
            search=("visit", "identity"),
            read="party.settings.read",
            manage="party.settings.manage",
        ),
    ),
)

__all__ = [
    "CODE",
    "KEEP_DAYS",
    "ON",
    "age_job",
    "close_requests",
    "may_send",
    "module",
    "open_request",
    "ready",
    "remove_old",
]
