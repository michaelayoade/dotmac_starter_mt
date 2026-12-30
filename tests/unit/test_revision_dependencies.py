"""What a released revision waits for never changes.

Alembic counts everything a recorded revision waits for as applied, so a binding
that moves makes existing databases skip migrations. ``app/revision_dependencies
.json`` is this assembly's record. A new revision adds its line; a line of a
revision that is in a released set is never changed.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from dotmac_kernel.migrations.revisions import (
    moved_dependencies,
    revision_dependencies,
)
from dotmac_kernel.planes import (
    install_module_plane_selections,
    installed_module_plane_selections,
)
from dotmac_kernel.prerequisites import (
    OUTBOX_RELAY_V1,
    PrerequisiteBinding,
    install_prerequisite_bindings,
    installed_bindings,
)

from alembic.config import Config
from alembic.script import ScriptDirectory
from app.assembly import assembly
from app.migration_bindings import ASSEMBLY_PREREQUISITE_BINDINGS

ROOT = Path(__file__).resolve().parents[2]
RECORD = json.loads((ROOT / "app/revision_dependencies.json").read_text())


@pytest.fixture
def scripts_with() -> Iterator[Callable[..., ScriptDirectory]]:
    before = installed_bindings(), installed_module_plane_selections()

    def build(bindings: Any = ASSEMBLY_PREREQUISITE_BINDINGS) -> ScriptDirectory:
        install_prerequisite_bindings(bindings)
        install_module_plane_selections(assembly.module_planes)
        return ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini")))

    yield build
    install_prerequisite_bindings(before[0])
    install_module_plane_selections(before[1])


def _relay_at(revision: str) -> tuple[PrerequisiteBinding, ...]:
    return tuple(
        PrerequisiteBinding(
            prerequisite=binding.prerequisite,
            provider_revision=revision,
            provider_owner=binding.provider_owner,
        )
        if binding.prerequisite == OUTBOX_RELAY_V1.name
        else binding
        for binding in ASSEMBLY_PREREQUISITE_BINDINGS
    )


def test_no_revision_waits_for_something_else_than_recorded(scripts_with) -> None:
    problems = moved_dependencies(scripts_with(), RECORD)
    assert not problems, "\n".join(problems)


def test_a_moved_binding_is_named(scripts_with) -> None:
    scripts = scripts_with(_relay_at("0045_platform_typed_claim"))
    problems = moved_dependencies(scripts, RECORD)
    assert problems
    assert all(
        "0037_definer_search_path_pg_temp" in line
        and "0045_platform_typed_claim" in line
        for line in problems
    )


def test_a_new_and_a_missing_revision_are_named(scripts_with) -> None:
    scripts = scripts_with()
    record = revision_dependencies(scripts)
    new, waited = next(iter(record.items()))
    record = {k: v for k, v in record.items() if k != new} | {"zz_0001_gone": ("a",)}
    assert moved_dependencies(scripts, record) == sorted(
        [
            f"{new}: waits for {', '.join(waited)} and is not in the record",
            "zz_0001_gone: recorded, but not composed here",
        ]
    )


def test_a_moved_binding_would_skip_a_migration(scripts_with) -> None:
    """The fault itself, for a database that holds one requiring revision."""
    newest = "0045_platform_typed_claim"
    held = next(
        revision
        for revision, given in RECORD.items()
        if "0037_definer_search_path_pg_temp" in given and newest not in given
    )

    def left_to_run(relay: str) -> set[str]:
        steps = scripts_with(_relay_at(relay))._upgrade_revs("heads", (held,))
        return {step.revision.revision for step in steps}

    assert newest in left_to_run("0037_definer_search_path_pg_temp")
    assert newest not in left_to_run(newest)
