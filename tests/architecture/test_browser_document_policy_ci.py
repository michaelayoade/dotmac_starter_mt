"""The opt-in's actual-framework suite must remain enforced in hosted CI."""

from __future__ import annotations

import ast
import shlex
from copy import deepcopy
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml"
MAKEFILE = WORKFLOW.parents[2] / "Makefile"
SUITE = "tests/compatibility/test_browser_document_policy.py"


def _pytest_arguments(source: str, prefix: str) -> list[str]:
    commands = [
        line.strip() for line in source.splitlines() if line.strip().startswith(prefix)
    ]
    assert len(commands) == 1, "each lane must have one pytest workload"
    command = prefix + source.split(prefix, 1)[1].replace("\\\n", " ").splitlines()[0]
    return shlex.split(command)[len(shlex.split(prefix)) :]


def _enforce_partition(makefile: str, workload: str) -> None:
    integration = makefile.split("\ntest-integration:", 1)[1].split("\ntest:", 1)[0]
    # CI shards this recipe by overriding the two variables; their defaults are
    # the unsharded selection, so pin both the recipe and the defaults.
    assert "\nINTEGRATION_TARGETS ?= tests\n" in makefile
    assert "\nINTEGRATION_PYTEST_FLAGS ?=\n" in makefile
    assert _pytest_arguments(integration, "poetry run pytest") == [
        "$(INTEGRATION_TARGETS)",
        "-q",
        "--ignore=tests/unit",
        "--ignore=tests/architecture",
        f"--ignore={SUITE}",
        "--junitxml=$(INTEGRATION_JUNIT)",
        "$(INTEGRATION_PYTEST_FLAGS)",
    ], "integration must exclude only unit, architecture and the exact dedicated suite"
    assert _pytest_arguments(workload, ".venv/bin/python -m pytest") == [
        SUITE,
        "-q",
        "--junitxml=console-document-policy.xml",
    ], "the dedicated lane must run the entire suite without collection filters"


def _enforce(workflow: str, makefile: str) -> None:
    jobs = yaml.safe_load(workflow)["jobs"]
    assert "console-document-policy" in jobs, "missing actual-framework workload"
    job = jobs["console-document-policy"]
    assert "if" not in job, "compatibility job may not silently skip"
    runs = [step for step in job["steps"] if "run" in step]
    install = next(step for step in runs if "pip install" in step["run"])
    assert all(
        flag in install["run"]
        for flag in ("--require-hashes", "--no-deps", "--target", "--only-binary")
    ), "framework overlay must remain isolated and hash-locked"
    workload = next(step for step in runs if step.get("id") == "compatibility")
    assert "if" not in workload, "workload may not silently skip"
    assert SUITE in workload["run"] and "-m pytest" in workload["run"]
    assert "CONSOLE_FRAMEWORK_OVERLAY" in workload["run"]
    _enforce_partition(makefile, workload["run"])
    evidence = next(
        step for step in runs if "COMPATIBILITY_OUTCOME" in step.get("env", {})
    )
    assert evidence.get("if") == "always()"
    source = (
        evidence["run"].split("<<'PYEVIDENCE'\n", 1)[1].rsplit("\nPYEVIDENCE", 1)[0]
    )
    assertions = [
        node for node in ast.parse(source).body if isinstance(node, ast.Assert)
    ]
    checks = [ast.unparse(node.test) for node in assertions]
    assert any(
        "COMPATIBILITY_OUTCOME" in check and "success" in check for check in checks
    )
    assert any("required" in check and "collected" in check for check in checks)
    assert any("cases" in check and "refused" in check for check in checks)
    assert "console-document-policy" in jobs["docker-build"]["needs"]


def test_actual_framework_suite_is_enforced_by_the_live_workflow() -> None:
    _enforce(WORKFLOW.read_text(), MAKEFILE.read_text())


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_job",
        "skip_job",
        "wrong_suite",
        "unlocked_overlay",
        "missing_outcome",
        "ungated_build",
    ],
)
def test_workflow_detector_refuses_each_temporary_violation(mutation: str) -> None:
    document = deepcopy(yaml.safe_load(WORKFLOW.read_text()))
    jobs = document["jobs"]
    job = jobs["console-document-policy"]
    if mutation == "missing_job":
        del jobs["console-document-policy"]
    elif mutation == "skip_job":
        job["if"] = False
    elif mutation == "wrong_suite":
        step = next(step for step in job["steps"] if step.get("id") == "compatibility")
        step["run"] = step["run"].replace(SUITE, "tests/unit")
    elif mutation == "unlocked_overlay":
        step = next(
            step for step in job["steps"] if "pip install" in step.get("run", "")
        )
        step["run"] = step["run"].replace("--require-hashes", "")
    elif mutation == "missing_outcome":
        step = next(
            step
            for step in job["steps"]
            if "COMPATIBILITY_OUTCOME" in step.get("env", {})
        )
        step["run"] = "\n".join(
            line for line in step["run"].splitlines() if "assert os.environ" not in line
        )
    else:
        jobs["docker-build"]["needs"].remove("console-document-policy")
    with pytest.raises(AssertionError):
        _enforce(yaml.safe_dump(document), MAKEFILE.read_text())


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_exclusion",
        "broad_exclusion",
        "unrelated_exclusion",
        "narrowed_integration",
        "dedicated_exclusion",
        "dedicated_selection",
    ],
)
def test_partition_detector_refuses_each_temporary_violation(mutation: str) -> None:
    makefile = MAKEFILE.read_text()
    document = yaml.safe_load(WORKFLOW.read_text())
    workload = next(
        step["run"]
        for step in document["jobs"]["console-document-policy"]["steps"]
        if step.get("id") == "compatibility"
    )
    exclusion = f"--ignore={SUITE}"
    if mutation == "missing_exclusion":
        makefile = makefile.replace(exclusion, "")
    elif mutation == "broad_exclusion":
        makefile = makefile.replace(exclusion, "--ignore=tests/compatibility")
    elif mutation == "unrelated_exclusion":
        makefile = makefile.replace(
            exclusion, f"{exclusion} --ignore=tests/test_rls_catalog.py"
        )
    elif mutation == "narrowed_integration":
        makefile = makefile.replace(
            "pytest $(INTEGRATION_TARGETS) -q",
            "pytest tests/test_rls_catalog.py -q",
        )
    elif mutation == "dedicated_exclusion":
        workload = workload.replace(f"pytest {SUITE}", f"pytest {SUITE} {exclusion}")
    else:
        workload = workload.replace(f"pytest {SUITE}", f"pytest {SUITE} -k one_case")
    with pytest.raises(AssertionError):
        _enforce_partition(makefile, workload)
