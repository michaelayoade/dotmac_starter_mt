"""The window between a candidate BUILD and its PUBLICATION, and the gate in it.

## The defect this replays

`dotmac-deployment-foundation 0.4.0a1` is the FOURTH recurrence of one shape,
and the first where every existing guard was not merely silent but correct:

* run ``33920058598`` built the candidate from ``753a004e`` on 2026-09-04 and
  uploaded the receipt as a workflow artifact;
* the receipt never reached ``docs/inventories/``;
* ``#628`` (``c427b9df``) and ``#631`` (``e843bed8``) then moved the facility's
  importable source while ``pyproject.toml`` still declared ``0.4.0a1``;
* `candidate_source_binding.py --check` reported ``0 drifted`` because it
  compares against receipts, and there was none. `version_binding_guard` ADMITTED
  ``0.4.0a1`` for a fresh candidate build, for the same reason.

So the fix could not be another reading of the repository. "Was a candidate
built?" is a claim about the BUILD SYSTEM (`AGENTS.md` rule 30), and the
`window` mode answers it from the workflow-run oracle.

## What this module proves, and why it never touches the network

The gate's three populations — facilities, receipts and BUILDS — are parameters,
and so is the ``revision`` it compares. That is what lets the sensitivity proof
be the real history rather than a story about it:

* **planted defect**: a build at ``753a004e`` against the tree at ``c427b9df``,
  the exact commit that first moved the source. It must fire, and name both trees.
* **negative control**: the same build against the tree at ``4895f179`` — ``#629``,
  which really did land on top of that candidate and really did not touch the
  facility's importable source. It must NOT report drift. A detector that
  refuses everything and a tree that has drifted are the same colour (ADR-0018).

Both revisions are fixed commits, so neither half decays when the live debt is
repaired — which is the failure mode `test_candidate_source_binding.py` already
records for its own proof.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = REPO_ROOT / "scripts/candidate_source_binding.py"
CI_WORKFLOW = REPO_ROOT / ".github/workflows/ci.yml"
DECLARED_BASELINE = REPO_ROOT / "docs/inventories/declared-publication-baseline.json"
REHEARSAL_PLAN = REPO_ROOT / "docs/inventories/deployment-exposure-rehearsal.md"
CHANGELOG = REPO_ROOT / "packages/dotmac-deployment-foundation/CHANGELOG.md"

#: The candidate build that is still live on `main`, by its immutable
#: coordinates. Read from the Actions API on 2026-09-05 and pinned here so the
#: proof needs no network: run 33920058598, artifact 9954731961, source
#: 753a004e. `candidate_window_baseline.json` carries the same three values,
#: and `test_the_pinned_build_is_the_one_the_baseline_froze` compares them.
LIVE_RUN_ID = "33920058598"
LIVE_ARTIFACT_ID = "9954731961"
LIVE_SOURCE_SHA = "753a004e7f8dbab034d5d6ca565c680d931a5309"

#: The last commit that declared `0.4.0a1`: `main` immediately before the a2
#: allocation. The a1 window is replayed AT this revision, so the sensitivity of
#: the proofs below survives the allocation that closed the live window (the
#: tree now declares `0.4.0a2`, so the a1 build is no longer live at HEAD).
PRE_ALLOCATION_REVISION = "8500259b2c19a279b98bf0a936804a417ad12cb8"
BASELINE_RELPATH = "tests/architecture/candidate_window_baseline.json"

#: `#628` — the first commit to move the facility's importable source under the
#: unchanged `0.4.0a1` name. The planted defect is the tree AT this commit.
FIRST_DRIFTING_COMMIT = "c427b9df"

#: `#629` — landed on top of the same candidate and changed nothing importable
#: in the facility. The negative control is the tree AT this commit.
INNOCENT_COMMIT = "4895f179"


def _load_script():
    """Load the guard, REGISTERING it in `sys.modules` BEFORE executing it.

    The fourth occurrence of this dataclass/`slots=True` loader hazard, which
    `test_candidate_source_binding.py` predicted would produce a helper rather
    than a fourth paragraph. It imports that module's loader instead of copying
    it, which is the smallest honest version of that helper.
    """
    spec = importlib.util.spec_from_file_location("_candidate_source_binding", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


GUARD = _load_script()
_git = GUARD.git


def _facility() -> tuple[str, dict[str, Any], str]:
    entries = GUARD.facilities()
    assert entries, (
        "no facility is registered in .github/release-facilities.json. A gate "
        "over an empty set passes for the wrong reason"
    )
    name = sorted(entries)[0]
    entry = entries[name]
    return name, entry, f"{str(entry['package_dir']).rstrip('/')}/src"


def _build(facility: str, version: str, source_sha: str) -> Any:
    return GUARD.CandidateBuild(
        facility=facility,
        version=version,
        source_sha=source_sha,
        run_id=LIVE_RUN_ID,
        artifact_id=LIVE_ARTIFACT_ID,
        run_url=f"https://github.com/michaelayoade/dotmac_starter_mt/actions/runs/{LIVE_RUN_ID}",
    )


def _receipt(facility: str, version: str, source_sha: str) -> list:
    return [
        (
            REPO_ROOT / "docs/inventories/synthetic-candidate.json",
            {
                "schema": "CandidateArtifact.v1",
                "facility": facility,
                "version": version,
                "source_sha": source_sha,
                "artifact_id": LIVE_ARTIFACT_ID,
            },
        )
    ]


# ── the planted defect ──────────────────────────────────────────────────────


def test_the_planted_historical_defect_is_named() -> None:
    """THE SENSITIVITY PROOF. The candidate at 753a004e, and the tree at the
    commit that first moved out from under it. The gate must fire and must say
    which two sets of bytes now share one name."""
    name, entry, src_path = _facility()
    version = GUARD.declared_version_at(FIRST_DRIFTING_COMMIT, entry["package_dir"])
    build = _build(name, version, LIVE_SOURCE_SHA)

    found = GUARD.window_findings(
        builds=[build],
        facility_entries={name: entry},
        receipts=_receipt(name, version, LIVE_SOURCE_SHA),
        revision=FIRST_DRIFTING_COMMIT,
    )

    assert len(found) == 1, f"the planted defect was not detected: {found}"
    finding = found[0]
    assert "drifted" in finding.reasons
    assert finding.built_tree == _git("rev-parse", f"{LIVE_SOURCE_SHA}:{src_path}")
    assert finding.declared_tree == _git(
        "rev-parse", f"{FIRST_DRIFTING_COMMIT}:{src_path}"
    )
    assert finding.built_tree != finding.declared_tree
    rendered = str(finding)
    assert name in rendered
    assert LIVE_RUN_ID in rendered
    assert LIVE_SOURCE_SHA in rendered


def test_an_unrecorded_build_is_a_finding_on_its_own() -> None:
    """The half no tree comparison can reach. At `753a004e` the source had not
    moved yet — the defect at that instant was that nothing in the repository
    said a build had happened, which is why the other four checks stayed green
    for the whole window."""
    name, entry, _ = _facility()
    version = GUARD.declared_version_at(LIVE_SOURCE_SHA, entry["package_dir"])

    found = GUARD.window_findings(
        builds=[_build(name, version, LIVE_SOURCE_SHA)],
        facility_entries={name: entry},
        receipts=[],
        revision=LIVE_SOURCE_SHA,
    )

    assert [finding.reasons for finding in found] == [("unrecorded",)]


# ── the negative control ────────────────────────────────────────────────────


def test_a_change_that_does_not_touch_importable_source_passes() -> None:
    """THE NEGATIVE CONTROL, and it is not synthetic: `#629` really landed on
    top of this candidate and really left the facility's importable source
    alone. A gate that refused it would refuse everything, and a gate that
    refuses everything is indistinguishable from a tree that has drifted."""
    name, entry, src_path = _facility()
    assert _git("rev-parse", f"{INNOCENT_COMMIT}:{src_path}") == _git(
        "rev-parse", f"{LIVE_SOURCE_SHA}:{src_path}"
    ), (
        f"{INNOCENT_COMMIT} was chosen because it does not change {src_path}. "
        "If that is no longer true the control is not a control — pick another "
        "commit rather than deleting the test"
    )
    version = GUARD.declared_version_at(INNOCENT_COMMIT, entry["package_dir"])

    found = GUARD.window_findings(
        builds=[_build(name, version, LIVE_SOURCE_SHA)],
        facility_entries={name: entry},
        receipts=_receipt(name, version, LIVE_SOURCE_SHA),
        revision=INNOCENT_COMMIT,
    )

    assert found == [], f"the negative control was refused: {found}"


def test_a_build_under_a_version_this_tree_no_longer_declares_is_not_live() -> None:
    """The state the repair produces, asserted so it is never mistaken for a
    silenced detector. Allocating a new version moves the declared name off the
    built one; the window closes for the same reason it opened, and this holds
    OFFLINE — liveness is decided in the guard, not only in the query."""
    name, entry, _ = _facility()
    assert (
        GUARD.window_findings(
            builds=[
                _build(name, "0.0.0-a-name-this-tree-does-not-declare", LIVE_SOURCE_SHA)
            ],
            facility_entries={name: entry},
            receipts=[],
        )
        == []
    )


# ── refusing to answer is not passing ───────────────────────────────────────


def test_an_unreachable_build_commit_refuses_rather_than_reporting_no_window() -> None:
    name, entry, _ = _facility()
    with pytest.raises(GUARD.CannotAnswer, match="not reachable in this checkout"):
        GUARD.window_findings(
            builds=[
                _build(
                    name,
                    GUARD.declared_version(REPO_ROOT / entry["package_dir"]),
                    "0" * 40,
                )
            ],
            facility_entries={name: entry},
            receipts=[],
        )


def test_a_facility_whose_source_is_missing_refuses_rather_than_skipping() -> None:
    with pytest.raises(GUARD.CannotAnswer, match="is not a directory"):
        GUARD.window_findings(
            builds=[_build("ghost", "1.0", LIVE_SOURCE_SHA)],
            facility_entries={"ghost": {"package_dir": "packages/does-not-exist"}},
            receipts=[],
        )


def test_exit_status_separates_refusal_from_indeterminate(tmp_path: Path) -> None:
    """0 clean / 1 violation / 2 indeterminate, following
    `scripts/check_allocation_serialized.py`'s discipline. A refusal must never
    read as indeterminate and an indeterminate must never read as a pass, so all
    three are driven end to end through the real CLI against the real baseline."""
    name, entry, _ = _facility()
    version = GUARD.declared_version(REPO_ROOT / entry["package_dir"])

    def run(builds: list[dict[str, str]]) -> int:
        payload = tmp_path / "builds.json"
        payload.write_text(json.dumps(builds), encoding="utf-8")
        return subprocess.run(  # noqa: S603 # nosec B603
            [
                sys.executable,
                str(_SCRIPT),
                "--window",
                "--check",
                "--builds-json",
                str(payload),
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        ).returncode

    live = {
        "facility": name,
        "version": version,
        "source_sha": LIVE_SOURCE_SHA,
        "run_id": LIVE_RUN_ID,
        "artifact_id": LIVE_ARTIFACT_ID,
        "run_url": (
            "https://github.com/michaelayoade/dotmac_starter_mt/actions/runs/"
            + LIVE_RUN_ID
        ),
    }

    # 0 — the healthy state: the baseline is empty, and the spent a1 build is
    # not live under the version this tree now declares, so it is no row.
    assert version == "0.4.0a2"
    assert run([{**live, "version": "0.4.0a1"}]) == GUARD.EXIT_OK
    assert run([]) == GUARD.EXIT_OK
    # 1 — a REFUSAL. A build under the declared version that no receipt records
    # is a NEW open window; the baseline is empty, so the two-directional
    # ratchet fails on the row that appeared.
    assert run([live]) == GUARD.EXIT_REFUSED
    # 2 — INDETERMINATE. A build whose source this checkout cannot resolve.
    assert run([{**live, "source_sha": "0" * 40}]) == GUARD.EXIT_CANNOT_ANSWER


def test_builds_json_without_window_is_indeterminate_not_a_pass() -> None:
    result = subprocess.run(  # noqa: S603 # nosec B603
        [sys.executable, str(_SCRIPT), "--check", "--builds-json", "/dev/null"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == GUARD.EXIT_CANNOT_ANSWER


# ── the gate does not choose a release identity ─────────────────────────────


def test_the_refusal_names_the_binding_and_allocates_nothing() -> None:
    """`candidate_source_binding.py` already declines to pick a successor, on the
    grounds that a guard choosing one would be issuing a release identity as a
    side effect of a check. `window` runs on every pull request, so the property
    matters more here, not less: a version emitted by a PR check would exist
    because a script printed it."""
    name, entry, _ = _facility()
    version = GUARD.declared_version_at(FIRST_DRIFTING_COMMIT, entry["package_dir"])
    finding = GUARD.window_findings(
        builds=[_build(name, version, LIVE_SOURCE_SHA)],
        facility_entries={name: entry},
        receipts=_receipt(name, version, LIVE_SOURCE_SHA),
        revision=FIRST_DRIFTING_COMMIT,
    )[0]

    rendered = str(finding)
    assert "Allocate a NEW version" in rendered
    assert "does not choose" in rendered
    # No successor is named. The declared version appears (it is the binding);
    # nothing that looks like a NEXT one does. "0.4.0" is deliberately absent
    # from this list: it is a PREFIX of the declared version itself
    # (`0.4.0a1`), which the refusal legitimately names as the binding, so
    # forbidding it as a substring would fail on the correct behaviour rather
    # than on a proposed successor.
    for successor in ("0.4.0a2", "0.4.0a3", "0.5.0"):
        assert successor not in rendered, (
            f"the refusal proposes {successor}. A check that issues a release "
            "identity has decided one"
        )
    source = _SCRIPT.read_text(encoding="utf-8")
    assert "would be choosing a release identity as" in source


# ── the baseline, and the extent it claims ──────────────────────────────────


def test_the_recorded_total_still_describes_the_rows() -> None:
    document = json.loads(GUARD.WINDOW_BASELINE_PATH.read_text(encoding="utf-8"))
    assert document["total"] == len(document["rows"])


def test_the_a1_window_closed_at_allocation_and_its_debt_survives() -> None:
    """The proof's coordinates and the frozen debt's are the same three facts,
    replayed at the last revision that still declared `0.4.0a1`.

    At allocation the baseline is regenerated to the healthy empty state (the
    a1 build is built under a version this tree no longer declares), while the
    debt itself stays recorded in the spent-identity ledger. Both halves are
    asserted so that an empty baseline cannot be mistaken for an erased debt.
    """
    before = json.loads(_git("show", f"{PRE_ALLOCATION_REVISION}:{BASELINE_RELPATH}"))
    rows = [row for row in before["rows"] if row["run_id"] == LIVE_RUN_ID]
    assert len(rows) == 1 and before["total"] == 1
    assert rows[0]["artifact_id"] == LIVE_ARTIFACT_ID
    assert rows[0]["source_sha"] == LIVE_SOURCE_SHA
    assert rows[0]["version"] == "0.4.0a1"
    assert rows[0]["reasons"] == ["unrecorded", "drifted"]

    now = json.loads(GUARD.WINDOW_BASELINE_PATH.read_text(encoding="utf-8"))
    assert now["rows"] == [] and now["total"] == 0

    spent = json.loads(
        (REPO_ROOT / "docs/inventories/spent-version-identities.json").read_text(
            encoding="utf-8"
        )
    )
    a1 = [
        entry
        for entry in spent["entries"]
        if entry.get("facility") == "dotmac-deployment-foundation"
        and entry.get("version") == "0.4.0a1"
    ]
    assert len(a1) == 1, "a1 must stay in the spent-version identities"
    evidence = a1[0]["evidence"]
    assert evidence["run_id"] == LIVE_RUN_ID
    assert evidence["artifact_id"] == LIVE_ARTIFACT_ID
    assert evidence["source_sha"] == LIVE_SOURCE_SHA


def test_present_tense_candidate_documents_bind_the_live_build() -> None:
    """Present-tense candidate records must distinguish built from recorded.

    The section/row boundaries are structured claims; searching the whole
    documents would incorrectly treat historical rationale as current state.
    Keeping all three immutable build coordinates here also proves the guard
    is not satisfied by a version-only or missing-receipt assertion.
    """
    baseline = json.loads(DECLARED_BASELINE.read_text(encoding="utf-8"))
    row = baseline["unpublished"]["dotmac-deployment-foundation"]
    expected = (
        "0.4.0a1",
        LIVE_RUN_ID,
        LIVE_ARTIFACT_ID,
        LIVE_SOURCE_SHA,
    )
    # The tree declares the successor, now built once and recorded; the row
    # says so and still carries the three immutable coordinates of the spent a1
    # build.
    assert row["declared"] == "0.4.0a2"
    assert row["reason"].startswith("DECLARED, BUILT ONCE, RECORDED, NOT PUBLISHED.")
    assert "16497413252" in row["reason"]
    assert all(value in row["reason"] for value in expected)
    assert "spent-version-identities.json" in row["reason"]

    changelog = CHANGELOG.read_text(encoding="utf-8")
    heading = re.search(
        r"(?m)^## 0\.4\.0a1\b[^\n]*\n(?P<body>.*?)(?=^## |\Z)",
        changelog,
        re.DOTALL,
    )
    assert heading is not None, "the live candidate needs a current changelog section"
    current = re.search(
        r"(?m)^### Candidate-state correction — 2026-09-05\n"
        r"(?P<body>.*?)(?=^### |\Z)",
        heading.group("body"),
        re.DOTALL,
    )
    assert current is not None, "the live candidate needs a current-state subsection"
    current_state = current.group("body")
    assert all(value in current_state for value in expected)
    assert "NEVER BUILT" not in current.group(0).upper()

    rehearsal_rows = [
        line
        for line in REHEARSAL_PLAN.read_text(encoding="utf-8").splitlines()
        if re.match(r"^\|\s*5\s*\|", line)
        and "A published Foundation carrying the verifying code" in line
    ]
    assert len(rehearsal_rows) == 1, "rehearsal prerequisite 5 must stay unique"
    assert all(value in rehearsal_rows[0] for value in expected)
    assert "NEVER BUILT" not in rehearsal_rows[0].upper()


def test_the_candidate_lane_is_the_workflow_the_oracle_reads() -> None:
    """The oracle names one workflow. If that lane is renamed and this constant
    is not, the gate reports 'no candidate has ever been built' — the exact
    silence it exists to end — so the name is checked against the file and
    against the artifact it uploads.

    The upload step names its artifact from the ``inputs.facility`` dispatch
    input rather than a literal facility name (the same workflow builds a
    candidate of any allowlisted facility), so ``f"{name}-candidate"`` never
    appears in the file verbatim — checking for that substring would fail on
    the correct, generic workflow. What must hold instead, and does fail if
    either half drifts: the facility is still an offered dispatch choice, and
    the upload step's artifact name is still built from that same input in
    the ``{facility}-candidate`` shape `_artifact_id_for_run` queries for.
    """
    lane = REPO_ROOT / ".github/workflows" / GUARD.CANDIDATE_WORKFLOW
    assert lane.is_file(), f"{GUARD.CANDIDATE_WORKFLOW} does not exist"
    name, _entry, _ = _facility()
    document = yaml.safe_load(lane.read_text(encoding="utf-8"))
    # `on:` is a YAML 1.1 boolean key under PyYAML's safe_load.
    facility_input = document[True]["workflow_dispatch"]["inputs"]["facility"]
    assert name in facility_input.get("options", []), (
        f"{GUARD.CANDIDATE_WORKFLOW} no longer offers {name} as a candidate "
        "facility, which is how a run is attributed to it"
    )
    upload = next(
        step
        for step in document["jobs"]["candidate"]["steps"]
        if step.get("name") == "Upload the candidate"
    )
    assert upload["with"]["name"] == "${{ inputs.facility }}-candidate", (
        f"{GUARD.CANDIDATE_WORKFLOW} no longer uploads an artifact named "
        "'${{ inputs.facility }}-candidate', which is how the oracle "
        "attributes a run's artifact to a facility"
    )


# ── where it runs ───────────────────────────────────────────────────────────


def test_ci_runs_the_window_gate_with_the_evidence_it_needs() -> None:
    workflow = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))
    job = workflow["jobs"]["candidate-window"]

    assert job["permissions"]["actions"] == "read", (
        "the runs and artifacts endpoints ARE the oracle; without `actions: "
        "read` the guard exits 2 on every run"
    )
    checkout = next(
        step
        for step in job["steps"]
        if str(step.get("uses", "")).startswith("actions/checkout")
    )
    assert checkout["with"]["fetch-depth"] == 0, (
        "the comparison needs the src tree at a past build commit; a shallow "
        "checkout can only produce a refusal to answer"
    )
    gate = next(
        step
        for step in job["steps"]
        if "candidate_source_binding" in str(step.get("run", ""))
    )
    assert "--window" in gate["run"] and "--check" in gate["run"]
    assert "--builds-json" not in gate["run"], (
        "CI must read the build system, not a file in the repository. "
        "`--builds-json` exists for the offline sensitivity proof"
    )
    assert gate["env"]["GH_TOKEN"]


def test_the_window_gate_is_not_in_the_offline_quality_matrix() -> None:
    """`make check` must stay runnable offline and the matrix must equal its
    prerequisites exactly (`test_ci_runs_canonical_check.py`). This gate needs
    full history and the Actions API, so it is its own job — the same split
    `allocation-gate` already makes."""
    workflow = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))
    matrix = workflow["jobs"]["quality"]["strategy"]["matrix"]["target"]
    assert "candidate-window-check" not in matrix
    check_line = next(
        line
        for line in (REPO_ROOT / "Makefile").read_text(encoding="utf-8").splitlines()
        if line.startswith("check:")
    )
    assert "candidate-window-check" not in check_line


# ── retention is not repair ─────────────────────────────────────────────────
#
# Run 33920058598's artifact aged out under 90-day retention on 2026-12-03. The
# guard decided "a build exists" from the artifact's presence, so the open window
# vanished from the oracle's answer and every tree was refused. These tests pin
# the retention-aware attribution and every shape of absence it must not forgive.

from datetime import UTC, datetime  # noqa: E402

PURGED_NOW = datetime(2026, 12, 6, tzinfo=UTC)
KW: dict[str, Any] = {
    "version": "0.4.0a1",
    "known_facilities": {"dotmac-deployment-foundation"},
}
LIVE_CREATED = "2026-09-04T21:13:16Z"
LIVE_RECORD = (
    "dotmac-deployment-foundation",
    "0.4.0a1",
    LIVE_SOURCE_SHA,
    LIVE_ARTIFACT_ID,
    "docs/inventories/spent-version-identities.json",
)


def _run(created_at: Any = LIVE_CREATED, head: str = LIVE_SOURCE_SHA) -> dict[str, Any]:
    return {
        "id": int(LIVE_RUN_ID),
        "conclusion": "success",
        "head_sha": head,
        "created_at": created_at,
        "html_url": (
            "https://github.com/michaelayoade/dotmac_starter_mt/actions/runs/"
            + LIVE_RUN_ID
        ),
    }


def _fake_gh(artifacts: list[Any]):
    def fake(*args: str) -> Any:
        endpoint = args[0]
        if "/workflows/" in endpoint:
            return {"total_count": 1, "workflow_runs": [_run()]}
        if endpoint.endswith("/artifacts?per_page=100"):
            return {"total_count": len(artifacts), "artifacts": artifacts}
        raise AssertionError(f"unexpected endpoint {endpoint}")

    return fake


def _pipeline(monkeypatch: pytest.MonkeyPatch, artifacts: list[Any]) -> list[Any]:
    monkeypatch.setattr(GUARD, "_gh", _fake_gh(artifacts))
    entries = GUARD.facilities()
    builds = GUARD.oracle_builds(
        entries,
        revision=PRE_ALLOCATION_REVISION,
        repository="owner/name",
        now=PURGED_NOW,
    )
    return GUARD.window_findings(
        builds=builds, facility_entries=entries, revision=PRE_ALLOCATION_REVISION
    )


def _baseline_text() -> str:
    """The window baseline as of the last a1-declaring revision. The live debt
    these tests replay lived there; HEAD's baseline is empty after allocation."""
    return _git("show", f"{PRE_ALLOCATION_REVISION}:{BASELINE_RELPATH}") + "\n"


