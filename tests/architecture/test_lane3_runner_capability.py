"""`Lane3RunnerCapability.v1` must be unable to claim a rehearsal ran.

The record gates a candidate build. `foundation-candidate.yml` deliberately does
NOT gate on a passing rehearsal — that is what breaks the bootstrap loop — so a
capability record that could be satisfied by a passing run would reintroduce the
loop from the other side.

Two families of check, and they fail for different reasons:

**Structural.** The module cannot be handed a rehearsal outcome, its vocabulary
cannot spell one, and it cannot reach the receipt's vocabulary. Enforced by an
import allowlist ratcheted in both directions, by the `Verdict` member set, and
by a refusal of any schema field named for an outcome.

**Behavioural.** Every reason is planted separately: repairing exactly one flips
exactly one, and a source with none of them reaches `capable`. The second
direction is the one that would otherwise be skipped — without it, the gate has
only ever been observed at the value it was written to return.
"""

from __future__ import annotations

import ast
import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import lane3_runner_capability as capability  # noqa: E402

MODULE = ROOT / "scripts" / "lane3_runner_capability.py"

#: Everything the module may import. Every entry is incapable of receiving a
#: rehearsal outcome: no network, no filesystem beyond reading declared paths,
#: ONE fixed-argv `git ls-files` subprocess (L2, pinned below; it reads file
#: NAMES only, with every GIT_* variable removed via `os`, and can be handed no
#: outcome), and — the load-bearing one — nothing from
#: `dotmac_deployment_foundation`, whose `rehearsal` module holds the six-member
#: status vocabulary this record must not be able to say. RATCHETED: an addition
#: widens what the record can reach, and a removal that is still imported fails
#: just as loudly.
IMPORT_ALLOWLIST = frozenset(
    {
        "__future__",
        "argparse",
        "ast",
        "json",
        "os",
        "re",
        "subprocess",
        "sys",
        "dataclasses",
        "enum",
        "pathlib",
    }
)

#: Words a capability verdict must not be able to say. `executed_passed`,
#: `executed_failed` and `not_executed` are the receipt's, and the whole point
#: is that this record cannot reach them.
OUTCOME_WORDS = (
    "pass",
    "fail",
    "ran",
    "run",
    "execut",
    "green",
    "receipt",
    "conclusion",
)


# ── structural: it cannot be handed a result ────────────────────────────────


def _imports(tree: ast.AST) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            found.add("." * node.level + (node.module or ""))
    return found


def test_the_record_cannot_reach_anything_that_could_hand_it_a_result() -> None:
    """The allowlist, both directions."""
    imported = _imports(ast.parse(MODULE.read_text(encoding="utf-8")))
    assert imported - IMPORT_ALLOWLIST == set(), (
        "the capability record imported something outside the allowlist; it may "
        "read source files and nothing else"
    )
    assert IMPORT_ALLOWLIST - imported == set(), (
        "an allowlisted import is no longer used — lower the allowlist "
        "deliberately rather than leaving it describing reach the module does "
        "not have"
    )


def test_the_receipt_vocabulary_is_not_importable_from_here() -> None:
    """The standing instruction, made mechanical.

    The tempting future edit is to unify this enum with the receipt's — one
    status vocabulary for the lane, obviously tidier. That hands this record the
    words `executed_passed` and `executed_failed`, and from that moment a
    capability verdict and a rehearsal outcome are the same type. The
    duplication IS the guard.
    """
    source = MODULE.read_text(encoding="utf-8")
    tree = ast.parse(source)

    # IMPORTS, not source text. The module docstring names
    # `dotmac_deployment_foundation.rehearsal.RequirementStatus` on purpose —
    # it is where the standing instruction lives — and a text scan would refuse
    # the paragraph explaining why the import is absent. A guard that refuses
    # its own rationale is one somebody deletes rather than obeys.
    for module in _imports(tree):
        assert "dotmac_deployment_foundation" not in module, module
        assert "rehearsal" not in module, module

    # And the rationale must actually be present, or the ratchet above is
    # protecting a decision nobody recorded.
    docstring = ast.get_docstring(tree) or ""
    assert "RequirementStatus" in docstring
    assert "duplication" in docstring.lower()


def test_the_vocabulary_cannot_spell_an_outcome() -> None:
    """Two verdicts, and neither is a claim about a run."""
    assert {v.value for v in capability.Verdict} == {"capable", "not_capable"}
    for verdict in capability.Verdict:
        assert not any(
            word in verdict.value for word in ("pass", "fail", "ran")
        ), verdict


def test_no_field_of_the_record_is_named_for_an_outcome() -> None:
    """A record with a `run_id` or a `conclusion` field is one an author will
    eventually populate."""
    record = capability.assess(ROOT)
    keys = set(record) | {
        key
        for entry in record["reasons"]
        for key in entry  # type: ignore[union-attr]
    }
    for key in keys:
        assert not any(word in key.lower() for word in OUTCOME_WORDS), key


