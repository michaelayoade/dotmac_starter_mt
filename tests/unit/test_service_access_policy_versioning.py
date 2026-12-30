"""Which of two reports about money wins: the pure rule, and the application's
binding of it that services asks (``service_wiring._report_order``). Nothing is
stored here: why a service is off is kept in ``services.service_causes``."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from dotmac_service_access_policy import (
    AccessInputDecision,
    AccessSignal,
    RecordAccessInputV2,
    StoredAccessStamp,
    decide_access_input,
    decide_unversioned_write,
)

from app.example.service_wiring import _report_order

NOW = datetime(2026, 11, 3, tzinfo=UTC)


def _v2(version: int = 5, **changes: object) -> RecordAccessInputV2:
    base = RecordAccessInputV2(
        "service:1",
        AccessSignal.PREPAID_DEPLETED,
        True,
        "flows:1",
        NOW,
        version,
        "policy-1",
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def _stamp(version: int | None = 5, **changes: object) -> StoredAccessStamp:
    base = StoredAccessStamp(
        version, True, "flows:1", NOW, None if version is None else "policy-1"
    )
    return replace(base, **changes)  # type: ignore[arg-type]


# -- pure rule -------------------------------------------------------------


def test_rule_table() -> None:
    assert decide_access_input(None, _v2(0)) is AccessInputDecision.APPLY
    assert decide_access_input(_stamp(5), _v2(6)) is AccessInputDecision.APPLY
    assert decide_access_input(_stamp(5), _v2(4)) is AccessInputDecision.REFUSE_STALE
    assert decide_access_input(_stamp(5), _v2(5)) is AccessInputDecision.IDEMPOTENT
    assert (
        decide_access_input(_stamp(5), _v2(5, active=False))
        is AccessInputDecision.REFUSE_CONFLICT
    )
    assert (
        decide_access_input(_stamp(5), _v2(5, policy_version="policy-2"))
        is AccessInputDecision.REFUSE_CONFLICT
    )
    assert (
        decide_access_input(_stamp(5), _v2(5, observed_at=NOW + timedelta(seconds=1)))
        is AccessInputDecision.REFUSE_CONFLICT
    )


def test_timestamps_never_order_and_unversioned_is_oldest() -> None:
    later_but_lower = _v2(4, observed_at=NOW + timedelta(days=30))
    assert decide_access_input(_stamp(5), later_but_lower) is (
        AccessInputDecision.REFUSE_STALE
    )
    assert decide_access_input(_stamp(None), _v2(0)) is AccessInputDecision.APPLY


def test_naive_stored_instant_is_read_as_utc() -> None:
    naive = _stamp(5, observed_at=NOW.replace(tzinfo=None))
    assert decide_access_input(naive, _v2(5)) is AccessInputDecision.IDEMPOTENT


@pytest.mark.parametrize("bad", [-1, 2**63, True, 1.5, "3"])
def test_invalid_source_version_is_rejected(bad: object) -> None:
    with pytest.raises((TypeError, ValueError)):
        decide_access_input(None, _v2(bad))  # type: ignore[arg-type]


def test_unversioned_write_only_while_never_versioned() -> None:
    assert decide_unversioned_write(None) is AccessInputDecision.APPLY
    assert decide_unversioned_write(_stamp(None)) is AccessInputDecision.APPLY
    assert decide_unversioned_write(_stamp(0)) is AccessInputDecision.REFUSE_UNVERSIONED


# -- what services is told of a report ------------------------------------


@pytest.mark.parametrize(
    ("seen", "held", "version", "active", "said"),
    [
        (None, False, 0, True, "apply"),  # nothing heard yet
        (0, True, 0, False, "apply"),  # a source that keeps no versions
        (5, True, 6, False, "apply"),
        (5, True, 4, False, "stale"),
        (5, False, 4, True, "stale"),
        # a report without a version never lifts what a numbered one said
        (5, True, 0, False, "stale"),
        (5, True, 5, True, "same"),
        (5, False, 5, False, "same"),
        (5, True, 5, False, "conflict"),
        (5, False, 5, True, "conflict"),
    ],
)
def test_the_bound_order_of_reports(seen, held, version, active, said) -> None:
    assert _report_order(seen, held, version, active) == said
