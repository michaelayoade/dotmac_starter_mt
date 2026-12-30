"""Composed beside the staff directory, the templates and the documents: a letter
to a staff member from a published template, kept as issued on their record.

The wording is the company's: a template of the context ``people.letter``. The
same question asked twice (one submission) gives one letter. The application
installs the file store with ``install_staff_letters``; who may open a letter is
who may write letters."""

from __future__ import annotations

import html
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from dotmac_document_rendering import (
    ACCESS_POINT,
    WRITE_LETTERS,
    IssuedAccess,
    IssuedFiles,
    IssueError,
    IssueRequest,
    Keeping,
    MadePdf,
    documents_issued_for,
    issue_document,
    make_pdf,
    reprint_document,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.modules import ModuleManifest
from dotmac_template_studio import (
    RenderContext,
    get_by_slug,
    get_published,
    list_templates,
    register_contexts,
    render_published_parts,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_people import work
from dotmac_people.keeping import (
    KEEP_CASE_LETTERS_MONTHS,
    KEEP_STAFF_LETTERS_MONTHS,
    case_about,
    case_needed,
    staff_about,
    staff_needed,
)
from dotmac_people.leaving import LETTERS, Letters
from dotmac_people.models import Department, Designation, Employee
from dotmac_people.own_work import AUDIT_OWN_LETTER, note_own, second_person
from dotmac_people.planning import unopened_hidden_from
from dotmac_people.records import DisciplineCase

RECORD: Final = "people.employee"
CONTEXT: Final = "people.letter"
_CHANNEL: Final = "email"
_CASE_READ: Final = "people.discipline_case.read"
_SEES_UNOPENED: Final = "people.discipline_case.read_unopened_own"
_VARIABLES: Final = (
    "name",
    "staff_number",
    "job_title",
    "department",
    "joined",
    "last_day",
    "today",
)
#: A letter about a discipline case: kept on the case, never among staff letters.
CASE_RECORD: Final = "people.discipline_case"
CASE_CONTEXT: Final = "people.case_letter"
_CASE_VARIABLES: Final = (*_VARIABLES, "matter", "details", "decision")
register_contexts(
    RenderContext(
        CONTEXT,
        variables=_VARIABLES,
        description="A staff letter",
        sample={name: name.replace("_", " ") for name in _VARIABLES},
    ),
    RenderContext(
        CASE_CONTEXT,
        variables=_CASE_VARIABLES,
        description="A letter about a discipline case",
        sample={name: name.replace("_", " ") for name in _CASE_VARIABLES},
    ),
)

_installed: list[tuple[IssuedFiles, Callable[[str], MadePdf]]] = []


def install_staff_letters(
    files: IssuedFiles, *, make: Callable[[str], MadePdf] = make_pdf
) -> None:
    _installed[:] = [(files, make)]


def offered(ctx: ListContext, context: str = CONTEXT) -> list[tuple[str, str]]:
    """The letter templates that are active and published."""
    return [
        (row.slug, row.name)
        for row in list_templates(ctx.db, ctx.tenant_id, channel=_CHANNEL)
        if row.context == context
        and row.is_active
        and get_published(ctx.db, ctx.tenant_id, row.id) is not None
    ]


def _blocked(why: str) -> ConflictError:
    return ConflictError(why, code="blocked")


def _values(ctx: ListContext, employee: Employee) -> dict[str, str]:
    def name_of(model: Any, key: UUID | None) -> str:
        row = None if key is None else ctx.db.get(model, key)
        return "" if row is None else row.name

    person = ctx.db.get(Party, employee.party_id)
    return {
        "name": "" if person is None else person.display_name,
        "staff_number": employee.employee_code,
        "job_title": name_of(Designation, employee.designation_id),
        "department": name_of(Department, employee.department_id),
        "joined": str(employee.date_of_joining),
        "last_day": str(employee.date_of_leaving or ""),
        "today": str(work.day_of(ctx.db, ctx.tenant_id)),
    }


def case_offered(ctx: ListContext) -> list[tuple[str, str]]:
    return offered(ctx, CASE_CONTEXT)


def make_letter(ctx: ListContext, employee_id: UUID, slug: str) -> None:
    employee = ctx.db.get(Employee, employee_id)
    if employee is None or employee.tenant_id != ctx.tenant_id:
        raise _blocked("The person is not on the staff.")
    _issue(ctx, slug, CONTEXT, RECORD, employee.id, _values(ctx, employee))


def make_case_letter(ctx: ListContext, case_id: UUID, slug: str, why: str = "") -> None:
    case = ctx.db.get(DisciplineCase, case_id)
    if case is None or case.tenant_id != ctx.tenant_id:
        raise _blocked("The case is not there.")
    if case.status == "draft":
        raise _blocked("Open the case to the person first.")
    employee = ctx.db.get(Employee, case.employee_id)
    mine = work.staff_of(ctx.db, ctx.tenant_id, UUID(ctx.actor_id))
    if employee is None:
        raise _blocked("The person is not on the staff.")
    if mine is not None and mine.id == employee.id:
        if second_person(ctx.db, ctx.tenant_id):
            raise _blocked("Somebody else writes this letter.")
        if not why.strip():
            raise _blocked("Say why you write your own letter.")
        note_own(
            ctx.db,
            ctx.tenant_id,
            UUID(ctx.actor_id),
            "discipline_case",
            case.id,
            action=AUDIT_OWN_LETTER,
            why=why.strip()[:400],
        )
    _issue(
        ctx,
        slug,
        CASE_CONTEXT,
        CASE_RECORD,
        case.id,
        {
            **_values(ctx, employee),
            "matter": case.title,
            "details": case.details,
            # a withdrawn decision is never written out as standing
            "decision": f"Withdrawn: {case.withdrawn_why}"
            if case.status == "withdrawn"
            else case.outcome or "",
        },
    )


def _issue(
    ctx: ListContext,
    slug: str,
    context: str,
    record_type: str,
    record_id: UUID,
    values: dict[str, str],
) -> None:
    if not _installed or not ctx.key:
        raise _blocked("Documents cannot be kept here.")
    files, make = _installed[0]
    if slug not in {code for code, _ in offered(ctx, context)}:
        raise _blocked("Choose a letter.")
    made = render_published_parts(
        ctx.db, ctx.tenant_id, slug, _CHANNEL, values, strict=True
    )
    page = made.html or "".join(
        f"<p>{html.escape(part)}</p>" for part in made.text.split("\n\n")
    )
    template = get_by_slug(ctx.db, ctx.tenant_id, slug, _CHANNEL)
    revision = get_published(ctx.db, ctx.tenant_id, template.id)
    assert revision is not None  # offered() just saw it
    try:
        issue_document(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            request=IssueRequest(
                request_key=f"{context}:{record_id}:{slug}:{ctx.key}",
                record_type=record_type,
                record_id=record_id,
                template_code=slug,
                template_version=str(revision.version),
                layout_ref=made.ref,
                issued_by=UUID(ctx.actor_id),
                issued_at=ctx.now,
                filename=f"{slug}.pdf",
            ),
            render=lambda _number: make(page),
            files=files,
        )
    except (IssueError, ValueError, NotFoundError) as error:
        raise _blocked("The letter could not be made.") from error


def content(db: Session, tenant_id: UUID, document_id: UUID) -> bytes | None:
    """A letter as it was issued."""
    if not _installed:
        return None
    try:
        return reprint_document(
            db,
            scope=TenantScope(tenant_id),
            document_id=document_id,
            files=_installed[0][0],
        )
    except (IssueError, NotFoundError):
        return None


def issued(
    db: Session, tenant_id: UUID, employee_id: UUID
) -> Sequence[tuple[UUID, str, datetime]]:
    return _issued(db, tenant_id, RECORD, employee_id)


def case_issued(
    db: Session, tenant_id: UUID, case_id: UUID
) -> Sequence[tuple[UUID, str, datetime]]:
    return _issued(db, tenant_id, CASE_RECORD, case_id)


def _issued(
    db: Session, tenant_id: UUID, record_type: str, record_id: UUID
) -> Sequence[tuple[UUID, str, datetime]]:
    return documents_issued_for(
        db,
        scope=TenantScope(tenant_id),
        record_type=record_type,
        record_id=record_id,
    )


def _keep_papers(files: Any) -> None:
    if not _installed:  # an application's own stays
        install_staff_letters(files)


def _case_letters_seen(db: Session, tenant_id: UUID, person_id: UUID) -> Any:
    """The cases whose letters they may see: the case's own rule."""
    cases = select(DisciplineCase.id).where(DisciplineCase.tenant_id == tenant_id)
    tenant, party = db.get(Tenant, tenant_id), db.get(Party, person_id)
    if tenant and party:
        if authorize_party(db, tenant=tenant, party=party, code=_SEES_UNOPENED):
            return cases
    return cases.where(unopened_hidden_from(person_id))


STAFF_LETTERS: Final = Keeping(KEEP_STAFF_LETTERS_MONTHS, staff_needed, staff_about)
CASE_LETTERS: Final = Keeping(KEEP_CASE_LETTERS_MONTHS, case_needed, case_about)

module = ModuleManifest(
    code="people_letters",
    version="0.1.0",
    dependencies=("people", "document_rendering", "template_studio"),
    contributions=(
        Contribution(
            "document_rendering.files_wanted", Partner("people", _keep_papers)
        ),
        Contribution(
            ACCESS_POINT,
            IssuedAccess(RECORD, "Staff letter", WRITE_LETTERS, keeping=STAFF_LETTERS),
        ),
        Contribution(
            ACCESS_POINT,
            IssuedAccess(
                CASE_RECORD,
                "Discipline letter",
                _CASE_READ,
                _case_letters_seen,
                keeping=CASE_LETTERS,
            ),
        ),
        Contribution(
            LETTERS,
            Letters(
                "studio",
                offered,
                make_letter,
                issued,
                case_offered,
                make_case_letter,
                case_issued,
            ),
        ),
    ),
)

__all__ = ["CONTEXT", "RECORD", "install_staff_letters", "make_letter", "module"]
