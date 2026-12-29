"""The ready reports of subscriptions and usage fit their data, and what was not
read is said, never counted as nothing."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from dotmac_billing import report_datasets
from dotmac_kernel import measures
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import STAFF, DatasetQuery, Viewer
from dotmac_subscriptions import reports, subscribers
from dotmac_ticketing.screens import complaints
from dotmac_usage import use_report


@pytest.mark.parametrize(
    ("datasets", "declared"),
    [
        (reports.DATASETS, reports.REPORTS),
        (use_report.DATASETS, use_report.REPORTS),
        (report_datasets.DATASETS, report_datasets.REPORTS),
        (subscribers.DATASETS, subscribers.REPORTS),
        (complaints.DATASETS, complaints.REPORTS),
    ],
    ids=["subscriptions", "usage", "billing", "subscribers", "complaints"],
)
def test_every_report_names_what_its_data_has(datasets, declared) -> None:
    held = {data.code: data for data in datasets}
    for report in declared:
        shape = report.shape
        data = held[shape.dataset]
        names = {column.name for column in data.columns}
        used = {*shape.group_by, *shape.columns, *(t.column for t in shape.totals)}
        assert used <= names, report.code
        assert set(shape.filters) <= {item.name for item in data.filters}


def test_the_discount_figure_fits_its_data() -> None:
    (measure,) = reports.MEASURES
    assert measures.check_measure(measure, reports.DATASETS[1]) == ""


@pytest.mark.parametrize(
    ("counted", "used", "state"),
    [(True, 500, "not read"), (True, 0, "read"), (False, None, "not counted")],
    ids=["unread", "nothing", "never"],
)
def test_what_was_not_read_is_said(
    monkeypatch: pytest.MonkeyPatch, counted: bool, used: int | None, state: str
) -> None:
    monkeypatch.setattr(use_report, "used_between", lambda *a, **k: used)
    days = [date(2026, 3, 2)] if state == "not read" else []
    monkeypatch.setattr(use_report, "unread_days", lambda *a, **k: days)
    monkeypatch.setattr(use_report, "customers_by_id", lambda *a, **k: {})
    service = uuid.uuid4()
    meters = [(service, None)] if counted else []
    monkeypatch.setattr(use_report, "_known", lambda *a: {service: None})
    found = SimpleNamespace(tuples=lambda: SimpleNamespace(all=lambda: meters))
    db = SimpleNamespace(execute=lambda statement: found)
    query = DatasetQuery(
        Viewer(uuid.uuid4(), lambda right: True, STAFF),
        ("bytes", "state"),
        {},
        None,
        10,
        date(2026, 3, 1),
        date(2026, 3, 31),
        zone=UTC,
    )
    assert query.moment <= datetime.now(UTC)
    reader = use_report.DATASETS[0].reader
    (row,) = reader.page(db, TenantScope(uuid.uuid4()), query).rows
    assert (row["bytes"], row["state"]) == (used, state)


@pytest.mark.parametrize(
    "module", [subscribers, complaints], ids=["subscribers", "complaints"]
)
def test_the_return_figures_and_layouts_fit(module) -> None:
    held = {data.code: data for data in module.DATASETS}
    for measure in module.MEASURES:
        assert measures.check_measure(measure, held[measure.dataset]) == ""
    for layout in module.LAYOUTS:
        names = {column.name for column in held[layout.data].columns}
        assert {c["sources"][0]["field"] for c in layout.columns} <= names
