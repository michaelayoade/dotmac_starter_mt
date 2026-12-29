"""One record, declared once: ``RecordSpec``, ``RelationSpec`` and ``RecordRef``.

A module declares WHAT a record is (its facts, history, links and actions). The
workspace draws it, as a preview and as a page, from this one declaration. The
kernel imports no UI package and no module; modules never import each other: a
link to another record is a text kind code (``"customer"``) and an id.

====================  =========================================================
Declared              Holds
====================  =========================================================
``RecordSpec``        kind, name, the list it belongs to (read permission,
                      reader, actions), the page route, title / subtitle /
                      badges (columns of the facts catalogue), the facts
                      catalogue code, an optional loader, sections, panels, a
                      search function
``FactsSection`` /    more facts, or a dated history (who, when, text, badge)
``EntriesSection``    with its own read permission, paged, naming at most one
                      action drawn under it (``add``)
``RelationSpec``      "a customer has tickets": a list plus a filter
``RecordRef``         ``(kind, id, label)``: what a reader returns for a link
====================  =========================================================

Names and signatures (the next builders rely on these)
------------------------------------------------------

Context. Every loader, reader and command receives ``ListContext`` (alias
``ActionContext``): ``db`` (tenant-scoped session), ``tenant_id``, ``actor``,
``actor_id``, ``now``, ``permissions``, ``key`` (the submission's one-time key,
empty outside a submission); ``ctx.can(code)``.

* ``ActionCommand = (ctx, record_id, values, expected_version) -> str | None``.
  A list action (``ActionSpec(on="list")``) returns the new record's id.
* ``RecordLoader = (ctx, record_id) -> Mapping[str, Any] | None``. ``None`` means
  missing, another tenant's or not allowed, and all three answer the same 404.
  Without a loader the list reader's ``records`` is used.
* ``EntriesLoader = (ctx, record_id, *, limit, offset) -> Sequence[Entry]``. The
  loader removes what the viewer may not see (internal notes).
* ``FactsLoader = (ctx, record_id) -> Mapping[str, Any]``.
* ``SearchFn = (ctx, text, limit) -> Sequence[RecordRef]``.
* ``RecordRef(kind, id, label)``; ``RecordRegistry.visible_ref(ctx, ref)`` returns
  it only when the viewer may read that kind, else ``None``: the name and the link
  are both left out, on screen and in an export.
* ``FilterSpec(key, label, record="customer")``: a record filter. The chip shows
  the name (``RecordRegistry.ref``), the form field is the shared lookup, and
  ``read_filters(..., record_reads=registry.read_permissions())`` refuses it to
  anyone who may not read that kind, with the words of an undeclared key.
* ``ActionField(name, label, kind, required, options, max_length, min_value,
  max_value, record)``: kinds ``text textarea select checkbox date number email
  record``. ``clean_action_values(ctx, action, raw, records=registry)`` checks
  them (``FieldErrors`` carries the typed values) and ``run_action`` (module
  ``list_action``) runs one action once per ``ctx.key``.
* ``ActionSpec(..., on="record"|"list", initial=(ctx, record) -> {field: text})``.
* ``RelationSpec(key, label, of, list_code, filter, filters={}, create=None,
  position=0)``, declared in ``ModuleManifest.relations`` by whoever owns the
  link, or in ``ProductAssemblySpec.relations`` when the app owns the link table.
  ``RecordRegistry.visible_relations(ctx, kind)`` gives the ones the viewer may
  see; ``relation_filters(rel, record_id)`` the exact filters of the link. A
  relation naming a kind or list that is not installed is not drawn and is
  listed in ``RecordRegistry.left_out`` (the app's test names the expected set).
* ``RecordRegistry.load(ctx, kind, id)`` / ``.ref(ctx, kind, id)`` /
  ``.exists(ctx, kind, id)``: all answer ``None`` / ``False`` alike for a missing
  record, another tenant's, a kind the viewer may not read and a malformed id.
* ``record_slot(router, kind, name=, path=, permission=)``: the one GET route a
  record is served on (path holds ``{record_id}``); the workspace installs
  ``record_page_handler(request, kind, record_id, db, tenant, party)`` through
  ``ProductAssemblySpec.record_page_handler``.

Start-up checks (``validate_records``; the app does not start when): a record
kind repeats; its list, route, facts catalogue, permission, title, subtitle,
badge column or section is unknown or not the module's own; a section repeats or
names an action the list does not have as a record action; a relation key repeats
for one record; a relation whose installed target list does not offer a record
filter of its kind, or fixed filters the list does not offer, or a ``create`` that
is not a list action; a record filter of an installed kind with no relation to
reach it. A kind or list that is not installed is never an error: it is recorded
in ``RecordRegistry.left_out``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final

from dotmac_kernel.lists import (
    ListContext,
    ListRegistry,
    ListSpec,
    ListSpecError,
    _require_filters,
)
from dotmac_kernel.status_vocabulary import STATUS_TONES
from dotmac_kernel.web_surfaces import LocalizedText

if TYPE_CHECKING:
    from dotmac_kernel.modules import AnyManifest
    from dotmac_kernel.permissions import PermissionCatalogue
    from dotmac_kernel.wording import ColumnCatalogueSpec

_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
_CODE = re.compile(r"^[a-z][a-z0-9_]*(?:[.-][a-z0-9_]+)*$")
#: The longest record id a reference, filter or field may carry.
RECORD_ID_MAX: Final[int] = 64
#: Where the app's workspace installs the record page handler.
RECORD_PAGE_HANDLER_ATTR: Final[str] = "record_page_handler"
RECORD_SLOT_ATTR: Final[str] = "record_slot_kind"
RECORD_SLOT_DECLARED_ATTR: Final[str] = "record_slot_declared"


class RecordSpecError(ListSpecError):
    """A record or relation declaration is incoherent."""


#: The title of the History section every defined kind has: the kernel's one
#: word, carried by many modules' records (`wording.add_word`).
RECORD_TRAIL: Final = LocalizedText("records.trail", "History")


@dataclass(frozen=True, slots=True)
class RecordRef:
    """A link to a record: its kind, id and the name to show. Readers return
    this, never an address; the framework builds the link from the target
    record's own route, and only for a viewer who may read that kind."""

    kind: str
    id: str
    label: str

    def __post_init__(self) -> None:
        if not _NAME.fullmatch(self.kind):
            raise RecordSpecError(f"record reference kind is not stable: {self.kind!r}")
        if not str(self.id) or len(str(self.id)) > RECORD_ID_MAX:
            raise RecordSpecError("record reference id is empty or too long")
        object.__setattr__(self, "id", str(self.id))
        object.__setattr__(self, "label", str(self.label))


