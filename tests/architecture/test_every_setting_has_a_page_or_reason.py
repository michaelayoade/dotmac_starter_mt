"""No setting disappears because a screen was removed.

Every registered setting has a settings-page field, or a declared reason (person
choice or system) on its owner's manifest. The reference assembly plus the
modules the Sub v2 app composes are checked together. The remainder is a
two-directional ratchet: it may only shrink, and a row that gets a page or a
reason must be removed from it.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from dotmac_brand_profiles import module as brand_profiles
from dotmac_customers import module as customers
from dotmac_kernel.settings_pages import undeclared_settings
from dotmac_kernel.settings_resolver import all_specs
from dotmac_kernel.wording import WordingRegistry, register_wording_specs
from dotmac_settings_admin import module as settings_admin
from dotmac_staff_workspace import module as staff_workspace
from dotmac_ticketing import module as ticketing

from app.assembly import assembly

#: Owners that still owe a page or a reason: none. It may only stay empty.
BASELINE: list[tuple[str, str]] = []


def _undeclared() -> list[tuple[str, str]]:
    manifests = [m for m in assembly.modules if hasattr(m, "code")]
    have = {m.code for m in manifests}
    for extra in (
        brand_profiles,
        customers,
        settings_admin,
        staff_workspace,
        ticketing,
    ):
        if extra.code not in have:
            manifests.append(extra)
    register_wording_specs(WordingRegistry.from_manifests(manifests))
    registered = {(str(s.domain), s.key) for s in all_specs()}
    return undeclared_settings(manifests, registered)


_PROBE = """
import sys
sys.path.insert(0, "tests/architecture")
from test_every_setting_has_a_page_or_reason import _undeclared
print(";".join(f"{owner} {key}" for owner, key in _undeclared()))
"""


def _undeclared_in_a_new_process() -> list[tuple[str, str]]:
    """The registry is process-wide: specs another test registered belong to
    modules these manifests do not compose, and must not decide the result."""
    done = subprocess.run(  # noqa: S603 -- this interpreter, fixed script
        [sys.executable, "-c", _PROBE],
        cwd=Path(__file__).resolve().parents[2],
        env=os.environ | {"PYTHONPATH": os.pathsep.join(sys.path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-4000:]
    lines = done.stdout.splitlines()
    rows = lines[-1].split(";") if lines and lines[-1] else []
    return [(row.split(" ", 1)[0], row.split(" ", 1)[1]) for row in rows]


def test_every_registered_setting_has_a_page_or_a_declared_reason() -> None:
    assert _undeclared_in_a_new_process() == sorted(BASELINE), (
        "a registered setting has neither a settings page nor a declared reason "
        "(person choice or system); declare it on its owner's manifest, or lower "
        "BASELINE if one was fixed"
    )


#: Settings a person can change but whose page is not built yet ("page_owed").
#: Nothing is owed now (the Words page covers the wording rows); it stays empty.
PAGE_OWED: set[tuple[str, str]] = set()


def test_the_page_owed_list_only_shrinks() -> None:
    manifests = [m for m in assembly.modules if hasattr(m, "code")]
    for extra in (
        brand_profiles,
        customers,
        settings_admin,
        staff_workspace,
        ticketing,
    ):
        if extra.code not in {m.code for m in manifests}:
            manifests.append(extra)
    owed = {
        e.ref
        for m in manifests
        for e in getattr(m, "settings_exempt", ())
        if e.reason == "page_owed"
    }
    assert owed <= PAGE_OWED, f"a new page_owed row: {sorted(owed - PAGE_OWED)}"
