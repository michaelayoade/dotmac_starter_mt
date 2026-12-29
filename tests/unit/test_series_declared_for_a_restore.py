"""The series that must be answerable before their first document (D-1902).
Written new, not run."""

from __future__ import annotations

from dotmac_expenses import money, service
from dotmac_numbering import documents_partner


def test_the_three_codes_are_declared() -> None:
    assert service.CLAIM_SERIES.series_code == "expense.claim"
    assert money.ADVANCE_SERIES.series_code == "expense.advance"
    assert documents_partner.PARTNER
    from dotmac_numbering import declared

    declared_by = {source.__module__ for source in declared._sources}
    assert {service.__name__, money.__name__, documents_partner.__name__} <= declared_by
