"""What choosing a record in a form says about it (D-685)."""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel import choice_says
from dotmac_kernel.choice_says import ChoiceSays, declared_for, sentences
from dotmac_kernel.contributions import ContributionError, ContributionRegistry
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_subscriptions import pages

_WORDS = LocalizedText("shop.stopped", "This account is stopped")
_RIGHT = "shop.account.read"


@dataclass(frozen=True)
class _Ctx:
    db: Any
    permissions: frozenset[str] = frozenset()


def _ctx() -> Any:
    savepoint = SimpleNamespace(rollback=lambda: None)
    return _Ctx(SimpleNamespace(begin_nested=lambda: savepoint))


def _entry(say: Any, on: tuple[str, ...] = ()) -> ChoiceSays:
    return ChoiceSays("shop.stopped", "shop.customer", _RIGHT, say, on)


def test_who_may_see_it_is_told() -> None:
    entries = (_entry(lambda ctx, record_id: _WORDS),)
    assert sentences(_ctx(), lambda right: True, entries, str(uuid4())) == [_WORDS]


def test_without_the_right_nothing_is_said_or_asked() -> None:
    entries = (_entry(lambda ctx, record_id: pytest.fail("asked")),)
    assert sentences(_ctx(), lambda right: False, entries, str(uuid4())) == []


def test_a_module_that_does_not_answer_says_nothing() -> None:
    def broken(ctx: Any, record_id: Any) -> Any:
        raise RuntimeError("gone")

    entries = (_entry(broken), _entry(lambda ctx, record_id: _WORDS))
    assert sentences(_ctx(), lambda right: True, entries, str(uuid4())) == [_WORDS]


def test_nothing_chosen_says_nothing() -> None:
    entries = (_entry(lambda ctx, record_id: pytest.fail("asked")),)
    assert sentences(_ctx(), lambda right: True, entries, "not an id") == []


def test_only_on_the_forms_it_names(monkeypatch: pytest.MonkeyPatch) -> None:
    entry = _entry(lambda ctx, record_id: _WORDS, on=("shop.sale",))
    monkeypatch.setattr(choice_says, "choice_says", lambda: (entry,))
    kinds = frozenset({"shop.customer"})
    assert declared_for("shop.sale", kinds) == (entry,)
    assert declared_for("shop.ticket", kinds) == ()


def test_a_code_said_twice_refuses_the_start() -> None:
    entry = _entry(lambda ctx, record_id: None)
    modules = [
        ModuleManifest(
            code=code, version="0.1.0", effects=("none",), choice_says=(entry,)
        )
        for code in ("one", "two")
    ]
    with pytest.raises(ContributionError, match="said twice"):
        ContributionRegistry(modules)


def _saying(right: str, kind: str, **how: Any) -> list[ModuleManifest]:
    entry = ChoiceSays("one.says", kind, right, lambda ctx, record_id: None)
    return [
        ModuleManifest(
            code="one",
            version="0.1.0",
            effects=("none",),
            choice_says=(entry,),
            permissions=(PermissionSpec("one.thing.read", "See", ("admin",)),),
            **how,
        )
    ]


def test_a_right_nobody_declares_refuses_the_start() -> None:
    with pytest.raises(ContributionError, match=r"the right 'one\.thing\.raed'"):
        ContributionRegistry(_saying("one.thing.raed", "one.thing"))


def test_a_kind_nothing_has_refuses_the_start() -> None:
    with pytest.raises(ContributionError, match=r"the kind 'one\.thnig'"):
        ContributionRegistry(_saying("one.thing.read", "one.thnig"))


def test_what_an_absent_module_would_declare_is_let_be() -> None:
    ContributionRegistry(_saying("two.thing.read", "two.thing", works_with=("two",)))


@pytest.mark.parametrize("stopped", [True, False])
def test_the_new_subscription_says_a_stopped_account(
    monkeypatch: pytest.MonkeyPatch, stopped: bool
) -> None:
    account = uuid4()
    found = SimpleNamespace(stopped=lambda db, tenant_id, one: stopped)
    monkeypatch.setattr(pages, "partner", lambda point: found)
    monkeypatch.setattr(
        pages,
        "accounts_of",
        stand_in(pages.accounts_of, lambda *args: ((account, "NGN"),)),
    )
    monkeypatch.setattr(pages, "open_of", lambda db, tenant_id, held: held)
    ctx: Any = SimpleNamespace(db=None, tenant_id=uuid4())
    words = pages.CUSTOMER_STOPPED.say(ctx, uuid4())
    assert (words is not None) is stopped
