"""The roads beside the lists that give access ask the person's own code, and the
press on Rights of roles that gives asks it too. Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.lists import ActionRefused
from dotmac_staff_workspace.access import own_code, role_rights_list, router


def test_giving_a_right_asks_and_taking_it_never() -> None:
    by_code = {a.code: a for a in role_rights_list.LIST_SPEC.actions}
    assert by_code["give"].confirm_self and not by_code["give"].bulk
    assert not by_code["take"].confirm_self


@pytest.mark.parametrize(
    "press",
    [
        lambda db, who: router.create_user(SimpleNamespace(own_code=""), db, who, who),
        lambda db, who: router.create_role(SimpleNamespace(own_code=""), db, who, who),
        lambda db, who: router.grant_role(SimpleNamespace(own_code=""), db, who, who),
        lambda db, who: router.reactivate_user(uuid4(), None, db, who, who),
    ],
)
def test_the_api_does_nothing_without_the_code(
    monkeypatch: pytest.MonkeyPatch, press
) -> None:
    def refuse(*_: object) -> None:
        raise ActionRefused("no code")

    monkeypatch.setattr(own_code, "confirm_self", refuse)
    # a service that was reached would fail on the missing session instead
    with pytest.raises(ForbiddenError):
        press(None, SimpleNamespace(id=uuid4()))
