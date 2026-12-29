"""File layouts made on a page: draft, preview, publish, and the file.

The fields come from a data object (or a file kind it feeds) and are declared
there only; a layout stores field names and fixed text. A published version never
changes. Making layouts gives no right to make files, and the other way round:
a file needs read and export right on the data object and every field used
(``export_dataset``).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import claimed_job
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import (
    ContributionError,
    active_contributions,
    installed_file_feeds,
)
from dotmac_kernel.dataset_export import (
    ExportLayout,
    ExportSeen,
    LayoutPreview,
    export_dataset,
    preview_layout,
)
from dotmac_kernel.datasets import Use, asked_rights
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.list_export import (
    ExportAudit,
    ExportChanged,
    ExportRefused,
    ExportResult,
    record_export,
)
from dotmac_kernel.lists import ListContext
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.record_versions import require_same, stamp
from dotmac_kernel.report_declarations import LAYOUT_EXAMPLES_POINT, LayoutExample
from dotmac_kernel.settings_models import SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_reporting.access import SETTINGS_DOMAIN, may_filter, require_account
from dotmac_reporting.datasets import (
    Dataset,
    DatasetQuery,
    Viewer,
    app_zone,
    datasets,
)
from dotmac_reporting.errors import (
    LayoutRefused,
    ReportingConflict,
    ReportingNotFound,
    ReportingRefused,
)
from dotmac_reporting.exports import (
    NOT_AS_SEEN,
    PAGE,
    SameSnapshot,
    as_on_screen,
    require_staff,
)
from dotmac_reporting.layout_spec import Target, canonical, export_layout
from dotmac_reporting.models import FileLayout, FileLayoutSeen, FileLayoutVersion

MANAGE: Final = "reporting.layouts.manage"
_SHA: Final = re.compile(r"[0-9a-f]{64}")
_LAYOUT_CODE: Final = re.compile(r"[a-z][a-z0-9_.-]{0,119}")
LAYOUT_SAVED: Final = "reporting.layout.saved"
LAYOUT_PUBLISHED: Final = "reporting.layout.published"
#: Retired, or brought back.
LAYOUT_RETIRED: Final = "reporting.layout.retired"
AUDIT_ACTIONS: Final = (LAYOUT_SAVED, LAYOUT_PUBLISHED, LAYOUT_RETIRED)
PERMISSIONS: Final = (
    PermissionSpec(
        MANAGE, "Make and change file layouts", sensitive=True, default_roles=("admin",)
    ),
)
CONFIRM_SEEN: Final[SettingSpec[bool]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="layouts.confirm_seen",
    value_type=SettingValueType("boolean"),
    default=True,
    label="Confirm a changed layout before making a file",
    description="Each person confirms once per version that they saw the change.",
)
SIGNED_ONLY: Final[SettingSpec[str]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="layouts.signed_copy_only",
    value_type=SettingValueType("string"),
    default="",
    label="Layouts whose file needs a signed copy",
    description="Layout codes, separated by commas. Such a file is made only "
    "from a kept copy of a period that somebody signed off.",
)
register_specs([CONFIRM_SEEN, SIGNED_ONLY])


def needs_copy(db: Session, *, scope: TenantScope, code: str) -> bool:
    said = str(resolve(db, SIGNED_ONLY, tenant_id=scope.tenant_id) or "")
    return code in {item.strip() for item in said.split(",") if item.strip()}


@dataclass(frozen=True, slots=True)
class LayoutView:
    code: str
    name: str
    data: str
    #: ``None`` while nothing is published.
    version: int | None
    draft: Mapping[str, Any]
    previewed: str
    published: Mapping[str, Any] | None
    published_by: UUID | None
    published_at: datetime | None
    retired_on: date | None = None


@dataclass(frozen=True, slots=True)
class VersionView:
    version: int
    spec: Mapping[str, Any]
    published_by: UUID
    published_at: datetime


@dataclass(frozen=True, slots=True)
class MadeFile:
    result: ExportResult
    warnings: tuple[str, ...]


# -- what a layout can be for ------------------------------------------------


def _exportable() -> dict[str, Dataset]:
    return {item.code: item for item in datasets() if item.export_permission}


def find_target(code: str) -> Target | None:
    """A data object that can be exported, or a file kind one of them feeds."""
    for kind, feed in installed_file_feeds():
        if kind.code == code and feed.dataset in _exportable():
            return Target(
                code, code.replace("_", " ").capitalize(), kind.fields, kind.exact
            )
    dataset = _exportable().get(code)
    if dataset is None:
        return None
    return Target(dataset.code, dataset.label, dataset.columns, dataset=dataset)


def targets() -> tuple[Target, ...]:
    codes = [kind.code for kind, _ in installed_file_feeds()] + list(_exportable())
    found = (find_target(code) for code in dict.fromkeys(codes))
    return tuple(item for item in found if item is not None)


def _fed_by(code: str) -> list[str]:
    """The data objects behind a layout's ``data``: a kind's, or itself."""
    fed = [feed.dataset for kind, feed in installed_file_feeds() if kind.code == code]
    return fed or [code]


def sources_of(code: str, viewer: Viewer) -> tuple[Dataset, ...]:
    """The data objects a file of ``code`` (kind or object) can be made from by
    this person: those they may read and export."""
    found = []
    for name in _fed_by(code):
        dataset = _exportable().get(name)
        if (
            dataset is not None
            and viewer.holds(dataset.permission)
            and viewer.holds(dataset.export_permission or "")
        ):
            found.append(dataset)
    return tuple(found)


# -- making and publishing ---------------------------------------------------


def _manage(db: Session, scope: TenantScope, viewer: Viewer) -> None:
    require_account(db, scope, viewer)
    if not viewer.holds(MANAGE):
        raise ReportingRefused("you may not change file layouts")


def _row(
    db: Session, scope: TenantScope, code: str, *, lock: bool = False
) -> FileLayout | None:
    statement = select(FileLayout).where(
        FileLayout.tenant_id == scope.tenant_id, FileLayout.code == code
    )
    return db.scalar(statement.with_for_update() if lock else statement)


def _require(db: Session, scope: TenantScope, code: str, **kw: Any) -> FileLayout:
    row = _row(db, scope, code, **kw)
    if row is None:
        raise ReportingNotFound("no layout of that name")
    return row


def _version(
    db: Session, scope: TenantScope, row: FileLayout
) -> FileLayoutVersion | None:
    return db.scalar(
        select(FileLayoutVersion)
        .where(
            FileLayoutVersion.tenant_id == scope.tenant_id,
            FileLayoutVersion.layout_id == row.id,
        )
        .order_by(FileLayoutVersion.version.desc())
        .limit(1)
    )


def _view(db: Session, scope: TenantScope, row: FileLayout) -> LayoutView:
    newest = _version(db, scope, row)
    return LayoutView(
        row.code,
        row.name or row.draft["name"],
        row.data,
        newest.version if newest else None,
        row.draft,
        row.previewed_sha or "",
        newest.spec if newest else None,
        newest.published_by if newest else None,
        newest.published_at if newest else None,
        row.retired_on,
    )


def digest(spec: Mapping[str, Any]) -> str:
    text = json.dumps(spec, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def _target(code: str) -> Target:
    target = find_target(code)
    if target is None:
        raise ReportingRefused("this data is not installed or cannot be exported")
    return target


def _audit(
    db: Session,
    scope: TenantScope,
    person: UUID,
    action: str,
    row: FileLayout,
    **details: Any,
) -> None:
    write_audit_event(
        db,
        tenant_id=scope.tenant_id,
        actor_type="user",
        actor_id=str(person),
        action=action,
        entity_type="reporting.layout",
        entity_id=str(row.id),
        details={"layout": row.code, "data": row.data, **details},
    )


def list_layouts(
    db: Session, *, scope: TenantScope, viewer: Viewer
) -> list[LayoutView]:
    _manage(db, scope, viewer)
    rows = db.scalars(
        select(FileLayout)
        .where(FileLayout.tenant_id == scope.tenant_id)
        .order_by(FileLayout.name, FileLayout.code)
    )
    return [_view(db, scope, row) for row in rows]


def examples(db: Session, *, scope: TenantScope, viewer: Viewer) -> list[LayoutExample]:
    """The loaded modules' examples whose data can be exported here."""
    _manage(db, scope, viewer)
    try:
        found = active_contributions(LAYOUT_EXAMPLES_POINT)
    except ContributionError:
        return []
    return sorted(
        (
            one
            for one in found
            if isinstance(one, LayoutExample) and find_target(one.data) is not None
        ),
        key=lambda one: one.code,
    )


