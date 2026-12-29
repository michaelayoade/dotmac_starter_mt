"""The figure pages and the one list behind their figures.

"My figures" shows the person's own figure of every loaded measure, "Service
figures" everybody's, each with its number of cases and period. No ranking and
no combined score. The list shows the lines one figure is made of, each with its
record.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.datasets import Viewer
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.display import company_zone
from dotmac_kernel.doctype_resource import loaded_resources
from dotmac_kernel.lists import STAFF, FilterSpec, ListContext, ListSpec, list_slot
from dotmac_kernel.measures import (
    FEW_CASES_SETTING,
    TEAM_FIGURES_RIGHT,
    MeasureRefused,
    may_read,
    may_read_team,
    measures,
    period_of,
    read,
    read_team,
)
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.page_addresses import page_of
from dotmac_kernel.page_types import (
    MEASURE_LINES,
    Dashboard,
    Measured,
    nav_item,
    page_slot,
)
from dotmac_kernel.permissions import PermissionSpec, UndeclaredPermissionError
from dotmac_kernel.person_now import person_now
from dotmac_kernel.settings_models import SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs
from dotmac_kernel.waiting import work_seen
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec
from fastapi import APIRouter
from sqlalchemy import or_, select

from dotmac_reporting.figures import SETTINGS_DOMAIN

ROUTE: Final = "measure_lines"
READ: Final = "reporting.measure_lines.read"
MY_FIGURES_READ: Final = "reporting.my_figures.read"
SERVICE_READ: Final = "reporting.service.read"

#: Fewer cases than this and an average or a share says nothing yet.
FEW_CASES: Final[SettingSpec[int]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key=FEW_CASES_SETTING[1],
    value_type=SettingValueType("integer"),
    default=5,
    label="Fewest cases a figure speaks for",
    description=(
        "An average, a middle value or a share of fewer cases shows only their number."
    ),
    min_value=0,
    max_value=1000,
)
register_specs([FEW_CASES])


def _word(key: str, text: str) -> LocalizedText:
    return LocalizedText(f"reporting.measure.{key}", text)


_TITLE: Final = _word("lines", "What a figure is made of")


def _column(key: str, label: str, kind: str = "text", **how: Any) -> ColumnSpec:
    return ColumnSpec(key, _word(key, label), True, kind=kind, **how)


CATALOGUE: Final = ColumnCatalogueSpec(
    MEASURE_LINES,
    (
        _column("record", "Record", "record_link", priority=1),
        _column("when", "When", "date", sortable=True, priority=1),
        _column("value", "Value", priority=1),
        _column("who", "By"),
    ),
    default_sort="when",
    default_direction="desc",
    page_size=25,
    page_sizes=(10, 25, 50, 100),
)


def viewer_of(ctx: ListContext) -> Viewer:
    """The asking person with every right they hold, not only the list's."""
    person = UUID(ctx.actor_id)
    who = person_now(ctx.db, ctx.tenant_id, person, STAFF)
    tenant = ctx.db.get(Tenant, ctx.tenant_id)

    def holds(code: str) -> bool:
        if who is None or tenant is None:
            return False
        try:
            return authorize_party(ctx.db, tenant=tenant, party=who, code=code)
        except UndeclaredPermissionError:
            return False

    return Viewer(person, holds, STAFF, db=ctx.db)


def _offered(ctx: ListContext) -> tuple[tuple[str, str], ...]:
    viewer = viewer_of(ctx)
    return tuple(
        (m.code, m.label)
        for m in measures()
        if may_read(m, viewer, own=False)
        or may_read(m, viewer, own=True)
        or may_read_team(m, viewer)
    )


#: How many records are asked after at once.
_CHUNK: Final = 500


def _openable(
    ctx: ListContext, viewer: Viewer, lines: Sequence[Any]
) -> dict[tuple[str, str], tuple[str, str]]:
    """``(kind, record)`` of each line to ``(title, address)``, only for records
    this person may open by the record's own rules."""
    resources: dict[str, Any] = {}
    for item in loaded_resources():
        resources[item.model.__kind__.code] = item
        resources.setdefault(item.kind.declared.spec.code, item)
    found: dict[tuple[str, str], tuple[str, str]] = {}
    for code in {line.record_kind for line in lines}:
        item = resources.get(code)
        if item is None:
            continue
        kind = item.model.__kind__
        seen = work_seen(ctx, item.model, viewer.holds)
        if seen is None:
            continue
        said: dict[UUID, str] = {}
        for line in lines:
            if line.record_kind == code:
                try:
                    said[UUID(line.record)] = line.record
                except ValueError:
                    continue
        table = item.model.__table__
        ids = sorted(said, key=str)
        for start in range(0, len(ids), _CHUNK):
            for row in ctx.db.execute(
                select(table.c.id, table.c[kind.title]).where(
                    table.c.tenant_id == ctx.tenant_id,
                    table.c.id.in_(ids[start : start + _CHUNK]),
                    or_(*(table.c.id.in_(one) for one in seen)),
                )
            ):
                found[code, said[row[0]]] = (
                    f"{kind.name}: {row[1]}",
                    page_of(said[row[0]], kind=kind.code),
                )
    return found


