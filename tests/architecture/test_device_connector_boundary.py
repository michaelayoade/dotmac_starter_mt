"""The device connectors are transports: no app, no estate, no free command.

Starter is public. Their code, tests and recorded sessions carry invented values
only, so this searches them for addresses outside the documentation ranges,
hardware addresses, and serial numbers that are not the invented form.
"""

from __future__ import annotations

import ast
import ipaddress
import re
import tomllib
from pathlib import Path

import pytest

PACKAGES = Path(__file__).resolve().parents[2] / "packages"
CONNECTORS = sorted(
    name
    for name in (
        "dotmac-connector-genieacs",
        "dotmac-connector-olt-cli",
        "dotmac-connector-routeros",
    )
    if (PACKAGES / name).is_dir()
)

_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
_MAC = re.compile(r"(?<![\w:])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![\w:])")
_SERIAL = re.compile(r"\b(?:48575443[0-9A-F]{8}|HWTC[0-9A-F]{8}|ZTEG[0-9A-F]{8})\b")
# Documentation (RFC 5737), benchmark, and the values that are rules, not hosts:
# loopback, any, link-local/metadata (named to be refused) and netmasks.
_ALLOWED = tuple(
    ipaddress.ip_network(net)
    for net in (
        "192.0.2.0/24",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "198.18.0.0/15",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "0.0.0.0/8",
        "255.0.0.0/8",
    )
)
# The one public address the refusal tests need.
_REFUSED_EXAMPLES = {"8.8.8.8"}


def _files(name: str) -> list[Path]:
    return [
        p
        for p in (PACKAGES / name).rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    ]


def estate_values(text: str) -> list[str]:
    found = []
    for literal in _IPV4.findall(text):
        try:
            address = ipaddress.ip_address(literal)
        except ValueError:
            continue
        if literal not in _REFUSED_EXAMPLES and not any(
            address in net for net in _ALLOWED
        ):
            found.append(literal)
    found += [m for m in _MAC.findall(text) if not m.upper().startswith("00:00:5E")]
    found += [
        s
        for s in _SERIAL.findall(text)
        if not re.fullmatch(r"(?:48575443|HWTC)0000[0-9A-F]{4}", s)
    ]
    return found


@pytest.mark.parametrize("name", CONNECTORS)
def test_no_estate_value_in_code_tests_or_recordings(name: str) -> None:
    for path in _files(name):
        text = path.read_text(encoding="utf-8", errors="ignore")
        assert estate_values(text) == [], str(path.relative_to(PACKAGES))


def test_the_estate_search_bites() -> None:
    address = ".".join(["10", "20", "30", "40"])
    mac = ":".join(["AA", "BB", "CC", "DD", "EE", "FF"])
    serial = "48575443" + "1234ABCD"
    assert estate_values(f"{address} {mac} {serial}") == [address, mac, serial]
    assert estate_values("192.0.2.1 00:00:5E:00:53:01 4857544300000001") == []


@pytest.mark.parametrize("name", CONNECTORS)
def test_source_names_no_app_and_imports_only_the_spi(name: str) -> None:
    source = PACKAGES / name / "src"
    for path in source.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for word in (r"\bsub\b", r"\berp\b", "dotmac_sub", "dotmac_erp", "openbao"):
            assert not re.search(word, text, re.IGNORECASE), f"{path.name}: {word}"
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.ImportFrom | ast.Import):
                modules = (
                    [node.module or ""]
                    if isinstance(node, ast.ImportFrom)
                    else [a.name for a in node.names]
                )
                for module in modules:
                    root = module.split(".")[0]
                    if root.startswith("dotmac_"):
                        assert root in {
                            name.replace("-", "_"),
                            "dotmac_integration",
                            "dotmac_device_cli",
                        }, module
                    assert root not in {"sqlalchemy", "alembic", "subprocess", "os"}


@pytest.mark.parametrize("name", CONNECTORS)
def test_version_is_one_fact_and_release_is_held(name: str) -> None:
    import importlib
    import json

    module = importlib.import_module(name.replace("-", "_"))
    declared = tomllib.loads((PACKAGES / name / "pyproject.toml").read_text())
    version = declared["tool"]["poetry"]["version"]
    assert version == module.__version__ == module.MANIFEST.version
    policy = json.loads(
        (PACKAGES.parent / ".github" / "release-connectors.json").read_text()
    )
    assert policy["connectors"][name]["release_enabled"] is False
