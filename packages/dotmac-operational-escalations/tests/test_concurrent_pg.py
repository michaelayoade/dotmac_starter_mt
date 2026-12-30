"""Two writers raising for the same subject at once: neither save breaks."""

from __future__ import annotations

import threading
from datetime import UTC, datetime

from dotmac_operational_escalations import (
    DraftPolicyVersion,
    EscalationEvent,
    SavePolicy,
    activate_version,
    draft_version,
    raise_for_event,
    save_policy,
)
from oe_support import tenant_session

T0 = datetime(2030, 1, 10, 9, 0, tzinfo=UTC)


def test_two_writers_one_row_and_no_error(engines, tenant):
    _, app = engines
    tenant_id, scope = tenant
    setup = tenant_session(app, tenant_id)
    pid = save_policy(setup, scope=scope, command=SavePolicy("race", "race", "ticket", "t.late"), expected_version=None)
    v = draft_version(setup, scope=scope, command=DraftPolicyVersion(policy_id=pid, level=1, channels=("EMAIL",), cooldown_seconds=60))
    activate_version(setup, scope=scope, version_id=v.id, at=T0)
    setup.commit()
    setup.close()
    barrier = threading.Barrier(2)
    results: list[object] = []

    def worker(key: str) -> None:
        s = tenant_session(app, tenant_id)
        try:
            barrier.wait()
            out = raise_for_event(s, scope=scope, event=EscalationEvent("ticket", "t-race", "t.late", key, T0))
            s.commit()
            results.append(out)
        except Exception as exc:  # noqa: BLE001
            results.append(exc)
        finally:
            s.close()

    threads = [threading.Thread(target=worker, args=(k,)) for k in ("a", "b")]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert len(results) == 2 and not any(isinstance(r, Exception) for r in results), results
    assert sum(len(r.raised) for r in results) == 1
