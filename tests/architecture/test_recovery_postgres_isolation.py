"""`dotmac-recovery-postgres` installs only into a DEDICATED rehearsal environment.

## The failure this prevents

The package declares ONE `dotmac_deployment_foundation.execution_bindings` entry
point (its `build_recovery_session`). Foundation discovery refuses when two
distributions declare that group (`discovery.discover_one`, refusal 1): an
agent's Foundation environment already carries its assembly's own bindings, so
installing this package there would make discovery refuse EVERY deploy dispatch,
and the cause is invisible in the agent's own configuration.

A runtime guard exists (`dotmac_recovery_postgres.environment`: the package's
own commands refuse beside a foreign declarer) and a unit test proves two
declarers make discovery refuse. Neither can stop a dependency edge from being
written, so this test pins that no OTHER manifest in the repository depends on
this distribution: not the root project, not an agent, not an image, not a
workflow. The only install path is the package's own dedicated CI job.

The scan is a pure function over a directory so a planted dependency shows it
biting (a guard nobody has watched fail is not a guard).
"""

from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "packages" / "dotmac-recovery-postgres"
NAME = "dotmac-recovery-postgres"
MODULE = "dotmac_recovery_postgres"
GROUP = "dotmac_deployment_foundation.execution_bindings"

#: The only workflow allowed to install the package: its own dedicated job.
OWN_WORKFLOW = ROOT / ".github" / "workflows" / "recovery-postgres.yml"

_MANIFEST_NAMES = (
    "pyproject.toml",
    "poetry.lock",
    "Dockerfile",
    "setup.py",
    "setup.cfg",
    "tox.ini",
    "Pipfile",
    "Pipfile.lock",
    "uv.lock",
)
_SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".mypy_cache", "dist"}
_PATTERN = re.compile(rf"{re.escape(NAME)}|{re.escape(MODULE)}", re.IGNORECASE)


def _skipped(path: Path, root: Path) -> bool:
    return any(part in _SKIP_DIRS for part in path.relative_to(root).parts)


def dependents(root: Path, *, own: Path, allow: tuple[Path, ...] = ()) -> list[str]:
    """Every installable manifest under `root` that names this distribution.

    "Installable" means anything that can put a distribution into an environment:
    Python manifests and lockfiles, requirements/constraints files, Dockerfiles,
    compose files and CI workflows/actions. Prose (docs, READMEs) and the
    package's own directory are out of scope.
    """
    hits: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or _skipped(path, root):
            continue
        if own in path.parents or path in allow:
            continue
        relative = path.relative_to(root)
        parts = relative.parts
        is_manifest = (
            path.name in _MANIFEST_NAMES
            or re.fullmatch(r"(requirements|constraints)[\w.-]*\.txt", path.name)
            or re.fullmatch(r"[\w.-]*compose[\w.-]*\.ya?ml", path.name)
            or path.name.startswith("Dockerfile")
            or (
                parts[:2] == (".github", "workflows")
                and path.suffix in {".yml", ".yaml"}
            )
            or (parts[:2] == (".github", "actions"))
            or (parts[:2] == (".github", "compatibility"))
        )
        if not is_manifest:
            continue
        if _PATTERN.search(path.read_text(encoding="utf-8", errors="replace")):
            hits.append(str(relative))
    return hits


def test_no_other_manifest_depends_on_the_recovery_package() -> None:
    assert dependents(ROOT, own=PACKAGE, allow=(OWN_WORKFLOW,)) == []


def test_the_root_project_and_lock_do_not_carry_it() -> None:
    root = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    declared: set[str] = set()
    poetry = root["tool"]["poetry"]
    declared |= set(poetry.get("dependencies", {}))
    for group in poetry.get("group", {}).values():
        declared |= set(group.get("dependencies", {}))
    assert NAME not in declared
    lock = (ROOT / "poetry.lock").read_text(encoding="utf-8")
    assert f'name = "{NAME}"' not in lock