class _Reader:
    """The measure is named by the filters; without it the list is empty."""

    def _lines(self, ctx: ListContext, query: Any) -> list[Any]:
        said = dict(query.filters)
        code = said.get("measure", "")
        if not code or not ctx.can(READ):
            return []
        zone = company_zone(ctx.db, ctx.tenant_id)
        first, last = period_of(said.get("day", ""), datetime.now(zone).date())
        viewer = viewer_of(ctx)
        whose = said.get("whose")
        asked = (ctx.db, ctx.tenant_id, viewer, code)
        period = {"first": first, "last": last, "zone": zone}
        try:
            if whose == "team":
                found = read_team(ctx, viewer, code, **period)
            else:
                measure = next((m for m in measures() if m.code == code), None)
                about_people = measure is None or bool(measure.person)
                own = viewer.person_id if whose == "mine" and about_people else None
                found = read(*asked, **period, person_id=own)
        except MeasureRefused:
            return []
        return sorted(
            found.lines, key=lambda line: line.at, reverse=query.sort_dir == "desc"
        )

    def _listed(
        self, ctx: ListContext, query: Any
    ) -> tuple[list[tuple[Any, str, str]], int]:
        """The lines whose record the person may open, and how many others: of
        those nothing is shown but their number."""
        lines = self._lines(ctx, query)
        found = _openable(ctx, viewer_of(ctx), lines) if lines else {}
        opened = [
            (line, *found[line.record_kind, line.record])
            for line in lines
            if (line.record_kind, line.record) in found
        ]
        return opened, len(lines) - len(opened)

    def _rows(
        self, ctx: ListContext, listed: Sequence[tuple[Any, str, str]], others: int
    ) -> list[dict[str, Any]]:
        people = {line.person_id for line, _, _ in listed if line.person_id}
        names = dict(
            ctx.db.execute(
                select(Party.id, Party.display_name).where(
                    Party.tenant_id == ctx.tenant_id, Party.id.in_(people)
                )
            ).all()
        )
        out = []
        for line, title, href in listed:
            value = "" if line.value is None else f"{line.value:f}"
            if line.currency:
                value = f"{line.currency} {value}"
            out.append(
                {
                    "id": f"{line.record_kind}:{line.record}:{line.at.isoformat()}",
                    "record": {"label": title, "href": href},
                    "when": line.at,
                    "value": value,
                    "who": names.get(line.person_id, ""),
                }
            )
        if others:
            out.append(
                {
                    "id": "others",
                    "record": {"label": f"{others} you can't open", "href": ""},
                    "when": None,
                    "value": "",
                    "who": "",
                }
            )
        return out

    def page(self, ctx: ListContext, query: Any) -> Sequence[dict[str, Any]]:
        opened, others = self._listed(ctx, query)
        start, end = query.offset, query.offset + query.per_page
        # the number of the others is the last row
        last = others if start <= len(opened) < end else 0
        return self._rows(ctx, opened[start:end], last)

    def count(self, ctx: ListContext, query: Any) -> int:
        opened, others = self._listed(ctx, query)
        return len(opened) + bool(others)

    def rows(
        self, ctx: ListContext, query: Any, *, limit: int
    ) -> Sequence[dict[str, Any]]:
        opened, others = self._listed(ctx, query)
        return self._rows(ctx, opened, others)[:limit]

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[str]:
        return [row["id"] for row in self.rows(ctx, query, limit=limit)]

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        return {}  # a line is read with its measure and period only


LIST: Final = ListSpec(
    code=MEASURE_LINES,
    title=_TITLE,
    route=ROUTE,
    read=READ,
    columns=MEASURE_LINES,
    reader=_Reader(),
    filters=(
        FilterSpec("measure", _word("measure", "Figure"), options=_offered),
        FilterSpec(
            "whose",
            _word("whose", "Whose"),
            options=(
                ("mine", _word("mine", "Mine")),
                ("team", _word("team", "My team")),
                ("all", _word("all", "Everybody")),
            ),
        ),
        FilterSpec("day", _word("day", "Days"), kind="date"),
    ),
)


def _page(code: str, title: str, read_right: str, whose: str) -> Dashboard:
    label = _word(code, title)
    return Dashboard(
        code=f"reporting.{code}",
        title=label,
        address=f"/figures/{code}",
        read=read_right,
        parts=(Measured("figures", label, whose=whose),),
    )


PAGES: Final = (
    _page("my_figures", "My figures", MY_FIGURES_READ, "mine"),
    _page("my_team", "My team", TEAM_FIGURES_RIGHT, "team"),
    _page("service", "Service figures", SERVICE_READ, "all"),
)

router = APIRouter(tags=["web"])
list_slot(router, MEASURE_LINES, name=ROUTE, path="/figures/lines", permission=READ)
for _one in PAGES:
    page_slot(router, _one)

NAVIGATION: Final = tuple(
    nav_item(page, order=62 + at) for at, page in enumerate(PAGES)
)
WEB_PAGES: Final = tuple(page.web_page for page in PAGES)
CATALOGUES: Final = (CATALOGUE, *(page.catalogue for page in PAGES))
# the figures themselves ask the right to the data they are of
PERMISSIONS: Final = (
    # for supervisors and team leads in the role pack; only for whom they lead
    PermissionSpec(
        TEAM_FIGURES_RIGHT,
        "See the figures of the team you lead",
        default_roles=("admin",),
    ),
    PermissionSpec(
        READ, "See what a figure is made of", default_roles=("admin", "staff")
    ),
    PermissionSpec(
        MY_FIGURES_READ, "Open your own figures", default_roles=("admin", "staff")
    ),
    PermissionSpec(SERVICE_READ, "Open the service figures", default_roles=("admin",)),
)
WORDS: Final = tuple(
    dict.fromkeys(
        (
            _TITLE,
            *(c.label for c in CATALOGUE.columns),
            *(f.label for f in LIST.filters),
            *(label for f in LIST.filters[1:2] for _, label in f.options),
            *(page.title for page in PAGES),
        )
    )
)