def copy_example(
    db: Session,
    *,
    scope: TenantScope,
    viewer: Viewer,
    example: str,
    code: str,
    name: str,
) -> LayoutView:
    """A draft of the organisation's own, from an example: to be adapted,
    previewed and published like any other."""
    found = next(
        (
            one
            for one in examples(db, scope=scope, viewer=viewer)
            if one.code == example
        ),
        None,
    )
    if found is None:
        raise ReportingRefused("there is no such example here")
    if _row(db, scope, code) is not None:
        raise LayoutRefused("a layout of that code exists", "code")
    spec = found.spec(name)
    return save_draft(db, scope=scope, viewer=viewer, code=code, name=name, spec=spec)


def get_layout(
    db: Session, *, scope: TenantScope, viewer: Viewer, code: str
) -> LayoutView:
    _manage(db, scope, viewer)
    return _view(db, scope, _require(db, scope, code))


def _kept_filters(
    row: FileLayout | None,
    target: Target,
    viewer: Viewer,
    spec: Mapping[str, Any],
) -> Mapping[str, Any]:
    """``spec`` with the stored fixed filters the viewer may not use: the page
    never shows them, so a form sent without one did not ask to remove it."""
    dataset = target.dataset
    given = spec.get("filters") or {}
    if dataset is None or row is None or row.data != target.code:
        return spec
    stored: Mapping[str, Any] = row.draft.get("filters") or {}
    kept = {
        item.name: stored[item.name]
        for item in dataset.filters
        if item.name in stored
        and item.name not in given
        and not may_filter(dataset, viewer, item.name)
    }
    if not kept or not isinstance(given, Mapping):
        return spec  # ``canonical`` refuses what is not a filter
    return {**spec, "filters": {**given, **kept}}


