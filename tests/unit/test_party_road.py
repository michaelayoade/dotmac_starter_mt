"""The change rule, doubles and identity rights. Written, not run."""

import uuid

import pytest
from dotmac_customers import contacts
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_party import directory, identity, openers
from dotmac_party.contracts import PartyChangeRefused

CUSTOMER = openers.Opener(
    "customer",
    "mod_customers",
    "customer_accounts",
    "party_id",
    "status",
    ("CLOSED",),
    "customers.read",
    "customers.manage",
    "customers.identity",
)
CONTACT = openers.Opener(
    "customer_contact",
    "mod_customers",
    "customer_contacts",
    "party_id",
    "active",
    ("false",),
    "customers.read",
    "customers.manage",
)


def _opening(monkeypatch: pytest.MonkeyPatch, *found: openers.Opener) -> None:
    monkeypatch.setattr(openers, "opening", lambda *_: list(found))


def test_a_contact_never_opens_identity_details(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _opening(monkeypatch, CONTACT)
    with pytest.raises(PartyChangeRefused):
        openers.identity_rights(None, uuid.uuid4(), uuid.uuid4(), lambda _: True)


def test_identity_needs_its_own_right(monkeypatch: pytest.MonkeyPatch) -> None:
    _opening(monkeypatch, CUSTOMER)
    with pytest.raises(PartyChangeRefused) as refused:
        openers.identity_rights(
            None,
            uuid.uuid4(),
            uuid.uuid4(),
            lambda code: code != "customers.identity",
        )
    assert refused.value.missing == ("customers.identity",)


def test_every_running_record_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    employee = openers.Opener(
        "employee", "m", "employees", "party_id", "status", ("LEFT",), "r", "e.change"
    )
    _opening(monkeypatch, CUSTOMER, employee)
    monkeypatch.setattr(openers, "unloaded", lambda *_: ())
    assert openers.missing_rights(
        None, uuid.uuid4(), uuid.uuid4(), lambda code: code == "customers.manage"
    ) == ["e.change"]


def test_a_merge_needs_its_right() -> None:
    with pytest.raises(PartyChangeRefused):
        directory.merge(
            None,
            scope=type("S", (), {"tenant_id": uuid.uuid4()})(),
            can=lambda _: False,
            actor=uuid.uuid4(),
            keep_id=uuid.uuid4(),
            drop_id=uuid.uuid4(),
            reason="double",
        )


def test_no_answer_is_never_no_match() -> None:
    assert identity.CHECK_WORDS["not_checked"] == "Could not be checked"
    assert identity.CHECK_WORDS["differs"] == "Does not match"


def test_a_nameless_contact_has_a_shown_name() -> None:
    assert directory.NewPerson().shown == directory.UNNAMED


def test_a_merge_calls_every_filled_hook_with_the_kept_and_the_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    told: list[tuple[object, ...]] = []
    hook = openers.Merged("x", lambda db, *ids: told.append(ids))
    monkeypatch.setattr(openers, "active_contributions", lambda point: (hook,))
    ids = (uuid.uuid4(), uuid.uuid4(), uuid.uuid4())
    openers.notify_merged(None, *ids)  # type: ignore[arg-type]
    assert told == [ids]


def test_customers_fill_the_merge_hook_with_the_portal_move(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called: dict[str, object] = {}
    monkeypatch.setattr(
        contacts.portal_auth,
        "merge_access",
        stand_in(
            contacts.portal_auth.merge_access,
            lambda db, **kwargs: called.update(kwargs),
        ),
    )
    ended: list[object] = []
    monkeypatch.setattr(contacts, "_move_references", lambda *_: None)
    monkeypatch.setattr(
        contacts, "end_roles", lambda _db, _t, who, _why, **_: ended.append(who)
    )
    tenant, keep, drop = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    contacts.merge_portal(None, tenant, keep, drop)  # type: ignore[arg-type]
    assert called == {"tenant_id": tenant, "keep_id": keep, "drop_id": drop}
    assert ended == [keep, drop]
