"""Dashboard, report and step-by-step pages, declared by a module.

A declaration says WHAT a page holds and who may open it; the app's workspace
draws it. A module mounts it with ``page_slot(router, page)`` and names it in its
surface with ``page.web_page`` and ``nav_item(page)``: it writes no handler and no
template. The kernel imports no UI package; the drawing package registers one
drawer per kind (``register_page_drawer``).

Import-safe: pure data; FastAPI is imported only inside ``page_slot``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Any, ClassVar, Final

from dotmac_kernel.audit_columns import looks_secret
from dotmac_kernel.web_surfaces import LocalizedText, WebNavItem, WebPage
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec

_CODE: Final = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+")
_KEY: Final = re.compile(r"[a-z][a-z0-9_]*")
#: Field names a step form uses for itself.
STEP_RESERVED: Final = frozenset({"step", "discard", "csrf_token"})
#: A field a step may ask.
STEP_KINDS: Final = frozenset(
    {"text", "textarea", "select", "checkbox", "date", "number", "email", "record"}
)


#: Where a page's route keeps the page it draws.
_DRAWS = "dotmac_page"


class PageSpecError(ValueError):
    """A page declaration is incomplete or contradicts itself."""


def _distinct(where: str, keys: Sequence[str]) -> None:
    if len(set(keys)) != len(keys) or not all(_KEY.fullmatch(k) for k in keys):
        raise PageSpecError(f"{where}: keys are stable and each used once")


@dataclass(frozen=True, slots=True, kw_only=True)
class _Head:
    code: str
    title: LocalizedText
    #: The path below the facet's prefix.
    address: str
    #: The right to open the page.
    read: str

    def __post_init__(self) -> None:
        if not _CODE.fullmatch(self.code):
            raise PageSpecError(f"page code is 'module.name', got {self.code!r}")
        if not self.address.startswith("/") or set(self.address) & set("{}?# "):
            raise PageSpecError(f"{self.code}: the address is a fixed path")
        if not self.read:
            raise PageSpecError(f"{self.code}: a page names the right to open it")

    @property
    def route(self) -> str:
        return self.code.replace(".", "_")

    @property
    def web_page(self) -> WebPage:
        return WebPage(self.route, self.title)


def nav_item(page: _Head, *, order: int = 0, region: str = "primary") -> WebNavItem:
    """The page's menu entry: its title, and its right."""
    return WebNavItem(
        code=page.code,
        region=region,
        label=None,
        route_name=page.route,
        order=order,
        required_any_permissions=(page.read,),
    )


# -- dashboard ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Card:
    """How many records of the list ``list_code`` the filters leave, or with
    ``total`` the sum of that field, per currency for money."""

    key: str
    label: LocalizedText
    list_code: str
    filters: Mapping[str, str] = field(default_factory=dict)
    total: str = ""


@dataclass(frozen=True, slots=True)
class Bars:
    """One bar per value of the list's choice filter ``by``."""

    key: str
    label: LocalizedText
    list_code: str
    by: str
    filters: Mapping[str, str] = field(default_factory=dict)
    total: str = ""


@dataclass(frozen=True, slots=True)
class Latest:
    """The first records of the list, in its own order."""

    key: str
    label: LocalizedText
    list_code: str
    filters: Mapping[str, str] = field(default_factory=dict)
    rows: int = 5
    #: The list's actions offered on each row (their codes), each only to who
    #: may take it on that row now, on the action's own page.
    actions: tuple[str, ...] = ()


#: The declared list behind a measured figure; reporting owns both.
MEASURE_LINES: Final = "reporting.measure_lines"


@dataclass(frozen=True, slots=True)
class Measured:
    """The figure of a declared measure (``dotmac_kernel.measures``) over a
    period the person chooses, with its number of cases, linking to the lines
    behind it. ``measure`` empty: one for every loaded measure the person may
    read. ``whose``: the person's own, their team's as one figure, or
    everybody's."""

    key: str
    label: LocalizedText
    measure: str = ""
    whose: str = "all"
    span: int = 30
    list_code: str = MEASURE_LINES

    def __post_init__(self) -> None:
        if self.whose not in ("mine", "team", "all") or not 0 < self.span <= 1100:
            raise PageSpecError(f"{self.key}: whose is mine, team or all; span 1-1100")


