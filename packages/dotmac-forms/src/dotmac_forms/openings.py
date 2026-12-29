"""A published form that somebody without a login may fill in.

Off until an administrator opens it, form by form. An opening keeps the version
that was opened and the consent words shown with it; neither is ever edited, so
new words or a new version are a new opening. What an accepted answer makes is
the command another module offers (`PublicHandIn`)."""

from __future__ import annotations

import enum
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Final
from uuid import NAMESPACE_URL, UUID, uuid5

from dotmac_kernel.audit_record import acting
from dotmac_kernel.commands import Key
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    action,
    choice,
    existing,
    kept,
    kind,
    lets_go,
    moment,
    reference,
    steps,
    text,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    ListContext,
    SaidRefusal,
)
from dotmac_kernel.record_actions import DONE, Answer
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select

from dotmac_forms.contracts import FieldType
from dotmac_forms.models import Form, FormField, FormOpening

OPEN_RIGHT: Final = "forms.public.open"
HAND_IN_POINT: Final = "forms.public_hand_in"
#: Kinds a visitor may not be asked for: nothing is uploaded.
FILE_KINDS: Final = (FieldType.FILE, FieldType.IMAGE, FieldType.PDF)

_NOT_PUBLIC = T("forms.refused.public", "This form cannot be opened to the public.")
_TWICE = T("forms.refused.public_twice", "This form is open already.")


class OpeningStatus(enum.StrEnum):
    OPEN = "open"
    CLOSED = "closed"


@dataclass(frozen=True, slots=True)
class Told:
    """The one sentence a visitor is told, and the button offered with it."""

    message: str
    button: str = ""


@dataclass(frozen=True, slots=True)
class PublicHandIn:
    """One module's command for what a visitor sent.

    ``take(db, *, tenant_id, actor, submission_id, form_name, answers, consent,
    received_at)``: ``actor`` is the form's own system actor, named after the
    form and holding no right but to hand in; ``answers`` are text by question
    key; ``consent`` is what the visitor agreed to, in the words shown, or
    empty. Sending the same submission twice hands in once.

    ``yes_per_channel(db, tenant_id, channel)``: where the application sets
    connections up, the consent words are asked once for each connected channel
    that may carry offers and whose address the form asks; this says whether a
    yes on that channel could count. ``take`` then takes ``yes_for``, the
    channel codes ticked.

    The rest is optional. ``asks(db, tenant_id)``: sections of questions of the
    module's own, drawn after the form's; their answers come in ``answers``
    under the same keys. ``asks_point(db, tenant_id)``: the visitor may give
    where they are, as ``here.latitude`` and ``here.longitude``. ``answered(db,
    tenant_id, submission_id)``: what to tell them, from what this submission
    said and nothing kept about anybody before. ``more(db, tenant_id,
    submission_id)``: they pressed the button; what to tell them then.
    ``answers_a_day(db, tenant_id)``: how many real answers one visitor may get
    in a day; ``answered`` then takes ``may_tell``, false past that, and where
    nothing is set or nothing can be counted. ``messages_a_day(db, tenant_id)``:
    how many times a day one visitor's yes may have a message sent to what they
    typed; ``take`` then takes ``may_message``, false past that and where
    nothing can be counted.

    What must be there, so that nobody is thanked for something that made
    nothing: ``needs``, groups of question keys of which the form asks at least
    one each, or it is not opened (``needs_said``); ``refuses(answers)``: why
    these answers can make nothing, empty when they can, asked before they are
    taken in.

    ``messages_unticked``: the module's own message confirms what was sent, so
    ``may_message`` is counted and given whether or not the visitor ticked the
    consent words. ``ready(db, tenant_id)``: why this target takes nothing now,
    empty when it does; while it says why, no form is opened for it and a page
    already open reads as not open."""

    code: str
    label: str
    take: Callable[..., None]
    asks: Callable[..., tuple[Any, ...]] | None = None
    asks_point: Callable[..., bool] | None = None
    answered: Callable[..., Told | None] | None = None
    answers_a_day: Callable[..., int] | None = None
    more: Callable[..., Told | None] | None = None
    messages_a_day: Callable[..., int] | None = None
    needs: tuple[tuple[str, ...], ...] = ()
    needs_said: str = ""
    refuses: Callable[[Mapping[str, str]], str] | None = None
    messages_unticked: bool = False
    ready: Callable[..., str] | None = None
    yes_per_channel: Callable[..., bool] | None = None


def actor_of(form_id: UUID) -> UUID:
    """The system actor of a form. No account, so no right beyond handing in."""
    return uuid5(NAMESPACE_URL, f"public-form:{form_id}")


def hand_ins() -> Mapping[str, PublicHandIn]:
    return {
        one.code: one
        for one in active_contributions(HAND_IN_POINT)
        if isinstance(one, PublicHandIn)
    }


def _forms(ctx: ListContext) -> list[tuple[str, str]]:
    rows = ctx.db.scalars(
        select(Form)
        .where(
            Form.tenant_id == ctx.tenant_id,
            Form.published_version_id.is_not(None),
            Form.retired_on.is_(None),
        )
        .order_by(Form.name)
    )
    return [(str(one.id), one.name) for one in rows]


