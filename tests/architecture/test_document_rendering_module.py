"""Architecture boundary for document rendering.

Rendering keeps no state. The issued-document register is the only part with
tables, in the named files below.
"""

from __future__ import annotations

import ast
import tomllib
from dataclasses import fields
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = ROOT / "packages" / "dotmac-document-rendering"
SOURCE_ROOT = PACKAGE_ROOT / "src" / "dotmac_document_rendering"


# Persistence lives here and nowhere else in the package.
_REGISTER_FILES = {"models.py", "register.py", "screens.py"}


def _python_sources() -> list[Path]:
    return sorted(SOURCE_ROOT.rglob("*.py"))


def _rendering_sources() -> list[Path]:
    return [
        path
        for path in _python_sources()
        if path.name not in _REGISTER_FILES
        and "migrations" not in path.relative_to(SOURCE_ROOT).parts
    ]


def _forbidden_import_findings(source: str, *, label: str) -> list[str]:
    forbidden_roots = {
        "app",
        "sqlalchemy",
        "dotmac_files",
        "dotmac_billing",
        "dotmac_numbering",
        "dotmac_brand_profiles",
        "dotmac_customers",
        "dotmac_tax",
        "dotmac_payments",
    }
    forbidden_kernel_modules = {"db", "idempotency", "models", "messaging"}
    findings: list[str] = []
    tree = ast.parse(source, filename=label)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root in forbidden_roots:
                    findings.append(f"{label}:{node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".", 1)[0]
            if root in forbidden_roots:
                findings.append(f"{label}:{node.lineno}: from {node.module}")
            if node.module == "dotmac_kernel" and any(
                alias.name in forbidden_kernel_modules for alias in node.names
            ):
                findings.append(f"{label}:{node.lineno}: from dotmac_kernel")
            if (
                node.module.startswith("dotmac_kernel.")
                and node.module.split(".")[1] in forbidden_kernel_modules
            ):
                findings.append(f"{label}:{node.lineno}: from {node.module}")
    return findings


# Reaching the network or another process is forbidden everywhere except in the
# files and for the modules named here, by their path inside the package: the
# parent that starts the render child, and the child that runs the engine.
_ALLOWED: dict[str, frozenset[str]] = {
    "render_process.py": frozenset({"subprocess", "os.environ"}),
    "render_child.py": frozenset({"weasyprint.urls"}),
}
# A call that reads memory, not a file, though it is named like one.
_ALLOWED_CALLS: dict[str, frozenset[str]] = {"content.py": frozenset({"Image.open"})}
_FORBIDDEN_MODULES = (
    "aiohttp",
    "asyncio",
    "ftplib",
    "http.client",
    "httpx",
    "os",
    "random",
    "requests",
    "secrets",
    "smtplib",
    "socket",
    "ssl",
    "subprocess",
    "urllib.request",
    "urllib3",
    "weasyprint.urls",
)
_FORBIDDEN_CALLS = {
    "now",
    "today",
    "utcnow",
    "getenv",
    "uuid4",
    "open",
    "urlopen",
}


def _imported(node: ast.AST) -> list[str]:
    """Every full dotted name an import statement can bind."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
        return [f"{node.module}.{alias.name}" for alias in node.names]
    return []


def _within(name: str, module: str) -> bool:
    return name == module or name.startswith(module + ".")


def _purity_findings(source: str, *, label: str) -> list[str]:
    allowed = _ALLOWED.get(label, frozenset())
    findings: list[str] = []
    tree = ast.parse(source, filename=label)
    for node in ast.walk(tree):
        for name in _imported(node):
            forbidden = name == "urllib" or any(
                _within(name, module) for module in _FORBIDDEN_MODULES
            )
            if forbidden and not any(_within(name, module) for module in allowed):
                findings.append(f"{label}:{node.lineno}: import {name}")
        if isinstance(node, ast.Call):
            name = (
                node.func.attr
                if isinstance(node.func, ast.Attribute)
                else (node.func.id if isinstance(node.func, ast.Name) else "")
            )
            if name in _FORBIDDEN_CALLS and ast.unparse(
                node.func
            ) not in _ALLOWED_CALLS.get(label, frozenset()):
                findings.append(f"{label}:{node.lineno}: {name}()")
    return findings


def _money_findings(source: str, *, label: str) -> list[str]:
    money_names = ("amount", "total", "tax", "balance", "due")
    findings: list[str] = []
    tree = ast.parse(source, filename=label)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in {"float", "sum"}:
                findings.append(f"{label}:{node.lineno}: {node.func.id}()")
        if isinstance(node, ast.BinOp):
            names = {
                n.id.lower() if isinstance(n, ast.Name) else n.attr.lower()
                for n in ast.walk(node)
                if isinstance(n, ast.Name | ast.Attribute)
            }
            if any(any(token in name for token in money_names) for name in names):
                findings.append(f"{label}:{node.lineno}: money arithmetic")
    return findings


def _public_operation_offenders(names: list[str]) -> list[str]:
    forbidden_prefixes = (
        "update_",
        "amend_",
        "patch_",
        "overwrite_",
        "edit_",
        "send_",
        "deliver_",
        "notify_",
        "email_",
        "allocate_",
        "next_number",
    )
    return sorted(name for name in names if name.lower().startswith(forbidden_prefixes))


def test_distribution_is_an_optional_module_with_one_add_only_register() -> None:
    dossier = tomllib.loads((PACKAGE_ROOT / "EXTRACTION.toml").read_text())
    pyproject = tomllib.loads((PACKAGE_ROOT / "pyproject.toml").read_text())
    from dotmac_document_rendering import module

    assert dossier["package"] == "dotmac-document-rendering"
    assert dossier["classification"] == "optional-module"
    assert dossier["status"] == "audit-complete"
    assert dossier["contract_consumers"] == []
    assert pyproject["tool"]["poetry"]["name"] == dossier["package"]
    assert module.code == "document_rendering"
    assert module.short_code == "docrender"
    assert module.migration_prefix == "dr"
    assert module.db_schema == "mod_docrender"
    assert module.tables == ("issued_documents",)
    assert module.platform_tables == ()


def test_document_rendering_imports_no_persistence_storage_billing_or_assembly() -> (
    None
):
    findings: list[str] = []
    for path in _rendering_sources():
        findings.extend(
            _forbidden_import_findings(
                path.read_text(encoding="utf-8"), label=path.name
            )
        )

    assert not findings, (
        "document rendering must remain transaction-free:\n" + "\n".join(findings)
    )
    assert _forbidden_import_findings(
        "import dotmac_files\n", label="planted_storage_import.py"
    ), "sensitivity: the forbidden-import detector no longer bites"
    assert _forbidden_import_findings(
        "from dotmac_kernel.idempotency import fingerprint_of\n",
        label="planted_ledger_import.py",
    ), "sensitivity: a database-backed kernel import is no longer detected"


def test_public_surface_contains_no_mutation_numbering_or_delivery_operation() -> None:
    public = __import__("dotmac_document_rendering")
    assert not _public_operation_offenders(public.__all__)
    assert _public_operation_offenders(["update_rendered_document"]) == [
        "update_rendered_document"
    ]


def test_rendering_has_no_clock_network_environment_or_random_source() -> None:
    findings: list[str] = []
    for path in _rendering_sources():
        findings.extend(
            _purity_findings(
                path.read_text(encoding="utf-8"),
                label=path.relative_to(SOURCE_ROOT).as_posix(),
            )
        )
    assert not findings, "renderer purity violations:\n" + "\n".join(findings)
    assert _purity_findings(
        "from datetime import datetime\nvalue = datetime.now()\n",
        label="planted_clock.py",
    ), "sensitivity: the clock detector no longer bites"


@pytest.mark.parametrize(
    "source",
    [
        "import socket\n",
        "import ssl\n",
        "import http.client\n",
        "from http import client\n",
        "from http.client import HTTPSConnection\n",
        "import urllib\n",
        "import urllib.request\n",
        "from urllib import request\n",
        "from urllib import request as fetcher\n",
        "from urllib.request import urlopen\n",
        "from weasyprint.urls import URLFetcher\n",
        "from weasyprint import urls\n",
        "import asyncio\n",
        "import smtplib\n",
    ],
)
def test_no_other_file_may_reach_the_network(source) -> None:
    assert _purity_findings(source, label="assets.py")
    # Allowances go by the whole path, not the file name.
    assert _purity_findings(source, label="nested/address_transport.py")


def test_each_allowance_is_only_what_that_file_needs() -> None:
    assert _purity_findings("import socket\n", label="address_transport.py")
    assert not _purity_findings("import subprocess\n", label="render_process.py")
    assert _purity_findings("import httpx\n", label="address_transport.py")
    assert _purity_findings("import socket\n", label="render_child.py")
    assert _purity_findings("import socket\n", label="render_process.py")
    assert not _purity_findings("from urllib.parse import urlsplit\n", label="a.py")


def test_money_is_never_float_or_recomputed_in_rendering_code() -> None:
    findings: list[str] = []
    for path in _rendering_sources():
        findings.extend(
            _money_findings(path.read_text(encoding="utf-8"), label=path.name)
        )
    assert not findings, (
        "rendering must format exact facts, never derive money:\n" + "\n".join(findings)
    )
    assert _money_findings(
        "grand_total = subtotal + tax_total\n", label="planted_total.py"
    ), "sensitivity: the money-arithmetic detector no longer bites"


def test_outputs_do_not_create_a_second_copy_of_invoice_truth() -> None:
    from dotmac_document_rendering import DocumentProjectionV1, RenderedDocumentV1

    forbidden = {
        "amount",
        "amount_paid",
        "balance",
        "balance_due",
        "coverage",
        "document_state",
        "payment_status",
        "subtotal",
        "tax_total",
        "total",
    }

    def violations(names: set[str]) -> set[str]:
        return names & forbidden

    output_fields = {item.name for item in fields(DocumentProjectionV1)} | {
        item.name for item in fields(RenderedDocumentV1)
    }
    assert not violations(output_fields)
    assert violations({"projection_digest", "total"}) == {"total"}


def test_package_is_strict_typed_and_in_the_independence_contract() -> None:
    root_pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert (
        "dotmac-document-rendering = { path = "
        '"packages/dotmac-document-rendering", develop = true }' in root_pyproject
    )
    assert '"dotmac_document_rendering.*"' in root_pyproject
    assert '"dotmac_document_rendering"' in root_pyproject
    assert (SOURCE_ROOT / "py.typed").is_file()


def test_public_surface_and_distribution_versions_agree() -> None:
    package = __import__("dotmac_document_rendering")
    pyproject = tomllib.loads((PACKAGE_ROOT / "pyproject.toml").read_text())
    assert package.__version__ == pyproject["tool"]["poetry"]["version"]
    assert package.module.version == package.__version__
    assert package.SUPPORTED_MODULES
    assert len(package.__all__) == len(set(package.__all__))
    assert set(package.INTERNAL_MODULES).isdisjoint(package.SUPPORTED_MODULES)


def test_checked_in_dossier_records_the_completed_erp_and_sub_audit() -> None:
    dossier = tomllib.loads((PACKAGE_ROOT / "EXTRACTION.toml").read_text())
    assert set(dossier["source_repositories"]) >= {"dotmac_erp", "dotmac_sub"}
    assert any("document_generator.py" in path for path in dossier["source_paths"])
    assert any("generated_document.py" in path for path in dossier["source_paths"])
    assert any(
        "test_document_generator.py" in path for path in dossier["preserved_tests"]
    )
    assert "NOT READ" not in dossier["next_action"]
    assert "moratorium holds" not in dossier["next_action"]
