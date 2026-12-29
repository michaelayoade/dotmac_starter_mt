"""`conflict_savepoint` is reached through its engine-free public owner —
scoped to what `app/assembly.py` actually composes, with the rest tracked as
a two-directional ratchet.

`dotmac_kernel.db` re-exports `conflict_savepoint` for backward
compatibility, but that module builds the reference assembly's engines
eagerly at import (`DatabaseRuntime.from_urls(...)` at module scope). Because
`app/assembly.py` constructs its `ProductAssemblySpec` at module level,
`load_manifests(FEATURE_MODULES)` imports every registered feature's
`service.py` the instant `app.assembly` is imported — well before
`create_app` runs. A module-scope `from dotmac_kernel.db import
conflict_savepoint` anywhere in that reachable graph fires the eager engine
construction early enough to defeat a `require_database_runtime=True` probe
checking the reference runtime is reachable.

`FEATURE_MODULES` (`app/features/__init__.py`) names zero `dotmac_` packages
— only `app/features/*` modules. That means the STRICT, zero-tolerance guard
below is scoped to `app/`: that is the entire reachable set a bare `import
app.assembly` walks. The 41 installable packages under `packages/` sit
outside that reachable graph; migrating their `src/` would make published,
tagged distributions ship bytes differing from their tags for an import-source
change that does not touch Starter's own composition. **This file (and the
predecessor PR, #678) closes Starter's eager-import chain — it is NOT a
fleet-wide migration of every package's `conflict_savepoint` import, and a
steady or shrinking package-backlog total must not be read as one.** Each
package's own migration is tracked instead as a two-directional ratchet
against `conflict_savepoint_package_backlog_baseline.json`. Its retirement
condition follows the distribution's declared publication state: a package
already published at its declared version must first allocate a successor or enter
the complete PEP 440 local-development state; a tagless declared-unpublished
package can take the repair without inventing another version transition; and
a real successor already in flight may carry the repair only as part of the
same coherent release. That prevents an import-only repair from silently
changing bytes that a published version already names, without inventing a
standalone `+dev` marker or publication-ledger row for a tagless package.

`dotmac_kernel.transactions` explicitly exports `conflict_savepoint` and its
guarded lifecycle protocol from the internal `dotmac_kernel._transactions`.
It is the engine-free public
owner and the one sanctioned import source regardless of scope (see hard rule
9 in `AGENTS.md` and `tests/architecture/test_no_feature_rollback.py`). Every
scan below is source-derived — an AST sweep, not a hardcoded file list — so a
new or changed file is caught without anyone remembering to update a list.

`dotmac_kernel/db.py` itself is exempt from both the strict guard and the
backlog scan: it is the module that DEFINES the compatibility re-export
(`from dotmac_kernel._transactions import conflict_savepoint`), not a caller
reaching for it through `dotmac_kernel.db`.

**Any use, not one spelling (kernel a113).** From a113 a strictly bound app can
import `dotmac_kernel.db` and still get `conflict_savepoint`, but every other
name there refuses, so a package that reaches for `get_db`, `engine` or the
sessions through it breaks in exactly the apps this guard protects. The scan
therefore flags ANY use of `dotmac_kernel.db` in code: `from dotmac_kernel.db
import <anything>`, `import dotmac_kernel.db`, `from dotmac_kernel import db`,
a `dotmac_kernel.db` attribute reference, and `import_module("dotmac_kernel.
db")`/`__import__(...)` with that literal. The recorded total is held under a
FIXED CEILING (`PACKAGE_USE_CEILING`) written in this file: the baseline can
only be regenerated at or below it, so a rise needs a visible hand edit here,
in review, and never a quiet regeneration. The ceiling only goes down.
`session_runtime.resolve_database_runtime` keeps the one sanctioned kernel
use (its unbound reference fallback), pinned at exactly one site.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BASELINE_PATH = (
    Path(__file__).parent / "conflict_savepoint_package_backlog_baseline.json"
)

# These phrases occur in two independently useful artifacts: this module's
# scope/retirement prose and the generated baseline a reader may inspect on
# its own. Keep the assertion below anchored here rather than letting the
# generator's text validate only itself.
RETIREMENT_DOCTRINE_ANCHORS = (
    "already published at its declared version must first allocate a successor "
    "or enter "
    "the complete PEP 440 local-development state",
    "tagless declared-unpublished package can take the repair without inventing "
    "another version transition",
    "a real successor already in flight may carry the repair only as part of the "
    "same coherent release",
)

#: The one file allowed to import `conflict_savepoint` from
#: `dotmac_kernel._transactions` under the `dotmac_kernel.db` name — it is the
#: module defining that compatibility re-export, not a caller of it.
DEFINING_MODULE = (
    PROJECT_ROOT / "packages" / "dotmac-kernel" / "src" / "dotmac_kernel" / "db.py"
)


#: The kernel's own one use of the module: the unbound reference fallback in
#: `resolve_database_runtime` (`from dotmac_kernel.db import runtime`, reached
#: only when NO runtime is bound). It is the owner path, not a caller; pinned to
#: exactly one site by `test_the_one_sanctioned_kernel_use_is_exactly_one_site`.
SANCTIONED_KERNEL_USE = (
    PROJECT_ROOT
    / "packages"
    / "dotmac-kernel"
    / "src"
    / "dotmac_kernel"
    / "session_runtime.py"
)

#: Fixed ceiling on the number of `dotmac_kernel.db` use sites under
#: `packages/`. It can only go DOWN: lower it in the same change that lowers
#: the baseline. Raising it is the visible hand edit that review must see; the
#: baseline generator refuses to write a total above it.
PACKAGE_USE_CEILING = 81

_DB_MODULE = "dotmac_kernel.db"


def _is_db_module(name: str | None) -> bool:
    return name is not None and (
        name == _DB_MODULE or name.startswith(_DB_MODULE + ".")
    )


def _str_const(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _use_sites(tree: ast.AST) -> list[int]:
    """Line numbers of every statically visible use of `dotmac_kernel.db`.

    Source-derived, never text-derived: a comment or docstring naming the
    module is not a use. Kinds: `from dotmac_kernel.db import X`,
    `import dotmac_kernel.db`, `from dotmac_kernel import db`, a
    `dotmac_kernel.db` attribute chain (also through `import dotmac_kernel as
    k; k.db`), `import_module(...)`/`__import__(...)` called with that
    literal (positionally or as `name=`, under any local alias of
    `import_module`, and the relative form `import_module(".db",
    "dotmac_kernel")`), and `sys.modules["dotmac_kernel.db"]`.

    NOT seen, by construction: a module name assembled at run time. That is a
    stated gap of an AST guard, not a claim of coverage.
    """
    package_aliases = {"dotmac_kernel"}
    importers = {"import_module", "__import__"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "dotmac_kernel" and alias.asname:
                    package_aliases.add(alias.asname)
        elif isinstance(node, ast.ImportFrom) and node.module == "importlib":
            for alias in node.names:
                if alias.name == "import_module":
                    importers.add(alias.asname or alias.name)

    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if _is_db_module(node.module) or (
                node.module == "dotmac_kernel"
                and node.level == 0
                and any(alias.name == "db" for alias in node.names)
            ):
                lines.append(node.lineno)
        elif isinstance(node, ast.Import):
            if any(_is_db_module(alias.name) for alias in node.names):
                lines.append(node.lineno)
        elif isinstance(node, ast.Attribute):
            if (
                node.attr == "db"
                and isinstance(node.value, ast.Name)
                and node.value.id in package_aliases
            ):
                lines.append(node.lineno)
        elif isinstance(node, ast.Subscript):
            if _is_db_module(_str_const(node.slice)):
                lines.append(node.lineno)
        elif isinstance(node, ast.Call):
            func = node.func
            called = (
                func.id
                if isinstance(func, ast.Name)
                else func.attr
                if isinstance(func, ast.Attribute)
                else None
            )
            if called not in importers:
                continue
            first = node.args[0] if node.args else None
            for keyword in node.keywords:
                if keyword.arg == "name":
                    first = keyword.value
            target = _str_const(first)
            package = _str_const(node.args[1]) if len(node.args) > 1 else None
            for keyword in node.keywords:
                if keyword.arg == "package":
                    package = _str_const(keyword.value)
            if _is_db_module(target) or (
                target == ".db" and package == "dotmac_kernel"
            ):
                lines.append(node.lineno)
    return sorted(lines)


def find_db_uses(root: Path, *, exempt_sanctioned: bool = True) -> list[str]:
    """Return `path:lineno` for every use of `dotmac_kernel.db` under `root`.

    Deliberately AST-based. The defining module (`db.py`) and, unless asked
    otherwise, the kernel's one sanctioned owner use are skipped.
    """
    violations: list[str] = []
    for path in sorted(root.rglob("*.py")):
        resolved = path.resolve()
        if resolved == DEFINING_MODULE.resolve():
            continue
        if exempt_sanctioned and resolved == SANCTIONED_KERNEL_USE.resolve():
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError:
            continue
        try:
            display = path.relative_to(PROJECT_ROOT)
        except ValueError:
            display = path
        violations.extend(f"{display}:{lineno}" for lineno in _use_sites(tree))
    return violations


def test_no_conflict_savepoint_import_via_the_eager_db_module_in_app() -> None:
    """Strict, zero-tolerance: `app/` is the entire graph `app.assembly`'s
    module-level `load_manifests(FEATURE_MODULES)` actually reaches, so
    nothing here gets a backlog allowance."""
    violations = find_db_uses(PROJECT_ROOT / "app")
    assert not violations, (
        "conflict_savepoint must be imported from dotmac_kernel.transactions "
        "(the engine-free public owner), and nothing else in app/ may use "
        "dotmac_kernel.db at all (it builds engines eagerly at import, and in "
        "a strictly bound app serves only conflict_savepoint) — app/ is on "
        "app.assembly's "
        "module-level import graph, so there is no backlog allowance here:\n"
        + "\n".join(violations)
    )


# ---------------------------------------------------------------------------
# Package backlog: two-directional ratchet, not a strict gate.
#
# app/assembly.py's load_manifests(FEATURE_MODULES) does not reach any
# dotmac_ package, so a package importing conflict_savepoint from
# dotmac_kernel.db does not defeat Starter's own require_database_runtime
# probe. It is still debt (a product that installs the package and imports
# it eagerly inherits the same eager-engine problem) — tracked site-by-site
# rather than migrated here.
# ---------------------------------------------------------------------------


def scan_package_backlog() -> dict[str, int]:
    """`{relative_path: site_count}` for every `packages/` file still
    importing `conflict_savepoint` from `dotmac_kernel.db`. Counting sites
    (not just listing filenames) means a file gaining a SECOND forbidden
    import is visible as a count change, not hidden behind an unchanged
    filename.
    """
    counts: dict[str, int] = {}
    for violation in find_db_uses(PROJECT_ROOT / "packages"):
        path = violation.rsplit(":", 1)[0]
        counts[path] = counts.get(path, 0) + 1
    return counts


def load_package_backlog_baseline() -> dict[str, object]:
    return json.loads(BASELINE_PATH.read_text(encoding="utf-8"))


def _describe_drift(live: dict[str, int], recorded: dict[str, int]) -> list[str]:
    problems: list[str] = []
    for name in sorted(set(live) | set(recorded)):
        here, there = live.get(name, 0), recorded.get(name, 0)
        if here > there:
            problems.append(f"{name}: rose {there} -> {here} (new forbidden import)")
        elif here < there:
            problems.append(f"{name}: fell {there} -> {here} (lower the baseline)")
    return problems


def test_package_backlog_matches_the_frozen_ratchet() -> None:
    """Two-directional: fails if any package's site count rises (a NEW
    reach into the eager module) or falls (a package migrated without the
    baseline being regenerated in the same change) — see the module
    docstring for the retirement condition and the explicit scope statement
    this ratchet is NOT a completed fleet-wide migration.
    """
    recorded = load_package_backlog_baseline()["files"]
    assert isinstance(recorded, dict)
    problems = _describe_drift(scan_package_backlog(), recorded)
    assert not problems, (
        "the conflict_savepoint package backlog drifted from its frozen "
        "baseline (tests/architecture/conflict_savepoint_package_backlog_"
        "baseline.json):\n"
        + "\n".join(f"  {line}" for line in problems)
        + "\n\nA package migrates its own imports to "
        "dotmac_kernel.transactions.conflict_savepoint when its cutover "
        "requires it, then lowers this baseline in that same change. A "
        "published package must allocate a successor or enter the complete "
        "local-development state; a tagless declared-unpublished package "
        "needs no invented version transition. Regenerate with "
        "generate_package_backlog_baseline() in this module."
    )


def test_package_use_ceiling_equals_the_recorded_total() -> None:
    """The ceiling is a literal in THIS file and must EQUAL the recorded total.

    Equality (not `<=`) is what makes it only go down: a change that lowers the
    baseline (a module migrates its import) must lower this number in the same
    diff, and one that raises the baseline cannot pass without a visible hand
    edit here. A merge that lowers the baseline alone, or this constant alone,
    fails until the other follows, so whichever lands later edits both."""
    live_total = sum(scan_package_backlog().values())
    recorded_total = load_package_backlog_baseline()["total"]
    assert live_total <= PACKAGE_USE_CEILING, (
        f"dotmac_kernel.db use sites under packages/ rose to {live_total}, "
        f"above the fixed ceiling {PACKAGE_USE_CEILING}. A strictly bound app "
        "serves only conflict_savepoint from that module; new code uses "
        "dotmac_kernel.transactions or resolve_database_runtime(). The "
        "ceiling only goes down."
    )
    assert recorded_total == PACKAGE_USE_CEILING, (
        f"the recorded baseline total {recorded_total} differs from the fixed "
        f"ceiling {PACKAGE_USE_CEILING}: lower PACKAGE_USE_CEILING together "
        "with the baseline (never raise it to match a regenerated baseline)"
    )


def test_the_one_sanctioned_kernel_use_is_exactly_that_one_site() -> None:
    """The kernel's own reference fallback is exempt from the sweep, so its
    exemption is pinned to WHICH use it is: exactly one, `from dotmac_kernel.db
    import runtime`, inside `resolve_database_runtime`. A second use, or a
    different one, in that file would otherwise hide behind the exemption."""
    tree = ast.parse(SANCTIONED_KERNEL_USE.read_text(encoding="utf-8"))
    lines = _use_sites(tree)
    assert len(lines) == 1, (
        "session_runtime.py must hold exactly one use of dotmac_kernel.db "
        f"(the unbound reference fallback in resolve_database_runtime); "
        f"found lines {lines}"
    )
    owners = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "resolve_database_runtime"
    ]
    assert len(owners) == 1
    inside = [
        node
        for node in ast.walk(owners[0])
        if isinstance(node, ast.ImportFrom)
        and node.module == "dotmac_kernel.db"
        and [alias.name for alias in node.names] == ["runtime"]
        and node.lineno == lines[0]
    ]
    assert inside, "the sanctioned use is not `runtime` inside the resolver"


def test_package_backlog_baseline_total_agrees_with_its_entries() -> None:
    baseline = load_package_backlog_baseline()
    recorded: dict[str, int] = baseline["files"]  # type: ignore[assignment]
    assert baseline["total"] == sum(recorded.values()), (
        "baseline 'total' does not equal the sum of its entries; regenerate "
        "with generate_package_backlog_baseline() rather than editing it by "
        "hand"
    )


def test_dotmac_files_carries_no_conflict_savepoint_backlog() -> None:
    """`dotmac-files` repaired its one recorded backlog site
    (`fix/files-engine-free-conflict-savepoint`): the package must have zero
    remaining `from dotmac_kernel.db import conflict_savepoint` sites, and the
    frozen baseline must no longer carry a `dotmac_files` entry.

    Stated explicitly for this one package, rather than relying only on the
    generic two-directional ratchet above: that ratchet passes as long as the
    live scan agrees with the baseline for every package it currently lists,
    which would equally pass if this package's row and its site had both
    simply never been touched. This test pins the actual, named outcome for
    `dotmac-files` regardless of what any other package's backlog looks like.
    """
    live = find_db_uses(PROJECT_ROOT / "packages" / "dotmac-files")
    assert not live, (
        "dotmac-files still imports conflict_savepoint from the eager "
        f"dotmac_kernel.db module: {live}"
    )
    baseline_files = load_package_backlog_baseline()["files"]
    stale = [
        path
        for path in baseline_files
        if "dotmac_files" in path or "dotmac-files" in path
    ]
    assert not stale, (
        "the frozen backlog baseline still carries a dotmac-files entry "
        f"after its one site was migrated to dotmac_kernel.transactions: {stale}"
    )


def test_package_backlog_baseline_states_the_narrowed_scope() -> None:
    """The generated baseline and independently authored module prose must
    state the same retirement doctrine; checking only the generator would let
    a misleading baseline pass by agreeing with itself."""
    comment = str(load_package_backlog_baseline()["_comment"])
    prose = " ".join((__doc__ or "").split())
    assert "does not migrate it" in comment
    assert "not fleet-wide" in comment
    for anchor in RETIREMENT_DOCTRINE_ANCHORS:
        assert anchor in prose, f"module prose lost retirement doctrine: {anchor!r}"
        assert (
            anchor in comment
        ), f"generated baseline lost retirement doctrine: {anchor!r}"


def generate_package_backlog_baseline() -> None:
    """Regenerate the frozen baseline from the live tree. Not a test — call
    this (e.g. from a `python -c` one-liner) after a package's imports
    genuinely change, then review the diff."""
    counts = scan_package_backlog()
    if sum(counts.values()) > PACKAGE_USE_CEILING:
        raise AssertionError(
            f"refusing to record {sum(counts.values())} sites above the "
            f"fixed ceiling {PACKAGE_USE_CEILING}; raising the ceiling is a "
            "hand edit to PACKAGE_USE_CEILING in this file, made visibly"
        )
    data = {
        "_comment": (
            "Frozen backlog of conflict_savepoint imports still reaching the "
            "eager dotmac_kernel.db module, package by package, site by site. "
            "#678 closes the eager-import chain app/assembly.py's "
            "load_manifests(FEATURE_MODULES) actually reaches -- the five "
            "app/features/*/service.py imports. FEATURE_MODULES names zero "
            "dotmac_ packages, so this backlog is NOT part of that chain and "
            "#678 does not migrate it. #678 closes Starter's eager-import "
            "chain, not fleet-wide package debt -- do not read a shrinking or "
            "steady total here as a completed migration. Retirement "
            "condition: migrate a package's imports to "
            "dotmac_kernel.transactions.conflict_savepoint when its cutover "
            "requires it. A package already published at its declared "
            "version must first allocate a successor or enter the complete "
            "PEP 440 local-development state; a tagless declared-unpublished "
            "package can take the repair without inventing another version "
            "transition; a real successor already in flight may carry the "
            "repair only as part of the same coherent release. "
            "Two-directional ratchet: fails if a file's count rises OR falls "
            "without this baseline being regenerated in the same change. "
            "Regenerate with "
            "generate_package_backlog_baseline() in this module; do not "
            "hand-edit."
        ),
        "total": sum(counts.values()),
        "files": counts,
    }
    BASELINE_PATH.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Sensitivity proof, shared by both the strict app/ guard and the backlog
# scanner — both are built on find_db_uses.
# ---------------------------------------------------------------------------


def test_guard_bites_a_planted_forbidden_import(tmp_path: Path) -> None:
    """Sensitivity plant: an actual forbidden import is named as a violation."""
    planted = tmp_path / "planted_offender.py"
    planted.write_text(
        "from dotmac_kernel.db import conflict_savepoint\n\n"
        "def use(db):\n"
        "    with conflict_savepoint(db):\n"
        "        db.flush()\n",
        encoding="utf-8",
    )
    violations = find_db_uses(tmp_path)
    assert violations == [f"{planted}:1"]


def test_guard_does_not_bite_a_near_miss_comment_or_correct_import(
    tmp_path: Path,
) -> None:
    """Near miss: a comment/docstring naming the forbidden spelling, plus the
    correct import from `dotmac_kernel.transactions`, must not trip the guard
    — proving it reads the AST, not the text."""
    near_miss = tmp_path / "near_miss.py"
    near_miss.write_text(
        '"""Do not `from dotmac_kernel.db import conflict_savepoint` here."""\n'
        "\n"
        "# from dotmac_kernel.db import conflict_savepoint (forbidden, don't)\n"
        "from dotmac_kernel.transactions import conflict_savepoint\n"
        "\n"
        "def use(db):\n"
        "    with conflict_savepoint(db):\n"
        "        db.flush()\n",
        encoding="utf-8",
    )
    assert find_db_uses(tmp_path) == []


def test_guard_exempts_only_the_defining_module() -> None:
    """`dotmac_kernel/db.py` itself defines the compatibility re-export via
    `dotmac_kernel._transactions`, not `dotmac_kernel.db` — so the exemption
    never actually needs to fire, and the real sweep still passes it in."""
    assert DEFINING_MODULE.exists()
    text = DEFINING_MODULE.read_text(encoding="utf-8")
    assert "from dotmac_kernel._transactions import conflict_savepoint" in text
    assert "from dotmac_kernel.db import conflict_savepoint" not in text


def test_backlog_ratchet_bites_a_planted_rise() -> None:
    """Sensitivity plant for the ratchet direction that matters most: a NEW
    site appearing in a package must be reported as a rise, not silently
    absorbed."""
    live = {"packages/dotmac-example/src/dotmac_example/service.py": 2}
    recorded = {"packages/dotmac-example/src/dotmac_example/service.py": 1}
    problems = _describe_drift(live, recorded)
    assert problems == [
        "packages/dotmac-example/src/dotmac_example/service.py: rose 1 -> 2 "
        "(new forbidden import)"
    ]


def test_backlog_ratchet_bites_a_planted_fall() -> None:
    """A file that genuinely migrated (falls to 0, or drops out of the live
    scan entirely) must still be reported — the fix is to regenerate the
    baseline in the same change, not to let it pass silently."""
    live: dict[str, int] = {}
    recorded = {"packages/dotmac-example/src/dotmac_example/service.py": 3}
    problems = _describe_drift(live, recorded)
    assert problems == [
        "packages/dotmac-example/src/dotmac_example/service.py: fell 3 -> 0 "
        "(lower the baseline)"
    ]


def test_backlog_ratchet_near_miss_unchanged_counts_do_not_trip() -> None:
    """Near miss: identical live and recorded counts must not be reported —
    proving the drift check is not merely "any entry present"."""
    live = {"packages/dotmac-example/src/dotmac_example/service.py": 5}
    recorded = dict(live)
    assert _describe_drift(live, recorded) == []


_PLANTED_USES = {
    "from-import of another name": "from dotmac_kernel.db import get_db\n",
    "from-import of the runtime": "from dotmac_kernel.db import runtime as r\n",
    "star import": "from dotmac_kernel.db import *\n",
    "plain import": "import dotmac_kernel.db\n",
    "aliased import": "import dotmac_kernel.db as kdb\n",
    "package-level db import": "from dotmac_kernel import db\n",
    "attribute chain": "import dotmac_kernel\nx = dotmac_kernel.db.engine\n",
    "import_module literal": (
        "import importlib\nm = importlib.import_module('dotmac_kernel.db')\n"
    ),
    "__import__ literal": "m = __import__('dotmac_kernel.db')\n",
    "aliased package attribute": "import dotmac_kernel as k\nx = k.db.engine\n",
    "renamed import_module": (
        "from importlib import import_module as im\nm = im('dotmac_kernel.db')\n"
    ),
    "import_module name keyword": (
        "import importlib\nm = importlib.import_module(name='dotmac_kernel.db')\n"
    ),
    "relative import_module": (
        "import importlib\nm = importlib.import_module('.db', 'dotmac_kernel')\n"
    ),
    "sys.modules subscript": "import sys\nm = sys.modules['dotmac_kernel.db']\n",
    "function-local import": (
        "def f():\n    from dotmac_kernel.db import SessionLocal\n"
    ),
}


def test_guard_bites_every_spelling_of_a_use(tmp_path: Path) -> None:
    """Each planted spelling, one per file, is named — not only the
    `conflict_savepoint` form the guard used to see."""
    for index, (label, source) in enumerate(_PLANTED_USES.items()):
        planted = tmp_path / f"planted_{index}.py"
        planted.write_text(source, encoding="utf-8")
        found = find_db_uses(tmp_path)
        assert any(
            item.startswith(str(planted) + ":") for item in found
        ), f"the guard missed: {label}"


def test_guard_does_not_bite_unrelated_dotmac_kernel_names(tmp_path: Path) -> None:
    """Near misses: sibling modules, a string that is not an import call, a
    local variable named `db`, and a comment."""
    near_miss = tmp_path / "near_miss.py"
    near_miss.write_text(
        "# import dotmac_kernel.db\n"
        "from dotmac_kernel import deps, transactions\n"
        "from dotmac_kernel.session_runtime import resolve_database_runtime\n"
        "import dotmac_kernel.dbx_helpers\n"
        "SUPPORTED = ['dotmac_kernel.db']\n"
        "def f(db):\n    return db\n",
        encoding="utf-8",
    )
    assert find_db_uses(tmp_path) == []
