"""A legal hold in Records stops every cleaning of an organisation's messages.

It is the one hold a person can place: the screens' holds on a single received or
sent message are gone (left over, 28 December).
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from dotmac_integration import retention
from dotmac_kernel import keeping_times
from dotmac_records import manifest as records_manifest
from dotmac_records import service as records

SWEEPS = (
    retention.purge_expired_payloads,
    retention.purge_expired_delivery_payloads,
    retention.purge_expired_replay_evidence,
)


class _Nothing:
    """An empty answer to whatever a sweep reads."""

    def scalars(self) -> _Nothing:
        return self

    def all(self) -> list[Any]:
        return []

    def scalar(self) -> int:
        return 0

    scalar_one = scalar

    def __iter__(self) -> Any:
        return iter(())


class _Db:
    def __init__(self) -> None:
        self.asked: list[str] = []

    def execute(self, statement: Any) -> _Nothing:
        self.asked.append(str(statement))
        return _Nothing()


def test_records_is_who_answers_for_legal_holds() -> None:
    assert records_manifest.module.code == "records"
    assert records.holds_over in keeping_times._HOLDS


@pytest.mark.parametrize("sweep", SWEEPS)
@pytest.mark.parametrize("held", [True, False])
def test_under_a_records_hold_a_sweep_picks_nothing(
    monkeypatch: pytest.MonkeyPatch, sweep: Any, held: bool
) -> None:
    hold = keeping_times.Held("H-1", told=False)
    monkeypatch.setattr(
        keeping_times, "_HOLDS", [lambda *_, **__: hold if held else None]
    )
    policy = retention.RetentionPolicy(
        payload_retention_days=30,
        replay_evidence_retention_days=180,
        legal_policy_owner="owner",
    )
    db = _Db()

    sweep(db, policy=policy, tenant_id=uuid4())

    # the first question is the one that picks the rows
    assert ("false" in db.asked[0]) is held
