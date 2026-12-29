"""Removed accounts, chosen records, related records and column permissions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from dotmac_durable_timers.manifest import module as timers
from dotmac_files import LocalDiskStorageProvider
from dotmac_files.manifest import module as files
from dotmac_kernel import (
    audit_actions,
    contributions,
    setting_domains,
    source_applications,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import (
    ContributionRegistry,
    install_contributions,
)
from dotmac_kernel.datasets import (
    ColumnType,
    Dataset,
    DatasetPage,
    RelatedColumns,
    SourceColumn,
    SourceFilter,
    Viewer,
)
from dotmac_kernel.models import Party
from dotmac_kernel.modules import ModuleManifest
from dotmac_reporting.errors import ReportingNotFound, ReportingRefused
from dotmac_reporting.exports import (
    ExportFormat,
    ExportPorts,
    all_exports,
    expire_exports,
    install_export_ports,
    my_exports,
    open_export,
    read_export,
    request_export,
)
from dotmac_reporting.figures import (
    ReportShape,
    Total,
    close_period,
    forget_removed_owners,
    period_figures,
    run_report,
    save_view,
    saved_views,
)
from dotmac_reporting.manifest import module
from dotmac_reporting.models import ExportRecord, SavedView
from reporting_support import (
    Events,
    add_person,
    add_tenant,
    plain_display,
    snapshot_session,
    tenant_session,
)
from sqlalchemy import create_engine, delete, select, update

NOW = datetime(2026, 3, 1, 12, tzinfo=UTC)


class Reader:
    """Rows by id. ``seen`` is which ids a viewer without ``all`` may see."""

    def __init__(self, rows, seen) -> None:
        self.rows, self.seen, self.asked = rows, seen, []
        self.ignores_choice = False

    def _rows(self, query):
        rows = [
            row
            for row in self.rows
            if query.viewer.holds("all") or row["id"] in self.seen
        ]
        if query.ids and not self.ignores_choice:
            rows = [row for row in rows if row["id"] in query.ids]
        return rows

    def count(self, db, scope, query) -> int:
        rows = self._rows(query)
        return min(len(rows), len(query.ids)) if query.ids else len(rows)

    def page(self, db, scope, query) -> DatasetPage:
        self.asked.append(query)
        return DatasetPage(
            [{name: row[name] for name in query.columns} for row in self._rows(query)]
        )


def _invoices() -> Reader:
    return Reader(
        [
            {"id": "i1", "customer": "c1", "amount": 5, "margin": 1, "day": 1},
            {"id": "i2", "customer": "c2", "amount": 7, "margin": 2, "day": 2},
            {"id": "i3", "customer": None, "amount": 9, "margin": 3, "day": 3},
        ],
        {"i1", "i2"},
    )


def _customers() -> Reader:
    return Reader(
        [
            {"id": "c1", "name": "Ada", "phone": "111"},
            {"id": "c2", "name": "Bo", "phone": "222"},
        ],
        {"c1"},
    )


@pytest.fixture
def world(database, tmp_path, monkeypatch):
    admin_url, app_url = database
    admin, app = create_engine(admin_url), create_engine(app_url)
    tenant = add_tenant(admin, "gaps")
    invoices, customers = _invoices(), _customers()
    orders = ModuleManifest(
        code="orders",
        version="1.0.0",
        dependencies=("reporting",),
        datasets=(
            Dataset(
                "orders.invoices",
                "Invoices",
                (
                    SourceColumn("id"),
                    SourceColumn("customer"),
                    SourceColumn("amount", ColumnType.INTEGER),
                    SourceColumn("margin", ColumnType.INTEGER, permission="margin"),
                ),
                "read",
                invoices,
                (SourceFilter("margin", ColumnType.INTEGER, reads=()),),
                sees_all="all",
                dated=True,
                key="id",
                order=("id",),
                export_permission="export",
                related=(
                    RelatedColumns(
                        "buyer",
                        "Customer",
                        "orders.customers",
                        "customer",
                        ("name", "phone"),
                    ),
                ),
            ),
            Dataset(
                "orders.customers",
                "Customers",
                (
                    SourceColumn("id"),
                    SourceColumn("name"),
                    SourceColumn("phone", permission="phones"),
                ),
                "customers.read",
                customers,
                key="id",
                order=("id",),
                export_permission="customers.export",
            ),
        ),
    )
    manifests = [files, timers, module, orders]
    monkeypatch.setattr(contributions, "_active", None)
    monkeypatch.setattr(contributions, "_datasets", ())
    install_contributions(ContributionRegistry(manifests))
    for state, registry in (
        (audit_actions, audit_actions.AuditActionRegistry),
        (setting_domains, setting_domains.SettingDomainRegistry),
    ):
        monkeypatch.setattr(
            state, "_active_registry", registry.from_manifests(manifests)
        )
    monkeypatch.setattr(source_applications, "_host_application", "test_host")
    plain_display(monkeypatch)
    install_export_ports(
        ExportPorts(
            LocalDiskStorageProvider(tmp_path),
            events=Events(),
            snapshot=lambda t: snapshot_session(app, t),
        )
    )
    db = tenant_session(app, tenant)
    held = {
        "read",
        "export",
        "customers.read",
        "customers.export",
        "reporting.periods.close",
    }
    person = add_person(admin, tenant)
    yield {
        "db": db,
        "scope": TenantScope(tenant),
        "held": held,
        "viewer": Viewer(person, lambda code: code in held, "staff"),
        "invoices": invoices,
        "customers": customers,
        "admin": admin,
    }
    install_export_ports(None)
    db.close()
    admin.dispose()
    app.dispose()


def _export(world, **kwargs):
    view = request_export(
        world["db"],
        scope=world["scope"],
        viewer=world["viewer"],
        dataset_code="orders.invoices",
        file_format=ExportFormat.CSV,
        now=NOW,
        **kwargs,
    )
    world["db"].commit()
    return view


def _file(world, export_id) -> list[str]:
    target = open_export(
        world["db"],
        scope=world["scope"],
        viewer=world["viewer"],
        export_id=export_id,
        now=NOW,
    )
    world["db"].commit()
    return read_export(scope=world["scope"], target=target).content.decode().split()


def test_chosen_records_stay_within_row_permission(world) -> None:
    # i3 is not this person's to see: no shorter file is made.
    with pytest.raises(ReportingRefused, match="1 of 2 chosen records can no longer"):
        _export(world, ids=["i2", "i3"], columns=["id", "amount"])
    world["db"].rollback()
    view = _export(world, ids=["i2"], columns=["id", "amount"])
    assert _file(world, view.id) == ["id,amount", "i2,7"]
    assert world["db"].scalar(select(ExportRecord.chosen_ids)) == ["i2"]
    expire_exports(world["db"], scope=world["scope"], now=NOW + timedelta(days=8))
    assert world["db"].scalar(select(ExportRecord.chosen_ids)) is None


def test_a_reader_that_ignores_the_choice_is_refused(world) -> None:
    world["invoices"].ignores_choice = True
    with pytest.raises(ReportingRefused):
        _export(world, ids=["i1"])


def test_related_columns_follow_the_other_records_permissions(world) -> None:
    columns = ["id", "buyer.name"]
    view = _export(world, columns=columns)
    # c2 is not this person's to see: its cell is empty, the invoice stays.
    assert _file(world, view.id) == ["id,Customer", "name", "i1,Ada", "i2,"]
    with pytest.raises(ReportingRefused):
        _export(world, columns=["buyer.phone"])
    world["held"].add("phones")
    assert "111" in " ".join(_file(world, _export(world).id))
    world["held"].discard("customers.read")
    with pytest.raises(ReportingRefused):
        _export(world, columns=columns)
    with pytest.raises(ReportingRefused):  # already written, no longer visible
        _file(world, view.id)


def test_a_hidden_column_cannot_be_exported_filtered_or_totalled(world) -> None:
    assert "margin" not in _file(world, _export(world).id)[0]
    for bad in ({"columns": ["margin"]}, {"filters": {"margin": "1"}}):
        with pytest.raises(ReportingRefused):
            _export(world, **bad)
    with pytest.raises(ReportingRefused):
        run_report(
            world["db"],
            scope=world["scope"],
            viewer=world["viewer"],
            shape=ReportShape("orders.invoices", totals=(Total("margin"),)),
            now=NOW,
        )
    assert "margin" not in world["invoices"].asked[-1].columns


def test_stored_figures_of_a_hidden_column_are_not_shown(world) -> None:
    world["held"].update({"all", "margin"})
    shape = ReportShape("orders.invoices", totals=(Total("margin"),))
    view = save_view(
        world["db"],
        scope=world["scope"],
        viewer=world["viewer"],
        name="margin",
        shape=shape,
    )
    asked = {
        "scope": world["scope"],
        "viewer": world["viewer"],
        "ref": view.ref,
        "period_start": NOW.date().replace(month=1),
        "period_end": NOW.date().replace(month=1, day=31),
        "now": NOW,
    }
    world["invoices"].rows = [
        {**row, "day": NOW.date().replace(month=1)} for row in world["invoices"].rows
    ]
    close_period(world["db"], **asked)
    assert period_figures(world["db"], **asked).closed_at == NOW
    world["held"].discard("margin")
    with pytest.raises(ReportingRefused):
        period_figures(world["db"], **asked)


@pytest.mark.parametrize("how", ["removed", "deactivated"])
def test_a_removed_account_is_refused_at_once_before_any_sweep(world, how) -> None:
    db, scope, viewer = world["db"], world["scope"], world["viewer"]
    export = _export(world)
    save_view(
        db,
        scope=scope,
        viewer=viewer,
        name="mine",
        shape=ReportShape("orders.invoices"),
    )
    db.commit()
    with world["admin"].begin() as admin:
        where = Party.id == viewer.person_id
        if how == "removed":
            admin.execute(delete(Party).where(where))
        else:
            admin.execute(update(Party).where(where).values(is_active=False))
    mine = {"scope": scope, "viewer": viewer}
    for refused in (
        lambda: saved_views(db, **mine),
        lambda: my_exports(db, **mine),
        lambda: all_exports(db, **mine),
        lambda: open_export(db, export_id=export.id, now=NOW, **mine),
        lambda: _export(world),
        lambda: run_report(db, shape=ReportShape("orders.invoices"), now=NOW, **mine),
    ):
        with pytest.raises(ReportingNotFound):
            refused()
    assert db.scalar(select(SavedView.name)) == "mine"  # not yet swept
    removed = forget_removed_owners(db, scope=scope, now=NOW)
    assert removed == 1
    assert db.scalar(select(SavedView.name)) is None
    assert expire_exports(db, scope=scope, now=NOW) == 1


def test_the_export_right_of_related_data_is_asked_at_the_download(world) -> None:
    view = _export(world, columns=["id", "buyer.name"])
    assert _file(world, view.id)
    world["held"].discard("customers.export")
    with pytest.raises(ReportingRefused):
        _file(world, view.id)
