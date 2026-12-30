"""The three words a portal act needs: an action on a record without steps, a
file among its questions, and an answer that leads outside."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
from dotmac_kernel import doctype, doctype_resource, record_actions
from dotmac_kernel.commands import DONE, Answer, Key
from dotmac_kernel.doctype import (
    KindError,
    a_file,
    kind,
    none,
    outsider_action,
    shown_to,
)
from dotmac_kernel.doctype_resource import _chosen
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import FieldErrors
from dotmac_kernel.suggestions import some_of


def _account(**over):
    said = {
        "read": "money.account.read",
        "change": "money.account.change",
        "lifecycle": none("No steps."),
        "sees": doctype.EVERYONE_WITH_THE_RIGHT,
        "shown": (
            shown_to("customer", fields=("name",), account="id", actions=("add",)),
        ),
        "acts": (outsider_action("add", "Add money", ask={"proof": a_file("Proof")}),),
    }
    return kind("account", "Account", **{**said, **over})


def test_an_outsiders_action_stands_on_a_kind_without_steps() -> None:
    declared = _account()
    assert [a.code for a in declared.record_actions] == ["add"]
    assert declared.acts[0].right == "" and not declared.lifecycle.actions


def test_an_outsiders_action_goes_the_whole_road(monkeypatch) -> None:
    """Wired by ``carried_by`` and pressed by a customer; the database is stood
    in for."""
    declared = _account()
    model = type(
        "Account",
        (),
        {"__table__": None, "id": sa.column("id"), "tenant_id": sa.column("tenant")},
    )
    owner = SimpleNamespace(code="money")
    person = SimpleNamespace(id=uuid4(), audience="customer")
    pressed: list[object] = []
    for name, stand_in in (
        ("kind_of", lambda table: declared),
        ("owner_of", lambda kind: owner),
        ("choices_of", lambda table: {}),
        ("signed_in_person", lambda db: person),
        ("_theirs", lambda *a: None),
        ("_signed_in", lambda ctx, key: "user"),
        ("_permitted", lambda ctx, command, actor: True),
        ("_tell_after", lambda *a: None),
        ("_WIRED", {}),
        ("_OWN", {}),
    ):
        monkeypatch.setattr(record_actions, name, stand_in)
    monkeypatch.setattr(doctype_resource, "lock_named", lambda *a: None)

    def add(ctx, record_id, **said) -> Answer:
        pressed.append((record_id, said["values"]))
        return Answer(DONE, record_id, None, None, None)

    record_actions.carried_by(model, "add", add, audiences=("customer",))
    theirs = uuid4()
    road = SimpleNamespace(removable=lambda ctx, kind, record_id: frozenset({theirs}))
    monkeypatch.setattr(record_actions, "record_files_road", lambda: road)
    ctx = SimpleNamespace(
        audience="customer",
        actor_id=str(person.id),
        tenant_id=uuid4(),
        db=SimpleNamespace(execute=lambda *a: None),
    )
    one = uuid4()
    for other in (str(uuid4()), "not a file"):
        with pytest.raises(FieldErrors):
            record_actions.carry_out(
                ctx, model, "add", one, key=Key("form", "j"), values={"proof": other}
            )
    assert pressed == []
    record_actions.carry_out(
        ctx, model, "add", one, key=Key("form", "k"), values={"proof": str(theirs)}
    )
    assert pressed == [(one, {"proof": str(theirs)})]
    assert record_actions.names_of("money", model) == ("money.account.add",)


def test_a_question_ticks_several_records_an_outsider_may_be_asked() -> None:
    asked = some_of("Invoices", "invoice", where=lambda _c, _r: (), shows=("number",))
    assert (asked.many, asked.least, asked.most, asked.seen_only) == (True, 1, 50, True)
    with pytest.raises(ValueError):
        some_of("Invoices", "invoice", where=lambda _c, _r: (), shows=())


def test_a_record_ticked_twice_counts_once() -> None:
    assert _chosen("invoices", '["a", "b", "a"]') == ["a", "b"]


def test_an_action_nobody_is_shown_is_refused() -> None:
    with pytest.raises(KindError):
        _account(shown=(shown_to("customer", fields=("name",), account="id"),))


def test_an_address_no_connection_gave_is_refused(monkeypatch) -> None:
    given = "https://pay.example.com/abc"
    monkeypatch.setattr(
        record_actions,
        "_ADDRESSES",
        [lambda db, tenant_id, url: "Provider" if url == given else None],
    )
    shown = record_actions.outside_page(None, uuid4(), given)
    assert (shown.name, shown.url) == ("Provider", given)
    for url in ("https://pay.example.com/other", "http://pay.example.com/abc"):
        with pytest.raises(ConflictError):
            record_actions.outside_page(None, uuid4(), url)


def test_the_named_delivery_is_the_one_asked_about(monkeypatch) -> None:
    asked: list[tuple] = []
    monkeypatch.setattr(
        record_actions, "_ADDRESSES", [lambda *said: asked.append(said) or "Provider"]
    )
    tenant, delivery = uuid4(), uuid4()
    url = "https://pay.example.com/abc"
    record_actions.outside_page(None, tenant, url, delivery)
    assert asked == [(None, tenant, url, delivery)]