@dataclass(frozen=True, slots=True)
class EntryLink:
    """Where a line leads, drawn only for who may go there. Either another
    record (``kind`` and ``id``: for who may read that kind) or a module's own
    web route (``route`` as ``"module:surface:name"`` with its ``params``: for
    who holds ``read``, and the route asks again)."""

    kind: str = ""
    id: str = ""
    route: str = ""
    params: Mapping[str, str] = field(default_factory=dict)
    read: str = ""

    def __post_init__(self) -> None:
        record = bool(self.kind and self.id)
        if record == bool(self.route):
            raise RecordSpecError("a link names a record or a route")
        if self.route and (self.route.count(":") != 2 or not self.read):
            raise RecordSpecError(
                'a route link is "module:surface:name" and names its right'
            )


@dataclass(frozen=True, slots=True)
class Entry:
    """One line of a history: who, when, text and an optional status badge."""

    id: str
    when: datetime
    who: str
    text: str
    badge: str | None = None
    tone: str = "neutral"
    link: EntryLink | None = None

    def __post_init__(self) -> None:
        if self.tone not in STATUS_TONES:
            raise RecordSpecError(f"entry tone must be in {STATUS_TONES}")


RecordLoader = Callable[[ListContext, str], "Mapping[str, Any] | None"]
FactsLoader = Callable[[ListContext, str], Mapping[str, Any]]
EntriesLoader = Callable[..., Sequence[Entry]]  # (ctx, id, *, limit, offset)
SearchFn = Callable[[ListContext, str, int], Sequence[RecordRef]]


@dataclass(frozen=True, slots=True)
class FactsSection:
    """More facts of the record, drawn as a block: its own catalogue (so the
    tenant and the person choose order and visibility), its own permission."""

    key: str
    label: LocalizedText
    catalogue: str
    loader: FactsLoader
    read: str | None = None
    position: int = 0

    def __post_init__(self) -> None:
        _require_section_key(self.key)
        if not callable(self.loader):
            raise RecordSpecError(f"section {self.key!r} needs a loader")


@dataclass(frozen=True, slots=True)
class EntriesSection:
    """A dated history, newest first, paged. ``add`` names one record action of
    the list (or several) that is drawn in its head, and only there, never in the
    record's head (a reply, an internal note). The loader removes what the viewer
    may not see."""

    key: str
    label: LocalizedText
    loader: EntriesLoader
    read: str | None = None
    page_size: int = 20
    add: str | Sequence[str] | None = None
    position: int = 0
    #: As ``ActionSpec.needs_module``: the section is there only with it.
    needs_module: str = ""

    def __post_init__(self) -> None:
        _require_section_key(self.key)
        added = (self.add,) if isinstance(self.add, str) else tuple(self.add or ())
        object.__setattr__(self, "add", added)
        if not callable(self.loader):
            raise RecordSpecError(f"section {self.key!r} needs a loader")
        if not 1 <= self.page_size <= 200:
            raise RecordSpecError(f"section {self.key!r} page size must be 1 to 200")


