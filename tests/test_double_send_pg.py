"""Two real sessions send the same form at once: both are shown one result.

The second send waits on the first's row lock, finds the record moved on, and is
refused by the command. ``run_action`` then reads the key again and shows the
first send's result instead of "changed". Needs ``TEST_DATABASE_URL``.
"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime

import pytest
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ActionSpec, ListContext, ListSpec, VersionSpec
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import text
from sqlalchemy.orm import Session


def _t(i: str, d: str) -> LocalizedText:
    return LocalizedText(i, d)


class Reader:
    def page(self, ctx, query):
        return []

    def count(self, ctx, query):
        return 0

    def ids(self, ctx, query, *, limit):
        return []

    def rows(self, ctx, query, *, limit):
        return []

    def records(self, ctx, ids):
        found = ctx.db.execute(
            text("SELECT id, state, version FROM act_probe WHERE id = ANY(:i)"),
            {"i": list(ids)},
        ).mappings()
        return {r["id"]: dict(r) for r in found}


def _close(ctx, record_id, values, expected_version):
    # careless on purpose: it ignores the version; run_action compares it under
    # the lock, so the second of two simultaneous sends never gets here
    ctx.db.execute(
        text("UPDATE act_probe SET state='closed', version=version+1 WHERE id=:i"),
        {"i": record_id},
    )


def _read_version(ctx, record_id):
    row = ctx.db.execute(
        text("SELECT version FROM act_probe WHERE id = :i FOR UPDATE"),
        {"i": record_id},
    ).first()
    return None if row is None else str(row.version)


SPEC = ListSpec(
    code="probe.list",
    title=_t("probe.t", "Probe"),
    route="probe",
    read="probe.read",
    columns="probe.list",
    reader=Reader(),
    version=VersionSpec(of=lambda row: str(row["version"]), read=_read_version),
    actions=(ActionSpec("close", _t("probe.c", "Close"), "probe.close", _close),),
)


@pytest.fixture
def probe(admin_session: Session):
    admin_session.execute(
        text("CREATE TABLE act_probe (id text PRIMARY KEY, state text, version int)")
    )
    admin_session.execute(text("INSERT INTO act_probe VALUES ('r1','open',1)"))
    admin_session.commit()
    yield
    admin_session.rollback()
    admin_session.execute(text("DROP TABLE IF EXISTS act_probe"))
    admin_session.commit()


def _ctx(session: Session, tenant) -> ListContext:
    return ListContext(
        db=session,
        tenant_id=tenant.id,
        actor="alice",
        actor_id="alice",
        now=datetime.now(UTC),
        permissions=frozenset({"probe.read", "probe.close"}),
        audience="staff",
    )


def test_two_simultaneous_sends_of_one_form_show_one_result(
    admin_session: Session, tenant_a, probe
) -> None:
    first, second = Session(admin_session.get_bind()), Session(admin_session.get_bind())
    outcome: dict[str, object] = {}

    def send_second() -> None:
        try:
            outcome["second"] = run_action(
                _ctx(second, tenant_a), SPEC, "close", "r1", {}, 1, key="one-form"
            )
            second.commit()
        except Exception as exc:  # the test reports it
            outcome["error"] = exc

    try:
        sent = run_action(
            _ctx(first, tenant_a), SPEC, "close", "r1", {}, 1, key="one-form"
        )
        worker = threading.Thread(target=send_second)
        worker.start()
        time.sleep(1.0)  # the second is now waiting on the first's row lock
        assert worker.is_alive(), "the second send did not wait: the race is not real"
        first.commit()
        worker.join(timeout=20)
        assert not worker.is_alive()
    finally:
        first.close()
        second.close()
    assert "error" not in outcome, outcome.get("error")
    assert sent.replayed is False
    assert outcome["second"].replayed is True  # type: ignore[attr-defined]
    admin_session.rollback()
    state = admin_session.execute(text("SELECT state, version FROM act_probe")).one()
    assert (state.state, state.version) == ("closed", 2)  # closed once