def test_the_command_line_offers_no_way_to_supply_a_result() -> None:
    """Point 1 of the design, checked on the real parser rather than the prose.

    A flag added tomorrow in a module nobody thought to re-read is exactly the
    one that would let a caller pass `--rehearsal-run` and have the verdict
    depend on it.
    """
    with pytest.raises(SystemExit):
        capability.main(["--help"])
    parser_source = MODULE.read_text(encoding="utf-8")
    tree = ast.parse(parser_source)
    options = {
        node.args[0].value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "add_argument"
        and node.args
        and isinstance(node.args[0], ast.Constant)
    }
    assert options == {"--root", "--out", "--summary"}, options


# ── behavioural: today's main, and every reason planted ─────────────────────


def test_this_tree_is_capable() -> None:
    """The verdict `foundation-candidate.yml` gates a build on.

    It was `not_capable` for exactly one reason (item 8's provocation was
    unhooked in #653 and its ruled replacement was never taught to this check).
    Michael's D1 ruling made the runner capable FOR REAL: the provocation lives
    in `lane3_negative_baseline.py`, the pre-lease step, and this record now
    looks for the ruled two-target path and refuses any runner that seeds.

    **The plants below are the whole evidence.** A bare `capable` with no
    reasons is also what a detector that stopped looking returns, so this
    assertion alone proves nothing: P1-P8 each flip it, and the behavioural
    tests in `tests/unit/test_lane3_negative_baseline.py` prove the baseline
    seams are reachable from `main()` rather than merely present.
    """
    record = capability.assess(ROOT)
    assert record["reasons"] == []
    assert record["verdict"] == "capable"


def _tree_with(tmp_path: Path, repairs: dict[Path, list[tuple[str, str]]]) -> Path:
    """A copy of the real sources with targeted edits applied."""
    root = tmp_path / "tree"
    # The whole runtime closure, not five files: the check scans all of it.
    scripts = (
        capability.RUNNER,
        capability.COLLECTOR,
        capability.BASELINE,
        *capability.LANE3_RUNTIME,
        *sorted(p.relative_to(ROOT) for p in (ROOT / "scripts").glob("lane3_*.py")),
    )
    for relative in dict.fromkeys(scripts):
        destination = root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, destination)
    for relative, edits in repairs.items():
        path = root / relative
        text = path.read_text(encoding="utf-8")
        for old, new in edits:
            assert old in text, f"anchor missing in {relative}: {old[:60]!r}"
            text = text.replace(old, new)
        path.write_text(text, encoding="utf-8")
    return root


def _reasons(root: Path) -> set[str]:
    return {
        entry["reason"]
        for entry in capability.assess(root)["reasons"]  # type: ignore[index]
    }


def _insert_at_statement(text: str, node: ast.stmt, statements: str) -> str:
    """Plant at the actual statement's indentation, independent of lock scope."""
    lines = text.splitlines(keepends=True)
    indent = " " * node.col_offset
    lines[node.lineno - 1 : node.lineno - 1] = [
        indent + line + "\n" for line in statements.splitlines()
    ]
    planted = "".join(lines)
    assert planted != text
    ast.parse(planted)
    return planted


def _lease_custody_statement(text: str) -> ast.Assign:
    statements = [
        node
        for node in ast.walk(ast.parse(text))
        if isinstance(node, ast.Assign)
        and any(ast.unparse(target) == "ctx.lease" for target in node.targets)
        and ast.unparse(node.value) == "lease"
    ]
    assert len(statements) == 1, "expected one exact lease custody assignment"
    return statements[0]


def test_every_reason_is_planted_somewhere() -> None:
    """NON-VACUITY over the SET rather than one reason at a time.

    A reason added later with no plant would sit in the vocabulary looking like
    coverage while never having been observed to fire once.
    """
    assert set(capability.Reason) == {
        capability.Reason.FAR_END_SENTINEL,
        capability.Reason.SERVICE_STATE_ASSERTED,
        capability.Reason.NO_INSIDE_VANTAGE,
        capability.Reason.NO_INDUCED_FAILURE,
        capability.Reason.COMPOSE_IDENTITY_UNUSED,
        capability.Reason.SOURCE_UNREADABLE,
        capability.Reason.RUNNER_SEEDS,
    }


def test_losing_the_inside_vantage_is_refused_again(tmp_path: Path) -> None:
    """REGRESSION PLANT for items 12 and 16, in BOTH halves.

    Removing the literals is not the same as taking the measurement, so the
    detector checks for the MECHANISM too. Both halves are planted: a collector
    that emits the old literal, and a runner that no longer observes the
    refusal. A detector satisfied by only one would go quiet the first time
    somebody repaired the other and left the items failing on absent keys — the
    defect relocated rather than repaired.
    """
    literal = _tree_with(
        tmp_path / "collector",
        {
            capability.COLLECTOR: [
                (
                    "printf '  },\\n'",
                    'printf \'    \\"private_inside\\": '
                    "{\\\"reachable\\\": false}\\n'\nprintf '  },\\n'",
                )
            ]
        },
    )
    assert capability.Reason.NO_INSIDE_VANTAGE in _reasons(literal)

    unobserved = _tree_with(
        tmp_path / "runner",
        {
            capability.RUNNER: [
                (
                    f"inside_vantage.{capability.INSIDE_REFUSAL_SEAM}(",
                    "inside_vantage._not_observed(",
                )
            ]
        },
    )
    assert capability.Reason.NO_INSIDE_VANTAGE in _reasons(unobserved)


