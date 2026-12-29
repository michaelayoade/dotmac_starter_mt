"""A press that gives access asks the person's own code; one that takes it away
never does. A new key and an enrolment code are shown once. Written new, not run.
"""

from __future__ import annotations

import pytest
from dotmac_staff_workspace.access import access_lists, users_list

_KEYS = access_lists.KEYS_LIST
_PORTAL = access_lists.PORTAL_LIST
_STEP = access_lists.STEP_LIST
_USERS = users_list.USERS_LIST

# list, press, asks the code, shows a value once
_PRESSES = (
    (_KEYS, "make_key", True, True),
    (_KEYS, "renew_key", True, True),
    (_KEYS, "revoke_key", False, False),
    (_PORTAL, "invite", True, True),
    (_PORTAL, "portal_code", True, True),
    (_PORTAL, "portal_reset", True, False),
    (_PORTAL, "take_back_question", False, False),
    (_PORTAL, "withdraw", False, False),
    (_STEP, "set_second_step", True, False),
    (_USERS, "new_user", True, False),
    (_USERS, "give_role", True, False),
    (_USERS, "reactivate", True, False),
    (_USERS, "send_invitation", True, False),
    (_USERS, "send_password_link", True, False),
    (_USERS, "enrolment_code", True, True),
    (_USERS, "reset_second_step", True, True),
    (_USERS, "deactivate", False, False),
    (_USERS, "leaver_revoke", False, False),
    (users_list.HELD_LIST, "take_role", False, False),
)


@pytest.mark.parametrize(("spec", "code", "asks", "once"), _PRESSES)
def test_giving_asks_the_own_code_and_taking_never(
    spec: object, code: str, asks: bool, once: bool
) -> None:
    action = next(a for a in spec.actions if a.code == code)  # type: ignore[attr-defined]
    assert action.confirm_self is asks
    assert action.shows_once is once
    assert not action.bulk


def test_no_press_of_these_lists_is_left_out() -> None:
    declared = {
        (spec.code, action.code)
        for spec in (*access_lists.LISTS, *users_list.LISTS)
        for action in spec.actions
    }
    assert declared == {(spec.code, code) for spec, code, _, _ in _PRESSES}
