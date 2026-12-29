"""General reports: grouping, totals, saved views and closed periods."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_durable_timers.manifest import module as timers
from dotmac_files.manifest import module as files
from dotmac_kernel import (
    audit_actions,
    contributions,
    setting_domains,
    source_applications,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import (
    Contribution,
    ContributionRegistry,
    install_contributions,
)
from dotmac_kernel.dataset_export import ExportSeen
from dotmac_kernel.datasets import DatasetQuery
from dotmac_kernel.modules import ModuleManifest
from dotmac_reporting import (
    Dataset,
    DatasetPage,
    ReportDefinition,
    ReportShape,
    Total,
    Viewer,
)
from dotmac_reporting.contracts import ColumnType, SourceColumn, SourceFilter
from dotmac_reporting.errors import (
    ReportingConflict,
    ReportingNotFound,
    ReportingRefused,
)
from dotmac_reporting.exports import as_on_screen
from dotmac_reporting.figures import (
    REPORTS_POINT,
    close_period,
    delete_view,
    period_figures,
    reports_for,
    run_report,
    save_view,
    saved_views,
)
from dotmac_reporting.manifest import module
from reporting_support import add_person, add_tenant, tenant_session
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

NOW = datetime(2026, 3, 1, 12, tzinfo=UTC)
JANUARY = (date(2026, 1, 1), date(2026, 1, 31))
COLUMNS = (
    SourceColumn("area"),
    SourceColumn("amount", ColumnType.MONEY),
    SourceColumn("currency"),
    SourceColumn("items", ColumnType.INTEGER),
    SourceColumn("day", ColumnType.DATETIME),
)


class Reader:
    """A person without ``orders.all`` sees the north only; pages of two."""

    def __init__(self) -> None:
        self.rows = [
            _row("north", "10.50", "NGN", 1, date(2026, 1, 5)),
            _row("north", "4.50", "NGN", 3, date(2026, 1, 9)),
            _row("south", "7", "USD", 2, date(2026, 1, 20)),
            _row("south", None, "NGN", 5, date(2026, 2, 2)),
        ]

    def _seen(self, query):
        rows = self.rows
        if not query.viewer.holds("orders.all"):
            rows = [row for row in rows if row["area"] == "north"]
        if query.period_start is not None:
            rows = [
                row
                for row in rows
                if query.period_start <= row["day"] <= query.period_end
            ]
        area = query.filters.get("area")
        return [row for row in rows if area is None or row["area"] == area]

    def count(self, db, scope, query) -> int:
        return len(self._seen(query))

    def page(self, db, scope, query) -> DatasetPage:
        rows, start = self._seen(query), int(query.after or 0)
        more = start + 2 < len(rows)
        return DatasetPage(rows[start : start + 2], str(start + 2) if more else None)


def _row(area, amount, currency, items, day) -> dict[str, object]:
    return {
        "area": area,
        "amount": None if amount is None else Decimal(amount),
        "currency": currency,
        "items": items,
        "day": day,
    }


def _viewer(person: uuid.UUID, *permissions: str) -> Viewer:
    return Viewer(person, frozenset(permissions).__contains__, "staff")


BOSS = ("orders.read", "orders.all", "reporting.periods.close", "reporting.views.share")
BY_AREA = ReportShape("orders.book", group_by=("area",), totals=(Total("amount"),))


@pytest.fixture
def world(database, monkeypatch):
    admin_url, app_url = database
    admin, app = create_engine(admin_url), create_engine(app_url)
    tenant = add_tenant(admin, "figures")
    reader = Reader()
    orders = ModuleManifest(
        code="orders",
        version="1.0.0",
        dependencies=("reporting",),
        datasets=(
            Dataset(
                "orders.book",
                "Orders",
                COLUMNS,
                "orders.read",
                reader,
                (SourceFilter("area", reads=()),),
                dated=True,
                currencies={"amount": "currency"},
                sees_all="orders.all",
            ),
        ),
        contributions=(
            Contribution(
                REPORTS_POINT,
                ReportDefinition("orders.by_area", "By area", BY_AREA),
            ),
        ),
    )
    monkeypatch.setattr(contributions, "_active", None)
    monkeypatch.setattr(contributions, "_datasets", ())
    manifests = [files, timers, module, orders]
    install_contributions(ContributionRegistry(manifests))
    for state, registry in (
        (audit_actions, audit_actions.AuditActionRegistry),
        (setting_domains, setting_domains.SettingDomainRegistry),
    ):
        monkeypatch.setattr(
            state, "_active_registry", registry.from_manifests(manifests)
        )
    monkeypatch.setattr(source_applications, "_host_application", "test_host")
    db = tenant_session(app, tenant)
    yield {
        "db": db,
        "scope": TenantScope(tenant),
        "reader": reader,
        "boss": _viewer(add_person(admin, tenant), *BOSS),
        "clerk": _viewer(add_person(admin, tenant), "orders.read"),
        "admin": admin,
    }
    db.close()
    admin.dispose()
    app.dispose()


def _run(world, shape=BY_AREA, who="boss", period=None):
    return run_report(
        world["db"],
        scope=world["scope"],
        viewer=world[who],
        shape=shape,
        now=NOW,
        period=period,
    )


def _close(world, who="boss", ref="report:orders.by_area", period=JANUARY, now=NOW):
    return close_period(
        world["db"],
        scope=world["scope"],
        viewer=world[who],
        ref=ref,
        period_start=period[0],
        period_end=period[1],
        now=now,
    )


def _figures(world, who="boss", ref="report:orders.by_area"):
    return period_figures(
        world["db"],
        scope=world["scope"],
        viewer=world[who],
        ref=ref,
        period_start=JANUARY[0],
        period_end=JANUARY[1],
        now=NOW,
    )


def test_grouping_and_totals_never_add_two_currencies(world) -> None:
    figures = _run(world)
    assert figures.columns == ("area", "currency", "count", "sum_amount")
    assert figures.rows == (
        ("north", "NGN", "2", "15.00"),
        ("south", "NGN", "1", ""),
        ("south", "USD", "1", "7"),
    )
    assert figures.total_columns == ("currency", "count", "sum_amount")
    assert figures.totals == (("NGN", "3", "15.00"), ("USD", "1", "7"))
    assert figures.record_count == 4 and figures.closed_at is None
    low = ReportShape("orders.book", totals=(Total("items", "min"),))
    assert _run(world, low).rows == (("4", "1"),)
    high = ReportShape(
        "orders.book", {"area": "south"}, totals=(Total("items", "max"),)
    )
    assert _run(world, high).rows == (("2", "5"),)


def test_rows_and_periods_follow_the_asker(world) -> None:
    assert _run(world, who="clerk").totals == (("NGN", "2", "15.00"),)
    assert _run(world, period=JANUARY).record_count == 3
    with pytest.raises(ReportingNotFound):
        run_report(
            world["db"],
            scope=world["scope"],
            viewer=_viewer(add_person(world["admin"], world["scope"].tenant_id)),
            shape=BY_AREA,
            now=NOW,
        )


@pytest.mark.parametrize(
    "shape",
    [
        ReportShape("orders.book", group_by=("nobody",)),
        ReportShape("orders.book", group_by=("area", "area")),
        ReportShape("orders.book", totals=(Total("area"),)),
        ReportShape("orders.book", totals=(Total("items", "median"),)),
        ReportShape("orders.book", {"nobody": "x"}),
    ],
)
def test_a_wrong_shape_is_refused(world, shape) -> None:
    with pytest.raises(ReportingRefused):
        _run(world, shape)


def test_views_are_private_unless_shared_with_permission(world) -> None:
    db, scope = world["db"], world["scope"]
    mine = save_view(db, scope=scope, viewer=world["clerk"], name="Mine", shape=BY_AREA)
    assert mine.shape.group_by == ("area", "currency")
    with pytest.raises(ReportingRefused):
        save_view(
            db,
            scope=scope,
            viewer=world["clerk"],
            name="All",
            shape=BY_AREA,
            shared=True,
        )
    shared = save_view(
        db, scope=scope, viewer=world["boss"], name="All", shape=BY_AREA, shared=True
    )
    names = [v.name for v in saved_views(db, scope=scope, viewer=world["clerk"])]
    assert names == ["All", "Mine"]
    assert [v.name for v in saved_views(db, scope=scope, viewer=world["boss"])] == [
        "All"
    ]
    for who, view in (("clerk", shared), ("boss", mine)):
        with pytest.raises(ReportingNotFound):
            delete_view(db, scope=scope, viewer=world[who], view_id=view.id)
    delete_view(db, scope=scope, viewer=world["clerk"], view_id=mine.id)
    assert len(saved_views(db, scope=scope, viewer=world["clerk"])) == 1
    assert [r.code for r in reports_for(world["clerk"])] == ["orders.by_area"]


def test_a_closed_period_keeps_its_figures(world) -> None:
    closed = _close(world)
    world["db"].commit()
    assert closed.closed_at == NOW and closed.record_count == 3
    world["reader"].rows.append(_row("north", "100", "NGN", 1, date(2026, 1, 30)))
    assert _figures(world).rows == closed.rows
    assert _run(world, period=JANUARY).record_count == 4
    theirs = _figures(world, who="clerk")  # their own records, worked out now
    assert theirs.closed_at is None and theirs.record_count == 3
    with pytest.raises(ReportingConflict):
        _close(world)
    with world["admin"].connect() as conn:
        actions = conn.scalars(
            text("SELECT action FROM public.audit_events WHERE tenant_id = :t"),
            {"t": world["scope"].tenant_id},
        ).all()
    assert actions == ["reporting.period.closed"]


def test_stored_figures_outlive_the_view_they_came_from(world) -> None:
    db, scope = world["db"], world["scope"]
    view = save_view(db, scope=scope, viewer=world["boss"], name="V", shape=BY_AREA)
    closed = _close(world, ref=view.ref)
    delete_view(db, scope=scope, viewer=world["boss"], view_id=view.id)
    db.commit()
    assert _figures(world, ref=view.ref).rows == closed.rows


def test_closing_needs_permission_whole_sight_and_a_finished_period(world) -> None:
    for who in ("clerk",):
        with pytest.raises(ReportingRefused):
            _close(world, who=who)
    world["clerk"] = _viewer(
        add_person(world["admin"], world["scope"].tenant_id),
        "orders.read",
        "reporting.periods.close",
    )
    with pytest.raises(ReportingRefused):
        _close(world, who="clerk")
    with pytest.raises(ReportingRefused):
        _close(world, now=datetime(2026, 1, 31, 23, tzinfo=UTC))


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE mod_reporting.period_closes SET title = 'x'",
        "DELETE FROM mod_reporting.period_closes",
    ],
)
def test_the_database_refuses_to_change_closed_figures(world, statement) -> None:
    _close(world)
    world["db"].commit()
    with world["admin"].connect() as conn, pytest.raises(DBAPIError):
        conn.execute(text(statement))


def _unmark_the_currency(world, monkeypatch) -> None:
    from dataclasses import replace

    from dotmac_kernel import contributions
    from dotmac_kernel.datasets import Use

    data = next(d for d in contributions._datasets if "currency" in str(d.currencies))
    monkeypatch.setattr(data.reader, "enforces_uses", True, raising=False)
    columns = tuple(
        replace(c, uses=Use.LIST if c.name == "currency" else Use.FILE)
        for c in data.columns
    )
    again = replace(data, columns=columns)
    monkeypatch.setattr(
        contributions,
        "_datasets",
        tuple(again if d.code == data.code else d for d in contributions._datasets),
    )


def test_a_report_takes_no_amount_whose_currency_is_unmarked(
    world, monkeypatch
) -> None:
    _unmark_the_currency(world, monkeypatch)
    with pytest.raises(ReportingRefused, match="'currency' is not marked for files"):
        _run(world)


def test_stored_figures_are_not_shown_once_a_field_loses_its_mark(
    world, monkeypatch
) -> None:
    assert _close(world).closed_at == NOW
    _unmark_the_currency(world, monkeypatch)
    with pytest.raises(ReportingRefused):
        _figures(world)


def test_a_money_file_with_another_sum_than_the_screen_is_not_as_seen() -> None:
    money = SimpleNamespace(
        columns=(SourceColumn("amount", ColumnType.MONEY),),
        currencies={},
        reader=SimpleNamespace(
            count=lambda *a: 1,
            page=lambda *a: SimpleNamespace(rows=[{"amount": "10"}], next=None),
        ),
    )
    made = ExportSeen(("amount",), 1, (("amount", "", Decimal("9")),))
    query = DatasetQuery(
        Viewer(uuid.uuid4(), lambda code: True, "staff"), (), {}, None, 10
    )
    assert not as_on_screen(None, None, money, query, made)
    assert as_on_screen(
        None, None, money, query, replace(made, totals=(("amount", "", Decimal(10)),))
    )
