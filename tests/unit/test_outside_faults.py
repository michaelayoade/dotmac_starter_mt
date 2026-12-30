"""Reasons in words, and nothing of what was sent."""

from dotmac_integration.models import TenantOutsideFault
from dotmac_integration.outside import reason_of


def test_reasons_are_words() -> None:
    assert reason_of("signature_rejected") == "A call whose signature did not match"
    assert reason_of("provider_timeout") == "Provider timeout"


def test_no_column_holds_content() -> None:
    names = set(TenantOutsideFault.__table__.columns.keys())
    assert not names & {"body", "payload", "headers", "content", "password"}
