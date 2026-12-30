"""A key for a connection between apps outlives its maker, only reads, and needs
its own right to make."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import sessions
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from dotmac_kernel.machine_auth import KeyRight
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_staff_workspace.access import people


def _make(monkeypatch, *, held: set[str], codes: list[str]) -> str:
    monkeypatch.setattr(people, "resolve", lambda *_, **__: 365)
    monkeypatch.setattr(
        people, "grantable_codes", stand_in(people.grantable_codes, lambda *_: codes)
    )
    monkeypatch.setattr(
        people, "held_codes", stand_in(people.held_codes, lambda *_: held)
    )
    return people.make_key(
        None,
        SimpleNamespace(id=uuid4()),
        SimpleNamespace(id=uuid4()),
        name="Books",
        codes=codes,
        days=30,
        for_connection=True,
    )


def test_making_one_needs_its_own_right(monkeypatch) -> None:
    with pytest.raises(ConflictError):
        _make(monkeypatch, held=set(), codes=["payables.supplier_share.read"])


def test_it_only_reads(monkeypatch) -> None:
    with pytest.raises(BadRequestError):
        _make(monkeypatch, held={people.CONNECTION_KEYS}, codes=["x.thing.write"])


def test_leaving_does_not_revoke_it(monkeypatch) -> None:
    written = []
    db = SimpleNamespace(execute=written.append)
    monkeypatch.setattr(
        people, "second_factor", SimpleNamespace(end_devices=lambda *_, **__: None)
    )
    people.end_access(db, tenant_id=uuid4(), party_id=uuid4())
    revoke = str(written[-1])
    assert "source_application IS DISTINCT FROM" in revoke


@pytest.mark.parametrize(
    ("person", "gone"),
    [
        (None, True),  # switched off or on hold
        (SimpleNamespace(permissions=frozenset()), True),
        (SimpleNamespace(permissions=frozenset({people.CONNECTION_KEYS})), False),
    ],
)
def test_a_maker_who_left_is_seen(monkeypatch, person, gone) -> None:
    monkeypatch.setattr(people, "person_now", lambda *_: person)
    assert people.maker_left(None, uuid4(), uuid4()) is gone


def test_the_old_connection_key_works_on_for_the_set_days(
    db, tenant_row, monkeypatch
) -> None:
    codes = ["payables.supplier_share.read"]
    # the supplier list tells callers apart: its key names a connected application
    monkeypatch.setattr(people, "key_rights", lambda: {codes[0]: KeyRight(apart=True)})
    monkeypatch.setattr(
        people,
        "other_applications",
        stand_in(people.other_applications, lambda *_: {"erp": ""}),
    )
    monkeypatch.setattr(
        people, "grantable_codes", stand_in(people.grantable_codes, lambda *_: codes)
    )
    monkeypatch.setattr(
        people,
        "held_codes",
        stand_in(people.held_codes, lambda *_: {people.CONNECTION_KEYS}),
    )
    monkeypatch.setattr(people, "hash_machine_key", lambda raw: raw[-32:])
    monkeypatch.setattr(
        people, "_audit", stand_in(people._audit, lambda *_, **__: None)
    )
    actor = SimpleNamespace(id=uuid4())
    people.make_key(
        db,
        tenant_row,
        actor,
        name="Books",
        codes=codes,
        days=300,
        for_connection=True,
        application="erp",
    )
    (old,) = people.connection_keys_in_use(db, tenant_row.id)
    people.renew_key(db, tenant_row, actor, old.id)
    left = sessions.aware(old.expires_at) - datetime.now(UTC)
    assert timedelta(days=6) < left <= timedelta(days=7)
    # the replaced key is not one to renew again
    assert [key.label for key in people.connection_keys_in_use(db, tenant_row.id)] == [
        "Books"
    ]
