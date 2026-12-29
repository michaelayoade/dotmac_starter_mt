"""Signed agreements' screens. New tests, unrun."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any, cast

import pytest
from dotmac_commercial_agreements import signature, web
from dotmac_commercial_agreements.manifest import module as core
from dotmac_commercial_agreements.screens import module
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import NotFoundError

SCOPE = TenantScope(uuid.uuid4())


def test_nobody_holds_a_right_by_default() -> None:
    for permission in module.permissions:
        assert permission.default_roles == (permission.code,), permission.code


def test_an_app_with_a_control_plane_only_has_no_screens() -> None:
    assert core.web_surfaces == ()
    assert core.datasets == ()


def test_without_the_apps_answers_there_is_no_signing_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(web, "_installed", None)
    with pytest.raises(NotFoundError):
        web._ports()


def test_another_customers_order_reads_as_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mine = web.SignableOrder("order:1", "customer:1", "Order 1")
    ports = web._Installed(
        orders=lambda db, scope, person: [mine],
        terms=lambda db, scope: None,
        keep_copy=lambda db, scope, signed, person: None,
        read_copy=lambda db, scope, agreement: None,
        accounts=None,
    )
    monkeypatch.setattr(web, "_installed", ports)
    person = cast(Any, SimpleNamespace(id=uuid.uuid4()))
    assert web._order(cast(Any, None), SCOPE, person, "order:1") == (mine, None)
    with pytest.raises(NotFoundError):
        web._order(cast(Any, None), SCOPE, person, "order:2")


def test_a_withdrawal_is_a_status() -> None:
    assert "status" in signature.SignedAgreement.__table__.c
