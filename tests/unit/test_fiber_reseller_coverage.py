"""A reseller gets one word about a point, and unknown is never yes."""

from uuid import uuid4

from dotmac_fiber_plant import reach
from dotmac_kernel.cache import TenantScope


def test_the_answer_is_the_word_alone(monkeypatch) -> None:
    asked = []

    def coverage_at(db, tenant_id, point):
        asked.append(point)
        return "unknown", "No cabinet is recorded"

    monkeypatch.setattr(reach, "coverage_at", coverage_at)
    scope = TenantScope(uuid4())
    said = reach.ResellerAnswer().answer(None, scope, "1.5", "2.5")
    assert said == "unknown"
    assert asked == [(1.5, 2.5)]
