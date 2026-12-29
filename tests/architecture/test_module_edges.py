"""Named, downward module imports (ADR-0024 section 16).

The import-linter contracts answer "which imports" (independence, one
``ignore_imports`` line per approved edge) and "which direction" (layers, no
exceptions). This guard covers what an import checker cannot see: the
declarations that must travel with an edge, table classes crossing the front
door, whole-module and text-name imports, and schema access.

Every rule is a function of a repository root, so the plants at the bottom run
the SAME code, and the real import checker, against a temporary copy and assert
each refusal. A guard that has never been seen to refuse is not evidence.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from scripts.module_edges import (
    RELEASED,
    ROOT,
    _file_of,
    _is_library,
    _links,
    _manifest,
    in_joined_steps,
    joined_steps,
    module_edge_violations,
    pieces,
    uncovered,
    write_package_lines,
)


def test_the_module_edges_are_named_declared_and_front_door_only() -> None:
    violations = module_edge_violations(ROOT)
    assert violations == [], "; ".join(violations)


# ============================ planted violations ============================
INDEPENDENCE = "Modules are independent of each other"
LAYERS = "Modules import downward only"
PAYROLL = "packages/dotmac-payroll/src/dotmac_payroll"
NUMBERING = "packages/dotmac-numbering/src/dotmac_numbering"


@pytest.fixture(scope="module")
def pristine(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("edges") / "pristine"
    ignore = shutil.ignore_patterns("__pycache__", "*.so", "*.dylib", "target")
    shutil.copytree(ROOT / "app", base / "app", ignore=ignore)
    for package in sorted((ROOT / "packages").iterdir()):
        # A retired module keeps its migration history and no pyproject.
        if not (package / "src").is_dir() or not (package / "pyproject.toml").is_file():
            continue
        target = base / "packages" / package.name
        shutil.copytree(package / "src", target / "src", ignore=ignore)
        shutil.copy(package / "pyproject.toml", target / "pyproject.toml")
    (base / ".github").mkdir()
    shutil.copy(ROOT / ".github/release-modules.json", base / ".github")
    (base / RELEASED).parent.mkdir(parents=True)
    shutil.copy(ROOT / RELEASED, base / RELEASED)
    shutil.copy(ROOT / "pyproject.toml", base)
    return base


class Plant:
    def __init__(self, root: Path) -> None:
        self.root = root

    def replace(self, file: str, old: str, new: str) -> None:
        path = self.root / file
        text = path.read_text("utf-8")
        assert old in text, f"plant anchor {old!r} is missing from {file}"
        path.write_text(text.replace(old, new, 1), "utf-8")

    def code(self, package: str, source: str) -> None:
        (self.root / package / "_planted.py").write_text(source + "\n", "utf-8")

    def name_edge(self, upper: str, lower: str) -> None:
        self.line(f"dotmac_{upper}.** -> dotmac_{lower}")

    def line(self, line: str) -> None:
        self.replace(
            "pyproject.toml", "ignore_imports = [", f'ignore_imports = [\n"{line}",'
        )

    def declare_edge(self, upper: str, lower: str, *, line: bool = True) -> None:
        """Every place a legitimate edge has to appear. ``line=False``: an edge
        with no import, so no line names one."""
        if line:
            self.name_edge(upper, lower)
        self.replace(
            f"packages/dotmac-{upper}/pyproject.toml",
            "sqlalchemy =",
            f'dotmac-{lower} = ">=0.1.0a1"\nsqlalchemy =',
        )
        allowlist = self.root / ".github/release-modules.json"
        data = json.loads(allowlist.read_text("utf-8"))
        entry = data["modules"][f"dotmac-{upper}"]
        entry["wheel_contents"]["allowed_requires"].append(f"dotmac-{lower}")
        allowlist.write_text(json.dumps(data), "utf-8")
        self.replace(
            f"packages/dotmac-{upper}/src/dotmac_{upper}/manifest.py",
            f'code="{upper}",',
            f'code="{upper}",\n    dependencies=("{lower}",),',
        )


@pytest.fixture
def plant(pristine: Path, tmp_path: Path) -> Plant:
    root = tmp_path / "tree"
    shutil.copytree(pristine, root)
    return Plant(root)


def _lint(
    root: Path,
    contracts: tuple[str, ...] = ("modules-independent", "modules-layers"),
) -> tuple[int, str]:
    sources = [str(root), *(str(p) for p in sorted(root.glob("packages/*/src")))]
    result = subprocess.run(  # noqa: S603 - this environment's own checker
        [
            str(Path(sys.executable).parent / "lint-imports"),
            "--config",
            "pyproject.toml",
            "--no-cache",
            *(arg for name in contracts for arg in ("--contract", name)),
        ],
        cwd=root,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sources)},
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode, result.stdout + result.stderr


def _assert_refusals(
    plant: Plant, *, broken: tuple[str, ...] = (), rules: tuple[str, ...] = ()
) -> None:
    code, output = _lint(plant.root)
    for contract in (INDEPENDENCE, LAYERS):
        verdict = "BROKEN" if contract in broken else "KEPT"
        assert f"{contract} {verdict}" in output, output
    assert (code != 0) == bool(broken), output
    violations = module_edge_violations(plant.root)
    assert {v.split(":")[0] for v in violations} == set(rules), "; ".join(violations)


def test_the_unplanted_copy_is_clean(plant: Plant) -> None:
    _assert_refusals(plant)


def test_an_unnamed_import_is_refused(plant: Plant) -> None:
    plant.code(PAYROLL, "from dotmac_numbering import allocate")
    _assert_refusals(plant, broken=(INDEPENDENCE,), rules=("rule2",))


def test_a_named_and_declared_import_is_accepted(plant: Plant) -> None:
    plant.code(PAYROLL, "from dotmac_numbering import allocate")
    plant.declare_edge("payroll", "numbering")
    _assert_refusals(plant)


def _pair_named(plant: Plant, link: str) -> None:
    """``dotmac-learning`` holds two packages and has one extra, ``people_learning``,
    named after a link of the first. ``another_link`` renames it to one that no
    package of the distribution has."""
    if link != "people_learning":
        plant.replace(
            "packages/dotmac-learning/pyproject.toml",
            "people_learning = [",
            f"{link} = [",
        )


def test_a_pair_holds_for_every_package_of_its_distribution(plant: Plant) -> None:
    _pair_named(plant, "people_learning")
    _assert_refusals(plant)


def test_a_pair_is_no_edge_for_the_second_package(plant: Plant) -> None:
    _pair_named(plant, "people_learning")
    plant.code(
        "packages/dotmac-learning/src/dotmac_learning_bank_rules",
        "from dotmac_people import module",
    )
    found = module_edge_violations(plant.root)
    said = "rule2: dotmac_learning_bank_rules imports ['dotmac_people']"
    assert any(line.startswith(said) for line in found), found


def test_an_extra_no_package_of_the_distribution_names_is_refused(
    plant: Plant,
) -> None:
    _pair_named(plant, "another_link")
    found = module_edge_violations(plant.root)
    for package in ("dotmac_learning", "dotmac_learning_bank_rules"):
        said = f"rule2: {package} requires ['dotmac_people']"
        assert any(line.startswith(said) for line in found), found


@pytest.mark.parametrize("joined", [True, False])
def test_only_a_file_that_declares_joins_is_excepted(
    plant: Plant, joined: bool
) -> None:
    joins = 'module = ModuleManifest(joins=("payroll", "numbering"))\n'
    plant.code(
        PAYROLL, "from dotmac_numbering import allocate\n" + (joins if joined else "")
    )
    plant.line("dotmac_payroll._planted -> dotmac_numbering")
    if joined:
        _assert_refusals(plant)
    else:
        _assert_refusals(plant, rules=("rule1", "rule2"))


def _planted_link(plant: Plant, code: str, source: str) -> None:
    said = f'module = ModuleManifest(code={code}, joins=("payroll", "numbering"))'
    plant.code(PAYROLL, f"{source}\n{said}")


def test_a_link_without_its_line_is_refused(plant: Plant) -> None:
    _planted_link(plant, '"x"', "from dotmac_numbering import allocate")
    _assert_refusals(plant, broken=(INDEPENDENCE,), rules=("rule1",))


def test_a_links_line_names_the_module_imported(plant: Plant) -> None:
    _planted_link(plant, '"x"', "from dotmac_numbering.service import preview")
    plant.line("dotmac_payroll._planted -> dotmac_numbering.service")
    _assert_refusals(plant)


@pytest.mark.parametrize(("held", "read"), [('NAME = "x"', "x"), ("NAME = x()", None)])
def test_a_links_code_may_be_a_name_of_the_same_file(
    tmp_path: Path, held: str, read: str | None
) -> None:
    (tmp_path / "l.py").write_text(
        f'{held}\nmodule = ModuleManifest(code=NAME, joins=("a", "b"))\n', "utf-8"
    )
    assert [code for code, _joins in _links(tmp_path).values()] == [read]


def test_a_named_edge_does_not_open_inner_files(plant: Plant) -> None:
    # The front-door import keeps the named line in use.
    plant.code(
        PAYROLL,
        "from dotmac_numbering import allocate\n"
        "from dotmac_numbering.service import preview",
    )
    plant.declare_edge("payroll", "numbering")
    _assert_refusals(plant, broken=(INDEPENDENCE,), rules=("rule3",))


def test_a_wrong_way_import_is_refused(plant: Plant) -> None:
    plant.code(NUMBERING, "from dotmac_payroll import approve_payroll_run")
    _assert_refusals(plant, broken=(INDEPENDENCE, LAYERS), rules=("rule2",))


def test_a_wrong_way_import_inside_a_function_is_refused(plant: Plant) -> None:
    plant.code(
        NUMBERING,
        "def f():\n    from dotmac_payroll import approve_payroll_run",
    )
    _assert_refusals(plant, broken=(INDEPENDENCE, LAYERS), rules=("rule2",))


def test_a_cycle_with_one_direction_named_is_refused(plant: Plant) -> None:
    plant.code(PAYROLL, "from dotmac_numbering import allocate")
    plant.code(NUMBERING, "from dotmac_payroll import approve_payroll_run")
    plant.declare_edge("payroll", "numbering")
    _assert_refusals(plant, broken=(INDEPENDENCE, LAYERS), rules=("rule2",))


def test_a_cycle_named_both_ways_is_refused_by_layers(plant: Plant) -> None:
    plant.code(PAYROLL, "from dotmac_numbering import allocate")
    plant.code(NUMBERING, "from dotmac_payroll import approve_payroll_run")
    plant.declare_edge("payroll", "numbering")
    plant.name_edge("numbering", "payroll")
    code, output = _lint(plant.root)
    assert code != 0
    assert f"{LAYERS} BROKEN" in output, output
    assert f"{INDEPENDENCE} KEPT" in output, output


def test_equal_modules_named_by_mistake_are_refused_by_layers(plant: Plant) -> None:
    plant.code(PAYROLL, "from dotmac_payables import declare_tax_deferral")
    plant.declare_edge("payroll", "payables")
    _assert_refusals(plant, broken=(LAYERS,))


def test_the_kernel_may_not_import_a_module(plant: Plant) -> None:
    plant.code(
        "packages/dotmac-kernel/src/dotmac_kernel",
        "from dotmac_numbering import allocate",
    )
    _assert_refusals(plant, broken=(LAYERS,), rules=("kernel",))


def test_a_named_line_nobody_uses_fails_the_build(plant: Plant) -> None:
    plant.declare_edge("payroll", "numbering")
    code, output = _lint(plant.root)
    assert code != 0
    assert "No matches for ignored import" in output, output
    assert any(v.startswith("rule2") for v in module_edge_violations(plant.root))


@pytest.mark.parametrize(
    ("source", "rule"),
    [
        ("import dotmac_numbering", "rule4"),
        ("from dotmac_numbering import NumberSeries", "rule3"),
        ("from dotmac_numbering import *", "rule3"),
    ],
)
def test_what_the_checker_cannot_see_is_refused(
    plant: Plant, source: str, rule: str
) -> None:
    plant.code(PAYROLL, source)
    plant.declare_edge("payroll", "numbering")
    _assert_refusals(plant, rules=(rule,))


def test_an_import_by_text_name_is_refused(plant: Plant) -> None:
    plant.code(
        PAYROLL,
        "from importlib import import_module\n"
        'numbering = import_module("dotmac_numbering")',
    )
    _assert_refusals(plant, rules=("rule2", "rule4"))


def test_another_modules_schema_is_refused(plant: Plant) -> None:
    plant.code(PAYROLL, 'QUERY = "SELECT * FROM mod_numbering.number_series"')
    _assert_refusals(plant, rules=("rule5",))


def _column(module: str, kind: str) -> str:
    """A column naming another module's record, as a package writes it."""
    return (
        f'NAMED = link_outside("{module}", "{kind}", "Named",'
        ' prerequisite="party_person_catalog.v1")'
    )