@dataclass(frozen=True, slots=True)
class Series:
    """The list's records per day, week or month of its date field ``over``:
    how many, or with ``total`` the sum, per currency for money. The person
    chooses the period; ``span`` days back is what it opens with. A period with
    no record is nothing (``0``), or with ``unknown`` unknown."""

    key: str
    label: LocalizedText
    list_code: str
    over: str
    per: str = "day"
    total: str = ""
    filters: Mapping[str, str] = field(default_factory=dict)
    span: int = 30
    unknown: bool = False

    def __post_init__(self) -> None:
        if self.per not in ("day", "week", "month") or not 0 < self.span <= 1100:
            raise PageSpecError(f"{self.key}: per is day, week or month; span 1-1100")


def periods(start: date, end: date, per: str) -> list[date]:
    """The first day of each period touching ``start`` to ``end``."""
    if per == "month":
        at = start.replace(day=1)
    else:
        at = start - timedelta(days=start.weekday()) if per == "week" else start
    out = []
    while at <= end:
        out.append(at)
        if per == "month":
            at = (at + timedelta(days=32)).replace(day=1)
        else:
            at += timedelta(days=7 if per == "week" else 1)
    return out


@dataclass(frozen=True, slots=True, kw_only=True)
class Dashboard(_Head):
    kind: ClassVar[str] = "dashboard"
    parts: Sequence[Card | Bars | Latest | Series | Measured]
    #: The company may also place here the parts of any loaded module's
    #: dashboards. A placed part shows only to who may open its list.
    gathers: bool = False

    def __post_init__(self) -> None:
        _Head.__post_init__(self)
        object.__setattr__(self, "parts", tuple(self.parts))
        if not self.parts:
            raise PageSpecError(f"{self.code}: a dashboard has parts")
        _distinct(self.code, [part.key for part in self.parts])

    @property
    def catalogue(self) -> ColumnCatalogueSpec:
        """The blocks a person chooses among, kept as a list's column choice is.
        The module declares it in ``column_catalogues``."""
        return ColumnCatalogueSpec(
            self.code, tuple(ColumnSpec(p.key, p.label) for p in self.parts)
        )


def gathered(manifests: Sequence[object]) -> dict[str, dict[str, Any]]:
    """For each dashboard that gathers, the other dashboards' parts, each under
    a key that names where it is from."""
    # A surface's ``pages`` name routes and titles only: the declaration is the
    # one its route draws.
    declared = {
        page.code: page
        for manifest in manifests
        for surface in getattr(manifest, "web_surfaces", ())
        for router in getattr(surface, "routers", ())
        for route in getattr(router, "routes", ())
        if isinstance(
            page := getattr(getattr(route, "endpoint", None), _DRAWS, None), Dashboard
        )
    }
    pages = list(declared.values())
    out: dict[str, dict[str, Any]] = {}
    for host in (p for p in pages if p.gathers):
        found = out.setdefault(host.code, {})
        for page in pages:
            if page is host:
                continue
            source = page.code.replace(".", "__").replace("-", "_")
            for part in page.parts:
                key = f"{source}__{part.key}"
                found[key] = replace(part, key=key)
    return out


# -- report -------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class Report(_Head):
    """The records of the data object ``data`` over a period and filters. The
    database counts and adds up all of them (``dataset_totals``), per currency,
    while the rows are shown ``page_size`` at a time; ``group_by`` shows one line
    per value of that field instead. More than ``max_lines`` lines are refused,
    never cut short."""

    kind: ClassVar[str] = "report"
    data: str
    columns: Sequence[str]
    filters: Sequence[str] = ()
    totals: Sequence[str] = ()
    group_by: str = ""
    page_size: int = 50
    max_lines: int = 2000

    def __post_init__(self) -> None:
        _Head.__post_init__(self)
        for name in ("columns", "filters", "totals"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        _distinct(self.code, self.columns)
        if not self.columns or not set(self.totals) <= set(self.columns):
            raise PageSpecError(f"{self.code}: totals are of shown columns")
        if self.group_by and self.group_by not in self.columns:
            raise PageSpecError(f"{self.code}: a report groups by a shown column")
        if self.page_size < 1 or self.max_lines < 1:
            raise PageSpecError(f"{self.code}: page_size and max_lines are positive")


# -- step by step -------------------------------------------------------------


class StepsRefused(Exception):
    """``finish`` will not save; ``word`` says why. Nothing is saved."""

    def __init__(self, word: LocalizedText) -> None:
        super().__init__(word.default)
        self.word = word


@dataclass(frozen=True, slots=True)
class Step:
    code: str
    title: LocalizedText
    #: ``dotmac_kernel.lists.ActionField`` entries. A ``record`` field names in
    #: ``record`` the data object it picks from.
    fields: Sequence[Any]
    #: Amount field -> the field of this step that names its currency.
    currencies: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True, kw_only=True)
