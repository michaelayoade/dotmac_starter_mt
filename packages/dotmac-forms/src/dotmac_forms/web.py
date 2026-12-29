"""Filling in a declared questionnaire. The page is drawn from the declaration;
saving publishes it if need be and submits through the Forms service."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Final
from uuid import UUID, uuid4

from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.doctype_resource import (
    answer_form,
    asked_about,
    record_about,
    staff_context,
)
from dotmac_kernel.errors import NotFoundError
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.list_action import ActionNotFound
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.record_forms import (
    FormQuestion,
    RecordFormsRoad,
    install_record_forms,
)
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_permission
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    StaticPackage,
    TemplatePackage,
    WebPage,
    WebSurfaceContribution,
    surface_path,
)
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from dotmac_forms.contracts import (
    AnswerInput,
    AnswerValue,
    ContractError,
    FieldType,
    SubmissionRequest,
)
from dotmac_forms.definitions import (
    Question,
    Questionnaire,
    declared_questionnaires,
    ensure_questionnaire,
)
from dotmac_forms.models import Form, FormSubmission, FormVersion
from dotmac_forms.service import FormError, submit_form

FILL: Final = "forms.questionnaires.fill"
_TITLE = LocalizedText("forms.page.fill", "Questionnaire")
WORDS: Final = (_TITLE,)
_YES_NO = (FieldType.CHECKBOX, FieldType.YES_NO, FieldType.CONSENT)
#: Kinds this page does not draw; a questionnaire with one is not offered.
_NOT_DRAWN = (FieldType.FILE, FieldType.IMAGE, FieldType.PDF)


def _drawn(item: Questionnaire) -> bool:
    return not any(q.type in _NOT_DRAWN for s in item.sections for q in s.questions)


def _found(code: str) -> Questionnaire:
    for item in declared_questionnaires():
        if item.code == code and _drawn(item):
            return item
    raise NotFoundError("no such questionnaire")


def answer_of(question: Question, form: FormData) -> AnswerValue:
    if question.type is FieldType.MULTI_CHOICE:
        picked = tuple(str(v) for v in form.getlist(question.key))
        return picked or None
    value = str(form.get(question.key, "")).strip()
    if question.type in _YES_NO:
        return value == "true"
    return value or None


def _draw(
    request: Request,
    item: Questionnaire,
    *,
    key: str,
    given: FormData | None = None,
    state: str = "",
    about: str = "",
    said: str = "",
) -> Response:
    values = {
        q.key: ""
        if given is None
        else list(given.getlist(q.key))
        if q.type is FieldType.MULTI_CHOICE
        else str(given.get(q.key, ""))
        for s in item.sections
        for q in s.questions
    }
    return render(
        request,
        "forms/admin/forms/fill.html",
        {
            "questionnaire": item,
            "values": values,
            "key": key,
            "state": state,
            "about": about,
            "said": said,
        },
    )


_DRAWN_AS = {
    FieldType.LONG_TEXT: "long",
    FieldType.NUMBER: "number",
    FieldType.RATING: "number",
    FieldType.DATE: "date",
    FieldType.SINGLE_CHOICE: "choice",
    FieldType.DROPDOWN: "choice",
    FieldType.MULTI_CHOICE: "multi",
    **dict.fromkeys(_YES_NO, "yesno"),
}


def _questions_of(code: str) -> tuple[str, tuple[FormQuestion, ...]] | None:
    try:
        item = _found(code)
    except NotFoundError:
        return None
    return item.name, tuple(
        FormQuestion(
            q.key, q.label, _DRAWN_AS.get(q.type, "text"), q.required, q.options
        )
        for s in item.sections
        for q in s.questions
    )


def _answered(ctx: ListContext, code: str, subject: str) -> bool:
    found = ctx.db.scalar(
        select(FormSubmission.id)
        .join(FormVersion, FormVersion.id == FormSubmission.form_version_id)
        .join(Form, Form.id == FormVersion.form_id)
        .where(
            FormSubmission.tenant_id == ctx.tenant_id,
            FormSubmission.subject_ref == subject,
            Form.owner_ref == f"definition:{code}",
        )
        .limit(1)
    )
    return found is not None


def _submit(
    ctx: ListContext,
    code: str,
    subject: str,
    answers: Mapping[str, Sequence[str]],
    key: str,
    person_id: UUID,
) -> None:
    item = _found(code)
    form = FormData([(name, v) for name, values in answers.items() for v in values])
    try:
        with ctx.db.begin_nested():
            version = ensure_questionnaire(
                ctx.db, tenant_id=ctx.tenant_id, code=code, now=ctx.now
            )
            submit_form(
                ctx.db,
                tenant_id=ctx.tenant_id,
                request=SubmissionRequest(
                    submission_key=key,
                    form_version_id=version,
                    answers=tuple(
                        AnswerInput(q.key, answer_of(q, form))
                        for s in item.sections
                        for q in s.questions
                    ),
                    submitted_at=ctx.now,
                    submitted_by_ref=str(person_id),
                    subject_ref=subject,
                ),
            )
    except (FormError, ContractError):
        raise ConflictError("Check the answers.", code="form_refused") from None


def _sent(ctx: ListContext, key: str) -> bool:
    found = ctx.db.scalar(
        select(FormSubmission.id)
        .where(
            FormSubmission.tenant_id == ctx.tenant_id,
            FormSubmission.submission_key == key,
        )
        .limit(1)
    )
    return found is not None


def _listed() -> tuple[tuple[str, str], ...]:
    return tuple((i.code, i.name) for i in declared_questionnaires() if _drawn(i))


install_record_forms(RecordFormsRoad(_questions_of, _answered, _submit, _sent, _listed))

router = APIRouter(prefix="/questionnaires", tags=["web"])


def _no_record() -> NotFoundError:
    return NotFoundError("There is no such record to answer about.")


@router.get("/{code}", name="fill", response_model=None)
def fill(
    request: Request,
    code: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(FILL)),
) -> Response:
    state = "saved" if request.query_params.get("saved") else ""
    about = request.query_params.get("about", "")[:255]
    item = _found(code)
    said = ""
    if about:
        found = record_about(about)
        if found is None:
            raise _no_record()
        try:
            asked_about(staff_context(db, tenant, party, found[0]), code, about)
        except ActionNotFound:
            raise _no_record() from None
        except ConflictError as refusal:
            state, said = "closed", str(refusal)
    return _draw(request, item, key=uuid4().hex, state=state, about=about, said=said)


async def _form(request: Request) -> FormData:
    return await request.form()


@router.post("/{code}", name="submit", response_model=None)
def submit(
    request: Request,
    code: str,
    form: FormData = Depends(_form),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(FILL)),
) -> Response:
    item = _found(code)
    key = str(form.get("submission_key", ""))
    now = datetime.now(UTC)
    #: The record the answers are about, as the link said it. It is never
    #: written as typed: the record's owner says whether, and about what.
    about = str(form.get("_about", ""))[:255]
    if about:
        found = record_about(about)
        if found is None:
            raise _no_record()
        ctx = staff_context(db, tenant, party, found[0])
        given = {
            name: [str(v) for v in form.getlist(name)]
            for name in form
            if name not in ("csrf_token", "submission_key", "_about")
        }
        try:
            with db.begin_nested():
                answer_form(ctx, *found, given, key, code=code)
        except ActionNotFound:
            raise _no_record() from None
        except ConflictError as refusal:
            refused = refusal.code == "form_refused"
            return _draw(
                request,
                item,
                key=key,
                given=form,
                state="refused" if refused else "closed",
                about=about,
                said=str(refusal),
            )
    else:
        try:
            with db.begin_nested():
                version = ensure_questionnaire(
                    db, tenant_id=tenant.id, code=code, now=now
                )
                submit_form(
                    db,
                    tenant_id=tenant.id,
                    request=SubmissionRequest(
                        submission_key=key,
                        form_version_id=version,
                        answers=tuple(
                            AnswerInput(q.key, answer_of(q, form))
                            for s in item.sections
                            for q in s.questions
                        ),
                        submitted_at=now,
                        submitted_by_ref=str(party.id),
                        subject_ref=None,
                    ),
                )
        except (FormError, ContractError):
            return _draw(request, item, key=key, given=form, state="refused")
    back = surface_path(request, "fill", code=code)
    return RedirectResponse(f"{back}?saved=1", status_code=303)


# "staff" is the surface of the records; this one is the filling-in page
SURFACE: Final = WebSurfaceContribution(
    code="fill",
    facet="staff_admin",
    routers=(router,),
    pages=(WebPage("fill", _TITLE),),
    templates=TemplatePackage(
        namespace="forms", root=Path(__file__).resolve().parent / "templates"
    ),
    static_assets=StaticPackage(
        namespace="forms", root=Path(__file__).resolve().parent / "static"
    ),
    supported_ui_contract_versions=frozenset({1}),
)

__all__ = ["FILL", "SURFACE", "WORDS", "answer_of"]
