"""The issued documents a person may see, their download, and writing a letter.

Who may see the record may open its document: the module that owns a kind of
record declares that in an ``IssuedAccess``. A kind nobody declared is shown to
nobody. Files and sending belong to sibling modules, so the app installs them
once with ``install_issued_documents``.
"""

from __future__ import annotations

import html
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any, Final
from urllib.parse import quote
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.deps import authorize_party, get_db, require_tenant
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    ActionSpec,
    ListContext,
    ListSpec,
    list_slot,
)
from dotmac_kernel.models import Party, PartyType, Tenant
from dotmac_kernel.permissions import UndeclaredPermissionError
from dotmac_kernel.web_deps import require_web_party
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec
from fastapi import APIRouter, Depends
from fastapi.responses import Response
from sqlalchemy import and_, exists, false, func, or_, select
from sqlalchemy.orm import Session, aliased

from dotmac_document_rendering.keeping import Keeping, disposal, nothing_needs
from dotmac_document_rendering.models import IssuedDocument
from dotmac_document_rendering.pdf import MadePdf, make_pdf
from dotmac_document_rendering.register import (
    IssuedFiles,
    IssueError,
    IssueRequest,
    get_issued_document,
    issue_document,
    reprint_document,
)
from dotmac_document_rendering.settings import KEEP_LETTERS_MONTHS

ACCESS_POINT: Final = "document_rendering.records"
ISSUED: Final = "document_rendering.issued"
READ: Final = "document_rendering.issued.read"
WRITE_LETTERS: Final = "document_rendering.letters.write"
LETTER_RECORD: Final = "documents.letter"
DOWNLOADED: Final = "document_rendering.issued.downloaded"
_OFFERED: Final = 500


@dataclass(frozen=True, slots=True)
class IssuedAccess:
    """Who may see the records of one kind, and so their documents."""

    #: The record type, "module.record".
    code: str
    label: str
    #: The right that opens such a record.
    right: str
    #: ``(db, tenant_id, person_id) -> select of record ids`` when not everybody
    #: with the right sees every record.
    visible: Callable[[Session, UUID, UUID], Any] | None = None
    #: None: this kind of paper is never released (`keeping`).
    keeping: Keeping | None = None


LETTER_ACCESS: Final = IssuedAccess(
    LETTER_RECORD,
    "Letter",
    WRITE_LETTERS,
    keeping=Keeping(KEEP_LETTERS_MONTHS, nothing_needs),
)


@dataclass(frozen=True, slots=True)
class _Installed:
    files: IssuedFiles
    #: The path the staff pages are served under, for the download link.
    base: str
    #: ``send_letter`` of the documents module, or None: letters are only issued.
    send: Callable[..., Any] | None
    make: Callable[[str], MadePdf]


_installed: _Installed | None = None


def install_issued_documents(
    files: IssuedFiles,
    *,
    base: str,
    send: Callable[..., Any] | None = None,
    make: Callable[[str], MadePdf] = make_pdf,
) -> None:
    global _installed
    _installed = _Installed(files, base.rstrip("/"), send, make)


def _declared() -> dict[str, IssuedAccess]:
    found: dict[str, list[IssuedAccess]] = {}
    for entry in active_contributions(ACCESS_POINT):
        if isinstance(entry, IssuedAccess):
            found.setdefault(entry.code, []).append(entry)
    # Two answers for one kind would be a guess: neither counts.
    return {code: items[0] for code, items in found.items() if len(items) == 1}


def _may_see(
    db: Session, tenant_id: UUID, person_id: UUID, holds: Callable[[str], bool]
) -> Any:
    """The condition on the register's rows that this person may see."""
    allowed = []
    for code, access in _declared().items():
        if not holds(access.right):
            continue
        condition = IssuedDocument.record_type == code
        if access.visible is not None:
            condition = and_(
                condition,
                IssuedDocument.record_id.in_(access.visible(db, tenant_id, person_id)),
            )
        allowed.append(condition)
    return and_(
        IssuedDocument.tenant_id == tenant_id,
        or_(*allowed) if allowed else false(),
    )


def _released(db: Session, tenant_id: UUID, ids: list[UUID]) -> dict[UUID, str]:
    """For released papers: what was removed, when, by whom and by which rule."""
    removal = disposal()
    if removal is None or not ids:
        return {}
    gone = removal.released(db, tenant_id, ids)
    if not gone:
        return {}
    names = dict(
        db.execute(
            select(Party.id, Party.display_name).where(
                Party.tenant_id == tenant_id,
                Party.id.in_([said.by for said in gone.values()]),
            )
        ).all()
    )
    day = partial(company_day, db, tenant_id)
    return {
        key: f"{'File removed' if said.gone else 'Removal asked'} "
        f"{day(said.at):%Y-%m-%d} by {names.get(said.by, said.by)}"
        f" (keeping time {said.months} months)"
        for key, said in gone.items()
    }


