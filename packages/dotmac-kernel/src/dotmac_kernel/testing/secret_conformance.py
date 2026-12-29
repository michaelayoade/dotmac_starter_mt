"""Every stored password, key and token goes by one standard.

Read from the source, so no database and no import: each table column and each
setting whose name says it is a secret must be one of

* the kernel's secret type (``Secret``, or ``secret()`` on a definition);
* a type that cannot hold one: yes/no, number, record id, moment;
* a one-way hash (``_hash``, ``_hashes``, ``_digest``);
* a reference to a secret kept elsewhere (``_ref``, ``_refs``);
* ``sealed_value``, which its owner seals and the database's key guard keeps
  from being written readable;
* for a setting, ``is_secret=True``.

There is no list of exceptions: anything else is renamed or moved.

Stated limit: a secret under an innocent name is not found by its name. Request
and answer fields and the insides of JSON columns are not read here. A
connector package (``dotmac-connector-*``) stores nothing of the app's: the
columns it names are those of the outside system's own tables.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Final

from dotmac_kernel.audit_columns import looks_secret

_ALSO: Final = re.compile(
    r"(?:^|_)(?:(?:wpa|wifi|pppoe)_(?:key|pass)|psk|totp_seed|snmp_community"
    r"|verifier|sealed)(?:_|$)"
)
_SAFE_ENDS: Final = ("_hash", "_hashes", "_digest", "_ref", "_refs")
_CANNOT_HOLD: Final = re.compile(
    r"Mapped\[\s*(?:bool|int|UUID|uuid\.UUID|datetime|date)\b"
    r"|\b(?:Boolean|Integer|SmallInteger|BigInteger|Uuid|UUID|DateTime|Date)\b"
)
_SECRET_TYPE: Final = re.compile(r"\b(?:Secret|secret)\(")


def _says_secret(name: str) -> bool:
    name = name.lower().replace(".", "_")
    return looks_secret(name) or _ALSO.search(name) is not None


def _called(node: ast.AST) -> str:
    if not isinstance(node, ast.Call):
        return ""
    return getattr(node.func, "attr", getattr(node.func, "id", ""))


def _literal(node: ast.AST | None) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return ""


def _column(node: ast.AST) -> tuple[str, str] | None:
    """(column name, the text that says its type), if ``node`` declares one."""
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        annotation = ast.unparse(node.annotation)
        if not annotation.startswith("Mapped["):
            return None
        value = node.value
        given = ""
        if isinstance(value, ast.Call) and value.args:
            given = _literal(value.args[0])
        if _called(value) != "mapped_column":
            given = ""  # a definition's helper takes a label first
        said = annotation if value is None else f"{annotation} {ast.unparse(value)}"
        return given or node.target.id, said
    if isinstance(node, ast.Call) and _called(node) == "Column" and node.args:
        name = _literal(node.args[0])
        if name:
            return name, ast.unparse(node)
    return None


def column_faults_in(source: str, path: str) -> list[str]:
    faults = []
    for node in ast.walk(ast.parse(source)):
        found = _column(node)
        if found is None:
            continue
        name, said = found
        if (
            not _says_secret(name)
            or name == "sealed_value"
            or name.endswith(_SAFE_ENDS)
            or _SECRET_TYPE.search(said)
            or _CANNOT_HOLD.search(said)
        ):
            continue
        faults.append(f"{path}:{node.lineno}: column {name} is not a secret field")
    return faults


def setting_faults_in(source: str, path: str) -> list[str]:
    faults = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call) or _called(node) != "SettingSpec":
            continue
        given = {word.arg: word.value for word in node.keywords}
        key = _literal(given.get("key"))
        if not key or not _says_secret(key):
            continue
        hidden = given.get("is_secret")
        kind = ast.unparse(given["value_type"]).lower() if "value_type" in given else ""
        if (isinstance(hidden, ast.Constant) and hidden.value is True) or any(
            word in kind for word in ("integer", "boolean")
        ):
            continue
        faults.append(f"{path}:{node.lineno}: setting {key} is not marked secret")
    return faults


def _sources(roots: Iterable[Path]) -> Iterator[Path]:
    for root in roots:
        for path in sorted(root.rglob("*.py")):
            if "migrations" not in path.parts and "testing" not in path.parts:
                yield path


def secret_faults(roots: Iterable[Path]) -> list[str]:
    """What under ``roots`` holds a secret without going by the standard."""
    faults = []
    for path in _sources(roots):
        source = path.read_text(encoding="utf-8")
        if not any(part.startswith("dotmac-connector-") for part in path.parts):
            faults += column_faults_in(source, str(path))
        faults += setting_faults_in(source, str(path))
    return faults


__all__ = ["column_faults_in", "secret_faults", "setting_faults_in"]