def test_a_purged_run_is_attributed_from_its_spent_identity_record() -> None:
    name = LIVE_RECORD[0]
    artifact = GUARD._attribute_build(
        _run(), name, [], {LIVE_RUN_ID: LIVE_RECORD}, PURGED_NOW, **KW
    )
    assert artifact == LIVE_ARTIFACT_ID
    attributions = GUARD.durable_run_attributions(GUARD.candidate_receipts())
    assert attributions[LIVE_RUN_ID][:4] == LIVE_RECORD[:4]
    entries = GUARD.facilities()
    build = GUARD.CandidateBuild(
        facility=name,
        version="0.4.0a1",
        source_sha=LIVE_SOURCE_SHA,
        run_id=LIVE_RUN_ID,
        artifact_id=artifact,
        run_url=_run()["html_url"],
    )
    rows = GUARD.window_findings(
        builds=[build], facility_entries=entries, revision=PRE_ALLOCATION_REVISION
    )
    baseline = json.loads(_baseline_text())
    assert [row.as_row() for row in rows] == baseline["rows"]


def test_the_purged_pipeline_reproduces_the_committed_baseline_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = _pipeline(monkeypatch, [])
    assert GUARD.render_window_baseline(rows) == _baseline_text()


def test_dropping_the_row_while_the_spent_record_stays_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = _pipeline(monkeypatch, [])
    assert rows, "the purged build must still count as an open window"
    assert GUARD.render_window_baseline(rows) != GUARD.render_window_baseline([])
    assert GUARD.render_window_baseline([]) != _baseline_text()


