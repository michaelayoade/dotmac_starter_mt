"""Lead sources, a reseller's own leads, and who accepted terms (not run)."""

from __future__ import annotations

from dotmac_customers.legal import LegalAcceptance
from dotmac_customers.models import CustomerAccount
from dotmac_customers.resource import ACCOUNT
from dotmac_kernel.web_surfaces import RESELLER
from dotmac_reseller_management import service
from dotmac_sales.models import Lead, LeadSource


def test_a_lead_names_a_source_of_the_organisations_own_list() -> None:
    assert LeadSource.__tablename__ == "lead_sources"
    assert {"source", "source_id"} <= set(Lead.__table__.columns.keys())


def test_the_customer_keeps_the_source_they_came_by() -> None:
    assert "came_by" in CustomerAccount.__table__.columns
    assert "came_by" in {column.name for column in ACCOUNT.data.columns}


def test_a_reseller_is_shown_three_things_of_their_own_leads() -> None:
    (said,) = (s for s in Lead.__kind__.shown if s.audience == RESELLER)
    assert said.fields == ("title", "subject_label", "status")
    assert said.actions == () and said.changes == ()
    assert said.through is not None and dict(said.through.while_) == {"sees": ("yes",)}


def test_no_ready_list_gives_more_than_a_reseller_does_today() -> None:
    assert "reseller.leads.see" in service.MAY_DO
    assert service._NOT_TODAY == {"reseller.leads.see"}


def test_an_acceptance_says_who_and_how() -> None:
    columns = LegalAcceptance.__table__.columns
    assert {"version_id", "accepted_at", "accepted_by", "accepted_how"} <= set(
        columns.keys()
    )
