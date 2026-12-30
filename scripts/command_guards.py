#!/usr/bin/env python3
"""Every command of the composed apps against the kernel's guards that its
declaration alone decides: a press must not end in one of them (D-2144 to
D-2146). Declarations and source only: no database, no server, nothing pressed.

    python scripts/command_guards.py [tree]

The kernel refuses when a command is declared (`command_reading`): a part that
asks for the session with no root and no `no_root`; a reversing booking or
`needs_reason` whose input lacks `day` or `reason`; a column the record lacks;
a command nobody can ask. An app with such a command doesn't load, and is named
here. Checked here, of each command every app builds, what loading can't see:

- the same again with what a function imports for itself;
- its right is declared; what it writes has a place in the lock order;
- one that posts declares the month's event, as it may open the month (D-2192);
- named as a consequence, it says when it follows, and a job's command names no
  person's only command in its consequences; a ground of a composed module is
  there;
- it makes no row of another module's money table outside `told()`, as far
  as plain calls show (`untold`);
- with `no_root`, it writes no table a rooted command writes, unless it makes
  that root.

An app's commands are those of the modules it composes.

And of each role of each role catalogue the books are bound with: a line with
its keys goes through the step that puts its account on it (D-2173).

It takes no list of exceptions. What it can't see is named and counted: a
function the lock is handed to that can't be read, an input whose class no
function on the way names, and a place that makes a command which no app runs.
Never seen: what a rule adds (an undeclared money table is refused at the
press), which job asks which command, and `then`, which the caller gives.

Exit 1 on a finding or an app that did not compose.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import json
import os
import runpy
import subprocess
import sys
import types
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

#: Every application of a tree, read there: ``app/frame/listed.py``, by its path,
#: because this script also runs outside the environment.
_composed = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "app/frame/listed.py")
)["composed"]
_MARK = "COMMAND_GUARDS "


# ── One command ──────────────────────────────────────────────────────────────


def _load(name: str) -> Any:
    return importlib.import_module(name)


def judge(command: Any) -> tuple[list[str], list[str], bool]:
    """(findings, not seen, asks for the session) of one declaration: what the
    kernel reads when it is declared, read again with every import a function
    makes for itself, and what is only installed once the app is composed."""
    from dotmac_kernel import command_reading
    from dotmac_kernel import commands as road
    from dotmac_kernel.permissions import active_permissions

    faults, unseen, asks = command_reading.judge(command, _load, whole=True)
    try:
        active_permissions().require(command.permission)
    except Exception as error:
        faults.append(f"its right: {type(error).__name__}: {error}")
    for model in dict.fromkeys((*command.writes, command.root)):
        if model is None:
            continue
        try:
            road._where(command, model)
        except Exception as error:
            faults.append(f"lock order: {type(error).__name__}: {error}")
    written = {model.__name__ for model in command.writes}
    if "PostedLedgerLine" in written and "PeriodEvent" not in written:
        faults.append("it posts, so it may open the month: it declares no PeriodEvent")
    return faults, unseen, asks


def untold(command: Any) -> list[str]:
    """Rows of another module's money table that a part of the command
    makes, by itself or through what it calls, outside `told()`: refused at the
    press. Followed: plain calls by name into `dotmac_` packages, and rows made
    by calling their class. Not followed: methods of objects and ports, which is
    how modules tell each other today, so it guards direct calls only."""
    from dotmac_kernel import command_guard, command_reading

    money = set(command_guard._money)
    own = command.module.db_schema or ""
    faults: list[str] = []
    done: set[tuple[Any, bool]] = set()

    def follow(func: Any, told: bool) -> None:
        func = inspect.unwrap(getattr(func, "__func__", func))
        if not isinstance(func, types.FunctionType) or (func, told) in done:
            return
        done.add((func, told))
        if not str(func.__module__).startswith("dotmac_"):
            return
        if func.__module__.startswith("dotmac_kernel"):
            return
        if (body := command_reading._node(func.__code__)) is not None:
            walk(func, body, body, told)

    def walk(func: Any, body: Any, node: Any, told: bool) -> None:
        if isinstance(node, ast.With):
            told = told or any(
                isinstance(call := item.context_expr, ast.Call)
                and getattr(call.func, "attr", getattr(call.func, "id", "")) == "told"
                for item in node.items
            )
        if isinstance(node, ast.Call):
            found, target = command_reading._known(func, node.func)
            if not found and isinstance(node.func, ast.Name):
                found, target = command_reading._imported(body, node.func.id, _load)
            table = getattr(target, "__table__", None) if found else None
            if table is not None:
                key = (table.schema or "", table.name)
                if key in money and key[0] != own and not told:
                    if target not in command.writes:
                        faults.append(
                            f"{func.__module__}.{func.__qualname__} makes a "
                            f"{key[0]}.{key[1]} row outside told()"
                        )
            elif found:
                follow(target, told)
        for child in ast.iter_child_nodes(node):
            walk(func, body, child, told)

    for part in command_reading._handed(command):
        follow(part, False)
    return sorted(set(faults))


def together(commands: Iterable[Any], composed: Iterable[str]) -> list[str]:
    """What only all the commands of an app show."""
    from dotmac_kernel import contributions

    known = {command.name: command for command in commands}
    faults: list[str] = []
    for module in {c.module.code: c.module for c in known.values()}.values():
        for first, followers in module.consequences.items():
            for name in followers:
                follower, cause = known.get(name), known.get(first)
                if follower is None:
                    continue
                if follower.consequence is None:
                    faults.append(f"{name}: a consequence of {first}, never follows")
                if (
                    cause is not None
                    and cause.job_only
                    and follower.person_only
                    and not follower.on_report
                ):
                    faults.append(
                        f"{name}: a person's only, and a job's {first} leads to it"
                    )
    for command in known.values():
        for ground in command.grounds:
            if ground.split(".")[0] in composed and (
                contributions.command_ground(ground) is None
            ):
                faults.append(f"{command.name}: nobody checks the ground {ground}")
    return sorted(set(faults + _round_the_root(known.values())))


def _round_the_root(commands: Iterable[Any]) -> list[str]:
    """A command with `no_root` writes no table a rooted command writes, unless
    it is the record that command takes as its root, being made (D-2187)."""
    listed = list(commands)
    rooted: dict[Any, set[Any]] = {}
    for command in listed:
        if command.root is not None:
            for model in command.writes:
                rooted.setdefault(model, set()).add(command.root)
    every_root = {root for roots in rooted.values() for root in roots}
    return [
        f"{command.name}: writes {model.__name__} under no root, and a rooted "
        "command writes it too"
        for command in listed
        if command.no_root is not None
        for model in command.writes
        if model in rooted and not (model is command.record and model in every_root)
    ]


def role_lines() -> list[str]:
    """Every role of the bound books: its line, with keys, gets its account."""
    ledger = sys.modules.get("dotmac_accounting.ledger")
    catalogues = getattr(getattr(ledger, "_OWN", None), "catalogues", None)
    if catalogues is None:
        return []
    from decimal import Decimal
    from uuid import uuid4

    from dotmac_accounting import roles
    from dotmac_kernel.booking import Line

    faults = []
    for owner in sorted(catalogues.owners()):
        for role, spec in sorted(catalogues.get(owner).roles.items()):
            for name in spec.mapping_keys or (None,):
                said = (*([name] if name else []), *spec.required_keys)
                keys = tuple((key, "x") for key in said)
                group = (name, "x", "x") if spec.tax_phase and name else None
                try:
                    line = Line(role=role, keys=keys, debit=Decimal(1))
                    found = roles._Found(line, uuid4(), group)
                    for item in roles._netted([found]):
                        roles._filled(item)
                except Exception as error:
                    faults.append(f"{owner}: a {role} line by {name}: {error}")
    return faults


# ── One app, in its own process ──────────────────────────────────────────────


def _record_commands(made: list[tuple[Any, str, int]]) -> None:
    from dotmac_kernel.commands import Command

    checked = Command.__post_init__

    def noted(self: Any) -> None:
        checked(self)
        frame: Any = sys._getframe(1)
        while frame is not None and (
            frame.f_code.co_filename == "<string>"
            or frame.f_code.co_filename.endswith("dataclasses.py")
        ):
            frame = frame.f_back
        made.append((self, frame.f_code.co_filename, frame.f_lineno))

    Command.__post_init__ = noted  # type: ignore[method-assign]


def _stand_ins() -> None:
    """Compiled parts are not built here; composing only needs them to import."""
    import importlib.abc
    import importlib.util
    from unittest.mock import MagicMock

    class _Native(importlib.abc.MetaPathFinder, importlib.abc.Loader):
        def find_spec(self, name: str, path: Any = None, target: Any = None) -> Any:
            if name.startswith("dotmac_") and name.endswith("._native"):
                return importlib.util.spec_from_loader(name, self)

        def create_module(self, spec: Any) -> Any:
            return MagicMock(__spec__=spec, __name__=spec.name, __path__=[])

        def exec_module(self, module: Any) -> None:
            pass

    sys.meta_path.insert(0, _Native())


def _declared_actions(faults: list[str]) -> None:
    """Build what a press would build."""
    from dotmac_kernel import record_actions

    for kind, model in sorted(
        record_actions.kinds_by_table().values(), key=lambda k: k[0].code
    ):
        if record_actions.owner_of(kind) is None:
            continue
        for action in kind.record_actions:
            try:
                record_actions._found(model, kind, action.code)
            except Exception as error:
                faults.append(f"{kind.code}.{action.code} does not build: {error}")
    billing = sys.modules.get("dotmac_billing.money_commands")
    if billing is not None:
        billing.billing_commands(billing.BillingPorts())


def one_app(app: str) -> None:
    import logging

    logging.disable(logging.CRITICAL)
    _stand_ins()
    try:
        from dotmac_kernel.module_choice import assume_released_when_unread
    except ImportError:
        pass
    else:
        assume_released_when_unread()
    made: list[tuple[Any, str, int]] = []
    _record_commands(made)
    served = importlib.import_module(app).app
    composed = set(served.state.module_registry.codes())
    faults: list[str] = []
    _declared_actions(faults)
    unseen: list[str] = []
    asking: set[str] = set()
    # importing a package builds commands an app may not compose
    commands = [c for c, _, _ in made if c.module.code in composed]
    for command in commands:
        found, missed, asks = judge(command)
        if asks:
            asking.add(command.name)
        faults += [f"{command.name}: {why}" for why in found + untold(command)]
        unseen += [f"{command.name}: {why}" for why in missed]
    faults += together(commands, composed)
    faults += role_lines()
    print(
        _MARK
        + json.dumps(
            {
                "commands": len({c.name for c in commands}),
                "asking": len(asking),
                "faults": sorted(set(faults)),
                "unseen": sorted(set(unseen)),
                "sites": sorted({(path, line) for _, path, line in made}),
            }
        )
    )


# ── All of them ──────────────────────────────────────────────────────────────


def _makers(root: Path) -> list[tuple[str, int, int]]:
    """(file, first line, last line) of every call that makes a `Command`."""
    out = []
    for pattern in ("packages/*/src/**/*.py", "app/**/*.py", "example_control/**/*.py"):
        for path in sorted(root.glob(pattern)):
            source = path.read_text()
            if "Command(" not in source:
                continue
            tree = ast.parse(source)
            names = {
                a.asname or a.name
                for n in ast.walk(tree)
                if isinstance(n, ast.ImportFrom)
                and n.module == "dotmac_kernel.commands"
                for a in n.names
                if a.name == "Command"
            }
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id in names
                ):
                    out.append((str(path), node.lineno, node.end_lineno or 0))
    return out


def _run(app: str, root: Path) -> tuple[str, dict[str, Any] | str]:
    paths = [root, *sorted(root.glob("packages/*/src"))]
    env = {
        "HOME": os.environ.get("HOME", ""),
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": os.pathsep.join(map(str, paths)),
        "PYTHONDONTWRITEBYTECODE": "1",
        # documentation addresses: nothing is reached
        "TRUSTED_PROXY_NETWORKS": "192.0.2.1/32",
        "DATABASE_URL": "postgresql+psycopg://x:x@127.0.0.1:1/x",
    }
    done = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--app", app],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )
    for line in done.stdout.splitlines():
        if line.startswith(_MARK):
            return app, json.loads(line[len(_MARK) :])
    return app, "\n".join((done.stdout + done.stderr).splitlines()[-12:])


def main(argv: list[str]) -> int:
    if argv[:1] == ["--app"]:
        one_app(argv[1])
        return 0
    root = Path(argv[0] if argv else Path(__file__).parent.parent).resolve()
    apps = _composed("main", root)
    with ThreadPoolExecutor(len(apps)) as pool:
        results = list(pool.map(lambda app: _run(app, root), apps))
    faults: set[str] = set()
    unseen: set[str] = set()
    reached: list[tuple[str, int]] = []
    failed = 0
    for app, found in results:
        if isinstance(found, str):
            print(f"== {app}: NOT checked\n{found}")
            failed += 1
            continue
        print(
            f"== {app}: {found['commands']} commands, "
            f"{found['asking']} ask for the session"
        )
        faults.update(found["faults"])
        unseen.update(found["unseen"])
        reached += [(str(Path(p).resolve()), line) for p, line in found["sites"]]
    for path, first, last in _makers(root):
        if not any(p == path and first <= line <= last for p, line in reached):
            unseen.add(f"{Path(path).relative_to(root)}:{first} makes a command")
    for line in sorted(unseen):
        print(f"not seen: {line}")
    for line in sorted(faults):
        print(f"FINDING: {line}")
    print(
        f"command_guards: {len(faults)} findings, {len(unseen)} not seen, "
        f"{failed} apps not checked"
    )
    return 1 if faults or failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
