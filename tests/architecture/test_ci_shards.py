"""The sharded `unit` / `integration` CI lanes cannot silently drop a test.

Branch protection requires the status contexts `unit` and `integration`. Those
names are now GATE jobs over `unit-shard` / `integration-shard` matrices, so the
properties worth pinning are: the file partition is disjoint and complete, the
matrix really has the shard count the partition is computed for, the gate needs
every prerequisite and refuses anything but success, and the node-id proof
actually bites (sensitivity plants below).
"""

from __future__ import annotations

import ast
import fnmatch
import hashlib
import importlib.util
import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"

_spec = importlib.util.spec_from_file_location(
    "ci_shard", ROOT / "scripts" / "ci_shard.py"
)
assert _spec is not None and _spec.loader is not None
ci_shard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ci_shard)

JOBS = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
LANE_JOBS = {
    "unit": {
        "shard": "unit-shard",
        "needs": {
            "unit-plan",
            "unit-shard",
            "unit-packages",
            "ticketing-package",
            "package-tests",
            "foundation-operator-job-docker",
        },
    },
    "integration": {
        "shard": "integration-shard",
        "needs": {
            "integration-plan",
            "integration-shard",
            "billing-opening-memory",
        },
    },
}


def _count(lane: str) -> int:
    return int(JOBS[LANE_JOBS[lane]["shard"]]["env"]["SHARD_COUNT"])


@pytest.mark.parametrize("lane", sorted(LANE_JOBS))
def test_every_test_file_is_assigned_to_exactly_one_shard(lane: str) -> None:
    count = _count(lane)
    assert ci_shard.verify(lane, count) == []
    files = ci_shard.discover(lane)
    assert len(files) > count
    shards = ci_shard.plan(lane, count)
    assert sorted(f for s in shards for f in s) == files


@pytest.mark.parametrize("lane", sorted(LANE_JOBS))
def test_the_lanes_are_disjoint(lane: str) -> None:
    other = "integration" if lane == "unit" else "unit"
    assert not set(ci_shard.discover("unit")) & set(ci_shard.discover("integration")), (
        other
    )


def test_an_unweighted_file_is_still_assigned() -> None:
    files = ["tests/unit/test_a.py", "tests/unit/test_new.py"]
    shards = ci_shard.split(files, {"tests/unit/test_a.py": 50.0}, 2)
    assert sorted(f for s in shards for f in s) == sorted(files)


@pytest.mark.parametrize("lane", sorted(LANE_JOBS))
def test_the_matrix_matches_the_partition_count(lane: str) -> None:
    job = JOBS[LANE_JOBS[lane]["shard"]]
    assert job["strategy"]["matrix"]["shard"] == list(range(1, _count(lane) + 1))
    assert job["strategy"]["fail-fast"] is False
    assert job["env"]["SHARD"] == "${{ matrix.shard }}"
    plan = JOBS[f"{lane}-plan"]
    runs = "\n".join(s.get("run", "") for s in plan["steps"])
    assert f"verify {lane} --of {_count(lane)}" in runs


@pytest.mark.parametrize("lane", sorted(LANE_JOBS))
def test_the_required_status_contexts_are_gate_jobs_over_every_prerequisite(
    lane: str,
) -> None:
    gate = JOBS[lane]
    assert gate["if"] == "always()"
    assert set(gate["needs"]) == LANE_JOBS[lane]["needs"]
    first = gate["steps"][0]
    for need in gate["needs"]:
        assert f"needs.{need}.result" in json.dumps(first["env"])
    assert 'test "$result" = success' in first["run"]
    assert f"ci_shard.py gate {lane}" in "\n".join(
        s.get("run", "") for s in gate["steps"]
    )
    assert "name" not in gate, "a display name would change the required status context"


@pytest.mark.parametrize("lane", sorted(LANE_JOBS))
def test_shard_artifacts_are_unique_per_shard(lane: str) -> None:
    steps = JOBS[LANE_JOBS[lane]["shard"]]["steps"]
    uploads = [
        s
        for s in steps
        if str(s.get("uses", "")).startswith("actions/upload-artifact@")
        # A step that only shard 1 runs cannot collide with another shard.
        and "matrix.shard == 1" not in str(s.get("if", ""))
    ]
    assert uploads
    assert all("${{ matrix.shard }}" in s["with"]["name"] for s in uploads)
    for step in uploads:
        for line in str(step["with"].get("path", "")).splitlines():
            if line.strip().startswith(f"{lane}-") and "matrix" not in line:
                pytest.fail(f"shared artifact file name: {line}")


# --- every test file of the repository has one lane (D-2269)


def test_every_test_file_of_the_repository_has_exactly_one_lane() -> None:
    assert ci_shard.coverage() == []
    steps = "\n".join(s.get("run", "") for s in JOBS["package-tests"]["steps"])
    assert "ci_shard.py run-packages" in steps
    plan = "\n".join(s.get("run", "") for s in JOBS["unit-plan"]["steps"])
    assert "ci_shard.py coverage" in plan