INVENTORY = "packages/dotmac-inventory/src/dotmac_inventory"


def test_a_record_of_a_module_above_is_refused(plant: Plant) -> None:
    plant.code(NUMBERING, _column("payroll", "run"))
    _assert_refusals(plant, rules=("rule1", "rule2"))


def test_a_record_nobody_declares_is_refused(plant: Plant) -> None:
    plant.code("packages/dotmac-tax/src/dotmac_tax", _column("kernel", "nothing"))
    found = module_edge_violations(plant.root)
    assert any(
        v.startswith("rule2") and "a record nobody declares" in v for v in found
    ), found
    _assert_refusals(plant, rules=("rule2",))


def test_a_column_is_an_edge_that_has_to_be_declared(plant: Plant) -> None:
    plant.code(INVENTORY, _column("kernel", "party"))
    _assert_refusals(plant, rules=("rule2",))
    plant.declare_edge("inventory", "party", line=False)
    _assert_refusals(plant)


def test_a_module_nobody_names_or_imports_is_still_refused(plant: Plant) -> None:
    plant.declare_edge("inventory", "party", line=False)
    _assert_refusals(plant, rules=("rule2",))


_KEY = 'KEY = "mod_customers.customer_accounts.id"'


def _rule5(root: Path) -> list[str]:
    return [f for f in module_edge_violations(root) if f.startswith("rule5")]


