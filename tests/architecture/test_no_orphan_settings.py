"""Every registered setting must have a behavior consumer ("no dead controls").

Adapted from `dotmac_sub:tests/architecture/test_no_orphan_settings.py`,
simplified for this app's much smaller spec registry: instead of a `SETTINGS_SPECS`
module-level list, specs register themselves into `dotmac_kernel.settings_resolver`
(`register_specs`, called by `dotmac_settings_admin/specs.py` at import time) —
see that module's docstring for why the registry mechanism lives in core while
the declarations live in the feature.

A registered setting a tenant admin can edit via `PUT /settings/{domain}/{key}`
but that no runtime code ever reads does nothing — the control is dead. This
test fails the build when a spec's `key` has no reference anywhere under
`app/` outside the settings feature package and the resolver module itself. A
"reference" is the key appearing as a quoted string literal — e.g. a
`resolve_value(..., "key")` call — which is a necessary (not sufficient, but
reliable) condition for the setting to affect behavior.

`_ALLOWED_ORPHAN_SETTINGS` starts EMPTY per this task's contract and may only
ever shrink: a newly-registered key with no reader must fail the build
immediately rather than accumulate here. The entry below is a known,
scoped exception carried forward explicitly by name in the task briefs that
introduced it — not a general escape hatch.
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys

from dotmac_kernel.settings_resolver import all_specs

# Import for the side effect: registers custom_fields/max_per_entity,
# the kernel's audit settings into the registry this test reads.
from dotmac_settings_admin import specs as _settings_spec  # noqa: F401

# The settings-admin package declares/seeds/serves every key of its own specs; its
# `specs.py` is the declaration site and is excluded from the reader corpus (a key
# trivially appears in its own spec), exactly as the old feature's `spec.py` was.
_EXCLUDED_DIR_PREFIX = "app/features/settings/"
# The resolver module's own docstrings/tests-support code reference keys in
# prose/comments while implementing the mechanism, not consuming a value —
# excluded for the same reason. It moved to the kernel package in the
# kernel-boundary split; kernel modules (display, branding) are legitimate
# spec CONSUMERS, so the corpus scans the kernel too (see `_reader_corpus`).
_EXCLUDED_FILE = "dotmac_kernel/settings_resolver.py"
_EXCLUDED_FILES = {
    _EXCLUDED_FILE,
    "dotmac_template_studio/settings.py",
    "dotmac_settings_admin/specs.py",
}

# Burn-down allowlist — do NOT add to this without a task/plan reference in
# the comment; a new orphan should get a real consumer instead. EMPTY.
_ALLOWED_ORPHAN_SETTINGS: set[str] = set()


def _repo_root() -> pathlib.Path:
    # tests/architecture/<this file> -> repo root
    return pathlib.Path(__file__).resolve().parents[2]


def _is_excluded(rel_path: str) -> bool:
    return rel_path in _EXCLUDED_FILES or rel_path.startswith(_EXCLUDED_DIR_PREFIX)


def _reader_corpus(root: pathlib.Path) -> str:
    # (scan_dir, rel_prefix) — the assembly and the kernel package. Both hold
    # legitimate spec consumers (features under app/; display + branding under
    # the kernel), so a spec is only an orphan if NEITHER reads it.
    trees = (
        (root / "app", "app"),
        (root / "packages/dotmac-kernel/src/dotmac_kernel", "dotmac_kernel"),
        # An installed module's own readers (template-studio declares a setting
        # and reads it in its service/web). Its `settings.py` is the declaration
        # site, excluded below exactly as the settings feature is.
        (
            root / "packages/dotmac-template-studio/src/dotmac_template_studio",
            "dotmac_template_studio",
        ),
        # Settings-admin reads its own policy/profile keys in `service.py`; the
        # declaration site `specs.py` is excluded above.
        (
            root / "packages/dotmac-settings-admin/src/dotmac_settings_admin",
            "dotmac_settings_admin",
        ),
    )
    chunks: list[str] = []
    for scan_dir, prefix in trees:
        for path in scan_dir.rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            rel = f"{prefix}/" + str(path.relative_to(scan_dir)).replace("\\", "/")
            if _is_excluded(rel):
                continue
            try:
                chunks.append(path.read_text(encoding="utf-8"))
            except OSError:
                continue
    return "\n".join(chunks)


# A module-owned spec is read through the typed `resolve(db, SPEC)` path, which
# has no quoted key literal for the scan below to find (`resolve_value` by key is
# a frozen facility, see test_facility_prerequisites). For those, the reader is
# the spec's constant referenced in the module's own source outside its
# declaring `settings.py` (excluded from the corpus above).
_MODULE_SPEC_CONSTANTS = {"require_separate_publisher": "REQUIRE_SEPARATE_PUBLISHER"}


def _find_orphans() -> set[str]:
    corpus = _reader_corpus(_repo_root())
    # The kernel `wording` domain holds one row per module's words and per list's
    # values and columns. They are read by a derived key (`words_key(module)`),
    # never a literal, by `dotmac_kernel.wording` for every one of them.
    keys = {spec.key for spec in all_specs() if str(spec.domain) != "wording"}
    return {
        key
        for key in keys
        if f'"{key}"' not in corpus
        and f"'{key}'" not in corpus
        and _MODULE_SPEC_CONSTANTS.get(key, "\0") not in corpus
    }


def _orphans_in_a_new_process() -> set[str]:
    """The registry is process-wide: specs another test registered belong to
    modules this scan does not read, and must not decide the result."""
    done = subprocess.run(  # noqa: S603 -- this interpreter, fixed script
        [sys.executable, "-c", _PROBE],
        cwd=_repo_root(),
        env=os.environ | {"PYTHONPATH": os.pathsep.join(sys.path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-4000:]
    return set(done.stdout.splitlines()[-1].split()[1:])


_PROBE = """
import sys
sys.path.insert(0, "tests/architecture")
from test_no_orphan_settings import _find_orphans
print("orphans", *sorted(_find_orphans()))
"""


def test_no_new_orphan_settings() -> None:
    orphans = _orphans_in_a_new_process()
    new_orphans = orphans - _ALLOWED_ORPHAN_SETTINGS
    assert not new_orphans, (
        "Registered setting(s) with no reader (dead control): "
        f"{sorted(new_orphans)}. Either read the value somewhere (as a "
        "quoted literal) outside dotmac_settings_admin/specs.py and "
        "dotmac_kernel/settings_resolver.py so it changes real behavior, or drop "
        "it from the spec registry. Do not add to _ALLOWED_ORPHAN_SETTINGS."
    )


def test_allowed_orphan_list_is_accurate() -> None:
    # Shrink-only companion: once an allowlisted key is wired (or removed
    # from the registry), it must be deleted from the allowlist so the list
    # trends toward empty instead of accumulating stale exceptions.
    orphans = _find_orphans()
    stale = _ALLOWED_ORPHAN_SETTINGS - orphans
    assert not stale, (
        "These keys are no longer orphaned (a consumer was wired) — delete "
        f"them from _ALLOWED_ORPHAN_SETTINGS: {sorted(stale)}"
    )