class IssuedReader:
    @property
    def permissions(self) -> frozenset[str]:
        return frozenset(access.right for access in _declared().values())

    def _statement(self, ctx: ListContext, query: Any) -> Any:
        newer = aliased(IssuedDocument)
        statement = select(
            IssuedDocument,
            exists().where(
                newer.tenant_id == IssuedDocument.tenant_id,
                newer.replaces == IssuedDocument.id,
            ),
        ).where(_may_see(ctx.db, ctx.tenant_id, UUID(ctx.actor_id), ctx.can))
        needle = (query.search or "").strip()
        if needle:
            statement = statement.where(
                IssuedDocument.number.icontains(needle, autoescape=True)
            )
        return statement

    def _window(
        self, ctx: ListContext, query: Any, offset: int, limit: int
    ) -> list[dict[str, Any]]:
        column = IssuedDocument.issued_at
        order = column.asc() if query.sort_dir == "asc" else column.desc()
        found = ctx.db.execute(
            self._statement(ctx, query)
            .order_by(order, IssuedDocument.id)
            .offset(offset)
            .limit(limit)
        ).all()
        return self._shown(ctx, found)

    def _shown(self, ctx: ListContext, found: Sequence[Any]) -> list[dict[str, Any]]:
        declared = _declared()
        gone = _released(ctx.db, ctx.tenant_id, [row.id for row, _ in found])
        base = _installed.base if _installed else ""
        rows = []
        for row, corrected in found:
            access = declared.get(row.record_type)
            number = row.number or str(row.id)[:8]
            rows.append(
                {
                    "id": str(row.id),
                    "number": {
                        "label": number,
                        "href": f"{base}/issued/{row.id}/file"
                        if _installed and row.id not in gone
                        else "",
                    },
                    "kind": access.label if access else row.record_type,
                    "issued_at": row.issued_at,
                    "pages": row.pages,
                    "state": {"label": gone[row.id], "tone": "neutral"}
                    if row.id in gone
                    else {"label": "Corrected", "tone": "warning"}
                    if corrected
                    else {"label": "Issued", "tone": "positive"},
                }
            )
        return rows

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        return self._window(ctx, query, query.offset, query.per_page)

    def count(self, ctx: ListContext, query: Any) -> int:
        held = self._statement(ctx, query).subquery()
        return ctx.db.scalar(select(func.count()).select_from(held)) or 0

    def rows(
        self, ctx: ListContext, query: Any, *, limit: int
    ) -> Sequence[dict[str, Any]]:
        return self._window(ctx, query, 0, limit)

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[str]:
        return [row["id"] for row in self.rows(ctx, query, limit=limit)]

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        wanted = [found for found in map(_uuid, ids) if found is not None]
        found = ctx.db.execute(
            self._statement(ctx, _Everything()).where(IssuedDocument.id.in_(wanted))
        ).all()
        return {row["id"]: row for row in self._shown(ctx, found)}


class _Everything:
    search = ""


def _uuid(raw: object) -> UUID | None:
    try:
        return UUID(str(raw))
    except ValueError:
        return None


# ── Writing a letter ────────────────────────────────────────────────────────

_NO_STORE = T("document_rendering.refused.no_store", "Documents cannot be kept here")
_NOT_MADE = T("document_rendering.refused.not_made", "The document could not be made")
_NO_PERSON = T("document_rendering.refused.no_person", "Choose a person")


def letter_html(title: str, text: str) -> str:
    """A plain letter. Everything typed is shown as typed."""
    paragraphs = "".join(
        f"<p>{html.escape(part).replace(chr(10), '<br>')}</p>"
        for part in text.replace("\r\n", "\n").split("\n\n")
        if part.strip()
    )
    return (
        "<!doctype html><meta charset='utf-8'>"
        f"<h1>{html.escape(title)}</h1>{paragraphs}"
    )


def _people(ctx: ListContext) -> list[tuple[str, str]]:
    found = ctx.db.execute(
        select(Party.id, Party.display_name)
        .where(
            Party.tenant_id == ctx.tenant_id,
            Party.is_active.is_(True),
            Party.party_type == PartyType.person,
        )
        .order_by(Party.display_name)
        .limit(_OFFERED)
    ).all()
    return [(str(key), name) for key, name in found]


