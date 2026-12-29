"""An old key ends at once, a retired role a module now declares is used again,
and keys and jobs stand in "Who holds which right". Written, not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.machine_auth import KeyRight
from dotmac_kernel.machine_models import MachineCredential
from dotmac_kernel.models import Role
from dotmac_staff_workspace.access import people, service, who_holds

_CODE = "payables.supplier_share.read"


@pytest.fixture()
def _keys(db, tenant_row, monkeypatch):
    monkeypatch.setattr(people, "key_rights", lambda: {_CODE: KeyRight(apart=True)})
    monkeypatch.setattr(people, "other_applications", lambda *_: {"erp": ""})
    monkeypatch.setattr(people, "grantable_codes", lambda *_: [_CODE])
    monkeypatch.setattr(people, "held_codes", lambda *_: {people.CONNECTION_KEYS})
    monkeypatch.setattr(people, "hash_machine_key", lambda raw: raw[-32:])
    monkeypatch.setattr(people, "_audit", lambda *_, **__: None)
    actor = SimpleNamespace(id=uuid4())
    people.make_key(
        db,
        tenant_row,
        actor,
        name="Books",
        codes=[_CODE],
        days=300,
        for_connection=True,
        application="erp",
    )
    (first,) = people.connection_keys_in_use(db, tenant_row.id)
    return actor, first


def _working(db) -> list[str]:
    return sorted(k.label for k in db.query(MachineCredential) if not k.revoked_at)


def test_the_old_key_can_end_in_the_same_save(db, tenant_row, _keys) -> None:
    actor, first = _keys
    people.renew_key(db, tenant_row, actor, first.id, end_now=True)
    db.refresh(first)
    assert first.revoked_at is not None and not first.is_active
    assert _working(db) == ["Books"]


@pytest.mark.parametrize(("too", "left"), [(True, 0), (False, 1)])
def test_the_replaced_key_is_withdrawn_only_when_asked(
    db, tenant_row, _keys, too: bool, left: int
) -> None:
    actor, first = _keys
    people.renew_key(db, tenant_row, actor, first.id)
    new = db.query(MachineCredential).filter_by(label="Books").one()
    people.revoke_key(db, tenant_row, actor, new.id, replaced_too=too)
    db.expire_all()
    assert len(_working(db)) == left


def test_a_retired_declared_role_is_used_again_and_never_retired(
    db, tenant_row, monkeypatch
) -> None:
    monkeypatch.setattr(service, "code_role_slugs", lambda: frozenset({"clerk"}))
    monkeypatch.setattr(service, "_audit", lambda *_, **__: None)
    role = Role(tenant_id=tenant_row.id, slug="clerk", name="Clerk")
    role.retired_at = who_holds.datetime.now(who_holds.UTC)
    db.add(role)
    db.flush()
    actor = SimpleNamespace(id=uuid4())
    service.set_retired(db, tenant_row, actor, role_id=role.id, retired=False)
    assert role.retired_at is None
    with pytest.raises(ConflictError):
        service.set_retired(db, tenant_row, actor, role_id=role.id, retired=True)


def test_keys_and_jobs_stand_in_who_holds(db, tenant_row, _keys, monkeypatch) -> None:
    job = SimpleNamespace(code="nightly", permissions=(_CODE,))
    monkeypatch.setattr(who_holds, "active_jobs", lambda: (("books", job),))
    given = who_holds._given(db, SimpleNamespace(tenant_id=tenant_row.id))
    assert ("Books", _CODE, "API key", "") in given
    assert ("books: nightly", _CODE, "job", "") in given
