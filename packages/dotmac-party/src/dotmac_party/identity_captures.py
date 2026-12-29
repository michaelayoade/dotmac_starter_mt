"""What a technician brings from a visit so that the office can check who a
customer is: a photo of their paper, their date of birth and how they agreed.

The technician sends and can't read it back. Staff who may show identity numbers
read it, type the number on the identity record and run the check there: this
record holds no number and changes nothing by itself.
"""

from __future__ import annotations

import enum
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any, Final, cast
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import record_actions
from dotmac_kernel.audit_record import acting
from dotmac_kernel.commands import DONE, Answer
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Record,
    action,
    choice,
    day,
    kept,
    kind,
    link_outside,
    moment,
    reference,
    shown_to,
    steps,
    text,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.party_held import moves, says
from dotmac_kernel.prerequisites import PARTY_PERSON_CATALOG_V1
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.web_surfaces import INSTALLER
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_party.models import SCHEMA

#: ``Partner`` of ``(db, tenant_id, visit_id, person_id) -> bool``: the visit is
#: running and this person is the one on it. Absent: refused.
VISIT_GATE_POINT: Final = "party.identity_visit_gate"


class CaptureProgress(enum.StrEnum):
    #: Open for the person on a running visit.
    ASKED = "asked"
    SENT = "sent"
    #: Sent, and no longer the technician's to see.
    FILED = "filed"
    CLOSED = "closed"


_NOT_NOW: Final = T(
    "party.identity_capture.not_on_visit", "This is possible during your visit only"
)
_NEEDED: Final = T(
    "party.identity_capture.needed", "Say how the customer agreed and add the photo"
)
_NOT_A_DAY: Final = T("party.identity_capture.not_a_day", "That date is not possible")


