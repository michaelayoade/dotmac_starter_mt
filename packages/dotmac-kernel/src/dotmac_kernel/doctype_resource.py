"""Everything a record needs, made from its definition (``dotmac_kernel.doctype``):
the list, the record page, the forms, the actions, the API and the import.

Every road that changes a record runs the list's own actions (``run_action``),
so one set of rights, one set of value rules and one set of words serve them
all. Nothing here is written per kind.

    PAYEE = resource(Payee)
    module = module_manifest(PAYEE, code="banking", ...)
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from dataclasses import field as slot
from dataclasses import fields as record_fields
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import partial
from types import SimpleNamespace
from typing import Any, Final, cast
from urllib.parse import quote
from uuid import NAMESPACE_OID, UUID, uuid4, uuid5

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_kernel.action_preview import (
    PreviewAsked,
    PreviewRefused,
    asking,
    run_shown,
    work_out,
)
from dotmac_kernel.asked_actions import rights as asked_rights
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_columns import is_private
from dotmac_kernel.audit_record import _actor, record_type, signed_in_person
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.chosen import chosen_by_person, retired_said
from dotmac_kernel.commands import HELD_BY_COMPANY, Key
from dotmac_kernel.contributions import (
    ContributionError,
    installed_datasets,
    own_choice,
)
from dotmac_kernel.dataset_query import (
    _DECLARED,
    AddedFields,
    OrderBy,
    QueryComputed,
    QueryField,
    QueryFilter,
    QueryPresence,
    QueryRefused,
    _ids_seen,
    _ids_to_act,
    _read_from_column,
    asc,
    asked_by,
    equals,
    field,
    own_ids,
    owner_kind,
    presence,
    query_dataset,
    search,
)
from dotmac_kernel.datasets import (
    OTHERS,
    OWN,
    STAFF,
    ColumnType,
    Dataset,
    LinesOf,
    ShownTo,
    SourceColumn,
    Use,
    Viewer,
    accounts_of,
    dated_accounts,
)
from dotmac_kernel.datasets import asked_rights as asked_rights_of_data
from dotmac_kernel.deps import (
    authorized_codes,
    get_db,
    require_tenant,
    require_user_auth,
)
from dotmac_kernel.display import company_day, company_zone
from dotmac_kernel.doctype import (
    NAME_LISTS,
    TODAY,
    FileAnswer,
    KindError,
    NamedBy,
    Record,
    field_of,
    kind_named,
    kinds_by_table,
    lines_of,
    named_to,
    naming_table,
    never_outward,
    not_yet_ended,
    offered_when,
    optional_references,
    outside_links_of,
    refuse_unlisted,
    restricted_columns,
    retired_name,
    rules_of,
    seen_through,
)
from dotmac_kernel.doctype import Action as Step
from dotmac_kernel.doctype_map import map_columns, map_slot
from dotmac_kernel.exceptions import (
    SAID_TO_PEOPLE,
    ConflictError,
    DomainError,
    ForbiddenError,
)
from dotmac_kernel.field_cleaning import CLEANERS
from dotmac_kernel.history_rights import TRAIL_RIGHT, record_trail
from dotmac_kernel.list_action import (
    ACTION_EVENT,
    ActionForbidden,
    ActionNotFound,
    NothingChanged,
    _check_limit,
    _record_line,
    refuse_over_limit,
    run_action,
    take_turn,
)
from dotmac_kernel.lists import (
    FIELD_ERROR_WORDS,
    PAGE_STATE,
    PORTAL_SEND_LIMIT,
    ActionField,
    ActionKind,
    ActionRefused,
    FieldError,
    FieldErrors,
    Figure,
    FilterSpec,
    ListContext,
    ListReader,
    RecordChanged,
    SaidRefusal,
    TabSpec,
    _check_field,
    rights_of,
)
from dotmac_kernel.models import Base, Party
from dotmac_kernel.modules import ModuleManifest, MoneyTable
from dotmac_kernel.needs import (
    Incomplete,
    Missing,
    blank_texts,
    is_count,
)
from dotmac_kernel.needs import missing as missing_needs
from dotmac_kernel.page_addresses import set_kind_page
from dotmac_kernel.permissions import STAFF_ROLE, PermissionSpec, active_permissions
from dotmac_kernel.person_now import person_now
from dotmac_kernel.phone_numbers import with_country
from dotmac_kernel.prerequisites import TREE_GUARD_V1
from dotmac_kernel.record_actions import (
    GivenFile,
    give,
    lock_rows,
    offered_now,
    set_record_check,
    take_first,
    without_its_module,
)
from dotmac_kernel.record_comments import CommentRefused, record_comments_road
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.record_forms import FormQuestion, record_forms_road
from dotmac_kernel.record_kind import (
    Action,
    RecordKind,
    _form_field,
    _key_type,
    _Links,
    _typed,
    action,
    form,
    record_kind,
)
from dotmac_kernel.record_numbers import give_numbers, number_columns
from dotmac_kernel.record_own_fields import OWN_BLOCK, own_fields, own_fields_road
from dotmac_kernel.record_secrets import HiddenAnswer, open_secret_of, put_secret
from dotmac_kernel.records import (
    RECORD_TRAIL,
    EntriesSection,
    RecordSpec,
    SearchFn,
    Section,
    installed_record_reads,
    record_slot,
)
from dotmac_kernel.role_rights import current_staff
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_crypto import looks_encrypted
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.suggestions import Suggested, SuggestedOptions
from dotmac_kernel.taken_back import TakenBack
from dotmac_kernel.web_deps import require_web_party, require_web_permission
from dotmac_kernel.web_surfaces import (
    CUSTOMER,
    INSTALLER,
    LocalizedText,
    WebNavItem,
    WebPage,
    WebRouteRef,
    WebSurfaceContribution,
)
from dotmac_kernel.wording import audit_words

#: What the question for a field an action sets is called.
_SETS: Final = "set_"
#: Past this many records an unindexed filter is logged as slow.
_UNINDEXED: Final = 10_000
#: The pages' one answer for missing, unknown and not permitted.
_NOT_AVAILABLE: Final = "Not available"


#: A module's own command for making a record, and for changing one.
OwnCreate = Callable[[ListContext, UUID, Mapping[str, Any]], "UUID | None"]
OwnChange = Callable[[ListContext, UUID, Mapping[str, Any]], None]


@dataclass(frozen=True)
class KeptFiles:
    """In these statuses nothing is taken off a record. A file that is wrong is
    said to be replaced by another of the record's, with why, and both stay."""

    statuses: tuple[str, ...]
    #: ``replaced(ctx, record_id, file_id, by_file_id, why)``: keep that.
    replaced: Callable[[ListContext, UUID, UUID, UUID, str], None]
    #: ``notes(ctx, record_id)``: ``{replaced file: the sentence beside it}``.
    notes: Callable[[ListContext, UUID], Mapping[UUID, str]]


@dataclass(frozen=True)
class OwnDo:
    """Something a person does for themselves that starts from no record: the
    module's command finds or makes the record, once, by the server's clock.
    ``run(ctx)`` refuses in words; ``offered(ctx)`` says whether it can be done
    now. ``ctx.actor_id`` is the person; nothing is taken from the form, save
    what ``shows`` put there."""

    code: str
    label: str
    #: ``run(ctx)``, or with ``place``: ``run(ctx, Place | None)``.
    run: Callable[..., None]
    offered: Callable[[ListContext], bool]
    #: Whether the company asks where the person is (a setting of the module).
    #: Only then does the page ask the browser, and the person may refuse.
    place: Callable[[ListContext], bool] | None = None
    #: What the person is agreeing to, as the page shows it now. The button then
    #: stands on their record's page, under what is shown, and ``run(ctx,
    #: shown)`` gets that text back: it acts on nothing that was not in it.
    shows: Callable[[ListContext], str] | None = None


@dataclass(frozen=True)
class Place:
    """Where the person's browser said they were, and how accurate, in metres."""

    latitude: str
    longitude: str
    accuracy: Decimal


#: ``(ctx) -> ((label, value), ...)``: the person's own figures, worked out now.
OwnFigures = Callable[[ListContext], Sequence[tuple[str, str]]]


class MapPlace(str):
    """An address that a portal page opens in the phone's own map. It is its own
    text everywhere else; no service is asked."""

    @property
    def href(self) -> str:
        return f"geo:0,0?q={quote(str(self))}"


@dataclass(frozen=True)
class OwnTable:
    """Rows of one of the person's own records: a payslip's lines."""

    title: str
    columns: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]


@dataclass(frozen=True)
class OwnLink:
    """The way from a person's own record to another of their own pages, drawn
    only where the app composes it."""

    label: str
    to: WebRouteRef


@dataclass(frozen=True)
class OwnDetail:
    """What one's own record page shows beside its fields, all as text."""

    figures: tuple[tuple[str, str], ...] = ()
    tables: tuple[OwnTable, ...] = ()
    links: tuple[OwnLink, ...] = ()


#: ``(ctx, record_id)``, called only for a record already found to be the
#: signed-in person's. It gives nothing of anybody else.
OwnRecord = Callable[[ListContext, UUID], OwnDetail]
#: ``(ctx, accounts)``: an outsider's figures and a small table above their own
#: list. ``accounts`` selects the ids of the person's accounts, and the answer
#: is worked out over those only.
OutsideFigures = Callable[[ListContext, Any], OwnDetail]


@dataclass(frozen=True)
class Paper:
    """A file of one record: an invoice's PDF. ``make(ctx, record_id)`` works it
    out by reading only; who takes it is written to the record's history. Staff
    need ``right``; each of ``audiences`` takes it for their own records only."""

    code: str
    label: LocalizedText
    right: str
    #: ``make(ctx, record_id)``, or with ``ask``: ``make(ctx, record_id, values)``.
    make: Callable[..., GivenFile]
    applies_to: Callable[[Mapping[str, Any]], bool] | None = None
    audiences: tuple[str, ...] = ()
    #: Whether outsiders are offered it at all, asked each time (a switch of the
    #: module); staff are not asked.
    when: Callable[[ListContext], bool] | None = None
    #: Whether staff are offered it too; no: outsiders only.
    staff: bool = True
    #: What the person answers before it is made: an outsider's paper only
    #: (staff have a button of their own for it).
    ask: tuple[ActionField, ...] = ()


def _made(
    ctx: ListContext,
    paper: Paper,
    record_id: UUID,
    values: Mapping[str, Any] | None = None,
) -> GivenFile:
    """In a session that can't write."""
    read_only: Any = work_out

    def run(c: ListContext, r: str, asked: Mapping[str, Any]) -> GivenFile:
        if paper.ask:
            return paper.make(c, UUID(r), asked)
        return paper.make(c, UUID(r))

    return read_only(ctx, run, str(record_id), dict(values or {}))


def _of_paper(paper: Paper, word: str, default: str) -> LocalizedText:
    """A word of the paper's own module: a word has one owner, so one shared id
    would let only one module declare a paper."""
    return LocalizedText(f"{paper.label.message_id}.{word}", default)