def test_a_key_to_another_module_passes_only_where_the_file_needs_it(
    plant: Plant,
) -> None:
    plant.code(PAYROLL, _KEY)
    assert _rule5(plant.root)
    plant.code(PAYROLL, _KEY + '\nNEEDS = "customer_catalog.v1"')
    assert not _rule5(plant.root)
    # reading is not a key, whatever the file needs
    plant.code(
        PAYROLL,
        'NEEDS = "customer_catalog.v1"\n'
        'QUERY = "SELECT * FROM mod_customers.customer_accounts"',
    )
    assert _rule5(plant.root)


def test_a_released_step_is_judged_by_the_rule_of_its_day(plant: Plant) -> None:
    plant.code(PAYROLL, 'QUERY = "SELECT * FROM mod_numbering.number_series"')
    planted = plant.root / PAYROLL / "_planted.py"
    digest = hashlib.sha256(planted.read_bytes()).hexdigest()
    with (plant.root / RELEASED).open("a") as record:
        record.write(f'\nPLANTED = {{"_planted.py": "{digest}"}}\n')
    assert not _rule5(plant.root)
    planted.write_text(planted.read_text("utf-8") + "\n", "utf-8")
    assert _rule5(plant.root)


def test_a_manifest_written_as_a_dictionary_is_read(tmp_path: Path) -> None:
    (tmp_path / "manifest.py").write_text(
        '_SAID = {"code": "thing", "dependencies": ("other",)}\n'
        "module = module_manifest(**_SAID)\n",
        "utf-8",
    )
    assert _manifest(tmp_path) == ("thing", None, ["other"])


