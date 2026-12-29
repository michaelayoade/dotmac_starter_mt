#!/usr/bin/env python3
# script-kind: developer-check
"""The whole order of the database steps, with Alembic's own bookkeeping.

    python -m scripts.step_heads [APPLICATION ...]     no name: every one

No database, and no step is called: Alembic's own order and its own keeper of
the heads (what stands in ``alembic_version``) are taken through an upgrade from
empty, for each application of ``every_step.APPLICATIONS``. Said:

- where the keeper breaks off, as ``alembic upgrade heads`` would;
- a step that names a need another of its needs already implies, and joins two
  real ones. Alembic then takes away a head that isn't there, unless some other
  head stands in the way. From empty it may go well; an upgrade of a database
  that has other steps may still break off, so it is refused either way;
- a step that asks the database for something (``REQUIRES``) no step before it
  gives.

Not seen: what a step does (``step_text``, ``every_step``), and the way back.
Exit 0: nothing found. 1: a fault. 2: it could not be judged.
"""

from __future__ import annotations

import importlib
import os
import subprocess  # nosec B404 - this file, no shell
import sys
from typing import Any

from scripts.every_step import APPLICATIONS, ROOT, _configured


class _Unwritten:
    """Where the keeper of the heads writes: nowhere."""

    as_sql = True

    def __init__(self) -> None:
        from sqlalchemy import Column, MetaData, String, Table

        self.impl = self
        self._version = Table(
            "alembic_version", MetaData(), Column("version_num", String(32))
        )

    def _exec(self, *_: Any, **__: Any) -> None:
        return None


def loaded(application: str) -> Any:
    """The application's steps, with its answers installed as alembic/env.py does."""
    from dotmac_kernel.planes import install_module_plane_selections
    from dotmac_kernel.prerequisites import install_prerequisite_bindings

    from alembic.script import ScriptDirectory

    config = _configured(application)
    named = config.get_main_option("dotmac_assembly") or "app.assembly"
    assembly = importlib.import_module(named).assembly
    install_prerequisite_bindings(assembly.prerequisite_bindings)
    install_module_plane_selections(
        config.attributes.get("module_plane_selections", assembly.module_planes)
    )
    return ScriptDirectory.from_config(config)


def broken_off(scripts: Any) -> list[str]:
    """An upgrade from empty, step by step, as Alembic keeps its heads."""
    from alembic.runtime.migration import HeadMaintainer

    context: Any = _Unwritten()
    kept = HeadMaintainer(context, ())
    steps = scripts._upgrade_revs("heads", ())
    for number, step in enumerate(steps, 1):
        try:
            kept.update_to_step(step)
        except Exception as error:  # whatever it is, the upgrade ends here
            what = f"{type(error).__name__}: {error}"
            name = step.revision.revision
            return [f"{name}: breaks off at {number} of {len(steps)}: {what}"]
    # a last step of its line that others wait for is no head of a database
    if other := kept.heads ^ set(scripts.revision_map._real_heads):
        return [f"the upgrade ends at other heads: {', '.join(sorted(other))}"]
    return []


def _before(scripts: Any, name: str) -> set[str]:
    """Every step that stands before this one, whatever the order."""
    own = scripts.revision_map
    found = own._get_ancestor_nodes(own.get_revisions((name,)), check=False)
    return {str(step.revision) for step in found} - {name}


def doubled(scripts: Any) -> list[str]:
    """Steps that join two and name a third that one of those implies."""
    said = []
    for step in scripts.walk_revisions():
        downs = set(step._normalized_down_revisions)
        implied = {n for d in downs for n in _before(scripts, d)} & downs
        if implied and len(downs - implied) > 1:
            names = ", ".join(sorted(implied))
            said.append(f"{step.revision}: names what another need implies: {names}")
    return sorted(said)


def not_before(scripts: Any) -> list[str]:
    """What a step asks the database for, and no step before it gives."""
    from dotmac_kernel.prerequisites import binding_map

    gives, said = binding_map(), []
    for step in scripts.walk_revisions():
        asked = getattr(step.module, "REQUIRES", ())
        if not asked:
            continue
        earlier = _before(scripts, step.revision)
        said += [
            f"{step.revision}: asks for {name}, given by {gives[name]}, not before it"
            for name in asked
            if name in gives and gives[name] not in earlier
        ]
    return sorted(said)


def faults(scripts: Any) -> list[str]:
    return [*broken_off(scripts), *doubled(scripts), *not_before(scripts)]


def apart(name: str) -> int:
    """One application in a process of its own, for what a module declares is its
    process's."""
    return subprocess.run(  # nosec B603 - this file
        [sys.executable, "-m", "scripts.step_heads", name],
        cwd=ROOT,
        env=os.environ,
        check=False,
    ).returncode


def main(argv: list[str]) -> int:
    names = argv or list(APPLICATIONS)
    if unknown := sorted(set(names) - set(APPLICATIONS)):
        print(f"no such application: {', '.join(unknown)}; {', '.join(APPLICATIONS)}")
        return 2
    if len(names) > 1:
        ended = [apart(name) for name in names]
        return 2 if set(ended) - {0, 1} else max(ended)
    (name,) = names
    scripts = loaded(name)
    count = sum(1 for _ in scripts.walk_revisions())
    found = faults(scripts)
    for line in found:
        print(f"  {line}")
    print(f"{name}: {count} steps, {len(found)} faults")
    return 1 if found else 2 if not count else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