def _paper_action(paper: Paper) -> Action:
    def run(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        give(paper.code, lambda: _made(ctx, paper, record_id))

    return action(
        paper.code,
        paper.label,
        paper.right,
        run,
        confirm=_of_paper(paper, "take", "Take a copy?"),
        applies_to=paper.applies_to,
        unavailable=_of_paper(paper, "none", "There is no file for this record")
        if paper.applies_to
        else None,
    )


def paper_of(
    ctx: ListContext,
    item: Resource,
    code: str,
    record_id: UUID,
    given: Mapping[str, str] | None = None,
) -> GivenFile:
    """An outsider's copy of one record of theirs. The caller has found the
    record among their own."""
    paper = next((p for p in item.papers if p.code == code), None)
    kind = item.model.__kind__
    if (
        paper is None
        or ctx.audience not in paper.audiences
        or not ctx.can(kind.audience_right(ctx.audience, code))
        or not _fits(ctx, item, paper, record_id)
    ):
        raise ActionNotFound(code)
    values, errors = {}, {}
    for asked in paper.ask:
        clean, refused = _check_field(
            ctx, asked, (given or {}).get(asked.name, "").strip(), None
        )
        if refused is not None:
            errors[asked.name] = refused
        values[asked.name] = clean
    if errors:
        raise FieldErrors(errors)
    made = _made(ctx, paper, record_id, values)
    taken: Any = SimpleNamespace(code=code, how=ActionKind.CHANGE)
    _record_line(ctx, item.kind.declared.spec.code, taken, str(record_id), None)
    return made


def _fits(ctx: ListContext, item: Resource, paper: Paper, record_id: UUID) -> bool:
    if paper.when is not None and not paper.when(ctx):
        return False
    if paper.applies_to is None:
        return True
    row = ctx.db.get(item.model, record_id)
    if row is None:
        return False
    table: Any = item.model.__table__
    return paper.applies_to({c.key: getattr(row, c.key, None) for c in table.c})


def papers_for(ctx: ListContext, item: Resource, record_id: UUID) -> tuple[Paper, ...]:
    """What this outsider can take from a record of theirs."""
    kind = item.model.__kind__
    return tuple(
        paper
        for paper in item.papers
        if ctx.audience in paper.audiences
        and ctx.can(kind.audience_right(ctx.audience, paper.code))
        and _fits(ctx, item, paper, record_id)
    )


@dataclass(frozen=True)
class AskedOf:
    """A questionnaire one audience answers about a record, while its status is
    one of ``statuses``. ``of(ctx, row)`` says which and the subject the answers
    name, or ``None``. Once about a record, unless ``again``."""

    statuses: tuple[str, ...]
    of: Callable[[ListContext, Any], tuple[str, str] | None]
    again: bool = False


@dataclass(frozen=True)
class AskedForm:
    name: str
    questions: tuple[FormQuestion, ...]
    code: str
    subject: str
    #: This person's key is saved already: a repeated press, not a new answer.
    repeat: bool = False


_NOT_NOW: Final = "No answers are needed any more."
_ANSWERED: Final = "This has been answered already."


def _asking(ctx: ListContext, item: Resource) -> str | None:
    """What doing this needs, if this person may answer about such a record at
    all; ``None``: they may not. Answering is acting: the right a change asks."""
    kind = item.model.__kind__
    if ctx.audience == STAFF:
        return "" if kind.change and ctx.can(kind.change) else None
    shown = next((s for s in kind.shown if s.audience == ctx.audience), None)
    person: Any = signed_in_person(ctx.db)
    if (
        shown is None
        or person is None
        or getattr(person, "audience", None) != ctx.audience
        or str(person.id) != ctx.actor_id
        or not ctx.can(kind.audience_right(ctx.audience, "answer"))
    ):
        return None
    return shown.need_for("change") or ""


def _asked_form(
    ctx: ListContext,
    item: Resource,
    record_id: UUID,
    *,
    lock: bool,
    code: str = "",
    key: str = "",
) -> AskedForm | None:
    """What this person is asked about the record now. ``None``: nothing they
    can be told of. Theirs to answer, but not now: a sentence."""
    said = (item.asked_forms or {}).get(ctx.audience)
    road = record_forms_road()
    need = None if said is None or road is None else _asking(ctx, item)
    if said is None or road is None or need is None:
        return None
    kind = item.model.__kind__
    viewer = Viewer(UUID(ctx.actor_id), ctx.can, ctx.audience, db=ctx.db)
    seen = _ids_to_act(kind.code, TenantScope(ctx.tenant_id), viewer, need or None)
    if seen is None:
        return None
    model: Any = item.model
    query = sa.select(model).where(
        model.tenant_id == ctx.tenant_id,
        model.id == record_id,
        *(model.id.in_(ids) for ids in seen),
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    row = ctx.db.scalar(query)
    if row is None:
        return None
    named = said.of(ctx, row)
    found = None if named is None else road.questions(named[0])
    # another questionnaire than the owner names is answered as an unknown one
    if code and (named is None or named[0] != code):
        return None
    # asked after the record is held: a second press waits, then sees the first
    repeat = bool(key) and road.sent(ctx, key)
    if not repeat:
        if _as_text(getattr(row, kind.lifecycle.column)) not in said.statuses:
            raise ConflictError(_NOT_NOW, code="answer_closed")
        if named is not None and not said.again and road.answered(ctx, *named):
            raise ConflictError(_ANSWERED, code="answered_already")
    if named is None or found is None:
        return None
    return AskedForm(found[0], found[1], *named, repeat=repeat)


def asked_form(ctx: ListContext, item: Resource, record_id: UUID) -> AskedForm | None:
    """The questionnaire to draw now; ``None``: none."""
    try:
        return _asked_form(ctx, item, record_id, lock=False)
    except ConflictError:
        return None


def record_about(about: str) -> tuple[Resource, UUID] | None:
    """``<module.kind>:<id>`` as a loaded record and an id; ``None``: neither."""
    code, _, given = about.partition(":")
    try:
        return resource_named(code), UUID(given)
    except (LookupError, ValueError):
        return None


def asked_about(ctx: ListContext, code: str, about: str) -> AskedForm:
    """The questionnaire ``code`` about ``about``, to be drawn now."""
    found = record_about(about)
    asked = None if found is None else _asked_form(ctx, *found, lock=False, code=code)
    if asked is None:
        raise ActionNotFound("answer")
    return asked


def answer_form(
    ctx: ListContext,
    item: Resource,
    record_id: UUID,
    answers: Mapping[str, Sequence[str]],
    key: str,
    *,
    code: str = "",
) -> None:
    """Asked again with the record held, so it is answered once. The same
    person's same press again is "saved", and Forms refuses other answers
    under it. ``code``: the questionnaire the caller's page was drawn for."""
    road = record_forms_road()
    if road is None or not key:
        raise ActionNotFound("answer")
    sent = f"{ctx.actor_id}:{key}"
    asked = _asked_form(ctx, item, record_id, lock=True, code=code, key=sent)
    if asked is None:
        raise ActionNotFound("answer")
    road.submit(ctx, asked.code, asked.subject, answers, sent, UUID(ctx.actor_id))
    if asked.repeat:
        return
    said: Any = SimpleNamespace(code="answered", how=ActionKind.CHANGE)
    spec = item.kind.declared.spec.code
    _record_line(ctx, spec, said, str(record_id), asked.code)


def staff_context(db: Session, tenant: Any, party: Any, item: Resource) -> ListContext:
    """A member of staff's rights for asking about one kind of record."""
    kind = item.model.__kind__
    codes = {*asked_rights_of_data(item.data), item.data.permission}
    codes |= {code for code in (kind.read, kind.change) if code}
    return _context(db, tenant, party, codes)


@dataclass(frozen=True)
class OwnSecret:
    """A hidden value another audience gives: whether one is set, and the
    module's way to keep a new one. There is no way to read it back."""

    label: LocalizedText
    is_set: Callable[[ListContext, UUID], bool]
    #: ``False`` from it: nothing changed.
    put: Callable[[ListContext, UUID, str], bool | None]
    #: Whether this record takes it at all. No: neither drawn nor accepted, and
    #: a save gets the answer an unknown record gets.
    offered: Callable[[ListContext, UUID], bool] | None = None
    #: Words saying why it can't be given now; ``None``: it can. ``put`` still
    #: refuses by itself.
    closed: Callable[[ListContext, UUID], LocalizedText | None] | None = None
    #: What may be said of what is held: the value only where it is no secret,
    #: and what became of it. Each a line under the label.
    said: Callable[[ListContext, UUID], Sequence[str]] | None = None
    #: A tick the person must set, saying what follows.
    confirm: LocalizedText | None = None
    #: Typed twice: a value nobody can read back.
    twice: bool = False
    #: No secret to type: shown while typed (a network's name, an address).
    plain: bool = False


#: ``(ctx, row, field)``: whether this record's hidden value may be shown to
#: this person, asked beside the field's own right.
ShowGuard = Callable[[ListContext, Any, str], bool]


@dataclass(frozen=True)
class FileRefusal:
    """Why a whole document from a file, the record with its lines, isn't
    taken. ``line`` is the place of the line at fault among those given."""

    code: str
    message: str
    field: str = ""
    line: int | None = None


@dataclass(frozen=True)
class FileTaken:
    """What a whole document from a file is made as, where that isn't what the
    file says: the record's values, each line's in the order given (``None``:
    that line isn't made), and text written on the record in the same save."""

    record: Mapping[str, str]
    lines: Sequence[Mapping[str, str] | None]
    written: Mapping[str, str] = slot(default_factory=dict)


#: ``(ctx, the record's values, [(line kind, values)])``, as the file says them.
#: ``None``: taken as it stands.
WholeFile = Callable[
    [ListContext, Mapping[str, Any], Sequence[tuple[str, Mapping[str, Any]]]],
    "FileRefusal | FileTaken | None",
]


@dataclass(frozen=True)
class Resource:
    """One kind's declarations. ``code`` is ``<module>.<kind>``."""

    code: str
    model: type[Record]
    data: Dataset
    kind: RecordKind
    record: RecordSpec
    web: APIRouter
    api: APIRouter
    words: tuple[LocalizedText, ...]
    #: Field name by what a file or a caller may head it with.
    headings: Mapping[str, str]
    #: Line kinds, edited and saved with this record.
    lines: tuple[Resource, ...] = ()
    #: See :func:`resource`, ``barred_why=``.
    barred_why: Callable[[Any, UUID], LocalizedText | None] | None = None
    steps: tuple[Step, ...] = ()
    #: Whether the module makes and changes these records by its own command.
    own: tuple[bool, bool] = (False, False)
    #: What the module's own create writes, see :func:`resource`.
    create_writes: tuple[type[Base], ...] = ()
    #: How the fields another audience may give are asked, and the type saved.
    own_asked: Mapping[str, tuple[Any, type]] = slot(default_factory=dict)
    #: The hidden values another audience may give.
    own_secrets: Mapping[str, OwnSecret] = slot(default_factory=dict)
    #: The module's command for a record another audience sends.
    sent_by: OwnCreate | None = None
    #: Whether this company takes such records now: a setting of its owner.
    sends_when: Callable[[ListContext], bool] | None = None
    #: The module's own command for changing a record, which the owner runs too
    #: for the fields ``shown_to(changes=)`` names.
    changed_by: OwnChange | None = None
    #: The module's command that takes a line of one's own record away, where
    #: more than the row goes (files held, a total). The kernel has asked
    #: whose it is and locked both.
    removed_by: Callable[[ListContext, Any], None] | None = None
    #: ``{action: (db, tenant_id, person_id) -> condition}``: the rows somebody
    #: else has to decide (the person asked for them, or they pay the person).
    others_decide: Mapping[str, Callable[[Session, UUID, UUID], Any]] | None = None
    #: How a record an import made is taken back (``taken_back.TakenBack``).
    taken_back: TakenBack | None = None
    #: What only the whole document shows, asked before an import saves it.
    whole_file: WholeFile | None = None
    #: See :func:`resource`, ``file_asks=``.
    file_asks: tuple[ActionField, ...] = ()
    #: See :func:`resource`, ``file_notes=``.
    file_notes: tuple[LocalizedText, ...] = ()
    own_do: tuple[OwnDo, ...] = ()
    own_figures: OwnFigures | None = None
    own_record: OwnRecord | None = None
    #: ``{audience: figures}``, see `outside_figures`.
    outside_figures: Mapping[str, OutsideFigures] | None = None
    #: ``{audience: detail}``: beside an outsider's own record, as `own_record`
    #: is for staff. Asked only for a record already found to be theirs.
    outside_record: Mapping[str, OwnRecord] | None = None
    #: ``{audience: may}``: who this outsider may show the files they added
    #: themselves to, as the company allows.
    own_marks: Mapping[str, Callable[[ListContext], frozenset[str]]] | None = None
    papers: tuple[Paper, ...] = ()
    #: ``{audience: AskedOf}``; ``STAFF`` too.
    asked_forms: Mapping[str, AskedOf] | None = None
    #: ``(ctx, record_id, file_id, added)``: a person added a file to their own
    #: record or line, or took it away; in the same save, and it may refuse.
    own_files_told: Callable[[ListContext, UUID, UUID, bool], None] | None = None
    #: ``(ctx, record_id, file_id, added)``: staff added a file on the record's
    #: page, or took it away; in the same save, and it may refuse.
    files_told: Callable[[ListContext, UUID, UUID, bool], None] | None = None
    #: See :class:`KeptFiles`.
    kept_files: KeptFiles | None = None
    #: The module is told of each hidden value written: who (``ctx``), which
    #: record, which field; never the value.
    secret_written: Callable[[ListContext, UUID, str], None] | None = None
    #: Refuses values another record holds or that can't be read.
    check: Callable[[ListContext, UUID, Mapping[str, Any]], None] | None = None
    #: ``(ctx, record_id)``: a signed-in person opened the record's page. For
    #: their own mark only (what they have read); in the page's save.
    opened: Callable[[ListContext, UUID], None] | None = None
    #: Actions of a linked record drawn on this one's page (`LinkedActions`).
    own_linked: tuple[Any, ...] = ()
    #: Commands of other modules that its actions run.
    asks: tuple[str, ...] = ()
    #: Per action that writes its lines: the line kind and the boxes of a line.
    #: Per action that makes new lines: the line kind and the boxes of a line.
    line_adds: Mapping[str, tuple[Resource, Mapping[str, ActionField]]] = slot(
        default_factory=dict
    )
    line_asks: Mapping[str, tuple[Resource, Mapping[str, tuple[Any, type]]]] = slot(
        default_factory=dict
    )
    #: Rights the module's own checks ask ``ctx.can`` about, beside those of
    #: actions and fields; asked per request.
    asks_rights: Callable[[], Iterable[str]] | None = None
    #: A narrower check per record on showing a hidden value.
    show_guard: ShowGuard | None = None
    #: ``(db, tenant, record) -> rights``: who opens or sees the names of a
    #: record's files holds all of these too, asked of the person themselves.
    file_rights: Callable[[Session, UUID, UUID], Iterable[str]] | None = None

    @property
    def reader(self) -> ListReader:
        """The list's reader: the one that answers for records by their ids, by
        the list's right and its rule of who sees which. ``data.reader`` is the
        data object's: it counts and pages, and has no ``records``."""
        return self.kind.declared.spec.reader


@dataclass(frozen=True)
class Block:
    """A module's own fields on another module's kind: columns and filters of
    that kind's list, and a save of their own under the block's rights."""

    code: str
    model: type[Record]
    added: AddedFields
    api: APIRouter
    words: tuple[LocalizedText, ...]
    #: The owner's read right: nobody writes fields of a record they can't see.
    owner: str
    fields: Mapping[str, tuple[ActionField, type]]


#: The resources and blocks declared, for the forms and record pages.
_RESOURCES: dict[str, Resource] = {}
_BLOCKS: dict[str, list[Block]] = {}


def _code_of(right: str) -> str:
    return right.rsplit(".", 1)[0]


def retired_choice(
    ctx: ListContext, kind: str | None, value: str, records: object
) -> str | None:
    """The name of the chosen record when it is retired, else None."""
    get = getattr(records, "get", None)
    if get is None or kind is None:
        return None
    code = getattr(get(kind), "list_code", "")
    for declared, model in kinds_by_table().values():
        if _data_code(declared) == code:
            table = cast(sa.Table, model.__table__)
            name = retired_name(ctx.db, ctx.tenant_id, table, value, ctx.now)
            return None if name is None else retired_said(ctx, table, value, name)
    return None


def _data_code(kind: Any) -> str:
    """The code of a kind's data: its read right without the last word. A right
    that names no kind (``ticketing.read``) takes the kind's code after it, and
    so does a kind that reads under its parent's right: the parent's right is
    one right, and each record's data still has a code of its own."""
    code = _code_of(kind.read)
    if "." not in code:
        return f"{code}.{kind.code}"
    found = kind_named(kind.code)
    for _, name in () if found is None else seen_through(found[1]):
        parent = kind_named(name)
        if parent is not None and parent[0].read == kind.read:
            return f"{code.partition('.')[0]}.{kind.code}"
    # a further record named after the one it reads under (budget_approval under
    # budget): that one keeps the code
    module, _, subject = code.partition(".")
    named = kind_named(subject)
    if (
        named is not None
        and kind.code.startswith(f"{subject}_")
        and named[0].read == kind.read
    ):
        return f"{module}.{kind.code}"
    return code


def _linked_data(target: str, said: Any) -> str:
    """The data code of the kind a link names. Another module's kind may not be
    imported yet: its code is the module's and the kind's, and the start refuses
    a link that names no data."""
    linked = kind_named(target)
    if linked is not None:
        return _data_code(linked[0])
    if said.outside is None:
        raise ValueError(f"{target!r} is not declared")
    module = said.outside.module
    return f"{target if module == 'kernel' else module}.{target}"


def _optional_data(of: str) -> str:
    """The data code of the kind an optional reference names."""
    linked = kind_named(of.split(".")[1])
    return of if linked is None else _data_code(linked[0])


def _word(code: str, name: str, text: str) -> LocalizedText:
    return LocalizedText(f"{code}.{name}", text)


def _unique_fields(table: sa.Table) -> tuple[str, ...]:
    """Fields that stand once per organisation."""
    out = []
    for constraint in table.constraints:
        if isinstance(constraint, sa.UniqueConstraint):
            names = [c.name for c in constraint.columns if c.name != "tenant_id"]
            if len(names) == 1 and names[0] != "id" and field_of(table.c[names[0]]):
                out.append(names[0])
    return tuple(sorted(out))


def _asked_on_create(column: Any) -> bool:
    said = field_of(column)
    return bool(said and said.uses and said.uses & Use.CREATE)


def _question(
    code: str, step: Step, name: str, mapped: Any
) -> tuple[ActionField, type]:
    """A question of an action, asked and typed as a form field of its word."""
    if isinstance(mapped, FileAnswer):
        label = _word(code, f"{step.code}.{name}", mapped.label)
        must = name not in step.optional
        return ActionField(name, label, kind="file", required=must), str
    if isinstance(mapped, HiddenAnswer):
        label = _word(code, f"{step.code}.{name}", mapped.label)
        must = name not in step.optional
        return ActionField(name, label, kind="password", required=must), str
    if isinstance(mapped, Suggested):
        label = _word(code, f"{step.code}.{name}", mapped.label)
        must = name not in step.optional
        if mapped.many:  # drawn as tick boxes; the road takes one value
            return ActionField(name, label, kind="textarea", required=must), str
        options = SuggestedOptions(mapped)
        return (
            ActionField(name, label, kind="select", options=options, required=must),
            str,
        )
    column = mapped.column
    said = field_of(column)
    if said is None:
        raise ValueError(f"{code}.{step.code}: {name!r} is asked by a field word")
    options: dict[str, Any] = {}
    type_: ColumnType | None = None
    target = said.link or (said.outside.kind if said.outside else "")
    if target:
        options["record"] = _linked_data(target, said)
    elif said.choices:
        type_ = ColumnType.CHOICE
        options["choices"] = tuple(
            (
                value,
                _word(
                    code,
                    f"{step.code}.{name}.{value}",
                    value.replace("_", " ").capitalize(),
                ),
            )
            for value in said.choices
        )
    else:
        type_ = _DECLARED.get(column.type.python_type)
    asked = SourceColumn(
        name,
        type=ColumnType.MONEY if said.currency else type_ or ColumnType.TEXT,
        label=said.label,
        label_id=f"{code}.{step.code}.{name}",
        uses=Use.LIST,
        **options,
    )
    shim: Any = SimpleNamespace(property=SimpleNamespace(columns=[column]))
    item, wanted = _form_field("action", code, asked, shim)
    if said.currency:
        # A question has no currency of its own; the road checks the record's.
        item = replace(item, value_type="decimal")
    must = name not in step.optional and item.kind != "checkbox"
    return replace(item, required=must), wanted


def _line_boxes(
    code: str, kind: Any, step: Step, lines: Sequence[Resource]
) -> tuple[Resource, Mapping[str, tuple[Any, type]]]:
    """The line kind an action writes, and the box of each field of a line."""
    model: Any = lines_of(kind.code, step.line_sets)
    found = next((line for line in lines if line.model is model), None)
    if found is None:
        raise ValueError(f"{kind.code}.{step.code}: give its line kind in lines=")
    boxes: dict[str, tuple[Any, type]] = {}
    for name in step.line_sets:
        held = field_of(model.__table__.c[name])
        assert held is not None
        if held.right:
            raise ValueError(
                f"{kind.code}.{step.code}: {name!r} asks a right, and an action "
                "writing lines would pass it"
            )
        if held.uses is not None and held.uses & (Use.CREATE | Use.CHANGE):
            raise ValueError(
                f"{kind.code}.{step.code}: {name!r} changes in this action only; "
                "no form writes it"
            )
        expression = getattr(model, name)
        type_, choices = _read_from_column(expression)
        asked = field(
            name,
            expression,
            held.label,
            uses=Use.LIST,
            label_id=f"{model.__table__.name}.{name}",
            type=ColumnType.MONEY if held.currency else type_,
            **({"choices": choices} if choices else {}),
        ).column
        boxes[name] = _form_field("action", code, asked, expression)
    return found, boxes


#: The most new lines one action makes.
_NEW_LINES: Final = 500


def add_lines(
    ctx: ListContext,
    model: type[Record],
    fields: Sequence[str],
    record_id: UUID,
    rows: Any,
    key: str,
) -> None:
    """A set of new lines, each through the line's own "new" with its right and
    checks. The caller holds them and the action in one savepoint."""
    line_model: Any = lines_of(model.__kind__.code, fields)
    line = next((r for r in all_resources() if r.model is line_model), None)
    if line is None:
        raise ActionNotFound("create")
    if not isinstance(rows, list) or not rows:
        raise FieldErrors({"new_lines": FIELD_ERROR_WORDS["required"]})
    refused = FieldErrors({"new_lines": FIELD_ERROR_WORDS["not_offered"]})
    if len(rows) > _NEW_LINES:
        raise refused
    for number, row in enumerate(rows):
        if not isinstance(row, Mapping) or set(row) - set(fields):
            raise refused
        given = {name: _text(value) for name, value in row.items()}
        given[line_model.__kind__.parent] = str(record_id)
        try:
            send(ctx, line, "create", None, given, None, key=f"{key}:new:{number}")
        except FieldErrors as error:
            raise FieldErrors(
                {f"new_lines.{number}.{n}": e for n, e in error.errors.items()}
            ) from None


def _typed_new(given: str) -> Any:
    try:
        return json.loads(given) if given else []
    except ValueError:
        raise FieldErrors({"new_lines": FIELD_ERROR_WORDS["not_offered"]}) from None


def _new_line_boxes(
    code: str, kind: Any, step: Step, lines: Sequence[Resource]
) -> tuple[Resource, Mapping[str, ActionField]]:
    """The line kind an action makes lines of, and the box of each field."""
    model: Any = lines_of(kind.code, step.added_fields)
    line = next((item for item in lines if item.model is model), None)
    if line is None:
        raise ValueError(f"{kind.code}.{step.code}: give its line kind in lines=")
    spec = line.kind.declared.spec
    asked = {
        f.name: f for one in spec.actions if one.code == "create" for f in one.fields
    }
    if missing := sorted(set(step.added_fields) - set(asked)):
        raise ValueError(f"{kind.code}.{step.code}: a new line has no {missing}")
    return line, {name: asked[name] for name in step.added_fields}


def _typed_lines(
    ctx: ListContext, boxes: Mapping[str, tuple[Any, type]], given: str
) -> list[dict[str, Any]]:
    """What was given per line, read as the fields' types. An empty box of an
    optional field empties it; a line not named stays."""
    if not given:
        return []
    error = FieldErrors({"lines": FIELD_ERROR_WORDS["not_offered"]})
    try:
        rows = json.loads(given)
        out = []
        for row in rows:
            one: dict[str, Any] = {"id": UUID(str(row["id"]))}
            if row.get("version"):
                one["version"] = str(row["version"])
            for name, value in row.items():
                if name in ("id", "version"):
                    continue
                asked, wanted = boxes[name]
                clean, refused = _check_field(ctx, asked, _text(value).strip(), None)
                if refused is not None:
                    raise FieldErrors({"lines": refused})
                one[name] = _typed(clean, wanted, asked.kind == "checkbox", ctx)
            out.append(one)
    except (ValueError, TypeError, KeyError):
        raise error from None
    return out


def line_set_rows(
    ctx: ListContext, item: Resource, action_code: str, record_id: str
) -> list[dict[str, str]]:
    """The lines an action writes, as this person sees them now."""
    line, _ = item.line_asks[action_code]
    rows = line_rows(ctx, line, record_id)
    title = line.model.__kind__.title
    for row in rows:
        stored: Any = ctx.db.get(line.model, UUID(row["id"]))
        row["version"] = own_version(stored)
        row["_title"] = _text(getattr(stored, title))
    return rows


def _many(step: Step) -> tuple[str, ...]:
    """The questions of an action that take several answers."""
    return tuple(
        name for name, asked in step.ask if isinstance(asked, Suggested) and asked.many
    )


def _chosen(name: str, given: str) -> list[str]:
    try:
        found = json.loads(given or "[]")
    except ValueError:
        raise FieldErrors({name: FIELD_ERROR_WORDS["not_offered"]}) from None
    if not isinstance(found, list):
        raise FieldErrors({name: FIELD_ERROR_WORDS["not_offered"]})
    # a record ticked twice counts once
    return list(dict.fromkeys(str(value) for value in found))


def chosen_answers(
    item: Resource, action_code: str, values: Mapping[str, Any]
) -> dict[str, Any]:
    """The posted answers with each ticked question as a list."""
    out = dict(values)
    for name in many_asked(item, action_code):
        if name in out:
            out[name] = _chosen(name, str(out[name] or ""))
    return out


def many_asked(item: Resource, action_code: str) -> dict[str, Suggested]:
    """The tick-box questions of an action, for the form."""
    for step in item.model.__kind__.record_actions:
        if step.code == action_code:
            return {name: dict(step.ask)[name] for name in _many(step)}
    return {}


def _start_of(
    model: type[Record], step: Step, names: Sequence[str]
) -> Callable[[ListContext, UUID], Mapping[str, Any]]:
    """What the questions open with: a field of the record, a setting, or what
    ``held(ctx, record)`` answers."""
    start = dict(step.start)

    def now(ctx: ListContext, record_id: UUID) -> Mapping[str, Any]:
        row: Any = ctx.db.get(model, record_id)
        out: dict[str, Any] = dict.fromkeys(names)
        for name, held in start.items():
            if name == "why":  # the reason's box, where this press has one
                name = next((n for n in ("why_now", "why") if n in names), "")
                if not name:
                    continue
            if held is TODAY:
                value = company_day(ctx.db, ctx.tenant_id, ctx.now)
            elif isinstance(held, str):
                value = None if row is None else getattr(row, held)
            elif callable(held):
                value = None if row is None else held(ctx, row)
            else:
                value = resolve(ctx.db, held, tenant_id=ctx.tenant_id)
            if isinstance(value, Decimal):
                # without the column's spare zeros, which no currency takes
                value = value.normalize()
            out[name] = value
        return out

    return now


def _by_hand_only(model: type[Record]) -> set[str]:
    """Columns no form writes: a status and what an action sets change in that
    action only, and a line's number is given by the server."""
    kind = model.__kind__
    out: set[str] = set()
    if kind.lifecycle.actions:
        out.add(kind.lifecycle.column)
        for step in kind.lifecycle.actions:
            out.update(step.own_sets)
    if kind.numbered:
        out.add(kind.line)
    out.update(said.changed for _, said in _secrets(model))
    return out


def _secrets(model: type[Record]) -> list[tuple[str, Any]]:
    """The hidden fields of a kind: column name and what is said of it."""
    table = model.__table__
    assert isinstance(table, sa.Table)
    return [
        (column.name, said)
        for column in table.columns
        if (said := field_of(column)) and said.secret
    ]


def _given_to(kind: Any, name: str) -> frozenset[str]:
    listed = named_to(kind) if name == kind.title else frozenset()
    return frozenset(s.audience for s in kind.shown if name in s.fields) | listed


def _row_right(model: type[Record]) -> Any:
    kind = model.__kind__
    if not kind.row_right:
        return None
    table: Any = model.__table__
    column = table.c.get(kind.row_right)
    if column is None or not isinstance(column.type, sa.String):
        raise ValueError(f"{kind.code}: row_right names a text column")
    return getattr(model, kind.row_right)


def _among(column: Any, values: Any) -> Any:
    """``column`` is one of ``values``, or of what the function says at each
    reading."""
    if callable(values):
        return column.in_(sa.bindparam(None, callable_=values, expanding=True))
    return column.in_(values)


def _shown_to(
    model: type[Record], fields: list[Any], answered: Sequence[str] = ()
) -> tuple[ShownTo, ...]:
    """The kind's words as the data's: refused where a named field is not one of
    the data's, or what orders, names or prices a record is not given."""
    kind = model.__kind__
    # a computed column is answered for rows already narrowed to their own
    names = {f.column.name for f in fields} | set(answered)
    out = []
    for said in kind.shown:
        given = set(said.fields)
        if unknown := sorted(given - names):
            raise ValueError(f"{kind.code}: shows no field {unknown}")
        needed = {said.title or kind.title}
        if kind.numbered:
            needed |= {kind.parent, kind.line}
        needed |= {
            s.currency
            for c in model.__table__.columns
            if c.name in given and (s := field_of(c)) and s.currency
        }
        if missing := sorted(needed - given - {"id"}):
            raise ValueError(f"{kind.code}: {said.audience} also needs {missing}")
        if said.seen:
            column = model.__table__.columns.get(said.seen)
            if column is None or not isinstance(column.type, sa.DateTime):
                raise ValueError(f"{kind.code}: {said.seen!r} is no moment of it")
            if kind.lifecycle.actions and not said.seen_in:
                raise ValueError(f"{kind.code}: say in which statuses it is seen")
        out.append(
            ShownTo(
                said.audience,
                kind.audience_right(said.audience),
                getattr(model, said.account) if said.account else None,
                said.files,
                only=tuple(
                    _among(getattr(model, n), values) for n, values in said.only
                ),
                named=_named(model, said.through) if said.through else None,
                need=said.needs or None,
            )
        )
    for audience in sorted(named_to(kind)):
        right = kind.audience_right(audience, "name")
        out.append(ShownTo(audience, right, names=True))
    return tuple(out)


def _named(model: type[Record], through: NamedBy) -> Callable[[Any, UUID], Any]:
    """Whether a row that still holds says the record is theirs."""

    def condition(accounts: Any, person_id: UUID) -> Any:
        return _holds(
            through,
            partial(getattr, model),
            model.tenant_id,
            accounts,
            person_id,
        )

    return condition


def _holds(
    through: NamedBy,
    of_outer: Callable[[str], Any],
    tenant: Any,
    accounts: Any,
    person_id: UUID,
) -> Any:
    found = naming_table(through.of)
    if found is None:
        return sa.false()
    rows = found.alias()
    here: Any = of_outer(through.column)
    there: Any = rows.c[through.record]
    if isinstance(here.type, sa.Uuid) != isinstance(there.type, sa.Uuid):
        # an id kept as text
        here, there = sa.cast(here, sa.String), sa.cast(there, sa.String)
    where = [
        rows.c.tenant_id == tenant,
        there == here,
        *(rows.c[name].in_(values) for name, values in through.while_),
    ]
    if through.held_by is not None:
        where.append(
            _holds(
                through.held_by,
                rows.c.__getitem__,
                rows.c.tenant_id,
                accounts,
                person_id,
            )
        )
    elif through.signed_in:
        where.append(rows.c[through.account] == person_id)
    else:
        where.append(rows.c[through.account].in_(accounts))
    return sa.exists(sa.select(sa.literal(1)).select_from(rows).where(*where))


def lock_named(ctx: ListContext, model: Any, record_id: UUID) -> None:
    """Holds the rows that make a record this audience's, so that none of them
    ends before what follows is saved. Ask again whether it is theirs after."""
    said = next((s for s in model.__kind__.shown if s.audience == ctx.audience), None)
    if said is None or said.through is None:
        return
    record = ctx.db.get(model, record_id)
    if record is not None:
        _lock_rows(ctx, said.through, partial(getattr, record))


def _lock_rows(
    ctx: ListContext, through: NamedBy, of_outer: Callable[[str], Any]
) -> None:
    table = naming_table(through.of)
    value = of_outer(through.column)
    if table is None or value is None:
        return
    column: Any = table.c[through.record]
    if isinstance(column.type, sa.Uuid):
        value = value if isinstance(value, UUID) else UUID(str(value))
    else:
        value = str(value)
    held = ctx.db.execute(
        sa.select(table)
        .where(table.c.tenant_id == ctx.tenant_id, column == value)
        .with_for_update(read=True)
    ).mappings()
    for row in held.all():
        if through.held_by is not None:
            _lock_rows(ctx, through.held_by, row.__getitem__)


def _own_link(kind: Any, name: str, held: Any) -> tuple[ActionField, type]:
    """A link another audience gives. Chosen from that audience's own records of
    the linked kind, read as they read them (only their account's, only what is
    shown to them), or from a list they are allowed the names of
    (`doctype.NAME_LISTS`). Checked against the same choice when it is saved, so
    another's record is answered like one that isn't there."""
    code = owner_kind(held)
    linked = kind_named(code)
    steps = {s.code: s for s in kind.record_actions}
    typed = {
        said.audience
        for said in kind.shown
        if name in said.creates or name in said.changes
    }
    givers = typed | {
        said.audience
        for said in kind.shown
        for step in (steps[c] for c in said.actions)
        if name in step.own_sets or any(n == name for n, _ in step.ask)
    }
    outsiders = bool(givers) and OWN not in givers  # none of them is staff
    if held.outside and not outsiders:
        raise ValueError(f"{kind.code}: {name!r} is for staff to give")
    if not held.outside and not (
        linked is not None
        and (
            typed <= set(named_to(linked[0]))
            or (outsiders and givers <= {s.audience for s in linked[0].shown})
        )
    ):
        raise ValueError(
            f"{kind.code}: {name!r} links {code!r}, whose records "
            f"{sorted(givers)} may not see to choose from"
        )
    # searched, so that a choice past the first ones is found and accepted
    home = _data_code(kind).partition(".")[0]
    options = _Picked(_linked_data(code, held), only=dict(held.only), home=home)
    word = _word(kind.code, name, held.label)
    return ActionField(name, word, kind="select", options=options), UUID


@dataclass(frozen=True)
class _While:
    """A choice another audience is offered only while ``when`` says so
    (``resource(own_when=...)``); otherwise there is nothing to choose, and
    nothing is taken."""

    inner: Any
    when: Callable[[ListContext], bool]

    def __call__(self, ctx: ListContext) -> Any:
        return self.inner(ctx) if self.when(ctx) else ()

    def named(self, ctx: ListContext, values: Sequence[str]) -> Any:
        return self.inner.named(ctx, values) if self.when(ctx) else ()

    def find(self, ctx: ListContext, words: str) -> Any:
        return self.inner.find(ctx, words) if self.when(ctx) else ()

    def more(self, ctx: ListContext) -> bool:
        return self.when(ctx) and bool(self.inner.more(ctx))


#: ``offered(ctx)``: what may be picked, as ``(value, label)``, for the person
#: asking: their own records, or what is open to them. Nothing else is taken.
OwnPick = Callable[[ListContext], Sequence[tuple[str, str]]]


@dataclass(frozen=True)
class LinkedActions:
    """Named actions of the record ``field`` links, drawn on this record's page
    for another audience. The press is the other record's own: its address,
    rights, owner and state are checked there, so nothing new is allowed.
    ``offered(ctx)``: whether the company draws them here."""

    field: str
    actions: tuple[str, ...]
    offered: Callable[[ListContext], bool] | None = None


def linked_actions(
    ctx: ListContext, item: Resource, row: Any
) -> list[tuple[str, UUID, tuple[str, ...]]]:
    """``(kind, record, actions)`` for what ``row``'s page draws from a record
    it links. Whether the person may see that record and press is the
    caller's to ask, as on the record's own page."""
    found = []
    for said in item.own_linked:
        record_id = getattr(row, said.field, None)
        if record_id is None or (said.offered and not said.offered(ctx)):
            continue
        found.append((_link_of(item, said.field), record_id, said.actions))
    return found


def _picked_from(
    asked: Mapping[str, tuple[Any, type]], picks: Mapping[str, OwnPick]
) -> Mapping[str, tuple[Any, type]]:
    """``own_picks=``: chosen from what is offered to the person, never typed,
    and asked of the same function again when saved."""
    if unknown := sorted(set(picks) - set(asked)):
        raise ValueError(f"own_picks names what nobody else gives: {unknown}")
    out = dict(asked)
    for name, offered in picks.items():
        held, wanted = out[name]
        out[name] = (
            replace(held, kind="select", options=offered, max_length=None),
            wanted,
        )
    return out


class _Picked(_Links):
    """``_Links`` for another audience; where the module of the records is off
    there is nothing to choose."""

    def __call__(self, ctx: ListContext) -> tuple[tuple[str, str], ...]:
        try:
            return super().__call__(ctx)
        except QueryRefused:
            return ()

    def find(self, ctx: ListContext, words: str) -> tuple[tuple[str, str], ...]:
        try:
            return super().find(ctx, words)
        except QueryRefused:
            return ()

    def more(self, ctx: ListContext) -> bool:
        try:
            return super().more(ctx)
        except QueryRefused:
            return False


def _whose_kind(held: Any) -> str:
    """The kind a column links, also by a record of a module that may be off.
    (``owner_kind`` leaves those out: whole questions stay for staff by it.)"""
    if held is not None and held.of:
        return str(held.of.rpartition(".")[2])
    return owner_kind(held)


def _account_at(
    ctx: ListContext, kind: Any, table: Any, record_id: Any
) -> tuple[str, Any] | None:
    """Whose a record is for this audience, as ``(kind of account, id)``: by its
    own column, or by the record it is on. ``None``: it has no owner."""
    said = next((s for s in kind.shown if s.audience == ctx.audience), None)
    if said is None or record_id is None:
        return None
    name = said.account or kind.parent
    if not name:
        return None
    if name == "id":
        return kind.code, record_id
    held = ctx.db.execute(
        sa.select(table.c[name]).where(
            table.c.tenant_id == ctx.tenant_id, table.c.id == record_id
        )
    ).scalar_one_or_none()
    target = _whose_kind(field_of(table.c[name]))
    if said.account:
        return target, held
    above = kind_named(target)
    return None if above is None else _account_at(ctx, *above, held)


def _above(
    ctx: ListContext, kind: Any, table: Any, record_id: Any
) -> tuple[str, Any] | None:
    """One step further up: whose a record is that another is held under. One
    shown by its own id says so in ``owned_by``."""
    said = next((s for s in kind.shown if s.audience == ctx.audience), None)
    name = getattr(said, "owned_by", "") if record_id is not None else ""
    if not name:
        return _account_at(ctx, kind, table, record_id)
    held = ctx.db.execute(
        sa.select(table.c[name]).where(
            table.c.tenant_id == ctx.tenant_id, table.c.id == record_id
        )
    ).scalar_one_or_none()
    return _whose_kind(field_of(table.c[name])), held


def _link_of(item: Resource, name: str) -> str:
    """The kind a given name links: a column of the record, or what a question
    of one of its actions writes."""
    table: Any = item.model.__table__
    if name in table.c:
        return _whose_kind(field_of(table.c[name]))
    for step in item.model.__kind__.record_actions:
        for asked, mapped in step.ask:
            if asked == name and hasattr(mapped, "column"):
                return owner_kind(field_of(mapped.column))
    return ""


def _same_account(
    ctx: ListContext,
    item: Resource,
    mine: tuple[str, Any] | None,
    values: Mapping[str, Any],
) -> None:
    """A person with several accounts puts on a record only what is of the
    record's own account. A record held under an account of its own (an invoice
    on a billing account) is followed up to the account that one belongs to."""
    if ctx.audience == OWN or mine is None or not mine[0]:
        return
    for name, value in values.items():
        linked = kind_named(_link_of(item, name)) if value is not None else None
        if linked is None:
            continue
        theirs = _account_at(ctx, linked[0], linked[1], value)
        seen: set[str] = set()
        while theirs is not None and theirs[0] != mine[0] and theirs[0] not in seen:
            seen.add(theirs[0])
            if (above := kind_named(theirs[0])) is None:
                break
            theirs = _above(ctx, above[0], above[1], theirs[1])
        if theirs is not None and theirs[0] == mine[0] and theirs[1] != mine[1]:
            raise FieldErrors({name: FIELD_ERROR_WORDS["not_offered"]})


def _own_reference(kind: Any, name: str, held: Any) -> tuple[ActionField, type]:
    """A record of an optional module a person names on their own record, only
    from what that module says is theirs (``ModuleManifest.own_choices``), and
    asked of it again when saved. The record's name is kept beside the id."""
    givers = {
        said.audience
        for said in kind.shown
        if name in said.creates or name in said.changes
    }
    if not givers <= {OWN} or not held.kept:
        raise ValueError(
            f"{kind.code}: {name!r} is named only on one's own record, with kept="
        )

    def options(ctx: ListContext) -> tuple[tuple[str, str], ...]:
        return _named_own(ctx, held.of)

    word = _word(kind.code, name, held.label)
    return ActionField(name, word, kind="select", options=options), UUID


def _outside_reference(kind: Any, name: str, held: Any) -> tuple[ActionField, type]:
    """A record of an optional module another audience names on their own
    record: chosen from what that module shows them, as they read it, and
    checked against the same choice when saved. With the module off, or nothing
    of it shown to them, there is nothing to choose and nothing is taken."""
    word = _word(kind.code, name, held.label)
    options = _Picked(_optional_data(held.of), only=dict(held.only))
    return ActionField(name, word, "select", False, options), UUID


def _named_own(
    ctx: ListContext, of: str, ids: tuple[str, ...] = ()
) -> tuple[tuple[str, str], ...]:
    offered = own_choice(of)
    if offered is None or ctx.audience != OWN:
        return ()
    found = offered(ctx.db, ctx.tenant_id, UUID(ctx.actor_id), ids)
    return tuple((str(key), str(label)) for key, label in found)


def _keep_names(ctx: ListContext, item: Resource, values: dict[str, Any]) -> None:
    """Beside each record named from another module, its name as it is now."""
    table: Any = item.model.__table__
    for name, (of, kept) in optional_references(table).items():
        if name not in values or not kept:
            continue
        label = None
        if (value := values[name]) is not None:
            if ctx.audience == OWN:
                found = dict(_named_own(ctx, of, (str(value),)))
            else:
                offered = item.own_asked[name][0].options
                found = dict(offered.named(ctx, [str(value)]))  # type: ignore[union-attr]
            if str(value) not in found:
                raise FieldErrors({name: FIELD_ERROR_WORDS["not_offered"]})
            length = getattr(table.c[kept].type, "length", None)
            label = found[str(value)][:length]
        values[kept] = label


#: The most names of a list offered to someone who is not staff.
_NAMES: Final = 200


def _own_fields(
    model: type[Record], code: str, fields: list[Any]
) -> dict[str, tuple[Any, type]]:
    """The questions for what another audience may give: the fields it changes
    on its own record and those its actions set. Refused at declaration where
    a form of this kind could not write the field, or it links another record."""
    kind = model.__kind__
    table = model.__table__
    assert isinstance(table, sa.Table)
    changed = {name for said in kind.shown for name in said.changes}
    steps = {s.code: s for s in kind.record_actions}
    set_by = {
        name
        for said in kind.shown
        for action_code in said.actions
        for name in steps[action_code].own_sets
    }
    writable = {
        f.column.name for f in fields if f.column.uses and f.column.uses & Use.CHANGE
    }
    private = {name for said in kind.shown for name in said.private}
    for name in sorted(private):
        held = None if name not in table.c else field_of(table.c[name])
        # in no data, so no staff road holds it; withheld, so no history does
        if held is None or held.uses is not None or not is_private(table.c[name]):
            raise ValueError(
                f"{kind.code}: {name!r} is private: a field word without uses=, "
                "on a column the history withholds"
            )
    if refused := sorted(changed - writable - private):
        raise ValueError(f"{kind.code}: no form writes {refused}")
    given = {name for said in kind.shown for name in said.creates}
    out = {}
    for name in sorted(changed | set_by | given):
        held = field_of(table.c[name])
        if held is None:
            raise ValueError(f"{kind.code}: {name!r} is given by a field word")
        if held.of:
            staff = any(
                said.audience == OWN and name in (*said.creates, *said.changes)
                for said in kind.shown
            )
            make = _own_reference if staff else _outside_reference
            out[name] = make(kind, name, held)
            continue
        if held.secret:
            raise ValueError(f"{kind.code}: {name!r} is for staff to give")
        if held.link or held.outside:
            out[name] = _own_link(kind, name, held)
            continue
        expression = getattr(model, name)
        type_, choices = _read_from_column(expression)
        asked = field(
            name,
            expression,
            held.label,
            uses=Use.LIST,
            label_id=f"{table.name}.{name}",
            type=type_,
            **({"choices": choices} if choices else {}),
        ).column
        out[name] = _form_field("own", code, asked, expression)
    for said in kind.shown:
        for action_code in said.actions:
            step = steps[action_code]
            for name, mapped in step.ask:
                # one of what the module suggests, for a person's own record or a
                # customer's; what it offers is that person's to see
                if (
                    isinstance(mapped, Suggested)
                    and said.audience in (OWN, CUSTOMER)
                    and not mapped.many
                ):
                    asked_one = _question(code, step, name, mapped)
                    if out.setdefault(name, asked_one)[0].kind != "select":
                        raise ValueError(f"{kind.code}: {name!r} means two things")
                    continue
                if isinstance(mapped, Suggested) and mapped.seen_only:
                    out[name] = _question(code, step, name, mapped)
                    continue
                if isinstance(mapped, Suggested | HiddenAnswer):
                    raise ValueError(f"{kind.code}: {name!r} is for staff to give")
                if isinstance(mapped, FileAnswer):
                    out[name] = _question(code, step, name, mapped)
                    continue
                held = field_of(mapped.column)
                assert held is not None
                if owner_kind(held) and said.audience != OWN:
                    if name not in out:
                        chosen, wanted = _own_link(kind, name, held)
                        must = name not in step.optional
                        out[name] = replace(chosen, required=must), wanted
                    continue
                if held.outside or held.of or held.secret:
                    raise ValueError(f"{kind.code}: {name!r} is for staff to give")
                asked_one = _question(code, step, name, mapped)
                if out.setdefault(name, asked_one)[0] != asked_one[0]:
                    raise ValueError(f"{kind.code}: {name!r} means two things")
    return out


def for_own_record(ctx: ListContext, asked: Any, record_id: Any) -> Any:
    """A suggested question's box, with the choices for this record."""
    if not isinstance(asked.options, SuggestedOptions):
        return asked
    options = asked.options.for_record(ctx, str(record_id))
    return replace(asked, options=options)


def still_offered(
    ctx: ListContext, model: type[Record], name: str, value: Any, shared: str
) -> bool:
    """Whether the optional reference ``name`` still names a record of
    ``shared``, as this person may choose it: for when a record changes whose
    it is."""
    table: Any = model.__table__
    said = field_of(table.c[name])
    assert said is not None and said.of
    only = dict(said.only)
    if said.shares:
        only[said.shares] = shared
    home = _data_code(model.__kind__).partition(".")[0]
    choices = _Links(_optional_data(said.of), only=only, home=home)
    return bool(choices.named(ctx, [str(value)]))


def own_accounts(ctx: ListContext, item: Resource) -> tuple[tuple[str, str], ...]:
    """``(id, name)`` of the accounts a new record may be for, where the person
    has several; none where there is nothing to choose."""
    kind = item.model.__kind__
    said = next((s for s in kind.shown if s.audience == ctx.audience), None)
    person: Any = signed_in_person(ctx.db)
    if said is None or not said.account or person is None:
        return ()
    table: Any = item.model.__table__
    of_account = owner_kind(field_of(table.c[said.account]))
    owners = kind_named(of_account)
    if owners is None:
        return ()
    source = (
        own_ids(table.c[said.account], person.id)
        if ctx.audience == OWN
        else _accounts(ctx, person.id, said.need_for("create"))
    )
    if source is None:
        return ()
    held = owners[1]
    title = held.c[owners[0].title]
    # one person's accounts often share the name: the number tells them apart
    numbers = [column for column, _ in number_columns(held)][:1]
    rows = ctx.db.execute(
        sa.select(held.c.id, title, *numbers)
        .where(held.c.tenant_id == ctx.tenant_id, held.c.id.in_(source))
        .order_by(title)
    ).all()
    if len(rows) < 2:
        return ()
    code = _linked_data(of_account, field_of(table.c[said.account]))
    if words := _spoken_names(ctx, code, person.id, [row[0] for row in rows]):
        return tuple(
            sorted(
                ((str(row[0]), words.get(row[0], "")) for row in rows),
                key=lambda choice: choice[1],
            )
        )
    return tuple(
        (str(row[0]), " ".join(str(part) for part in row[1:] if part)) for row in rows
    )


def _spoken_names(
    ctx: ListContext, code: str, person_id: UUID, ids: Sequence[UUID]
) -> Mapping[UUID, str]:
    """What the module calls these records of the person's own, where its data
    names them by a computed column (``named_as=``); else nothing."""
    data = next((found for found in installed_datasets() if found.code == code), None)
    if data is None or not data.shown_as:
        return {}
    reader: Any = data.reader
    viewer = Viewer(person_id, ctx.can, ctx.audience, db=ctx.db)
    read = reader.answered[data.shown_as].read
    return read(ctx.db, TenantScope(ctx.tenant_id), list(ids), viewer)


def typed_own(
    ctx: ListContext,
    item: Resource,
    names: Sequence[str],
    given: Mapping[str, str],
    row: Any = None,
    account: tuple[str, Any] | None = None,
) -> dict[str, Any]:
    """What a form posted for ``names``, read as their fields' types. ``row``:
    the record they are put on, where it exists."""
    if extra := sorted(set(given) - set(names)):
        word = FIELD_ERROR_WORDS["not_offered"]
        raise FieldErrors(dict.fromkeys(extra, word))
    values, errors = {}, {}
    for name in names:
        asked, wanted = item.own_asked[name]
        if row is not None:  # what is suggested is suggested for this record
            asked = for_own_record(ctx, asked, row.id)
        clean, error = _check_field(ctx, asked, given.get(name, "").strip(), None)
        column = item.model.__table__.c.get(name)
        said = None if column is None else field_of(column)
        if error is None and said and said.form and clean:
            try:
                clean = CLEANERS[said.form](clean)
            except ValueError:
                error = FieldError(FIELD_ERROR_WORDS["not_offered"], {})
        if error is not None:
            errors[name] = error
        else:
            values[name] = _typed(clean, wanted, asked.kind == "checkbox", ctx)
    if errors:
        raise FieldErrors(errors, given)
    if account is None and row is not None:
        table: Any = item.model.__table__
        account = _account_at(ctx, item.model.__kind__, table, row.id)
    _same_account(ctx, item, account, values)
    return values


def own_version(row: Any) -> str:
    return "" if row.updated_at is None else row.updated_at.isoformat()


def _column_secret(model: type[Record], name: str) -> OwnSecret:
    """The default: the kind's own sealed column."""
    held: Any = model
    said = field_of(held.__table__.c[name])
    assert said is not None
    changed = str(said.changed)

    def is_set(ctx: ListContext, record_id: UUID) -> bool:
        row = ctx.db.get(held, record_id)
        return row is not None and getattr(row, name) is not None

    def put(ctx: ListContext, record_id: UUID, value: str) -> None:
        row: Any = ctx.db.get(held, record_id, with_for_update=True)
        put_secret(row, name, value)
        setattr(row, changed, ctx.now)
        ctx.db.flush()

    return OwnSecret(_word(model.__kind__.code, name, said.label), is_set, put)


def _secrets_given(
    model: type[Record], supplied: Mapping[str, OwnSecret], own_change: bool
) -> dict[str, OwnSecret]:
    """What each hidden value another audience may give is kept by."""
    kind = model.__kind__
    columns = {name for name, _ in _secrets(model)}
    named = {name for said in kind.shown for name in said.secrets}
    if unused := sorted(set(supplied) - named):
        raise ValueError(f"{kind.code}: nobody may give {unused}")
    if missing := sorted(named - set(supplied) - columns):
        raise ValueError(f"{kind.code}: {missing} is no hidden value of it")
    if own_change and (beside := sorted(named - set(supplied))):
        # the module's own command is the one road
        raise ValueError(f"{kind.code}: say how {beside} is kept")
    return {n: supplied.get(n) or _column_secret(model, n) for n in sorted(named)}


#: A tick that was not set, and two boxes that differ.
NOT_AGREED: Final = LocalizedText(
    "kernel.secret.not_agreed", "Tick the box to say you have read it."
)
NOT_THE_SAME: Final = LocalizedText(
    "kernel.secret.not_the_same", "The two entries are not the same."
)


def give_secret(
    ctx: ListContext,
    item: Resource,
    record_id: UUID,
    name: str,
    value: str,
    *,
    again: str = "",
    agreed: bool = False,
) -> None:
    """Someone of another audience gives a new hidden value on their own
    record. Nothing typed keeps what is there."""
    said = _own_said(ctx, item, record_id, lambda s: name in s.secrets)
    assert said is not None
    if not value:
        return
    locked: Any = item.model
    ctx.db.execute(sa.select(locked.id).where(locked.id == record_id).with_for_update())
    lock_named(ctx, item.model, record_id)
    _own_said(ctx, item, record_id, lambda s: name in s.secrets)
    kind: Any = item.model.__kind__
    table = item.model.__table__
    if kind.lifecycle.actions and name in table.c:
        row: Any = ctx.db.get(item.model, record_id)
        status = _as_text(getattr(row, kind.lifecycle.column))
        if not kind.lifecycle.is_open(name, status):
            raise ActionNotFound("change")
    taken = item.own_secrets[name]
    if taken.offered is not None and not taken.offered(ctx, record_id):
        raise ActionNotFound("change")
    if taken.confirm is not None and not agreed:
        raise ConflictError(NOT_AGREED.default)
    if taken.twice and again != value:
        raise ConflictError(NOT_THE_SAME.default)
    if taken.put(ctx, record_id, value) is False:
        return  # nothing changed, so nothing is told
    _tell_written(ctx, item, record_id, name)
    ctx.db.flush()


def _own_said(
    ctx: ListContext, item: Resource, record_id: UUID, opened: Callable[[Any], Any]
) -> Any:
    """The definition's word for this audience, once the person, their right
    and that the record is theirs are all proven; else no such thing."""
    kind = item.model.__kind__
    said = next((s for s in kind.shown if s.audience == ctx.audience), None)
    person: Any = signed_in_person(ctx.db)
    if (
        said is None
        or not opened(said)
        or person is None
        or getattr(person, "audience", None) != ctx.audience
        or str(person.id) != ctx.actor_id
        or not ctx.can(kind.audience_right(ctx.audience, "change"))
    ):
        raise ActionNotFound("change")
    viewer = Viewer(person.id, ctx.can, ctx.audience, db=ctx.db)
    seen = _ids_to_act(
        kind.code, TenantScope(ctx.tenant_id), viewer, said.need_for("change")
    )
    model: Any = item.model
    if seen is None or not ctx.db.scalar(
        sa.select(model.id).where(
            model.tenant_id == ctx.tenant_id,
            model.id == record_id,
            *(model.id.in_(ids) for ids in seen),
        )
    ):
        raise ActionNotFound("change")
    return said


def change_own(
    ctx: ListContext,
    item: Resource,
    record_id: UUID,
    given: Mapping[str, str],
    version: str,
) -> None:
    """Someone of another audience changes their own record: only the fields the
    definition opens for them, under their own right, on a row that is theirs and
    unchanged since they read it. The history is the table's."""
    kind = item.model.__kind__
    said = next((s for s in kind.shown if s.audience == ctx.audience), None)
    person: Any = signed_in_person(ctx.db)
    if (
        said is None
        or not said.changes
        or person is None
        or getattr(person, "audience", None) != ctx.audience
        or str(person.id) != ctx.actor_id
        or not ctx.can(kind.audience_right(ctx.audience, "change"))
    ):
        raise ActionNotFound("change")
    viewer = Viewer(person.id, ctx.can, ctx.audience, db=ctx.db)
    seen = _ids_to_act(
        kind.code, TenantScope(ctx.tenant_id), viewer, said.need_for("change")
    )
    model: Any = item.model
    row = (
        None
        if seen is None
        else ctx.db.scalar(
            sa.select(model)
            .where(
                model.tenant_id == ctx.tenant_id,
                model.id == record_id,
                *(model.id.in_(ids) for ids in seen),
            )
            .with_for_update()
        )
    )
    if row is None:
        raise ActionNotFound("change")
    lock_named(ctx, item.model, record_id)
    if not ctx.db.scalar(
        sa.select(model.id).where(
            model.id == record_id, *(model.id.in_(ids) for ids in seen or ())
        )
    ):
        raise ActionNotFound("change")
    if not said.account and kind.parent:  # a line: while its record takes lines
        _open_parent(ctx, item, getattr(row, kind.parent), said.need_for("change"))
    if version != own_version(row):
        raise RecordChanged("the record changed since it was shown")
    values = typed_own(ctx, item, said.changes, given, row)
    if kind.lifecycle.actions:  # fixed after the first status, on this road too
        status = _as_text(getattr(row, kind.lifecycle.column))
        word = FIELD_ERROR_WORDS["not_offered"]
        if fixed := {
            name: word
            for name, value in values.items()
            if not kind.lifecycle.is_open(name, status) and getattr(row, name) != value
        }:
            raise FieldErrors(fixed, given)
    refuse_missing(missing_needs(ctx, item.model, row, "", values), said.changes)
    assert item.check is not None
    item.check(ctx, record_id, values)
    _keep_names(ctx, item, values)
    if item.changed_by is not None:
        item.changed_by(ctx, record_id, values)
    else:
        for name, value in values.items():
            setattr(row, name, value)
    ctx.db.flush()


def do_own(
    ctx: ListContext,
    item: Resource,
    code: str,
    place: tuple[str, str, str] = ("", "", ""),
    shown: str = "",
) -> None:
    """Carry out one `OwnDo`: under its own right, for the signed-in person
    only, with its line in the history. The caller's transaction saves."""
    kind = item.model.__kind__
    person: Any = signed_in_person(ctx.db)
    each = next((d for d in item.own_do if d.code == code), None)
    if (
        each is None
        or ctx.audience != OWN
        or person is None
        or getattr(person, "audience", None) != ctx.audience
        or str(person.id) != ctx.actor_id
        or not ctx.can(kind.audience_right(ctx.audience, code))
    ):
        raise ActionNotFound(code)
    take_turn(ctx, kind.code, "portal_do")  # one at a time, so once is once
    if each.shows is not None:
        each.run(ctx, shown)
    elif each.place is None:
        each.run(ctx)
    else:  # a place sent where the company asks none is dropped unread
        each.run(ctx, _place(place) if each.place(ctx) else None)
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_party_id=person.id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action=ACTION_EVENT,
        entity_type=kind.code,
        entity_id=ctx.actor_id,
        occurred_at=ctx.now,
        details={"action": code, "audience": ctx.audience},
    )


def _place(given: tuple[str, str, str]) -> Place | None:
    """None when nothing was sent; refused when what was sent is no place."""
    if not any(given):
        return None
    try:
        latitude, longitude, accuracy = (Decimal(text) for text in given)
        if not (abs(latitude) <= 90 and abs(longitude) <= 180 and accuracy >= 0):
            raise InvalidOperation
    except InvalidOperation:  # also "nan", which can't be compared
        raise ActionRefused("not_a_place") from None
    return Place(f"{latitude:.6f}", f"{longitude:.6f}", accuracy)


def own_files_open(
    ctx: ListContext, item: Resource, record_id: UUID, *, lock: bool
) -> None:
    """Refuses unless this person may add or take away files on this record now:
    theirs, shown with ``attaches``, their change right, and still a draft, or
    in a status ``attaches`` names. With ``lock`` the record is held until the
    save ends."""
    kind = item.model.__kind__
    said = next((s for s in kind.shown if s.audience == ctx.audience), None)
    person: Any = signed_in_person(ctx.db)
    if (
        said is None
        or not said.attaches
        or person is None
        or getattr(person, "audience", None) != ctx.audience
        or str(person.id) != ctx.actor_id
        or not ctx.can(kind.audience_right(ctx.audience, "change"))
    ):
        raise ActionNotFound("files")
    viewer = Viewer(person.id, ctx.can, ctx.audience, db=ctx.db)
    seen = _ids_to_act(
        kind.code, TenantScope(ctx.tenant_id), viewer, said.need_for("change")
    )
    model: Any = item.model
    row = None
    if seen is not None:
        query = sa.select(model).where(
            model.tenant_id == ctx.tenant_id,
            model.id == record_id,
            *(model.id.in_(ids) for ids in seen),
        )
        row = ctx.db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise ActionNotFound("files")
    if kind.parent:  # a line: while the record it is on takes such lines
        _open_parent(
            ctx,
            item,
            getattr(row, kind.parent),
            said.need_for("change"),
            lock=lock,
        )
        return
    life = kind.lifecycle
    status = _as_text(getattr(row, life.column)) if life.actions else ""
    named = said.attaches if isinstance(said.attaches, tuple) else ()
    if status not in named if named else not life.is_open("files", status):
        raise ActionRefused("not_open")


def own_files_removable(ctx: ListContext, item: Resource, record_id: UUID) -> bool:
    """Whether what they added may still be taken away. An outsider takes back
    only while the record is at its start: what was sent in stays."""
    if ctx.audience == OWN:
        return True
    life = item.model.__kind__.lifecycle
    row: Any = ctx.db.get(item.model, record_id)
    return bool(
        life.actions
        and row is not None
        and _as_text(getattr(row, life.column)) == life.start
    )


def remove_own(
    ctx: ListContext,
    item: Resource,
    line: Resource,
    line_id: UUID,
    version: str,
) -> None:
    """Someone takes a line of their own record away again, while the record
    takes lines: only who may add one, and the record's history says what it
    held."""
    kind = line.model.__kind__
    said = next((s for s in kind.shown if s.audience == ctx.audience), None)
    person: Any = signed_in_person(ctx.db)
    if (
        said is None
        or not said.creates
        or said.account
        or person is None
        or getattr(person, "audience", None) != ctx.audience
        or str(person.id) != ctx.actor_id
        or not ctx.can(kind.audience_right(ctx.audience, "create"))
    ):
        raise ActionNotFound("remove")
    viewer = Viewer(person.id, ctx.can, ctx.audience, db=ctx.db)
    seen = _ids_to_act(
        kind.code, TenantScope(ctx.tenant_id), viewer, said.need_for("create")
    )
    model: Any = line.model
    found = None
    if seen is not None:
        found = ctx.db.scalar(
            sa.select(getattr(model, kind.parent)).where(
                model.tenant_id == ctx.tenant_id,
                model.id == line_id,
                *(model.id.in_(ids) for ids in seen),
            )
        )
    if found is None:
        raise ActionNotFound("remove")
    # the record is locked before its line
    _open_parent(ctx, line, found, said.need_for("create"))
    row: Any = ctx.db.get(model, line_id, with_for_update=True)
    if row is None or version != own_version(row):
        raise RecordChanged("the record changed since it was shown")
    _release_own_files(ctx, line, line_id)
    head = ctx.db.get(item.model, found)
    _history_of_removed(ctx, item, head, line, row)
    if line.removed_by is None:
        ctx.db.delete(row)
    else:
        line.removed_by(ctx, row)
    ctx.db.flush()


def staff_files_open(
    ctx: ListContext, item: Resource, record_id: UUID, *, lock: bool
) -> None:
    """Refuses unless this person may add or take away files on the record now:
    the kind takes files, they may change the record and see it, and its status
    takes them. With ``lock`` the record is held until the save ends."""
    kind = item.model.__kind__
    if kind.files is None:
        raise ActionNotFound("files")
    row = _staff_record(ctx, item, record_id, lock=lock)
    if kind.files and _as_text(getattr(row, kind.lifecycle.column)) not in kind.files:
        raise ActionRefused("not_applicable")


def _staff_record(
    ctx: ListContext, item: Resource, record_id: UUID, *, lock: bool
) -> Any:
    """The record, for staff who may change it and see it; else not found."""
    kind = item.model.__kind__
    if ctx.audience != STAFF or not ctx.can(kind.change):
        raise ActionNotFound("files")
    viewer = Viewer(UUID(ctx.actor_id), ctx.can, ctx.audience, db=ctx.db)
    seen = _ids_seen(kind.code, TenantScope(ctx.tenant_id), viewer)
    model: Any = item.model
    row = None
    if seen is not None:
        query = sa.select(model).where(
            model.tenant_id == ctx.tenant_id,
            model.id == record_id,
            *(model.id.in_(ids) for ids in seen),
        )
        row = ctx.db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise ActionNotFound("files")
    return row


def file_audiences(kind: Any) -> tuple[str, ...]:
    """Who besides staff a file of this kind of record can be shown to."""
    said = {s.audience for s in kind.shown if s.files and s.audience in OTHERS}
    return tuple(sorted(said))


def _marked(
    ctx: ListContext,
    item: Resource,
    record_id: UUID,
    file_id: UUID,
    audience: str,
    shown: bool,
) -> None:
    road = record_files_road()
    if road is None or road.marks is None or road.mark is None:
        raise ActionNotFound("files")
    held = road.marks(ctx, item.code, record_id)
    if file_id not in held:
        raise ActionNotFound("files")
    after = held[file_id] | {audience} if shown else held[file_id] - {audience}
    road.mark(ctx, item.code, record_id, file_id, frozenset(after))


def mark_staff_file(
    ctx: ListContext,
    item: Resource,
    record_id: UUID,
    file_id: UUID,
    audience: str,
    shown: bool,
) -> None:
    """Show a file added on the record's pages to an audience, or stop. Staff
    who may change the record, in any status; only an audience the kind is
    shown to with files."""
    if audience not in file_audiences(item.model.__kind__):
        raise ActionNotFound("files")
    _staff_record(ctx, item, record_id, lock=True)
    _marked(ctx, item, record_id, file_id, audience, shown)


def own_mark_audiences(ctx: ListContext, item: Resource) -> tuple[str, ...]:
    """Who this outsider may show their own files to now."""
    may = (item.own_marks or {}).get(ctx.audience)
    if may is None:
        return ()
    said = may(ctx)
    return tuple(a for a in file_audiences(item.model.__kind__) if a in said)


def mark_own_file(
    ctx: ListContext,
    item: Resource,
    record_id: UUID,
    file_id: UUID,
    audience: str,
    shown: bool,
) -> None:
    """The same for a file the person added themselves, while their record
    still takes files and the company allows it."""
    road = record_files_road()
    if (
        road is None
        or road.removable is None
        or audience not in own_mark_audiences(ctx, item)
    ):
        raise ActionNotFound("files")
    own_files_open(ctx, item, record_id, lock=True)
    if file_id not in road.removable(ctx, item.code, record_id):
        raise ActionNotFound("files")
    _marked(ctx, item, record_id, file_id, audience, shown)


def files_are_kept(ctx: ListContext, item: Resource, record_id: UUID) -> bool:
    """Whether the record is past the point where a file may be taken off."""
    if item.kept_files is None:
        return False
    model: Any = item.model
    row = ctx.db.get(model, record_id)
    column = model.__kind__.lifecycle.column
    return row is not None and _as_text(getattr(row, column)) in (
        item.kept_files.statuses
    )


def replace_staff_file(
    ctx: ListContext,
    item: Resource,
    record_id: UUID,
    file_id: UUID,
    by_file_id: UUID,
    reason: str,
) -> None:
    """Say of a kept file that another of the record's files replaces it, and
    why. Both stay."""
    road = record_files_road()
    if road is None or road.staff_named is None or item.kept_files is None:
        raise ActionNotFound("files")
    staff_files_open(ctx, item, record_id, lock=True)
    if not files_are_kept(ctx, item, record_id):
        raise ActionRefused("not_applicable")
    held = {one for one, _, _ in road.staff_named(ctx, item.code, record_id)}
    said = item.kept_files.notes(ctx, record_id)
    if not reason.strip():
        raise ConflictError("Say why.", code="blocked")
    if file_id == by_file_id or not {file_id, by_file_id} <= held:
        raise ConflictError("Choose another file of this record.", code="blocked")
    if file_id in said:
        raise ConflictError("That file is already replaced.", code="blocked")
    item.kept_files.replaced(ctx, record_id, file_id, by_file_id, reason.strip())
    replaced: Any = SimpleNamespace(code="file_replaced", how=ActionKind.CHANGE)
    spec = item.kind.declared.spec.code
    _record_line(ctx, spec, replaced, str(record_id), str(file_id))


def add_staff_file(
    ctx: ListContext, item: Resource, record_id: UUID, chunks: Iterable[bytes]
) -> None:
    road = record_files_road()
    if road is None or road.staff_add is None:
        raise ActionNotFound("files")
    theirs = partial(_still_open, ctx, item, record_id)
    theirs(False)
    file_id = road.staff_add(ctx, item.code, record_id, chunks, theirs)
    _files_changed(ctx, item, record_id, file_id, added=True)


def keep_staff_file(
    ctx: ListContext, item: Resource, record_id: UUID, content: bytes, name: str
) -> None:
    """A file the program made, on the record, by the same rules as one added
    by hand: the person may change and see it, and its status takes files."""
    road = record_files_road()
    if road is None or road.keep is None:
        raise ActionNotFound("files")
    theirs = partial(_still_open, ctx, item, record_id)
    theirs(False)
    file_id = road.keep(ctx, item.code, record_id, content, name, theirs)
    _files_changed(ctx, item, record_id, file_id, added=True)


def remove_staff_file(
    ctx: ListContext, item: Resource, record_id: UUID, file_id: UUID
) -> None:
    road = record_files_road()
    if road is None or road.staff_remove is None:
        raise ActionNotFound("files")
    theirs = partial(_still_open, ctx, item, record_id)
    theirs(True)
    # refused before anything is let go: a refusal page keeps what was done
    if files_are_kept(ctx, item, record_id):
        raise ActionRefused("not_applicable")
    road.staff_remove(ctx, item.code, record_id, file_id, theirs)
    _files_changed(ctx, item, record_id, file_id, added=False)


def _still_open(ctx: ListContext, item: Resource, record_id: UUID, lock: bool) -> None:
    staff_files_open(ctx, item, record_id, lock=lock)


def _files_changed(
    ctx: ListContext, item: Resource, record_id: UUID, file_id: UUID, *, added: bool
) -> None:
    """The module told in the same save, and the record's history says who."""
    if item.files_told is not None:
        item.files_told(ctx, record_id, file_id, added)
    said: Any = SimpleNamespace(
        code="file_added" if added else "file_removed", how=ActionKind.CHANGE
    )
    spec = item.kind.declared.spec.code
    _record_line(ctx, spec, said, str(record_id), str(file_id))


def tell_own_file(
    ctx: ListContext, item: Resource, record_id: UUID, file_id: UUID, *, added: bool
) -> None:
    if item.own_files_told is not None:
        item.own_files_told(ctx, record_id, file_id, added)


def _release_own_files(ctx: ListContext, line: Resource, line_id: UUID) -> None:
    """A removed line keeps no file: each is taken off, whoever added it, and
    the module told."""
    road = record_files_road()
    kind = line.model.__kind__
    if road is None or road.release_all is None:
        return
    if not any(said.attaches for said in kind.shown):
        return
    for file_id in road.release_all(ctx, line.code, line_id):
        tell_own_file(ctx, line, line_id, file_id, added=False)


def _open_parent(
    ctx: ListContext,
    item: Resource,
    parent: UUID | None,
    need: str | None,
    *,
    lock: bool = True,
) -> UUID:
    """The record a new line goes on: one this person sees, of this
    organisation, locked, and in a status that takes such lines."""
    kind = item.model.__kind__
    above = kind_named(_parent_kind(item.model))
    if parent is None or above is None:
        raise ActionNotFound("create")
    viewer = Viewer(UUID(ctx.actor_id), ctx.can, ctx.audience, db=ctx.db)
    seen = _ids_to_act(above[0].code, TenantScope(ctx.tenant_id), viewer, need)
    table = above[1]
    column = above[0].lifecycle.column if above[0].lifecycle.actions else None
    row = None
    if seen is not None:
        query = sa.select(table.c.id, *([table.c[column]] if column else ())).where(
            table.c.tenant_id == ctx.tenant_id,
            table.c.id == parent,
            *(table.c.id.in_(ids) for ids in seen),
        )
        row = ctx.db.execute(query.with_for_update() if lock else query).one_or_none()
    if row is None:
        raise ActionNotFound("create")
    said = next((w for w in above[0].shown if w.audience == ctx.audience), None)
    if said is not None and said.through is not None:
        # the naming rows too: none ends before the line is saved
        link = table.c[said.through.column]
        value = ctx.db.scalar(sa.select(link).where(table.c.id == parent))
        _lock_rows(ctx, said.through, lambda _: value)
        if not ctx.db.scalar(
            sa.select(table.c.id).where(
                table.c.id == parent, *(table.c.id.in_(ids) for ids in seen or ())
            )
        ):
            raise ActionNotFound("create")
    if column and not above[0].lifecycle.lines_open(kind.code, _as_text(row[1])):
        raise ActionRefused("not_open")
    return parent


def refuse_missing(
    found: Sequence[Missing], boxes: Collection[str] | None = None
) -> None:
    """A save that lacks something: said at the fields, or as one refusal.

    ``boxes``: the form of someone who is not staff. They are asked only what it
    has; the rest goes on and the record stands as incomplete."""
    if boxes is not None:
        found = [one for one in found if set(one.names) & set(boxes)]
    if not found:
        return
    errors = {
        name: FieldError(FIELD_ERROR_WORDS["needed"], {"what": one.sentence})
        for one in found
        for name in one.names
        if not is_count(name) and (boxes is None or name in boxes)
    }
    if not errors:
        raise Incomplete(found)
    raise FieldErrors(errors)


def create_own(
    ctx: ListContext,
    item: Resource,
    given: Mapping[str, str],
    token: str,
    parent: UUID | None = None,
    account: UUID | None = None,
) -> UUID:
    """Someone of another audience sends a new record: only the fields the
    definition lets them give, under their own right, so many per hour. Whose it
    is comes from the app's sign-in, never from the form. A form posted twice
    makes one record."""
    kind = item.model.__kind__
    said = next((s for s in kind.shown if s.audience == ctx.audience), None)
    person: Any = signed_in_person(ctx.db)
    if (
        said is None
        or not said.creates
        or item.sent_by is None
        or (item.sends_when is not None and not item.sends_when(ctx))
        or not token
        or person is None
        or getattr(person, "audience", None) != ctx.audience
        or str(person.id) != ctx.actor_id
        or not ctx.can(kind.audience_right(ctx.audience, "create"))
    ):
        raise ActionNotFound("create")
    owner: dict[str, Any] = {}
    if said.account:
        table = item.model.__table__
        assert isinstance(table, sa.Table)
        column = table.c[said.account]
        held = field_of(column)
        name = owner_kind(held)
        owners = kind_named(name) if name else None
        if ctx.audience == OWN and owners is None and _holds_party(column):
            if parent is not None:
                raise ActionNotFound("create")
            owner[said.account] = person.id
    if said.account and not owner:
        source = (
            own_ids(table.c[said.account], person.id)
            if ctx.audience == OWN
            else _accounts(ctx, person.id, said.need_for("create"))
        )
        if parent is not None or owners is None or source is None:
            raise ActionNotFound("create")
        # the person's accounts of the kind that owns these records: the only
        # one, or the one they named, looked for among theirs
        theirs = sa.select(owners[1].c.id).where(
            owners[1].c.tenant_id == ctx.tenant_id, owners[1].c.id.in_(source)
        )
        if account is not None:
            theirs = theirs.where(owners[1].c.id == account)
        found = ctx.db.scalars(theirs.limit(2)).all()
        if len(found) > 1:
            raise FieldErrors({"for_account": FIELD_ERROR_WORDS["required"]})
        if not found:
            raise ActionNotFound("create")
        owner[said.account] = found[0]
    elif not said.account:  # a line: on their own record, while it takes lines
        owner[kind.parent] = _open_parent(ctx, item, parent, said.need_for("create"))
    record_id = uuid5(
        NAMESPACE_OID, f"{ctx.tenant_id}:{person.id}:{token}:{parent or ''}"
    )
    hourly = int(resolve(ctx.db, PORTAL_SEND_LIMIT, tenant_id=ctx.tenant_id))
    take_turn(ctx, kind.code, "portal_create")
    model: Any = item.model
    if ctx.db.get(model, record_id) is not None:
        return record_id
    refuse_over_limit(ctx, kind.code, "portal_create", hourly, timedelta(hours=1))
    mine = None
    if said.account:
        table_: Any = item.model.__table__
        mine = _whose_kind(field_of(table_.c[said.account])), owner[said.account]
    elif kind.parent:  # a line: whose the record it goes on is
        above = kind_named(_parent_kind(item.model))
        if above is not None:
            mine = _account_at(ctx, *above, parent)
    values = typed_own(ctx, item, said.creates, given, account=mine)
    refuse_missing(
        missing_needs(ctx, item.model, None, "", {**values, **owner}),
        said.creates,
    )
    _keep_names(ctx, item, values)
    values.update(owner)
    made = item.sent_by(ctx, record_id, values) or record_id
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_party_id=person.id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action=ACTION_EVENT,
        entity_type=kind.code,
        entity_id=str(made),
        occurred_at=ctx.now,
        details={"action": "portal_create", "audience": ctx.audience},
    )
    return made