def test_asserting_the_service_state_again_is_refused(tmp_path: Path) -> None:
    """REGRESSION PLANT for item 13's repair, in BOTH halves.

    The collector measured a literal and the runner read an ABSENT key as a
    running service. Either alone is enough to refuse, so either alone is
    planted — a detector satisfied by only one of them would go quiet the first
    time somebody repaired the other.
    """
    literal = _tree_with(
        tmp_path / "collector",
        {
            capability.COLLECTOR: [
                ('\\"service_running\\": %s', '\\"service_running\\": true')
            ]
        },
    )
    assert capability.Reason.SERVICE_STATE_ASSERTED in {
        entry["reason"]
        for entry in capability.assess(literal)["reasons"]  # type: ignore[index]
    }

    defaulted = _tree_with(
        tmp_path / "runner",
        {
            capability.RUNNER: [
                ('probe["service_running"]', 'probe.get("service_running", True)')
            ]
        },
    )
    assert capability.Reason.SERVICE_STATE_ASSERTED in {
        entry["reason"]
        for entry in capability.assess(defaulted)["reasons"]  # type: ignore[index]
    }


def test_reintroducing_a_far_end_sentinel_is_refused_again(tmp_path: Path) -> None:
    """REGRESSION PLANT for the sentinel repair.

    The collector now reads the target's own report of this vantage's source
    address. Putting a fabricated value back must bring the reason with it —
    and the fabricated value is the one that matters, because a sentinel is
    NON-EMPTY, so `qualify_vantage` refuses through the MISMATCH branch and the
    run dies before recording a single item.
    """
    root = _tree_with(tmp_path, {})
    collector = root / capability.COLLECTOR
    text = collector.read_text(encoding="utf-8")
    collector.write_text(
        text.replace(
            '\\"%s\\",\\n\' \\"\\$OBSERVED4\\"', '\\"__TARGET_OBSERVED_V4__\\",\\n\''
        ),
        encoding="utf-8",
    )
    assert collector.read_text(encoding="utf-8") != text, "the plant anchor moved"
    reasons = {
        entry["reason"]
        for entry in capability.assess(root)["reasons"]  # type: ignore[index]
    }
    assert capability.Reason.FAR_END_SENTINEL in reasons


def _edit(root: Path, relative: Path, old: str, new: str) -> None:
    path = root / relative
    text = path.read_text(encoding="utf-8")
    assert old in text, f"plant anchor moved in {relative}: {old!r}"
    path.write_text(text.replace(old, new), encoding="utf-8")


@pytest.mark.parametrize(
    ("relative", "anchor"),
    [
        # P1, P2: the baseline must provoke AND seed (the vacuity guard).
        ("BASELINE", "provoke_apply_failure(effects"),
        ("BASELINE", "seed_foreign_rules(runner)"),
        # P3: the negative target session's compensation window.
        ("TARGET_SESSION", "self._compensation_window(start)"),
        # P4: the launcher's positive row 8.
        ("LAUNCHER", "negative_proof.compensation_row("),
    ],
)
def test_removing_a_piece_of_the_ruled_item_8_path_is_refused(
    tmp_path: Path, relative: str, anchor: str
) -> None:
    """P1-P4: each piece of the ruled path, removed alone, gives the reason."""
    root = _tree_with(tmp_path, {})
    path = getattr(capability, relative)
    seam = anchor.split("(")[0].split(".")[-1]
    _edit(root, path, anchor, anchor.replace(seam, "_gone"))
    assert capability.Reason.NO_INDUCED_FAILURE in _reasons(root)
    assert capability.assess(root)["verdict"] == "not_capable"


def test_the_provocation_call_in_the_runner_is_now_REFUSED(tmp_path: Path) -> None:
    """P5: today's one-line plant used to CLEAR `no_induced_failure`.

    It is the inversion that blocks the token call: a runner that calls
    `provoke_apply_failure` turns the old check green while being false, and
    the ruling is `No Runner seeding`. It must now be refused as `runner_seeds`.
    """
    root = _tree_with(tmp_path, {})
    runner = root / capability.RUNNER
    text = runner.read_text(encoding="utf-8")
    anchors = [
        node
        for node in ast.walk(ast.parse(text))
        if isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and ast.unparse(node.value.func) == "results.record"
        and node.value.args
        and isinstance(node.value.args[0], ast.Constant)
        and node.value.args[0].value == "provoked_rollback"
    ]
    assert len(anchors) == 1, "expected one provoked-rollback result statement"
    runner.write_text(
        _insert_at_statement(
            text, anchors[0], f"{capability.PROVOCATION_SEAM}(effects, port=1)"
        ),
        encoding="utf-8",
    )
    reasons = _reasons(root)
    assert capability.Reason.RUNNER_SEEDS in reasons
    assert capability.assess(root)["verdict"] == "not_capable"