def draft_stamp(draft: Mapping[str, Any]) -> str:
    """What an editor drew, as one word."""
    return stamp({"draft": draft})


def save_draft(
    db: Session,
    *,
    scope: TenantScope,
    viewer: Viewer,
    code: str,
    name: str,
    spec: Mapping[str, Any],
    seen: str | None = None,
) -> LayoutView:
    """Store a checked draft. Nothing is published and the preview starts over.
    ``seen``: the :func:`draft_stamp` of the draft the editor drew; a draft
    saved by somebody else since is not overwritten."""
    _manage(db, scope, viewer)
    target = _target(str(spec.get("data", "")))
    row = _row(db, scope, code, lock=True)
    if seen is not None and row is not None:
        try:
            require_same(draft_stamp(row.draft), seen)
        except ConflictError as refused:
            raise ReportingConflict(str(refused)) from None
    checked = canonical(
        {**_kept_filters(row, target, viewer, spec), "name": name}, target
    )
    # The kernel's own checks of the code, separator and columns.
    export_layout(code, 1, checked, target, [])
    if row is None:
        row = FileLayout(
            tenant_id=scope.tenant_id,
            code=code,
            data=target.code,
            draft=checked,
        )
        try:
            with db.begin_nested():
                db.add(row)
                db.flush()
        except IntegrityError:  # another request made it just now
            raise LayoutRefused("a layout of that code exists", "code") from None
    elif row.data != target.code and _version(db, scope, row) is not None:
        raise ReportingRefused("a published layout stays for the same data")
    row.data, row.draft, row.previewed_sha = target.code, checked, None
    db.flush()
    _audit(db, scope, viewer.person_id, LAYOUT_SAVED, row)
    return _view(db, scope, row)