class Steps(_Head):
    """A form in steps with one command at the end.

    Earlier steps are kept as a draft of the person's own, for as long as the
    setting says. It never holds a secret: the last step's answers are never
    stored, and a field named like a password, token or key is refused earlier.
    ``finish(ctx, values)`` is the only write. It runs in one savepoint with the
    removal of the draft and must not commit."""

    kind: ClassVar[str] = "steps"
    steps: Sequence[Step]
    finish: Callable[[Any, Mapping[str, str]], None]

    def __post_init__(self) -> None:
        _Head.__post_init__(self)
        object.__setattr__(self, "steps", tuple(self.steps))
        if len(self.steps) < 2 or not callable(self.finish):
            raise PageSpecError(f"{self.code}: two or more steps and a finish")
        _distinct(self.code, [s.code for s in self.steps])
        fields = [f for s in self.steps for f in s.fields]
        names = [f.name for f in fields]
        _distinct(self.code, names)
        if not names or set(names) & STEP_RESERVED:
            raise PageSpecError(f"{self.code}: reserved or no field names")
        if odd := sorted(f.name for f in fields if f.kind not in STEP_KINDS):
            raise PageSpecError(f"{self.code}: a step cannot ask {odd}")
        for step in self.steps:
            own = {f.name for f in step.fields}
            money = {f.name for f in step.fields if f.value_type == "money"}
            if (
                money != set(step.currencies)
                or not set(step.currencies.values()) <= own - money
            ):
                raise PageSpecError(
                    f"{self.code}: each amount of a step names its currency field"
                )
        for step in self.steps[:-1]:
            if secret := [f.name for f in step.fields if looks_secret(f.name)]:
                raise PageSpecError(
                    f"{self.code}: {secret} may be asked only in the last step, "
                    "which is never stored"
                )


# -- map ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MapLayer:
    """The records of the list ``list_code`` that have a place on the map,
    shown to whoever may open that list."""

    key: str
    label: LocalizedText
    list_code: str
    #: The colour: neutral, info, positive, warning or negative.
    tone: str = "neutral"


@dataclass(frozen=True, slots=True, kw_only=True)
class MapPage(_Head):
    kind: ClassVar[str] = "map"
    layers: Sequence[MapLayer]

    def __post_init__(self) -> None:
        _Head.__post_init__(self)
        object.__setattr__(self, "layers", tuple(self.layers))
        if not self.layers:
            raise PageSpecError(f"{self.code}: a map has layers")
        _distinct(self.code, [layer.key for layer in self.layers])


