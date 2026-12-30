"""The users and roles-held lists keep the rights the hand pages asked for."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.lists import FieldErrors
from dotmac_staff_workspace.access import roles, service, users_list


def test_each_action_keeps_its_right_and_none_is_bulk_or_exported() -> None:
    wanted = {
        "new_user": "access_admin.users.manage",
        "give_role": "access_admin.grants.manage",
        "deactivate": "access_admin.users.manage",
        "reactivate": "access_admin.users.manage",
        "leaver_revoke": "access_admin.users.revoke",
        "take_role": "access_admin.grants.manage",
    }
    found = {}
    for spec in users_list.LISTS:
        assert spec.read == "access_admin.users.read"
        assert spec.export_permission is None
        for action in spec.actions:
            assert not action.bulk
            found[action.code] = action.permission
    assert found == wanted


def test_a_person_filter_that_is_no_id_names_nobody() -> None:
    assert users_list._uuid("everybody") is None


def test_a_clash_of_roles_stands_on_the_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(roles, "_SOD_PAIRS", {frozenset({"maker", "checker"})})
    person = uuid4()
    db = SimpleNamespace(
        execute=lambda query: [(person, "checker"), (person, "maker")],
        scalars=lambda query: [],
    )
    ctx = SimpleNamespace(tenant_id=uuid4(), db=db)
    row = SimpleNamespace(id=person, display_name="Made-up", email="", is_active=True)
    (shown,) = users_list.UsersReader()._shown(ctx, [row])
    assert shown["clash"] == "checker with maker"


def test_an_address_nobody_can_write_to_is_refused_at_its_box(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In words on the page and the API, before anything is asked or saved."""
    who = SimpleNamespace(id=uuid4())
    monkeypatch.setattr(users_list, "_who", lambda ctx: (who, who))
    typed = {"address": "ada@intranet", "given_name": "Ada", "family_name": "Obi"}
    with pytest.raises(FieldErrors) as refused:
        users_list._new_user(SimpleNamespace(db=None), "", typed, None)
    (said,) = refused.value.errors.values()
    assert list(refused.value.errors) == ["address"]
    assert said.word.default == "That is not an e-mail address"

    with pytest.raises(BadRequestError, match="That is not an e-mail address"):
        service.create_user(
            None, who, who, email="ada@intranet", first_name="Ada", last_name="Obi"
        )