@pytest.mark.parametrize("runtime", [str(p) for p in capability.LANE3_RUNTIME])
@pytest.mark.parametrize("seam", sorted(capability.SEEDING_SEAMS))
def test_every_runtime_file_and_seam_is_refused(
    tmp_path: Path, runtime: str, seam: str
) -> None:
    """P6: each runtime file x each seam, as a call."""
    root = _tree_with(tmp_path, {})
    path = root / runtime
    path.write_text(
        path.read_text(encoding="utf-8") + f"\n{seam}(None)\n", encoding="utf-8"
    )
    assert capability.Reason.RUNNER_SEEDS in _reasons(root)


def test_an_aliased_import_of_a_seeding_seam_is_refused(tmp_path: Path) -> None:
    """P7: `import ... as p` must not hide it, nor an attribute access."""
    root = _tree_with(tmp_path, {})
    path = root / capability.RUNNER
    path.write_text(
        path.read_text(encoding="utf-8")
        + "\nfrom lane3_provocation import provoke_apply_failure as p\n",
        encoding="utf-8",
    )
    assert capability.Reason.RUNNER_SEEDS in _reasons(root)

    root2 = _tree_with(tmp_path / "attr", {})
    path = root2 / capability.LAUNCHER
    path.write_text(
        path.read_text(encoding="utf-8")
        + "\nhandle = lane3_provocation.seed_foreign_rules\n",
        encoding="utf-8",
    )
    assert capability.Reason.RUNNER_SEEDS in _reasons(root2)


def test_a_missing_baseline_tool_is_unreadable_and_not_capable(
    tmp_path: Path,
) -> None:
    """P8: absent is not unexamined-and-fine."""
    root = _tree_with(tmp_path, {})
    (root / capability.BASELINE).unlink()
    record = capability.assess(root)
    assert record["verdict"] == "not_capable"
    assert capability.Reason.SOURCE_UNREADABLE in _reasons(root)


def test_the_baseline_tool_is_not_itself_a_runtime_file() -> None:
    """It is the one place that may seed, so it must not be in the refused set."""
    assert capability.BASELINE not in capability.LANE3_RUNTIME


def test_re_deriving_an_unused_compose_project_is_refused_again(
    tmp_path: Path,
) -> None:
    """REGRESSION PLANT for the reason this change repaired.

    A guard over a defect that has just been fixed passes for the wrong reason
    unless the defect is put back. This restores the exact shape: a name derived
    from the lease's Compose prefix whose only consumers are an evidence string
    and a check that cannot fire.
    """
    root = _tree_with(tmp_path, {})
    runner = root / capability.RUNNER
    text = runner.read_text(encoding="utf-8")
    text = _insert_at_statement(
        text,
        _lease_custody_statement(text),
        'project = f"{lease.compose_project_prefix}{args.authorization_run}"\n'
        "if not lease.owns_project(project):\n"
        "    raise DeploymentFoundationError('outside the prefix')",
    )
    runner.write_text(text, encoding="utf-8")

    record = capability.assess(root)
    reasons = {entry["reason"] for entry in record["reasons"]}  # type: ignore[index]
    assert capability.Reason.COMPOSE_IDENTITY_UNUSED in reasons
    assert record["verdict"] == "not_capable"


def test_passing_the_derived_project_to_a_consumer_satisfies_it(
    tmp_path: Path,
) -> None:
    """The OTHER permitted repair, so the detector is not written for one.

    The criteria allow either using the derived name or not deriving it. This
    change took the second; a detector that only accepted the first would refuse
    a conforming future fix.
    """
    root = _tree_with(tmp_path, {})
    runner = root / capability.RUNNER
    text = runner.read_text(encoding="utf-8")
    text = _insert_at_statement(
        text,
        _lease_custody_statement(text),
        'project = f"{lease.compose_project_prefix}{args.authorization_run}"',
    )
    constructors = [
        node
        for node in ast.walk(ast.parse(text))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "ComposeHostExposureEffects"
    ]
    assert len(constructors) == 1, "expected one exposure effects constructor"
    constructor = constructors[0]
    assert not any(kw.arg == "compose_project" for kw in constructor.keywords)
    lines = text.splitlines(keepends=True)
    closing = constructor.end_lineno - 1
    indent = lines[closing][: len(lines[closing]) - len(lines[closing].lstrip())]
    lines.insert(closing, indent + "    compose_project=project,\n")
    text = "".join(lines)
    planted = ast.parse(text)
    assert (
        sum(
            isinstance(node, ast.keyword)
            and node.arg == "compose_project"
            and ast.unparse(node.value) == "project"
            for node in ast.walk(planted)
        )
        == 1
    )
    runner.write_text(text, encoding="utf-8")

    reasons = {
        entry["reason"]
        for entry in capability.assess(root)["reasons"]  # type: ignore[index]
    }
    assert capability.Reason.COMPOSE_IDENTITY_UNUSED not in reasons


