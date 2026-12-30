"""A statement said again is known after its content is cleared. Written new,
not run."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from dotmac_integration import retention
from dotmac_integration.spi import canonical_digest

SAID = {"id": "ad-1", "status": "running", "observed_at": "2026-01-01"}
AGAIN = {**SAID, "observed_at": "2026-02-01"}


def _cleared(event_id: str) -> object:
    receipt = SimpleNamespace(
        payload_json=dict(SAID), provider_event_id=event_id, payload_digest="d"
    )
    policy = SimpleNamespace(payload_retention_days=1, legal_policy_owner="owner")
    return retention._tombstone(
        receipt,  # type: ignore[arg-type]
        policy=policy,  # type: ignore[arg-type]
        moment=datetime(2026, 3, 1, tzinfo=UTC),
    )


def test_a_cleared_statement_keeps_its_fingerprint_and_nothing_else() -> None:
    suffix = canonical_digest(SAID)[: retention.STATEMENT_DIGEST]
    left = _cleared(f"ad-1|{suffix}")
    assert retention.said_before(left) == retention.said_digest(AGAIN)
    assert "running" not in repr(left)


def test_an_event_kept_under_its_own_number_keeps_none() -> None:
    assert retention.said_before(_cleared("ad-1")) == ""
    assert retention.said_before(_cleared("page|ad-1")) == ""