def test_the_scan_bites_on_a_planted_dependency(tmp_path: Path) -> None:
    own = tmp_path / "packages" / NAME
    own.mkdir(parents=True)
    (own / "pyproject.toml").write_text(f'name = "{NAME}"\n')
    (tmp_path / "pyproject.toml").write_text('name = "root"\n')
    assert dependents(tmp_path, own=own) == []
    for relative, text in (
        ("pyproject.toml", f'{NAME} = {{ path = "packages/{NAME}" }}\n'),
        ("agent/requirements.txt", f"{NAME}==0.1.0a1\n"),
        ("agent/Dockerfile", f"RUN pip install {NAME}\n"),
        (".github/workflows/deploy.yml", f"run: pip install {MODULE}\n"),
        ("docker-compose.agent.yml", f"image: x # {NAME}\n"),
    ):
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        assert dependents(tmp_path, own=own) == [relative], relative
        target.unlink()


def test_exactly_one_bindings_entry_point_and_it_is_this_packages() -> None:
    project = tomllib.loads((PACKAGE / "pyproject.toml").read_text(encoding="utf-8"))
    plugins = project["tool"]["poetry"]["plugins"]
    assert set(plugins) == {GROUP}
    assert plugins[GROUP] == {"recovery-rehearsal": f"{MODULE}.bindings:bindings"}


def test_the_package_never_reads_its_configuration_from_the_environment() -> None:
    """Config comes from the root-owned file, never from `os.environ`/`getenv`."""
    offenders = []
    for path in sorted((PACKAGE / "src").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Attribute) and node.attr in {"environ", "getenv"}:
                offenders.append(f"{path.name}:{node.lineno}")
    assert offenders == []


def test_the_package_ships_no_key_material() -> None:
    """It never generates, reads or writes an age identity or recipient."""
    offenders = []
    for path in sorted((PACKAGE / "src").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for needle in ("age-keygen", "AGE-SECRET-KEY", "keygen"):
            if needle in text:
                offenders.append(f"{path.name}:{needle}")
    assert offenders == []


def test_the_package_is_declared_unpublished_and_not_enrolled_in_any_release_lane() -> (
    None
):
    import json

    baseline = json.loads(
        (ROOT / "docs/inventories/declared-publication-baseline.json").read_text()
    )
    assert baseline["unpublished"][NAME]["state"] == "never-published"
    for lane in (
        "release-modules.json",
        "release-adapters.json",
        "release-contracts.json",
        "release-connectors.json",
        "release-facilities.json",
    ):
        path = ROOT / ".github" / lane
        if path.exists():
            assert NAME not in path.read_text(encoding="utf-8"), lane


def test_the_two_repository_guards_exempt_exactly_this_package_from_installation() -> (
    None
):
    """The lock and import guards each carry ONE exemption, and it is this one.

    Both guards assume every package is installed in the repository environment.
    This one must not be, so each names it in `DEDICATED_ENVIRONMENT_ONLY`. If
    either set grows, a second package is escaping installation checks and this
    test sends the reader here to justify it.
    """
    for name in (
        "test_lockfile_path_packages",
        "test_packages_import_without_a_database",
    ):
        tree = ast.parse((ROOT / "tests" / "architecture" / f"{name}.py").read_text())
        values = [
            ast.literal_eval(node.value.args[0])
            for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            and any(
                isinstance(t, ast.Name) and t.id == "DEDICATED_ENVIRONMENT_ONLY"
                for t in node.targets
            )
            and isinstance(node.value, ast.Call)
        ]
        assert values == [{NAME}], name


def test_the_exempt_package_still_imports_without_a_database_from_its_own_tree() -> (
    None
):
    import os
    import subprocess
    import sys

    env = {k: v for k, v in os.environ.items() if k != "DATABASE_URL"}
    env["PYTHONPATH"] = str(PACKAGE / "src")
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", f"import {MODULE}"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_the_runtime_exemption_sets_are_exactly_this_package() -> None:
    """The AST pin cannot see `|=` or `.add`; the imported value can."""
    import importlib

    for name in (
        "tests.architecture.test_lockfile_path_packages",
        "tests.architecture.test_packages_import_without_a_database",
    ):
        module = importlib.import_module(name)
        assert module.DEDICATED_ENVIRONMENT_ONLY == frozenset({NAME}), name
