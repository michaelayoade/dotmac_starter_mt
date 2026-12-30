"""The tax pages go by the service's functions, each button with its own right."""

from __future__ import annotations

from dotmac_kernel import record_actions
from dotmac_tax.manifest import module
from dotmac_tax.models import TaxReturn

_BUTTONS = {
    "prepare": "tax.return.change",
    "approve": "tax.return.approve",
    "file": "tax.return.file",
    "accept": "tax.return.file",
    "reject": "tax.return.file",
    "amend": "tax.return.change",
}


def test_every_button_is_carried_and_asks_its_right() -> None:
    declared = {a.code: a.right for a in TaxReturn.__kind__.lifecycle.actions}
    assert declared == _BUTTONS
    assert all((TaxReturn, code) in record_actions._OWN for code in _BUTTONS)
    assert set(declared.values()) <= {p.code for p in module.permissions}


def test_only_an_administrator_has_them_by_default() -> None:
    for item in module.permissions:
        if item.code in _BUTTONS.values():
            assert tuple(item.default_roles) == ("admin",)