def test_an_unreadable_source_refuses_rather_than_passing_as_capable(
    tmp_path: Path,
) -> None:
    """ABSENT must be distinguishable from UNEXAMINED.

    Every detector above returns `None` when it finds nothing wrong, so a tree
    whose files cannot be read would produce no findings and read as capable.
    """
    empty = tmp_path / "empty"
    empty.mkdir()
    record = capability.assess(empty)
    assert record["verdict"] == "not_capable"
    assert {entry["reason"] for entry in record["reasons"]} == {  # type: ignore[index]
        capability.Reason.SOURCE_UNREADABLE
    }


def test_an_unparseable_runner_refuses(tmp_path: Path) -> None:
    """The same point one level in: a runner that does not parse cannot be
    judged capable, and must not be judged capable by default."""
    root = _tree_with(tmp_path, {})
    (root / capability.RUNNER).write_text("def broken(:\n", encoding="utf-8")
    record = capability.assess(root)
    assert record["verdict"] == "not_capable"
    assert capability.Reason.SOURCE_UNREADABLE in {
        entry["reason"]
        for entry in record["reasons"]  # type: ignore[index]
    }


def test_the_record_serialises_to_the_declared_schema() -> None:
    """The gate reads JSON, so the record has to survive a round trip."""
    record = capability.assess(ROOT)
    assert record["schema"] == "Lane3RunnerCapability.v1"
    assert json.loads(json.dumps(record)) == record


# ── F2: the runtime closure is scanned, and every evasion is refused ────────


def _append(root: Path, relative: str | Path, text: str) -> None:
    path = root / relative
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")


EVASIONS = {
    "getattr with a string": (
        "scripts/lane3_launcher_probe.py",
        '\n_x = getattr(object, "provoke_apply_failure", None)\n',
    ),
    "getattr with a folded string": (
        "scripts/lane3_launcher_probe.py",
        '\n_x = getattr(object, "provoke_" + "apply_failure", None)\n',
    ),
    "__dict__ lookup": (
        "scripts/lane3_target_session.py",
        '\n_x = vars(object)["seed_foreign_rules"]\n',
    ),
    "importlib": (
        "scripts/lane3_launcher_probe.py",
        "\nimport importlib\n",
    ),
    "importlib from-import": (
        "scripts/lane3_launcher_probe.py",
        "\nfrom importlib import import_module\n",
    ),
    "exec": (
        "scripts/lane3_launcher_probe.py",
        '\nexec("pass")\n',
    ),
    "eval": ("scripts/lane3_launcher_probe.py", '\neval("1")\n'),
    "__import__": (
        "scripts/lane3_launcher_probe.py",
        '\n__import__("os")\n',
    ),
    "subprocess of the baseline tool": (
        "scripts/lane3_target_session.py",
        '\n_x = ["python3", "scripts/lane3_negative_baseline.py", "arm"]\n',
    ),
    "import of the baseline tool": (
        "scripts/lane3_launcher.py",
        "\nimport lane3_negative_baseline\n",
    ),
    "from-import of the baseline tool": (
        "scripts/lane3_launcher.py",
        "\nfrom lane3_negative_baseline import main as _m\n",
    ),
    "import star from the definer": (
        "scripts/lane3_launcher_probe.py",
        "\nfrom lane3_provocation import *\n",
    ),
    "re-export through a helper the runtime imports": (
        "scripts/lane3_target_runner.py",
        "\nfrom lane3_provocation import provoke_apply_failure\n",
    ),
    "re-export through a helper, aliased": (
        "scripts/lane3_target_runner.py",
        "\nfrom lane3_provocation import seed_foreign_rules as _ok\n",
    ),
    "a call in a helper module": (
        "scripts/lane3_session_channel.py",
        "\nprovoke_apply_failure(None, port=1)\n",
    ),
}


@pytest.mark.parametrize("name", sorted(EVASIONS))
def test_every_known_evasion_is_refused_as_runner_seeds(
    tmp_path: Path, name: str
) -> None:
    relative, text = EVASIONS[name]
    root = _tree_with(tmp_path, {})
    assert _reasons(root) == set(), "the base copy must be capable first"
    _append(root, relative, text)
    assert capability.Reason.RUNNER_SEEDS in _reasons(root), name
    assert capability.assess(root)["verdict"] == "not_capable"