def preview(
    db: Session, *, scope: TenantScope, viewer: Viewer, code: str
) -> tuple[LayoutPreview, str]:
    """The draft written from made-up examples, and the digest that publishing
    must name."""
    _manage(db, scope, viewer)
    row = _require(db, scope, code, lock=True)
    target = _target(row.data)
    spec = canonical(row.draft, target)
    layout = export_layout(code, 1, spec, target, [])
    try:
        made = preview_layout(
            db, scope.tenant_id, layout, target.fields, exact=target.exact
        )
    except ExportRefused as refused:
        raise ReportingRefused(str(refused)) from None
    row.previewed_sha = digest(spec)
    db.flush()
    return made, row.previewed_sha


def _take_name(db: Session, scope: TenantScope, row: FileLayout, name: str) -> None:
    """``name`` as the live name of ``row``: one published layout per name."""
    other = db.scalar(
        select(FileLayout.code).where(
            FileLayout.tenant_id == scope.tenant_id,
            FileLayout.id != row.id,
            func.lower(FileLayout.name) == func.lower(name),
        )
    )
    taken = LayoutRefused(f"another layout is called {name}", "name")
    if other is not None:
        raise taken
    try:
        with db.begin_nested():
            row.name = name
            db.flush()
    except IntegrityError:  # published by another request just now
        raise taken from None


def publish(
    db: Session,
    *,
    scope: TenantScope,
    viewer: Viewer,
    code: str,
    previewed: str,
    now: datetime,
    loaded: bool = False,
) -> LayoutView:
    """The previewed draft, exactly, as the next version."""
    _manage(db, scope, viewer)
    row = _require(db, scope, code, lock=True)
    if row.retired_on is not None:
        raise ReportingRefused("this layout is retired; bring it back first")
    target = _target(row.data)
    spec = canonical(row.draft, target)
    if not previewed or previewed != row.previewed_sha or previewed != digest(spec):
        raise ReportingConflict("preview the layout as it is now, then publish")
    newest = _version(db, scope, row)
    if newest is not None and newest.sha256 == previewed:
        raise ReportingRefused("nothing has changed since the published version")
    number = (newest.version if newest else 0) + 1
    _take_name(db, scope, row, spec["name"])
    db.add(
        FileLayoutVersion(
            tenant_id=scope.tenant_id,
            layout_id=row.id,
            version=number,
            spec=spec,
            sha256=previewed,
            published_by=viewer.person_id,
            published_at=now,
            loaded=loaded,
        )
    )
    db.flush()
    _audit(db, scope, viewer.person_id, LAYOUT_PUBLISHED, row, version=number)
    return _view(db, scope, row)


def retire(
    db: Session,
    *,
    scope: TenantScope,
    viewer: Viewer,
    code: str,
    retired: bool,
    now: datetime,
) -> LayoutView:
    """Retired: it stays with its versions and no new file is made with it.
    ``retired=False`` brings it back."""
    _manage(db, scope, viewer)
    row = _require(db, scope, code, lock=True)
    if (row.retired_on is not None) == retired:
        raise ReportingRefused("this is not possible for this one")
    row.retired_on = company_day(db, scope.tenant_id, now) if retired else None
    db.flush()
    _audit(db, scope, viewer.person_id, LAYOUT_RETIRED, row, retired=retired)
    return _view(db, scope, row)


def load_layout(
    db: Session,
    *,
    scope: TenantScope,
    viewer: Viewer,
    code: str,
    name: str,
    spec: Mapping[str, Any],
    now: datetime,
) -> LayoutView:
    """For an import tool: the same road as the page. Loading twice changes
    nothing, and a layout changed on the page is never overwritten."""
    _manage(db, scope, viewer)
    row = _row(db, scope, code, lock=True)
    if row is not None:
        newest = _version(db, scope, row)
        if newest is None or not newest.loaded or row.draft != newest.spec:
            return _view(db, scope, row)  # touched on the page
        loading = canonical({**spec, "name": name}, _target(str(spec.get("data"))))
        if newest.sha256 == digest(loading):
            return _view(db, scope, row)
    save_draft(db, scope=scope, viewer=viewer, code=code, name=name, spec=spec)
    _, seen = preview(db, scope=scope, viewer=viewer, code=code)
    return publish(
        db,
        scope=scope,
        viewer=viewer,
        code=code,
        previewed=seen,
        now=now,
        loaded=True,
    )


