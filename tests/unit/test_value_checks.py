"""Comparing names, keying fingerprints and reading payment notices."""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_integration.checks import fingerprint, names_fit
from dotmac_integration.payments import payment_notice


@pytest.mark.parametrize(
    ("expected", "given", "fits"),
    [
        ("Ada Obi", "OBI ADA", True),
        ("Ada Obi", "OBI ADA NKECHI", True),
        ("Adé Obi", "ADE OBI", True),
        ("Ada Obi", "ADA EZE", False),
        ("Ada", "ADA OBI", False),
        ("Ada Obi", "", False),
        ("", "ADA OBI", False),
    ],
)
def test_names_fit(expected, given, fits):
    assert names_fit(expected, given) is fits


def test_a_fingerprint_belongs_to_the_organisation_bank_and_number():
    org = uuid.uuid4()
    one = fingerprint(org, "conformance.check.v1", "000", "0000 000001")
    assert one == fingerprint(org, "conformance.check.v1", "000", "0000000001")
    assert one != fingerprint(org, "conformance.check.v1", "001", "0000000001")
    assert one != fingerprint(org, "conformance.check.v1", "000", "0000000002")
    assert one != fingerprint(uuid.uuid4(), "conformance.check.v1", "000", "0000000001")


def _record(**payload):
    return SimpleNamespace(
        installation_id=uuid.UUID(int=1), provider_event_id="e1", payload=payload
    )


def test_a_payment_notice_reads_the_same_from_any_provider():
    notice = payment_notice(
        _record(
            observation_kind="capture",
            provider_status="Succeeded",
            amount={"amount": "12.50", "currency": "NGN"},
            merchant_reference="ours-1",
        )
    )
    assert notice is not None
    assert (notice.kind, notice.settled, notice.amount) == (
        "payment",
        True,
        Decimal("12.50"),
    )
    assert notice.reference == "ours-1"
    assert notice.key.endswith(":e1")


@pytest.mark.parametrize(
    "payload",
    [
        {"observation_kind": "other"},
        {"observation_kind": "capture", "amount": "12.50"},
        {"observation_kind": "capture", "amount": {"amount": "x", "currency": "NGN"}},
        {"observation_kind": "capture", "amount": {"amount": "-1", "currency": "NGN"}},
    ],
)
def test_an_unreadable_notice_is_none(payload):
    assert payment_notice(_record(**payload)) is None


def test_a_status_that_is_not_success_is_not_settled():
    notice = payment_notice(
        _record(
            observation_kind="capture",
            provider_status="pending",
            amount={"amount": "1.00", "currency": "NGN"},
        )
    )
    assert notice is not None and not notice.settled
