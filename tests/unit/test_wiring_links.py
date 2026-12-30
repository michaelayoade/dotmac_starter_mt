"""Links that took wiring out of the example application: each is named by its
owner, joins what it says, and never replaces what an application bound."""

from __future__ import annotations

from importlib import import_module
from typing import Any
from uuid import uuid4

import pytest

_LINKS = {
    "dotmac_subscriptions.campaign_dates_link": (
        "subscriptions",
        "customers",
        "party",
    ),
    "dotmac_commercial_agreements.campaign_dates_link": (
        "commercial_agreements",
        "customers",
        "party",
    ),
    "dotmac_commercial_agreements.customers_link": (
        "commercial_agreements",
        "customers",
        "party",
    ),
    "dotmac_subscriptions.agreements_link": (
        "subscriptions",
        "commercial_agreements",
    ),
    "dotmac_ticketing.campaign_dates_link": ("ticketing", "party"),
    "dotmac_reseller_management.campaign_dates_link": (
        "reseller_management",
        "customers",
        "party",
    ),
    "dotmac_reseller_management.month_link": (
        "reseller_management",
        "sales",
        "billing",
    ),
    "dotmac_reseller_management.sales_link": ("reseller_management", "sales"),
    "dotmac_files.connected_link": ("files", "integration"),
    "dotmac_imports.standard_host": ("imports", "files", "durable_timers"),
    "dotmac_payables.procurement_link": ("payables", "procurement"),
    "dotmac_procurement.approvals_link": ("procurement", "approvals"),
    "dotmac_inventory.purchase_link": ("inventory", "procurement"),
    "dotmac_document_rendering.files_link": ("document_rendering", "files"),
}


@pytest.mark.parametrize("name", sorted(_LINKS))
def test_the_link_joins_what_it_says_and_its_owner_names_it(name: str) -> None:
    joins = _LINKS[name]
    link = import_module(name).module
    owner = import_module(f"{name.rsplit('.', 1)[0]}.manifest").module

    assert link.joins == joins
    assert joins in [named.joins for named in owner.links]


def test_campaign_dates_are_offered_by_the_links_alone() -> None:
    from dotmac_party import dates

    for name in sorted(_LINKS):
        if name.endswith("campaign_dates_link"):
            import_module(name)

    assert {"service_started", "contract_ends"} <= set(dates.DATES)
    assert {"plan", "reseller"} <= set(dates.NARROWS)
    assert {"cut_off", "complaint"} <= set(dates.LEAVES)


def test_the_resellers_month_is_said_once() -> None:
    from dotmac_reseller_management import definitions
    from dotmac_reseller_management.month_link import figures

    assert definitions.MONTH_FIGURES.count(figures) == 1


def test_payables_defaults_keep_what_an_application_bound(
    monkeypatch: Any,
) -> None:
    from dotmac_payables import match
    from dotmac_procurement import ports

    own, other = (lambda *_: []), (lambda *_: None)
    monkeypatch.setattr(ports, "_bills", own)
    monkeypatch.setattr(ports, "_billed", None)
    monkeypatch.setattr(ports, "_credit", None)
    monkeypatch.setattr(match, "_orders", own)
    monkeypatch.setattr(match, "_billable", None)

    ports.default_bill_ports(other, other, other, other)
    match.default_order_ports(other, other)

    assert ports._bills is own
    assert ports._billed is other
    assert match._orders is own
    assert match._billable is other


def test_every_asked_thing_has_its_approval_process() -> None:
    from dotmac_procurement.approvals_link import ASKED, module

    assert set(ASKED) == {
        "requisition",
        "purchase_order",
        "award",
        "change_order",
        "award_above_estimate",
    }
    assert [c.entry.code for c in module.contributions] == [
        asked.process.code for asked in ASKED.values()
    ]


