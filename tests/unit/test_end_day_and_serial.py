"""D-566: the agreed last day is said. D-568: one rule for a serial number."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.identity import normalize_serial
from dotmac_network_control import desired
from dotmac_subscriptions.services_partner import _agreed_last_day


@pytest.mark.parametrize(
    ("asked", "ended", "said"),
    [
        (date(2027, 1, 31), date(2027, 2, 1), date(2027, 1, 31)),
        (date(2027, 1, 31), date(2027, 2, 4), date(2027, 1, 31)),
        # moved to 28 February, ended by hand before it: nothing was agreed
        (None, date(2027, 2, 10), None),
        (date(2027, 3, 31), date(2027, 2, 10), None),
        (None, date(2027, 2, 10), None),
        (date(2027, 3, 31), None, None),
    ],
)
def test_the_agreed_day_only_for_an_end_after_it(asked, ended, said) -> None:
    row = SimpleNamespace(agreed_last_day=asked, ended_on=ended)
    assert _agreed_last_day(row) == said  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("held", "asked", "found"),
    [
        (["core-1", "CORE-1"], "core-1", "core-1"),
        (["core-1", "CORE-1"], "CORE-1", "CORE-1"),
        (["core-1"], "CORE-1", "core-1"),
        ([], "CORE-1", None),
        (["core-1", "CORE-1"], "Core-1", desired.DeviceError),
    ],
)
def test_the_exact_name_first_and_never_a_guess(held, asked, found) -> None:
    rows = [SimpleNamespace(device_ref=name) for name in held]
    db = SimpleNamespace(scalars=lambda query: SimpleNamespace(all=lambda: rows))
    if found is desired.DeviceError:
        with pytest.raises(desired.DeviceError):
            desired.access_of(db, uuid4(), asked)  # type: ignore[arg-type]
        return
    got = desired.access_of(db, uuid4(), asked)  # type: ignore[arg-type]
    assert (got and got.device_ref) == found


def test_a_serial_typed_small_is_the_same_device() -> None:
    assert normalize_serial(" hwtc1234abcd ") == "HWTC1234ABCD"
