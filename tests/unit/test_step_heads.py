"""The whole order with Alembic's own bookkeeping (``scripts/step_heads.py``):
a planted fault of each kind is said, and no application has one. No database.
Written new, not run."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from dotmac_kernel.prerequisites import (
    PrerequisiteBinding,
    install_prerequisite_bindings,
    installed_bindings,
)

from alembic.config import Config
from alembic.script import ScriptDirectory
from scripts import step_heads
from scripts.every_step import APPLICATIONS


def _scripts(folder: Path, **steps: tuple[Any, Any, tuple[str, ...]]) -> Any:
    """Steps by name: what each follows, waits for, and asks the database for."""
    versions = folder / "versions"
    versions.mkdir()
    for name, (down, waits, asks) in steps.items():
        (versions / f"{name}.py").write_text(
            f"revision = {name!r}\ndown_revision = {down!r}\n"
            f"branch_labels = None\ndepends_on = {waits!r}\nREQUIRES = {asks!r}\n"
            "def upgrade(): raise AssertionError('no step is called')\n"
            "def downgrade(): raise AssertionError('no step is called')\n"
        )
    config = Config()
    config.set_main_option("script_location", str(folder))
    config.set_main_option("version_locations", str(versions))
    config.set_main_option("path_separator", "space")
    return ScriptDirectory.from_config(config)


#: As cu_0005 was: it waits for the third kernel step and the first, which the
#: third already follows; both lineages are joined at it.
_TWICE = {
    "k1": (None, None, ()),
    "k2": ("k1", None, ()),
    "m1": (None, None, ()),
    "m2": ("m1", ("k1", "k2"), ()),
}


def test_a_need_named_twice_breaks_the_upgrade_off(tmp_path: Path) -> None:
    """D-2606: run R0 ended after 50 steps with KeyError."""
    scripts = _scripts(tmp_path, **_TWICE)
    (broken,) = step_heads.broken_off(scripts)
    assert broken.startswith("m2: breaks off at 4 of 4: KeyError") and "'k1'" in broken
    assert step_heads.doubled(scripts) == ["m2: names what another need implies: k1"]


def test_it_is_said_also_where_another_head_hides_it(tmp_path: Path) -> None:
    """D-2607: from empty it goes well, on another database perhaps not."""
    scripts = _scripts(tmp_path, **_TWICE, z1=(None, ("k1",), ()))
    assert step_heads.broken_off(scripts) == []
    assert step_heads.doubled(scripts) == ["m2: names what another need implies: k1"]


def test_the_last_need_alone_is_right(tmp_path: Path) -> None:
    scripts = _scripts(tmp_path, **{**_TWICE, "m2": ("m1", ("k2",), ())})
    assert step_heads.faults(scripts) == []


@pytest.mark.parametrize(("waits", "found"), [(None, 1), (("k1",), 0)])
def test_what_a_step_asks_for_comes_before_it(
    waits: Any, found: int, tmp_path: Path
) -> None:
    """Naming fewer needs in depends_on may not lose one."""
    before = installed_bindings()
    try:
        install_prerequisite_bindings(
            (PrerequisiteBinding("tenant_settings.v1", "k1", "kernel"),)
        )
        scripts = _scripts(
            tmp_path,
            k1=(None, None, ()),
            m1=(None, waits, ("tenant_settings.v1",)),
        )
        assert len(step_heads.not_before(scripts)) == found
    finally:
        install_prerequisite_bindings(before)


@pytest.mark.parametrize("application", APPLICATIONS)
def test_no_application_breaks_off(application: str) -> None:
    assert step_heads.apart(application) == 0


def test_an_application_nobody_knows_is_not_judged() -> None:
    assert step_heads.main(["nobody's"]) == 2