def history(
    db: Session, *, scope: TenantScope, viewer: Viewer, code: str
) -> list[VersionView]:
    """Every published version, newest first. For a manager, and for whoever
    may make files with it."""
    require_account(db, scope, viewer)
    row = _require(db, scope, code)
    if not viewer.holds(MANAGE) and not sources_of(row.data, viewer):
        raise ReportingNotFound("no layout of that name")
    rows = db.scalars(
        select(FileLayoutVersion)
        .where(
            FileLayoutVersion.tenant_id == scope.tenant_id,
            FileLayoutVersion.layout_id == row.id,
        )
        .order_by(FileLayoutVersion.version.desc())
    )
    return [
        VersionView(item.version, item.spec, item.published_by, item.published_at)
        for item in rows
    ]


# -- making a file -----------------------------------------------------------


def shown_token(result: ExportResult) -> str:
    """The number of lines, the totals and the content shown, as the form
    carries them."""
    totals = [[name, code, format(total, "f")] for name, code, total in result.totals]
    shown = [result.row_count, totals, result.content_sha256]
    return json.dumps(shown, separators=(",", ":"))


def read_token(token: str) -> tuple[int, tuple[tuple[str, str, Decimal], ...], str]:
    try:
        count, totals, content = json.loads(token)
        sums = tuple(
            (str(name), str(code), Decimal(total)) for name, code, total in totals
        )
        if (
            type(count) is not int
            or not all(total.is_finite() for _, _, total in sums)
            or not isinstance(content, str)
            or not _SHA.fullmatch(content)
        ):
            raise ValueError
        return count, sums, content
    except (ValueError, TypeError, InvalidOperation, RecursionError):
        raise ReportingRefused("show the number of lines again") from None


def offered(db: Session, *, scope: TenantScope, viewer: Viewer) -> list[LayoutView]:
    """The published layouts this person can make a file with."""
    require_account(db, scope, viewer)
    rows = db.scalars(
        select(FileLayout)
        .where(FileLayout.tenant_id == scope.tenant_id, FileLayout.retired_on.is_(None))
        .order_by(FileLayout.name, FileLayout.code)
    )
    views = (_view(db, scope, row) for row in rows if sources_of(row.data, viewer))
    return [view for view in views if view.version is not None]


def last_seen(
    db: Session, *, scope: TenantScope, viewer: Viewer, code: str
) -> int | None:
    """The newest version this person confirmed."""
    row = _require(db, scope, code)
    return db.scalar(
        select(func.max(FileLayoutSeen.version)).where(
            FileLayoutSeen.tenant_id == scope.tenant_id,
            FileLayoutSeen.layout_id == row.id,
            FileLayoutSeen.person_id == viewer.person_id,
        )
    )


def needs_seen(db: Session, *, scope: TenantScope, viewer: Viewer, code: str) -> bool:
    if not resolve(db, CONFIRM_SEEN, tenant_id=scope.tenant_id):
        return False
    view = _view(db, scope, _require(db, scope, code))
    seen = last_seen(db, scope=scope, viewer=viewer, code=code)
    # The first version changed nothing for anybody.
    return (view.version or 0) > max(seen or 0, 1)


def confirm_seen(
    db: Session,
    *,
    scope: TenantScope,
    viewer: Viewer,
    code: str,
    version: int,
    now: datetime,
) -> None:
    require_account(db, scope, viewer)
    row = _require(db, scope, code, lock=True)
    newest = _version(db, scope, row)
    if newest is None or newest.version != version or not sources_of(row.data, viewer):
        raise ReportingConflict("the layout changed; look at it again")
    if (last_seen(db, scope=scope, viewer=viewer, code=code) or 0) < version:
        db.add(
            FileLayoutSeen(
                tenant_id=scope.tenant_id,
                layout_id=row.id,
                version=version,
                person_id=viewer.person_id,
                seen_at=now,
            )
        )
        db.flush()