def test_a_test_file_no_lane_takes_is_named(tmp_path: Path) -> None:
    (tmp_path / ".github/workflows").mkdir(parents=True)
    (tmp_path / ".github/workflows/ci.yml").write_text("jobs: {}\n")
    for name in ("tests/unit/test_a.py", "tools/tests/test_lost.py"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("def test_x(): pass\n")
    assert ci_shard.coverage(tmp_path) == ["tools/tests/test_lost.py: in 0 lanes []"]


def test_the_package_lane_refuses_a_skip_and_a_test_that_did_not_run(
    tmp_path: Path,
) -> None:
    name = "packages/p/tests/test_a.py"
    (tmp_path / name).parent.mkdir(parents=True)
    (tmp_path / name).write_text("def test_x(): pass\ndef test_y(): pass\n")
    junit = tmp_path / "j.xml"
    junit.write_text(
        '<testsuite><testcase classname="packages.p.tests.test_a" name="test_x">'
        "<skipped/></testcase></testsuite>"
    )
    problems, not_run = ci_shard.judge_package([name], junit, tmp_path)
    assert not_run == []
    assert any("skipped" in p for p in problems)
    assert any("test_y" in p for p in problems)


# --- and the lane proof cannot be sidestepped (D-2291)


def test_every_named_package_path_is_run_by_a_job_unit_needs() -> None:
    runs = "\n".join(
        step.get("run", "")
        for job in JOBS["unit"]["needs"]
        for step in JOBS[job]["steps"]
    )
    named = [p for p in ci_shard.named_paths() if p.startswith("packages/")]
    assert named
    for path in named:
        assert re.search(rf"pytest\s+{re.escape(path)}(\s|$)", runs), path


#: Every file that may say of itself "run <folder>/run.sh" and be NOT RUN. A
#: new one is added here by hand, and read by whoever reads the change.
MAY_CALL_ITSELF_EQUIPMENT = [
    "packages/dotmac-connector-genieacs/tests/test_real_server.py",
    "packages/dotmac-connector-routeros/tests/test_real_router.py",
    "tests/scenarios/test_usage_measures.py",
    "tests/test_app_keys_container.py",
    "tests/test_preview_lock_pg.py",
    "tests/test_preview_seal_pg.py",
    "tests/unit/test_deploy_agent_engine_docker.py",
    "tests/unit/test_deploy_engine_docker.py",
    "tests/unit/test_foundation_backup_empty_machine_docker.py",
    "tests/unit/test_foundation_backup_encryption_docker.py",
    "tests/unit/test_foundation_backup_mongo_docker.py",
    "tests/unit/test_foundation_backup_offsite_docker.py",
    "tests/unit/test_foundation_backup_proofs_docker.py",
    "tests/unit/test_foundation_backup_rehearsal_docker.py",
    "tests/unit/test_foundation_backup_review_docker.py",
    "tests/unit/test_foundation_backup_second_review_docker.py",
    "tests/unit/test_foundation_backup_ssh_docker.py",
    "tests/unit/test_foundation_dataset_backup_docker.py",
    "tests/unit/test_foundation_dataset_backup_image_docker.py",
    "tests/unit/test_ui_browser_layout.py",
]


def test_only_these_files_may_call_themselves_equipment() -> None:
    says = re.compile(r"""["']run [\w./-]+/run\.sh""")
    own = Path(__file__).relative_to(ROOT).as_posix()  # its made-up reasons
    assert [
        name
        for name in ci_shard.all_test_files()
        if name != own and says.search((ROOT / name).read_text(encoding="utf-8"))
    ] == MAY_CALL_ITSELF_EQUIPMENT
    # of the package lane's excuse, the two real ones
    assert [
        name for name in ci_shard.all_test_files() if ci_shard.equipment_script(name)
    ] == [
        "packages/dotmac-connector-genieacs/tests/test_real_server.py",
        "packages/dotmac-connector-routeros/tests/test_real_router.py",
    ]


def _stray_tests(repo: Path) -> list[str]:
    """Test-named files outside every `tests` folder that hold tests: no lane
    looks there. A function that says it hands back a value is a helper."""
    found = []
    for path in repo.rglob("*.py"):
        parts = path.relative_to(repo).parts
        if (
            "tests" in parts[:-1]
            or any(
                fnmatch.fnmatch(part, pattern)
                for part in parts[:-1]
                for pattern in ci_shard.NORECURSE
            )
            or not any(fnmatch.fnmatch(path.name, p) for p in ci_shard.PATTERNS)
        ):
            continue
        body = ast.parse(path.read_text(encoding="utf-8")).body
        body += [
            inner
            for node in body
            if isinstance(node, ast.ClassDef) and node.name.startswith("Test")
            for inner in node.body
        ]
        if any(
            isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
            and node.name.startswith("test_")
            and (node.returns is None or ast.unparse(node.returns) == "None")
            for node in body
        ):
            found.append("/".join(parts))
    return sorted(found)


def test_no_test_stands_outside_a_tests_folder() -> None:
    assert _stray_tests(ROOT) == []


def test_a_test_outside_a_tests_folder_is_named(tmp_path: Path) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/test_tool.py").write_text("def test_side() -> bool: ...\n")
    (tmp_path / "scripts/test_lost.py").write_text("def test_x() -> None: ...\n")
    assert _stray_tests(tmp_path) == ["scripts/test_lost.py"]


# --- level runs are a diagnosis and can never count as the required checks

LEVELS_WORKFLOW = yaml.safe_load(
    (ROOT / ".github/workflows/test-levels.yml").read_text(encoding="utf-8")
)
_levels_spec = importlib.util.spec_from_file_location(
    "test_levels_script", ROOT / "scripts" / "test_levels.py"
)
assert _levels_spec is not None and _levels_spec.loader is not None
levels = importlib.util.module_from_spec(_levels_spec)
_levels_spec.loader.exec_module(levels)


def test_a_level_run_has_no_required_check_name() -> None:
    for key, job in LEVELS_WORKFLOW["jobs"].items():
        assert key not in LANE_JOBS
        assert job.get("name", key).split()[0] not in LANE_JOBS
    assert set(LEVELS_WORKFLOW[True]) == {"workflow_dispatch", "push"}
    assert LEVELS_WORKFLOW[True]["push"]["branches"] == ["diagnose/**"]
    assert LEVELS_WORKFLOW["permissions"] == {"contents": "read"}
    chosen = LEVELS_WORKFLOW["jobs"]["level-plan"]["steps"][-1]["env"]["LEVEL"]
    assert LEVELS_WORKFLOW["concurrency"]["group"].endswith(chosen)


def test_the_levels_give_each_file_once() -> None:
    held: list[str] = []
    for level in levels.LEVELS:
        files, _ = levels.plan(level)
        held += [name for part in files.values() for name in part]
    every, left_out = levels.plan("all")
    assert sorted(held) == sorted(name for part in every.values() for name in part)
    assert len(held) == len(set(held))
    assert sorted([*held, *levels.plan("all")[1]]) == ci_shard.all_test_files()
    assert left_out == [
        "tests/compatibility/test_browser_document_policy.py",
        "tests/test_billing_opening_import_memory.py",
        "tests/unit/test_foundation_backup_client_docker.py",
    ]


def test_an_unknown_level_is_refused() -> None:
    with pytest.raises(ValueError, match="a level is one of"):
        levels.plan("unnamed")


# --- the applications not composed yet are said, never skipped


def test_the_applications_not_made_yet_are_listed_for_every_gate(
    tmp_path: Path,
) -> None:
    said = ci_shard.not_made()
    assert [line.split(":")[1] for line in said] == ["erp", "sub", "third"]
    assert ci_shard.not_made(tmp_path) == []
    _tree(tmp_path, {"tests/composition_declared.py": "APPLICATIONS = built()\n"})
    with pytest.raises(ValueError, match="as a literal"):
        ci_shard.not_made(tmp_path)


# --- a chosen list is strict: absent, skipped or missing is red


def _listed_run(tmp: Path, cases: str, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    name = "tests/test_a.py"
    _tree(tmp, {name: "def test_x(): pass\ndef test_y(): pass\n"})
    monkeypatch.setattr(levels, "RUNS", {"R9": {"first": (name,), "then": ()}})
    results = tmp / "results"
    results.mkdir()
    (results / "junit.xml").write_text(
        '<testsuites><testsuite><properties><property name="commit" value="abc"/>'
        f"</properties>{cases}</testsuite></testsuites>"
    )
    return levels.chosen_problems(
        levels.chosen("R9", "first", tmp), results, "abc", tmp
    )


def _case(name: str, inside: str = "") -> str:
    return f'<testcase classname="tests.test_a" name="{name}">{inside}</testcase>'


@pytest.mark.parametrize(
    "second, said",
    [
        (_case("test_y"), None),
        ("", "did not run"),
        (_case("test_y", '<skipped message="run kit/run.sh"/>'), "skipped"),
        (_case("test_y", '<skipped type="pytest.xfail" message="no"/>'), "skipped"),
        (_case("test_y", '<failure message="no"/>'), "failure"),
        (_case("test_y", '<error message="no"/>'), "error"),
    ],
)
def test_every_case_of_a_chosen_list_must_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second: str, said: str | None
) -> None:
    problems = _listed_run(tmp_path, _case("test_x[1]") + second, monkeypatch)
    assert len(problems) == (0 if said is None else 1), problems
    assert said is None or said in problems[0]


def test_a_chosen_list_naming_an_absent_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="does not hold"):
        levels.chosen("R1", repo=tmp_path)
    with pytest.raises(ValueError, match="no such list"):
        levels.chosen("R4")