def test_a_module_code_held_in_a_name_is_read(tmp_path: Path) -> None:
    (tmp_path / "manifest.py").write_text(
        '_CODE = "thing"\n'
        'module = ModuleManifest(code=_CODE, dependencies=("other",))\n',
        "utf-8",
    )
    assert _manifest(tmp_path) == ("thing", None, ["other"])


def test_only_a_package_without_any_manifest_is_a_library(tmp_path: Path) -> None:
    (tmp_path / "client.py").write_text("x = 1\n", "utf-8")
    assert _is_library(tmp_path)
    connector = tmp_path / "dotmac_connector_x"
    connector.mkdir()
    (connector / "client.py").write_text("x = 1\n", "utf-8")
    assert not _is_library(connector)
    (tmp_path / "manifest.py").write_text('module = ModuleManifest(code="x")\n')
    assert not _is_library(tmp_path)


@pytest.mark.parametrize("base_too", [False, True])
def test_a_pieces_helper_is_covered_until_a_base_file_imports_it(
    tmp_path: Path, base_too: bool
) -> None:
    source = tmp_path / "dotmac_up"
    source.mkdir()
    (source / "__init__.py").write_text("")
    (source / "manifest.py").write_text('module = ModuleManifest(code="up")\n')
    helper = source / "helper.py"
    helper.write_text("from dotmac_down import thing\n")
    (source / "piece.py").write_text(
        'module = replace(core, dependencies=("down",))\nfrom dotmac_up import helper\n'
    )
    if base_too:
        (source / "base.py").write_text("from dotmac_up.helper import thing\n")
    assert uncovered(source, {"down"}, {helper}) == ([helper] if base_too else [])