def layout_at(
    db: Session,
    *,
    scope: TenantScope,
    viewer: Viewer,
    code: str,
    version: int | None,
    dataset: Dataset,
    warnings: list[str],
    queued: bool = False,
    from_copy: bool = False,
) -> tuple[ExportLayout, Mapping[str, str]]:
    """The published layout ``code`` for ``dataset`` and its fixed filters.

    ``version`` is the one the person was shown: if another is published by
    now, or they have not confirmed a change, it is refused. ``queued`` takes
    the version a request fixed. A refusal leaves its audit line."""

    def refuse(
        why: str, error: ReportingRefused, number: int | None = None
    ) -> ReportingRefused:
        entry = ExportAudit(
            actor_id=str(viewer.person_id),
            job=claimed_job() or "",
            list_code=dataset.code,
            columns=(),
            filters={},
            searched=False,
            row_count=0,
            refused=why,
            layout=code if _LAYOUT_CODE.fullmatch(code) else "",
            layout_version=number,
        )
        record_export(db, scope.tenant_id, entry)
        return error

    row = _row(db, scope, code)
    if row is None:
        raise refuse("layout", ReportingNotFound("no layout of that name"))
    newest = _version(db, scope, row)
    if newest is None:
        raise refuse("layout", ReportingRefused("this layout is not published"))
    # what was asked for before it was retired is still made
    if not queued and row.retired_on is not None:
        raise refuse("layout", ReportingRefused("this layout is retired"))
    if queued:
        fixed = db.scalar(
            select(FileLayoutVersion).where(
                FileLayoutVersion.tenant_id == scope.tenant_id,
                FileLayoutVersion.layout_id == row.id,
                FileLayoutVersion.version == version,
            )
        )
        if fixed is None:
            raise refuse("layout", ReportingRefused("the layout is not available"))
        newest = fixed
    elif newest.version != version:
        changed = ReportingConflict("the layout changed; look at it again")
        raise refuse("changed", changed, newest.version)
    if dataset.code not in _fed_by(row.data):
        missing = ReportingNotFound("no data of that name for this layout")
        raise refuse("layout", missing, newest.version)
    if not from_copy and needs_copy(db, scope=scope, code=code):
        unsigned = ReportingRefused("this file is made from a signed copy of a period")
        raise refuse("unsigned", unsigned, newest.version)
    # A missing right is refused by the gate, with its audit line.
    if (
        not queued
        and dataset in sources_of(row.data, viewer)
        and needs_seen(db, scope=scope, viewer=viewer, code=code)
    ):
        unseen = ReportingRefused("confirm that you saw the change to this layout")
        raise refuse("unconfirmed", unseen, newest.version)
    target = _target(row.data)
    layout = export_layout(code, newest.version, newest.spec, target, warnings)
    return layout, newest.spec["filters"]