def test_the_workflow_offers_each_chosen_list_and_runs_it_in_order() -> None:
    offered = LEVELS_WORKFLOW[True]["workflow_dispatch"]["inputs"]["level"]["options"]
    assert set(offered) == {"all", *levels.LEVELS, levels.STEPS_RUN, *levels.RUNS}
    jobs = LEVELS_WORKFLOW["jobs"]

    def walk(job: str, stage: str) -> tuple[list[dict], str]:
        held = jobs[job]["steps"]
        at = next(
            i
            for i, step in enumerate(held)
            if f'chosen-gate "$LEVEL" {stage}' in step.get("run", "")
        )
        return held[: at + 1], held[at]["run"]

    for job, stage in (("chosen", "first"), ("chosen-then", "then")):
        before, run = walk(job, stage)
        assert not any("if" in s for s in before)
        assert "--continue-on-collection-errors" in run
        assert " -x" not in run and 'exit "$code"' in run
    # the journeys need a green first stage; one of their jobs stops no other
    then = jobs["chosen-then"]
    assert then["needs"] == ["level-plan", "chosen"]
    assert not re.search(r"always|cancelled|failure|success", then["if"])
    assert then["strategy"]["fail-fast"] is False
    step = walk("chosen-then", "then")[0][-1]
    assert step["timeout-minutes"] < then["timeout-minutes"]


def test_the_jobs_of_the_journeys_hold_every_file_once() -> None:
    held = levels.jobs_of("R1")
    files = [name for names in held.values() for name in names]
    assert sorted(files) == sorted(levels.chosen("R1", "then"))
    assert max(map(len, held.values())) <= 3
    # the sets of modules wait for no list: jobs beside it, one for each part,
    # and the workflow says which
    beside, count = levels.beside("R1"), levels.SETS_IN
    sets = [f"sets-{n}-of-{count}" for n in range(1, count + 1)]
    assert list(beside) == [*sets, "isolation"]
    assert all(beside[name] == levels.chosen("R1", "sets") for name in sets)
    assert levels.beside("R3") == {}
    said = [name for name, _, _ in levels.verdict("R1", Path("none"), "abc")]
    assert said == [
        "first",
        *(f"then-{j}" for j in held),
        *(f"part-{p}" for p in beside),
    ]
    run = _runs(LEVELS_WORKFLOW["jobs"]["chosen-part"])
    assert 'export COMPOSITIONS_PART="${PART#sets-}"' in run


def test_the_journeys_do_not_wait_for_the_isolation_case() -> None:
    """Run 52614095835 held every journey back for it."""
    file = "tests/test_self_composed_reference_app.py"
    case = "test_tenant_tables_are_isolated"
    waited = levels.waited_for("R1")
    # the steps and the start-up are still waited for
    assert waited[file] == ci_shard._test_names(ROOT / file) - {case}
    assert {
        "test_every_lineage_resolves_to_one_applied_head",
        "test_a_second_upgrade_changes_nothing",
        "test_the_composed_app_starts_and_is_healthy",
    } <= waited[file]
    # every other file of the first stage whole; what is left out runs beside
    for name in levels.chosen("R1", "first"):
        assert name == file or waited[name] == ci_shard._test_names(ROOT / name)
    assert levels.first_given("R1") == [
        *levels.chosen("R1", "first"),
        f"--deselect={file}::{case}",
    ]
    assert levels.beside("R1")["isolation"] == [f"{file}::{case}"]
    assert "part-isolation" in {n for n, _, _ in levels.verdict("R1", Path("x"), "a")}


def _aside(tmp: Path, monkeypatch: pytest.MonkeyPatch, *cases: str) -> str:
    name = "tests/test_a.py"
    _tree(tmp, {name: "def test_x(): pass\ndef test_y(): pass\n"})
    monkeypatch.setattr(levels, "RUNS", {"R9": {"first": (name,)}})
    monkeypatch.setattr(levels, "PARTS", {})
    monkeypatch.setattr(levels, "ASIDE", {"R9": (name, {"apart": cases})})
    return name