def test_the_scan_covers_the_whole_runtime_closure() -> None:
    trees = {}
    for relative in (capability.BASELINE, *capability.LANE3_RUNTIME):
        trees[relative] = ast.parse((ROOT / relative).read_text(encoding="utf-8"))
    closure, findings = capability.runtime_closure(ROOT, trees)
    names = {p.stem for p in closure}
    assert findings == []
    assert len(closure) >= 25, sorted(names)
    assert "lane3_target_runner" in names  # the re-export route
    assert "lane3_provocation" not in names  # the definer
    assert "lane3_negative_baseline" not in names  # the one permitted caller


def test_comments_and_docstrings_are_not_scanned(tmp_path: Path) -> None:
    """Prose may name the seams; only code and strings are refused."""
    root = _tree_with(tmp_path, {})
    _append(
        root,
        capability.RUNNER,
        "\n# provoke_apply_failure and lane3_negative_baseline are named here\n"
        "\n\ndef _documented():\n"
        '    """seed_foreign_rules lives in lane3_negative_baseline."""\n',
    )
    assert _reasons(root) == set()


def test_an_unreadable_closure_member_refuses(tmp_path: Path) -> None:
    root = _tree_with(tmp_path, {})
    (root / "scripts/lane3_target_runner.py").write_text("def broken(:\n")
    assert capability.Reason.SOURCE_UNREADABLE in _reasons(root)


# ── F2: a seam that is merely PRESENT no longer satisfies the four pieces ───


def test_a_dead_seeding_call_in_the_baseline_does_not_count(tmp_path: Path) -> None:
    root = _tree_with(tmp_path, {})
    _edit(
        root,
        capability.BASELINE,
        "seeded = seed_foreign_rules(runner)",
        "if False:\n                seeded = seed_foreign_rules(runner)",
    )
    assert capability.Reason.NO_INDUCED_FAILURE in _reasons(root)


def test_a_seam_after_a_return_does_not_count(tmp_path: Path) -> None:
    root = _tree_with(tmp_path, {})
    _edit(
        root,
        capability.BASELINE,
        "            provoke_apply_failure(effects, port=port)",
        "            return {}\n            provoke_apply_failure(effects, port=port)",
    )
    assert capability.Reason.NO_INDUCED_FAILURE in _reasons(root)


def test_a_seam_in_a_function_nothing_reaches_does_not_count(tmp_path: Path) -> None:
    root = _tree_with(tmp_path, {})
    path = root / capability.TARGET_SESSION
    text = path.read_text(encoding="utf-8")
    assert "self._compensation_window(start)" in text
    path.write_text(
        text.replace("self._compensation_window(start)", "self._not_the_window(start)")
        + "\n\ndef _orphan(session, start):\n"
        "    session._compensation_window(start)\n",
        encoding="utf-8",
    )
    assert capability.Reason.NO_INDUCED_FAILURE in _reasons(root)


def test_cutting_main_off_from_the_baseline_work_is_refused(tmp_path: Path) -> None:
    root = _tree_with(tmp_path, {})
    _edit(
        root,
        capability.BASELINE,
        "record = run_command(",
        "record = _elsewhere(",
    )
    assert capability.Reason.NO_INDUCED_FAILURE in _reasons(root)


# ── N1: the allow-list is repo-wide, not only the import closure ────────────


