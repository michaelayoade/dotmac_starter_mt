# ruff: noqa: F811 - pytest fixtures imported from the sibling modules
"""Everything together on PostgreSQL: a publishing app with the kernel's real
change list, the app-feed connector, the task runner, the record mapping and a
handler, with the organisation's tables used as ``app_user``. Two lists, of
which one breaks. All data is made up."""

from __future__ import annotations

import socket
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from dotmac_connector_app_feed import CAPABILITY
from dotmac_durable_timers import worker
from dotmac_durable_timers.models import SCHEMA as TIMERS_SCHEMA
from dotmac_integration import (
    CapabilityRegistry,
    flows,
    local,
    mapping,
    operations,
    tasks,
)
from dotmac_integration.manifest import module
from dotmac_kernel import contributions
from dotmac_kernel.config import settings
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy.orm import Session

from tests.test_app_feed_postgres import (  # noqa: F401
    CONTRACT,
    LISTS,
    Thing,
    _connect,
    _insert,
    _serving,
    _settle,
    _test_app,
    publisher,
)
from tests.test_integration_organisation_pg import (  # noqa: F401
    _audit_wiring,
    app,
    keys,
    organisations,
)
from tests.test_integration_organisation_tasks_pg import (  # noqa: F401
    _context,
    _Sessions,
    _wired,
    migrated_scratch,
)


def _apply(db, record) -> None:
    if (record.payload.get("record") or {}).get("name") == "unusable":
        raise ValueError("made up")
    held = {
        "tenant_id": record.tenant_id,
        "installation_id": record.installation_id,
        "kind": "thing",
    }
    other = str(record.payload["id"])
    if record.payload["deleted"]:
        mapping.record_removed(db, side="other", record_id=other, **held)
    else:
        mapping.link(db, own_id=f"own-{other}", other_id=other, **held)


def _taking_in() -> ModuleManifest:
    declared = tuple(
        contributions.Contribution(
            flows.FLOW_POINT,
            flows.FlowSpec(
                code=name.replace("-", "_"),
                label=LocalizedText(f"copies.flow.{name}", name),
                connector_key="app_feed",
                capability_id=CAPABILITY,
                resource=name,
                source_application="alpha",
                apply=_apply,
                record_kinds=("thing",),
            ),
        )
        for name in LISTS
    )
    return ModuleManifest(
        code="copies",
        version="0.1.0",
        dependencies=("integration",),
        contributions=declared,
    )


@pytest.fixture()
def together(publisher, app, organisations, monkeypatch) -> Iterator:
    broken: set[str] = set()
    refused: set[str] = set()
    mine = organisations[0]
    monkeypatch.setattr(settings, "environment", "development")  # plain HTTP
    served = _test_app(publisher.app, uuid.uuid4(), broken, refused)
    with _serving(served) as where:

        def connect(address, timeout):
            return socket.create_connection(where, timeout)

        connection = _connect(app, mine, connect, lambda: datetime.now(UTC))
        # Declared by a module of the app, found the way a running app finds it.
        monkeypatch.setattr(contributions, "_active", None)
        monkeypatch.setattr(contributions, "_datasets", ())
        contributions.install_contributions(
            contributions.ContributionRegistry([module, _taking_in()])
        )
        monkeypatch.setattr(tasks, "connector_registry", lambda: connection.registry)
        # Both flows on, read again at once; the settings have their own tests.
        on = {
            "enabled": True,
            "interval_seconds": 0,
            "batch_limit": 2,
            "max_retry_wait_seconds": 900,
            "max_lag_minutes": 15,
        }
        for reader in (tasks, local):
            monkeypatch.setattr(reader, "flow_settings", lambda *args, **kwargs: on)
        monkeypatch.setattr(
            tasks, "capability_registry", lambda: CapabilityRegistry((CONTRACT,))
        )
        yield SimpleNamespace(
            app=app,
            tenant=mine,
            jobs=connection.jobs,
            broken=broken,
            refused=refused,
        )


