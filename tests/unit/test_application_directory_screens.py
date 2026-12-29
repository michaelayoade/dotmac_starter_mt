"""The connected applications list: who may, and what adding and disconnecting
do. Nothing here makes a binding launchable."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_application_directory import screens
from dotmac_kernel.lists import ActionRefused, FieldErrors
from dotmac_kernel.models import Tenant
from sqlalchemy.orm import Session

_GIVEN = {
    "application": "shop",
    "instance": "shop-1",
    "local_tenant": "t-1",
    "audience": "shop-api",
    "address": "https://shop.example.test/admin",
}


def test_only_an_administrator_is_given_the_rights() -> None:
    granted = {p.code: p.default_roles for p in screens.module.permissions}
    assert granted == {screens.READ: ("admin",), screens.MANAGE: ("admin",)}


@pytest.mark.parametrize("field", sorted(_GIVEN))
def test_a_blank_field_is_refused_before_anything_is_written(field: str) -> None:
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    with pytest.raises(FieldErrors) as refused:
        screens._add(ctx, {**_GIVEN, field: "  "})
    assert set(refused.value.errors) == {field}


def test_an_address_that_is_not_a_web_address_is_refused() -> None:
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    with pytest.raises(FieldErrors) as refused:
        screens._add(ctx, {**_GIVEN, "address": "javascript:alert(1)"})
    assert set(refused.value.errors) == {"address"}


def test_adding_leaves_it_invited_and_a_second_add_is_refused(
    db: Session, tenant_row: Tenant
) -> None:
    ctx = SimpleNamespace(db=db, tenant_id=tenant_row.id)
    made = screens._add(ctx, _GIVEN)
    row = db.get(screens.ApplicationBinding, made)
    assert row.state == "invited"
    with pytest.raises(ActionRefused):
        screens._add(ctx, _GIVEN)
    screens._disconnect(ctx, made, {})
    assert row.state == "detached"
    assert not screens._connected({"state": row.state})
