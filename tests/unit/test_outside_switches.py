"""What people outside can do is held by switches made from the declarations."""

from types import SimpleNamespace
from uuid import uuid4

from dotmac_kernel import outside_switches
from dotmac_kernel.settings_resolver import get_spec
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_kernel.web_surfaces import CUSTOMER


def _purpose(code, *, follows=None, always_open=False):
    return SimpleNamespace(
        code=code,
        title=SimpleNamespace(default=code),
        follows=follows,
        always_open=always_open,
    )


def _kind(said):
    return SimpleNamespace(
        plural="Things",
        shown=(said,),
        audience_right=lambda audience, word="": f"thing.{audience}.{word}",
    )


def _said(actions, switches=(), starts_on=(), follows=(), always=()):
    return SimpleNamespace(
        audience=CUSTOMER,
        actions=actions,
        switches=switches,
        starts_on=starts_on,
        follows=follows,
        always=always,
        changes=(),
        secrets=(),
        attaches=False,
        creates=(),
        does=(),
    )


def test_a_link_starts_off_unless_it_follows_or_is_always_open() -> None:
    assert outside_switches.link_switch(_purpose("one.sign")).default is False
    assert outside_switches.link_switch(_purpose("one.stop", always_open=True)) is None
    held = outside_switches.link_switch(_purpose("one.base"))
    assert outside_switches.link_switch(_purpose("one.pay", follows=held)) is held


def test_only_what_is_said_to_start_on_does() -> None:
    held = (("Pause", ("pause", "resume")),)
    kind = _kind(_said(("pause", "resume", "ask", "new"), held, ("ask",)))
    made = outside_switches.customer_switches([kind])
    assert [(spec.default, sorted(rights)) for spec, rights in made] == [
        (False, ["thing.customer.pause", "thing.customer.resume"]),
        (True, ["thing.customer.ask"]),
        (False, ["thing.customer.new"]),
    ]


def test_a_switch_that_is_off_takes_the_right_away(monkeypatch) -> None:
    from dotmac_kernel import doctype_resource

    kind = _kind(_said(("pause", "ask"), (("Pause one", ("pause",)),), ("ask",)))
    monkeypatch.setattr(doctype_resource, "loaded_kinds", lambda: (kind,))
    monkeypatch.setattr(
        outside_switches,
        "resolve_many",
        lambda db, domain, keys, tenant_id: {  # each at its start value
            key: get_spec(domain, key).default for key in keys
        },
    )
    assert outside_switches.closed_rights(None, uuid4()) == {"thing.customer.pause"}


def test_an_act_with_a_switch_of_its_own_gets_no_second() -> None:
    follows = (("move", "Customers move the day of a planned visit"),)
    said = _said(("move", "withdraw"), follows=follows, always=("withdraw",))
    assert outside_switches.customer_switches([_kind(said)]) == ()
    # said once, it holds also where another declaration says nothing
    again = _kind(_said(("move", "withdraw")))
    assert outside_switches.customer_switches([_kind(said), again]) == ()


def test_no_act_of_the_modules_has_two_switches() -> None:
    """Finds an act held both by its own setting and by one made here."""
    import dotmac_billing.account_pages  # noqa: F401
    import dotmac_money_flows.arrangement_screens  # noqa: F401
    import dotmac_ticketing.screens.definitions  # noqa: F401
    import dotmac_usage_rating.definitions  # noqa: F401
    import dotmac_work_orders.definitions  # noqa: F401
    from dotmac_kernel.doctype_resource import loaded_kinds

    kinds = loaded_kinds()
    followed = {
        kind.audience_right(CUSTOMER, word)
        for kind in kinds
        for said in kind.shown
        if said.audience == CUSTOMER
        for word, _ in said.follows
    }
    made = {
        right
        for _, rights in outside_switches.customer_switches(kinds)
        for right in rights
    }
    assert followed and not followed & made


def test_an_apps_own_sign_in_passes_the_switches(monkeypatch) -> None:
    from dotmac_kernel import person_now
    from dotmac_kernel.signed_in import SignedInPerson

    person = SignedInPerson(
        id=uuid4(),
        tenant_id=uuid4(),
        display_name="Made-up",
        email=None,
        audience=CUSTOMER,
        permissions=frozenset({"thing.customer.pause", "thing.customer.ask"}),
    )
    source = SimpleNamespace(person_now=lambda *_: person)
    monkeypatch.setattr(person_now, "_source", source)
    monkeypatch.setattr(
        outside_switches, "closed_rights", lambda *_: {"thing.customer.pause"}
    )
    found = person_now.person_now(None, person.tenant_id, person.id, CUSTOMER)
    assert found.permissions == {"thing.customer.ask"}


def test_a_switched_off_pay_link_waits_while_a_payment_is_checked(monkeypatch) -> None:
    from dotmac_money_flows import pay_link

    note = SimpleNamespace(default="We're checking this payment.")
    monkeypatch.setattr(
        pay_link, "checking_note", stand_in(pay_link.checking_note, lambda *_: note)
    )
    assert pay_link._invoice_by_bank(None, uuid4(), uuid4()) == note.default
    assert pay_link._order_by_bank(None, uuid4(), uuid4()) == note.default
