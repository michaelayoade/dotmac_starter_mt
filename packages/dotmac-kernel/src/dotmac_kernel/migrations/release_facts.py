"""The order of an application's versions, for its image.

    python -m dotmac_kernel.migrations.release_facts app/erp/alembic.ini

prints one JSON object: every revision, what it comes after, and whether the
previous version of the application can still run once it is applied. The server
decides an open or a closed deploy by that. `dotmac-deploy image-facts` asks for
it while an image is built; no database is needed.

A step says it of itself, in its file, and only where it is true:

    previous_version_can_run = True

A step that says nothing means no.
"""

from __future__ import annotations

import importlib
import json
import sys
from collections.abc import Mapping, Sequence
from typing import Any

MARK = "previous_version_can_run"
SCHEMA = "dotmac.release.v1"


def _names(given: str | Sequence[str] | None) -> tuple[str, ...]:
    if not given:
        return ()
    return (given,) if isinstance(given, str) else tuple(given)


def release_facts(scripts: Any) -> dict[str, Any]:
    """Of an Alembic ``ScriptDirectory``. What a step waits for in another
    lineage counts as what it comes after: the database drops that one's row."""
    revisions: dict[str, Mapping[str, object]] = {}
    for script in scripts.walk_revisions():
        waits = {
            found.revision
            for name in _names(script.dependencies)
            for found in scripts.get_revisions(name)
        }
        said = getattr(script.module, MARK, False)
        if not isinstance(said, bool):
            raise ValueError(f"{script.revision}: {MARK} is True or False")
        revisions[script.revision] = {
            "after": sorted({*_names(script.down_revision), *waits}),
            MARK: said,
        }
    return {
        "schema": SCHEMA,
        "revisions": dict(sorted(revisions.items())),
        "trial_companions": [],
    }


def scripts_of(ini: str) -> Any:
    """The steps of the application ``ini`` names (``dotmac_assembly``), with its
    choices installed first, as `alembic/env.py` does."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from dotmac_kernel.planes import install_module_plane_selections
    from dotmac_kernel.prerequisites import (
        install_prerequisite_bindings,
        refuse_no_bindings,
        refuse_unbound_partners,
    )

    config = Config(ini)
    named = config.get_main_option("dotmac_assembly")
    if not named:
        raise ValueError(f"{ini} names no dotmac_assembly")
    assembly = importlib.import_module(named).assembly
    install_prerequisite_bindings(assembly.prerequisite_bindings)
    install_module_plane_selections(assembly.module_planes)
    refuse_no_bindings(assembly.modules)
    scripts = ScriptDirectory.from_config(config)
    scripts.get_heads()  # loads the steps, so that each has asked
    refuse_unbound_partners(assembly.modules)
    return scripts


def main(argv: Sequence[str]) -> int:
    if len(argv) != 1:
        print("usage: release_facts ALEMBIC_INI", file=sys.stderr)
        return 2
    print(json.dumps(release_facts(scripts_of(argv[0])), sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover - process entry point
    sys.exit(main(sys.argv[1:]))


__all__ = ["MARK", "release_facts", "scripts_of"]
