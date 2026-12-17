"""The sharded `unit` / `integration` CI lanes cannot silently drop a test.

Branch protection requires the status contexts `unit` and `integration`. Those
names are now GATE jobs over `unit-shard` / `integration-shard` matrices, so the
properties worth pinning are: the file partition is disjoint and complete, the
matrix really has the shard count the partition is computed for, the gate needs
every prerequisite and refuses anything but success, and the node-id proof
actually bites (sensitivity plants below).
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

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
        "needs": {"unit-plan", "unit-shard", "unit-packages"},
    },
    "integration": {
        "shard": "integration-shard",
        "needs": {"integration-plan", "integration-shard"},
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
    assert not set(ci_shard.discover("unit")) & set(
        ci_shard.discover("integration")
    ), other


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


def test_the_shard_make_target_runs_the_same_pytest_selection_as_test_integration() -> (
    None
):
    """The shard recipe duplicates test-integration's, so pin that it cannot drift."""
    makefile = (ROOT / "Makefile").read_text()

    def recipe(target: str) -> list[str]:
        body = makefile.split(f"\n{target}:", 1)[1].split("\n\n", 1)[0]
        body = body.split("\n", 1)[1]
        return [
            line.replace("$(INTEGRATION_TARGETS)", "tests")
            .replace(" $(INTEGRATION_PYTEST_FLAGS)", "")
            .strip()
            for line in body.splitlines()
            if line.startswith("\t")
            and not line.lstrip().startswith("@")
            or "poetry run pytest" in line
        ]

    shard = recipe("test-integration-shard")
    assert shard
    original = makefile.split("\ntest-integration:", 1)[1].split("\ntest:", 1)[0]
    for line in shard:
        assert line in original


def test_the_gate_tolerates_a_clock_dependent_parametrize_id(tmp_path: Path) -> None:
    drifted = [NODES[0], "tests/unit/test_a.py::test_2[x z]", NODES[2]]
    plan, shards = _lane(tmp_path, NODES, [drifted[:2], drifted[2:]], [2, 1])
    assert ci_shard.gate(plan, shards, "unit") == []


def test_the_gate_still_fails_when_a_drifted_id_hides_a_dropped_test(
    tmp_path: Path,
) -> None:
    drifted = [NODES[0], "tests/unit/test_a.py::test_2[x z]"]
    plan, shards = _lane(tmp_path, NODES, [drifted, []], [2, 0])
    assert any("dropped" in p for p in ci_shard.gate(plan, shards, "unit"))
