"""The public page of an opened form. Its questions are drawn by the same
template as every questionnaire.

The answer is the same whoever writes and whatever becomes of it, so it says
nothing about who is known here. Nothing can be uploaded."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import jinja2
from dotmac_kernel import channels
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.middleware.csrf import require_csrf
from dotmac_kernel.middleware.rate_limit import (
    AccountAttemptUnavailable,
    public_page_over_limit,
)
from dotmac_kernel.middleware.security_headers import allow_own_location
from dotmac_kernel.models import Tenant
from dotmac_kernel.page_addresses import app_address
from dotmac_kernel.record_follow_ups import follow_up
from dotmac_kernel.settings_resolver import resolve
from dotmac_ui.components import template_dir
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from dotmac_forms.contracts import (
    AnswerInput,
    ContractError,
    FieldType,
    SubmissionRequest,
)
from dotmac_forms.definitions import Question, Section
from dotmac_forms.limits import ALLOWED, OWN_HOSTS, PER_ADDRESS, PER_FORM
from dotmac_forms.link_codes import carried
from dotmac_forms.models import (
    Form,
    FormField,
    FormFieldOption,
    FormOpening,
    FormSection,
)
from dotmac_forms.openings import (
    FILE_KINDS,
    OpeningStatus,
    PublicHandIn,
    Told,
    actor_of,
    hand_ins,
)
from dotmac_forms.service import ONE_TICK, FormError, agreed_to, submit_form
from dotmac_forms.web import answer_of

logger = logging.getLogger(__name__)

_HERE = Path(__file__).resolve().parent
_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "same-origin",
    "X-Robots-Tag": "noindex, nofollow",
}
_GONE = "This form is not open."
_HOUR = 3600


def _environment() -> jinja2.Environment:
    templates = _HERE / "templates"
    return jinja2.Environment(
        loader=jinja2.ChoiceLoader(
            [
                jinja2.PrefixLoader({"forms": jinja2.FileSystemLoader(templates)}),
                jinja2.FileSystemLoader(template_dir()),
            ]
        ),
        autoescape=True,
    )


def _page(request: Request, status: int = 200, **values: Any) -> HTMLResponse:
    text = (
        _environment()
        .get_template("forms/public/form.html")
        .render(csrf_token=getattr(request.state, "csrf_token", ""), **values)
    )
    return HTMLResponse(text, status_code=status, headers=_HEADERS)


def _limited(
    request: Request, db: Session, tenant_id: UUID, opening_id: UUID
) -> Response | None:
    """Counted before anything is looked up."""
    per_address = int(resolve(db, PER_ADDRESS, tenant_id=tenant_id))
    per_form = int(resolve(db, PER_FORM, tenant_id=tenant_id))
    try:
        over = public_page_over_limit(
            request,
            "form",
            (
                ("address:{address}", per_address, _HOUR),
                (f"form:{opening_id}", per_form, _HOUR),
            ),
        )
    except AccountAttemptUnavailable:
        return _page(request, 503, state="told", title="Try again later.")
    if over:
        return _page(request, 429, state="told", title="Try again later.")
    return None


def _opening(db: Session, tenant_id: UUID, opening_id: UUID) -> FormOpening | None:
    row = db.get(FormOpening, opening_id)
    if (
        row is None
        or row.tenant_id != tenant_id
        or row.status != OpeningStatus.OPEN.value
        or not resolve(db, ALLOWED, tenant_id=tenant_id)
    ):
        return None
    # a retired form's page takes no answers until it is brought back
    retired = select(Form.retired_on).where(
        Form.tenant_id == tenant_id, Form.id == row.form_id
    )
    if db.scalar(retired) is not None:
        return None
    target = hand_ins().get(row.hand_in)
    if target is not None and target.ready is not None:
        if target.ready(db, tenant_id):
            return None
    return row


def sections_of(db: Session, tenant_id: UUID, version_id: UUID) -> tuple[Section, ...]:
    fields = db.scalars(
        select(FormField)
        .where(FormField.tenant_id == tenant_id, FormField.version_id == version_id)
        .order_by(FormField.position, FormField.key)
    ).all()
    options: dict[UUID, list[tuple[str, str]]] = {}
    for option in db.scalars(
        select(FormFieldOption)
        .where(
            FormFieldOption.tenant_id == tenant_id,
            FormFieldOption.field_id.in_([f.id for f in fields]),
            FormFieldOption.active.is_(True),
        )
        .order_by(FormFieldOption.position)
    ):
        options.setdefault(option.field_id, []).append((option.value, option.label))
    drawn = []
    for section in db.scalars(
        select(FormSection)
        .where(FormSection.tenant_id == tenant_id, FormSection.version_id == version_id)
        .order_by(FormSection.position, FormSection.key)
    ):
        questions = tuple(
            Question(
                f.key,
                f.label,
                FieldType(f.field_type),
                f.required,
                tuple(options.get(f.id, ())),
            )
            for f in fields
            if f.section_id == section.id and FieldType(f.field_type) not in FILE_KINDS
        )
        drawn.append(Section(section.key, section.title, questions))
    return tuple(drawn)


#: the form's own question whose answer is the address on such a channel
_ASKED_AS = {channels.EMAIL: "email", channels.PHONE: "phone"}


def _yes_boxes(
    db: Session,
    opening: FormOpening,
    target: PublicHandIn | None,
    sections: tuple[Section, ...],
) -> list[tuple[str, str]] | None:
    """(channel, words) of each box asking a yes; None where the one tick is
    asked instead. A channel is offered only with a connection set up for it."""
    if (
        target is None
        or target.yes_per_channel is None
        or not channels.connections_known()
    ):
        return None
    if not opening.consent_text:
        return []
    asked = {q.key for s in sections for q in s.questions}
    boxes: dict[str, str] = {}
    for connection in channels.offered(db, opening.tenant_id, "marketing"):
        channel = connection.channel
        if _ASKED_AS.get(channel.address) in asked and target.yes_per_channel(
            db, opening.tenant_id, channel
        ):
            boxes[channel.code] = f"By {channel.name}: {opening.consent_text}"
    return list(boxes.items())


def _asking(
    request: Request,
    db: Session,
    opening: FormOpening,
    *,
    key: str,
    given: FormData | None = None,
    refused: bool = False,
    why: str = "",
    link: dict[str, str] | None = None,
) -> Response:
    sections = sections_of(db, opening.tenant_id, opening.form_version_id)
    target = hand_ins().get(opening.hand_in)
    boxes = _yes_boxes(db, opening, target, sections)
    sections = (*sections, *_more_sections(db, opening, target))
    point = _asks_point(request, db, opening, target)
    values = {
        q.key: ""
        if given is None
        else list(given.getlist(q.key))
        if q.type is FieldType.MULTI_CHOICE
        else str(given.get(q.key, ""))
        for s in sections
        for q in s.questions
    }
    return _page(
        request,
        422 if refused else 200,
        state="refused" if refused else "asking",
        why=why,
        title=opening.form_name,
        opening_id=opening.id,
        key=key,
        sections=sections,
        values=values,
        consent=opening.consent_text if boxes is None else "",
        agreed=bool(given and given.get("_agree")),
        boxes=[
            (code, words, bool(given and given.get(f"_agree_{code}")))
            for code, words in boxes or ()
        ],
        point=point,
        link=link or {},
    )


def _more_sections(
    db: Session, opening: FormOpening, target: PublicHandIn | None
) -> tuple[Section, ...]:
    """What the module taking the form asks on top of it."""
    if target is None or target.asks is None:
        return ()
    return target.asks(db, opening.tenant_id)


def _asks_point(
    request: Request,
    db: Session,
    opening: FormOpening,
    target: PublicHandIn | None,
) -> bool:
    if target is None or target.asks_point is None:
        return False
    if not target.asks_point(db, opening.tenant_id):
        return False
    allow_own_location(request)
    return True


def _own_hosts(db: Session, tenant_id: UUID) -> set[str]:
    """The application's host and the ones the company added."""
    app = app_address(db, tenant_id)
    said = str(resolve(db, OWN_HOSTS, tenant_id=tenant_id) or "")
    hosts = {one.strip().lower() for one in said.split(",")}
    hosts.add(urlsplit(app).hostname or "")
    return hosts - {""}


