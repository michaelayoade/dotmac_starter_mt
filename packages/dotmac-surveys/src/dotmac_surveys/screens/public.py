"""The page of a survey's one-time link. It shows the survey and nothing else.

The code is the part of the link after ``#``, so it reaches no log; the page's
script puts it into a form. Opening changes nothing: only sending does. The
questions are drawn by Forms' own template."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import jinja2
from dotmac_forms import (
    FieldType,
    Question,
    Section,
    templates_dir,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.middleware.csrf import require_csrf
from dotmac_kernel.middleware.rate_limit import (
    AccountAttemptUnavailable,
    account_attempt_wait,
    account_wide_over_limit,
    public_page_over_limit,
)
from dotmac_kernel.models import Tenant
from dotmac_ui.components import template_dir
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from dotmac_surveys.contracts import (
    Answer,
    AnswerRating,
    InvalidAnswer,
    InvitationUnavailable,
    QuestionType,
    RatingUnavailable,
    ResponseSubmission,
)
from dotmac_surveys.contracts import Question as Asked
from dotmac_surveys.models import Survey
from dotmac_surveys.ratings import answer_rating, open_rating, token_digest
from dotmac_surveys.screens.open_link import OPEN_SOURCE
from dotmac_surveys.sending import stop_asking
from dotmac_surveys.service import (
    open_invitation,
    questions_of,
    submit_invited_response,
)

_HERE = Path(__file__).resolve().parent.parent
_HEADERS = {
    "Cache-Control": "no-store",
    # nothing is said to another site; "no-referrer" would also blank the
    # Origin the form check reads
    "Referrer-Policy": "same-origin",
    "X-Robots-Tag": "noindex, nofollow",
}
#: One answer for unknown, used and expired.
_STOPPED = "You will not be asked again."
_NOT_STOPPED = "This could not be kept."
_GONE = "This link does not work. Ask for a new one."
_SCRIPT = (
    "(function(){var f=document.getElementById('opening');"
    "var c=location.hash.slice(1);if(!f||!c){return;}"
    "history.replaceState(null,'',location.pathname);"
    "f.elements.code.value=c;f.submit();})();"
)


def _environment() -> jinja2.Environment:
    forms = templates_dir()
    return jinja2.Environment(
        loader=jinja2.ChoiceLoader(
            [
                jinja2.FileSystemLoader(_HERE / "templates"),
                jinja2.PrefixLoader({"forms": jinja2.FileSystemLoader(forms)}),
                jinja2.FileSystemLoader(template_dir()),
            ]
        ),
        autoescape=True,
    )


def _page(request: Request, status: int = 200, **values: Any) -> HTMLResponse:
    values.setdefault("title", "Survey")
    values.setdefault("base", "/survey")
    text = (
        _environment()
        .get_template("survey/page.html")
        .render(csrf_token=getattr(request.state, "csrf_token", ""), **values)
    )
    return HTMLResponse(text, status_code=status, headers=_HEADERS)


#: The page's own limits, always on, counted across processes: (tries, seconds)
#: per address, per address and code, and per code from anywhere. An app's
#: account limits come on top, so it can only be stricter.
_PER_ADDRESS = (60, 900)
_PER_ADDRESS_CODE = (10, 900)
_PER_CODE = (30, 3600)


def _over_own(request: Request, digest: str) -> bool:
    return public_page_over_limit(
        request,
        "survey",
        (
            ("address:{address}", *_PER_ADDRESS),
            (f"both:{{address}}:{digest}", *_PER_ADDRESS_CODE),
            (f"code:{digest}", *_PER_CODE),
        ),
    )


def _limited(request: Request, code: str) -> Response | None:
    digest = token_digest(code)
    try:
        over = _over_own(request, digest)
        over = (
            bool(
                account_attempt_wait(request, f"survey:{digest}")
                or account_wide_over_limit(request, f"survey:{digest}")
            )
            or over
        )
    except AccountAttemptUnavailable:
        return _page(request, 503, state="told", title="Try again later.")
    if over:
        return _page(request, 429, state="told", title="Try again later.")
    return None


def _choices(values: list[str]) -> tuple[tuple[str, str], ...]:
    return tuple((value, value) for value in values)


def _drawn(asked: Asked) -> Question:
    if asked.type is QuestionType.FREE_TEXT:
        return Question(asked.key, asked.label, FieldType.LONG_TEXT, asked.required)
    if asked.type is QuestionType.RATING:
        options = _choices([str(n) for n in range(1, 6)])
    elif asked.type is QuestionType.NPS:
        options = _choices([str(n) for n in range(0, 11)])
    else:
        options = _choices(list(asked.options))
    return Question(
        asked.key, asked.label, FieldType.SINGLE_CHOICE, asked.required, options
    )


def _asking(
    request: Request,
    db: Session,
    tenant_id: Any,
    code: str,
    given: FormData | None = None,
    problem: str = "",
) -> Response:
    try:
        survey, invitation = open_invitation(
            db, tenant_id=tenant_id, token=code, at=datetime.now(UTC)
        )
    except InvitationUnavailable:
        return _page(request, 404, state="told", title=_GONE)
    questions = tuple(_drawn(q) for q in questions_of(survey))
    return _page(
        request,
        422 if problem else 200,
        state="refused" if problem else "asking",
        title=survey.name,
        anonymous=survey.anonymous,
        open_link=invitation.source_owner == OPEN_SOURCE,
        code=code,
        problem=problem,
        sections=(Section("questions", survey.name, questions),),
        values={q.key: str((given or {}).get(q.key, "")) for q in questions},
    )


async def _form(request: Request) -> FormData:
    return await request.form()


router = APIRouter(
    prefix="/survey", include_in_schema=False, dependencies=[Depends(require_csrf)]
)


@router.get("", response_model=None)
def landing(request: Request) -> Response:
    return _page(request, state="open")


@router.get("/page.js", response_model=None)
def script() -> Response:
    return Response(_SCRIPT, media_type="text/javascript", headers=_HEADERS)


@router.post("/open", response_model=None)
def opened(
    request: Request,
    form: FormData = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    code = str(form.get("code", ""))[:100]
    return _limited(request, code) or _asking(request, db, tenant.id, code)


@router.post("/send", response_model=None)
def send(
    request: Request,
    form: FormData = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    code = str(form.get("code", ""))[:100]
    if refused := _limited(request, code):
        return refused
    try:
        survey, _ = open_invitation(
            db, tenant_id=tenant.id, token=code, at=datetime.now(UTC)
        )
        receipt = submit_invited_response(
            db,
            tenant_id=tenant.id,
            token=code,
            submission=ResponseSubmission(
                answers=tuple(
                    Answer(q.key, str(form.get(q.key, "")))
                    for q in questions_of(survey)
                    if str(form.get(q.key, "")).strip()
                ),
                submitted_at=datetime.now(UTC),
            ),
        )
    except InvitationUnavailable:
        return _page(request, 404, state="told", title=_GONE)
    except InvalidAnswer as exc:
        return _asking(request, db, tenant.id, code, given=form, problem=str(exc))
    return _page(request, state="told", title=receipt.thank_you_message or "Thank you.")


@router.post("/stop", response_model=None)
def stop(
    request: Request,
    form: FormData = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    code = str(form.get("code", ""))[:100]
    if refused := _limited(request, code):
        return refused
    try:
        _, invitation = open_invitation(
            db, tenant_id=tenant.id, token=code, at=datetime.now(UTC)
        )
    except InvitationUnavailable:
        return _page(request, 404, state="told", title=_GONE)
    kept = stop_asking(db, tenant.id, invitation.id, invitation.recipient_ref)
    return _page(request, state="told", title=_STOPPED if kept else _NOT_STOPPED)


# -- the page of a rating link -------------------------------------------------

rating_router = APIRouter(
    prefix="/rating", include_in_schema=False, dependencies=[Depends(require_csrf)]
)


def _rating_asked(
    request: Request,
    db: Session,
    tenant_id: Any,
    code: str,
    given: FormData | None = None,
    problem: str = "",
) -> Response:
    try:
        invitation, scale, comment = open_rating(
            db, scope=TenantScope(tenant_id), token=code, at=datetime.now(UTC)
        )
    except RatingUnavailable:
        return _page(request, 404, base="/rating", state="told", title=_GONE)
    survey = db.get(Survey, invitation.survey_id)
    title = survey.name if survey else "Rating"
    questions = [
        Question(
            "rating",
            "Rating",
            FieldType.SINGLE_CHOICE,
            True,
            _choices([str(n) for n in range(1, scale + 1)]),
        )
    ]
    if comment:
        questions.append(Question("comment", "Comment", FieldType.LONG_TEXT, False))
    return _page(
        request,
        422 if problem else 200,
        base="/rating",
        state="refused" if problem else "asking",
        title=title,
        anonymous=False,
        open_link=False,
        code=code,
        problem=problem,
        sections=(Section("rating", title, tuple(questions)),),
        values={q.key: str((given or {}).get(q.key, "")) for q in questions},
    )


@rating_router.get("", response_model=None)
def rating_landing(request: Request) -> Response:
    return _page(request, base="/rating", state="open", title="Rating")


@rating_router.get("/page.js", response_model=None)
def rating_script() -> Response:
    return script()


@rating_router.post("/open", response_model=None)
def rating_opened(
    request: Request,
    form: FormData = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    code = str(form.get("code", ""))[:100]
    return _limited(request, code) or _rating_asked(request, db, tenant.id, code)


@rating_router.post("/send", response_model=None)
def rating_sent(
    request: Request,
    form: FormData = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    code = str(form.get("code", ""))[:100]
    if refused := _limited(request, code):
        return refused
    given = str(form.get("rating", ""))
    if not given.isdigit():
        return _rating_asked(request, db, tenant.id, code, form, "Choose a rating.")
    try:
        answer_rating(
            db,
            scope=TenantScope(tenant.id),
            command=AnswerRating(
                token=code,
                rating=int(given),
                comment=str(form.get("comment", "")).strip() or None,
                at=datetime.now(UTC),
            ),
        )
    except RatingUnavailable:
        return _page(request, 404, base="/rating", state="told", title=_GONE)
    except InvalidAnswer as exc:
        return _rating_asked(request, db, tenant.id, code, form, str(exc))
    return _page(request, base="/rating", state="told", title="Thank you.")


@rating_router.post("/stop", response_model=None)
def rating_stopped(
    request: Request,
    form: FormData = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
) -> Response:
    code = str(form.get("code", ""))[:100]
    if refused := _limited(request, code):
        return refused
    try:
        invitation, _, _ = open_rating(
            db, scope=TenantScope(tenant.id), token=code, at=datetime.now(UTC)
        )
    except RatingUnavailable:
        return _page(request, 404, base="/rating", state="told", title=_GONE)
    kept = stop_asking(db, tenant.id, invitation.id, invitation.recipient_ref)
    return _page(
        request,
        base="/rating",
        state="told",
        title=_STOPPED if kept else _NOT_STOPPED,
    )


__all__ = ["rating_router", "router"]
