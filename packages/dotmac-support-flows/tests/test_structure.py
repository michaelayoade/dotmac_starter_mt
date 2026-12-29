"""What the package is allowed to be, checked from its own source."""

from __future__ import annotations

import ast
import importlib
import re
from pathlib import Path

import dotmac_support_flows
import pytest

SRC = Path(dotmac_support_flows.__file__).parent
FILES = sorted(SRC.glob("*.py"))
OWNERS = (
    "dotmac_ticketing",
    "dotmac_response_obligations",
    "dotmac_operational_escalations",
    "dotmac_surveys",
    "dotmac_workforce",
)
KERNEL_OK = {
    "dotmac_kernel.cache",
    "dotmac_kernel.exceptions",
    "dotmac_kernel.transactions",
    "dotmac_kernel.modules",
    "dotmac_kernel.recycle_bin",
}


def _imports(path: Path) -> list[tuple[str, str | None]]:
    out: list[tuple[str, str | None]] = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom) and node.module:
            out += [(node.module, alias.name) for alias in node.names]
        elif isinstance(node, ast.Import):
            out += [(alias.name, None) for alias in node.names]
    return out


def test_imports_only_public_names() -> None:
    seen = 0
    for path in FILES:
        for module, name in _imports(path):
            root = module.split(".")[0]
            if root in OWNERS:
                assert (
                    module == root
                ), f"{path.name} imports {module}: not the public top level"
                public = importlib.import_module(module).__all__
                assert name in public, f"{path.name}: {module}.{name} is not in __all__"
                seen += 1
            elif root == "dotmac_kernel":
                assert module in KERNEL_OK, f"{path.name} imports {module}"
    assert seen > 20  # not vacuous


def test_owns_no_table() -> None:
    manifest = dotmac_support_flows.module
    assert manifest.tables == () and manifest.platform_tables == ()
    assert manifest.short_code is None and manifest.migration_prefix is None
    assert not (SRC / "migrations").exists() and not (SRC / "models.py").exists()
    text = "\n".join(p.read_text() for p in FILES)
    assert "mapped_column" not in text and "DeclarativeBase" not in text


def test_no_product_words() -> None:
    words = re.compile(
        r"\b(sub|erp|splynx|dotmac_sub|dotmac_erp|isp|nigeria\w*)\b", re.I
    )
    for path in FILES:
        for lineno, line in enumerate(path.read_text().splitlines(), 1):
            assert not words.search(line), f"{path.name}:{lineno}: {line}"


def test_no_commit_or_rollback_or_connection() -> None:
    forbidden = re.compile(
        r"\.(commit|rollback|begin|begin_nested|connection|get_bind)\("
    )
    for path in FILES:
        for lineno, line in enumerate(path.read_text().splitlines(), 1):
            assert not forbidden.search(line), f"{path.name}:{lineno}: {line}"
    # the one allowed savepoint is the kernel's, named here on purpose
    assert "conflict_savepoint" in (SRC / "ticket_flow.py").read_text()


def test_no_estate_address_literals() -> None:
    ip = re.compile(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b")
    for path in [*FILES, *Path(__file__).parent.glob("*.py")]:
        for line in path.read_text().splitlines():
            for hit in ip.findall(line):
                assert hit.startswith(
                    ("192.0.2.", "198.51.100.", "203.0.113.", "127.0.0.1")
                ), hit


def test_nothing_but_an_app_imports_it() -> None:
    root = Path(__file__).resolve().parents[2]
    offenders = []
    for pkg in root.glob("*"):
        if pkg.name == "dotmac-support-flows":
            continue
        for path in pkg.glob("src/**/*.py"):
            if "dotmac_support_flows" in path.read_text():
                offenders.append(str(path))
    assert not offenders, offenders


def test_the_order_check_can_fail() -> None:
    from test_lock_order_pg import _in_order

    assert _in_order(["ticket", "clock", "turn"])
    assert not _in_order(["turn", "clock"])
    assert not _in_order(["ticket", "ticket"])


def test_the_severity_translation_is_not_hidden() -> None:
    from dotmac_support_flows import FlowConfig, FlowMisconfigured

    cfg = FlowConfig()
    assert cfg.escalation_word("NORMAL") == "warning"  # the clock's warning
    assert cfg.escalation_word(" HIGH ") == "high" and cfg.escalation_word(None) is None
    with pytest.raises(FlowMisconfigured):
        cfg.escalation_word("catastrophic")
    with pytest.raises(FlowMisconfigured):
        FlowConfig(severity_words={"low": "low", "LOW": "minor"})
    with pytest.raises(FlowMisconfigured):
        FlowConfig(subject_type=" ")


def test_a_subject_kind_declares_every_role_it_uses() -> None:
    from dotmac_support_flows import FlowMisconfigured, subject_kind

    kind = subject_kind(
        "ticket", priorities=("low", "high"), roles=("manager", "coordinator")
    )
    assert kind.roles == {"assignee", "manager", "coordinator"}
    assert kind.single_roles == {"assignee"}
    with pytest.raises(FlowMisconfigured):
        subject_kind(
            "ticket", priorities=("low",), roles=("manager",), single_roles=("ghost",)
        )
