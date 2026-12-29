"""The export gate inside a host's command boundary.

A host may own its transaction and refuse every completion it did not ask for,
a savepoint release included, admitting only the Kernel's claimable
``conflict_savepoint``. The gate has to work there, on a file, a refusal and a
failed read alike.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from zoneinfo import ZoneInfo

import dotmac_kernel.list_export as road
import pytest
from dotmac_kernel import display
from dotmac_kernel.transactions import (
    claim_conflict_savepoint_commit,
    current_conflict_savepoint,
)
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from tests.unit import test_dataset_export as datasets
from tests.unit import test_export_road as base_road
from tests.unit import test_lists_contract as base

_restore = base._restore_the_spec_registry
_record = base._record_exports
own_limit = base_road.own_limit


class HostRefused(RuntimeError):
    code = "host.nested_transaction_completion"


@contextmanager
def boundary(db: Session) -> Iterator[list[str]]:
    """What a host's command does: one root, completed by the host alone."""
    db.flush()
    db.connection()  # begins the root when nothing has yet
    root = db.get_transaction()
    broken: list[str] = []

    def before_commit(session: Session) -> None:
        if not claim_conflict_savepoint_commit(session, expected_root=root):
            broken.append("commit")
            raise HostRefused("only the boundary completes")

    def after_soft_rollback(session: Session, previous) -> None:
        state = current_conflict_savepoint(session)
        if state is None or not (
            previous is state.savepoint
            or (previous.parent is state.savepoint and not previous.nested)
        ):
            broken.append("rollback")

    event.listen(db, "before_commit", before_commit)
    event.listen(db, "after_soft_rollback", after_soft_rollback)
    try:
        yield broken
    finally:
        event.remove(db, "before_commit", before_commit)
        event.remove(db, "after_soft_rollback", after_soft_rollback)


ROADS = ["list", "list-xlsx", "csv", "xlsx", "fixed", "rendered"]


def take(road_name, db, tenant, audits, rows=None):
    if road_name.startswith("list"):
        return base_road.run(
            db,
            tenant,
            audits=audits,
            file_format="xlsx" if road_name.endswith("xlsx") else "csv",
        )
    if road_name == "rendered":
        base.collect(audits)

        def render():
            if rows is not None:
                db.execute(text("SELECT * FROM no_such_table"))
            return b"%PDF-1.7", 1

        return road.export_rendered_file(
            base._ctx(db, tenant),
            render,
            code="ticket.report",
            read="ticket.read",
            permission="ticket.export",
            row_count=1,
            max_rows=10,
            filename="x",
            csv_available=False,
        )
    return base_road.prepared(road_name, db, tenant, (1,), audits)


@pytest.mark.parametrize("road_name", ROADS)
def test_a_file_inside_a_host_boundary(db, tenant_row, road_name) -> None:
    audits: list = []
    with boundary(db) as broken:
        out = take(road_name, db, tenant_row, audits)
    assert out.body and broken == []
    assert [a.refused for a in audits] == [""]


def test_a_failed_read_inside_a_host_boundary(db, tenant_row) -> None:
    def rows():
        db.execute(text("SELECT * FROM no_such_table"))
        yield ("never",)

    audits: list = []
    base.collect(audits)
    with boundary(db) as broken, pytest.raises(road.ExportRefused) as refused:
        road.export_csv_sections(
            base._ctx(db, tenant_row),
            [road_section(rows())],
            code="ticket.report",
            read="ticket.read",
            permission="ticket.export",
            filename="x",
        )
    assert type(refused.value) is road.ExportRefused and broken == []
    assert [a.refused for a in audits] == ["content"]


def road_section(rows):
    from dotmac_kernel.datasets import SourceColumn
    from dotmac_kernel.tabular import CsvSection

    return CsvSection([SourceColumn("a")], rows)


def test_a_renderer_that_fails_inside_a_host_boundary(db, tenant_row) -> None:
    from sqlalchemy.exc import OperationalError

    audits: list = []
    with boundary(db) as broken, pytest.raises(OperationalError):
        take("rendered", db, tenant_row, audits, rows="break")
    assert broken == [] and [a.refused for a in audits] == ["failed"]


@pytest.mark.parametrize("kind", ["list", "csv"])
def test_a_refusal_inside_a_host_boundary_leaves_one_line(
    db, tenant_row, own_limit, kind
) -> None:
    own_limit(lambda session, tenant_id: 1)
    audits: list = []
    with boundary(db) as broken, pytest.raises(road.ExportTooLarge):
        if kind == "list":
            base_road.run(db, tenant_row, audits=audits)
        else:
            base_road.prepared(kind, db, tenant_row, (2,), audits)
    assert broken == [] and [a.refused for a in audits] == ["limit"]


def test_a_failing_audit_inside_a_host_boundary_gives_no_file(
    db, tenant_row, monkeypatch
) -> None:
    def broken_audit(db, tenant_id, entry):
        raise RuntimeError("no audit")

    monkeypatch.setattr(road, "record_export", broken_audit)
    with boundary(db), pytest.raises(RuntimeError, match="no audit"):
        base_road.run(db, tenant_row)


@pytest.fixture
def warned(monkeypatch) -> list[str]:
    """The gate's warnings, whatever the process did to its logging."""
    lines: list[str] = []
    monkeypatch.setattr(
        road._log, "warning", lambda text, *args: lines.append(text % args)
    )
    return lines


def test_an_unreadable_limit_says_why_in_the_log(
    db, tenant_row, own_limit, warned
) -> None:
    def refused_by_the_host(session, tenant_id):
        raise HostRefused("alice@example.test")

    own_limit(refused_by_the_host)
    with pytest.raises(road.ExportLimitUnknown):
        base_road.run(db, tenant_row)
    assert "HostRefused (host.nested_transaction_completion)" in "".join(warned)
    assert "alice@example.test" not in "".join(warned)


def test_a_refusal_of_the_host_during_the_read_is_named_in_the_log(
    db, tenant_row, warned
) -> None:
    def rows():
        with db.begin_nested():  # a savepoint the host does not know
            pass
        yield ("never",)

    base.collect([])
    with boundary(db), pytest.raises(road.ExportRefused):
        road.export_csv_sections(
            base._ctx(db, tenant_row),
            [road_section(rows())],
            code="ticket.report",
            read="ticket.read",
            permission="ticket.export",
            filename="x",
        )
    assert "HostRefused (host.nested_transaction_completion)" in "".join(warned)


def test_a_data_object_export_with_the_apps_display_source(
    db, tenant_row, monkeypatch
) -> None:
    """The time zone is asked inside the gate, from the app's own source."""
    monkeypatch.setattr(display, "_display_source", display.settings_display)
    display.install_display_source(
        lambda session, tenant_id: display.DisplaySettings(
            ZoneInfo("Africa/Lagos"), "%d/%m/%Y", "%d/%m/%Y %H:%M"
        )
    )
    audits: list = []
    base.collect(audits)
    with boundary(db) as broken:
        out = datasets.take(db, tenant_row)
    assert out.body and broken == []
    assert [a.refused for a in audits] == [""]