def _turn(found) -> dict[str, str]:
    """One turn of the engine: the tick queues, the runner runs what is queued.

    Returns how each list's read ended, by list name."""
    tasks.tick(_Sessions(found.app, found.tenant), object(), _context(found.tenant))

    class _Runtime:
        @contextmanager
        def tenant_session(self, tenant_id):
            with found.app(tenant_id) as db:
                yield db
                db.commit()

    ended = {}
    for name, job in found.jobs.items():
        token = uuid.uuid4()
        with found.app(found.tenant) as db:
            run_id = db.execute(
                sa.text(
                    f"UPDATE {TIMERS_SCHEMA}.task_runs SET status = 'running',"
                    " run_token = :token, wake_event_id = NULL,"
                    " lease_until = now() + interval '90 seconds'"
                    " WHERE dedupe_key = :key AND status NOT IN"
                    " ('succeeded', 'failed', 'running') RETURNING id"
                ),
                {"token": token, "key": f"intg.poll:{job}"},
            ).scalar()
            db.commit()
        if run_id is None:
            continue
        outcome = worker.execute(
            _Runtime(),
            None,
            tenant_id=found.tenant,
            run_id=run_id,
            token=token,
            attempt=1,
            kind="task",
            task=tasks.POLL,
            args={"checkpoint_id": str(job)},
        )
        assert outcome["outcome"] == "succeeded", outcome
        ended[name] = outcome["outcome"]
    return ended


def _state(found, name: str) -> tuple:
    with found.app(found.tenant) as db:
        return tuple(
            db.execute(
                sa.text(
                    "SELECT paused_as, paused_code, last_failure_code,"
                    " attempt_count FROM mod_intg.tenant_polling_checkpoints"
                    " WHERE id = :c"
                ),
                {"c": found.jobs[name]},
            ).one()
        )


def _links(found) -> set[str]:
    """The other side's ids that are linked now, of this connection."""
    with found.app(found.tenant) as db:
        return set(
            db.scalars(
                sa.text(
                    "SELECT l.other_id FROM mod_intg.tenant_record_links l"
                    " JOIN mod_intg.tenant_capability_bindings b"
                    " ON b.installation_id = l.installation_id"
                    " JOIN mod_intg.tenant_polling_checkpoints c"
                    " ON c.capability_binding_id = b.id"
                    " WHERE c.id = :c AND l.ended_at IS NULL"
                    " AND l.own_id IS NOT NULL"
                ),
                {"c": found.jobs["things"]},
            )
        )


def _due_again(found) -> None:
    with found.app(found.tenant) as db:
        db.execute(
            sa.text(
                "UPDATE mod_intg.tenant_polling_checkpoints"
                " SET next_attempt_at = now() WHERE id = ANY(:ids)"
            ),
            {"ids": list(found.jobs.values())},
        )
        db.commit()


@pytest.mark.parametrize("break_how", ["down", "refused"])
def test_one_list_breaks_and_the_other_arrives(publisher, together, break_how) -> None:
    (together.broken if break_how == "down" else together.refused).add("others")
    with Session(publisher.app) as db:
        first, second, third = (str(_insert(db, n)) for n in ("a", "b", "c"))
        _insert(db, "unusable")
        db.commit()
    _settle()
    for _ in range(3):
        _turn(together)
    assert _links(together) == {first, second, third}
    assert _state(together, "things") == (None, None, None, 0)
    paused = (None, None) if break_how == "down" else ("stop", "access_refused")
    assert _state(together, "others")[:3] == (*paused, "connector_raised")
    with together.app(together.tenant) as db:
        report = operations.health_report(db, tenant_id=together.tenant)
    assert report.lists_failing >= 1
    assert report.records_failing >= 1 and report.needs_attention
    assert (report.lists_paused >= 1) == (break_how == "refused")

    with Session(publisher.app) as db:
        db.get(Thing, uuid.UUID(first)).deleted_at = sa.func.clock_timestamp()
        db.commit()
    _settle()
    together.broken.clear()
    together.refused.clear()
    _due_again(together)
    _turn(together)
    assert _links(together) == {second, third}
    if break_how == "down":
        assert _state(together, "others") == (None, None, None, 0)
    else:  # it stays paused until somebody resumes it
        assert _state(together, "others")[:2] == ("stop", "access_refused")