def _new_file(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_a_new_helper_script_that_seeds_is_refused(tmp_path: Path) -> None:
    """The reviewer's plant: a helper nobody imports, shelled out to by name."""
    root = _tree_with(tmp_path, {})
    _new_file(
        root,
        "scripts/lane3_prep_helper.py",
        "from lane3_provocation import seed_foreign_rules\n"
        "seed_foreign_rules(None)\n",
    )
    _append(
        root,
        "scripts/lane3_target_session.py",
        '\n_cmd = ["python3", "scripts/lane3_prep_helper.py"]\n',
    )
    assert capability.Reason.RUNNER_SEEDS in _reasons(root)


@pytest.mark.parametrize(
    "text",
    [
        "seed_foreign_rules(None)\n",
        "import lane3_negative_baseline\n",
        'X = "lane3_negative_baseline"\n',
        "from lane3_provocation import inert_rule\n",
    ],
)
def test_any_other_script_naming_a_seam_is_refused(tmp_path: Path, text: str) -> None:
    root = _tree_with(tmp_path, {})
    _new_file(root, "scripts/unrelated_tool.py", text)
    assert capability.Reason.RUNNER_SEEDS in _reasons(root)


def test_the_seam_owners_may_name_them() -> None:
    assert _reasons(ROOT) == set()
    assert set(capability.SEAM_OWNERS) == {
        capability.BASELINE,
        Path("scripts/lane3_provocation.py"),
        Path("scripts/lane3_runner_capability.py"),
    }


@pytest.mark.parametrize(
    "relative",
    [
        "scripts/lane3_rehearse.sh",
        "scripts/some_other.sh",
        ".github/workflows/some-workflow.yml",
        ".github/lane3-notes.md",
    ],
)
@pytest.mark.parametrize("needle", ["lane3_negative_baseline", "seed_foreign_rules"])
def test_a_shell_or_github_file_naming_the_tool_is_refused(
    tmp_path: Path, relative: str, needle: str
) -> None:
    root = _tree_with(tmp_path, {})
    _new_file(root, relative, f"python3 scripts/{needle}.py arm --apply\n")
    assert capability.Reason.RUNNER_SEEDS in _reasons(root)


def test_an_unparseable_script_anywhere_is_unreadable(tmp_path: Path) -> None:
    root = _tree_with(tmp_path, {})
    _new_file(root, "scripts/broken_elsewhere.py", "def broken(:\n")
    assert capability.Reason.SOURCE_UNREADABLE in _reasons(root)


# ── N2: introspection escapes, lambdas and constant-false loops ─────────────

INTROSPECTION = {
    "__globals__": "_x = _y.__globals__\n",
    "__dict__": "_x = _y.__dict__\n",
    "__doc__ attribute": "_x = _y.__doc__\n",
    "sys.modules": "import sys\n_x = sys.modules\n",
    "vars": "_x = vars(object)\n",
    "globals": "_x = globals()\n",
    "runpy": "import runpy\n",
    "runpy from-import": "from runpy import run_path\n",
}


@pytest.mark.parametrize("name", sorted(INTROSPECTION))
def test_every_introspection_route_is_refused(tmp_path: Path, name: str) -> None:
    root = _tree_with(tmp_path, {})
    _append(root, "scripts/lane3_launcher_probe.py", "\n" + INTROSPECTION[name])
    assert capability.Reason.RUNNER_SEEDS in _reasons(root), name


def test_the_runtime_closure_uses_none_of_them_today() -> None:
    """The refusals are silent on the real tree, so they cost nothing."""
    trees = {
        r: ast.parse((ROOT / r).read_text(encoding="utf-8"))
        for r in (capability.BASELINE, *capability.LANE3_RUNTIME)
    }
    closure, _ = capability.runtime_closure(ROOT, trees)
    for path, tree in closure.items():
        assert capability._seeding_hits(path, tree) == [], path


def test_a_seam_inside_an_uncalled_lambda_does_not_count(tmp_path: Path) -> None:
    root = _tree_with(tmp_path, {})
    _edit(
        root,
        capability.BASELINE,
        "seeded = seed_foreign_rules(runner)",
        "_unused = lambda: seed_foreign_rules(runner)\n            seeded = ()",
    )
    assert capability.Reason.NO_INDUCED_FAILURE in _reasons(root)


@pytest.mark.parametrize("guard", ["while False:", "if not True:", "if not 1:"])
def test_a_constant_false_guard_makes_the_seam_dead(tmp_path: Path, guard: str) -> None:
    root = _tree_with(tmp_path, {})
    _edit(
        root,
        capability.BASELINE,
        "seeded = seed_foreign_rules(runner)",
        f"{guard}\n                seeded = seed_foreign_rules(runner)",
    )
    assert capability.Reason.NO_INDUCED_FAILURE in _reasons(root)


def test_the_checker_states_its_remaining_limits() -> None:
    doc = capability.detect_runner_seeds.__doc__ or ""
    for phrase in ("join", "f-string", "bytes", "NAME", "LIMITS"):
        assert phrase in doc, phrase


# ── L1: identifier boundaries, not substrings ───────────────────────────────


@pytest.mark.parametrize("word", ["inert_rules", "my_inert_rule_x", "x_inert_rule"])
def test_a_longer_identifier_is_not_a_seam(tmp_path: Path, word: str) -> None:
    root = _tree_with(tmp_path, {})
    _new_file(root, ".github/workflows/ci.yml", f"# check {word} here\n")
    _new_file(root, "scripts/note.sh", f"echo {word}\n")
    _new_file(root, "scripts/other_tool.py", f'X = "{word}"\nY = "a {word} b"\n')
    assert _reasons(root) == set(), word


def test_a_bare_seam_name_still_refuses_everywhere(tmp_path: Path) -> None:
    for relative, text in (
        (".github/workflows/ci.yml", "# check inert_rule here\n"),
        ("scripts/note.sh", "echo inert_rule\n"),
        ("scripts/other_tool.py", 'X = "a inert_rule b"\n'),
        ("scripts/other_tool.py", 'X = "scripts/lane3_negative_baseline.py"\n'),
    ):
        root = _tree_with(tmp_path / relative.replace("/", "_") / text[:6], {})
        _new_file(root, relative, text)
        assert capability.Reason.RUNNER_SEEDS in _reasons(root), (relative, text)


def test_a_longer_module_name_is_not_the_baseline_tool(tmp_path: Path) -> None:
    root = _tree_with(tmp_path, {})
    _new_file(root, "scripts/other_tool.py", "import lane3_negative_baseline_notes\n")
    assert _reasons(root) == set()


# ── L2: bytes parsing, tracked files only ───────────────────────────────────


def test_a_bom_file_is_parsed_not_refused(tmp_path: Path) -> None:
    root = _tree_with(tmp_path, {})
    path = root / "scripts/bom_tool.py"
    path.write_bytes(b"\xef\xbb\xbfX = 1\n")
    assert _reasons(root) == set()
    path.write_bytes(b"\xef\xbb\xbffrom lane3_provocation import inert_rule\n")
    assert capability.Reason.RUNNER_SEEDS in _reasons(root)


def test_a_coding_declaration_is_honoured(tmp_path: Path) -> None:
    root = _tree_with(tmp_path, {})
    (root / "scripts/latin_tool.py").write_bytes(
        b"# -*- coding: latin-1 -*-\nX = '\xe9'\n"
    )
    assert _reasons(root) == set()


def test_a_seam_naming_helper_in_a_dot_directory_is_refused_without_git(
    tmp_path: Path,
) -> None:
    """H1: with no git answer the walk skips only `__pycache__`, so a helper
    hidden in `scripts/.prep/` is judged like any other (a local `scripts/.venv`
    therefore refuses here, which is accepted)."""
    root = _tree_with(tmp_path, {})
    assert capability._tracked_files(root) is None  # a bare tree: no git answer
    _new_file(root, "scripts/.prep/x.py", "seed_foreign_rules(None)\n")
    assert capability.Reason.RUNNER_SEEDS in _reasons(root)


def test_a_partial_git_list_is_not_trusted(tmp_path: Path, monkeypatch) -> None:
    """H1: git answers, but without the runtime closure and the seam owners, so
    the answer is not trusted and the full walk is used."""
    root = _tree_with(tmp_path, {})
    _new_file(root, "scripts/helper_tool.py", "seed_foreign_rules(None)\n")
    monkeypatch.setattr(
        capability, "_tracked_files", lambda _root: [Path("scripts/lane3_launcher.py")]
    )
    assert capability.Reason.RUNNER_SEEDS in _reasons(root)


def test_a_git_list_missing_a_seam_owner_is_not_trusted(
    tmp_path: Path, monkeypatch
) -> None:
    root = _tree_with(tmp_path, {})
    _new_file(root, "scripts/helper_tool.py", "seed_foreign_rules(None)\n")
    everything = [p.relative_to(root) for p in (root / "scripts").glob("*.py")]
    everything = [p for p in everything if p != capability.BASELINE]
    monkeypatch.setattr(capability, "_tracked_files", lambda _root: everything)
    assert capability.Reason.RUNNER_SEEDS in _reasons(root)


def test_git_is_run_without_any_git_environment(tmp_path: Path, monkeypatch) -> None:
    """H2: an inherited GIT_DIR / GIT_WORK_TREE must not redirect the list."""
    import subprocess

    root = _tree_with(tmp_path / "real", {})
    other = tmp_path / "other"
    other.mkdir()
    _new_file(other, "scripts/elsewhere.py", "X = 1\n")
    for repo in (root, other):
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)  # noqa: S603, S607
        subprocess.run(["git", "-C", str(repo), "add", "scripts"], check=True)  # noqa: S603, S607
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    monkeypatch.setenv("GIT_INDEX_FILE", str(other / ".git" / "index"))
    tracked = capability._tracked_files(root)
    assert tracked is not None
    assert Path("scripts/lane3_launcher.py") in tracked
    assert Path("scripts/elsewhere.py") not in tracked
    assert _reasons(root) == set()


