"""Every audit line a module writes has a name in the change history.

The history shows the word a module declares (``audit.<code>`` in its manifest's
``words``) and the bare code where there is none.
"""

from __future__ import annotations

import ast
import importlib
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.testing.audit_words import unnamed_audit_actions
from dotmac_kernel.wording import AUDIT_WORD, WordingRegistry

ROOT = Path(__file__).resolve().parents[2]
MANIFESTS = sorted(
    path
    for path in ROOT.glob("packages/*/src/*/manifest.py")
    if "audit_actions=" in path.read_text() and path.parent.name != "dotmac_kernel"
)


def _module(path: Path) -> ModuleManifest:
    return importlib.import_module(f"{path.parent.name}.manifest").module


def _names(manifests: list[ModuleManifest]) -> set[str]:
    return {word.message_id for manifest in manifests for word in manifest.words}


def _history() -> ModuleManifest:
    from dotmac_settings_admin.history import module

    return module


def _record_types(package: Path, actions: set[str]) -> Iterator[str]:
    """Each record type written as a plain text or a constant of the package:
    ``entity_type=...``, or the argument after the action."""
    trees = [
        ast.parse(path.read_text())
        for path in package.rglob("*.py")
        if "migrations" not in path.parts
    ]
    constants = {
        target.id: node.value.value
        for tree in trees
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
        for target in node.targets
        if isinstance(target, ast.Name)
    }

    def text(node: ast.AST) -> str | None:
        found = constants.get(node.id) if isinstance(node, ast.Name) else None
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            found = node.value
        # A permission may share an action's code; its description is no type.
        return None if found is None or " " in found else found

    for tree in trees:
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for keyword in node.keywords:
                if keyword.arg == "entity_type" and (found := text(keyword.value)):
                    yield found
            for before, after in zip(node.args, node.args[1:], strict=False):
                if text(before) in actions and (found := text(after)):
                    yield found


def test_the_modules_that_write_are_found() -> None:
    assert len(MANIFESTS) >= 20


@pytest.mark.parametrize("path", MANIFESTS, ids=lambda path: path.parent.name)
def test_every_action_and_record_type_has_a_word(path: Path) -> None:
    module = _module(path)
    assert unnamed_audit_actions([module]) == []
    # A person belongs to the kernel, whose words the history itself declares.
    named = _names([module, _history()])
    written = set(_record_types(path.parent, set(module.audit_actions)))
    missing = {code for code in written if AUDIT_WORD + code.lower() not in named}
    assert not missing, f"no word in {path.parent.name} for {sorted(missing)}"


def test_the_words_of_all_modules_go_together() -> None:
    """A word has one owner: two modules naming one record type would not start."""
    WordingRegistry.from_manifests([_history(), *map(_module, MANIFESTS)])


def test_a_mounted_module_with_an_unnamed_action_is_reported() -> None:
    from dotmac_numbering.manifest import module

    assert unnamed_audit_actions([module]) == []
    more = replace(module, audit_actions=[*module.audit_actions, "numbering.new"])
    assert unnamed_audit_actions([more]) == ["numbering: numbering.new"]
    bare = replace(module, words=())
    assert len(unnamed_audit_actions([bare])) == len(module.audit_actions)


def test_a_record_type_is_seen_in_both_forms(tmp_path: Path) -> None:
    (tmp_path / "service.py").write_text(
        '_KIND = "parcel"\n'
        'write(action="x.sent", entity_type=_KIND)\n'
        '_audit(db, "x.sent", "letter", 1)\n'
        'PermissionSpec("x.sent", "Send a parcel.")\n'
    )
    assert set(_record_types(tmp_path, {"x.sent"})) == {"parcel", "letter"}
