"""Asking money for a period paid ahead: the module loads without the
integrator, and asks only where the customers' own payments are composed."""

from __future__ import annotations

import subprocess
import sys
from uuid import uuid4

import pytest
from dotmac_kernel.access_links import LinkDone, LinkRefused
from dotmac_kernel.money import Money, currency
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_money_flows import ask_for_next_period, period_port


def _ask() -> LinkDone:
    return ask_for_next_period(
        None,
        uuid4(),
        uuid4(),
        uuid4(),
        Money.of("10.00", currency("NGN")),
        "a@example.test",
    )


def test_money_flows_loads_where_the_integrator_is_not_installed():
    # its own interpreter: this one may have loaded the integrator already
    code = (
        "import sys\n"
        "sys.modules['dotmac_integration'] = None\n"
        "import dotmac_money_flows\n"
        "import dotmac_money_flows.manifest\n"
    )
    done = subprocess.run(  # noqa: S603 - this interpreter, the code above
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr


def test_without_customers_payments_the_press_is_refused(monkeypatch):
    monkeypatch.setattr(period_port, "_asking", [])
    with pytest.raises(LinkRefused):
        _ask()


def test_the_press_goes_to_whoever_takes_customers_payments(monkeypatch):
    asked = []

    def asking(db, *said):
        asked.append(said)
        return LinkDone(LocalizedText("test.asked", "Asked"))

    monkeypatch.setattr(period_port, "_asking", [asking])
    _ask()
    assert len(asked) == 1