def _fields(
    model: type[Record],
    code: str,
    forms: bool = True,
    changes: bool = True,
    form_only: Sequence[str] = (),
) -> tuple[list[Any], list[QueryFilter]]:
    table = model.__table__
    assert isinstance(table, sa.Table)
    kind = model.__kind__
    fields = [field("id", model.id, "Id")]
    searched, filters = [], []
    for column in table.columns:
        said = field_of(column)
        if said is None or said.uses is None:
            continue
        name = column.name
        uses = said.uses
        if name in form_only:  # asked and filtered on, read out nowhere
            uses &= ~(Use.LIST | Use.PAGE | Use.PICK | Use.SORT)
        elif not uses & Use.LIST:  # shown on the record's page, on demand in a list
            uses |= Use.PICK
        if said.fixed:
            uses &= ~Use.CHANGE
        if not changes:
            uses &= ~Use.CHANGE
        if not forms:
            uses &= ~(Use.CREATE | Use.CHANGE)
        if said.switches or name in _by_hand_only(model):
            uses &= ~(Use.CREATE | Use.CHANGE)
        if name == kind.title:
            uses |= Use.SORT
        if said.right:
            if _given_to(kind, name):
                raise ValueError(f"{code}.{name}: nobody outside holds its right")
            uses &= ~(Use.SEARCH | Use.SORT)
        options: dict[str, Any] = {
            "to": _given_to(kind, name),
            "uses": uses,
            "label_id": f"{table.name}.{name}",
            "least": said.least,
            "most": said.most,
        }
        expression = getattr(model, name)
        if said.right:
            options["permission"] = options["change_permission"] = said.right
        target = said.link or (said.outside.kind if said.outside else "")
        if said.of:
            options["record"] = _optional_data(said.of)
        elif target:
            options["record"] = _linked_data(target, said)
        else:
            type_, choices = _read_from_column(expression)
            if said.choices and not choices:  # a choice on a text column
                type_ = ColumnType.CHOICE
                choices = tuple(
                    (
                        value,
                        _word(
                            code,
                            f"{name}.{value}",
                            value.replace("_", " ").capitalize(),
                        ),
                    )
                    for value in said.choices
                )
            if said.currency:
                type_ = ColumnType.MONEY
            if type_ is ColumnType.BOOLEAN:
                choices = (
                    ("true", _word(code, "yes", "Yes")),
                    ("false", _word(code, "no", "No")),
                )
            options["type"] = type_
            if choices:
                options["choices"] = choices
        fields.append(field(name, expression, said.label, **options))
        if uses & Use.SEARCH:
            searched.append(name)
        if uses & Use.FILTER:
            filters.append(equals(_filter_name(name), name))
    for name, said in _secrets(model):
        fields.append(
            presence(
                f"{said.changed}_is_set",
                getattr(model, name),
                said.label,
                (
                    ("true", _word(code, "secret_set", "Set")),
                    ("false", _word(code, "secret_not_set", "Not set")),
                ),
                label_id=f"{table.name}.{name}",
            )
        )
    if searched:
        filters.insert(0, search("q", *searched))
    return fields, filters