def _targets(ctx: ListContext) -> list[tuple[str, str]]:
    return [(code, one.label) for code, one in sorted(hand_ins().items())]


def _open(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    try:
        form = ctx.db.get(Form, UUID(str(values.get("form") or "")))
    except ValueError:
        form = None
    if (
        form is None
        or form.tenant_id != ctx.tenant_id
        or form.published_version_id is None
        or form.retired_on is not None
    ):
        raise ActionRefused(_NOT_PUBLIC)
    files = ctx.db.scalar(
        select(FormField.id)
        .where(
            FormField.tenant_id == ctx.tenant_id,
            FormField.version_id == form.published_version_id,
            FormField.field_type.in_([k.value for k in FILE_KINDS]),
        )
        .limit(1)
    )
    hand_in = str(values.get("target") or "")
    if files is not None or (hand_in and hand_in not in hand_ins()):
        raise ActionRefused(_NOT_PUBLIC)
    if hand_in and (ready := hand_ins()[hand_in].ready) is not None:
        if why := ready(ctx.db, ctx.tenant_id):
            raise SaidRefusal(why)
    if hand_in and (needed := hand_ins()[hand_in]).needs:
        asked = set(
            ctx.db.scalars(
                select(FormField.key).where(
                    FormField.tenant_id == ctx.tenant_id,
                    FormField.version_id == form.published_version_id,
                )
            )
        )
        if needed.asks is not None:
            asked.update(
                q.key
                for section in needed.asks(ctx.db, ctx.tenant_id)
                for q in section.questions
            )
        if any(asked.isdisjoint(one_of) for one_of in needed.needs):
            raise SaidRefusal(needed.needs_said)
    held = ctx.db.scalar(
        select(FormOpening.id).where(
            FormOpening.tenant_id == ctx.tenant_id,
            FormOpening.form_id == form.id,
            FormOpening.status == OpeningStatus.OPEN.value,
        )
    )
    if held is not None:
        raise ActionRefused(_TWICE)
    ctx.db.add(
        FormOpening(
            id=record_id,
            tenant_id=ctx.tenant_id,
            form_id=form.id,
            form_version_id=form.published_version_id,
            form_name=form.name,
            consent_text=str(values.get("consent_text") or "").strip(),
            hand_in=hand_in,
            status=OpeningStatus.OPEN.value,
            opened_at=ctx.now,
        )
    )
    ctx.db.flush()
    return record_id


def close(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str,
    day: date | None,
    values: Mapping[str, Any],
) -> Answer:
    row = ctx.db.get(FormOpening, record_id, with_for_update=True)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(_NOT_PUBLIC)
    repeated = row.status == OpeningStatus.CLOSED.value
    if not repeated:
        # imported here: the manifest stands on this file
        from dotmac_forms.manifest import module

        with acting(ctx.db, module, FormOpening, "close"):
            row.status, row.closed_at = OpeningStatus.CLOSED.value, ctx.now
    return Answer(
        DONE,
        record_id,
        str(ctx.actor.id),
        row.closed_at or datetime.min,
        OpeningStatus.CLOSED.value,
    )


existing(
    FormOpening,
    kind(
        "form_opening",
        "Public form",
        read=OPEN_RIGHT,
        change=OPEN_RIGHT,
        lifecycle=steps(
            "status",
            start=OpeningStatus.OPEN.value,
            actions=(
                lets_go(
                    action(
                        "close",
                        "Close to the public",
                        right=OPEN_RIGHT,
                        from_states=(OpeningStatus.OPEN.value,),
                        to=OpeningStatus.CLOSED.value,
                        by_rule=True,
                        undone_by="can't be undone, because a new opening is made "
                        "instead",
                    )
                ),
            ),
            running=(OpeningStatus.OPEN.value,),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="form_name",
        plural="Public forms",
        never_from_file="It opens a form to the public: done on the form's page.",
        ends=kept("An opening is closed; its answers stay."),
    ),
    forms=True,  # opened by `_open`
    form_name=text("Form name", 200, uses=Use.LIST | Use.SEARCH),
    form_id=reference("Form", why="the form that was opened", uses=Use.FILE),
    form_version_id=reference(
        "Version", why="the version that was opened", uses=Use.FILE
    ),
    consent_text=text("Consent words", 2000, uses=Use.PAGE | Use.CREATE),
    hand_in=text("Makes", 80, uses=Use.LIST),
    status=choice("Status", OpeningStatus, uses=Use.LIST | Use.FILTER),
    opened_at=moment("Opened", uses=Use.LIST),
    closed_at=moment("Closed", uses=Use.PAGE),
)

OPENINGS: Final = resource(
    FormOpening,
    create=_open,
    changes=False,
    ask=(
        ActionField("form", T("forms.opening.form", "Form"), "select", True, _forms),
        ActionField(
            "target", T("forms.opening.target", "Makes"), "select", False, _targets
        ),
    ),
    refusals=(_NOT_PUBLIC, _TWICE),
)

__all__ = [
    "HAND_IN_POINT",
    "OPENINGS",
    "OPEN_RIGHT",
    "OpeningStatus",
    "PublicHandIn",
    "actor_of",
    "hand_ins",
]
