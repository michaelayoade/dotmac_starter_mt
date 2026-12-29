"""A control figure from the job that makes it, through the published list, to
the books that count its checksum again (D-2477). With Tax and without.

Written new, not run. Stand-ins: what billing's documents say (each by its own
reading), the page's hold-back, and the database. The words, the checksum, the
list and the receiver are the real ones.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting import control_figures
from dotmac_accounting.models import ControlFigureReceived
from dotmac_billing import control_figure, daily_total_feed
from dotmac_billing.models import ControlFigureMade
from dotmac_kernel import resource_api, settings_resolver, source_applications
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.testing.stand_ins import stand_in

_NOW = datetime(2026, 6, 3, 1, tzinfo=UTC)
_TAX_DAY = (SettingDomain("tax"), "returns_filed_from")


class _Db:
    """Keeps what is added; nothing was made or received before."""

    def __init__(self) -> None:
        self.added: list = []

    def connection(self):
        return SimpleNamespace(get_isolation_level=lambda: "REPEATABLE READ")

    def scalar(self, statement):
        return None

    def add(self, row) -> None:
        self.added.append(row)

    def flush(self) -> None:
        pass


@pytest.fixture
def made(monkeypatch: pytest.MonkeyPatch):
    says = {
        "company_day": lambda *a: date(2026, 6, 3),
        "kept_not_sent": lambda *a: [],
        "_totals_since": lambda *a: [],
        "_owed": lambda *a: {"NGN": Decimal("107500.00")},
        "_on_account": lambda *a: {},
        "invoice_tax": lambda *a: {("NGN", "tax_code_id", "vat"): Decimal(7500)},
        "_without_order": lambda *a: [],
    }
    for name, answer in says.items():
        monkeypatch.setattr(
            control_figure, name, stand_in(getattr(control_figure, name), answer)
        )

    def make() -> ControlFigureMade:
        db = _Db()
        assert control_figure.make_control_figure(db, uuid4(), _NOW, []) == 1
        (row,) = db.added
        return row

    return make


def _read(row: ControlFigureMade, monkeypatch: pytest.MonkeyPatch) -> dict:
    """The record as the other application gets it, by the list's own address."""
    record = dict(control_figure.DECLARATION.serialize(row))
    page = SimpleNamespace(as_dict=lambda: {"items": [{"record": record}]})
    monkeypatch.setattr(source_applications, "_host_application", "starter")
    monkeypatch.setattr(
        resource_api, "_FEED_MARK", [lambda db, principal: ("mark-of-here", False)]
    )
    monkeypatch.setattr(resource_api, "changes_page", lambda *a, **k: page)
    path = resource_api.feed_path(control_figure.RESOURCE)
    (route,) = (one for one in control_figure.router.routes if one.path == path)
    answer = route.endpoint(db=None, principal=None)
    return json.loads(answer.body)["items"][0]["record"]


def _received(record: dict) -> ControlFigureReceived:
    db = _Db()
    control_figures.receive(
        db,
        SimpleNamespace(
            tenant_id=uuid4(),
            installation_id=uuid4(),
            payload={"record": record},
        ),
    )
    (row,) = db.added
    return row


def test_with_tax_the_books_take_the_figure(made, monkeypatch) -> None:
    monkeypatch.setitem(settings_resolver._REGISTRY, _TAX_DAY, SimpleNamespace())
    monkeypatch.setattr(
        control_figure,
        "resolve_value",
        stand_in(control_figure.resolve_value, lambda *a, **k: date(2026, 6, 1)),
    )
    row = _received(_read(made(), monkeypatch))
    assert row.content["vat_from"] == "2026-06-01"
    assert row.content["owed"] == [["NGN", "107500", "0", "0"]]


def test_without_tax_the_books_take_the_figure(made, monkeypatch) -> None:
    monkeypatch.delitem(settings_resolver._REGISTRY, _TAX_DAY, raising=False)
    row = _received(_read(made(), monkeypatch))
    assert "vat_from" not in row.content
    assert row.content["tax"] == [["NGN", "tax_code_id", "vat", "7500", "0"]]


def test_a_figure_changed_on_the_way_is_refused(made, monkeypatch) -> None:
    record = _read(made(), monkeypatch)
    record["owed"] = [["NGN", "107499", "0", "0"]]
    with pytest.raises(ValueError, match="does not match its checksum"):
        _received(record)


def test_a_word_the_list_does_not_publish_is_refused_when_made(
    made, monkeypatch
) -> None:
    monkeypatch.setattr(
        control_figure, "_vat_from", lambda db, tenant_id: {"something_new": "1"}
    )
    with pytest.raises(ValueError, match=r"not published: .*something_new"):
        made()


@pytest.mark.parametrize("module", [control_figure, daily_total_feed])
def test_a_list_that_leaves_out_what_its_checksum_covers_does_not_start(
    module,
) -> None:
    whole = module._FIELDS
    assert module.DECLARATION.sealed == whole - {"checksum"}
    for left_out in ("number", "checksum"):
        with pytest.raises(ValueError, match=f"does not publish: {left_out}"):
            resource_api.publish_router(module.DECLARATION, fields=whole - {left_out})
    with pytest.raises(ValueError, match="same for every caller"):
        resource_api.publish_router(
            module.DECLARATION, fields=lambda db, principal: whole
        )
