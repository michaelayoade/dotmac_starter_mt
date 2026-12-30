"""D-572: the default terms have a page, drawn by the framework."""

from __future__ import annotations

from dotmac_billing import models
from dotmac_billing.account_pages import module as module_with_customers
from dotmac_billing.default_terms_page import DEFAULT_TERMS


def test_the_default_terms_are_listed_and_set_under_their_own_right() -> None:
    assert DEFAULT_TERMS.model is models.BillingTermsDefaultsVersion
    assert DEFAULT_TERMS.kind.declared.spec in module_with_customers.lists
    assert DEFAULT_TERMS.model.__kind__.read == "billing.terms.record_default"
