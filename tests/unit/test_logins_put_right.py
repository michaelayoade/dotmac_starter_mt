"""D-549 to D-551: what was missed while network access was off."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_network_access import services_partner
from dotmac_services import jobs, running
from dotmac_services.contracts import ServiceStatus


class _Saves:
    @contextmanager
    def transaction(self):
        yield None


def test_one_failing_login_holds_up_no_other() -> None:
    done: list[str] = []

    def retire(db, tenant_id, refs) -> None:
        if "b" in refs:
            raise ValueError("b")
        done.extend(refs)

    assert jobs._tell_each(_Saves(), uuid4(), (retire,), (("a", "b"),))
    assert not jobs._tell_each(_Saves(), uuid4(), (retire,), (("c",),))
    assert done == ["c"]


@pytest.mark.parametrize(("found", "changed"), [(None, []), (uuid4(), ["s"])])
def test_only_a_password_older_than_the_change_is_taken_away(
    monkeypatch: pytest.MonkeyPatch, found: object, changed: list[str]
) -> None:
    taken: list[str] = []
    monkeypatch.setattr(
        services_partner,
        "hand_over",
        lambda db, *, tenant_id, service_ref: taken.append(service_ref),
    )
    db = SimpleNamespace(scalar=lambda query: found)
    since = datetime(2027, 1, 1, tzinfo=UTC)
    services_partner.handed_over(db, uuid4(), "s", since)  # type: ignore[arg-type]
    assert taken == changed


def test_no_login_is_made_for_an_ended_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(running.ports, "logins", lambda: object())
    row = SimpleNamespace(subscription_id=uuid4(), status=ServiceStatus.TERMINATED)
    running.make_missing_login(None, row)  # type: ignore[arg-type]


@pytest.mark.parametrize(("mark", "made"), [(None, 0), (uuid4(), 1)])
def test_the_run_makes_only_a_login_that_was_missed_while_off(
    monkeypatch: pytest.MonkeyPatch, mark: object, made: int
) -> None:
    done: list[object] = []
    monkeypatch.setattr(running.ports, "logins", lambda: object())
    monkeypatch.setattr(running, "make_login", lambda db, row: done.append(row))
    row = SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        subscription_id=uuid4(),
        status=ServiceStatus.ACTIVE,
    )
    db = SimpleNamespace(scalar=lambda query: mark)
    running.make_missing_login(db, row)  # type: ignore[arg-type]
    assert len(done) == made


def test_only_older_passwords_are_named_and_undated_ones_left() -> None:
    since = datetime(2027, 1, 10, tzinfo=UTC)
    before, after = since.replace(day=1), since.replace(day=20)
    rows = [
        ("own-older", before, None),
        ("form-newer", None, after),
        ("form-older", None, before),
        ("newer", after, before),
        ("undated", None, None),
    ]
    db = SimpleNamespace(execute=lambda query: SimpleNamespace(all=lambda: rows))
    older, undated = services_partner.older_than(
        db,  # type: ignore[arg-type]
        uuid4(),
        {ref: since for ref, _, _ in rows},
    )
    assert older == ["own-older", "form-older"]
    assert undated == ["undated"]
