"""First status is present before a save. Written, not run until phase 13."""

from datetime import UTC, date, datetime
from importlib import import_module
from types import SimpleNamespace
from uuid import uuid4

import pytest


class _Pending:
    """Capture pending objects without a database or insert-time defaults."""

    def __init__(self, found=None):
        self.added = []
        self.found = found

    def add(self, row):
        self.added.append(row)

    def scalar(self, query):
        return self.found

    def flush(self):
        pass


_CREATES = (
    ("dotmac_billing.invoice_draft", "_new", "draft"),
    ("dotmac_billing.pay_for_others", "_new", "draft"),
    ("dotmac_campaigns.marketing", "_make", "draft"),
    ("dotmac_inventory.requests", "_draft", "draft"),
    ("dotmac_money_flows.bank_money", "_new", "draft"),
    ("dotmac_performance.goals", "make_goal", "draft"),
    ("dotmac_performance.goals", "propose_own", "draft"),
    ("dotmac_performance.plans", "make_card", "draft"),
    ("dotmac_performance.plans", "make_plan", "draft"),
    ("dotmac_commercial_agreements.contracts", "_make", "open"),
    ("dotmac_sales.definitions", "_make_lead", "new"),
)


def _prepare(monkeypatch, module_name, command):
    module = import_module(module_name)
    db = _Pending()
    ctx = SimpleNamespace(
        db=db, tenant_id=uuid4(), now=datetime(2027, 1, 2, tzinfo=UTC)
    )
    record_id = uuid4()
    values = {}
    if module_name == "dotmac_billing.invoice_draft":
        values = {"billing_account_id": uuid4(), "note": "Example invoice"}
        monkeypatch.setattr(
            module, "account_of", lambda *args: SimpleNamespace(currency="XTS")
        )
    elif module_name == "dotmac_billing.pay_for_others":
        values = {"billing_account_id": uuid4()}
        monkeypatch.setattr(module, "_on", lambda *args: True)
        monkeypatch.setattr(
            module, "_account", lambda *args: SimpleNamespace(currency="XTS")
        )
    elif module_name == "dotmac_campaigns.marketing":
        values = {"code": "Example-Campaign"}
    elif module_name == "dotmac_inventory.requests":
        monkeypatch.setattr(module, "company_day", lambda *args: date(2027, 1, 2))
        values = {"from_warehouse": uuid4()}
        return module, db, ctx, record_id, values
    elif module_name == "dotmac_money_flows.bank_money":
        values = {"statement_line_id": uuid4(), "billing_account_id": uuid4()}
        monkeypatch.setattr(module, "_checked", lambda *args: ("Example line", "XTS"))
    elif module_name.startswith("dotmac_performance."):
        values = {"employee_id": uuid4()}
        if command != "propose_own":
            monkeypatch.setattr(module, "_for_another", lambda *args: None)
        if command == "make_plan":
            monkeypatch.setattr(module, "asked_leader", lambda *args: None)
    elif module_name == "dotmac_commercial_agreements.contracts":
        values = {"customer_id": uuid4(), "starts_on": date(2027, 1, 2)}
        monkeypatch.setattr(module, "_term", lambda *args: None)
    elif module_name == "dotmac_sales.definitions":
        values = {"party_id": uuid4(), "currency": "xts"}
        monkeypatch.setattr(module, "_name", lambda *args: "Example person")
        for helper in ("_stage_fits", "_source_named", "_takes_chance"):
            monkeypatch.setattr(module, helper, lambda *args: None)
        monkeypatch.setattr(module, "resolve", lambda *args, **kwargs: False)
    return module, db, ctx, record_id, values


def _create(module, command, ctx, record_id, values):
    if command == "_draft":
        return module._draft(
            ctx, module.DocumentKind.ISSUE, "example.request", [], **values
        )
    return getattr(module, command)(ctx, record_id, values)


@pytest.mark.parametrize(("module_name", "command", "first"), _CREATES)
def test_first_status_is_set_before_insert_defaults(
    monkeypatch, module_name, command, first
):
    module, db, ctx, record_id, values = _prepare(monkeypatch, module_name, command)
    original = dict(values)
    _create(module, command, ctx, record_id, values)
    (row,) = db.added
    assert row.status == first
    assert row.tenant_id == ctx.tenant_id
    assert values == original
    if command != "_draft":
        assert row.id == record_id
    if command == "propose_own":
        assert row.proposed_by_self is True
    if module_name == "dotmac_campaigns.marketing":
        assert row.code == "example-campaign"
    if module_name == "dotmac_sales.definitions":
        assert row.currency == "XTS"
        assert row.subject_label == "Example person"


@pytest.mark.parametrize(("module_name", "command", "first"), _CREATES)
def test_unexpected_status_cannot_override_the_first_status(
    monkeypatch, module_name, command, first
):
    module, db, ctx, record_id, values = _prepare(monkeypatch, module_name, command)
    values["status"] = "unexpected"
    with pytest.raises(TypeError, match="status"):
        _create(module, command, ctx, record_id, values)
    assert db.added == []
    assert values["status"] == "unexpected"


_FEEDS = ("dotmac_payables.supplier_feed", "dotmac_projects.project_feed")


def _incoming():
    return SimpleNamespace(
        tenant_id=uuid4(),
        installation_id=uuid4(),
        payload={
            "id": "example-1",
            "record": {
                "name": "Example offer",
                "status": "completed",
                "standing": "accepted",
            },
        },
    )


@pytest.mark.parametrize("module_name", _FEEDS)
def test_incoming_offer_waits_for_acceptance_before_its_first_save(module_name):
    module = import_module(module_name)
    db = _Pending()
    record = _incoming()
    module.take(db, record)
    (row,) = db.added
    assert row.standing is module.OfferStanding.WAITING
    assert row.tenant_id == record.tenant_id
    assert row.installation_id == record.installation_id
    assert row.other_id == "example-1"
    if module_name == "dotmac_projects.project_feed":
        assert row.status == "completed"


@pytest.mark.parametrize("module_name", _FEEDS)
def test_changed_accepted_offer_keeps_the_existing_transition(module_name):
    module = import_module(module_name)
    row = SimpleNamespace(
        **{field: "Before" for field, _ in module._SIZES},
        standing=module.OfferStanding.ACCEPTED,
    )
    for field in getattr(module, "_DAYS", ()):
        setattr(row, field, None)
    db = _Pending(row)
    module.take(db, _incoming())
    assert row.standing is module.OfferStanding.CHANGED
    assert row.name == "Example offer"
    assert db.added == []


@pytest.mark.parametrize("module_name", _FEEDS)
def test_deleted_offer_is_not_born(module_name):
    record = _incoming()
    record.payload["deleted"] = True
    db = _Pending()
    import_module(module_name).take(db, record)
    assert db.added == []
