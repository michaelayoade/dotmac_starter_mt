"""Keeping a customer: what the declarations promise."""

from __future__ import annotations

from dotmac_customers import figures, points, retention
from dotmac_customers.manifest import module
from dotmac_kernel.contributions import Partner
from dotmac_kernel.doctype import kind_of


def _kind(model):
    return kind_of(model.__table__)


def test_a_case_goes_from_open_to_kept_or_lost_and_back():
    steps = {a.code: a for a in _kind(retention.RetentionCase).lifecycle.actions}

    assert steps["keep"].from_states == ("open",) and steps["keep"].to == "kept"
    assert steps["lose"].from_states == ("open",) and steps["lose"].to == "lost"
    assert steps["keep"].reason and steps["lose"].reason
    assert steps["reopen"].to == "open"


def test_a_promise_is_only_a_note_and_the_case_holds_no_amount():
    columns = set(retention.RetentionCase.__table__.columns.keys())

    assert {"promised_on", "promise_note", "arrangement_id"} <= columns
    assert not {name for name in columns if "amount" in name or "balance" in name}
    assert "collections" not in module.dependencies


def test_customer_service_works_cases_and_only_leads_edit_the_lists():
    held = {p.code: set(p.default_roles) for p in module.permissions}

    assert {"agent", "supervisor"} <= held[retention.WORK]
    assert "agent" not in held[retention.SETTINGS]
    assert _kind(retention.RetentionReason).change == retention.SETTINGS
    assert _kind(retention.RetentionContact).read == retention.READ


def test_an_arrangement_is_linked_by_its_own_action():
    steps = {a.code for a in _kind(retention.RetentionCase).lifecycle.actions}
    assert "link_arrangement" in steps


def test_who_left_and_why_is_for_whoever_leads():
    held = {p.code: set(p.default_roles) for p in module.permissions}

    assert "agent" not in held[retention.LEAVING_READ]


def test_four_figures_and_no_count_of_customers_lost():
    codes = {m.code for m in figures.MEASURES}

    assert codes == {
        "customers.at_risk_taken_up",
        "customers.at_risk_contacted",
        "customers.at_risk_kept",
        "customers.at_risk_lost",
    }


def test_why_they_left_also_asks_the_right_of_who_keeps_it(monkeypatch):
    class Kept:
        right = "owner.thing.read"

        def reasons(self, db, tenant_id, customer_id):
            return [("service", None, "Moved away")]

    def unnamed(db, tenant_id, customer_id):
        return [("service", None, "Not shown")]

    monkeypatch.setattr(
        points,
        "active_contributions",
        lambda _: (Partner("a", Kept()), Partner("b", unnamed)),
    )

    assert points.why_left(None, None, None, lambda right: False) == []
    assert points.why_left(None, None, None, lambda right: True) == [
        ("service", None, "Moved away")
    ]


def test_a_case_and_its_figures_follow_who_may_see_the_customer():
    through = (("account_id", "customers.account"),)

    assert _kind(retention.RetentionCase).parents == ("account_id",)
    for data in figures.DATASETS:
        if data.code != "customers.contacts_made":
            assert data.reader.seen == through
        else:
            assert data.reader.seen == (("case_id", "customers.retention_case"),)
