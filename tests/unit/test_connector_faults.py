"""One faulty connector is listed with its reason and takes no other down."""

import pytest
from dotmac_integration.conformance import fake_plugin
from dotmac_integration.discovery import discover
from dotmac_integration.spi import InvalidManifestError


class _Point:
    def __init__(self, name: str, load) -> None:
        self.name, self.load = name, load


def _broken():
    raise ImportError("no such library")


def test_the_others_still_work() -> None:
    good = fake_plugin()
    registry = discover(
        points=[_Point("broken", _broken), _Point("good", lambda: good)]
    )
    assert registry.keys == {good.manifest.connector_key}
    assert [f.name for f in registry.faults] == ["broken"]
    assert "no such library" in registry.faults[0].reason
    with pytest.raises(InvalidManifestError, match="is faulty"):
        registry.plugin("broken")


def test_strict_raises() -> None:
    with pytest.raises(ImportError):
        discover(points=[_Point("broken", _broken)], strict=True)
