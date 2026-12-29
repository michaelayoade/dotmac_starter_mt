"""An app does not start with a port nobody fills."""

from __future__ import annotations

import pytest
from dotmac_kernel import needed_ports


def test_an_empty_port_of_a_composed_module_refuses_the_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(needed_ports, "_NEEDS", {})
    needed_ports.needs_port("reporting", "export ports", lambda: False)
    with pytest.raises(needed_ports.PortNotFilled):
        needed_ports.check_ports(["reporting"])
    needed_ports.check_ports(["billing"])
    needed_ports.needs_port("reporting", "export ports", lambda: False, optional=True)
    needed_ports.check_ports(["reporting"])