Section = FactsSection | EntriesSection


def _require_section_key(key: str) -> None:
    if not _NAME.fullmatch(key):
        raise RecordSpecError(f"section key is not stable: {key!r}")


@dataclass(frozen=True, slots=True)
class RecordSpec:
    """Everything the workspace needs to draw one record, as a preview and as a
    page.

    ``list_code`` gives the read permission, the reader and the actions: a
    record is the same data as its list, seen one at a time. ``title``,
    ``subtitle`` and ``badges`` name columns of the ``facts`` catalogue. Facts
    with priority 1 are the preview. ``panels`` are kinds of OTHER records whose
    facts are drawn in place: the id comes from the loaded record, under the
    panel's kind, as a ``RecordRef``; the panel goes through that record's own
    loader and permission.
    """

    kind: str
    name: LocalizedText
    list_code: str
    route: str
    title: str
    facts: str
    subtitle: str | None = None
    badges: Sequence[str] = ()
    loader: RecordLoader | None = None
    sections: Sequence[Section] = ()
    panels: Sequence[str] = ()
    search: SearchFn | None = None
    #: Panels of kinds whose module may be absent (a ticket's customer panel when
    #: Customers is not installed). Drawn like ``panels`` when the kind exists;
    #: when it does not, recorded in ``RecordRegistry.left_out``, never silent.
    #: A name in ``panels`` that no installed record declares stops the start.
    optional_panels: Sequence[str] = ()

    def all_panels(self) -> tuple[str, ...]:
        return (*self.panels, *self.optional_panels)

    def __post_init__(self) -> None:
        if not _NAME.fullmatch(self.kind):
            raise RecordSpecError(f"record kind is not stable: {self.kind!r}")
        for name in ("badges", "sections", "panels", "optional_panels"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        for attr in ("loader", "search"):
            value = getattr(self, attr)
            if value is not None and not callable(value):
                raise RecordSpecError(f"record {self.kind!r} {attr} is not callable")
        keys = [s.key for s in self.sections]
        if len(set(keys)) != len(keys):
            raise RecordSpecError(f"record {self.kind!r} repeats a section")
        for panel in self.all_panels():
            if not _NAME.fullmatch(panel) or panel == self.kind:
                raise RecordSpecError(
                    f"record {self.kind!r} panel {panel!r} is not another record kind"
                )
        if len(set(self.all_panels())) != len(self.all_panels()):
            raise RecordSpecError(f"record {self.kind!r} repeats a panel")


@dataclass(frozen=True, slots=True)
class RelationSpec:
    """A relation is a list plus a filter: "a customer has tickets".

    ``of`` is the kind it hangs on (text, no import), ``list_code`` the list it
    opens, ``filter`` that list's record filter given this record's id,
    ``filters`` fixed extras (``{"status": "outstanding"}``), ``create`` an
    optional create action of that list, prefilled. Declared by whoever owns the
    link, never by the record it hangs on. Its count is the target list's own
    ``count`` with the same filters; it is shown only to a viewer who may read
    the target list.
    """

    key: str
    label: LocalizedText
    of: str
    list_code: str
    filter: str
    filters: Mapping[str, str] = field(default_factory=dict)
    create: str | None = None
    position: int = 0
    #: Which columns of the other list the panel shows for each record (keys of
    #: that list's column catalogue, in this order); empty = the link column only.
    columns: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not _NAME.fullmatch(self.key):
            raise RecordSpecError(f"relation key is not stable: {self.key!r}")
        if not _NAME.fullmatch(self.of):
            raise RecordSpecError(f"relation {self.key!r} names no record kind")
        if not _CODE.fullmatch(self.list_code):
            raise RecordSpecError(f"relation {self.key!r} names no list")
        if not _NAME.fullmatch(self.filter):
            raise RecordSpecError(f"relation {self.key!r} names no filter")
        if self.filter in self.filters:
            raise RecordSpecError(
                f"relation {self.key!r} fixes the filter it is given the id for"
            )
        object.__setattr__(self, "filters", dict(self.filters))


#: A button on every declared record, for a module that names no other.
ANY_KIND: Final = "*"
#: The modules that may put a button on every record. This is the one place; a
#: new name here is a decision, not a declaration.
EVERY_RECORD_MODULES: Final[frozenset[str]] = frozenset({"ai_operations"})


@dataclass(frozen=True, slots=True)
class RecordButton:
    """A button another module puts on a record's page, declared in its own
    ``ModuleManifest.record_buttons``. It opens something of that module and
    changes nothing by itself.

    One of two forms. ``route``: a page of the module's own web surface, given
    the record's id as ``param`` (and ``query``), shown to whoever holds
    ``permission``. ``list_code`` + ``action`` + ``filter``: the form of a list
    action of the module, prefilled with the record, shown under that action's
    own right. ``of`` is a record kind of this module, of one it depends on or
    works with, or ``"*"`` (route form only). ``when(ctx, list_code, id)`` may
    hide it; ``list_code`` is the record's.
    """

    key: str
    label: LocalizedText
    of: str
    route: str = ""
    permission: str = ""
    param: str = "id"
    query: Mapping[str, str] = field(default_factory=dict)
    list_code: str = ""
    action: str = ""
    filter: str = ""
    when: Callable[[ListContext, str, str], bool] | None = None
    position: int = 0

    def __post_init__(self) -> None:
        where = f"record button {self.key!r}"
        if not _NAME.fullmatch(self.key):
            raise RecordSpecError(f"{where}: the key is not stable")
        if self.of != ANY_KIND and not _NAME.fullmatch(self.of):
            raise RecordSpecError(f"{where} names no record kind")
        form = (bool(self.list_code), bool(self.action), bool(self.filter))
        if bool(self.route) == any(form) or (not self.route and not all(form)):
            raise RecordSpecError(f"{where}: a route, or a list, action and filter")
        if bool(self.route) != bool(self.permission):
            raise RecordSpecError(
                f"{where}: a route names its permission; a list action has its own"
            )
        if self.of == ANY_KIND and not self.route:
            raise RecordSpecError(f"{where}: a button on every record is a route")
        object.__setattr__(self, "query", dict(self.query))


def relation_filters(relation: RelationSpec, record_id: str) -> dict[str, str]:
    """The exact filters of the link: the fixed extras and the record's id. The
    count, the shortcuts and the address of the list all use this one answer, so
    they cannot disagree."""
    return {**relation.filters, relation.filter: str(record_id)}


@dataclass(frozen=True, slots=True)
class LeftOut:
    """Something declared but not usable here because the other side is not
    installed (or misspelt). Never silent: the app's own test names the set."""

    what: str  # "relation" | "filter" | "field"
    where: str
    reason: str

    @property
    def token(self) -> str:
        return f"{self.what}:{self.where}"


class RecordRegistry:
    """Every declared record and relation, with the module that declared it."""

    def __init__(
        self,
        records: Iterable[tuple[str, RecordSpec]] = (),
        relations: Iterable[tuple[str, RelationSpec]] = (),
        lists: ListRegistry | None = None,
        left_out: Iterable[LeftOut] = (),
        buttons: Iterable[tuple[str, RecordButton]] = (),
    ) -> None:
        self._records: dict[str, tuple[str, RecordSpec]] = {}
        for owner, spec in records:
            if spec.kind in self._records:
                raise RecordSpecError(
                    f"record {spec.kind!r} declared by both "
                    f"{self._records[spec.kind][0]!r} and {owner!r}"
                )
            self._records[spec.kind] = (owner, spec)
        self._relations: dict[tuple[str, str], tuple[str, RelationSpec]] = {}
        for owner, rel in relations:
            ident = (rel.of, rel.key)
            if ident in self._relations:
                raise RecordSpecError(
                    f"relation {rel.key!r} of {rel.of!r} declared by both "
                    f"{self._relations[ident][0]!r} and {owner!r}"
                )
            self._relations[ident] = (owner, rel)
        self._lists = lists if lists is not None else ListRegistry()
        self._left_out = tuple(sorted(left_out, key=lambda x: x.token))
        self._buttons = tuple(
            sorted(buttons, key=lambda b: (b[1].position, b[0], b[1].key))
        )

    def buttons_for(self, kind: str) -> tuple[tuple[str, RecordButton], ...]:
        """Other modules' buttons of this record, with the module that declared
        each. Only of modules that are running; rights are asked by the page."""
        return tuple(b for b in self._buttons if b[1].of in (kind, ANY_KIND))

    # -- reading the declarations ------------------------------------------
    def kinds(self) -> tuple[str, ...]:
        return tuple(sorted(self._records))

    def records(self) -> tuple[RecordSpec, ...]:
        return tuple(s for _, s in self._records.values())

    def get(self, kind: str) -> RecordSpec:
        return self._records[kind][1]

    def owner(self, kind: str) -> str:
        return self._records[kind][0]

    def list_of(self, kind: str) -> ListSpec:
        return self._lists.get(self.get(kind).list_code)

    def relations(self) -> tuple[RelationSpec, ...]:
        return tuple(r for _, r in self._relations.values())

    def relation_owner(self, of: str, key: str) -> str:
        return self._relations[(of, key)][0]

    @property
    def left_out(self) -> tuple[LeftOut, ...]:
        return self._left_out

    def left_out_tokens(self) -> frozenset[str]:
        return frozenset(x.token for x in self._left_out)

    def read_permissions(self) -> dict[str, str]:
        """``{kind: the permission that reads it}`` (the list's read)."""
        return {k: self.list_of(k).read for k in self._records}

    def __bool__(self) -> bool:
        return bool(self._records or self._relations)

    # -- what a viewer may see ----------------------------------------------
    def may_read(self, ctx: ListContext, kind: str) -> bool:
        return kind in self._records and ctx.can(self.list_of(kind).read)

    def visible_relations(
        self, ctx: ListContext, kind: str
    ) -> tuple[RelationSpec, ...]:
        """The relations of ``kind`` the viewer may see, in the declared order
        (position, then key). One whose list is not installed, or whose list the
        viewer may not read, is absent: no count and no hint."""
        shown: list[RelationSpec] = []
        for (of, _), (_, rel) in self._relations.items():
            if of != kind or not self.may_read(ctx, kind):
                continue
            try:
                target = self._lists.get(rel.list_code)
            except KeyError:
                continue
            if ctx.can(target.read):
                shown.append(rel)
        return tuple(sorted(shown, key=lambda r: (r.position, r.key)))

    def visible_ref(self, ctx: ListContext, ref: RecordRef | None) -> RecordRef | None:
        """The reference itself when the viewer may read its kind; otherwise
        ``None``, so name and link are both left out."""
        if ref is None or not self.may_read(ctx, ref.kind):
            return None
        return ref

    # -- loading ---------------------------------------------------------------
    def load(
        self, ctx: ListContext, kind: str, record_id: str
    ) -> Mapping[str, Any] | None:
        """The record, or ``None``: unknown kind, a kind the viewer may not read,
        a malformed id, missing, another tenant's, or the loader said no. All of
        them answer alike."""
        if not self.may_read(ctx, kind):
            return None
        rid = str(record_id)
        if not rid or len(rid) > RECORD_ID_MAX or rid != rid.strip():
            return None
        spec = self.get(kind)
        try:
            if spec.loader is not None:
                return spec.loader(ctx, rid)
            return self.list_of(kind).reader.records(ctx, [rid]).get(rid)
        except ValueError:
            return None  # an id the module cannot parse is a missing record

    def exists(self, ctx: ListContext, kind: str, record_id: str) -> bool:
        return self.load(ctx, kind, record_id) is not None

    def ref(self, ctx: ListContext, kind: str, record_id: str) -> RecordRef | None:
        """A reference with the record's name, for a chip or a lookup result;
        ``None`` when ``load`` is."""
        record = self.load(ctx, kind, record_id)
        if record is None:
            return None
        title = record.get(self.get(kind).title)
        label = title.get("label") if isinstance(title, Mapping) else title
        return RecordRef(kind, str(record_id), str(label or ""))


# -- start-up checks -----------------------------------------------------------
def validate_records(
    manifests: Iterable[AnyManifest],
    *,
    lists: ListRegistry,
    permissions: PermissionCatalogue,
    catalogues: Mapping[str, tuple[str, ColumnCatalogueSpec]],
    app_relations: Iterable[RelationSpec] = (),
    app_owner: str = "app",
    enabled: Collection[str] | None = None,
) -> RecordRegistry:
    """Refuse the start on any incoherent record or relation. Returns the
    registry, with what was left out because the other side is not installed."""
    manifests = tuple(manifests)
    by_name = {m.name: m for m in manifests}

    def present(spec: RecordSpec) -> RecordSpec:
        sections = tuple(
            s
            for s in spec.sections
            if not getattr(s, "needs_module", "")
            or s.needs_module in (by_name if enabled is None else enabled)
        )
        if len(sections) == len(spec.sections):
            return spec
        return replace(spec, sections=sections)

    registry = RecordRegistry(
        ((m.name, present(r)) for m in manifests for r in getattr(m, "records", ())),
        [
            *((m.name, r) for m in manifests for r in getattr(m, "relations", ())),
            *((app_owner, r) for r in app_relations),
        ],
        lists,
    )
    kinds = set(registry.kinds())
    left: list[LeftOut] = []

    for spec in registry.records():
        owner = registry.owner(spec.kind)
        where = f"record {spec.kind!r}"
        try:
            target = lists.get(spec.list_code)
        except KeyError:
            raise RecordSpecError(
                f"{where} names unknown list {spec.list_code!r}"
            ) from None
        if lists.owner(spec.list_code) != owner:
            raise RecordSpecError(
                f"{where} names list {spec.list_code!r}, which module {owner!r} "
                "does not declare"
            )
        surfaces = getattr(by_name[owner], "web_surfaces", ())
        routes = {p.route_name for s in surfaces for p in s.pages}
        if spec.route not in routes:
            raise RecordSpecError(
                f"{where} route {spec.route!r} is not a page of module {owner!r}'s "
                "web surface"
            )
        held = catalogues.get(spec.facts)
        if held is None or held[0] != owner:
            raise RecordSpecError(
                f"{where} names facts catalogue {spec.facts!r}, which module "
                f"{owner!r} does not declare"
            )
        columns = {c.key for c in held[1].columns}
        for role, key in (
            ("title", spec.title),
            ("subtitle", spec.subtitle),
            *(("badge", b) for b in spec.badges),
        ):
            if key is not None and key not in columns:
                raise RecordSpecError(
                    f"{where} {role} {key!r} is not a column of facts catalogue "
                    f"{spec.facts!r}"
                )
        for panel in spec.panels:
            if panel not in kinds:
                raise RecordSpecError(
                    f"{where} panel {panel!r} is not a record any installed module "
                    "declares (misspelt? a panel of an optional module goes in "
                    "optional_panels)"
                )
        for panel in spec.optional_panels:
            if panel not in kinds:
                left.append(
                    LeftOut("panel", f"{spec.kind}.{panel}", f"{panel!r} not installed")
                )
        record_actions = {a.code for a in target.actions if a.on == "record"}
        for section in spec.sections:
            if section.read is not None:
                if not permissions.is_declared(section.read):
                    raise RecordSpecError(
                        f"{where} section {section.key!r} names undeclared "
                        f"permission {section.read!r}"
                    )
            if isinstance(section, FactsSection):
                got = catalogues.get(section.catalogue)
                if got is None or got[0] != owner:
                    raise RecordSpecError(
                        f"{where} section {section.key!r} names catalogue "
                        f"{section.catalogue!r}, which module {owner!r} does not "
                        "declare"
                    )
            else:
                for code in section.add:
                    if code not in record_actions:
                        raise RecordSpecError(
                            f"{where} section {section.key!r} adds action {code!r}, "
                            "which the list does not have as a record action"
                        )

    for rel in registry.relations():
        where = f"relation {rel.key!r} of {rel.of!r}"
        owner = registry.relation_owner(rel.of, rel.key)
        if rel.of not in kinds:
            left.append(
                LeftOut("relation", f"{rel.of}.{rel.key}", f"{rel.of!r} not installed")
            )
            continue
        try:
            target = lists.get(rel.list_code)
        except KeyError:
            left.append(
                LeftOut(
                    "relation",
                    f"{rel.of}.{rel.key}",
                    f"list {rel.list_code!r} not installed",
                )
            )
            continue
        flt = {f.key: f for f in target.filters}.get(rel.filter)
        if flt is None or flt.record != rel.of:
            raise RecordSpecError(
                f"{where} (declared by {owner!r}): list {rel.list_code!r} has no "
                f"record filter {rel.filter!r} of kind {rel.of!r}"
            )
        try:
            _require_filters(rel.filters, list(target.filters), where)
        except ListSpecError as exc:
            raise RecordSpecError(str(exc)) from None
        if rel.columns:
            known = {c.key for c in catalogues[target.columns][1].columns}
            unknown = [c for c in rel.columns if c not in known]
            if unknown:
                raise RecordSpecError(
                    f"{where} shows columns {unknown} that list "
                    f"{rel.list_code!r} does not have"
                )
        if rel.create is not None:
            try:
                made = target.action(rel.create)
            except KeyError:
                raise RecordSpecError(
                    f"{where} creates with unknown action {rel.create!r}"
                ) from None
            if made.on != "list":
                raise RecordSpecError(
                    f"{where} creates with {rel.create!r}, which is not a list action"
                )
    reached = {
        (r.of, r.list_code, r.filter)
        for r in registry.relations()
        if r.of in kinds and r.list_code in {s.code for s in lists.lists()}
    }
    for lst in lists.lists():
        for flt in lst.filters:
            if flt.record is None:
                continue
            if flt.record not in kinds:
                left.append(
                    LeftOut(
                        "filter",
                        f"{lst.code}.{flt.key}",
                        f"{flt.record!r} not installed",
                    )
                )
            elif (flt.record, lst.code, flt.key) not in reached:
                raise RecordSpecError(
                    f"list {lst.code!r} filter {flt.key!r} is a record filter of "
                    f"{flt.record!r} but no relation reaches it: declare a "
                    "RelationSpec for it"
                )
        for action in lst.actions:
            for fld in action.fields:
                if fld.record is not None and fld.record not in kinds:
                    left.append(
                        LeftOut(
                            "field",
                            f"{lst.code}.{action.code}.{fld.name}",
                            f"{fld.record!r} not installed",
                        )
                    )
    buttons = _buttons(manifests, registry, lists, permissions, enabled, left)
    return RecordRegistry(
        ((registry.owner(k), registry.get(k)) for k in registry.kinds()),
        ((registry.relation_owner(r.of, r.key), r) for r in registry.relations()),
        lists,
        left,
        buttons,
    )


def _buttons(
    manifests: tuple[AnyManifest, ...],
    registry: RecordRegistry,
    lists: ListRegistry,
    permissions: PermissionCatalogue,
    enabled: Collection[str] | None,
    left: list[LeftOut],
) -> list[tuple[str, RecordButton]]:
    codes = {m.name: getattr(m, "code", m.name) for m in manifests}
    kinds = set(registry.kinds())
    shown: list[tuple[str, RecordButton]] = []
    seen: set[tuple[str, str]] = set()
    for manifest in manifests:
        owner = manifest.name
        for button in getattr(manifest, "record_buttons", ()):
            where = f"module {owner!r}: record button {button.key!r}"
            if (owner, button.key) in seen:
                raise RecordSpecError(f"{where} is declared twice")
            seen.add((owner, button.key))
            if button.route:
                surfaces = getattr(manifest, "web_surfaces", ())
                if button.route not in {
                    p.route_name for s in surfaces for p in s.pages
                }:
                    raise RecordSpecError(f"{where}: {button.route!r} is not its page")
                if button.permission not in {p.code for p in manifest.permissions}:
                    raise RecordSpecError(
                        f"{where}: {button.permission!r} is not its right"
                    )
            else:
                try:
                    target = lists.get(button.list_code)
                    made = target.action(button.action)
                except KeyError:
                    raise RecordSpecError(f"{where}: no such list action") from None
                if lists.owner(button.list_code) != owner or made.on != "list":
                    raise RecordSpecError(f"{where} opens a list action of its own")
                flt = {f.key: f for f in target.filters}.get(button.filter)
                if flt is None or flt.record != button.of:
                    raise RecordSpecError(
                        f"{where}: {button.filter!r} is not a record filter of "
                        f"kind {button.of!r}"
                    )
            if button.of == ANY_KIND:
                if codes[owner] not in EVERY_RECORD_MODULES:
                    raise RecordSpecError(
                        f"{where}: {owner!r} is not named in EVERY_RECORD_MODULES"
                    )
            else:
                if button.of not in kinds:
                    left.append(
                        LeftOut(
                            "button",
                            f"{button.of}.{button.key}",
                            f"{button.of!r} not installed",
                        )
                    )
                    continue
                reached = {
                    codes[owner],
                    *getattr(manifest, "dependencies", ()),
                    *getattr(manifest, "works_with", ()),
                    *getattr(manifest, "joins", ()),
                }
                held_by = codes.get(
                    registry.owner(button.of), registry.owner(button.of)
                )
                if held_by not in reached:
                    raise RecordSpecError(
                        f"{where} is on a record of {held_by!r}, which it neither "
                        "depends on nor works with"
                    )
            if enabled is None or owner in enabled:
                shown.append((owner, button))
    return shown


# -- the one route a record is served on -------------------------------------
def record_slot(
    router: Any, kind: str, *, name: str, path: str, permission: str
) -> None:
    """Register the one GET route a record is served on. ``path`` must hold
    ``{record_id}``. Like ``list_slot``: the module says WHERE and for WHOM, the
    workspace's handler says HOW. A refusal of the permission answers as the list
    routes do; a missing record is the handler's 404."""
    if "{record_id}" not in path:
        raise RecordSpecError(f"record {kind!r} path must hold {{record_id}}")
    from fastapi import Depends, Request
    from fastapi.responses import HTMLResponse
    from sqlalchemy.orm import Session as _Session

    from dotmac_kernel.deps import get_db, require_tenant
    from dotmac_kernel.web_deps import require_web_party, require_web_permission

    def slot(
        request: Request,
        record_id: str,
        db: _Session = Depends(get_db),
        tenant: Any = Depends(require_tenant),
        party: Any = Depends(require_web_party),
    ) -> Any:
        handler = getattr(request.app.state, RECORD_PAGE_HANDLER_ATTR, None)
        if handler is None:
            raise RuntimeError(f"no record page handler is installed for {kind!r}")
        return handler(request, kind, record_id, db, tenant, party)

    slot.__annotations__ = {
        "request": Request,
        "record_id": str,
        "db": _Session,
        "tenant": Any,
        "party": Any,
        "return": Any,
    }
    slot.__name__ = "record_slot_" + re.sub(r"\W", "_", kind)
    setattr(slot, RECORD_SLOT_ATTR, kind)
    setattr(slot, RECORD_SLOT_DECLARED_ATTR, (name, path, permission))
    router.add_api_route(
        path,
        slot,
        methods=["GET"],
        name=name,
        response_class=HTMLResponse,
        include_in_schema=False,
        dependencies=[Depends(require_web_permission(permission))],
    )


_PARAM = re.compile(r"\{[^}]*\}")


def _shape(path: str) -> str:
    """A path with every parameter alike: ``/c/{account_id}`` and
    ``/c/{record_id}`` are one URL space."""
    return _PARAM.sub("{}", str(path))


def validate_record_slots(
    app: Any, registry: RecordRegistry, *, unselected: Collection[str] = ()
) -> None:
    """Fail the start unless every installed record is served by exactly one
    slot, on its route and its list's read permission, no slot serves an unknown
    kind, no other GET route shares the path, and (when any record exists) a page
    handler is installed. Walks routes only through ``iter_effective_routes``
    and refuses an empty walk."""
    from dotmac_kernel.effective_routes import iter_effective_routes

    served = list(iter_effective_routes(app.routes))
    if not served:
        raise RecordSpecError(
            "the app serves no routes: nothing to check slots against"
        )
    slots: dict[str, list[Any]] = {}
    for route in served:
        endpoint = getattr(route.original, "endpoint", None)
        kind = getattr(endpoint, RECORD_SLOT_ATTR, None)
        if kind is not None:
            slots.setdefault(str(kind), []).append(route)
    stray = sorted(set(slots) - set(registry.kinds()))
    if stray:
        raise RecordSpecError(f"record slot(s) {stray} belong to no installed record")
    for spec in registry.records():
        found = slots.get(spec.kind, [])
        if not found and spec.kind in unselected:
            continue  # its slot is on a surface the assembly does not serve
        if len(found) != 1:
            raise RecordSpecError(
                f"record {spec.kind!r} needs exactly one record_slot, "
                f"found {len(found)}"
            )
        route = found[0]
        name, path, permission = getattr(
            route.original.endpoint, RECORD_SLOT_DECLARED_ATTR
        )
        read = registry.list_of(spec.kind).read
        if name != spec.route:
            raise RecordSpecError(
                f"record {spec.kind!r} is served on route {name!r}, but its "
                f"declaration says {spec.route!r}"
            )
        if permission != read:
            raise RecordSpecError(
                f"record {spec.kind!r} slot requires {permission!r}, but its list's "
                f"read permission is {read!r}"
            )
        if not str(route.path).endswith(path):
            raise RecordSpecError(
                f"record {spec.kind!r} slot is mounted at {route.path!r}, not {path!r}"
            )
        shape = _shape(route.path)
        clash = [
            other
            for other in served
            if other is not route
            and _shape(other.path) == shape
            and "GET" in (other.methods or ())
        ]
        if clash:
            raise RecordSpecError(
                f"another route also serves GET {route.path!r}, the record "
                f"{spec.kind!r} slot (a path that differs only in its parameter "
                f"name, such as {clash[0].path!r}, shadows or is shadowed by it)"
            )
    if slots and getattr(app.state, RECORD_PAGE_HANDLER_ATTR, None) is None:
        raise RecordSpecError(
            "records are declared but no record page handler is installed: set "
            "ProductAssemblySpec.record_page_handler (the staff workspace provides it)"
        )


# -- the running application's register ----------------------------------------
_INSTALLED: list[RecordRegistry] = []


def install_record_register(register: RecordRegistry) -> None:
    """Where an application is put together: the kinds a record box may name on
    a road whose caller passes no register (the API, an import, an automation)."""
    _INSTALLED[:] = [register]


def installed_record_register() -> RecordRegistry | None:
    """The installed register, or None: a record box is then refused."""
    return _INSTALLED[0] if _INSTALLED else None


def installed_record_reads() -> tuple[str, ...]:
    """Which right reads each installed kind. A context that asks a person's
    rights includes these, or a box refuses what the person may read."""
    register = installed_record_register()
    return () if register is None else tuple(register.read_permissions().values())


__all__ = [
    "ANY_KIND",
    "EVERY_RECORD_MODULES",
    "RECORD_ID_MAX",
    "RECORD_PAGE_HANDLER_ATTR",
    "RECORD_SLOT_ATTR",
    "EntriesLoader",
    "EntriesSection",
    "Entry",
    "EntryLink",
    "FactsLoader",
    "FactsSection",
    "LeftOut",
    "RecordButton",
    "RecordLoader",
    "RecordRef",
    "RecordRegistry",
    "RecordSpec",
    "RecordSpecError",
    "RelationSpec",
    "SearchFn",
    "Section",
    "install_record_register",
    "installed_record_reads",
    "installed_record_register",
    "record_slot",
    "relation_filters",
    "validate_record_slots",
    "validate_records",
]