def test_an_imported_name_is_not_taken_for_a_file_of_another_case(
    tmp_path: Path,
) -> None:
    source = tmp_path / "dotmac-x" / "src" / "dotmac_x"
    source.mkdir(parents=True)
    (source / "keeping.py").write_text("")
    packages = {"dotmac_x": tmp_path / "dotmac-x"}
    assert _file_of(packages, "dotmac_x.keeping") == source / "keeping.py"
    assert _file_of(packages, "dotmac_x.Keeping") is None


@pytest.mark.parametrize(
    "line",
    [
        "dotmac_payroll.** -> dotmac_numbering.**",
        "dotmac_** -> dotmac_numbering",
        "dotmac_payroll.** -> app",
    ],
)
def test_a_line_wider_than_one_edge_is_refused(plant: Plant, line: str) -> None:
    plant.line(line)
    assert any(v.startswith("rule1") for v in module_edge_violations(plant.root))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('    "dotmac_payroll",\n    "dotmac_procurement",', '"dotmac_procurement",'),
        (" | dotmac_payroll |", " |"),
        (" | dotmac_payroll |", " | dotmac_payroll | dotmac_payroll |"),
    ],
)
def test_a_module_cannot_leave_a_contract_quietly(
    plant: Plant, old: str, new: str
) -> None:
    if old.startswith("    "):
        head = 'name = "Modules are independent of each other"'
        text = (plant.root / "pyproject.toml").read_text("utf-8")
        before, after = text.split(head)
        assert old in after
        (plant.root / "pyproject.toml").write_text(
            before + head + after.replace(old, new, 1), "utf-8"
        )
    else:
        plant.replace("pyproject.toml", old, new)
    assert any(v.startswith("rule1") for v in module_edge_violations(plant.root))