# -- planning -----------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class Planning(_Head):
    """The records of one list that have a time and somebody who does them:
    columns by day or week, rows per person or team, the unassigned and the not
    yet planned on top.

    Only who is on a card the reader sees has a row.

    A card links to the record's own actions (``actions``), with their rights,
    state rules and refusals. The page never writes."""

    kind: ClassVar[str] = "planning"
    list_code: str
    #: The list's field with the time, and the one with the person's id.
    start: str
    who: str
    #: The list's own actions that plan or move a record.
    actions: Sequence[str]
    #: What a card says; the first is its link's words.
    shown: Sequence[str]
    #: ``(db, tenant_id) -> (person id, name, team or "")``, once per team.
    people: Callable[[Any, Any], Sequence[tuple[Any, str, str]]]
    #: ``(db, tenant_id, person ids, first day, last day) -> {(id, day)}``: who
    #: is away. The reason is never passed on.
    away: Callable[[Any, Any, Sequence[Any], Any, Any], Any] | None = None
    #: ``(db, tenant_id, first day, last day) -> {(id, day)}``: who else is
    #: away, where everybody may see that. They get a row with no card.
    others: Callable[[Any, Any, Any, Any], Any] | None = None
    #: Each a set of the list's filters of records still to be planned.
    waiting: Sequence[Mapping[str, str]] = ()
    #: Each a set of filters whose records nobody plans any more.
    left_out: Sequence[Mapping[str, str]] = ()
    #: The list's filters the address may narrow the page by: ``?project_id=``
    #: opens the plan of one project.
    narrows: Sequence[str] = ()
    #: The list's field with the end. Named, the page also draws bars over time:
    #: start to end, read only.
    end: str = ""
    #: The list's field with the part done, 0 to 100.
    done: str = ""
    #: ``(db, tenant_id, record ids) -> {id: ids it depends on}``. Only records
    #: the reader sees on the page are named.
    after: Callable[[Any, Any, Sequence[Any]], Any] | None = None

    def __post_init__(self) -> None:
        _Head.__post_init__(self)
        for name in ("actions", "shown", "waiting", "left_out", "narrows"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        if not (self.list_code and self.start and self.who):
            raise PageSpecError(f"{self.code}: a list, its time and its person")
        if not self.shown or not self.actions or not callable(self.people):
            raise PageSpecError(f"{self.code}: cards, actions and people")
        _distinct(self.code, list(self.actions))
        _distinct(self.code, list(self.shown))
        _distinct(self.code, list(self.narrows))
        if (self.done or self.after) and not self.end:
            raise PageSpecError(f"{self.code}: bars need an end")


Page = Dashboard | Report | Steps | MapPage | Planning


def planning_of(manifests: Any, list_code: str) -> list[tuple[str, Planning]]:
    """The planning pages over a list's records, each with the module that
    serves it: what the list links to."""
    found: dict[str, tuple[str, Planning]] = {}
    for manifest in manifests:
        for surface in getattr(manifest, "web_surfaces", ()):
            for router in getattr(surface, "routers", ()):
                for route in getattr(router, "routes", ()):
                    page = getattr(getattr(route, "endpoint", None), _DRAWS, None)
                    if isinstance(page, Planning) and page.list_code == list_code:
                        found[page.code] = (manifest.code, page)
    return list(found.values())


# -- the drawers and the slot ---------------------------------------------------

#: kind -> ``(get(request, page, db, tenant, party),
#: post(request, page, db, tenant, party, form))``.
_DRAWERS: dict[str, tuple[Callable[..., Any], Callable[..., Any]]] = {}


def register_page_drawer(
    kind: str, get: Callable[..., Any], post: Callable[..., Any]
) -> None:
    if _DRAWERS.setdefault(kind, (get, post)) != (get, post):
        raise PageSpecError(f"a second drawer for {kind!r} pages")


def _drawer(kind: str) -> tuple[Callable[..., Any], Callable[..., Any]]:
    if kind not in _DRAWERS:
        raise RuntimeError(f"no drawer is installed for {kind} pages")
    return _DRAWERS[kind]


def page_slot(router: Any, page: Page) -> None:
    """Serve ``page`` on ``router``: a GET that draws it and a POST for its own
    form, both behind the page's right. CSRF is the surface runtime's."""
    from fastapi import Depends, Request
    from sqlalchemy.orm import Session
    from starlette.datastructures import FormData

    from dotmac_kernel.deps import get_db, require_tenant
    from dotmac_kernel.web_deps import require_web_party, require_web_permission

    async def read_form(request: Request) -> FormData:
        return await request.form()

    def get(
        request: Request,
        db: Session = Depends(get_db),
        tenant: Any = Depends(require_tenant),
        party: Any = Depends(require_web_party),
    ) -> Any:
        return _drawer(page.kind)[0](request, page, db, tenant, party)

    def post(
        request: Request,
        form: FormData = Depends(read_form),
        db: Session = Depends(get_db),
        tenant: Any = Depends(require_tenant),
        party: Any = Depends(require_web_party),
    ) -> Any:
        return _drawer(page.kind)[1](request, page, db, tenant, party, form)

    common = {"Request": Request, "Session": Session, "FormData": FormData}
    read_form.__annotations__ = {"request": Request}
    for function, method, name in (
        (get, "GET", page.route),
        (post, "POST", f"{page.route}_post"),
    ):
        # Annotations are postponed here and the names are local.
        function.__annotations__ = {
            key: common.get(value, Any)
            for key, value in function.__annotations__.items()
        }
        function.__name__ = f"page_{method.lower()}_{page.route}"
        if method == "GET":  # how a composed app knows what a route draws
            setattr(function, _DRAWS, page)
        router.add_api_route(
            page.address,
            function,
            methods=[method],
            name=name,
            response_model=None,
            include_in_schema=False,
            dependencies=[Depends(require_web_permission(page.read))],
        )


__all__ = [
    "STEP_KINDS",
    "Bars",
    "Card",
    "Dashboard",
    "Latest",
    "MEASURE_LINES",
    "MapLayer",
    "Measured",
    "MapPage",
    "Series",
    "periods",
    "Page",
    "PageSpecError",
    "Report",
    "Step",
    "Steps",
    "StepsRefused",
    "nav_item",
    "page_slot",
    "planning_of",
    "register_page_drawer",
]
