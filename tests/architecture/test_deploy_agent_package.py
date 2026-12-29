"""What the agent may reach: the standard library and `cryptography`, no shell,
no database, no secret store, and no import of the engine or the control module.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "packages" / "dotmac-deploy-agent" / "src" / "dotmac_deploy_agent"
ALLOWED = frozenset(sys.stdlib_module_names) | {"cryptography"}


def foreign_imports(source: str) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            roots |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
    return roots - ALLOWED


def shell_calls(source: str) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            found += [k.arg for k in node.keywords if k.arg == "shell"]
        if isinstance(node, ast.Attribute) and node.attr in ("system", "popen"):
            found.append(node.attr)
    return found


def test_the_agent_imports_only_the_standard_library_and_cryptography() -> None:
    files = list(SOURCE.glob("*.py"))
    assert files
    for path in files:
        source = path.read_text()
        assert not foreign_imports(source), path.name
        assert not shell_calls(source), path.name
        assert "openbao" not in source.lower(), path.name


def test_the_detectors_fire() -> None:
    assert foreign_imports("import sqlalchemy") == {"sqlalchemy"}
    assert foreign_imports("from dotmac_deployment_foundation import x")
    assert shell_calls("subprocess.run(c, shell=True)") == ["shell"]
    assert shell_calls("os.system(c)") == ["system"]