def test_an_edge_missing_from_the_manifest_is_refused(plant: Plant) -> None:
    plant.code(PAYROLL, "from dotmac_numbering import allocate")
    plant.declare_edge("payroll", "numbering")
    plant.replace(f"{PAYROLL}/manifest.py", 'dependencies=("numbering",),', "")
    _assert_refusals(plant, rules=("rule2",))


def test_an_edge_missing_from_a_merged_manifest_is_refused(plant: Plant) -> None:
    """The planted case for ``_merged_dependencies``."""
    plant.replace(
        "packages/dotmac-ticketing/src/dotmac_ticketing/screens/manifest.py",
        '"records", "files"',
        '"records"',
    )
    _assert_refusals(plant, rules=("rule2",))


def test_a_companions_dependency_covers_its_own_file_only(plant: Plant) -> None:
    plant.code(PAYROLL, "from dotmac_numbering import allocate")
    plant.declare_edge("payroll", "numbering")
    plant.replace(f"{PAYROLL}/manifest.py", 'dependencies=("numbering",),', "")
    (plant.root / PAYROLL / "_companion.py").write_text(
        'module = replace(core, dependencies=("numbering",))\n', "utf-8"
    )
    _assert_refusals(plant, rules=("rule2",))


def test_a_flow_may_import_only_what_it_names(plant: Plant) -> None:
    plant.code(
        "packages/dotmac-money-flows/src/dotmac_money_flows",
        "from dotmac_numbering import allocate",
    )
    _assert_refusals(plant, rules=("rule2",))


def test_a_package_left_outside_the_guard_is_refused(plant: Plant) -> None:
    source = plant.root / "packages/dotmac-planted/src/dotmac_planted"
    source.mkdir(parents=True)
    (source / "__init__.py").write_text("", "utf-8")
    assert any(
        "outside the import guard" in v for v in module_edge_violations(plant.root)
    )


@pytest.mark.parametrize(
    ("package", "source", "contract"),
    [
        (
            "packages/dotmac-app-sync/src/dotmac_app_sync",
            "import dotmac_numbering",
            "Tool packages import no module, kernel or assembly",
        ),
        (
            "packages/dotmac-connector-mono/src/dotmac_connector_mono",
            "import dotmac_delivery_resend",
            "Connector plugins depend only on the integration SPI",
        ),
        (
            "packages/dotmac-connector-mono/src/dotmac_connector_mono",
            "import dotmac_connector_traccar",
            "Connector plugins are independent of each other",
        ),
        (
            "packages/dotmac-kernel/src/dotmac_kernel",
            "import dotmac_deploy_agent",
            "Modules and the kernel do not import tool packages",
        ),
    ],
)
def test_tools_and_connectors_are_held(
    plant: Plant, package: str, source: str, contract: str
) -> None:
    plant.code(package, source)
    code, output = _lint(plant.root, contracts=())
    assert code != 0 and f"{contract} BROKEN" in output, output


MONO = "packages/dotmac-connector-mono/src/dotmac_connector_mono"
APP_SYNC = "packages/dotmac-app-sync/src/dotmac_app_sync"
SPI = "Connector plugins depend only on the integration SPI"


def _rule6(root: Path) -> list[str]:
    return [v for v in module_edge_violations(root) if v.startswith("rule6")]


def test_a_connector_may_reach_what_the_integrator_loads(plant: Plant) -> None:
    """The unplanted road: every connector imports the integrator, whose front
    loads the kernel."""
    plant.code(MONO, "from dotmac_integration.spi import ProvisionApplyRequest")
    assert _rule6(plant.root) == []


