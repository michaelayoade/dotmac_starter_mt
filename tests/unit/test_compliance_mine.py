"""Duty periods offer "Mine", by the one rule of who holds a duty."""

from __future__ import annotations

from dotmac_compliance_reporting.manifest import module


def test_duty_periods_can_be_narrowed_to_the_asking_person_s() -> None:
    found = [s for s in module.lists if any(f.key == "mine" for f in s.filters)]
    assert len(found) == 1 and "period" in found[0].code