def test_a_red_case_put_aside_leaves_the_first_job_green_and_the_verdict_red(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _aside(tmp_path, monkeypatch, "test_y")
    results = tmp_path / "results"

    def left(folder: str, case: str, code: str) -> None:
        (results / folder).mkdir(parents=True)
        (results / folder / "junit.xml").write_text(
            '<testsuites><testsuite><properties><property name="commit" '
            f'value="abc"/></properties>{case}</testsuite></testsuites>'
        )
        (results / folder / "exit").write_text(f"{code}\n")

    def said() -> list[tuple[str, str]]:
        rows = levels.verdict("R9", results, "abc", tmp_path)
        return [(name, how) for name, how, _ in rows]

    left("first", _case("test_x"), "0")
    # it never ran: that is no pass
    assert said() == [("first", "passed"), ("part-apart", "no verdict")]
    left("part-apart", _case("test_y", '<failure message="no"/>'), "1")
    assert said() == [("first", "passed"), ("part-apart", "not passed")]


def test_a_case_put_aside_wrongly_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for cases, said in (
        (("test_gone",), "does not hold"),
        (("test_x", "test_x"), "twice"),
        (("test_x", "test_y"), "leaves no case"),
    ):
        _aside(tmp_path, monkeypatch, *cases)
        with pytest.raises(ValueError, match=said):
            levels.beside("R9", tmp_path)


def test_a_journey_no_job_names_runs_in_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b, c = (f"tests/test_{x}.py" for x in "abc")
    _tree(tmp_path, dict.fromkeys((a, b, c), "def test_x(): pass\n"))
    monkeypatch.setattr(levels, "RUNS", {"R9": {"first": (a,), "then": (b, c)}})
    monkeypatch.setattr(levels, "JOBS", {"R9": {"one": (b,)}})
    assert levels.jobs_of("R9", tmp_path) == {"one": [b], "rest": [c]}
    # a job that never started has no verdict of its own
    rows = levels.verdict("R9", tmp_path / "none", "abc", tmp_path)
    assert [(name, how) for name, how, _ in rows] == [
        ("first", "no verdict"),
        ("then-one", "no verdict"),
        ("then-rest", "no verdict"),
    ]
    for held, said in (
        ({"one": (a,)}, "does not name"),
        ({"one": (b,), "two": (b,)}, "twice"),
    ):
        monkeypatch.setattr(levels, "JOBS", {"R9": held})
        with pytest.raises(ValueError, match=said):
            levels.jobs_of("R9", tmp_path)


def test_a_chosen_stage_without_a_file_is_refused() -> None:
    with pytest.raises(ValueError):
        levels.chosen("R2", "sets")


def _parted(tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first, walks = "tests/test_a.py", "tests/test_b.py"
    _tree(
        tmp,
        {
            first: "def test_x(): pass\n",
            walks: "def test_p(): pass\ndef test_q(): pass\ndef test_new(): pass\n",
        },
    )
    monkeypatch.setattr(levels, "RUNS", {"R9": {"first": (first,)}})
    held = {"one": ("test_p",), "two": ("test_q",)}
    monkeypatch.setattr(levels, "PARTS", {"R9": (walks, held)})


def test_a_case_no_part_names_runs_in_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _parted(tmp_path, monkeypatch)
    assert levels.parts_of("R9", tmp_path) == {
        "one": ["test_p"],
        "two": ["test_q"],
        "rest": ["test_new"],
    }
    walks = levels.PARTS["R9"][0]
    for held, said in (
        ({"one": ("test_gone",)}, "does not hold"),
        ({"one": ("test_p",), "two": ("test_p",)}, "twice"),
    ):
        monkeypatch.setattr(levels, "PARTS", {"R9": (walks, held)})
        with pytest.raises(ValueError, match=said):
            levels.parts_of("R9", tmp_path)


def test_a_part_that_was_cut_off_has_no_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancelled pytest still writes the cases it had: that report alone, and
    a walk with some of its values, must not read as passed."""
    _parted(tmp_path, monkeypatch)
    results = tmp_path / "results"

    def left(name: str, case: str, code: str | None, inside: str = "") -> None:
        folder = results / name
        folder.mkdir(parents=True)
        where = "tests.test_a" if name == "first" else "tests.test_b"
        (folder / "junit.xml").write_text(
            '<testsuites><testsuite><properties><property name="commit" '
            f'value="abc"/></properties><testcase classname="{where}" '
            f'name="{case}">{inside}</testcase></testsuite></testsuites>'
        )
        if code is not None:
            (folder / "exit").write_text(f"{code}\n")

    def said() -> dict[str, str]:
        rows = levels.verdict("R9", results, "abc", tmp_path)
        return {name: how for name, how, _ in rows}

    left("first", "test_x", "0")
    left("part-one", "test_p[1]", None)  # killed with the step
    left("part-two", "test_q[1]", "2")  # interrupted
    # part-rest never started
    assert said() == {
        "first": "passed",
        "part-one": "no verdict",
        "part-two": "no verdict",
        "part-rest": "no verdict",
    }
    (results / "part-one" / "exit").write_text("0\n")
    (results / "part-two" / "exit").write_text("1\n")
    left("part-rest", "test_new", "0", '<skipped message="no"/>')
    assert said() == {
        "first": "passed",
        "part-one": "passed",
        "part-two": "not passed",
        "part-rest": "not passed",
    }


@pytest.mark.parametrize(
    "more, said",
    [
        ({}, "passed"),
        ({"missing": ["tests/test_b.py::test_p"]}, "not passed"),
        ({"commit": "abd"}, "not passed"),
        ({"exit": ""}, "not passed"),
        ({"collected": 2}, "not passed"),
        ({"expected": []}, "not passed"),
        ({"given": ["tests/test_b.py"]}, "not passed"),
        ({"reports": {"junit.xml": "0"}}, "not passed"),
        (None, "not passed"),
    ],
)
def test_a_declared_part_without_a_mark_counts_by_its_record_alone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    more: dict[str, Any] | None,
    said: str,
) -> None:
    """pytest given ``file::case`` or --deselect never marks its report, so no
    part of R1 or R2 could pass, nor the first job of R1."""
    _parted(tmp_path, monkeypatch)
    folder = tmp_path / "results" / "part-one"
    folder.mkdir(parents=True)
    (folder / "exit").write_text("0\n")
    report = folder / "junit.xml"
    report.write_text(
        '<testsuites><testsuite><testcase classname="tests.test_b" '
        'name="test_p[1]"/></testsuite></testsuites>'
    )
    if more is not None:
        record = {
            "commit": "abc",
            "exit": "0",
            "collected": 0,
            "expected": ["tests/test_b.py::test_p[#1]"],
            "missing": [],
            "given": ["tests/test_b.py::test_p"],
            "reports": {"junit.xml": hashlib.sha256(report.read_bytes()).hexdigest()},
        }
        (folder / "job-part-one.json").write_text(json.dumps(record | more))
    rows = levels.verdict("R9", tmp_path / "results", "abc", tmp_path)
    assert {name: how for name, how, _ in rows}["part-one"] == said


def test_the_parts_start_whatever_else_is_red_and_the_verdict_reads_all() -> None:
    jobs = LEVELS_WORKFLOW["jobs"]
    part, verdict = jobs["chosen-part"], jobs["chosen-verdict"]
    # one job takes the database steps first: red there, no part starts, for
    # every one of them would stop at the same step
    assert part["needs"] == ["level-plan", "chosen-steps"]
    assert not re.search(r"always|cancelled|failure|success", part["if"])
    steps = jobs["chosen-steps"]
    assert steps["needs"] == ["level-plan"] and steps["if"] == part["if"]
    assert "make test-db-up" in _runs(steps) and "pytest" not in _runs(steps)
    _one_job_for_each_application(steps)
    # what has parts has steps to wait for
    assert {run for run in levels.RUNS if levels.beside(run)} <= set(levels.STEPS_OF)
    assert part["strategy"]["fail-fast"] is False
    assert set(verdict["needs"]) == {
        "level-plan",
        "chosen",
        "chosen-then",
        "chosen-part",
    }
    assert verdict["if"].startswith("always()")
    (walk,) = (s for s in part["steps"] if " part " in s.get("run", ""))
    assert walk["timeout-minutes"] < part["timeout-minutes"]
    # how pytest ended is written after it, in every step the verdict reads
    for step in [*jobs["chosen"]["steps"], *jobs["chosen-then"]["steps"], walk]:
        if "--junitxml" in (run := step.get("run", "")):
            assert run.index("--junitxml") < run.index('echo "$code" >')
            assert '/exit"' in run


def _one_job_for_each_application(job: dict[str, Any]) -> None:
    """Every fault of each of them is listed: none stops or hides another."""
    assert job["strategy"]["fail-fast"] is False
    assert job["strategy"]["matrix"] == {
        "application": "${{ fromJSON(needs.level-plan.outputs.steps) }}"
    }
    assert job["env"]["APPLICATION"] == "${{ matrix.application }}"
    (taken,) = (s for s in job["steps"] if "scripts.every_step" in s.get("run", ""))
    assert '"$APPLICATION"' in taken["run"]
    assert "continue-on-error" not in taken and "||" not in taken["run"]
    assert taken["timeout-minutes"] < job["timeout-minutes"]
    (kept,) = (
        s
        for s in job["steps"]
        if s.get("with", {}).get("name", "").startswith("every-step-")
    )
    assert "matrix.application" in kept["with"]["name"]


def test_whose_steps_a_run_takes(capsys: pytest.CaptureFixture[str]) -> None:
    """D-2587 stopped the staff application and the ERP, never everything."""
    from scripts.every_step import APPLICATIONS

    assert set(levels.STEPS_OF) <= {levels.STEPS_RUN, *levels.RUNS}
    assert {n for held in levels.STEPS_OF.values() for n in held} <= set(APPLICATIONS)
    assert {"everything", "staff", "erp"} <= set(levels.STEPS_OF[levels.STEPS_RUN])
    # each application of a folder and each set the journeys migrate has a name
    inis = {
        str(path.relative_to(ROOT))
        for place in ("app/*/alembic.ini", "tests/scenarios/*.ini")
        for path in ROOT.glob(place)
    }
    assert {ini for ini in APPLICATIONS.values() if ini} == inis
    # R1's journeys install every set that stands beside them
    beside = {n for n, ini in APPLICATIONS.items() if ini and "scenarios" in ini}
    assert beside <= set(levels.STEPS_OF["R1"])
    assert levels.main(["steps", "R0"]) == 0
    assert capsys.readouterr().out == 'steps=["everything", "staff", "erp"]\n'
    assert levels.main(["steps", "R3"]) == 0
    assert capsys.readouterr().out == "steps=\n"
    assert levels.main(["steps", "R9"]) == 2


def test_the_run_of_every_step_migrates_nothing_before_it() -> None:
    """R0 looks at the steps themselves; it is no list of files."""
    assert levels.STEPS_RUN not in levels.RUNS
    job = LEVELS_WORKFLOW["jobs"]["every-step"]
    assert job["if"] == f"needs.level-plan.outputs.level == '{levels.STEPS_RUN}'"
    said = _runs(job)
    assert "test-db-up" not in said and "alembic upgrade" not in said
    _one_job_for_each_application(job)


def test_coverage_of_what_changed_is_shown_and_refuses_nothing(
    tmp_path: Path,
) -> None:
    data = tmp_path / "coverage.json"
    data.write_text('{"files": {}}')
    assert levels.main(["coverage-report", "--data", str(data), "--base", "none"]) == 0
    report = next(
        s
        for s in LEVELS_WORKFLOW["jobs"]["chosen-coverage"]["steps"]
        if "BASE" in s.get("env", {})
    )
    assert report["continue-on-error"] is True
    # every measured job hands in what it covered
    for name in ("chosen", "chosen-then"):
        steps = LEVELS_WORKFLOW["jobs"][name]["steps"]
        assert any("COVERAGE_FILE=" in s.get("run", "") for s in steps)
        (kept,) = (
            s
            for s in steps
            if s.get("with", {}).get("name", "").startswith("coverage-")
        )
        assert kept["continue-on-error"] is True


def test_every_job_hands_in_a_record_and_the_last_keeps_the_evidence() -> None:
    jobs = LEVELS_WORKFLOW["jobs"]
    # the list of cases is made before the first one runs, in the same step and
    # so with the same settings; how it ended comes after
    ran = {"diagnose": 3, "chosen": 1, "chosen-then": 1, "chosen-part": 1}
    for name, count in ran.items():
        steps = [
            s["run"]
            for s in jobs[name]["steps"]
            if "component_register.py begin " in s.get("run", "")
        ]
        assert len(steps) == count, name
        for run in steps:
            said = [
                run.index(words)
                for words in ("register.py begin ", "code=0", "|| code=$?")
            ] + [run.index("register.py end "), run.index('exit "$code"')]
            assert said == sorted(said), name
    # what hands no record in: the plan, the reports over all, and R0's list
    steps = _runs(jobs["chosen-steps"])
    assert 'steps "steps-$APPLICATION"' in steps
    for name in ("chosen-verdict", "diagnose-result"):
        *_, gate, kept, held = jobs[name]["steps"]
        assert 'echo "$code" > "$RUNNER_TEMP/gate"' in gate["run"]
        assert 'exit "$code"' in gate["run"]
        assert "component_register.py evidence " in kept["run"]
        assert '--gate "$gate"' in kept["run"]
        # it runs after a red verdict too, and changes none
        assert kept["if"] == held["if"] == "always()"
        assert kept["continue-on-error"] is True
        assert held["with"]["name"].startswith("evidence-")
    fetched = [
        s["with"]["pattern"].split("*")[0]
        for s in jobs["chosen-verdict"]["steps"]
        if "pattern" in s.get("with", {})
    ]
    assert fetched == ["diagnose-", "every-step-"]


def test_a_run_declares_every_job_the_workflow_starts() -> None:
    for run in levels.RUNS:
        jobs = [job.name for job in levels.declared(run)]
        beside = levels.beside(run)
        assert jobs == [
            *(f"steps-{name}" for name in levels.STEPS_OF.get(run, ()) if beside),
            *(name for name, _, _ in levels.verdict(run, Path("none"), "abc")),
        ]
        given = {job.name: list(job.given) for job in levels.declared(run)}
        assert given.get("first", []) == levels.first_given(run)
        for part, words in beside.items():
            assert given[f"part-{part}"] == words
        for name, files in levels.jobs_of(run).items():
            assert given[f"then-{name}"] == files
    rows = levels.matrix("T1")
    assert [(j.name, j.database) for j in levels.declared("T1")] == [
        (f"{row['lane']}-{row['shard']}", row["database"]) for row in rows
    ]
    assert sorted(f for j in levels.declared("T1") for f in j.given) == sorted(
        f for held in levels.plan("T1")[0].values() for f in held
    )


def test_the_configuration_of_a_case_is_the_application_it_starts(
    tmp_path: Path,
) -> None:
    _tree(
        tmp_path,
        {
            "app/staff/assembly.py": "",
            "tests/helper.py": "from app.staff.main import app\n",
            "tests/test_a.py": "from tests.helper import app\n",
            "tests/test_b.py": "from app.assembly import assembly\n",
            "tests/test_c.py": "import json\n",
        },
    )
    said = [levels.configuration_of(f"tests/test_{n}.py", tmp_path) for n in "abc"]
    assert said == ["app.staff", "app", "bare"]


# --- a test that starts a small application is not left to the last level


def _tree(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)


@pytest.mark.parametrize(
    "starts",
    [
        "from app.staff.main import app\n",
        "from app.erp.main import app\n",
        "from tests.composition_x import SET\n",
        "from tests import composition_x\n",
        'RUN = [ROOT / "tests" / "composition_x.py"]\n',
        'RUN = ["-m", "tests.scenarios.staff_road"]\n',
        "from tests.scenarios.reference_road import walk\n",
        "from tests.scenarios.helper import walk\n",
        "from tests.scenarios.test_other import walk\n",
    ],
)
def test_a_small_application_is_read_from_what_a_test_imports(
    tmp_path: Path, starts: str
) -> None:
    road = "from tests.scenarios.reference_road import walk\n"
    _tree(
        tmp_path,
        {
            "tests/composition_x.py": "SET = 1\n",
            "tests/scenarios/staff_road.py": "",
            "tests/scenarios/reference_road.py": "",
            "tests/scenarios/helper.py": road,
            "tests/scenarios/test_other.py": road,
            "tests/unit/test_small.py": starts,
        },
    )
    assert levels.level_of("tests/unit/test_small.py", tmp_path) == "T3"


def test_a_word_alone_starts_no_small_application(tmp_path: Path) -> None:
    _tree(
        tmp_path,
        {
            "tests/composition_x.py": "",
            "tests/unit/test_plain.py": (
                '"""Says composition_x.py and app.staff in passing."""\n'
                "from dotmac_kernel.composition_schema import thing\n"
            ),
        },
    )
    assert levels.level_of("tests/unit/test_plain.py", tmp_path) == "T4"


def test_a_scenario_still_to_be_named_is_a_finding(tmp_path: Path) -> None:
    _tree(
        tmp_path,
        {
            "tests/composition_x.py": "",
            "tests/scenarios/test_small.py": "from tests import composition_x\n",
            "tests/scenarios/test_books_close.py": "",
            "tests/scenarios/test_other.py": "",
        },
    )
    assert levels.unnamed_scenarios(tmp_path) == [
        "tests/scenarios/test_books_close.py",
        "tests/scenarios/test_small.py",
    ]
    assert levels.level_of("tests/scenarios/test_books_close.py", tmp_path) == "T3"


def test_no_scenario_of_the_tree_is_still_to_be_named() -> None:
    assert levels.unnamed_scenarios() == []


# --- what the relationship cases proved is registered, outside every gate


def _runs(job: dict) -> str:
    return "\n".join(step.get("run", "") for step in job["steps"])


def test_the_shards_that_record_cases_must_hand_them_in() -> None:
    parts = ci_shard.plan("integration", _count("integration"))
    numbers = ci_shard.recording_shards(parts)
    assert numbers
    assert all("tests/test_every_kind.py" in parts[n - 1] for n in numbers)
    assert ci_shard.recording_shards([["tests/unit/test_case_results.py"]]) == []
    steps = JOBS["integration-shard"]["steps"]
    run = next(s for s in steps if s.get("id") == "identity_integration")
    assert run["env"]["DOTMAC_CASE_RESULTS"].endswith("${{ matrix.shard }}.json")
    assert run["env"]["DOTMAC_CASE_RUN"]
    kept = next(
        s for s in steps if "case-results-" in s.get("with", {}).get("name", "")
    )
    assert kept["if"] == "always()"


@pytest.mark.parametrize(
    "uses, records",
    [
        ("from tests.scenarios.run import proves\nwith proves(1):\n    pass\n", True),
        ("from tests.scenarios import run\nwith run.proves(1):\n    pass\n", True),
        ("import tests.scenarios.run as r\nwith r.proves(1):\n    pass\n", True),
        ("from tests.scenarios.again import proves\nx = proves\n", True),
        ("from tests.scenarios.again import walk\nwalk()\n", True),
        ("from tests.scenarios.run import proves\n", False),
        ("from tests.scenarios.run import pair\npair()\n", False),
        ("from tests.scenarios import run\nrun.pair()\n", False),
    ],
)
def test_the_recorder_is_followed_through_helpers(
    tmp_path: Path, uses: str, records: bool
) -> None:
    _tree(
        tmp_path,
        {
            "tests/scenarios/run.py": (
                "from dotmac_kernel.testing import case_results\n"
                "def proves(x):\n    return case_results.recorded(x, x)\n"
                "def pair():\n    pass\n"
            ),
            "tests/scenarios/again.py": (
                "from tests.scenarios.run import proves\ndef walk():\n    proves(1)\n"
            ),
            "tests/scenarios/test_a.py": uses,
        },
    )
    assert ci_shard.records_cases("tests/scenarios/test_a.py", tmp_path) is records


@pytest.mark.parametrize(
    "cases, said",
    [
        ('<testcase name="test_x"/>', ""),
        ("", "in no report"),
        ('<testcase name="test_x"><skipped message="why"/></testcase>', "ran no case"),
        (
            '<testcase name="test_x"/><testcase name="test_y"><skipped/></testcase>',
            "without a reason",
        ),
        (
            '<testcase name="test_x"/><testcase name="test_y">'
            '<skipped message="TEST_DATABASE_URL not set"/></testcase>',
            "no database",
        ),
        (
            '<testcase name="test_x"/><testcase name="test_y">'
            '<skipped message="payroll-only proof"/></testcase>',
            "",
        ),
    ],
)
def test_a_file_that_ran_no_case_or_skips_without_cause_is_refused(
    tmp_path: Path, cases: str, said: str
) -> None:
    name = "tests/test_a.py"
    _tree(tmp_path, {name: "def test_x(): pass\ndef test_y(): pass\n"})
    junit = tmp_path / "j.xml"
    junit.write_text(
        "<testsuite>"
        + cases.replace("<testcase ", '<testcase classname="tests.test_a" ')
        + "</testsuite>"
    )
    problems, _ = ci_shard.judge_files([name], [junit], tmp_path)
    assert [said in p for p in problems] == ([True] if said else [])


def test_every_skip_is_put_in_the_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    junit, summary = tmp_path / "j.xml", tmp_path / "s.md"
    junit.write_text(
        '<testsuite><testcase classname="tests.test_a" name="test_x"/>'
        '<testcase classname="tests.test_a" name="test_y">'
        '<skipped message="payroll only"/></testcase></testsuite>'
    )
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    ci_shard.tell_skips([junit])
    assert summary.read_text() == "- SKIPPED tests.test_a::test_y: payroll only\n"


def test_a_parameter_is_a_digest_in_the_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    junit, summary = tmp_path / "j.xml", tmp_path / "s.md"
    junit.write_text(
        '<testsuite><testcase classname="tests.test_a" name="test_y[planted::[1]]">'
        '<skipped message="payroll only"/></testcase></testsuite>'
    )
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    ci_shard.tell_skips([junit])
    said = summary.read_text()
    assert re.fullmatch(
        r"- SKIPPED tests\.test_a::test_y\[#[0-9a-f]{12}\]: payroll only\n", said
    )
    assert "planted" not in said + capsys.readouterr().out
    # two values stay two cases, and what is no name of code says nothing
    one, two = (ci_shard.safe_case(f"a.py::test_y[{n}]") for n in "12")
    assert one != two
    assert ci_shard.safe_case("no name [x]").startswith("unnamed[#")


def test_imported_tests_that_are_all_skipped_are_not_green(tmp_path: Path) -> None:
    name = "tests/test_a.py"
    _tree(tmp_path, {name: "from tests.kit import test_x\n"})
    junit = tmp_path / "j.xml"
    junit.write_text(
        '<testsuite><testcase classname="tests.test_a" name="test_x">'
        '<skipped message="not here"/></testcase></testsuite>'
    )
    problems, _ = ci_shard.judge_files([name], [junit], tmp_path)
    assert ["ran no case" in p for p in problems] == [True]


@pytest.mark.parametrize(
    "why, not_run, problem",
    [
        ("run kit/run.sh: no images", 1, False),
        ("run kit/run.sh", 1, False),
        ("run gone/run.sh: no images", 0, True),
        ("needs a thing", 0, True),
    ],
)
def test_declared_equipment_is_not_run_and_never_green(
    tmp_path: Path, why: str, not_run: int, problem: bool
) -> None:
    name = "tests/test_a.py"
    _tree(tmp_path, {name: "def test_x(): pass\n", "tests/kit/run.sh": ""})
    junit = tmp_path / "j.xml"
    junit.write_text(
        '<testsuite><testcase classname="tests.test_a" name="test_x">'
        f'<skipped message="{why}"/></testcase></testsuite>'
    )
    problems, listed = ci_shard.judge_files([name], [junit], tmp_path)
    assert (len(listed), bool(problems)) == (not_run, problem)


@pytest.mark.parametrize(
    "jobs, name, needs",
    [
        (JOBS, "register-results", ["integration-shard"]),
        (None, "diagnose-register", ["level-plan", "diagnose"]),
    ],
    ids=["full", "level"],
)
def test_a_registration_is_a_job_of_its_own(jobs, name, needs) -> None:
    jobs = jobs or LEVELS_WORKFLOW["jobs"]
    job = jobs[name]
    assert job["needs"] == needs
    assert "cancelled()" in job["if"]
    assert not any(name in other.get("needs", []) for other in jobs.values())
    said = _runs(job)
    for part in (
        "dotmac_kernel.testing.case_results",
        "composition_case.py together",
        "--pages-to",
    ):
        assert part in said


def test_the_registration_knows_the_shard_count() -> None:
    job = JOBS["register-results"]
    assert job["env"]["SHARD_COUNT"] == str(_count("integration"))


def test_the_weights_file_is_well_formed() -> None:
    data = json.loads(ci_shard.WEIGHTS.read_text())
    for lane in LANE_JOBS:
        assert data[lane]
        assert all(isinstance(v, int | float) and v >= 0 for v in data[lane].values())


# --- sensitivity: the node-id gate must fail when a shard drops or doubles a test


def _lane(
    tmp: Path, plan: list[str], shards: list[list[str]], cases: list[int]
) -> tuple[Path, Path]:
    (tmp / "plan").mkdir()
    (tmp / "s").mkdir()
    (tmp / "plan" / "p.txt").write_text("\n".join(plan) + "\n")
    for i, nodes in enumerate(shards, 1):
        (tmp / "s" / f"unit-nodeids-{i}.txt").write_text(
            "\n".join(nodes) + "\n\n2 tests collected in 0.1s\n"
        )
        body = "".join(
            '<testcase classname="c" name="n"/>' for _ in range(cases[i - 1])
        )
        (tmp / "s" / f"unit-junit-{i}.xml").write_text(
            f"<testsuites><testsuite>{body}</testsuite></testsuites>"
        )
    return tmp / "plan" / "p.txt", tmp / "s"


NODES = [
    "tests/unit/test_a.py::test_1",
    "tests/unit/test_a.py::test_2[x y]",
    "tests/unit/test_b.py::test_3",
]


def test_the_gate_accepts_an_exact_cover(tmp_path: Path) -> None:
    plan, shards = _lane(tmp_path, NODES, [NODES[:2], NODES[2:]], [2, 1])
    assert ci_shard.gate(plan, shards, "unit") == []


def test_the_gate_detects_a_dropped_node(tmp_path: Path) -> None:
    plan, shards = _lane(tmp_path, NODES, [NODES[:2], []], [2, 0])
    problems = ci_shard.gate(plan, shards, "unit")
    assert any("dropped" in p for p in problems)


def test_the_gate_detects_a_node_run_twice(tmp_path: Path) -> None:
    plan, shards = _lane(tmp_path, NODES, [NODES[:2], NODES[1:]], [2, 2])
    assert any("collected by" in p for p in ci_shard.gate(plan, shards, "unit"))


def test_the_gate_detects_an_unexpected_node(tmp_path: Path) -> None:
    plan, shards = _lane(tmp_path, NODES[:2], [NODES[:2], NODES[2:]], [2, 1])
    assert any(
        "not in the unsharded set" in p for p in ci_shard.gate(plan, shards, "unit")
    )


def test_the_gate_detects_collected_but_not_executed(tmp_path: Path) -> None:
    plan, shards = _lane(tmp_path, NODES, [NODES[:2], NODES[2:]], [1, 1])
    assert any("testcases ran" in p for p in ci_shard.gate(plan, shards, "unit"))


def test_the_gate_refuses_an_empty_plan(tmp_path: Path) -> None:
    plan, shards = _lane(tmp_path, ["no nodes here"], [NODES], [3])
    assert ci_shard.gate(plan, shards, "unit") == ["the unsharded collection is empty"]


def test_node_ids_with_spaces_and_warnings_are_parsed() -> None:
    assert ci_shard.NODE_RE.match("tests/unit/test_a.py::test_2[x y]")
    assert not ci_shard.NODE_RE.match(
        "TEST_DATABASE_URL=x poetry run pytest tests/a.py::x"
    )
    assert not re.match(ci_shard.NODE_RE, "== warnings summary ==")


def test_the_gate_tolerates_a_clock_dependent_parametrize_id(tmp_path: Path) -> None:
    base = next(iter(ci_shard.DRIFTING_IDS))
    nodes = [NODES[0], f"{base}[old]", NODES[2]]
    drifted = [NODES[0], f"{base}[new]", NODES[2]]
    plan, shards = _lane(tmp_path, nodes, [drifted[:2], drifted[2:]], [2, 1])
    assert ci_shard.gate(plan, shards, "unit") == []


def test_the_gate_still_fails_when_a_drifted_id_hides_a_dropped_test(
    tmp_path: Path,
) -> None:
    base = next(iter(ci_shard.DRIFTING_IDS))
    nodes = [NODES[0], f"{base}[old]", NODES[2]]
    drifted = [NODES[0], f"{base}[new]"]
    plan, shards = _lane(tmp_path, nodes, [drifted, []], [2, 0])
    assert any("dropped" in p for p in ci_shard.gate(plan, shards, "unit"))


def test_an_unlisted_function_with_a_drifting_id_is_not_tolerated(
    tmp_path: Path,
) -> None:
    nodes = [NODES[0], "tests/unit/test_a.py::test_2[old]", NODES[2]]
    drifted = [NODES[0], "tests/unit/test_a.py::test_2[new]", NODES[2]]
    plan, shards = _lane(tmp_path, nodes, [drifted[:2], drifted[2:]], [2, 1])
    assert ci_shard.gate(plan, shards, "unit")


def test_both_known_drifting_functions_are_named() -> None:
    names = " ".join(ci_shard.DRIFTING_IDS)
    assert "test_files.py" in names and "test_semantic_encoding.py" in names


def test_only_the_full_run_requires_every_journey_scenario() -> None:
    assert "--scenarios-required" in _runs(JOBS["register-results"])
    level = LEVELS_WORKFLOW["jobs"]["diagnose-register"]
    assert "--scenarios-required" not in _runs(level)


@pytest.mark.parametrize("name", ["register-results", "diagnose-register"])
def test_putting_the_sets_together_never_stops_the_registration(name: str) -> None:
    jobs = {**JOBS, **LEVELS_WORKFLOW["jobs"]}
    steps = jobs[name]["steps"]
    step = next(s for s in steps if "composition_case.py" in s.get("run", ""))
    assert step["continue-on-error"] is True
    assert step["timeout-minutes"] < jobs[name]["timeout-minutes"]
    if name == "register-results":
        assert step["if"] == "github.event_name != 'pull_request'"
    assert 'if [ -f "$RUNNER_TEMP/together.json" ]' in _runs(jobs[name])


def test_the_full_run_states_the_least_rights() -> None:
    document = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert document["permissions"] == {"contents": "read"}
    for job in document["jobs"].values():
        assert set(job.get("permissions", {}).values()) <= {"read"}
