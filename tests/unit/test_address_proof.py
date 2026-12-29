"""Who may add an address to their own account: one test per case. Written, not
run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import address_confirmation as confirm
from dotmac_kernel.models import Tenant
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_staff_workspace.access import account
from sqlalchemy.orm import Session

TENANT = SimpleNamespace(id=uuid4())


def _party(email: str | None = "staff@example.test") -> SimpleNamespace:
    return SimpleNamespace(id=uuid4(), email=email)


def _as(
    monkeypatch: pytest.MonkeyPatch, *, password: str = "", app: str = ""
) -> None:
    """An account with this password and this authenticator code, or without."""
    monkeypatch.setattr(
        account,
        "_credential",
        stand_in(account._credential, lambda *_: SimpleNamespace(password_hash=password) if password else None),
    )
    monkeypatch.setattr(account, "verify_password", lambda given, held: given == held)
    monkeypatch.setattr(account.second_factor, "enrolled", lambda *_, **__: bool(app))
    monkeypatch.setattr(
        account.second_factor,
        "check",
        lambda *_, code, **__: SimpleNamespace(ok=code == app),
    )


def _asked(form: dict[str, str], party: SimpleNamespace) -> tuple[str, str]:
    return account._shown_to_be_them(None, TENANT, party, form)  # type: ignore[arg-type]


def test_who_has_a_password_gives_it(monkeypatch: pytest.MonkeyPatch) -> None:
    _as(monkeypatch, password="right")
    assert _asked({"password": "right"}, _party()) == ("", "")
    assert _asked({"password": "wrong"}, _party())[0]
    assert _asked({}, _party())[0]


def test_who_has_an_authenticator_must_give_its_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _as(monkeypatch, app="654321")
    assert _asked({"authenticator_code": "654321"}, _party()) == ("", "")
    assert _asked({"authenticator_code": "000000"}, _party())[0]
    assert _asked({}, _party())[0]  # left empty: nothing else counts


def test_who_has_neither_proves_the_sign_in_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _as(monkeypatch)
    assert _asked({}, _party()) == ("", "staff@example.test")
    assert _asked({}, _party(email=None))[0]


def test_both_addresses_must_answer(
    db: Session, tenant_row: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept: list[str] = []
    codes = iter(["111111", "222222"])
    sent_to: list[str] = []
    monkeypatch.setattr(
        confirm,
        "_BOOK",
        [
            confirm.AddressBook(
                numbers=lambda db, tenant_id: confirm.Numbers(10, 5, 3, 3),
                confirmed=lambda db, tenant_id, party, channel, at: kept.append(at),
            )
        ],
    )
    monkeypatch.setattr(confirm, "public_page_over_limit", lambda *_: False)
    monkeypatch.setattr(confirm, "_new_code", lambda: next(codes))
    monkeypatch.setattr(
        confirm,
        "create_dispatch",
        stand_in(confirm.create_dispatch, lambda *_, address, **__: sent_to.append(address)),
    )
    party = uuid4()
    sent = confirm.send(
        db,
        SimpleNamespace(),  # type: ignore[arg-type]
        tenant_id=tenant_row.id,
        party_id=party,
        channel="email",
        address="new@example.test",
        proving="staff@example.test",
    )
    assert sent_to == ["new@example.test", "staff@example.test"]
    given = {"tenant_id": tenant_row.id, "party_id": party, "sent": sent}
    assert not confirm.take(db, code="111111", **given)
    assert not confirm.take(db, code="111111", proof="111111", **given)
    assert not confirm.take(db, code="222222", proof="222222", **given)
    assert confirm.take(db, code="111111", proof="222222", **given)
    assert kept == ["new@example.test"]