def _filter_name(name: str) -> str:
    """A field's filter in the address: its own name, but where the page itself
    uses that word (a column ``page``, ``sort`` or ``view``)."""
    return f"{name}_is" if name in PAGE_STATE else name


def _filtered(one: QueryField) -> bool:
    return bool(one.column.uses and one.column.uses & Use.FILTER)


def _answered(code: str, one: QueryComputed, kind: Any) -> QueryComputed:
    """A computed column as a kind's: on the list and the file unless it says
    otherwise, sorted and filtered where it has an expression."""
    column = one.column
    uses = column.uses or (Use.LIST | Use.FILE)
    if one.order is not None:
        uses |= Use.SORT | Use.FILTER
    label_id = column.label_id or f"{code}.{column.name}"
    return replace(
        one,
        column=replace(
            column, uses=uses, label_id=label_id, to=_given_to(kind, column.name)
        ),
    )


def _formed(model: Any, said: Mapping[str, AskedOf] | None) -> dict[str, AskedOf]:
    """``asked_forms=``, checked: staff, or an outsider who is shown the kind,
    and statuses of its own."""
    kind = model.__kind__
    asked_of = {s.audience for s in kind.shown} - {STAFF, OWN} | {STAFF}
    for audience, asked in (said or {}).items():
        if audience not in asked_of or not asked.statuses:
            raise KindError(f"{kind.code}: {audience!r} is asked nothing here")
        if not kind.lifecycle.actions:
            raise KindError(f"{kind.code}: asked_forms= names statuses")
    return dict(said or {})


def _trail_section(code: str) -> EntriesSection:
    """Who changed this record; there only where the history is composed."""
    return EntriesSection(
        "trail",
        RECORD_TRAIL,
        partial(record_trail, code),
        read=TRAIL_RIGHT,
        position=1000,
        needs_module="audit_history",
    )


def _papered(
    model: Any,
    papers: Sequence[Paper],
    own_actions: Sequence[Action],
    own_do: Sequence[OwnDo],
) -> tuple[Paper, ...]:
    """``papers=``, checked: each has its own word, and is taken only by who is
    shown the kind."""
    kind = model.__kind__
    words = [
        "",
        "change",
        "create",
        "name",
        *(one.code for one in own_actions),
        *(one.code for one in own_do),
        *(one.code for one in kind.record_actions),
    ]
    for paper in papers:
        if words.count(paper.code) != int(paper.staff):
            raise KindError(f"{kind.code}: {paper.code!r} is taken")
        if paper.ask and paper.staff:
            raise KindError(f"{kind.code}.{paper.code}: asks, so outsiders only")
        unseen = set(paper.audiences) - {s.audience for s in kind.shown}
        if unseen:
            raise KindError(f"{kind.code}.{paper.code}: not shown to {sorted(unseen)}")
    return tuple(papers)


def _figured(model: Any, said: Mapping[str, Any] | None) -> dict[str, Any]:
    """``outside_figures=``, checked: each audience has accounts of this kind."""
    kind = model.__kind__
    accounted = {
        s.audience for s in kind.shown if s.account and s.audience not in (STAFF, OWN)
    }
    if unknown := sorted(set(said or {}) - accounted):
        raise KindError(f"{kind.code}: no accounts for the figures of {unknown}")
    return dict(said or {})


def _accounts(ctx: ListContext, person_id: UUID, need: str | None) -> Any:
    """``accounts_of``, with the company's day where the audience asks for it."""
    day = None
    if dated_accounts(ctx.audience):
        zone = company_zone(ctx.db, ctx.tenant_id)
        day = datetime.now(UTC).astimezone(zone).date()
    return accounts_of(ctx.audience, person_id, need, day)


def _outsiders(model: Any, said: Mapping[str, Any] | None, what: str) -> dict[str, Any]:
    """``said``, checked: the kind is shown to each audience it names."""
    kind = model.__kind__
    shown = {s.audience for s in kind.shown if s.audience not in (STAFF, OWN)}
    if unknown := sorted(set(said or {}) - shown):
        raise KindError(f"{kind.code}: {what} names {unknown}, not shown to them")
    return dict(said or {})


def outside_figures(ctx: ListContext, item: Resource) -> OwnDetail:
    """The signed-in outsider's figures for this kind; none where none are
    declared, the module isn't loaded or their accounts can't be established."""
    works = (item.outside_figures or {}).get(ctx.audience)
    person: Any = signed_in_person(ctx.db)
    if (
        works is None
        or person is None
        or getattr(person, "audience", None) != ctx.audience
        or str(person.id) != ctx.actor_id
        or not ctx.can(item.model.__kind__.audience_right(ctx.audience))
    ):
        return OwnDetail()
    accounts = _accounts(ctx, person.id, None)
    return OwnDetail() if accounts is None else works(ctx, accounts)


def _decided_elsewhere(model: Any, said: Mapping[str, Any] | None) -> dict[str, Any]:
    """``others_decide=``, checked: it names actions that decide."""
    kind = model.__kind__
    decides = [a for a in kind.lifecycle.actions if a.decides]
    if decides and not set.intersection(*(set(a.from_states) for a in decides)):
        raise KindError(f"{kind.code}: its deciding actions share no status")
    if unknown := sorted(set(said or {}) - {a.code for a in decides}):
        raise KindError(f"{kind.code}: others_decide {unknown} decides nothing")
    return dict(said or {})


def _offered_while(
    asked: Mapping[str, tuple[Any, type]],
    when: Mapping[str, Callable[[ListContext], bool]],
) -> Mapping[str, tuple[Any, type]]:
    if unknown := sorted(set(when) - set(asked)):
        raise ValueError(f"own_when names what nobody else gives: {unknown}")
    out = dict(asked)
    for name, check in when.items():
        field, wanted = out[name]
        out[name] = replace(field, options=_While(field.options, check)), wanted
    return out


def _linked_from(
    table: sa.Table, linked: Sequence[LinkedActions]
) -> tuple[LinkedActions, ...]:
    for said in linked:
        held = None if said.field not in table.c else field_of(table.c[said.field])
        if held is None or not (held.of or held.link or held.outside):
            raise ValueError(f"own_linked: {said.field!r} links no record")
    return tuple(linked)