class IdentityCapture(Record):
    __tablename__ = "identity_captures"
    __kind__ = kind(
        "identity_capture",
        "Identity paper from a visit",
        # whoever reads the photo reads the number on it
        # its own right: the data's name comes from it
        read="party.identity_capture.show",
        change="party.identity.change",
        lifecycle=steps(
            "progress",
            start="asked",
            running=("asked",),
            actions=(
                action(
                    "send",
                    "Send their identity paper",
                    right="party.identity.change",
                    from_states=("asked",),
                    to="sent",
                    undone_by="can't be undone, because a paper shown stays shown",
                    ask={
                        "born_said": day("Date of birth"),
                        "agreed_how": text("How the customer agreed", 200),
                    },
                    optional=("born_said",),
                ),
                action(
                    "close",
                    "No longer needed",
                    right="party.identity.change",
                    from_states=("asked",),
                    to="closed",
                    follows=("visit_over",),
                    undone_by="can't be undone, because a visit opens a new one",
                ),
                # nobody presses it: a sent paper is the office's after the visit
                action(
                    "file",
                    "Kept for the office",
                    right="party.identity.change",
                    from_states=("sent",),
                    to="filed",
                    job_only=True,
                    follows=("visit_over",),
                    undone_by="can't be undone, because the visit is over",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="reference",
        plural="Identity papers from visits",
        no_import="A technician sends it during a visit.",
        ends=kept("What a customer showed, and how they agreed."),
        files=True,
        # as on Identity details: who may read the history is not who may see
        # the paper
        unrecorded=("born_on", "consent_said"),
        shown=(
            # they add the photo and send, and see what they sent until the visit
            # ends or goes to somebody else
            shown_to(
                INSTALLER,
                fields=("reference", "progress"),
                account="holder_party_id",
                actions=("send",),
                attaches=("asked",),
                only={"progress": ("asked", "sent")},
            ),
        ),
    )
    __table_args__ = (
        sa.ForeignKeyConstraint(
            ["tenant_id", "party_id"],
            ["parties.tenant_id", "parties.id"],
            ondelete="RESTRICT",
            name="fk_identity_captures_party_id",
        ),
        sa.Index("ix_identity_captures_visit", "tenant_id", "visit_id"),
        {"schema": SCHEMA},
    )

    party_id: Mapped[UUID] = link_outside(
        "kernel",
        "party",
        "Person",
        prerequisite=PARTY_PERSON_CATALOG_V1.name,
        uses=Use.LIST | Use.FILTER,
    )
    #: The visit's number.
    reference: Mapped[str] = text("Visit", 80, uses=Use.LIST | Use.SEARCH)
    progress: Mapped[str] = choice(
        "State",
        CaptureProgress,
        default=CaptureProgress.ASKED,
        uses=Use.LIST | Use.FILTER,
    )
    holder_party_id: Mapped[UUID] = link_outside(
        "kernel",
        "party",
        "Technician",
        prerequisite=PARTY_PERSON_CATALOG_V1.name,
        uses=Use.LIST,
    )
    visit_id: Mapped[UUID] = mapped_column(sa.Uuid())
    born_on: Mapped[date | None] = day("Date of birth", uses=Use.PAGE)
    consent_said: Mapped[str | None] = text(
        "How the customer agreed", 200, uses=Use.PAGE
    )
    sent_at: Mapped[datetime | None] = moment("Sent", uses=Use.LIST)


def _on_visit(ctx: ListContext, row: IdentityCapture) -> bool:
    try:
        entries: Any = active_contributions(VISIT_GATE_POINT)
    except ContributionError:
        return False
    person = UUID(ctx.actor_id)
    return row.holder_party_id == person and any(
        entry.target(ctx.db, ctx.tenant_id, row.visit_id, person) for entry in entries
    )


def _added(ctx: ListContext, record_id: UUID) -> bool:
    """Whether this person added a file to the request: the photo."""
    road = record_files_road()
    if road is None or road.removable is None:
        return False
    return bool(road.removable(ctx, IDENTITY_CAPTURE_DATA, record_id))


#: The first zone to reach a new day: no birth day lies after today there.
_EARLIEST_ZONE: Final = timezone(timedelta(hours=14))


def _born(value: Any) -> date | None:
    if not value:
        return None
    try:
        said = value if isinstance(value, date) else date.fromisoformat(str(value))
    except ValueError:
        raise ActionRefused(_NOT_A_DAY) from None
    if not date(1900, 1, 1) <= said <= datetime.now(_EARLIEST_ZONE).date():
        raise ActionRefused(_NOT_A_DAY)
    return said


def _send(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Any,
    reason: str = "",
    day: Any = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    row = ctx.db.scalar(
        sa.select(IdentityCapture)
        .where(
            IdentityCapture.tenant_id == ctx.tenant_id,
            IdentityCapture.id == record_id,
        )
        .with_for_update()
    )
    if row is None or row.progress != CaptureProgress.ASKED or not _on_visit(ctx, row):
        raise ActionRefused(_NOT_NOW)
    given = values or {}
    how = str(given.get("agreed_how") or "").strip()
    if not how or not _added(ctx, record_id):
        raise ActionRefused(_NEEDED)
    born_on = _born(given.get("born_said"))
    # imported here: the manifest stands on this file
    from dotmac_party.manifest import module

    with acting(ctx.db, module, IdentityCapture, "send"):
        row.born_on = born_on
        row.consent_said = how[:200]
        row.sent_at = datetime.now(UTC)
        row.progress = CaptureProgress.SENT
    ctx.db.flush()
    return Answer(DONE, row.id, ctx.actor_id, row.sent_at, str(row.progress))


CAPTURES: Final = resource(
    cast(Any, IdentityCapture),
    changes=False,
    refusals=(_NOT_NOW, _NEEDED, _NOT_A_DAY),
)
IDENTITY_CAPTURE_DATA: Final = CAPTURES.code


def wire() -> None:
    record_actions.carried_by(
        IdentityCapture,
        "send",
        _send,
        audiences=(INSTALLER,),
        moves_value=False,
        # it writes the status itself, as the step's own command
        inside=True,
    )


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        IdentityCapture,
        "visit_id",
        reference(
            "Visit",
            why=(
                "The visit the paper is asked for on, set when the visit starts, "
                "before anything is taken down; who may send it is asked by it, and "
                "it is closed with the visit."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

__all__ = [
    "CAPTURES",
    "VISIT_GATE_POINT",
    "CaptureProgress",
    "IdentityCapture",
    "wire",
]


# a merge takes the papers along with the person
_WAITING = "progress = 'asked'"
says(IdentityCapture.party_id, moves("identity paper", _WAITING))
says(IdentityCapture.holder_party_id, moves("identity paper to take", _WAITING))