def make_file(
    db: Session,
    *,
    scope: TenantScope,
    viewer: Viewer,
    code: str,
    version: int,
    dataset_code: str,
    snapshot: Callable[[], Any],  # a context manager giving the snapshot
    now: datetime,
    period_start: date | None = None,
    period_end: date | None = None,
    ids: Sequence[str] = (),
    expected: tuple[int, Sequence[tuple[str, str, Decimal]], str] | None = None,
    copy_id: UUID | None = None,
) -> MadeFile:
    """The file of ``dataset_code`` in the layout ``code``.

    ``code`` is chosen by the person: there is no preferred or fallback layout.
    ``version`` is the one they were shown; if another is published by now,
    nothing is made. The audit line of the file, or of its refusal, is in
    ``db``'s transaction: commit it."""
    require_account(db, scope, viewer)
    dataset = _exportable().get(dataset_code)
    require_staff(db, scope, viewer, dataset.code if dataset else "reporting.layouts")

    def refuse(
        why: str, error: ReportingRefused, number: int | None = None
    ) -> ReportingRefused:
        """A refusal before the data's gate is reached leaves its line too."""
        entry = ExportAudit(
            actor_id=str(viewer.person_id),
            list_code=dataset.code if dataset else "reporting.layouts",
            columns=(),
            filters={},
            searched=False,
            row_count=0,
            refused=why,
            layout=code if _LAYOUT_CODE.fullmatch(code) else "",
            layout_version=number,
        )
        record_export(db, scope.tenant_id, entry)
        return error

    if not code:
        raise refuse("layout", ReportingRefused("choose a layout"))
    if dataset is None:
        missing = ReportingNotFound("no data of that name for this layout")
        raise refuse("layout", missing)
    warnings: list[str] = []
    layout, fixed = layout_at(
        db,
        scope=scope,
        viewer=viewer,
        code=code,
        version=version,
        dataset=dataset,
        warnings=warnings,
        from_copy=copy_id is not None,
    )
    kept = None
    if copy_id is not None:
        # figures imports exports, which imports this module
        from dotmac_reporting import figures

        kept = figures.signed_copy(db, scope=scope, viewer=viewer, close_id=copy_id)
        if kept.dataset_code != dataset.code or dict(kept.shape.filters) != dict(fixed):
            other = "the layout takes other records than the copy was made of"
            raise refuse("copy", ReportingRefused(other), version)
        period_start = kept.figures.period_start
        period_end = kept.figures.period_end
        ids = ()
    context = ListContext(
        db=db,
        tenant_id=scope.tenant_id,
        actor=None,
        actor_id=str(viewer.person_id),
        now=now,
        permissions=frozenset(
            right for right in asked_rights(dataset) if viewer.holds(right)
        ),
        audience=viewer.audience,
    )
    unlike: list[bool] = []
    # One snapshot for the file and for what the screen would show.
    with snapshot() as held:
        if kept is not None and not figures.same_as_kept(
            held, scope=scope, viewer=viewer, kept=kept, now=now
        ):
            raise refuse(
                "copy",
                ReportingRefused(
                    "the records have changed since the copy was signed; "
                    "keep and sign another copy"
                ),
                version,
            )

        def seen(made: ExportSeen) -> bool:
            screen = DatasetQuery(
                viewer,
                tuple(n for n in made.fields if "." not in n),
                fixed,
                None,
                PAGE,
                period_start,
                period_end,
                tuple(ids),
                app_zone(held, scope.tenant_id),
                road=Use.FILE,
            )
            if as_on_screen(held, scope, dataset, screen, made):
                return True
            unlike.append(True)
            return False

        try:
            result = export_dataset(
                context,
                dataset,
                file_type=layout.file_type,
                person_id=viewer.person_id,
                audience=viewer.audience,
                snapshot=lambda: SameSnapshot(held),
                layout=layout,
                filters=fixed,
                period_start=period_start,
                period_end=period_end,
                ids=ids,
                expected=(expected[0], expected[1]) if expected else None,
                expected_content_sha256=expected[2] if expected else "",
                as_seen=seen,
            )
        except ExportChanged:
            if not unlike:
                raise
            raise ReportingRefused(NOT_AS_SEEN) from None
    if not result.row_count:
        warnings.append("the file holds no record")
    return MadeFile(result, tuple(warnings))


__all__ = [
    "AUDIT_ACTIONS",
    "CONFIRM_SEEN",
    "LAYOUT_PUBLISHED",
    "LAYOUT_SAVED",
    "MANAGE",
    "PERMISSIONS",
    "SIGNED_ONLY",
    "LayoutView",
    "MadeFile",
    "VersionView",
    "confirm_seen",
    "digest",
    "find_target",
    "get_layout",
    "history",
    "last_seen",
    "list_layouts",
    "load_layout",
    "make_file",
    "needs_copy",
    "needs_seen",
    "offered",
    "preview",
    "publish",
    "read_token",
    "save_draft",
    "shown_token",
    "sources_of",
    "targets",
]