def test_at_head_the_purged_a1_build_is_not_live_and_the_baseline_is_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The allocation transition itself, at the tree that declares `0.4.0a2`:
    the same purged-run fixtures give no row, and that renders to the committed
    (empty) baseline bytes. The REMOVED row is therefore regenerated, not lost:
    `test_the_a1_window_closed_at_allocation_and_its_debt_survives` shows the
    debt still recorded."""
    monkeypatch.setattr(GUARD, "_gh", _fake_gh([]))
    entries = GUARD.facilities()
    builds = GUARD.oracle_builds(entries, repository="owner/name", now=PURGED_NOW)
    assert builds == []
    rows = GUARD.window_findings(builds=builds, facility_entries=entries)
    assert rows == []
    assert GUARD.render_window_baseline(rows) == (
        GUARD.WINDOW_BASELINE_PATH.read_text(encoding="utf-8")
    )


def test_an_empty_list_on_a_young_run_is_cannot_answer() -> None:
    with pytest.raises(GUARD.CannotAnswer, match="younger than"):
        GUARD._attribute_build(
            _run("2026-11-01T00:00:00Z"),
            LIVE_RECORD[0],
            [],
            {LIVE_RUN_ID: LIVE_RECORD},
            PURGED_NOW,
            **KW,
        )


def test_a_purged_run_with_no_durable_record_is_cannot_answer() -> None:
    with pytest.raises(GUARD.CannotAnswer, match="no durable record"):
        GUARD._attribute_build(_run(), LIVE_RECORD[0], [], {}, PURGED_NOW, **KW)


def test_an_unparsable_created_at_is_cannot_answer() -> None:
    for created in (None, "not-a-date"):
        with pytest.raises(GUARD.CannotAnswer, match="created_at"):
            GUARD._attribute_build(
                _run(created),
                LIVE_RECORD[0],
                [],
                {LIVE_RUN_ID: LIVE_RECORD},
                PURGED_NOW,
                **KW,
            )


def test_an_attribution_whose_source_is_not_the_runs_head_is_cannot_answer() -> None:
    wrong = (*LIVE_RECORD[:2], "f" * 40, *LIVE_RECORD[3:])
    with pytest.raises(GUARD.CannotAnswer, match="the API says"):
        GUARD._attribute_build(
            _run(), LIVE_RECORD[0], [], {LIVE_RUN_ID: wrong}, PURGED_NOW, **KW
        )


def test_conflicting_durable_records_for_one_run_are_cannot_answer() -> None:
    receipt = {
        "schema": GUARD.CANDIDATE_SCHEMA,
        "facility": LIVE_RECORD[0],
        "version": "0.4.0a1",
        "source_sha": LIVE_SOURCE_SHA,
        "run_id": LIVE_RUN_ID,
        "artifact_id": "1",
    }
    spent = {
        "entries": [
            {
                "schema": GUARD.SPENT_IDENTITY_SCHEMA,
                "facility": LIVE_RECORD[0],
                "version": "0.4.0a1",
                "evidence": {
                    "run_id": LIVE_RUN_ID,
                    "artifact_id": LIVE_ARTIFACT_ID,
                    "source_sha": LIVE_SOURCE_SHA,
                },
            }
        ]
    }
    with pytest.raises(GUARD.CannotAnswer, match="disagree"):
        GUARD.durable_run_attributions(
            [(Path("receipt.json"), receipt)], [(Path("spent.json"), spent)]
        )
    agreeing = {**receipt, "artifact_id": LIVE_ARTIFACT_ID}
    found = GUARD.durable_run_attributions(
        [(Path("receipt.json"), agreeing)], [(Path("spent.json"), spent)]
    )
    assert found[LIVE_RUN_ID][3] == LIVE_ARTIFACT_ID


def test_a_non_empty_list_missing_the_candidate_while_a_record_names_it() -> None:
    other = [{"name": "something-else", "id": 7}]
    with pytest.raises(GUARD.CannotAnswer, match="not ageing"):
        GUARD._attribute_build(
            _run(), LIVE_RECORD[0], other, {LIVE_RUN_ID: LIVE_RECORD}, PURGED_NOW, **KW
        )
    # No record naming the run: the unchanged path, no build of this facility.
    assert (
        GUARD._attribute_build(_run(), LIVE_RECORD[0], other, {}, PURGED_NOW, **KW)
        is None
    )


def test_a_reappeared_artifact_under_a_different_id_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = _pipeline(
        monkeypatch, [{"name": f"{LIVE_RECORD[0]}-candidate", "id": 424242}]
    )
    assert rows[0].build.artifact_id == "424242"
    assert GUARD.render_window_baseline(rows) != _baseline_text()


def test_an_attribution_for_another_facility_yields_no_build() -> None:
    other = ("some-other-facility", *LIVE_RECORD[1:])
    assert (
        GUARD._attribute_build(
            _run(),
            LIVE_RECORD[0],
            [],
            {LIVE_RUN_ID: other},
            PURGED_NOW,
            version="0.4.0a1",
            known_facilities={LIVE_RECORD[0], "some-other-facility"},
        )
        is None
    )


def test_the_retention_constant_is_the_workflows_retention_days() -> None:
    workflow = yaml.safe_load(
        (REPO_ROOT / ".github/workflows" / GUARD.CANDIDATE_WORKFLOW).read_text(
            encoding="utf-8"
        )
    )
    values = {
        step["with"]["retention-days"]
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if str(step.get("name", "")).startswith("Upload the candidate")
        and "retention-days" in step.get("with", {})
    }
    assert values == {GUARD.ARTIFACT_RETENTION_DAYS}


def test_a_record_with_a_wrong_version_is_cannot_answer() -> None:
    wrong = (LIVE_RECORD[0], "0.4.0a9", *LIVE_RECORD[2:])
    with pytest.raises(GUARD.CannotAnswer, match="head declares"):
        GUARD._attribute_build(
            _run(), LIVE_RECORD[0], [], {LIVE_RUN_ID: wrong}, PURGED_NOW, **KW
        )


def test_a_record_with_an_empty_or_unknown_facility_is_cannot_answer() -> None:
    for facility in ("", "not-a-facility"):
        bad = (facility, *LIVE_RECORD[1:])
        with pytest.raises(GUARD.CannotAnswer, match="not a facility"):
            GUARD._attribute_build(
                _run(), LIVE_RECORD[0], [], {LIVE_RUN_ID: bad}, PURGED_NOW, **KW
            )


def test_a_failed_run_with_a_record_and_an_empty_list_yields_no_build(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake(*args: str) -> Any:
        if "/workflows/" in args[0]:
            return {
                "total_count": 1,
                "workflow_runs": [{**_run(), "conclusion": "failure"}],
            }
        raise AssertionError("a failed run must not reach the artifacts endpoint")

    monkeypatch.setattr(GUARD, "_gh", fake)
    builds = GUARD.oracle_builds(
        GUARD.facilities(), repository="owner/name", now=PURGED_NOW
    )
    assert builds == []


def test_an_unreadable_inventory_names_that_file_not_builds_json(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "x.json"
    target.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(GUARD, "INVENTORIES", tmp_path)

    def boom(self: Path, *args: Any, **kwargs: Any) -> str:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "read_text", boom)
    with pytest.raises(GUARD.CannotAnswer, match=r"cannot read .*x\.json"):
        GUARD._inventory_documents()
