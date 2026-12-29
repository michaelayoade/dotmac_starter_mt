"""Key renewal, sign-in limits, retired roles and the who-holds page."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.middleware.rate_limit import (
    AccountAttemptLimit,
    MemoryStore,
    account_attempt_succeeded,
    account_attempt_wait,
)
from dotmac_kernel.signin_limits import TRIES, WAIT_MINUTES
from dotmac_staff_workspace.access import who_holds
from dotmac_staff_workspace.access.people import KEY_OVERLAP_HOURS


def _request(bound: AccountAttemptLimit) -> SimpleNamespace:
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(account_attempts=bound)),
        state=SimpleNamespace(tenant=None),
        scope={},
        client=SimpleNamespace(host="192.0.2.7"),
        headers={},
    )


def test_the_starting_values_are_todays_and_can_not_be_switched_off() -> None:
    assert (TRIES.default, WAIT_MINUTES.default) == (10, 15)
    assert (TRIES.max_value, WAIT_MINUTES.min_value) == (10, 15)
    assert (TRIES.min_value, WAIT_MINUTES.max_value) == (3, 1440)
    assert KEY_OVERLAP_HOURS.default == 24


def test_a_companys_numbers_only_make_the_limit_stricter() -> None:
    request = _request(AccountAttemptLimit(MemoryStore(), 3, 900))
    waits = [
        account_attempt_wait(request, "a@x.test", tries=10, seconds=900)
        for _ in range(4)
    ]
    assert waits[:3] == [0, 0, 0] and waits[3] > 0


def test_a_right_password_is_no_try() -> None:
    """Planted: nine good sign-ins at a limit of three, then wrong ones wait."""
    request = _request(AccountAttemptLimit(MemoryStore(), 3, 900))
    for _ in range(9):
        assert account_attempt_wait(request, "a@x.test") == 0
        account_attempt_succeeded(request, "a@x.test")
    waits = [account_attempt_wait(request, "a@x.test") for _ in range(4)]
    assert waits[:3] == [0, 0, 0] and waits[3] > 0


def test_a_store_that_cannot_forget_keeps_counting() -> None:
    held = MemoryStore()

    class _Only:
        hit = held.hit

    request = _request(AccountAttemptLimit(_Only(), 3, 900))  # type: ignore[arg-type]
    for _ in range(3):
        assert account_attempt_wait(request, "a@x.test") == 0
        account_attempt_succeeded(request, "a@x.test")
    assert account_attempt_wait(request, "a@x.test") > 0


def test_a_retired_role_is_given_by_no_road() -> None:
    from dotmac_kernel import models

    grant = models.PartyRoleGrant(
        tenant_id=uuid.uuid4(), party_id=uuid.uuid4(), role_id=uuid.uuid4()
    )
    role = SimpleNamespace(retired_at=object())

    class _Session:
        new = [grant]
        no_autoflush = _nothing = None

        def get(self, model: object, key: object) -> object:
            return role

    session = _Session()
    from contextlib import nullcontext

    session.no_autoflush = nullcontext()
    with pytest.raises(ConflictError):
        models._no_retired_role(session, None, None)  # type: ignore[arg-type]


def test_who_holds_is_for_whoever_gives_roles() -> None:
    assert who_holds.PAGE.read == "access_admin.grants.manage"
    assert who_holds.DATASET.permission == who_holds.PAGE.read