def test_a_connected_bucket_is_not_where_files_go_by_default(
    monkeypatch: Any,
) -> None:
    from dotmac_files import cleanup

    class Own:
        code = "own"

    monkeypatch.setattr(cleanup, "_PROVIDERS", {"own": Own()})
    import_module("dotmac_files.connected_link")
    cleanup.add_storage(type("Bucket", (), {"code": "bucket"})())

    assert cleanup.application_storage().code == "own"


@pytest.mark.parametrize(
    ("kind", "plan", "said"),
    [
        ("running_service", object(), "delivers"),
        ("add_on", object(), "delivers"),
        ("running_service", None, ""),
        ("installation", object(), ""),
    ],
)
def test_subscriptions_delivers_a_recurring_line_of_a_known_plan(
    monkeypatch: Any, kind: str, plan: object, said: str
) -> None:
    from dotmac_subscriptions import sold

    monkeypatch.setattr(sold, "_plan", lambda *_: plan)

    assert sold.LINE_WORK.delivery(None, uuid4(), kind, "ref") == said  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("tracked", "said"), [(True, "delivers"), (False, ""), (None, "")]
)
def test_inventory_delivers_the_goods_it_keeps(
    monkeypatch: Any, tracked: bool | None, said: str
) -> None:
    from dotmac_inventory import sold
    from dotmac_inventory.contracts import ItemType

    kind = ItemType.STOCK if tracked else ItemType.SERVICE
    item = None if tracked is None else type("Item", (), {"item_type": kind})
    monkeypatch.setattr(sold, "_item", lambda *_: item)

    assert sold.LineWork().delivery(None, uuid4(), "other", "ref") == said  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("listed", "ref", "said"),
    [("router, ont", "ont", "delivers"), ("router", "ont", ""), ("", "", "")],
)
def test_work_orders_delivers_what_needs_a_visit(
    monkeypatch: Any, listed: str, ref: str, said: str
) -> None:
    from dotmac_work_orders import sold

    monkeypatch.setattr(sold, "resolve", lambda *_, **__: listed)

    assert sold.SoldLines().delivery(None, uuid4(), "other", ref) == said  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("template", "ref", "said"),
    [(uuid4(), "fit-out", "delivers"), (None, "fit-out", ""), (uuid4(), "", "")],
)
def test_projects_delivers_what_has_a_template(
    template: object, ref: str, said: str
) -> None:
    from dotmac_projects.sold import SoldLines

    class Db:
        def scalar(self, *_: object) -> object:
            return template

    assert SoldLines().delivery(Db(), uuid4(), "other", ref) == said  # type: ignore[arg-type]


def test_what_a_module_asks_for_is_said_to_be_the_applications() -> None:
    from dotmac_integration.declared import declared_contracts
    from dotmac_party.manifest import module as party
    from dotmac_payments.manifest import module as payments

    said = declared_contracts("somewhere", (party, payments, object()))

    assert said
    assert {c.owner.application for c in said} == {"somewhere"}
    assert {c.owner.module for c in said} == {"party", "payments"}
    intent = next(c for c in said if c.capability_id == "payments.intent.v1")
    assert intent.result_schema is not None


def test_papers_take_the_store_only_where_one_is_said(monkeypatch: Any) -> None:
    from dotmac_document_rendering import wanted
    from dotmac_kernel.contributions import Partner

    taken: list[object] = []
    entries = (Partner("billing", taken.append),)
    monkeypatch.setattr(wanted, "_store", [lambda: None])
    wanted.hand_out(entries)
    assert taken == []

    monkeypatch.setattr(wanted, "_store", [lambda: "files"])
    wanted.hand_out(entries)
    assert taken == ["files"]


def test_the_approval_link_keeps_one_the_application_connected(
    monkeypatch: Any,
) -> None:
    from dotmac_procurement import ports

    own, brought = object(), object()
    monkeypatch.setattr(ports, "_approval", own)
    ports.default_approval(brought)  # type: ignore[arg-type]
    assert ports.approval() is own

    monkeypatch.setattr(ports, "_approval", None)
    ports.default_approval(brought)  # type: ignore[arg-type]
    assert ports.approval() is brought