_HERE_KEYS = ("here.latitude", "here.longitude")


async def _form(request: Request) -> FormData:
    return await request.form()


router = APIRouter(
    prefix="/public-form",
    include_in_schema=False,
    dependencies=[Depends(require_csrf)],
)


@router.get("/{opening_id}", response_model=None)
def shown(
    request: Request,
    opening_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    opening = _opening(db, tenant.id, opening_id)
    if opening is None:
        return _page(request, 404, state="told", title=_GONE)
    link = carried(
        request.query_params,
        request.headers.get("referer", ""),
        hosts=_own_hosts(db, tenant.id),
    )
    return _asking(request, db, opening, key=uuid4().hex, link=link)


@router.post("/{opening_id}", response_model=None)
def sent(
    request: Request,
    opening_id: UUID,
    form: FormData = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    if refused := _limited(request, db, tenant.id, opening_id):
        return refused
    opening = _opening(db, tenant.id, opening_id)
    if opening is None:
        return _page(request, 404, state="told", title=_GONE)
    key = str(form.get("submission_key", ""))[:64]
    now = datetime.now(UTC)
    sections = sections_of(db, tenant.id, opening.form_version_id)
    answers = tuple(
        AnswerInput(q.key, answer_of(q, form)) for s in sections for q in s.questions
    )
    # the form's own required questions are checked with its answers; the
    # taking module's are checked here
    asked_of = hand_ins().get(opening.hand_in)
    boxes = _yes_boxes(db, opening, asked_of, sections)
    if boxes is None:
        one = bool(opening.consent_text) and bool(form.get("_agree"))
        ticked: tuple[str, ...] = (ONE_TICK,) if one else ()
    else:
        ticked = tuple(code for code, _ in boxes if form.get(f"_agree_{code}"))
    why = ""
    if asked_of is not None and asked_of.refuses is not None:
        why = asked_of.refuses(
            {q.key: str(form.get(q.key, "")) for s in sections for q in s.questions}
        )
    if why or any(
        q.required and not str(form.get(q.key, "")).strip()
        for s in _more_sections(db, opening, asked_of)
        for q in s.questions
    ):
        return _asking(
            request,
            db,
            opening,
            key=key,
            given=form,
            refused=True,
            why=why,
            link=carried(form, "", hosts=_own_hosts(db, tenant.id), short_names=False),
        )
    try:
        with db.begin_nested():
            receipt = submit_form(
                db,
                tenant_id=tenant.id,
                request=SubmissionRequest(
                    submission_key=f"public:{opening.id}:{key}",
                    form_version_id=opening.form_version_id,
                    answers=answers,
                    submitted_at=now,
                    submitted_by_ref="public",
                    agreed_channels=ticked,
                    subject_ref=f"public:{opening.id}",
                ),
            )
    except (FormError, ContractError):
        return _asking(
            request,
            db,
            opening,
            key=key,
            given=form,
            refused=True,
            link=carried(form, "", hosts=_own_hosts(db, tenant.id), short_names=False),
        )
    target = hand_ins().get(opening.hand_in)
    said = agreed_to(receipt.submission)
    agreed = bool(said)
    if not receipt.replayed:
        write_audit_event(
            db,
            tenant_id=tenant.id,
            actor_type="system",
            actor_id=f"forms.public.{opening.form_id}",
            action="forms.public.received",
            entity_type="form_submission",
            entity_id=str(receipt.submission.id),
        )
        asked = {
            q.key: str(form.get(q.key, "")).strip()[:500]
            for s in _more_sections(db, opening, target)
            for q in s.questions
        }
        if _asks_point(request, db, opening, target):
            asked.update((k, str(form.get(k, ""))[:32]) for k in _HERE_KEYS)
        # checked again: the hidden fields are the visitor's to change
        asked.update(
            carried(form, "", hosts=_own_hosts(db, tenant.id), short_names=False)
        )
        may_message = None
        if (
            target is not None
            and target.messages_a_day is not None
            and (agreed or target.messages_unticked)
        ):
            limit = target.messages_a_day(db, tenant.id)
            may_message = _one_more_today(request, "form-message", limit)
        if opening.hand_in:
            follow_up(
                db,
                tenant.id,
                f"forms.hand_in.{opening.hand_in}",
                partial(
                    _hand_in,
                    db,
                    opening,
                    target,
                    receipt,
                    answers,
                    agreed,
                    now,
                    asked,
                    may_message,
                    None if said in ((), (ONE_TICK,)) else said,
                ),
                record_id=receipt.submission.id,
            )
    told = None
    if target is not None and target.answered is not None:
        if target.answers_a_day is None:
            told = target.answered(db, tenant.id, receipt.submission.id)
        else:
            told = target.answered(
                db,
                tenant.id,
                receipt.submission.id,
                may_tell=_may_tell(request, db, tenant.id, target),
            )
    return _told(request, opening, receipt.submission.id, told)


def _may_tell(
    request: Request, db: Session, tenant_id: UUID, target: PublicHandIn
) -> bool:
    """One more real answer for this visitor today."""
    assert target.answers_a_day is not None
    limit = target.answers_a_day(db, tenant_id)
    return _one_more_today(request, "form-answer", limit)


def _one_more_today(request: Request, counted: str, limit: int) -> bool:
    """No limit set, or no way to count, is no."""
    if limit < 1:
        return False
    try:
        return not public_page_over_limit(
            request, counted, (("address:{address}", limit, 24 * _HOUR),)
        )
    except AccountAttemptUnavailable:
        return False


def _told(
    request: Request, opening: FormOpening, submission_id: UUID, told: Told | None
) -> Response:
    if told is None:
        return _page(request, state="told", title="Thank you.")
    return _page(
        request,
        state="told",
        title="Thank you.",
        message=told.message,
        button=told.button,
        opening_id=opening.id,
        submission_id=submission_id,
    )


@router.post("/{opening_id}/more", response_model=None)
def more(
    request: Request,
    opening_id: UUID,
    form: FormData = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    """The button under the answer. The submission's number is known only to
    who sent it."""
    if refused := _limited(request, db, tenant.id, opening_id):
        return refused
    opening = _opening(db, tenant.id, opening_id)
    target = None if opening is None else hand_ins().get(opening.hand_in)
    if opening is None or target is None or target.more is None:
        return _page(request, 404, state="told", title=_GONE)
    try:
        submission_id = UUID(str(form.get("submission", "")))
    except ValueError:
        return _page(request, 404, state="told", title=_GONE)
    told = target.more(db, tenant.id, submission_id)
    return _told(request, opening, submission_id, told)


def _hand_in(
    db: Session,
    opening: FormOpening,
    target: Any,
    receipt: Any,
    answers: tuple[AnswerInput, ...],
    agreed: bool,
    now: datetime,
    asked: dict[str, str],
    may_message: bool | None = None,
    yes_for: tuple[str, ...] | None = None,
) -> None:
    if target is None:
        raise LookupError("the module that takes this form is not installed")
    target.take(
        db,
        tenant_id=opening.tenant_id,
        actor=actor_of(opening.form_id),
        submission_id=receipt.submission.id,
        form_name=opening.form_name,
        answers={
            **{
                a.field_key: ", ".join(a.value)
                if isinstance(a.value, tuple)
                else ""
                if a.value is None
                else str(a.value)
                for a in answers
            },
            **asked,
        },
        consent=opening.consent_text if agreed else "",
        received_at=now,
        **({} if may_message is None else {"may_message": may_message}),
        **({} if yes_for is None else {"yes_for": yes_for}),
    )


__all__ = ["router", "sections_of"]
