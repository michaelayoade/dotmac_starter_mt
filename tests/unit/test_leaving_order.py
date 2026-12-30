"""What stands against a leaving customer is listed in the order it is done."""

from types import SimpleNamespace

from dotmac_customers import standing
from dotmac_money_flows.provider_money import _UNPAID, _UNUSED
from dotmac_services.standing import DEVICES_OUT, RUNNING


def test_services_end_before_money_and_the_portal_goes_last(monkeypatch) -> None:
    targets = {
        "unused": _UNUSED,
        "devices": DEVICES_OUT,
        "unpaid": _UNPAID,
        "running": RUNNING,
    }
    monkeypatch.setattr(
        standing,
        "active_contributions",
        lambda point: [
            SimpleNamespace(target=SimpleNamespace(code=code, target=target))
            for code, target in targets.items()
        ],
    )
    assert [code for code, _ in standing._sources()] == [
        "running",
        "devices",
        "unpaid",
        "unused",
        "customers_portal_roles",
    ]
