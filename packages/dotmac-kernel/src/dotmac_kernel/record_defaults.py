"""What a kind with steps and no money gets from its definition alone.

Its module declares nothing for the actions: when the manifest is built, the
command and audit names, the rights the actions ask and the words of the history
are added to it, and `dotmac_kernel.record_actions` carries the actions out.
The lock order comes from the parents and links of the definition
(`dotmac_kernel.commands`). A module adds only what is special: what else an
action locks or changes (`record_actions.actions_of`).

A kind whose table holds money, or that can be reversed, posts: its module
declares it, as for every change to money.
"""

from __future__ import annotations

from typing import Any

from dotmac_kernel.doctype import Kind, kind_of
from dotmac_kernel.models import Base
from dotmac_kernel.permissions import PermissionSpec

#: Kind code to the manifest that owns its table.
_OWNERS: dict[str, Any] = {}


def command_name(module_code: str, kind: Kind, action: str) -> str:
    return f"{module_code}.{kind.code}.{action}"


def _plain_kinds(module: Any) -> list[Kind]:
    """Its kinds with steps or outsiders' actions that neither hold money nor post."""
    money = {item.table for item in module.money_tables}
    schema = module.db_schema
    found = []
    for name in module.tables:
        table = Base.metadata.tables.get(f"{schema}.{name}" if schema else name)
        if table is None or name in money:
            continue
        kind = kind_of(table)
        if kind is None or not kind.record_actions:
            continue
        if not any(action.reverses for action in kind.record_actions):
            found.append(kind)
    return found


def default_names(module: Any) -> frozenset[str]:
    """The command names the module has without declaring them."""
    return frozenset(
        command_name(module.code, kind, action.code)
        for kind in _plain_kinds(module)
        for action in kind.record_actions
    )


def owner_of(kind: Kind) -> Any | None:
    """The manifest whose kind gets its actions by default, or None."""
    return _OWNERS.get(kind.code)


def declare(module: Any) -> None:
    """Called once a manifest is checked: add what its plain kinds need. What
    the module declares itself stays as it wrote it."""
    kinds = _plain_kinds(module)
    if not kinds:
        return
    from dotmac_kernel.wording import audit_words

    names: dict[str, str] = {}
    rights: dict[str, str] = {}
    declared = {spec.code for spec in module.permissions}
    for kind in kinds:
        _OWNERS[kind.code] = module
        for action in kind.record_actions:
            label = f"{action.label}: {kind.name}"
            names[command_name(module.code, kind, action.code)] = label
            # an outsider's action asks their audience's right, made elsewhere
            if action.right and action.right not in declared | {kind.read, kind.change}:
                rights.setdefault(action.right, label)
    said = {word.message_id for word in module.words}
    for attribute, added in (
        ("commands", [n for n in names if n not in module.commands]),
        ("audit_actions", [n for n in names if n not in module.audit_actions]),
        ("permissions", [PermissionSpec(c, label) for c, label in rights.items()]),
        ("words", [w for w in audit_words(names) if w.message_id not in said]),
    ):
        object.__setattr__(module, attribute, (*getattr(module, attribute), *added))


__all__ = ["command_name", "declare", "default_names", "owner_of"]
