"""A deposit typed by hand is asked about money already in."""

from __future__ import annotations

from dotmac_billing import AcceptSettlementV1
from dotmac_sales.billed import DECLARED_WITH_MONEY, PAID_TWICE_POINT, PAYMENT


def test_the_question_has_a_place_and_an_answer_point() -> None:
    asked = {f.name for f in PAYMENT.kind.create.ask}
    assert "why_another" in asked
    points = {p.code for p in DECLARED_WITH_MONEY["extension_points"]}
    assert PAID_TWICE_POINT in points


def test_the_reason_goes_along_to_billing() -> None:
    assert "another_payment" in AcceptSettlementV1.__dataclass_fields__


def test_billing_is_who_answers() -> None:
    from dotmac_billing.manifest import module as billing

    assert PAID_TWICE_POINT in {c.point for c in billing.contributions}
