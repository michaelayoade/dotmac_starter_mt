"""Customers at risk: facts, never a score."""

from __future__ import annotations

from types import SimpleNamespace

from dotmac_collections.billing_customers_link import Overdue
from dotmac_customers import retention, risk
from dotmac_customers.manifest import module
from dotmac_inbox.risk import LowRating
from dotmac_kernel.doctype import kind_of
from dotmac_services.risk import Paused
from dotmac_subscriptions.risk import EndingSoon
from dotmac_ticketing.risk import ManyTickets


def test_each_fact_names_its_owners_right_and_numbers_that_exist():
    for source in (EndingSoon, Paused, Overdue, ManyTickets, LowRating):
        assert source.right.endswith(".read")
        assert set(source.numbers) <= set(risk.NUMBERS)


def test_a_row_is_seen_only_with_the_right_of_its_fact():
    declared = kind_of(risk.CustomerRisk.__table__)

    assert declared is not None and declared.row_right == "right_code"
    assert "score" not in risk.CustomerRisk.__table__.columns


def test_modules_are_named_by_what_they_give_not_depended_on():
    assert not {"billing", "services", "ticketing", "inbox"} & set(module.dependencies)


def test_the_pages_answer_the_rights_of_the_facts(monkeypatch) -> None:
    facts = [("a", SimpleNamespace(right="ticketing.read"))]
    monkeypatch.setattr(risk, "_sources", lambda: facts)
    (rows,) = [r for r in risk.RESOURCES if r.model is risk.CustomerRisk]
    (case,) = [r for r in retention.RESOURCES if r.model is retention.RetentionCase]

    assert rows.asks_rights() == case.asks_rights() == {"ticketing.read"}