def _write_letter(
    ctx: ListContext, record_id: str, values: Any, expected: Any = None
) -> str:
    # Without the one-time key of the submission, twice would be two letters.
    if _installed is None or not ctx.key:
        raise ActionRefused(_NO_STORE)
    person = _uuid(values.get("person"))
    if person is None or str(person) not in {key for key, _ in _people(ctx)}:
        raise ActionRefused(_NO_PERSON)
    title = (values.get("title") or "").strip()
    page = letter_html(title, values.get("text") or "")
    tenant = ctx.tenant_id
    key = ctx.key
    try:
        issued = issue_document(
            ctx.db,
            scope=TenantScope(tenant),
            request=IssueRequest(
                request_key=f"letter:{key}",
                record_type=LETTER_RECORD,
                record_id=uuid.uuid5(tenant, f"letter:{key}"),
                template_code=LETTER_RECORD,
                template_version="1",
                issued_by=UUID(ctx.actor_id),
                issued_at=ctx.now,
                filename="letter.pdf",
            ),
            render=lambda _number: _installed.make(page),
            files=_installed.files,
        )
    except (IssueError, ValueError) as error:
        raise ActionRefused(_NOT_MADE) from error
    if _installed.send is not None:
        _installed.send(
            ctx.db,
            tenant,
            document=issued,
            filename="letter.pdf",
            recipients=[person],
        )
    return str(issued.id)


def column(key: str, label: str, kind: str = "text", **how: Any) -> ColumnSpec:
    name = T(f"document_rendering.col.{key}", label)
    return ColumnSpec(key, name, True, kind=kind, **how)


ISSUED_CATALOGUE: Final = ColumnCatalogueSpec(
    ISSUED,
    (
        column("number", "Document", priority=1),
        column("kind", "Kind", priority=1),
        column("issued_at", "Issued", "date", sortable=True),
        column("pages", "Pages", "number", priority=3),
        column("state", "Status", "status"),
    ),
    default_sort="issued_at",
    default_direction="desc",
    page_size=25,
    page_sizes=(10, 25, 50, 100),
)

ISSUED_LIST: Final = ListSpec(
    code=ISSUED,
    title=T("document_rendering.list.issued", "Issued documents"),
    route="issued_documents",
    read=READ,
    columns=ISSUED,
    reader=IssuedReader(),
    actions=(
        ActionSpec(
            "write_letter",
            T("document_rendering.action.write_letter", "Write a letter"),
            WRITE_LETTERS,
            _write_letter,
            on="list",
            fields=(
                ActionField(
                    "person",
                    T("document_rendering.field.person", "To"),
                    "select",
                    required=True,
                    options=_people,
                ),
                ActionField(
                    "title",
                    T("document_rendering.field.title", "Subject"),
                    "text",
                    required=True,
                    max_length=200,
                ),
                ActionField(
                    "text",
                    T("document_rendering.field.text", "Letter"),
                    "textarea",
                    required=True,
                    max_length=20000,
                ),
            ),
            refusals=(_NO_STORE, _NOT_MADE, _NO_PERSON),
        ),
    ),
)

router = APIRouter(prefix="/issued", tags=["web"])
list_slot(router, ISSUED, name="issued_documents", path="", permission=READ)


@router.get("/{document_id}/file", name="issued_file", response_model=None)
def issued_file(
    document_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_party),
) -> Response:
    def holds(code: str) -> bool:
        try:
            return authorize_party(db, tenant=tenant, party=party, code=code)
        except UndeclaredPermissionError:
            return False

    if _installed is None:
        return Response(status_code=503)
    seen = db.scalar(
        select(IssuedDocument.id).where(
            IssuedDocument.id == document_id,
            _may_see(db, tenant.id, party.id, holds),
        )
    )
    if seen is None:
        return Response(status_code=404)
    if _released(db, tenant.id, [document_id]):
        return Response(status_code=410)
    scope = TenantScope(tenant.id)
    try:
        issued = get_issued_document(db, scope=scope, document_id=document_id)
        content = reprint_document(
            db, scope=scope, document_id=document_id, files=_installed.files
        )
    except IssueError:
        return Response(status_code=409)
    write_audit_event(
        db,
        tenant_id=tenant.id,
        actor_party_id=party.id,
        actor_type="user",
        actor_id=str(party.id),
        action=DOWNLOADED,
        entity_type="document_rendering.issued_document",
        entity_id=str(issued.id),
        details={"record_type": issued.record_type},
    )
    name = quote(f"{issued.number or str(issued.id)[:8]}.pdf", safe="")
    return Response(
        content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{name}",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


__all__ = [
    "ACCESS_POINT",
    "IssuedAccess",
    "install_issued_documents",
    "letter_html",
]