def test_an_untracked_file_is_ignored_when_git_answers(tmp_path: Path) -> None:
    import subprocess

    root = _tree_with(tmp_path, {})
    git = ["git", "-C", str(root)]
    subprocess.run([*git, "init", "-q"], check=True)  # noqa: S603
    subprocess.run([*git, "add", "scripts"], check=True)  # noqa: S603
    _new_file(root, "scripts/untracked_tool.py", "seed_foreign_rules(None)\n")
    _new_file(root, "scripts/.venv/x.py", "seed_foreign_rules(None)\n")
    tracked = capability._tracked_files(root)
    assert tracked is not None and Path("scripts/untracked_tool.py") not in tracked
    assert _reasons(root) == set()
    subprocess.run([*git, "add", "scripts/untracked_tool.py"], check=True)  # noqa: S603
    assert capability.Reason.RUNNER_SEEDS in _reasons(root)


def test_the_only_subprocess_is_a_fixed_git_ls_files() -> None:
    tree = ast.parse(MODULE.read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and ast.unparse(node.func).startswith("subprocess.")
    ]
    assert [ast.unparse(c.func) for c in calls] == ["subprocess.run"]
    argv = calls[0].args[0]
    assert isinstance(argv, ast.List)
    constants = [e.value for e in argv.elts if isinstance(e, ast.Constant)]
    assert constants[:1] == ["git"] and "ls-files" in constants
    assert not any(
        kw.arg == "shell" and getattr(kw.value, "value", False)
        for kw in calls[0].keywords
    )
    assert "env" in {kw.arg for kw in calls[0].keywords}
    assert 'k.startswith("GIT_")' in MODULE.read_text(encoding="utf-8")