def resource(
    model: type[Record],
    *,
    lines: Sequence[Resource] = (),
    create: OwnCreate | None = None,
    create_writes: Sequence[type[Base]] = (),
    creates_when: Callable[[ListContext], bool] | None = None,
    change: OwnChange | None = None,
    changes: bool = True,
    ask: Sequence[ActionField] = (),
    refusals: Sequence[LocalizedText] = (),
    sees_all: str | None = None,
    sees_all_recorded: str = "",
    own: Callable[[Viewer], Any] | None = None,
    barred: Callable[[Viewer], Any] | None = None,
    elsewhere: Any = None,
    barred_why: Callable[[Any, UUID], LocalizedText | None] | None = None,
    actions: Sequence[Action] = (),
    sections: Sequence[Section] = (),
    panels: Sequence[str] = (),
    tabs: Sequence[str | TabSpec] = (),
    filter_words: Sequence[FilterSpec] = (),
    saved_filters: Sequence[QueryFilter] = (),
    computed: Sequence[QueryComputed] = (),
    named_as: str = "",
    named_search: Callable[[UUID, str], Any] | None = None,
    subtitle: str | None = None,
    badges: Sequence[str] = (),
    search: SearchFn | None = None,
    order: Sequence[OrderBy] = (),
    extra_fields: Sequence[QueryField] = (),
    own_secrets: Mapping[str, OwnSecret] | None = None,
    sent_by: OwnCreate | None = None,
    sends_when: Callable[[ListContext], bool] | None = None,
    removed_by: Callable[[ListContext, Any], None] | None = None,
    others_decide: (Mapping[str, Callable[[Session, UUID, UUID], Any]] | None) = None,
    taken_back: TakenBack | None = None,
    whole_file: WholeFile | None = None,
    file_asks: Sequence[ActionField] = (),
    file_notes: Sequence[LocalizedText] = (),
    own_do: Sequence[OwnDo] = (),
    own_figures: OwnFigures | None = None,
    own_record: OwnRecord | None = None,
    outside_figures: Mapping[str, OutsideFigures] | None = None,
    outside_record: Mapping[str, OwnRecord] | None = None,
    own_marks: (Mapping[str, Callable[[ListContext], frozenset[str]]] | None) = None,
    papers: Sequence[Paper] = (),
    asked_forms: Mapping[str, AskedOf] | None = None,
    own_files_told: Callable[[ListContext, UUID, UUID, bool], None] | None = None,
    files_told: Callable[[ListContext, UUID, UUID, bool], None] | None = None,
    kept_files: KeptFiles | None = None,
    secret_written: Callable[[ListContext, UUID, str], None] | None = None,
    cards: Sequence[Figure] = (),
    own_when: Mapping[str, Callable[[ListContext], bool]] | None = None,
    opened: Callable[[ListContext, UUID], None] | None = None,
    own_picks: Mapping[str, OwnPick] | None = None,
    own_linked: Sequence[LinkedActions] = (),
    asks_rights: Callable[[], Iterable[str]] | None = None,
    show_guard: ShowGuard | None = None,
    file_rights: Callable[[Session, UUID, UUID], Iterable[str]] | None = None,
    check: Callable[[ListContext, UUID, Mapping[str, Any]], None] | None = None,
    always_off: bool = False,
    form_only: Sequence[str] = (),
) -> Resource:
    """The declarations of ``model``'s kind. ``lines`` are the resources of its
    numbered line kinds. Actions run through `record_actions.carry_out`; what
    books or undoes is wired by the module with ``actions_of``, and an action
    nobody wired is refused. What can't be made is refused.

    ``create_writes`` names every model ``create`` writes, where another record's
    action makes one and shows it first.

    ``create`` and ``change`` are the module's own command, where making or
    changing a record is more than filling its row (for a kind that holds money,
    its money command). Page, API and import use it and nothing beside it, after
    the same checks: ``create(ctx, record_id, values)`` makes the record under
    that id, or returns the id it used; ``change(ctx, record_id, values)``.
    ``changes=False``: a record is made by the form and never changed by one (a
    check that was run, an answer that was given).

    ``form_only`` names columns a form asks and a filter takes that no list or
    record page reads out, where the module answers its own column in their
    place (an end that may still be open).

    ``ask`` is what ``create`` needs that is no column of the table (a new
    person's first and last name): asked by the page, the API and an import
    alike and handed to ``create`` among its values. ``refusals`` are the words
    the module's own command may refuse with.

    ``actions`` are the module's other things to do to one record that are no
    status step (take, assign, reply, note), each made with
    `record_kind.action`: its asked fields, its right and the module's own
    command. Page, list, API and bulk carry them as they do the steps.

    ``sections`` are the blocks of the record's page beside its facts
    (`records.EntriesSection` for a dated list such as a conversation, files or
    links, each with its own ``read`` right; ``add=`` names the actions drawn in
    its head; `records.FactsSection` for more facts). ``panels`` are other kinds
    drawn in place. Related lists are a module's `records.RelationSpec` of this
    kind and need nothing here.

    ``tabs`` are saved sets of filter values. ``saved_filters`` are filters that
    are not one field (`dataset_query.one_of`: a fixed list of values, each a
    condition over declared fields), and ``filter_words`` gives words and choices
    to a filter. A field marked for filtering needs none: on an id field the value
    ``me`` is the person asking.

    ``computed`` are read-only columns the module answers for a page of records
    at once (`dataset_query.computed`): on the list, the record page, the file
    and the API, never on a form or an import. ``named_as`` is the one of them
    that names a record to a person (chips, boxes, the record's heading), where
    the kind's title is a stored column nobody should have to read.
    ``named_search(tenant_id, words)`` finds such records in a box by what that
    column says (`dataset_query.query_dataset`).

    ``subtitle``, ``badges`` and ``search`` are the record page's
    (`records.RecordSpec`). ``order`` is the list's first order, where it is not
    by the title. ``extra_fields`` are columns the definition cannot say (the id
    of a person, to filter on).


    ``cards`` are figures above the list, such as a total (`lists.figure`);
    another audience is shown the totals only.

    ``sees_all_recorded`` names an audit action: records only ``sees_all``
    showed are written under it, with their ids, on every road that reads rows.

    ``sees_all`` with ``own``: whoever lacks that right sees of the records only
    the ones the condition ``own(viewer)`` picks, on every road. ``barred``
    picks what a person of the staff sees at all, whatever rights they hold
    (someone with a stake in a record). ``barred_why(ctx, record_id)`` is the
    one sentence the record's page says to such a person in place of the
    record, or ``None``.

    ``file_asks`` are questions only a file answers, on a record or a line: no
    form or API call has them. The head record's ``whole_file`` takes them out
    of what is saved; one it leaves in is refused as no field.

    ``file_notes`` are sentences shown where a file of these records is loaded.

    ``check(ctx, record_id, values)`` is the module's own refusal, asked after
    the field rules wherever a person changes the record: the forms, the API, an
    import, the portal, and "Switch on" and "Switch off", which give it the
    switch alone. ``always_off``: switching this record off asks neither it nor
    a need, because taking it out of use must always be possible. A declared
    action's ``sets`` asks ``check`` too, unless the action is ``even_off``, a
    reversal or an ending."""
    if named_as and named_as not in {one.column.name for one in computed}:
        raise ValueError(f"{model.__kind__.code}: named_as= names a computed column")
    if (sees_all is None) != (own is None):
        raise ValueError("say sees_all and own together")
    if ask and create is None:
        raise ValueError("ask= is what the module's own create= needs")
    if change is not None and not changes:
        raise ValueError("changes=False leaves no change form for change=")
    if model.__kind__.written_by:
        if create is not None or change is not None or sent_by is not None:
            raise ValueError(
                f"{model.__kind__.code}: written by a command: no create= or change="
            )
        changes = False
    asked_of_it, own_words = tuple(ask), tuple(refusals)
    first = tuple(order)
    own_actions = (
        *actions,
        *(_paper_action(paper) for paper in papers if paper.staff),
    )
    kind = model.__kind__
    table = model.__table__
    assert isinstance(table, sa.Table)
    refuse_unlisted(table)
    if kind.extends:
        raise ValueError(f"{kind.code}: a block of fields is declared with block()")
    steps = kind.lifecycle.actions
    guarded = restricted_columns(table)
    if shown := [n for n in (subtitle or "", *badges) if n in guarded]:
        raise ValueError(f"{kind.code}: {shown} ask a right and head the record")
    for name, said in _secrets(model):
        stamp = field_of(table.c[said.changed])
        if stamp is None or stamp.uses is None:
            # the record's version is what refuses a second save
            raise ValueError(f"{kind.code}.{said.changed}: list the changed field")
        if said.show in (kind.read, kind.change):
            raise ValueError(f"{kind.code}.{name}: showing it has a right of its own")
    for line in lines:
        said = line.model.__kind__
        if not said.numbered or said.also or _parent_kind(line.model) != kind.code:
            raise ValueError(f"{said.code} is no numbered line of {kind.code}")
    code = _data_code(kind)
    module = _code_of(code)
    rules = rules_of(table)
    forms = rules is None or rules.forms
    fields, filters = _fields(model, code, forms, changes, form_only)
    ordered = [kind.title]
    lines_of = None
    if kind.numbered:  # a file of the record takes these along
        found = kind_named(seen_through(table)[0][1])
        assert found is not None
        for name in (kind.parent, kind.line):
            if name not in [f.column.name for f in fields]:
                held = field_of(table.c[name])
                assert held is not None
                fields.append(
                    field(
                        name,
                        getattr(model, name),
                        held.label,
                        uses=Use.PICK | Use.FILE,
                        label_id=f"{table.name}.{name}",
                        to=_given_to(kind, name),
                    )
                )
        ordered = [kind.parent, kind.line, "id"]
        lines_of = LinesOf(_data_code(found[0]), kind.parent)
    if kind.must:
        saved_filters = (
            *saved_filters,
            asked_by(_LACKING, _lacking(model), reads=True),
        )
        filter_words = (
            *filter_words,
            FilterSpec(
                _LACKING,
                _word(code, _LACKING, "Still missing"),
                options=(("yes", _word(code, f"{_LACKING}.yes", "Yes")),),
            ),
        )
    names = [f.column.name for f in fields]
    switch = next(
        (c.name for c in table.columns if (s := field_of(c)) and s.switches), None
    )
    offered = [] if switch is None else [getattr(model, switch).is_(True)]
    offered += [
        not_yet_ended(getattr(model, c.name))
        for c in table.columns
        if (s := field_of(c)) and s.ends
    ]
    offered += offered_when(model, kind)
    money = {
        c.name: s.currency
        for c in table.columns
        if (s := field_of(c)) and s.currency and c.name in names
    }
    data = query_dataset(
        code=code,
        label=kind.plural,
        permission=kind.read,
        model=model,
        organisation=model.tenant_id,
        key="id",
        sees_all=sees_all,
        sees_all_recorded=sees_all_recorded,
        own=own,
        barred=barred,
        elsewhere=elsewhere,
        every_reader_sees_all=sees_all is None,
        fields=(*fields, *extra_fields),
        filters=(
            *filters,
            *(
                equals(_filter_name(f.column.name), f.column.name)
                for f in extra_fields
                if _filtered(f)
            ),
            *saved_filters,
        ),
        order=tuple(first) or tuple(asc(name) for name in ordered),
        title=(kind.title,),
        shown_as=named_as,
        named_search=named_search,
        currencies=money,
        offered=sa.and_(*offered) if offered else None,
        export_permission=kind.export_right or None,
        lines_of=lines_of,
        row_right=_row_right(model),
        shown_to=_shown_to(model, fields, [one.column.name for one in computed]),
        computed=tuple(_answered(code, one, kind) for one in computed),
    )
    if kind.never_out:
        if given := [
            word
            for word, value in (
                ("papers", papers),
                ("kept_files", kept_files),
                ("cards", cards),
                ("outside_figures", outside_figures),
                ("asked_forms", asked_forms),
            )
            if value
        ]:
            raise ValueError(f"{kind.code}: never_out records have no {given}")
        data = replace(
            data,
            never_out=True,
            # no list of them on another record's page
            columns=tuple(replace(c, panel=None) for c in data.columns),
        )

    unique = _unique_fields(table)
    lower = kind.name.lower()
    taken = {
        name: _word(
            code,
            f"{name}.taken",
            f"There is already a {lower} with this {_label(table, name).lower()}",
        )
        for name in unique
    }
    gone = _word(code, "gone", "This record was not found")
    #: phone and e-mail fields: how each is cleaned and what is said if it can't be
    written = {
        column.name: (
            said.form,
            _word(
                code,
                f"{column.name}.invalid",
                "Enter a phone number, starting with + and the country code"
                if said.form == "phone"
                else "Enter an email address",
            ),
        )
        for column in table.columns
        if (said := field_of(column)) and said.form
    }
    invalid = tuple(word for _, word in written.values())
    locked = _word(code, "locked", "The lines are locked")
    not_now = _word(code, "not_now", "This is not possible now")
    fixed_now = _word(code, "fixed_now", "This can no longer be changed")
    #: column -> (parent kind, its read right)
    parents = {
        column: (parent, kind_named(parent)[0].read)  # type: ignore[index]
        for column, parent in seen_through(table)
    }
    life = kind.lifecycle

    def mine(ctx: ListContext, record_id: UUID) -> Record:
        row = ctx.db.get(model, record_id)
        if row is None or row.tenant_id != ctx.tenant_id:
            raise ActionRefused(gone)
        return row

    owner_check = check

    def check(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        errors = {}
        values = dict(values)
        for name, (form_of, word) in written.items():
            if values.get(name):
                try:  # compared, as stored, in the one cleaned form
                    values[name] = CLEANERS[form_of](values[name])
                    if form_of == "phone":
                        values[name] = with_country(ctx.db, ctx.tenant_id, values[name])
                except ValueError:
                    errors[name] = word
                    del values[name]
        for name in unique:
            if values.get(name) is None:
                continue
            other = ctx.db.scalar(
                sa.select(model.id).where(
                    model.tenant_id == ctx.tenant_id,
                    getattr(model, name) == values[name],
                    model.id != record_id,
                )
            )
            if other is not None:
                errors[name] = taken[name]
        if errors:
            raise FieldErrors(errors)
        if owner_check is not None:
            owner_check(ctx, record_id, values)

    def check_parents(ctx: ListContext, values: Mapping[str, Any]) -> None:
        errors = {
            name: FIELD_ERROR_WORDS["not_found"]
            for name, (parent, _) in parents.items()
            if values.get(name) is not None and not _may_see(ctx, parent, values[name])
        }
        if errors:
            raise FieldErrors(errors)

    def check_open(ctx: ListContext, parent_id: UUID | None) -> None:
        """A line changes only while its record is in the first status."""
        if not (kind.numbered and parent_id):
            return
        above, table_above = kind_named(parents[kind.parent][0])  # type: ignore[misc]
        if not above.lifecycle.actions:
            return
        held = ctx.db.scalar(
            sa.select(table_above.c[above.lifecycle.column])
            .where(table_above.c.id == parent_id)
            .with_for_update()
        )
        if not above.lifecycle.lines_open(kind.code, _as_text(held)):
            raise ActionRefused(locked)

    own_create, own_change = create, change
    optional = {
        name: (_optional_data(of), kept)
        for name, (of, kept) in optional_references(table).items()
    }

    def check_optional(
        ctx: ListContext, values: dict[str, Any], row: Record | None
    ) -> None:
        """Each optional reference newly given is looked up again, on every
        road: there, this organisation's, readable and not closed."""
        for name, (data_code, kept) in optional.items():
            value = values.get(name)
            if value is None:
                continue
            if row is not None and getattr(row, name) == value:
                if kept in values:
                    values[kept] = getattr(row, kept)
                continue
            only = {}
            if said := field_of(table.c[name]):
                only = dict(said.only)
                if said.shares:
                    # the record's own value, or what the question that fills
                    # it was answered ("customer" for ``customer_id``)
                    held = values.get(said.shares) or values.get(
                        said.shares.removesuffix("_id")
                    )
                    held = held or (None if row is None else getattr(row, said.shares))
                    if held:
                        only[said.shares] = str(held)
            home = code.partition(".")[0]
            found = _Links(data_code, only=only, home=home).named(ctx, [str(value)])
            if not found:
                raise FieldErrors({name: FIELD_ERROR_WORDS["not_found"]})
            if kept:
                length = getattr(table.c[kept].type, "length", None)
                values[kept] = found[0][1][:length]

    narrowed = {
        column.name: said
        for column in table.columns
        if (said := field_of(column)) and said.only and not said.of
    }

    def check_only(
        ctx: ListContext, values: Mapping[str, Any], row: Record | None
    ) -> None:
        """A link newly given is one of those that may be chosen."""
        for name, said in narrowed.items():
            value = values.get(name)
            if value is None or (row is not None and getattr(row, name) == value):
                continue
            target = said.link or said.outside.kind  # type: ignore[union-attr]
            choices = _Links(
                _linked_data(target, said),
                only=dict(said.only),
                home=code.partition(".")[0],
            )
            if not choices.named(ctx, [str(value)]):
                raise FieldErrors({name: FIELD_ERROR_WORDS["not_found"]})

    def check_retired(
        ctx: ListContext, values: Mapping[str, Any], row: Record | None
    ) -> None:
        """A retired record is not newly linked, on the form, API or import; a
        link the record already holds stays."""
        errors = {}
        for column in table.columns:
            value = values.get(column.name)
            if value is None or (
                row is not None and getattr(row, column.name) == value
            ):
                continue
            for key in column.foreign_keys:
                if key.column.name != "id":
                    continue
                name = retired_name(
                    ctx.db, ctx.tenant_id, key.column.table, value, ctx.now
                )
                if name is not None:
                    name = retired_said(ctx, key.column.table, value, name)
                    errors[column.name] = FieldError(
                        FIELD_ERROR_WORDS["retired"], {"name": name}
                    )
        if errors:
            raise FieldErrors(errors)

    def check_blank(values: Mapping[str, Any], row: Record | None) -> None:
        if names := blank_texts(table, values, row):
            raise FieldErrors(dict.fromkeys(names, FIELD_ERROR_WORDS["required"]))

    def check_needs(
        ctx: ListContext,
        values: Mapping[str, Any],
        row: Record | None,
        asked: Sequence[ActionField] = (),
    ) -> None:
        # a question that fills a field answers for it, and hears what it lacks
        filled = {q.fills: q.name for q in asked if q.fills}
        given = {**values, **{c: values[q] for c, q in filled.items() if q in values}}
        refuse_missing(
            [
                replace(one, names=tuple(filled.get(n, n) for n in one.names))
                for one in missing_needs(ctx, model, row, "", given)
            ]
        )

    def make(ctx: ListContext, values: Mapping[str, Any]) -> UUID:
        record_id = uuid4()
        values = dict(values)
        if parents and not any(values.get(name) is not None for name in parents):
            raise FieldErrors({next(iter(parents)): FIELD_ERROR_WORDS["required"]})
        check_parents(ctx, values)
        check_open(ctx, values.get(kind.parent))
        check_optional(ctx, values, None)
        check_only(ctx, values, None)
        check_retired(ctx, values, None)
        check_blank(values, None)
        check_needs(ctx, values, None, asked_of_it)
        if steps:
            enum = getattr(getattr(model, life.column).type, "enum_class", None)
            # a status may sit on a text column (an existing table)
            values[life.column] = enum(life.start) if enum else life.start
        if kind.numbered:
            above = getattr(model, kind.parent)
            highest = ctx.db.scalar(
                sa.select(sa.func.max(getattr(model, kind.line))).where(
                    model.tenant_id == ctx.tenant_id, above == values[kind.parent]
                )
            )
            values[kind.line] = (highest or 0) + 1
        check(ctx, record_id, values)
        # Last, so that a refused record takes no number.
        numbers = give_numbers(ctx.db, ctx.tenant_id, table, record_id)
        values.update(numbers)
        if own_create is None:
            ctx.db.add(model(id=record_id, tenant_id=ctx.tenant_id, **values))
            ctx.db.flush()
            return record_id
        with chosen_by_person(ctx, values):
            made = own_create(ctx, record_id, values) or record_id
            ctx.db.flush()
        if numbers and made != record_id:
            raise RuntimeError(f"{kind.code}: its numbers were given to {record_id}")
        mine(ctx, made)  # it is there, in this organisation, or nothing is saved
        return made

    def check_fixed(ctx: ListContext, row: Record, values: Mapping[str, Any]) -> None:
        """Outside the first status only what the kind keeps open changes."""
        if not steps:
            return
        ctx.db.refresh(row, with_for_update=True)  # no action runs in between
        status = _as_text(getattr(row, life.column))
        if any(not life.is_open(name, status) for name in values):
            raise ActionRefused(fixed_now)

    def edit(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        row = mine(ctx, record_id)
        check_fixed(ctx, row, values)
        check_parents(ctx, values)
        if kind.numbered:
            check_open(ctx, getattr(row, kind.parent))
            check_open(ctx, values.get(kind.parent))
        for name in parents:
            if name in values:
                after = {p: values.get(p, getattr(row, p)) for p in parents}
                if all(value is None for value in after.values()):
                    raise FieldErrors({name: FIELD_ERROR_WORDS["required"]})
        values = dict(values)
        check_optional(ctx, values, row)
        check_only(ctx, values, row)
        check_retired(ctx, values, row)
        check_blank(values, row)
        check_needs(ctx, values, row)
        check(ctx, record_id, values)
        if own_change is None:
            for name, value in values.items():
                setattr(row, name, value)
        else:
            with chosen_by_person(ctx, values):
                own_change(ctx, record_id, dict(values))
        ctx.db.flush()

    refusals = (*taken.values(), *invalid, gone, *own_words)
    if steps:
        refusals = (*refusals, fixed_now)

    def ask_switch(ctx: ListContext, row: Record, on: bool) -> None:
        """What a change of the form asks, for the one field a switch changes."""
        if always_off and not on:
            return
        values = {switch: on}
        try:
            if lacked := missing_needs(ctx, model, row, "", values):
                # no box to put it at: the whole sentence
                raise SaidRefusal(str(Incomplete(lacked)))
            check(ctx, row.id, values)
        except FieldErrors as why:  # a switch has no box: its first sentence
            first = next(iter(why.errors.values()))
            raise SaidRefusal(
                first.word.default.format(**first.params)
                if _reads_reasons(ctx)
                else not_now.default
            ) from None
        except SAID_TO_PEOPLE as why:
            if not _reads_reasons(ctx):
                raise ActionRefused(not_now) from None
            raise SaidRefusal(str(why)) from None

    offered_actions = (
        _switches(code, kind.change, switch, mine, gone, ask_switch)
        if switch and forms
        else ()
    )
    # A form that can't fill what the table requires is not offered.
    given = {column.name for column, _ in number_columns(table)}
    makes = (
        forms
        and not kind.written_by
        and (
            own_create is not None
            or not any(
                not (column.nullable or column.default or column.server_default)
                and column.name not in {"id", "tenant_id", "created_at", "updated_at"}
                and column.name not in given  # a series numbers it as it is made
                and column.name not in _by_hand_only(model)
                and not _asked_on_create(column)
                for column in table.columns
            )
        )
    )
    sets = {}
    for name in dict.fromkeys(n for step in steps for n in step.own_sets):
        expression = getattr(model, name)
        held = field_of(table.c[name])
        assert held is not None
        type_, choices = _read_from_column(expression)
        asked = field(
            name,
            expression,
            held.label,
            uses=Use.LIST,
            label_id=f"{table.name}.{name}",
            type=type_,
            **({"choices": choices} if choices else {}),
        ).column
        sets[name] = _form_field("action", code, asked, expression)[0]
    questions = {
        step.code: [_question(code, step, name, mapped)[0] for name, mapped in step.ask]
        for step in steps
    }
    line_adds = {
        step.code: _new_line_boxes(code, kind, step, lines)
        for step in steps
        if step.adds_lines
    }
    line_asks = {
        step.code: _line_boxes(code, kind, step, lines)
        for step in steps
        if step.line_sets
    }
    offered_actions += tuple(
        _step_action(
            code,
            model,
            step,
            sets,
            questions[step.code],
            line_asks.get(step.code),
            not_now,
        )
        for step in steps
    )
    offered_actions += own_actions
    # Writing under a parent asks to see it; asked with the form's own right.
    changing: str | tuple[str, ...] = kind.change
    if parents:
        reads = [right for _, right in parents.values()]
        changing = tuple(dict.fromkeys((kind.change, *reads)))
    made = record_kind(
        data,
        name=_word(code, "one", kind.name),
        heading=_word(code, "many", kind.plural),
        address=f"/{module}/{table.name.replace('_', '-')}",
        tabs=tuple(tabs),
        filters=tuple(filter_words),
        create=form(
            changing, make, refusals=refusals, ask=asked_of_it, when=creates_when
        )
        if makes
        else None,
        change=form(changing, edit, refusals=refusals) if forms and changes else None,
        actions=offered_actions,
        state=tuple(name for name in (switch, life.column if steps else "") if name),
        unindexed_rows=_UNINDEXED,
        cards=tuple(cards),
    )
    asked_own = _own_fields(model, code, fields)
    given_secrets = _secrets_given(model, own_secrets or {}, change is not None)
    if own_record is not None and all(s.audience != OWN for s in kind.shown):
        raise ValueError(f"{kind.code}: own_record= needs shown_to(STAFF)")
    if own_files_told is not None and not any(s.attaches for s in kind.shown):
        raise ValueError(f"{kind.code}: own_files_told= needs attaches=True")
    if any(said.creates for said in kind.shown) != (sent_by is not None):
        raise ValueError(
            f"{kind.code}: fields another audience gives and sent_by= go together"
        )
    said_done = {name for said in kind.shown for name in said.does}
    stepped = {step.code for step in kind.lifecycle.actions}
    if said_done != {each.code for each in own_do} or said_done & stepped:
        raise ValueError(
            f"{kind.code}: shown_to(does=) and own_do= name the same new words"
        )
    spec = made.declared.spec
    page_route = f"{code.replace('.', '_')}_page"

    def load(ctx: ListContext, record_id: str) -> Mapping[str, Any] | None:
        return spec.reader.records(ctx, [record_id]).get(record_id)

    record = RecordSpec(
        kind=kind.code,
        name=_word(code, "one", kind.name),
        list_code=code,
        route=page_route,
        title=named_as or kind.title,
        facts=made.declared.catalogue.code,
        loader=load,
        subtitle=subtitle,
        badges=tuple(badges),
        sections=(*sections, _trail_section(kind.code)),
        panels=tuple(panels),
        search=search,
    )
    web = APIRouter()
    made.list_slot(web)
    if map_columns(model):
        map_slot(web, model, made.address)
    # what a notice or a list naming the record by its kind links to
    set_kind_page(kind.code, made.address)
    record_slot(
        web,
        kind.code,
        name=page_route,
        path=f"{made.address}/{{record_id}}",
        permission=kind.read,
    )
    _serve_comments(web, f"{made.address}/{{record_id}}/comments", kind, spec, code)
    told = [f for f in fields[1:] if not isinstance(f, QueryPresence)]
    headings = {f.column.name: f.column.name for f in told}
    headings.update({f.column.label: f.column.name for f in told})
    for one in asked_of_it:
        headings.update({one.name: one.name, one.label.default: one.name})
    result = Resource(
        opened=opened,
        code=code,
        model=model,
        data=data,
        kind=made,
        record=record,
        web=web,
        api=APIRouter(),
        own_asked=_offered_while(
            _picked_from(asked_own, own_picks or {}), own_when or {}
        ),
        own_linked=_linked_from(table, own_linked),
        own_secrets=given_secrets,
        sent_by=sent_by,
        sends_when=sends_when,
        changed_by=change,
        removed_by=removed_by,
        others_decide=_decided_elsewhere(model, others_decide),
        taken_back=taken_back,
        whole_file=whole_file,
        file_asks=tuple(file_asks),
        file_notes=tuple(file_notes),
        own_do=tuple(own_do),
        own_figures=own_figures,
        own_record=own_record,
        outside_figures=_figured(model, outside_figures),
        outside_record=_outsiders(model, outside_record, "outside_record"),
        own_marks=_outsiders(model, own_marks, "own_marks"),
        papers=_papered(model, papers, own_actions, own_do),
        asked_forms=_formed(model, asked_forms),
        own_files_told=own_files_told,
        files_told=files_told,
        kept_files=kept_files,
        secret_written=secret_written,
        barred_why=barred_why,
        asks_rights=asks_rights,
        show_guard=show_guard,
        file_rights=file_rights,
        check=check,
        words=(
            *(
                word
                for added in own_actions
                for word in (
                    added.label,
                    *(item.label for item in added.ask),
                    *added.refusals,
                )
            ),
            _word(code, "one", kind.name),
            _word(code, "many", kind.plural),
            *taken.values(),
            *invalid,
            gone,
            *own_words,
            *(one.label for one in asked_of_it),
            locked,
            not_now,
            fixed_now,
            *audit_words({table.name: kind.name}),
        ),
        asks=tuple(asked for one in own_actions for asked in one.asks),
        headings=headings,
        lines=tuple(lines),
        line_asks=line_asks,
        line_adds=line_adds,
        steps=steps,
        own=(create is not None, change is not None),
        create_writes=tuple(create_writes),
    )
    if not kind.screen_only:
        _serve_api(result, f"/api/v1/{module}/{table.name.replace('_', '-')}")
    # So that imports finds the records that have a create road.
    reader: Any = data.reader
    reader.resource = result
    _RESOURCES[code] = result
    set_record_check(model, check)
    if switch is not None and check is not None and not always_off:
        _UNANSWERED.add(code)
    return result


#: Kinds with a switch and a record check whose owner hasn't said ``always_off``.
_UNANSWERED: set[str] = set()


def unanswered_switches() -> tuple[str, ...]:
    """For the start's list: a switch that takes away access, a right or sending
    says ``always_off=True``, and somebody has to answer which each one is."""
    return tuple(sorted(_UNANSWERED))


def _label(table: sa.Table, name: str) -> str:
    said = field_of(table.c[name])
    assert said is not None
    return said.label


def _switches(
    code: str,
    right: str,
    switch: str,
    mine: Callable[[ListContext, UUID], Any],
    gone: LocalizedText,
    ask: Callable[[ListContext, Any, bool], None],
) -> tuple[Action, ...]:
    out = []
    for name, text, on in (
        ("switch_on", "Switch on", True),
        ("switch_off", "Switch off", False),
    ):

        def run(
            ctx: ListContext,
            record_id: UUID,
            values: Mapping[str, Any],
            *,
            on: bool = on,
        ) -> None:
            row = mine(ctx, record_id)
            ask(ctx, row, on)
            setattr(row, switch, on)
            ctx.db.flush()

        def applies(record: Mapping[str, Any], *, on: bool = on) -> bool:
            return bool(record.get(switch)) is not on

        out.append(
            action(
                name,
                _word(code, name, text),
                right,
                run,
                applies_to=applies,
                confirm=_word(code, f"{name}.confirm", f"{text} this record?"),
                unavailable=_word(
                    code, f"{name}.unavailable", f"Already {text.split()[1]}"
                ),
                refusals=(gone,),
            )
        )
    return tuple(out)


def _parent_kind(model: type[Record]) -> str:
    through = seen_through(model.__table__)  # type: ignore[arg-type]
    return through[0][1] if through else ""


def _may_see(ctx: ListContext, kind_code: str, record_id: UUID) -> bool:
    """Whether this person sees that record, by every list that shows it."""
    found = _ids_seen(
        kind_code,
        TenantScope(ctx.tenant_id),
        Viewer(UUID(ctx.actor_id), ctx.can, ctx.audience, db=ctx.db),
    )
    # no data object that lists the parent: nobody sees it
    return bool(found) and all(
        ctx.db.execute(query.where(query.selected_columns[0] == record_id)).first()
        for query in found or ()
    )


def _typed_asked(typed: str) -> Any:
    try:
        return json.loads(typed) if typed else {}
    except ValueError:
        raise FieldErrors({"asked": FIELD_ERROR_WORDS["not_offered"]}) from None


def _first_of(model: type, step: str, ctx: ListContext, record_id: str) -> None:
    take_first(ctx, model, step, UUID(record_id))


def _reads_reasons(ctx: ListContext) -> bool:
    """Whether a refusal's own sentence is for this person: staff's pages, or
    our own technician in the technician portal (active, holds the Staff role
    now). The audience says which pages somebody is on, not whether they are
    ours. Asked only when something is refused."""
    if ctx.audience == STAFF:
        return True
    if ctx.audience != INSTALLER:  # a customer or reseller acts as one
        return False
    mine = current_staff(ctx.db, ctx.tenant_id).where(Party.id == UUID(ctx.actor_id))
    return ctx.db.execute(mine).first() is not None


def _step_action(
    code: str,
    model: type[Record],
    step: Step,
    sets: Mapping[str, ActionField],
    questions: Sequence[ActionField],
    lines: tuple[Resource, Mapping[str, tuple[Any, type]]] | None,
    not_now: LocalizedText,
) -> Action:
    """One declared action as a list action, carried out by `record_actions`:
    the same call for a page, the API and an import."""
    life = model.__kind__.lifecycle
    # a record may have a "why" of its own, said when it was made
    taken = "why" in model.__table__.columns  # type: ignore[attr-defined]
    why_box = "why_now" if taken else "why"
    # somebody outside who may press it too is not made to say why
    outsiders = not step.reason and any(
        step.code in said.actions for said in model.__kind__.shown
    )

    def run(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        given = dict(values)
        reason = str(given.pop(why_box, "") or "")
        if outsiders and step.asks_why and not reason.strip():
            if ctx.audience == STAFF:
                needed = FieldError(FIELD_ERROR_WORDS["needed"], {"what": "why"})
                raise FieldErrors({why_box: needed})
        day = given.pop("on_day", None)
        typed = {n.removeprefix(_SETS): v for n, v in given.items()}
        for name in _many(step):
            typed[name] = _chosen(name, str(typed.get(name) or ""))
        if lines is not None:
            typed["lines"] = _typed_lines(ctx, lines[1], str(typed.get("lines") or ""))
        if step.adds_lines:
            typed["new_lines"] = _typed_new(str(typed.get("new_lines") or ""))
        if step.runs:
            typed["asked"] = _typed_asked(str(typed.get("asked") or ""))
        try:
            run_shown(
                ctx,
                model,
                step.code,
                record_id,
                key=Key("form", ctx.key),
                reason=reason,
                day=day,
                values=typed,
            )
        except ForbiddenError:
            raise ActionForbidden(step.code) from None
        except FieldErrors as refused:
            # said at the box of the form, which is named apart
            raise FieldErrors(
                {
                    f"{_SETS}{name}" if name in step.own_sets else name: error
                    for name, error in refused.errors.items()
                },
                refused.values,
            ) from None
        except Incomplete as why:
            boxes = {n: f"{_SETS}{n}" for n in step.own_sets}
            boxes |= {n: n for n, _ in step.ask}
            errors = {
                boxes[name]: FieldError(
                    FIELD_ERROR_WORDS["needed"], {"what": one.sentence}
                )
                for one in why.missing
                for name in one.names
                if name in boxes and not one.record
            }
            if errors:
                raise FieldErrors(errors) from None
            if _reads_reasons(ctx):
                raise SaidRefusal(str(why)) from None
            raise ActionRefused(not_now) from None
        except DomainError as why:
            if str(getattr(why, "code", "")).startswith("asked_"):
                raise ActionRefused(missing) from None
            # The owner's sentence, to our own people only: what a customer, a
            # reseller or a contractor reads stays as it was.
            said = str(why).strip()
            if said == HELD_BY_COMPANY:  # written for the other audiences
                raise SaidRefusal(said) from None
            if getattr(why, "code", "") == "switched_off":
                said = why.refusal  # type: ignore[attr-defined]  # not the table
            if said and isinstance(why, SAID_TO_PEOPLE) and _reads_reasons(ctx):
                raise SaidRefusal(said) from None
            raise ActionRefused(not_now) from None

    missing = _word(code, f"{step.code}.reference", "Fill in what this works on first")
    # a row holds the status, or the word it is shown as
    words = {v.replace("_", " ").capitalize(): v for v in step.from_states}

    def applies(record: Mapping[str, Any]) -> bool:
        if without_its_module(step):
            return False
        for _, said in step.runs:  # an empty reference the row shows
            if said.on and all(n in record and record[n] is None for n in said.on):
                return False
        held = record.get(life.column)
        held = str(getattr(held, "value", held))
        return words.get(held, held) in step.from_states

    # named apart: a question may not be called like a field of the record
    ask = [
        replace(
            sets[n],
            name=f"{_SETS}{n}",
            required=n not in step.optional and sets[n].kind != "checkbox",
        )
        for n in step.own_sets
    ]
    ask += questions
    if lines is not None:
        # the lines' boxes, as one value on the action road
        label = _word(code, "lines", "Lines")
        ask.append(ActionField("lines", label, kind="textarea"))
    if step.adds_lines:
        label = _word(code, "new_lines", "New lines")
        ask.append(ActionField("new_lines", label, kind="textarea"))
    if step.runs:
        # the asked commands' questions, as one value on the action road
        label = _word(code, "asked", "Also")
        ask.append(ActionField("asked", label, kind="textarea"))
    if step.asks_why:
        why = _word(code, "why", "Reason")
        must = not outsiders
        ask.append(ActionField(why_box, why, kind="textarea", required=must))
    if step.reverses:  # the date of the reversal's entry
        when = _word(code, "on_day", "Date")
        ask.append(ActionField("on_day", when, kind="date", required=True))
    made = action(
        step.code,
        _word(code, step.code, step.label),
        step.right,
        run,
        ask=tuple(ask),
        now=_start_of(model, step, [one.name for one in ask]) if step.start else None,
        applies_to=applies,
        confirm=_word(
            code, f"{step.code}.confirm", step.warns or f"{step.label} this record?"
        ),
        unavailable=_word(code, f"{step.code}.unavailable", "This is not possible now"),
        refusals=(not_now, missing) if step.runs else (not_now,),
        bulk=step.bulk,
        books=step.books_in_bulk,
        works_out=step.works_out,
        lock=partial(lock_rows, model, step.code) if step.books_in_bulk else None,
        # the version check locks the record: what goes before it, goes here
        first=partial(_first_of, model, step.code),
    )
    if step.job_only:
        # nobody is offered it, and a press is refused
        return replace(made, spec={**made.spec, "when": lambda _ctx: False})
    # offered where the module offers it, and to who holds the right of
    # everything it runs
    offered = {
        **made.spec,
        "when": lambda ctx: (
            offered_now(model, step.code, ctx)
            and (not step.runs or asked_rights(ctx, step))
        ),
    }
    return replace(made, spec=offered)


def block(model: type[Record]) -> Block:
    """The declarations of a kind that ``extends`` another module's kind."""
    kind = model.__kind__
    table = model.__table__
    assert isinstance(table, sa.Table)
    if not kind.extends or kind.parent or kind.lifecycle.actions:
        raise ValueError(f"{kind.code}: block() takes a plain block of fields")
    owner = kind_named(kind.extends.kind)
    if owner is None:
        raise ValueError(f"{kind.code}: {kind.extends.kind!r} is not declared")
    code = _code_of(kind.read)
    fields, filters, form_fields = [], [], {}
    for column in table.columns:
        said = field_of(column)
        if said is None or said.uses is None:
            continue
        name = column.name
        shown = f"{kind.code}_{name}"
        uses = said.uses & ~(Use.CREATE | Use.CHANGE | Use.SEARCH | Use.SORT)
        if not uses & Use.LIST:
            uses |= Use.PICK
        expression = getattr(model, name)
        type_, choices = _read_from_column(expression)
        options: dict[str, Any] = {
            "uses": uses,
            "label_id": f"{table.name}.{name}",
            "type": ColumnType.MONEY if said.currency else type_,
        }
        if said.link or said.outside:
            options.pop("type")
            target = said.link or said.outside.kind  # type: ignore[union-attr]
            options["record"] = _linked_data(target, said)
        elif choices:
            options["choices"] = choices
        if type_ is ColumnType.BOOLEAN:
            options["choices"] = (
                ("true", _word(code, "yes", "Yes")),
                ("false", _word(code, "no", "No")),
            )
        fields.append(field(shown, expression, said.label, **options))
        if uses & Use.FILTER:
            filters.append(equals(_filter_name(shown), shown))
        # the question the save asks, from the same column as a form's would be
        asked = field(name, expression, said.label, **options).column
        form_fields[name] = _form_field("block", code, asked, expression)
    made = Block(
        code=code,
        model=model,
        added=AddedFields(
            dataset=_data_code(owner[0]),
            model=model,
            fields=tuple(fields),
            filters=tuple(filters),
        ),
        api=APIRouter(),
        words=(*audit_words({table.name: kind.name}),),
        owner=owner[0].read,
        fields=form_fields,
    )
    _BLOCKS.setdefault(kind.extends.kind, []).append(made)
    _serve_block(made, f"/api/v1/{_code_of(code)}/{table.name.replace('_', '-')}")
    return made


#: The filter of a kind that declares a need.
_LACKING: Final = "still_missing"


def _lacking(model: type) -> Callable[[Viewer], Any]:
    def theirs(viewer: Viewer) -> Any:
        from dotmac_kernel.still_missing import lacking_ids  # it imports this

        return model.__table__.c.id.in_(  # type: ignore[attr-defined]
            lacking_ids(model, viewer)
        )

    return theirs


def resource_of(list_code: str) -> Resource | None:
    """The resource whose list this is: what a form or record page draws from."""
    return _RESOURCES.get(list_code)


def outward_resources() -> tuple[Resource, ...]:
    """The records that may be offered to automations, to AI and to outgoing
    messages: never one that holds pay or bank details of staff."""
    return tuple(r for r in all_resources() if not never_outward(r.model.__kind__.code))


def all_resources() -> tuple[Resource, ...]:
    """Every record served from its definition in this program."""
    return tuple(_RESOURCES.values())


def kept_references(
    ctx: ListContext, list_code: str, row_ids: Sequence[str]
) -> dict[str, tuple[str, dict[str, str]]]:
    """For each column of a list that keeps the name of an optional record: the
    data code of that record and the id each of ``row_ids`` stores. Who may
    open the record is for the caller to ask of that data."""
    item = resource_of(list_code)
    if item is None or not row_ids:
        return {}
    model: Any = item.model
    named = {
        kept: (name, _optional_data(of))
        for name, (of, kept) in optional_references(model.__table__).items()
        if kept
    }
    if not named:
        return {}
    keys = [_key_type(item.data)(row_id) for row_id in row_ids]
    stored = ctx.db.execute(
        sa.select(
            model.id, *[getattr(model, name) for name, _ in named.values()]
        ).where(model.tenant_id == ctx.tenant_id, model.id.in_(keys))
    ).all()
    return {
        kept: (
            data_code,
            {
                str(row[0]): str(row[position])
                for row in stored
                if row[position] is not None
            },
        )
        for position, (kept, (_, data_code)) in enumerate(named.items(), start=1)
    }


def blocks_of(item: Resource) -> tuple[Block, ...]:
    return tuple(_BLOCKS.get(item.model.__kind__.code, ()))


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(getattr(value, "value", value))


def block_row(
    ctx: ListContext, item: Block, record_id: UUID, *, lock: bool = False
) -> tuple[dict[str, str], str]:
    """A block's values for one record, and their version ("new": none yet)."""
    row = ctx.db.get(
        item.model, record_id, with_for_update=lock, populate_existing=True
    )
    if row is None or row.tenant_id != ctx.tenant_id:
        return {}, "new"
    values = {name: _as_text(getattr(row, name)) for name in item.fields}
    seal = hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()
    return values, seal


def save_block(
    ctx: ListContext,
    item: Block,
    record_id: UUID,
    given: Mapping[str, str],
    version: str | None,
) -> bool:
    """Write one record's added fields; a field not named stays. ``version`` is
    the one `block_row` gave: somebody else's save in between is refused.
    Returns whether anything changed."""
    kind = item.model.__kind__
    if ctx.audience != STAFF or not (ctx.can(kind.change) and ctx.can(item.owner)):
        raise ActionForbidden("change")
    assert kind.extends
    if not _may_see(ctx, kind.extends.kind, record_id):
        raise ActionNotFound("change")
    if extra := set(given) - set(item.fields):
        raise FieldErrors(dict.fromkeys(extra, FIELD_ERROR_WORDS["not_offered"]))
    held, current = block_row(ctx, item, record_id, lock=True)
    if version is None:
        raise ActionRefused("missing_version")
    if version != current:
        raise RecordChanged("the record changed since it was shown")
    values, errors = {}, {}
    for name, value in given.items():
        if held and value.strip() == held[name]:
            continue
        asked, wanted = item.fields[name]
        clean, error = _check_field(ctx, asked, value.strip(), None)
        said = field_of(item.model.__table__.c[name])
        if error is None and said and said.form and clean:
            try:
                clean = CLEANERS[said.form](clean)
            except ValueError:
                error = FieldError(FIELD_ERROR_WORDS["not_offered"], {})
        if error is not None:
            errors[name] = error
        else:
            values[name] = _typed(clean, wanted, asked.kind == "checkbox", ctx)
    if errors:
        raise FieldErrors(errors, given)
    if not values:
        return False
    row = ctx.db.get(item.model, record_id)
    if row is None:
        # nothing but empty boxes makes no row
        if all(
            value is None or value == "" or value is False for value in values.values()
        ):
            return False
        ctx.db.add(item.model(id=record_id, tenant_id=ctx.tenant_id, **values))
    else:
        for name, value in values.items():
            setattr(row, name, value)
    try:
        ctx.db.flush()
    except IntegrityError:
        raise RecordChanged("the record changed since it was shown") from None
    return True


def own_values(
    ctx: ListContext, item: Resource, record_id: UUID | None
) -> tuple[dict[str, str], str]:
    """The record's own fields as a form writes them, and their version ("new":
    the record is being made). The caller has seen the record."""
    road = own_fields_road()
    if road is None or record_id is None:
        return {}, "new"
    values = dict(road.read(ctx, item.code, record_id))
    seal = hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()
    return values, seal


def save_own_fields(
    ctx: ListContext,
    item: Resource,
    record_id: UUID,
    given: Mapping[str, str],
    version: str | None,
    *,
    new: bool = False,
) -> bool:
    """Write a record's own fields, with the record's change right; a field not
    named stays. ``new``, said by the server alone: the record was just made,
    and every field that must be filled is asked. Returns whether anything
    changed."""
    kind = item.model.__kind__
    if not own_fields(ctx, item):
        if given:
            raise ActionRefused("undeclared_field")
        return False
    if not new:
        if ctx.audience != STAFF or not ctx.can(kind.change):
            raise ActionForbidden("change")
        if version is None:
            raise ActionRefused("missing_version")
        if version != own_values(ctx, item, record_id)[1]:
            raise RecordChanged("the record changed since it was shown")
    road = own_fields_road()
    assert road is not None
    return road.save(ctx, item.code, record_id, given, new)


def line_rows(ctx: ListContext, line: Resource, record_id: str) -> list[dict[str, str]]:
    """The lines this person sees under one record, as a form opens them: the
    values, ``id`` and ``version``, in their order."""
    model = line.model
    kind = model.__kind__
    spec = line.kind.declared.spec
    if not ctx.can(spec.read):
        return []
    order = getattr(model, kind.line) if kind.numbered else model.id
    ids = [
        str(found)
        for found in ctx.db.scalars(
            sa.select(model.id)
            .where(
                model.tenant_id == ctx.tenant_id,
                getattr(model, kind.parent) == UUID(record_id),
            )
            .order_by(order)
        )
    ]
    seen = spec.reader.records(ctx, ids) if ids else {}
    change = next((a for a in spec.actions if a.code == "change"), None)
    # a field with a right is left out for who does not hold it
    withheld = {
        name
        for name, right in restricted_columns(model.__table__).items()
        if not ctx.can(right)
    }
    out = []
    for own in ids:
        if own not in seen:
            continue
        stored = ctx.db.get(model, UUID(own))
        row = {
            name: _as_text(getattr(stored, name))
            for name in _line_names(line)
            if name not in withheld
        }
        if change is not None and change.initial is not None:
            row.update(change.initial(ctx, {"id": own}))
        row.pop(kind.parent, None)
        row["id"] = own
        if spec.version is not None and spec.version.read is not None:
            row["version"] = spec.version.read(ctx, own) or ""
        out.append(row)
    return out


def _line_names(line: Resource) -> tuple[str, ...]:
    parent = line.model.__kind__.parent
    return tuple(dict.fromkeys(n for n in line.headings.values() if n != parent))


def totals(line: Resource, rows: Sequence[Mapping[str, str]]) -> list[tuple[str, str]]:
    """(label, sum) of each amount and quantity of the lines. An amount that is
    in more than one currency is summed for each; what can't be read as a number
    gives "—" rather than a wrong sum."""
    table = line.model.__table__
    assert isinstance(table, sa.Table)
    out: list[tuple[str, str]] = []
    for name in _line_names(line):
        said = field_of(table.c[name]) if name in table.c else None
        if said is None or not isinstance(table.c[name].type, sa.Numeric):
            continue
        if said.check.startswith("{c} >= ") and said.most is not None:
            continue  # a percentage is not summed
        sums: dict[str, Decimal | None] = {}
        for row in rows:
            if row.get("remove") or not row.get(name, "").strip():
                continue
            money = row.get(said.currency, "") if said.currency else ""
            try:
                number: Decimal | None = Decimal(row[name].strip().replace(",", ""))
            except InvalidOperation:
                number = None
            held = sums.get(money, Decimal(0))
            sums[money] = None if held is None or number is None else held + number
        for money, total in sums.items():
            text = "—" if total is None or not total.is_finite() else f"{total:,f}"
            out.append((said.label, f"{money} {text}".strip()))
    return out


def save_parts(
    ctx: ListContext,
    item: Resource,
    record_id: str | None,
    head: Callable[[], str | None],
    lines: Mapping[str, Sequence[Mapping[str, str]]],
    blocks: Mapping[str, Mapping[str, str]],
    *,
    key: str,
    ordered: bool = False,
) -> str:
    """A record, its lines and its added fields in one go: all saved, or
    nothing. ``head`` runs the record's own action and returns a new record's
    id. A line without ``id`` is new; one with it names the ``version`` it was
    read at, and ``remove`` takes it out; a line not named stays. ``ordered``:
    ``lines`` names every line, in the order wanted. Each block names its
    ``version``. Raises `NothingChanged` when nothing at all differs."""
    step = ctx.db.begin_nested()
    try:
        changed = True
        try:
            made = head() or record_id
        except NothingChanged:
            made, changed = record_id, False
        assert made is not None
        new = record_id is None
        if any(lines.values()):
            removes = any(row.get("remove") for rows in lines.values() for row in rows)

            def short() -> Sequence[Missing]:
                head_row = ctx.db.get(item.model, UUID(made))
                return missing_needs(ctx, item.model, head_row, "", {}, recount=True)

            # what was short already is not this save's fault
            before = {(m.names, m.at): m.short for m in short()} if removes else {}
            changed = _save_lines(ctx, item, made, lines, key, ordered) or changed
            if removes and (
                found := [
                    m for m in short() if m.short > before.get((m.names, m.at), 0)
                ]
            ):
                raise SaidRefusal(str(Incomplete(found)))
        by_code = {b.model.__kind__.code: b for b in blocks_of(item)}
        if new and OWN_BLOCK not in blocks and own_fields(ctx, item):
            # a field that must be filled is asked also where none was sent
            blocks = {**blocks, OWN_BLOCK: {}}
        for code, values in blocks.items():
            if code == OWN_BLOCK:
                given = dict(values)
                version = given.pop("version", "new" if new else None)
                try:
                    if save_own_fields(ctx, item, UUID(made), given, version, new=new):
                        changed = True
                except FieldErrors as error:
                    raise FieldErrors(
                        {f"{code}.0.{name}": e for name, e in error.errors.items()}
                    ) from None
                continue
            block = by_code.get(code)
            if block is None:
                raise ActionRefused("undeclared_field")
            given = dict(values)
            version = given.pop("version", "new" if new else None)
            try:
                if save_block(ctx, block, UUID(made), given, version):
                    changed = True
            except FieldErrors as error:
                raise FieldErrors(
                    {f"{code}.0.{name}": e for name, e in error.errors.items()}
                ) from None
        if not changed:
            raise NothingChanged("nothing changed")
    except BaseException:
        step.rollback()
        raise
    step.commit()
    return made


def save(
    ctx: ListContext,
    item: Resource,
    record_id: str | None,
    given: Mapping[str, str],
    lines: Mapping[str, Sequence[Mapping[str, str]]],
    version: str | None,
    *,
    key: str,
) -> str:
    """`save_parts` for a caller who names only what they set."""
    action_code = "create" if record_id is None else "change"

    def head() -> str | None:
        return send(ctx, item, action_code, record_id, given, version, key=key)

    return save_parts(ctx, item, record_id, head, lines, {}, key=key)


def _save_lines(
    ctx: ListContext,
    item: Resource,
    record_id: str,
    lines: Mapping[str, Sequence[Mapping[str, str]]],
    key: str,
    ordered: bool,
) -> bool:
    by_code = {line.model.__kind__.code: line for line in item.lines}
    life = item.model.__kind__.lifecycle
    head = ctx.db.get(item.model, UUID(record_id), with_for_update=True)
    if (
        head is None
        or head.tenant_id != ctx.tenant_id
        or not _may_see(ctx, item.model.__kind__.code, head.id)
    ):
        raise ActionNotFound("change")
    status = _as_text(getattr(head, life.column)) if life.actions else ""
    refused = ActionRefused(_word(item.code, "locked", "The lines are locked"))
    changed = False
    for code, rows in lines.items():
        line = by_code.get(code)
        if line is None:
            raise ActionRefused("undeclared_field")
        kind = line.model.__kind__
        spec = line.kind.declared.spec
        order: list[UUID] = []
        for number, row in enumerate(rows):
            given = dict(row)
            own = given.pop("id", "")
            seen = given.pop("version", None)
            remove = given.pop("remove", "")
            once = f"{key}:{code}:{number}"
            stored = None
            if own:
                stored = ctx.db.get(line.model, UUID(own))
                if stored is None or str(getattr(stored, kind.parent)) != record_id:
                    raise ActionNotFound("change")
                assert spec.version is not None and spec.version.read is not None
                if seen is None:
                    raise ActionRefused("missing_version")
                if spec.version.read(ctx, own) != seen:
                    raise RecordChanged("the record changed since it was shown")
            try:
                if not own:
                    if remove:
                        continue
                    given[kind.parent] = record_id
                    made = send(ctx, line, "create", None, given, None, key=once)
                    order.append(UUID(str(made)))
                    changed = True
                elif not remove:
                    given.pop(kind.parent, None)
                    order.append(UUID(own))
                    try:
                        send(ctx, line, "change", own, given, seen, key=once)
                        changed = True
                    except NothingChanged:
                        pass
                else:
                    right = spec.action("change").permission
                    if not all(ctx.can(r) for r in rights_of(right)):
                        raise ActionForbidden("change")
                    if not life.lines_open(kind.code, status):
                        raise refused
                    _release_own_files(ctx, line, UUID(own))
                    _history_of_removed(ctx, item, head, line, stored)
                    ctx.db.delete(stored)
                    ctx.db.flush()
                    changed = True
            except FieldErrors as error:
                raise FieldErrors(
                    {f"{code}.{number}.{n}": e for n, e in error.errors.items()}
                ) from None
        if ordered and kind.numbered and _renumber(ctx, line, order):
            right = spec.action("change").permission
            if not life.lines_open(kind.code, status) or not all(
                ctx.can(r) for r in rights_of(right)
            ):
                raise refused
            changed = True
    return changed


_SHOWN_MASKS: Final = frozenset({"set", "not set"})


@dataclass(frozen=True, slots=True)
class SecretState:
    """What a person sees of a hidden field: never its text."""

    name: str
    label: str
    is_set: bool
    changed: datetime | None
    may_change: bool
    may_show: bool
    clearing: str = ""


def secret_fields(item: Resource) -> tuple[str, ...]:
    return tuple(name for name, _ in _secrets(item.model))


def _secret_row(
    ctx: ListContext, item: Resource, record_id: str, name: str, *, lock: bool
) -> tuple[Any, Any]:
    """The record this person sees, and what is said of the field."""
    said = dict(_secrets(item.model)).get(name)
    spec = item.kind.declared.spec
    if (
        said is None
        or ctx.audience != STAFF
        or not ctx.can(spec.read)
        or spec.reader.records(ctx, [record_id]).get(record_id) is None
    ):
        raise ActionNotFound(name)
    row = ctx.db.get(
        item.model, UUID(record_id), with_for_update=lock, populate_existing=True
    )
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionNotFound(name)
    return row, said


def secret_states(
    ctx: ListContext, item: Resource, record_id: str
) -> list[SecretState]:
    """Each hidden field of one record: Set or not, and since when."""
    out = []
    may_change = ctx.can(item.model.__kind__.change)
    for name, said in _secrets(item.model):
        row, _ = _secret_row(ctx, item, record_id, name, lock=False)
        is_set = getattr(row, name) is not None
        out.append(
            SecretState(
                name=name,
                label=said.label,
                is_set=is_set,
                changed=getattr(row, said.changed),
                may_change=may_change,
                may_show=is_set
                and bool(said.show)
                and ctx.can(said.show)
                and (item.show_guard is None or item.show_guard(ctx, row, name)),
                clearing=said.clearing,
            )
        )
    return out


def refused_secret(value: str) -> bool:
    """A mask or an already sealed text, which is never a new value."""
    return (
        looks_encrypted(value)
        or set(value.strip()) <= set("*•●·")
        or value.strip().lower() in _SHOWN_MASKS
    )


def tell_secret_written(
    ctx: ListContext, model: type, record_id: UUID, column: str
) -> None:
    """The owning module hears of it, as for a value given on its field."""
    for data in installed_datasets():
        item = getattr(data.reader, "resource", None)
        if item is not None and item.model is model:
            _tell_written(ctx, item, record_id, column)
            return


def write_secret(
    ctx: ListContext,
    item: Resource,
    record_id: str,
    name: str,
    value: str | None,
    version: str | None,
) -> bool:
    """Set a hidden field (``None``: clear it). An empty value keeps what is
    stored. ``version`` is the record's, as shown: a save in between is refused.
    Returns whether anything changed."""
    if not ctx.can(item.model.__kind__.change):
        raise ActionForbidden(name)
    if value is not None and not value.strip():
        return False
    if value is not None and refused_secret(value):
        raise FieldErrors({name: FIELD_ERROR_WORDS["not_offered"]})
    row, said = _secret_row(ctx, item, record_id, name, lock=True)
    life = item.model.__kind__.lifecycle
    if life.actions and not life.is_open(name, _as_text(getattr(row, life.column))):
        raise ActionRefused("not_offered")
    spec = item.kind.declared.spec
    assert spec.version is not None and spec.version.read is not None
    if version is None:
        raise ActionRefused("missing_version")
    if spec.version.read(ctx, record_id) != version:
        raise RecordChanged("the record changed since it was shown")
    if value is None:
        if not item.model.__table__.c[name].nullable:
            raise ActionRefused("not_offered")
        if getattr(row, name) is None:
            return False
        setattr(row, name, None)
        _record_cleared(ctx, item, record_id, name)
    else:
        put_secret(row, name, value)
    setattr(row, said.changed, ctx.now)
    _tell_written(ctx, item, UUID(record_id), name)
    ctx.db.flush()
    return True


def _tell_written(ctx: ListContext, item: Resource, record_id: UUID, name: str) -> None:
    """In the same save: an error here saves nothing."""
    if item.secret_written is not None:
        item.secret_written(ctx, record_id, name)


def _cleared_event(item: Resource) -> str:
    return f"{item.code}.secret_cleared"


def _record_cleared(
    ctx: ListContext, item: Resource, record_id: str, name: str
) -> None:
    signed = _actor(ctx.db)
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user" if signed is None else signed.actor_type,
        actor_id=ctx.actor_id,
        action=_cleared_event(item),
        entity_type=record_type(item.model.__table__),  # type: ignore[arg-type]
        entity_id=record_id,
        details={"field": name},
    )


SHOW_REASON: Final = SettingSpec(
    domain=SettingDomain("pages"),
    key="show_reason_needed",
    value_type=SettingValueType("boolean"),
    default=True,
    label="A reason is needed to show a hidden value",
    description="The reason is kept with the record of who looked.",
)
register_specs([SHOW_REASON])


class ShowReasonNeeded(Exception):
    """A hidden value was asked for without saying why."""


def show_reason_needed(db: Session, tenant_id: UUID) -> bool:
    return bool(resolve(db, SHOW_REASON, tenant_id=tenant_id))


def show_secret(
    ctx: ListContext, item: Resource, record_id: str, name: str, reason: str = ""
) -> str:
    """The text of a hidden field, for a person with its right whom the record's
    guard lets through. The record of it, with the reason, is written first:
    without it there is no answer."""
    row, said = _secret_row(ctx, item, record_id, name, lock=False)
    if not (said.show and ctx.can(said.show)):
        raise ActionNotFound(name)
    if item.show_guard is not None and not item.show_guard(ctx, row, name):
        raise ActionNotFound(name)
    reason = reason.strip()
    if not reason and show_reason_needed(ctx.db, ctx.tenant_id):
        raise ShowReasonNeeded(name)
    shown = SimpleNamespace(code=f"show_{name}", how=ActionKind.SHOW_SECRET)
    spec = item.kind.declared.spec
    _check_limit(ctx, spec.code, shown)  # type: ignore[arg-type]
    value = open_secret_of(row, name)
    if value is None:
        raise ActionNotFound(name)
    if _says(reason, value):  # the history must not hold the value itself
        raise ShowReasonNeeded(name)
    _record_line(ctx, spec.code, shown, record_id, reason[:200] or None)  # type: ignore[arg-type]
    return value


def _says(reason: str, value: str) -> bool:
    """Whether the reason holds the value, however it is spaced. A very short
    value only as a word of its own."""
    bare = re.sub(r"\W+", "", value).casefold()
    if len(bare) >= 4:
        return bare in re.sub(r"\W+", "", reason).casefold()
    return value.strip().casefold() in reason.casefold().split()


def _removed_event(line: Resource) -> str:
    return f"{line.code}.removed"


def _history_of_removed(
    ctx: ListContext, item: Resource, head: Any, line: Resource, stored: Any
) -> None:
    """What the removed line held, on the history of its record. The line's own
    history keeps only that it was deleted."""
    table = line.model.__table__
    assert isinstance(table, sa.Table)
    held = {
        name: _as_text(getattr(stored, name))
        for name in _line_names(line)
        if name in table.c and not is_private(table.c[name])
    }
    signed = _actor(ctx.db)
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user" if signed is None else signed.actor_type,
        actor_id=ctx.actor_id,
        action=_removed_event(line),
        entity_type=record_type(item.model.__table__),  # type: ignore[arg-type]
        entity_id=str(head.id),
        details={"line": str(stored.id), "held": held},
    )


def _renumber(ctx: ListContext, line: Resource, order: list[UUID]) -> bool:
    """Number the lines 1, 2, ... in ``order``; whether any had to move."""
    name = line.model.__kind__.line
    rows = [ctx.db.get(line.model, own) for own in order]
    stored = [getattr(row, name) for row in rows]
    if stored == sorted(stored):
        return False
    # in two passes: a number is unique under its record at every moment
    above = max(stored)
    for start in (above, 0):
        for place, row in enumerate(rows, start=1):
            setattr(row, name, start + place)
            ctx.db.flush()
    return True


def _transfer_rights(kind: Any, named: set[str], rights: list[PermissionSpec]) -> None:
    """The rights to take records out and to load them: each by the name of the
    right itself as its code role, so no role holds one until an administrator
    gives it, and an "everything" grant never picks it up."""
    for code, text in (
        (kind.export_right, "Export"),
        (kind.import_right, "Import"),
    ):
        if code and code not in named:
            named.add(code)
            rights.append(
                PermissionSpec(
                    code=code,
                    description=f"{text} {kind.plural.lower()}.",
                    default_roles=(code,),
                    sensitive=True,
                )
            )


def _audience_words(said: Any) -> tuple[str, ...]:
    gives = said.changes or said.secrets or said.attaches
    return (
        "",
        *(("change",) if gives else ()),
        *(("create",) if said.creates else ()),
        *said.actions,
        *said.does,
    )


def _audience_rights(kind: Any, named: set[str], rights: list[PermissionSpec]) -> None:
    """The rights of the audiences a kind is shown to. No staff role holds one;
    the sign-in of that audience gives them (``audience_rights``)."""
    for said in kind.shown:
        for action_code in _audience_words(said):
            code = kind.audience_right(said.audience, action_code)
            if code not in named:
                named.add(code)
                rights.append(
                    PermissionSpec(
                        code=code,
                        description=f"{said.audience}: {action_code or 'see'} "
                        f"own {kind.plural.lower()}.",
                        default_roles=(code,),
                        sensitive=True,
                        audience=said.audience,
                    )
                )


def rights_by_design(resources: Iterable[Any]) -> set[str]:
    """The declared rights no staff role is meant to start with: taking a kind's
    records out and loading them, and what an audience has on its own."""
    found: set[str] = set()
    for resource in resources:
        kind = resource.model.__kind__
        found |= {code for code in (kind.export_right, kind.import_right) if code}
        for said in kind.shown:
            found |= {
                kind.audience_right(said.audience, action_code)
                for action_code in _audience_words(said)
            }
    return found


def _holds_party(column: Any) -> bool:
    """The column is a party's id: its key says so."""
    return any(
        key.target_fullname.split(".")[-2:] == ["parties", "id"]
        for key in column.foreign_keys
    )


def _check_owner(kind: Any, shown: Any, column: Any) -> None:
    """A new record of one's own needs a column that can be filled from the
    sign-in: a link to the person's account, or, for staff, their party."""
    said = field_of(column)
    # a link to another module's kind says it as well as one inside the module
    name = owner_kind(said)
    target = kind_named(name) if name else None
    if shown.audience == OWN:
        if target is not None and "party_id" in target[1].c:
            return
        if (said is None or not said.link) and _holds_party(column):
            return
    elif target is not None:
        return
    raise ValueError(f"{kind.code}: {column.name!r} can't say whose a new record is")


def _check_chosen(kind: Any, table: Any, data: Mapping[str, Dataset]) -> None:
    """Another audience chooses a record only from data that is shown to it."""
    steps = {s.code: s for s in kind.record_actions}
    for shown in kind.shown:
        asked = [table.c[name] for name in (*shown.changes, *shown.creates)]
        for code in shown.actions:
            asked += [table.c[name] for name in steps[code].own_sets]
            asked += [
                mapped.column
                for _, mapped in steps[code].ask
                if not isinstance(mapped, Suggested | HiddenAnswer | FileAnswer)
            ]
        if shown.creates and shown.account:
            _check_owner(kind, shown, table.c[shown.account])
        for column in asked:
            said = field_of(column)
            code = owner_kind(said)
            if not code:
                continue
            chosen = data.get(_linked_data(code, said))
            linked = kind_named(code)
            theirs = None
            if chosen and linked:
                theirs = next(
                    (s for s in linked[0].shown if s.audience == shown.audience), None
                )
            spoken = chosen.shown_as if chosen is not None else ""
            named = spoken or (linked[0].title if linked else "")
            if theirs and named not in theirs.fields:
                raise ValueError(
                    f"{kind.code}: {shown.audience} chooses by {named!r}, "
                    "which is not shown to them"
                )
            readers = () if chosen is None else chosen.shown_to
            if chosen and all(s.audience != shown.audience for s in readers):
                raise ValueError(
                    f"{kind.code}: {shown.audience} can't choose from {chosen.code}"
                )


def _check_name_lists() -> None:
    """A listed name of a module that describes its records is one of them; a
    wrong name would give nothing and say nothing."""
    known: dict[str, set[str]] = {}
    for table, (kind, _) in kinds_by_table().items():
        module = table.split(".", 1)[0].removeprefix("mod_")
        known.setdefault(module, set()).add(kind.code)
    for named in NAME_LISTS:
        module, code = named.split(".")
        if module in known and code not in known[module]:
            raise ValueError(f"NAME_LISTS: {module!r} has no kind {code!r}")


def _own_accounts_only() -> list[str]:
    """The kinds customers see by an account that says no need and not why."""
    return sorted(
        {
            kind.code
            for kind in _loaded_kinds()
            for said in kind.shown
            if said.audience == CUSTOMER
            and (said.account or said.through)
            and not (said.needs or said.own_only)
        }
    )


def check_narrowed_links() -> None:
    """Every ``link(only=)`` of a loaded record or question names filters its
    target's data has, and every link another audience is asked for has a target
    that is shown to it; asked at start, once everything is composed. A target
    whose module is off offers nothing."""
    _check_name_lists()
    if silent := _own_accounts_only():
        logger.warning(
            "shown to customers with no need, so to their own accounts only: %s",
            ", ".join(silent),
        )
    data = {found.code: found for found in installed_datasets()}
    for found in data.values():
        item = getattr(found.reader, "resource", None)
        if item is None:
            continue
        kind = item.model.__kind__
        table = item.model.__table__
        asked = [(c.name, field_of(c)) for c in table.columns]
        asked += [
            (f"{step.code}.{name}", field_of(mapped.column))
            for step in kind.record_actions
            for name, mapped in step.ask
            if not isinstance(mapped, Suggested | HiddenAnswer | FileAnswer)
        ]
        _check_chosen(kind, table, data)
        for name, said in asked:
            if said is None or not said.only or said.of:
                continue
            target = said.link or said.outside.kind  # type: ignore[union-attr]
            chosen = data.get(_linked_data(target, said))
            if chosen is None:
                continue
            known = {one.name for one in chosen.filters}
            if unknown := sorted({n for n, _ in said.only} - known):
                raise ValueError(
                    f"{kind.code}.{name}: only= names no filter of "
                    f"{chosen.code}: {unknown}"
                )


def loaded_resources() -> tuple[Resource, ...]:
    """The records of every loaded module."""
    try:
        datasets = installed_datasets()
    except ContributionError:
        return ()
    found = (getattr(data.reader, "resource", None) for data in datasets)
    return tuple(item for item in found if item is not None)


def resource_named(code: str) -> Resource:
    """The record page of a loaded module that code names by ``module.kind``.
    A wrong name raises: looked up with a default, it would pass in silence."""
    for item in loaded_resources():
        if item.code == code:
            return item
    raise LookupError(f"no loaded module has a record named {code!r}")


def shown_resources(audience: str) -> tuple[Resource, ...]:
    """The loaded records that are shown to ``audience``."""
    try:
        datasets = installed_datasets()
    except ContributionError:
        return ()
    found = (getattr(data.reader, "resource", None) for data in datasets)
    return tuple(
        item
        for item in found
        if item is not None
        and any(s.audience == audience for s in item.model.__kind__.shown)
    )


def audience_rights(audience: str) -> frozenset[str]:
    """Every right the loaded definitions declare for ``audience``. A sign-in
    gets them through ``portal_auth.rights_of``, which holds back what the
    company has not switched on."""
    shown = frozenset(
        item.model.__kind__.audience_right(audience, code)
        for item in shown_resources(audience)
        for said in item.model.__kind__.shown
        if said.audience == audience
        for code in (
            *_audience_words(said),
            *(p.code for p in item.papers if audience in p.audiences),
            *(("answer",) if audience in (item.asked_forms or {}) else ()),
        )
    )
    return shown | frozenset(
        kind.audience_right(audience, "name")
        for kind in _loaded_kinds()
        if audience in named_to(kind)
    )


def loaded_kinds() -> tuple[Any, ...]:
    """The kinds of every installed record."""
    return _loaded_kinds()


def _loaded_kinds() -> tuple[Any, ...]:
    try:
        datasets = installed_datasets()
    except ContributionError:
        return ()
    found = (getattr(data.reader, "resource", None) for data in datasets)
    return tuple(item.model.__kind__ for item in found if item is not None)


def _of_kernel(model: type) -> bool:
    return model.__module__.startswith("dotmac_kernel.")


def module_manifest(
    *resources: Resource | Block, resource_surface: str = "staff", **declared: Any
) -> ModuleManifest:
    """A module's manifest with everything its resources bring: data, lists,
    pages, API, words, rights, tables. ``declared`` is what only the
    module can say (code, version, migrations) and whatever it adds.
    ``resource_surface`` names the surface of the record pages, for a module
    that already declares a "staff" surface of its own."""
    made = [r for r in resources if isinstance(r, Resource)]
    made += [line for r in list(made) for line in r.lines if line not in made]
    blocks = [r for r in resources if isinstance(r, Block)]
    every: list[Resource | Block] = [*made, *blocks]

    def add(name: str, items: Sequence[Any]) -> None:
        held = tuple(declared.get(name, ()))
        declared[name] = (*held, *(x for x in items if x not in held))

    add("asks", [asked for r in made for asked in r.asks])
    add(
        "asks",
        [
            asked
            for r in made
            for step in r.model.__kind__.lifecycle.actions
            for asked in step.asks
        ],
    )
    add("datasets", [r.data for r in made])
    add("lists", [r.kind.declared.spec for r in made])
    add("column_catalogues", [r.kind.declared.catalogue for r in made])
    add("records", [r.record for r in made])
    add("api_routers", [r.api for r in every])
    add("words", [word for r in every for word in r.words])
    add("added_fields", [b.added for b in blocks])
    add("web_surfaces", _surfaces(made, resource_surface))
    add("tables", [r.model.__tablename__ for r in every if not _of_kernel(r.model)])
    add("audit_actions", [_removed_event(r) for r in made if r.model.__kind__.numbered])
    add("audit_actions", [_cleared_event(r) for r in made if _secrets(r.model)])
    add(
        "audit_actions",
        [action for r in made if (action := getattr(r.data.reader, "recorded", ""))],
    )

    named = {p.code for p in declared.get("permissions", ())}
    rights: list[PermissionSpec] = []

    def right(
        code: str, text: str, opens: tuple[str, ...] = (), *, staff: bool = False
    ) -> None:
        if code not in named:
            named.add(code)
            roles = ("admin", STAFF_ROLE) if staff else ("admin",)
            rights.append(
                PermissionSpec(
                    code=code, description=text, default_roles=roles, opens=opens
                )
            )

    for r in every:
        kind = r.model.__kind__
        right(kind.read, f"See {kind.plural.lower()}.", staff=kind.staff_reads)
        right(kind.change, f"Add and change {kind.plural.lower()}.", (kind.read,))
        if isinstance(r, Resource):
            _transfer_rights(kind, named, rights)
            _audience_rights(kind, named, rights)
        for step in kind.lifecycle.actions:
            right(step.right, f"{step.label}: {kind.plural.lower()}.", (kind.read,))
    for r in made:
        kind = r.model.__kind__
        for _, said in _secrets(r.model):
            if said.show:
                label = f"Show the {said.label.lower()} of {kind.plural.lower()}."
                right(said.show, label, (kind.read,))
        table = r.model.__table__
        assert isinstance(table, sa.Table)
        for name, code in restricted_columns(table).items():
            label = f"See and change the {_label(table, name).lower()} of "
            right(code, f"{label}{kind.plural.lower()}.", (kind.read,))
    add("permissions", rights)
    # A right that shows a hidden password or number, whether made here or said
    # by the module, is sensitive: given by name, never with a level. A
    # sensitive right opens nothing, so seeing the record is its own right.
    shows = {said.show for r in every for _, said in _secrets(r.model) if said.show}
    declared["permissions"] = tuple(
        replace(p, sensitive=True, opens=()) if p.code in shows else p
        for p in declared["permissions"]
    )

    # a screen over a kernel table owns no table and orders no migration
    tables = {r.model.__tablename__: r.model for r in every if not _of_kernel(r.model)}
    needs = []
    for model in tables.values():
        rules = rules_of(model.__table__)  # type: ignore[arg-type]
        if rules is not None and rules.no_circle:
            needs.append(TREE_GUARD_V1.name)
        links = outside_links_of(model.__table__)  # type: ignore[arg-type]
        needs += [said.prerequisite for said in links.values()]
        extends = model.__kind__.extends
        if extends:
            needs.append(extends.prerequisite)
    if any(_secrets(r.model) for r in made):
        needs.append("app_key_guard.v1")
    add("requires", list(dict.fromkeys(needs)))

    if declared.get("money_tables"):
        # written by commands only; an "open" table names its other writers
        money = {
            item.table
            for item in declared["money_tables"]
            if item.kind in ("money", "quantity") and item.status == "road"
        }
        for r in made:
            forms = (r.kind.create, r.kind.change)
            if r.model.__tablename__ not in money or not r.steps:
                continue
            pairs = zip(forms, r.own, strict=True)
            if any(shown and not own for shown, own in pairs):
                raise ValueError(
                    f"{r.code}: it holds money and has steps: give create= and "
                    "change= as its money command, or leave its forms off"
                )
        # A module that states money tables states these too: records without a
        # money field. One with a money field is the module's own to state.
        stated = {item.table for item in declared["money_tables"]}
        add(
            "money_tables",
            [
                MoneyTable(
                    name,
                    "reference",
                    reason="records without figures of money",
                    kind="reference",
                )
                for name, model in tables.items()
                if name not in stated
                and not any(
                    (said := field_of(c)) and said.currency
                    for c in model.__table__.columns
                )
            ],
        )
    return ModuleManifest(**declared)


def with_resources(base: ModuleManifest, *resources: Resource) -> ModuleManifest:
    """``base`` with further records, for a part only some applications compose:
    their lists, pages, API, words and rights, on the module's own staff pages.
    A module has one surface of a kind, so the new pages join it."""
    declared = {f.name: getattr(base, f.name) for f in record_fields(base) if f.init}
    held = list(declared.pop("web_surfaces", ()))
    made = module_manifest(*resources, **declared)
    for surface in made.web_surfaces:
        at = next(
            (
                n
                for n, one in enumerate(held)
                if (one.code, one.facet) == (surface.code, surface.facet)
            ),
            None,
        )
        if at is None:
            held.append(surface)
            continue
        one = held[at]
        after = max((item.order for item in one.navigation), default=99) + 1
        held[at] = replace(
            one,
            routers=(*one.routers, *surface.routers),
            navigation=(
                *one.navigation,
                *(
                    replace(item, order=after + n)
                    for n, item in enumerate(surface.navigation)
                ),
            ),
            pages=(*one.pages, *surface.pages),
        )
    return replace(made, web_surfaces=tuple(held))


def _surfaces(
    resources: Sequence[Resource], code: str
) -> tuple[WebSurfaceContribution, ...]:
    if not resources:
        return ()
    pages = []
    navigation = []
    for order, item in enumerate(resources):
        spec = item.kind.declared.spec
        kind = item.model.__kind__
        pages += [
            WebPage(spec.route, _word(item.code, "many", kind.plural)),
            WebPage(item.record.route, item.record.name),
        ]
        if kind.parent:  # a child is reached through its parent, not the menu
            continue
        navigation.append(
            WebNavItem(
                code=item.code,
                region="primary",
                label=None,
                route_name=spec.route,
                order=100 + order,
            )
        )
    return (
        WebSurfaceContribution(
            code=code,
            facet="staff_admin",
            routers=tuple(r.web for r in resources),
            navigation=tuple(navigation),
            pages=tuple(pages),
            supported_ui_contract_versions=frozenset({1}),
        ),
    )


# ── the API ─────────────────────────────────────────────────────────────────


def _record_reads(request: Request) -> tuple[str, ...]:
    """Which right reads each kind of record, from where the pages take it."""
    registry = getattr(request.app.state, "record_registry", None)
    return tuple(registry.read_permissions().values()) if registry else ()


def api_context(
    db: Session,
    tenant: Any,
    party: Any,
    item: Resource,
    *,
    reads: Iterable[str] | None = None,
) -> ListContext:
    """The same person, with the same rights, as the pages see. ``reads``: what
    reads each kind of record; a form's and a data rule's questions and a box
    that names a record ask it. Not given: the installed kinds' rights."""
    spec = item.kind.declared.spec
    codes = {spec.read, *(installed_record_reads() if reads is None else reads)}
    for one in spec.actions:
        codes.update(rights_of(one.permission))
    if spec.version is not None:
        codes.update(spec.version.rights)
    codes.update(getattr(spec.reader, "permissions", ()))
    codes.update(c.permission for c in item.data.columns if c.permission)
    codes.update(said.show for _, said in _secrets(item.model) if said.show)
    if item.asks_rights is not None:
        codes.update(item.asks_rights())
    for line in item.lines:
        for one in line.kind.declared.spec.actions:
            codes.update(rights_of(one.permission))
        codes.add(line.kind.declared.spec.read)
        codes.update(c.permission for c in line.data.columns if c.permission)
    return _context(db, tenant, party, codes)


def readable_by(
    ctx: ListContext, person_id: UUID, code: str, record_ids: Sequence[str]
) -> Mapping[str, Any]:
    """Of these records, the ones that member of staff may open with their own
    rights, read the way their page reads them."""
    item = next((one for one in loaded_resources() if one.code == code), None)
    found = person_now(ctx.db, ctx.tenant_id, person_id, STAFF)
    if item is None or found is None:
        return {}
    held = set(found.permissions)
    if found.all_permissions:  # everything but the sensitive, as everywhere
        rights = active_permissions()
        held.update(c for c in rights.codes() if not rights.require(c).sensitive)
    spec = item.kind.declared.spec
    there = replace(
        ctx,
        actor=ctx.db.get(Party, person_id),
        actor_id=str(person_id),
        permissions=frozenset(held),
    )
    if not there.can(spec.read):
        return {}
    return spec.reader.records(there, list(record_ids))


def may_open(ctx: ListContext, person_id: UUID, code: str, record_id: UUID) -> bool:
    return str(record_id) in readable_by(ctx, person_id, code, [str(record_id)])


def mention(
    ctx: ListContext, code: str, record_id: UUID, person_ids: Sequence[UUID]
) -> None:
    """Mention people on a record; refused for anybody who may not open it."""
    road = record_comments_road()
    if not person_ids:
        return
    if road is None or not all(
        may_open(ctx, person, code, record_id) for person in person_ids
    ):
        raise CommentRefused("Only somebody who may open this record is mentioned.")
    road.mention(ctx, code, record_id, person_ids)


def people_to_mention(ctx: ListContext) -> list[tuple[str, str]]:
    """The staff there are, but for the writer. Who may open the record is
    checked when the mention is made."""
    rows = ctx.db.execute(
        current_staff(ctx.db, ctx.tenant_id).order_by(Party.display_name)
    )
    return [(str(i), name) for i, name in rows if str(i) != ctx.actor_id]


def _context(db: Session, tenant: Any, party: Any, codes: set[str]) -> ListContext:
    return ListContext(
        db=db,
        tenant_id=tenant.id,
        actor=party,
        actor_id=str(party.id),
        now=datetime.now(UTC),
        permissions=authorized_codes(db, tenant=tenant, party=party, codes=codes),
        audience=STAFF,
    )


def _text(value: object) -> str:
    """A caller's value as a form would post it; an exact figure comes as text."""
    if value is None or value is False:
        return ""
    if value is True:
        return "1"
    if isinstance(value, float):
        raise HTTPException(422, "Send figures with decimals as text")
    if isinstance(value, dict | list):
        raise HTTPException(422, "A value is text, a whole number, yes or no")
    return str(value)


def send(
    ctx: ListContext,
    item: Resource,
    action_code: str,
    record_id: str | None,
    given: Mapping[str, str],
    version: str | None,
    *,
    key: str,
) -> str | None:
    """What a form posts, from a caller who names only what they set: the rest is
    filled as the form would open. Returns the record's id."""
    spec = item.kind.declared.spec
    try:
        one = spec.action(action_code)
    except KeyError:
        raise ActionNotFound(action_code) from None
    offered = (
        tuple(f.name for f in one.fields)
        if one.offered is None
        else one.offered(ctx, record_id)
    )
    if extra := sorted(set(given) - set(offered)):
        # not a field of this action, or one this person may not write
        word = FIELD_ERROR_WORDS["not_offered"]
        raise FieldErrors(dict.fromkeys(extra, word))
    opened: dict[str, str] = {}
    if record_id is not None and one.initial is not None:
        opened = dict(one.initial(ctx, {"id": record_id}))
    elif record_id is None and one.start is not None:
        opened = dict(one.start(ctx))
    values = {n: given.get(n, opened.get(n, "")) for n in offered}
    done = run_action(ctx, spec, action_code, record_id or "", values, version, key=key)
    return record_id or getattr(done, "record_id", None)


def _refusal(error: Exception) -> HTTPException:
    """One answer per refusal, in the words the pages use."""
    if isinstance(error, FieldErrors):
        return HTTPException(
            422,
            {
                "errors": {
                    name: {
                        "word": e.word.message_id,
                        "text": e.word.default.format(**e.params),
                    }
                    for name, e in error.errors.items()
                }
            },
        )
    if isinstance(error, ActionForbidden | ActionNotFound):
        return HTTPException(404, _NOT_AVAILABLE)
    if isinstance(error, RecordChanged):
        return HTTPException(409, "The record changed since it was read")
    assert isinstance(error, ActionRefused)
    word = error.word
    return HTTPException(
        409,
        {"word": error.reason, "text": error.reason if word is None else word.default},
    )


_REFUSALS = (
    FieldErrors,
    ActionForbidden,
    ActionNotFound,
    RecordChanged,
    ActionRefused,
)


def _lines(given: object) -> dict[str, list[dict[str, str]]]:
    if not isinstance(given, dict) or not all(
        isinstance(rows, list) and all(isinstance(row, dict) for row in rows)
        for rows in given.values()
    ):
        raise HTTPException(422, "Lines are a list of records for each line kind")
    return {
        code: [{n: _text(v) for n, v in row.items()} for row in rows]
        for code, rows in given.items()
    }


def _serve_comments(web: APIRouter, path: str, kind: Any, spec: Any, code: str) -> None:
    """Writing on a record asks for its change right, and to see the record."""
    # a note between staff never reaches the person a private record is about
    outside = (
        frozenset()
        if never_outward(kind.code)
        else frozenset(s.audience for s in kind.shown) & OTHERS
    )

    async def save(
        request: Request,
        record_id: UUID,
        db: Session = Depends(get_db),
        tenant: Any = Depends(require_tenant),
        party: Any = Depends(require_web_party),
    ) -> Response:
        form = await request.form()
        road = record_comments_road()
        ctx = _context(db, tenant, party, {kind.read, kind.change})
        if road is None or spec.reader.records(ctx, [str(record_id)]) == {}:
            raise HTTPException(404, _NOT_AVAILABLE)
        which = request.path_params.get("comment_id")
        body = str(form.get("body", ""))
        named = [str(value) for value in form.getlist("mention") if value]
        audiences = [n.removeprefix("to_") for n in form if n.startswith("to_")]
        if not outside.issuperset(audiences):
            raise HTTPException(409, "These records are not shown to them.")
        try:
            if which is None:
                mention(ctx, code, record_id, [UUID(one) for one in named])
                road.add(ctx, code, record_id, body, audiences)
            elif "hide" in form:
                road.hide(ctx, code, record_id, UUID(which))
            else:
                road.change(
                    ctx,
                    code,
                    record_id,
                    UUID(which),
                    None if "remove" in form else body,
                )
        except CommentRefused as refused:
            raise HTTPException(409, str(refused)) from None
        return RedirectResponse(
            request.url.path.rsplit("/comments", 1)[0], status_code=303
        )

    name = f"{kind.code.replace('.', '_')}_comment"
    for suffix, route in (("", name), ("/{comment_id:uuid}", f"{name}_change")):
        web.add_api_route(
            path + suffix,
            save,
            methods=["POST"],
            name=route,
            include_in_schema=False,
            dependencies=[
                Depends(require_web_permission(kind.read, kind.change)),
            ],
        )


def _serve_block(item: Block, prefix: str) -> None:
    def put(
        record_id: UUID,
        body: dict[str, Any],
        request: Request,
        db: Session = Depends(get_db),
        tenant: Any = Depends(require_tenant),
        party: Any = Depends(require_user_auth),
        if_match: str = Header(),
    ) -> dict[str, Any]:
        kind = item.model.__kind__
        ctx = _context(db, tenant, party, {kind.read, kind.change, item.owner})
        given = {name: _text(value) for name, value in body.items()}
        try:
            save_block(ctx, item, record_id, given, if_match)
        except _REFUSALS as error:
            raise _refusal(error) from None
        return {"id": str(record_id)}

    def read(
        record_id: UUID,
        db: Session = Depends(get_db),
        tenant: Any = Depends(require_tenant),
        party: Any = Depends(require_user_auth),
    ) -> dict[str, Any]:
        kind = item.model.__kind__
        ctx = _context(db, tenant, party, {kind.read, item.owner})
        assert kind.extends
        if not (
            ctx.can(kind.read)
            and ctx.can(item.owner)
            and _may_see(ctx, kind.extends.kind, record_id)
        ):
            raise HTTPException(404, _NOT_AVAILABLE)
        values, version = block_row(ctx, item, record_id)
        return {"record": values, "version": version}

    item.api.add_api_route(
        f"{prefix}/{{record_id}}",
        read,
        methods=["GET"],
        name=f"{item.code.replace('.', '_')}_read",
    )
    item.api.add_api_route(
        f"{prefix}/{{record_id}}",
        put,
        methods=["PUT"],
        name=f"{item.code.replace('.', '_')}_save",
    )


def _serve_api(item: Resource, prefix: str) -> None:
    api = item.api

    def who(
        request: Request,
        db: Session = Depends(get_db),
        tenant: Any = Depends(require_tenant),
        party: Any = Depends(require_user_auth),
    ) -> ListContext:
        return api_context(db, tenant, party, item, reads=_record_reads(request))

    def read(record_id: str, ctx: ListContext = Depends(who)) -> dict[str, Any]:
        spec = item.kind.declared.spec
        if not ctx.can(spec.read):
            raise HTTPException(404, _NOT_AVAILABLE)
        row = spec.reader.records(ctx, [record_id]).get(record_id)
        if row is None:
            raise HTTPException(404, _NOT_AVAILABLE)
        version = None
        if spec.version is not None and spec.version.read is not None:
            version = spec.version.read(ctx, record_id)
        answer: dict[str, Any] = {"record": dict(row), "version": version}
        if own_fields(ctx, item):
            answer["fields"] = own_values(ctx, item, UUID(record_id))[0]
        if _secrets(item.model):
            answer["secrets"] = {
                state.name: {"set": state.is_set, "changed": state.changed}
                for state in secret_states(ctx, item, record_id)
            }
        return answer

    def run(
        ctx: ListContext,
        action_code: str,
        record_id: str | None,
        body: Mapping[str, Any],
        version: str | None,
        key: str,
    ) -> dict[str, Any]:
        body = dict(body)
        # "": show what an action would do; the seal that answers confirms it
        seal = body.pop("_seal", None)
        lines = body.pop("lines", None) if action_code in ("create", "change") else None
        several = many_asked(item, action_code)
        several = (*several, "asked", "new_lines")
        given = {
            name: json.dumps(value) if name in several else _text(value)
            for name, value in body.items()
        }
        if action_code not in ("create", "change") and "lines" in body:
            given["lines"] = json.dumps(body["lines"], default=str)
        # the organisation's own fields go with the record that is made or changed
        mine = {
            name: given.pop(name)
            for name in list(given)
            if action_code in ("create", "change") and name.startswith("own_")
        }
        try:
            with asking(None if seal is None else str(seal)):
                if mine or (action_code == "create" and own_fields(ctx, item)):
                    held = "new"
                    if record_id is not None:
                        try:
                            held = own_values(ctx, item, UUID(record_id))[1]
                        except ValueError:
                            raise HTTPException(404, _NOT_AVAILABLE) from None
                    made = save_parts(
                        ctx,
                        item,
                        record_id,
                        lambda: send(
                            ctx, item, action_code, record_id, given, version, key=key
                        ),
                        {} if lines is None else _lines(lines),
                        {OWN_BLOCK: {**mine, "version": held}},
                        key=key,
                    )
                elif lines is None:
                    made = send(
                        ctx, item, action_code, record_id, given, version, key=key
                    )
                else:
                    made = save(
                        ctx, item, record_id, given, _lines(lines), version, key=key
                    )
        except PreviewRefused as refused:
            raise HTTPException(409, str(refused)) from None
        except PreviewAsked as shown:
            return {"preview": asdict(shown.preview), "differs": shown.differs}
        except NothingChanged:
            made = record_id
        except _REFUSALS as error:
            raise _refusal(error) from None
        return {"id": made}

    def create(
        body: dict[str, Any],
        ctx: ListContext = Depends(who),
        idempotency_key: str = Header(),
    ) -> dict[str, Any]:
        return run(ctx, "create", None, body, None, idempotency_key)

    def change(
        record_id: str,
        body: dict[str, Any],
        ctx: ListContext = Depends(who),
        idempotency_key: str = Header(),
        if_match: str = Header(),
    ) -> dict[str, Any]:
        return run(ctx, "change", record_id, body, if_match, idempotency_key)

    def act(
        record_id: str,
        action_code: str,
        body: dict[str, Any],
        ctx: ListContext = Depends(who),
        idempotency_key: str = Header(),
        if_match: str = Header(),
    ) -> dict[str, Any]:
        return run(ctx, action_code, record_id, body, if_match, idempotency_key)

    name = item.code.replace(".", "_")
    if _secrets(item.model):
        _serve_secrets(item, prefix, who)
    api.add_api_route(
        f"{prefix}/{{record_id}}", read, methods=["GET"], name=f"{name}_read"
    )
    api.add_api_route(prefix, create, methods=["POST"], name=f"{name}_create")
    api.add_api_route(
        f"{prefix}/{{record_id}}", change, methods=["PATCH"], name=f"{name}_change"
    )
    api.add_api_route(
        f"{prefix}/{{record_id}}/{{action_code}}",
        act,
        methods=["POST"],
        name=f"{name}_action",
    )


def _serve_secrets(item: Resource, prefix: str, who: Any) -> None:
    def put(
        record_id: str,
        secret_name: str,
        body: dict[str, Any],
        ctx: ListContext = Depends(who),
        if_match: str = Header(),
    ) -> dict[str, Any]:
        value = body.get("value", "")
        if not isinstance(value, str):
            raise HTTPException(422, "The value is text")
        try:
            write_secret(ctx, item, record_id, secret_name, value, if_match)
        except _REFUSALS as error:
            raise _refusal(error) from None
        return {"id": record_id}

    def clear(
        record_id: str,
        secret_name: str,
        ctx: ListContext = Depends(who),
        if_match: str = Header(),
    ) -> dict[str, Any]:
        try:
            write_secret(ctx, item, record_id, secret_name, None, if_match)
        except _REFUSALS as error:
            raise _refusal(error) from None
        return {"id": record_id}

    def show(
        record_id: str,
        secret_name: str,
        response: Response,
        body: dict[str, Any] | None = None,
        ctx: ListContext = Depends(who),
    ) -> dict[str, str]:
        reason = (body or {}).get("reason", "")
        if not isinstance(reason, str):
            raise HTTPException(422, "The reason is text")
        try:
            value = show_secret(ctx, item, record_id, secret_name, reason)
        except ShowReasonNeeded:
            raise HTTPException(422, "Say why you need to see it") from None
        except _REFUSALS as error:
            raise _refusal(error) from None
        response.headers["Cache-Control"] = "no-store"
        return {"value": value}

    name = item.code.replace(".", "_")
    path = f"{prefix}/{{record_id}}/secrets/{{secret_name}}"
    item.api.add_api_route(path, put, methods=["PUT"], name=f"{name}_secret_set")
    item.api.add_api_route(path, clear, methods=["DELETE"], name=f"{name}_secret_clear")
    item.api.add_api_route(
        f"{path}/show", show, methods=["POST"], name=f"{name}_secret_show"
    )


# ── the import ──────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class RowRefused:
    row: int
    field: str
    word: str
    text: str


def import_rows(
    ctx: ListContext,
    item: Resource,
    rows: Sequence[Mapping[str, str]],
    *,
    key: str,
) -> tuple[list[str], list[RowRefused]]:
    """One new record per row, through the same action as the form. All or
    nothing: with a refusal, nothing is saved. Returns (new ids, refusals)."""
    made: list[str] = []
    refused: list[RowRefused] = []
    step = ctx.db.begin_nested()
    mine = {
        heading: f.name for f in own_fields(ctx, item) for heading in (f.name, f.label)
    }
    for number, row in enumerate(rows, start=1):
        given, unknown, own = {}, [], {}
        for heading, value in row.items():
            if heading in item.headings:
                given[item.headings[heading]] = value
            elif heading in mine:
                own[mine[heading]] = value
            else:
                unknown.append(heading)
        if unknown:
            refused += [
                RowRefused(number, h, "lists.field.not_offered", "Not a field")
                for h in unknown
            ]
            continue
        try:
            record_id = send(
                ctx, item, "create", None, given, None, key=f"{key}:{number}"
            )
            save_own_fields(ctx, item, UUID(str(record_id)), own, None, new=True)
        except FieldErrors as error:
            refused += [
                RowRefused(
                    number,
                    name,
                    e.word.message_id,
                    e.word.default.format(**e.params),
                )
                for name, e in error.errors.items()
            ]
        except (ActionForbidden, ActionNotFound):
            refused.append(RowRefused(number, "", "not_available", _NOT_AVAILABLE))
        except ActionRefused as error:
            text = error.reason if error.word is None else error.word.default
            refused.append(RowRefused(number, "", error.reason, text))
        else:
            made.append(str(record_id))
    if refused:
        step.rollback()
        return [], refused
    step.commit()
    return made, []


def private_words(
    ctx: ListContext, model: type[Record], record_id: UUID
) -> tuple[tuple[str, str], ...]:
    """``(label, value)`` of what a record's person wrote privately, for the
    screen on which it is decided: only to who decides this record now, by its
    process or by its deciding action, and the reading is written down."""
    from dotmac_kernel.waiting import decides_now

    item = resource_of(model.__kind__.code) or resource_of(_data_code(model.__kind__))
    names = sorted({n for said in model.__kind__.shown for n in said.private})
    row: Any = ctx.db.get(model, record_id)
    if row is None or row.tenant_id != ctx.tenant_id or not names:
        return ()
    if not decides_now(ctx, model, record_id):
        return ()
    table: Any = model.__table__
    found = []
    for name in names:
        held, value = field_of(table.c[name]), getattr(row, name)
        if held is not None and value not in (None, ""):
            found.append((held.label, str(value)))
    if found and item is not None:
        shown = SimpleNamespace(code="read_private", how=ActionKind.SHOW_SECRET)
        _record_line(ctx, item.kind.declared.spec.code, shown, str(record_id), None)  # type: ignore[arg-type]
    return tuple(found)


logger = logging.getLogger(__name__)

#: What waits for a signed-in person on a page that is no record's:
#: ``(db, tenant_id, person_id) -> [(words, route name, query)]``.
ElsewhereWaiting = Callable[[Session, UUID, UUID], Sequence[tuple[str, str, str]]]
_ELSEWHERE: list[ElsewhereWaiting] = []


def waits_elsewhere(said: ElsewhereWaiting) -> None:
    """Said once by the module that keeps such a page, as it is put together."""
    if said not in _ELSEWHERE:
        _ELSEWHERE.append(said)


def waiting_elsewhere(
    db: Session, tenant_id: UUID, person_id: UUID
) -> list[tuple[str, str, str]]:
    return [one for said in _ELSEWHERE for one in said(db, tenant_id, person_id)]


__all__ = [
    "FileRefusal",
    "FileTaken",
    "WholeFile",
    "waiting_elsewhere",
    "waits_elsewhere",
    "LinkedActions",
    "OwnPick",
    "linked_actions",
    "KeptFiles",
    "files_are_kept",
    "replace_staff_file",
    "AskedForm",
    "AskedOf",
    "answer_form",
    "asked_about",
    "asked_form",
    "record_about",
    "staff_context",
    "add_staff_file",
    "remove_staff_file",
    "staff_files_open",
    "Paper",
    "paper_of",
    "papers_for",
    "private_words",
    "for_own_record",
    "own_accounts",
    "still_offered",
    "tell_own_file",
    "OwnDetail",
    "OwnLink",
    "OwnTable",
    "MapPlace",
    "file_audiences",
    "mark_own_file",
    "mark_staff_file",
    "own_mark_audiences",
    "OutsideFigures",
    "outside_figures",
    "Block",
    "SHOW_REASON",
    "SecretState",
    "ShowGuard",
    "ShowReasonNeeded",
    "secret_fields",
    "secret_states",
    "show_reason_needed",
    "show_secret",
    "write_secret",
    "block_row",
    "own_values",
    "save_own_fields",
    "blocks_of",
    "kept_references",
    "line_rows",
    "loaded_resources",
    "resource_of",
    "save_parts",
    "totals",
    "Resource",
    "RowRefused",
    "api_context",
    "audience_rights",
    "block",
    "change_own",
    "create_own",
    "do_own",
    "OwnDo",
    "Place",
    "own_files_open",
    "own_files_removable",
    "remove_own",
    "own_version",
    "typed_own",
    "import_rows",
    "module_manifest",
    "with_resources",
    "resource",
    "resource_named",
    "save",
    "save_block",
    "send",
    "shown_resources",
]
