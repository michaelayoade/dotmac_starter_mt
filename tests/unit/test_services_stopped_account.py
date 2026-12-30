"""An account that is stopped for money (D-563, D-562): a service made on it or
moved to it carries the stop under the account's own reference, so paying lifts
it with the others; a billing account changed takes the stop along. Nobody is
asked; the page only says it. Stand-ins for the database. Not run."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from dotmac_services import events, pages, ports, running
from dotmac_services.contracts import CauseKind, CauseSource

TENANT, ACCOUNT, SERVICE = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
NOW = datetime(2027, 3, 20, 10, tzinfo=UTC)
REF = f"hold:billing-account:{ACCOUNT}"


class _Stop:
    def __init__(self, version: int | None) -> None:
        self.version = version
        self.kept: list[bool] = []

    def standing(self, _db, _tenant, _account, *, keep=False):
        self.kept.append(keep)
        return self.version


def _follow(monkeypatch, *, version, seen=None, account=ACCOUNT, composed=True):
    raised: list[dict] = []
    stop = _Stop(version) if composed else None
    monkeypatch.setattr(ports, "account_stop", lambda: stop)
    monkeypatch.setattr(running, "raise_cause", lambda db, **said: raised.append(said))
    db = SimpleNamespace(scalar=lambda query: seen)
    row = SimpleNamespace(id=SERVICE, tenant_id=TENANT)
    running.follow_account_hold(db, row, account, actor_ref="run", now=NOW)
    return raised


def test_a_service_on_a_stopped_account_gets_its_stop(monkeypatch):
    (said,) = _follow(monkeypatch, version=4)
    assert said["service_id"] == SERVICE
    assert said["kind"] == CauseKind.NOT_PAID
    assert said["source"] == CauseSource.COLLECTIONS
    assert (said["source_ref"], said["source_version"]) == (REF, 4)


@pytest.mark.parametrize(
    "given",
    [
        {"version": None},  # not stopped
        {"version": 4, "seen": 4},  # said to it already
        {"version": 4, "seen": 5},  # and lifted since: an old saying
        {"version": 4, "account": None},
        {"version": 4, "composed": False},  # nobody stops accounts here
    ],
)
def test_nothing_is_said_otherwise(monkeypatch, given):
    assert _follow(monkeypatch, **given) == []


def test_paying_lifts_it_with_the_others(monkeypatch):
    """The release names the reference the stop was written under, and reaches
    the account's services and every service that carries that reference (one
    moved away since, D-562)."""
    lifted: dict = {}
    where: list = []
    monkeypatch.setattr(
        ports, "subscriptions", lambda: SimpleNamespace(on_account=lambda *a: ())
    )
    monkeypatch.setattr(
        events, "_running", lambda db, tenant, *said: where.extend(said) or []
    )
    monkeypatch.setattr(
        events, "_access", lambda db, t, rows, **said: lifted.update(said)
    )
    events.collections_hold(
        SimpleNamespace(
            tenant_id=TENANT,
            payload={
                "subject_ref": f"billing-account:{ACCOUNT}",
                "active": False,
                "source_version": 5,
            },
        ),
        object(),
    )
    assert (lifted["source_ref"], lifted["active"]) == (REF, False)
    assert "service_causes" in str(where[0])  # the carried ones are reached too


class _Subscriptions:
    def __init__(self, **facts: object) -> None:
        self.said = SimpleNamespace(
            **{
                "number": "S-1",
                "label": "made up",
                "billing_account_id": ACCOUNT,
                "keeps_on": False,
            }
            | facts
        )

    def facts(self, _db, _tenant, _subscription):
        return self.said

    def find(self, _db, _tenant, _words):
        return (SERVICE,)


@pytest.mark.parametrize(
    ("version", "facts", "may_read", "said"),
    [
        (4, {}, True, "S-1 made up - this account is stopped: the service will be off"),
        (None, {}, True, "S-1 made up"),
        (4, {"keeps_on": True}, True, "S-1 made up"),
        (4, {}, False, str(SERVICE)),  # still taken, no words about it
    ],
)
def test_the_new_service_box_says_a_stop_before_the_press(
    monkeypatch, version, facts, may_read, said
):
    monkeypatch.setattr(ports, "subscriptions", lambda: _Subscriptions(**facts))
    monkeypatch.setattr(ports, "account_stop", lambda: _Stop(version))
    ctx = SimpleNamespace(db=object(), tenant_id=TENANT, can=lambda right: may_read)
    box = pages._Subscriptions()
    assert box.named(ctx, [str(SERVICE)]) == [(str(SERVICE), said)]
    assert bool(box.find(ctx, "")) is may_read


@pytest.mark.parametrize(
    ("ref", "ended", "composed", "lifts"),
    [
        (REF, 7, True, True),
        (REF, None, True, False),  # still stopped, or never said
        (REF, 7, False, False),
        ("carried:collections", 7, True, False),
    ],
)
def test_the_run_lifts_a_stop_that_has_ended(monkeypatch, ref, ended, composed, lifts):
    cause = SimpleNamespace(
        source=CauseSource.COLLECTIONS, source_ref=ref, source_version=4
    )
    kept = SimpleNamespace(ended=lambda *a: ended) if composed else None
    lifted: list = []
    monkeypatch.setattr(ports, "account_stop", lambda: kept)
    monkeypatch.setattr(running, "open_causes", lambda *a: [cause])
    monkeypatch.setattr(running, "lift_cause", lambda db, **said: lifted.append(said))
    row = SimpleNamespace(id=SERVICE, tenant_id=TENANT)
    running.lift_ended_holds(object(), row, actor_ref="run", now=NOW)
    assert [said["source_ref"] for said in lifted] == ([ref] if lifts else [])
    assert cause.source_version == (7 if lifts else 4)


def test_the_save_that_makes_a_service_keeps_the_stop_as_it_is(monkeypatch):
    stop = _Stop(4)
    monkeypatch.setattr(ports, "account_stop", lambda: stop)
    monkeypatch.setattr(running, "raise_cause", lambda db, **said: None)
    row = SimpleNamespace(id=SERVICE, tenant_id=TENANT)
    db = SimpleNamespace(scalar=lambda query: None)
    running.follow_account_hold(db, row, ACCOUNT, actor_ref="run", now=NOW)
    assert stop.kept == [True]


def test_the_search_box_reads_the_stop_and_keeps_nothing(monkeypatch):
    from dotmac_services import pages

    stop = _Stop(4)
    monkeypatch.setattr(ports, "account_stop", lambda: stop)
    ctx = SimpleNamespace(db=None, tenant_id=TENANT, can=lambda right: True)
    facts = SimpleNamespace(
        number="S-1", label="Fibre", billing_account_id=ACCOUNT, keeps_on=False
    )
    said = pages._Subscriptions()._words(ctx, "id", facts)
    assert said.endswith("this account is stopped: the service will be off")
    assert stop.kept == [False]