def test_a_connectors_own_wrong_import_is_refused_twice(plant: Plant) -> None:
    plant.code(MONO, "from dotmac_numbering import allocate")
    code, output = _lint(plant.root, contracts=())
    assert code != 0 and f"{SPI} BROKEN" in output, output
    assert any("dotmac_numbering" in v for v in _rule6(plant.root))


def test_a_connectors_wrong_import_by_a_detour_is_refused(plant: Plant) -> None:
    """The contract judges direct imports only; the computed rule follows the
    road through any other package."""
    plant.code(APP_SYNC, "from dotmac_numbering import allocate")
    plant.code(MONO, "from dotmac_app_sync import _planted")
    _code, output = _lint(plant.root, contracts=())
    assert f"{SPI} KEPT" in output, output
    found = _rule6(plant.root)
    assert any(
        v.startswith("rule6: dotmac_connector_mono reaches dotmac_numbering")
        for v in found
    ), found


def test_a_named_edge_is_no_road_for_another_connector(plant: Plant) -> None:
    plant.code(APP_SYNC, "from dotmac_device_cli import version")
    plant.code(MONO, "from dotmac_app_sync import _planted")
    assert any("dotmac_device_cli" in v for v in _rule6(plant.root))


def test_a_finding_of_two_lists_is_one_per_name() -> None:
    said = "rule2: a imports ['b', 'c'] but names ['c', 'd']"
    assert pieces(said) == [
        ("rule2: a imports  but names ", "first only", "b"),
        ("rule2: a imports  but names ", "second only", "d"),
    ]
    assert pieces("rule5: x takes the schema of y") == [
        ("rule5: x takes the schema of y",)
    ]


_WHOLE = '"dotmac_payroll.** -> dotmac_numbering",'


def test_write_makes_the_line_a_manifest_says(plant: Plant) -> None:
    plant.code(PAYROLL, "from dotmac_numbering import allocate")
    plant.declare_edge("payroll", "numbering")
    project = plant.root / "pyproject.toml"
    project.write_text(project.read_text("utf-8").replace(f"{_WHOLE}\n", ""), "utf-8")
    write_package_lines(plant.root)
    assert project.read_text("utf-8").count(_WHOLE) == 1
    _assert_refusals(plant)


def test_write_takes_out_a_line_no_manifest_says(plant: Plant) -> None:
    plant.code(PAYROLL, "from dotmac_numbering import allocate")
    plant.declare_edge("payroll", "numbering")
    plant.replace(f"{PAYROLL}/manifest.py", 'dependencies=("numbering",),', "")
    write_package_lines(plant.root)
    assert _WHOLE not in (plant.root / "pyproject.toml").read_text("utf-8")
    _assert_refusals(plant, broken=(INDEPENDENCE,), rules=("rule2",))


def test_only_an_unchanged_step_counts_as_joined(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(  # noqa: S603
            [  # noqa: S607 - the system's git
                "git",
                "-C",
                str(tmp_path),
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@example.invalid",
                *args,
            ],
            check=True,
            capture_output=True,
        )

    steps = tmp_path / "packages/dotmac-x/src/dotmac_x/migrations/versions"
    steps.mkdir(parents=True)
    for name in ("xx_0001.py", "xx_0002.py"):
        (steps / name).write_text("a = 1\n", "utf-8")
    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "joined")
    (steps / "xx_0002.py").write_text("a = 2\n", "utf-8")
    (steps / "xx_0003.py").write_text("a = 1\n", "utf-8")
    joined = joined_steps(tmp_path, "HEAD")
    assert joined == {"dotmac_x/migrations/versions/xx_0001.py"}
    said = [
        (f"rule5: dotmac_x/migrations/versions/xx_000{n}.py names mod_y of dotmac_y",)
        for n in (1, 2, 3)
    ]
    assert set(in_joined_steps(Counter(said), joined)) == {said[0]}
