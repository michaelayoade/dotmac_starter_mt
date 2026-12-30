"""A stop of a whole account leaves on the service another system charges; the
account's other services are held as before.

Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

from dotmac_services import events, ports, running
from dotmac_services.contracts import CauseSource

TENANT, ACCOUNT = uuid.uuid4(), uuid.uuid4()
THEIRS, OURS = uuid.uuid4(), uuid.uuid4()


def _facts(_db, _tenant, subscription):
    return SimpleNamespace(charged_elsewhere=subscription == THEIRS)


def test_the_stop_reaches_only_what_is_charged_here(monkeypatch) -> None:
    rows = [SimpleNamespace(subscription_id=one) for one in (THEIRS, OURS)]
    held: list = []
    source = SimpleNamespace(on_account=lambda *a: (THEIRS, OURS), facts=_facts)
    monkeypatch.setattr(ports, "subscriptions", lambda: source)
    monkeypatch.setattr(events, "_running", lambda *a: rows)
    monkeypatch.setattr(events, "_access", lambda db, t, found, **k: held.extend(found))

    events.collections_hold(
        SimpleNamespace(
            tenant_id=TENANT,
            payload={
                "subject_ref": f"billing-account:{ACCOUNT}",
                "active": True,
                "source_version": 3,
            },
        ),
        object(),
    )

    assert [row.subscription_id for row in held] == [OURS]


def test_a_stop_it_already_had_is_lifted(monkeypatch) -> None:
    cause = SimpleNamespace(
        source=CauseSource.COLLECTIONS,
        source_ref=f"hold:billing-account:{ACCOUNT}",
        source_version=3,
    )
    lifted: list = []
    monkeypatch.setattr(ports, "subscriptions", lambda: SimpleNamespace(facts=_facts))
    monkeypatch.setattr(
        ports, "account_stop", lambda: SimpleNamespace(ended=lambda *a: None)
    )
    monkeypatch.setattr(running, "open_causes", lambda *a: [cause])
    monkeypatch.setattr(running, "lift_cause", lambda db, **k: lifted.append(k))
    row = SimpleNamespace(id=uuid.uuid4(), tenant_id=TENANT, subscription_id=THEIRS)

    running.lift_ended_holds(
        object(), row, actor_ref="run", now=datetime(2027, 3, 1, tzinfo=UTC)
    )

    assert len(lifted) == 1 and cause.source_version == 0
