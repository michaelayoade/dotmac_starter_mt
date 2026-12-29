"""D-798: an amount taken off the base and the components a rate takes off are
two things. Made-up figures. Not run."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import pay

_EARLIER = (
    ("BASIC", "earning", Decimal(100_000)),
    ("PENSION", "deduction", Decimal(8_000)),
)


def _rate(method: str, **more: Any) -> Any:
    given: dict[str, Any] = {
        "code": "MADE",
        "base_codes": "BASIC",
        "less_codes": "PENSION",
        "method": method,
        "takes_reliefs": False,
        "percent": None,
        "periods_a_year": 12,
    }
    return SimpleNamespace(**{**given, **more})


@pytest.mark.parametrize(("less", "due"), [(0, 9_200), (12_000, 8_000)])
def test_a_percent(less: int, due: int) -> None:
    rate = _rate("percent", percent=Decimal(10))
    got = pay.apply_rate(None, rate, _EARLIER, less=Decimal(less))  # type: ignore[arg-type]
    assert got == Decimal(due)


@pytest.mark.parametrize(("less", "due"), [(0, 8_400), (12_000, 6_000)])
def test_bands(monkeypatch: pytest.MonkeyPatch, less: int, due: int) -> None:
    bands = [
        SimpleNamespace(up_to=Decimal(600_000), percent=Decimal(0)),
        SimpleNamespace(up_to=None, percent=Decimal(20)),
    ]
    monkeypatch.setattr(pay, "_bands", stand_in(pay._bands, lambda *a: bands))
    monkeypatch.setattr(pay, "_reliefs", stand_in(pay._reliefs, lambda *a: []))
    got = pay.apply_rate(None, _rate("bands"), _EARLIER, less=Decimal(less))  # type: ignore[arg-type]
    assert got == Decimal(due)
