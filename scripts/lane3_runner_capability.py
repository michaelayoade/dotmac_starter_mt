#!/usr/bin/env python3
"""``Lane3RunnerCapability.v1`` — can this SOURCE produce a rehearsal receipt?

A candidate wheel is built once and then depended on by a restore proof, an
issuer stand-up and a Lane 3 rehearsal before anything publishes it. Nothing
stopped a candidate being spent at a SHA whose runner **cannot produce a receipt
at all** — and today's `main` is exactly that SHA: the far-end sentinel makes
`qualify_vantage` refuse before the first `results.record`, so the run dies at
qualification and `build_receipt` is never reached.

This record answers one question, before the build: **could this source ever
green?** It is structurally incapable of answering **did it?**, and that
distinction is the whole design rather than a caution.

## Why it cannot claim a rehearsal ran or passed

`foundation-candidate.yml` deliberately does NOT gate on a passing rehearsal —
that is what breaks the bootstrap loop, and it stays. A capability record that
could be satisfied by a passing run would quietly reintroduce the loop from the
other side. So three properties hold, and none of them is a promise:

1. **It cannot be handed a result.** Every input is a path to a file in this
   repository. There is no run id, no receipt path, no SHA, no API, no network.
   A function that cannot RECEIVE a rehearsal outcome cannot report one.
2. **Its vocabulary cannot spell it.** :class:`Verdict` has two members and
   neither is `passed`, `ran`, `executed` or `green`.
3. **It cannot reach the receipt's vocabulary.** `dotmac_deployment_foundation
   .rehearsal.RequirementStatus` has six members, three of which
   (`executed_passed`, `executed_failed`, `not_executed`) are precisely the
   words this record must not be able to say. It is deliberately NOT imported
   and deliberately NOT reused.

**Point 3 is a standing instruction, not an observation.** The tempting
future edit is to "unify the two enums" — one status vocabulary for the lane,
less duplication, obviously tidier. Doing that hands this record the words
`executed_passed` and `executed_failed`, and from that moment a capability
verdict and a rehearsal outcome are the same type and nothing structural keeps
them apart. The duplication is the guard. Leave it.

`tests/architecture/test_lane3_runner_capability.py` enforces all three: an
import allowlist ratcheted in both directions, a refusal of any `Verdict` member
outside the declared pair, and a refusal of any schema field whose name matches
the outcome vocabulary.

## Why six reasons and not one aggregate

A gate that says `not_capable` without saying why is a gate whose only observed
value is the one somebody hardcoded. Each reason below is detected separately,
reported separately, and planted separately: repairing exactly one flips exactly
one, and a source with none of them reaches `capable`. Both directions are
proved, because a refusal that has never been observed turning into an
acceptance is a constant wearing a function's shape.

## What this establishes, and what it does not

It establishes that the runner has, or has not, the structural pieces a receipt
requires: a far-end observation it does not fabricate, a measured service state,
a vantage inside the accepted source set, the ruled two-target path for item 8
(the pre-lease baseline tool provokes and seeds; the runner never does), and a
Compose identity that reaches the effects.

**It does not establish that any of them works.** A `capable` verdict means the
source could produce a receipt, not that it would produce a passing one, and not
that anyone ran it. The receipt remains the only evidence a rehearsal happened,
and `require_rehearsal.py` remains the only thing that reads one.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

SCHEMA = "Lane3RunnerCapability.v1"

#: The runner, and the collector that supplies its external half.
RUNNER = Path("scripts/exposure_rehearsal_runner.py")
COLLECTOR = Path("scripts/exposure-rehearsal/collect_probe_evidence.sh")

#: The pre-lease negative-baseline tool: the ONE ruled home of the provocation
#: (Michael, 2026-11-08: "No Runner seeding"). The runtime files below must not
#: seed; the driver that observes the compensation is the two-target path.
BASELINE = Path("scripts/lane3_negative_baseline.py")
TARGET_SESSION = Path("scripts/lane3_target_session.py")
LAUNCHER = Path("scripts/lane3_launcher.py")
LANE3_RUNTIME = (
    RUNNER,
    TARGET_SESSION,
    LAUNCHER,
    Path("scripts/lane3_launcher_negative.py"),
    Path("scripts/lane3_launcher_probe.py"),
)

#: The named seams, DECLARED rather than inferred: "does this source provoke a
#: real failure?" is not answerable by pattern-matching arbitrary code, and a
#: detector that guessed would be satisfied by any `raise` anywhere.
PROVOCATION_SEAM = "provoke_apply_failure"
SEEDING_SEAM = "seed_foreign_rules"
SEEDING_SEAMS = frozenset({PROVOCATION_SEAM, SEEDING_SEAM, "inert_rule"})
#: The negative role's compensation window (target session) and the positive
#: row 8 that re-derives compensation offline (launcher).
BASELINE_NAME = "lane3_negative_baseline"
#: The definer of the seams: the one runtime-closure module allowed to name them.
SEAM_DEFINER = "lane3_provocation"
#: Names that are only ever an escape hatch around a static scan. None is used
#: anywhere in the runtime import closure today.
DYNAMIC_ESCAPES = frozenset({"exec", "eval", "compile", "__import__"})
#: Introspection routes to a function or module that was never named. None is
#: used anywhere in the runtime import closure today.
INTROSPECTION_ATTRIBUTES = frozenset({"__globals__", "__dict__", "__doc__"})
INTROSPECTION_NAMES = frozenset({"vars", "globals", "__doc__", "__globals__"})
#: The only scripts allowed to name the seams or the baseline tool, repo-wide.
SEAM_OWNERS = (
    BASELINE,
    Path("scripts/lane3_provocation.py"),
    Path("scripts/lane3_runner_capability.py"),
)
#: The entry each four-piece file must reach its seam from. Reachability is
#: computed over NAMES inside the module (see `_live_call_names`).
ENTRYPOINTS = {BASELINE: "main", TARGET_SESSION: "main", LAUNCHER: "drive"}
NEGATIVE_WINDOW_SEAM = "_compensation_window"
ROW8_SEAM = "compensation_row"

#: The named seam that observes `accept_public_exposure_evidence` refusing a
#: real probe from inside an accepted source set — item 12's whole subject.
INSIDE_REFUSAL_SEAM = "refusal_fired_for_the_right_reason"

#: The keyword through which the derived Compose project must reach the effects.
#: `ComposeHostExposureEffects` labels every object it creates with the project
#: it is given; a derived name that never reaches it names nothing.
COMPOSE_PROJECT_KEYWORD = "compose_project"

_SENTINEL = re.compile(r"__TARGET_OBSERVED_V[46]__")
_OBSERVED_SOURCE = re.compile(r"observed_source_v[46]")
_LITERAL_SERVICE_STATE = re.compile(r'\\?"service_running\\?"\s*:\s*(true|false)\b')
_LITERAL_PRIVATE_INSIDE = re.compile(
    r'\\?"private_inside\\?"\s*:\s*\{[^}]*\\?"reachable\\?"\s*:\s*(true|false)\b'
)
_LITERAL_PRIVILEGED = re.compile(
    r'\\?"privileged_vantage_refused\\?"\s*:\s*(null|true|false)\b'
)


class Verdict(StrEnum):
    """The only two things this record can say.

    There is no `passed`, `ran`, `executed` or `green` member, and adding one
    would be adding the ability to make a claim this record has no evidence for.
    """

    CAPABLE = "capable"
    NOT_CAPABLE = "not_capable"


class Reason(StrEnum):
    """Why a source cannot produce a rehearsal receipt.

    Members carry explicit string values because they are written into a JSON
    record a person reads. Each is detected independently — an aggregate would
    send a fix-writer round the loop once per defect.
    """

    #: The collector emits a sentinel where the TARGET's observation of this
    #: vantage's source address belongs. `qualify_vantage` refuses on the
    #: mismatch branch, `_qualify` raises before the first `results.record`, and
    #: no receipt is produced AT ALL — this is not a failing item.
    FAR_END_SENTINEL = "far_end_sentinel"

    #: `service_running` is asserted as a literal rather than observed, and the
    #: runner reads an ABSENT key as `True`. Item 13 requires the negative to be
    #: measured against a running service; a literal is about no moment.
    SERVICE_STATE_ASSERTED = "service_state_asserted"

    #: No vantage inside the accepted source set exists, so items 12 and 16 can
    #: only be `executed_failed`: `private_inside` is a literal `false` and
    #: `privileged_vantage_refused` is a literal `null`.
    NO_INSIDE_VANTAGE = "no_inside_vantage"

    #: Item 8's ruled two-target path is incomplete: the negative baseline tool
    #: does not provoke and seed, the target session has no compensation
    #: window, or the launcher does not record the compensation row. Item 8
    #: caps the lane at 15 of 16.
    NO_INDUCED_FAILURE = "no_induced_failure"

    #: A Lane 3 runtime file seeds or provokes. Michael's 2026-11-08 ruling is
    #: "No Runner seeding"; the call belongs to the pre-lease baseline tool.
    RUNNER_SEEDS = "runner_seeds"

    #: The derived Compose project never reaches the effects, so item 1 passes
    #: carrying an evidence pointer that names a project Docker never created.
    COMPOSE_IDENTITY_UNUSED = "compose_identity_unused"

    #: A source file this record must read is missing or unparseable. Never a
    #: pass: absent must be distinguishable from unexamined.
    SOURCE_UNREADABLE = "source_unreadable"


@dataclass(frozen=True, slots=True)
class Finding:
    """One reason, with the source location a reader checks it against."""

    reason: Reason
    detail: str
    evidence: tuple[str, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, object]:
        return {
            "reason": str(self.reason),
            "detail": self.detail,
            "evidence": list(self.evidence),
        }


def _read(root: Path, relative: Path) -> tuple[str | None, Finding | None]:
    path = root / relative
    try:
        return path.read_text(encoding="utf-8-sig"), None
    except OSError as exc:
        return None, Finding(
            Reason.SOURCE_UNREADABLE,
            f"{relative} could not be read ({exc}). A capability verdict over a "
            "file this record cannot open would be a verdict about nothing",
            (str(relative),),
        )


def _lines_matching(text: str, pattern: re.Pattern[str], relative: Path) -> list[str]:
    return [
        f"{relative}:{number}"
        for number, line in enumerate(text.splitlines(), 1)
        if pattern.search(line)
    ]


# ── the five detectors ──────────────────────────────────────────────────────


def detect_far_end_sentinel(collector: str) -> Finding | None:
    """The collector must not fabricate the far end's observation.

    A vantage cannot self-certify where it egresses from; only the target can
    say what source address it saw. A sentinel is non-empty, so `qualify_vantage`
    refuses through the MISMATCH branch rather than the empty one — either way
    before any item is recorded.
    """
    sentinels = _lines_matching(collector, _SENTINEL, COLLECTOR)
    if not sentinels:
        return None
    return Finding(
        Reason.FAR_END_SENTINEL,
        "the collector emits a sentinel where the target's observation of this "
        "vantage's source address belongs, so `_qualify` raises before the "
        "first `results.record` and no receipt is produced at all",
        tuple(sentinels),
    )


def detect_service_state_asserted(
    collector: str, runner_tree: ast.AST
) -> Finding | None:
    """Two halves, and either alone is enough to refuse.

    The collector ASSERTS a service state it does not observe, and the runner
    reads an ABSENT key as a running service — so an evidence file that simply
    omits the key is indistinguishable from one that measured it up.
    """
    literals = _lines_matching(collector, _LITERAL_SERVICE_STATE, COLLECTOR)
    defaults_true = [
        node
        for node in ast.walk(runner_tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and len(node.args) == 2
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "service_running"
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value is True
    ]
    if not literals and not defaults_true:
        return None
    evidence = tuple(literals) + tuple(
        f"{RUNNER}:{node.lineno}" for node in defaults_true
    )
    halves = []
    if literals:
        halves.append(f"{len(literals)} asserted literal(s) in the collector")
    if defaults_true:
        halves.append("the runner reads an absent key as a running service")
    return Finding(
        Reason.SERVICE_STATE_ASSERTED,
        "item 13 requires the negative probe to be measured against a RUNNING "
        f"service, and a literal is about no moment at all: {'; '.join(halves)}",
        evidence,
    )


def detect_no_inside_vantage(collector: str, runner_tree: ast.AST) -> Finding | None:
    """Items 12 and 16 both need a vantage INSIDE the accepted source set.

    Two halves, because removing the literals is not the same as taking the
    measurement. A collector that simply stopped emitting them would satisfy a
    detector written only against the literals, and the items would then fail on
    absent keys — the defect relocated rather than repaired.

    So the second half looks for the MECHANISM: item 12 is a refusal, and the
    only thing that can produce it is `accept_public_exposure_evidence` reached
    through the declared seam. Named rather than pattern-matched, for the same
    reason the provocation seam is.
    """
    private = _lines_matching(collector, _LITERAL_PRIVATE_INSIDE, COLLECTOR)
    privileged = _lines_matching(collector, _LITERAL_PRIVILEGED, COLLECTOR)
    calls_seam = any(
        (getattr(node.func, "id", None) or getattr(node.func, "attr", None))
        == INSIDE_REFUSAL_SEAM
        for node in ast.walk(runner_tree)
        if isinstance(node, ast.Call)
    )
    if not private and not privileged and calls_seam:
        return None
    detail = []
    if private or privileged:
        detail.append("the collector still emits them as literals")
    if not calls_seam:
        detail.append(
            f"the runner calls no {INSIDE_REFUSAL_SEAM}(), so nothing observes "
            "`accept_public_exposure_evidence` refusing a real probe"
        )
    return Finding(
        Reason.NO_INSIDE_VANTAGE,
        "items 12 and 16 need a vantage inside the accepted source set: "
        + "; ".join(detail),
        tuple(private) + tuple(privileged) + ((str(RUNNER),) if not calls_seam else ()),
    )


def _call_name(node: ast.Call) -> str | None:
    return getattr(node.func, "id", None) or getattr(node.func, "attr", None)


def _expr_calls(node: ast.AST) -> set[str]:
    """Names called by an expression, NOT descending into lambdas (a lambda body
    runs only if the lambda is called, so its calls are not live here)."""
    found: set[str] = set()
    pending = [node]
    while pending:
        current = pending.pop()
        if isinstance(current, ast.Lambda):
            continue
        if isinstance(current, ast.Call) and (name := _call_name(current)):
            found.add(name)
        pending.extend(ast.iter_child_nodes(current))
    return found


def _constant_truth(test: ast.expr) -> bool | None:
    """The truth of a constant test, including `not <constant>`, else None."""
    if isinstance(test, ast.Constant):
        return bool(test.value)
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        inner = _constant_truth(test.operand)
        return None if inner is None else not inner
    return None


def _block_calls(statements: list[ast.stmt]) -> set[str]:
    """Names called by statements that can run.

    Statements after a `return`/`raise`/`continue`/`break` in the same block,
    the dead branch of a constant `if`, and nested definitions (which run only
    when called, and are their own entries) are not counted.
    """
    found: set[str] = set()
    for statement in statements:
        found |= _statement_calls(statement)
        if isinstance(statement, ast.Return | ast.Raise | ast.Continue | ast.Break):
            break
    return found


def _statement_calls(statement: ast.stmt) -> set[str]:
    if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef):
        return set()
    if isinstance(statement, ast.If):
        truth = _constant_truth(statement.test)
        branch = (
            statement.body
            if truth is True
            else statement.orelse
            if truth is False
            else None
        )
        found = _expr_calls(statement.test)
        if branch is not None:
            return found | _block_calls(branch)
        return found | _block_calls(statement.body) | _block_calls(statement.orelse)
    if isinstance(statement, ast.While) and _constant_truth(statement.test) is False:
        return _expr_calls(statement.test) | _block_calls(statement.orelse)
    found: set[str] = set()
    for _, value in ast.iter_fields(statement):
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, ast.stmt):
                continue  # handled as a block below
            if isinstance(item, ast.excepthandler | ast.match_case):
                found |= _block_calls(item.body)
            elif isinstance(item, ast.AST):
                found |= _expr_calls(item)
        if (
            isinstance(value, list)
            and value
            and all(isinstance(i, ast.stmt) for i in value)
        ):
            found |= _block_calls(value)
    return found


def _live_call_names(tree: ast.AST, entry: str) -> set[str] | None:
    """Every name called on some path from function `entry`, or None if absent.

    NAME-based, so a method and a function sharing a name are conflated: that
    errs towards accepting, which is the limit of a static check and is why the
    behavioural tests exist. What it does refuse is a seam that is merely
    PRESENT: in a function nothing reaches, after a `return`/`raise`, or under a
    constant-false `if`.
    """
    functions: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            functions.setdefault(node.name, set()).update(_block_calls(node.body))
    if entry not in functions:
        return None
    reached: set[str] = set()
    pending = [entry]
    called: set[str] = set()
    while pending:
        name = pending.pop()
        if name in reached:
            continue
        reached.add(name)
        called |= functions.get(name, set())
        pending.extend(n for n in functions.get(name, ()) if n in functions)
    return called


def detect_no_induced_failure(trees: dict[Path, ast.AST]) -> Finding | None:
    """Item 8 needs the ruled two-target path, all four pieces, REACHABLE.

    * the baseline tool calls the provocation and the foreign seeding (the
      second is the vacuity guard: a restoration comparison over no foreign
      rules proves nothing);
    * the target session drives the negative compensation window;
    * the launcher records the compensation row.

    "Reachable" is chosen over "present": each seam must be called on a path
    from the file's entry (`main`, or `drive` for the launcher), by name, with
    statements after a return/raise and constant-false branches excluded. A
    dead call no longer clears it. This is still static: a reachable call that
    does the wrong thing is caught by `tests/unit/test_lane3_negative_baseline.py`,
    not here.
    """
    required = (
        (BASELINE, PROVOCATION_SEAM, "the baseline tool does not provoke"),
        (BASELINE, SEEDING_SEAM, "the baseline tool does not seed foreign rules"),
        (TARGET_SESSION, NEGATIVE_WINDOW_SEAM, "no negative compensation window"),
        (LAUNCHER, ROW8_SEAM, "the launcher records no compensation row"),
    )
    missing = []
    for path, seam, why in required:
        if path not in trees:
            continue
        live = _live_call_names(trees[path], ENTRYPOINTS[path])
        if live is None or seam not in live:
            missing.append((path, f"{why} on any path from {ENTRYPOINTS[path]}()"))
    if not missing:
        return None
    return Finding(
        Reason.NO_INDUCED_FAILURE,
        "item 8's ruled path is incomplete, so `transaction.rolled_back` has no "
        "reachable non-None value and item 8 caps the lane at 15 of 16: "
        + "; ".join(why for _, why in missing),
        tuple(sorted({str(path) for path, _ in missing})),
    )


def _doc_nodes(tree: ast.AST) -> set[int]:
    """Docstring constants: prose, never executed, so not scanned as strings."""
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(
            node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
        ):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                ids.add(id(body[0].value))
    return ids


def _folded_strings(node: ast.AST) -> str | None:
    """A constant string built by `+`, so `"provoke_" + "apply_failure"` is seen."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _folded_strings(node.left), _folded_strings(node.right)
        if left is not None and right is not None:
            return left + right
    return None


_TOKEN = re.compile(r"[A-Za-z0-9_]+")


def _names_a_needle(text: str) -> bool:
    """EXACT identifier tokens only: `inert_rules` and `my_inert_rule_x` are not
    `inert_rule`, while `scripts/lane3_negative_baseline.py` and a `+` fold of
    `"provoke_" + "apply_failure"` are."""
    needles = {*SEEDING_SEAMS, BASELINE_NAME}
    return bool(needles & set(_TOKEN.findall(text)))


def _seeding_hits(path: Path, tree: ast.AST, *, runtime: bool = True) -> list[str]:
    """Every way a file can name or reach a seeding seam or the baseline tool.

    `runtime=True` (the import closure of the runtime) also refuses the
    introspection and dynamic-import escapes; `runtime=False` (every other
    script) refuses only references to the seams and the baseline tool.
    """
    docs = _doc_nodes(tree)
    hits: list[str] = []
    for node in ast.walk(tree):
        line = f"{path}:{getattr(node, 'lineno', 0)}"
        if isinstance(node, ast.Call) and (
            _call_name(node) in SEEDING_SEAMS
            # bare names only: `re.compile` is not the builtin
            or (
                runtime
                and isinstance(node.func, ast.Name)
                and node.func.id in DYNAMIC_ESCAPES
            )
        ):
            hits.append(line)
        elif isinstance(node, ast.Attribute) and (
            node.attr in SEEDING_SEAMS
            or (runtime and node.attr in INTROSPECTION_ATTRIBUTES)
            or (
                runtime
                and node.attr == "modules"
                and isinstance(node.value, ast.Name)
                and node.value.id == "sys"
            )
        ):
            hits.append(line)
        elif isinstance(node, ast.Name) and (
            node.id in SEEDING_SEAMS
            or (
                runtime
                and (node.id in DYNAMIC_ESCAPES or node.id in INTROSPECTION_NAMES)
            )
        ):
            hits.append(line)
        elif isinstance(node, ast.Import | ast.ImportFrom):
            module = getattr(node, "module", None) or ""
            names = [a.name for a in node.names]
            if runtime and (
                {"importlib", "runpy"} & set(module.split("."))
                or any(n.split(".")[0] in {"importlib", "runpy"} for n in names)
            ):
                hits.append(line)
            if BASELINE_NAME in module.split(".") or any(
                BASELINE_NAME in n.split(".") for n in names
            ):
                hits.append(line)
            if any(n.split(".")[-1] in SEEDING_SEAMS for n in names):
                hits.append(line)
            if module.split(".")[0] == SEAM_DEFINER and "*" in names:
                hits.append(line)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) not in docs and _names_a_needle(node.value):
                hits.append(line)
        elif isinstance(node, ast.BinOp):
            folded = _folded_strings(node)
            if folded is not None and _names_a_needle(folded):
                hits.append(line)
    return hits


def _local_imports(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


def runtime_closure(
    root: Path, trees: dict[Path, ast.AST]
) -> tuple[dict[Path, ast.AST], list[Finding]]:
    """The scripts-local import closure of `LANE3_RUNTIME`, parsed.

    The definer (`lane3_provocation`) and the baseline tool are not scanned: the
    first IS the definition, the second is the one permitted caller (and is
    refused as an import by everyone else).
    """
    closure: dict[Path, ast.AST] = {}
    findings: list[Finding] = []
    pending = [p for p in LANE3_RUNTIME if p in trees]
    seen: set[Path] = set()
    while pending:
        relative = pending.pop()
        if relative in seen:
            continue
        seen.add(relative)
        tree = trees.get(relative)
        if tree is None:
            text, error = _read(root, relative)
            if text is None:
                findings.append(error)  # type: ignore[arg-type]
                continue
            try:
                tree = ast.parse(text)
            except SyntaxError as exc:
                findings.append(
                    Finding(
                        Reason.SOURCE_UNREADABLE,
                        f"{relative} does not parse ({exc})",
                        (str(relative),),
                    )
                )
                continue
        closure[relative] = tree
        for name in _local_imports(tree):
            candidate = Path("scripts") / f"{name}.py"
            if name in (SEAM_DEFINER, BASELINE_NAME):
                continue
            if (root / candidate).exists():
                pending.append(candidate)
    return closure, findings


def _tracked_files(root: Path) -> list[Path] | None:
    """`git ls-files scripts .github`, or None when git cannot answer.

    This is the module's ONE subprocess: a fixed argv, no shell, no input, and
    only the list of tracked file names is read. Every `GIT_*` variable is
    removed from the environment first, so an inherited `GIT_DIR`,
    `GIT_WORK_TREE` or `GIT_INDEX_FILE` cannot redirect the answer to another
    repository. The caller still decides whether to TRUST the list (see
    `repo_wide_hits`): a git answer is advice, not evidence.
    """
    environment = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    environment["GIT_NO_LAZY_FETCH"] = "1"  # redirects nothing (D-1369)
    try:
        done = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z", "--", "scripts", ".github"],
            capture_output=True,
            check=False,
            timeout=30,
            env=environment,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    names = done.stdout.decode("utf-8", "surrogateescape").split("\0")
    return [Path(name) for name in names if name]


def _walked_files(root: Path) -> list[Path]:
    """Every file under `scripts` and `.github`, skipping only `__pycache__`.

    Dot-directories are NOT skipped: this is the fail-closed path, taken when
    git is unavailable or its answer is not trusted, so a helper hidden in
    `scripts/.prep/` is judged like any other. (A local `scripts/.venv` will
    therefore refuse here, which is acceptable.)
    """
    found: list[Path] = []
    for top in ("scripts", ".github"):
        for path in sorted((root / top).rglob("*")):
            if path.is_file() and "__pycache__" not in path.relative_to(root).parts:
                found.append(path.relative_to(root))
    return found


def repo_wide_hits(
    root: Path, required: set[Path] | None = None
) -> tuple[list[str], list[Finding]]:
    """Seam and baseline-tool references anywhere under `scripts/` and `.github/`.

    The import closure only follows imports, so a NEW helper that seeds and is
    shelled out to from the runtime would escape it. Allow-list instead: only
    `SEAM_OWNERS` may name the seams or the baseline tool, in any `scripts/**/*.py`
    (AST: calls, attributes, names, imports, strings), and no `scripts/**/*.sh`
    or `.github/**` text may name them at all. Text is matched on identifier
    boundaries, so `inert_rules` is not `inert_rule`. Only tracked files are
    judged (`git ls-files`), but that list is TRUSTED only if it contains every
    file in `required` (the runtime closure and the seam owners); a partial or
    redirected answer falls back to a full walk that skips only `__pycache__`.
    Python is parsed from BYTES, so a BOM or a coding declaration is honoured.
    """
    hits: list[str] = []
    findings: list[Finding] = []
    files = _tracked_files(root)
    if files is None or not ({*SEAM_OWNERS, *(required or ())} <= set(files)):
        files = _walked_files(root)
    needles = (*SEEDING_SEAMS, BASELINE_NAME)
    pattern = re.compile(
        "(?<![A-Za-z0-9_])(?:" + "|".join(map(re.escape, needles)) + ")(?![A-Za-z0-9_])"
    )
    for relative in sorted(files):
        if "__pycache__" in relative.parts:
            continue
        path = root / relative
        top = relative.parts[0]
        if top == "scripts" and relative.suffix == ".py":
            if relative in SEAM_OWNERS:
                continue
            try:
                tree = ast.parse(path.read_bytes())
            except (OSError, SyntaxError, ValueError) as exc:
                findings.append(
                    Finding(
                        Reason.SOURCE_UNREADABLE,
                        f"{relative} could not be parsed ({type(exc).__name__}); a "
                        "script this record cannot read cannot be shown not to seed",
                        (str(relative),),
                    )
                )
                continue
            hits.extend(_seeding_hits(relative, tree, runtime=False))
        elif (top == "scripts" and relative.suffix == ".sh") or top == ".github":
            try:
                body = path.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError):
                continue
            if pattern.search(body):
                hits.append(str(relative))
    return hits, findings


def detect_runner_seeds(
    closure: dict[Path, ast.AST], extra: list[str] | None = None
) -> Finding | None:
    """No Lane 3 runtime module may seed, provoke, or reach the baseline tool.

    Scans the whole scripts-local import closure of the runtime (about 32
    modules), not five named files, so a re-export through a helper such as
    `lane3_target_runner` cannot hide it. Refuses: a call, attribute, name or
    import of a seam under any alias; `import *` from the definer; any import
    of the baseline tool; any non-docstring string (or constant `+` fold)
    containing a seam name or the baseline tool's name (`getattr`,
    `__dict__`, `subprocess` of the tool); and `exec`/`eval`/`compile`/
    `__import__`/`importlib`/`runpy`, and the introspection routes
    `__globals__`, `__dict__`, `__doc__`, `sys.modules`, `vars`, `globals`.
    Comments are not code and are not scanned. The same seam and baseline-tool
    references are also refused in every other `scripts/**/*.py`, and in any
    `scripts/**/*.sh` or `.github/**` text (see `repo_wide_hits`).

    LIMITS, stated rather than implied. This is a drift guard, not a sandbox:
    a determined author can still build a name at runtime through
    `"".join(...)`, an f-string, `bytes.decode()`, or a computed attribute path,
    and none of that is detected (only literal strings and `+` folds are). The
    four-piece reachability check resolves calls by NAME, so a dead method that
    shares a name with a live call (`_Dead.observe` beside `effects.observe()`)
    is over-accepted, as is a runtime-impossible guard that is not a constant.
    Those residuals are covered by the behavioural tests, by review, and by the
    fact that anyone able to defeat the check can edit it.
    """
    hits: list[str] = list(extra or [])
    for path, tree in closure.items():
        hits.extend(_seeding_hits(path, tree))
    if not hits:
        return None
    return Finding(
        Reason.RUNNER_SEEDS,
        "a Lane 3 runtime module seeds, provokes or reaches the baseline tool. "
        f"The ruling is `No Runner seeding`; that belongs to {BASELINE}, "
        "before the lease handoff",
        tuple(sorted(set(hits))),
    )


def detect_compose_identity_unused(runner_tree: ast.AST) -> Finding | None:
    """A derived Compose identity that reaches no consumer.

    `ComposeHostExposureEffects` labels every object with the project it is
    GIVEN. A derived name that reaches only an evidence string names a project
    Docker never created — and a false pointer inside a PASSING item is worse
    than an absent one, for the same reason `RequirementResult` refuses an empty
    detail: the pointer is checkable, and it is wrong.

    Either repair satisfies this and the record does not prefer one:

    * pass the derived name to the effects, so the claim becomes true; or
    * stop deriving it, and let the evidence name the project actually used.

    So the rule is stated as "derived and unconsumed" rather than "not passed as
    `compose_project=`" — a detector written for one repair would refuse the other.

    `lease.owns_project(...)` does NOT count as a consumer. It is `p.startswith(
    prefix)` over a name built by concatenating that prefix: true by
    construction, unable to fire, and its own `pragma` says so. A check that
    cannot fail consumes the name without using it.
    """
    derived = {
        node.targets[0].id
        for node in ast.walk(runner_tree)
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and "compose_project_prefix" in ast.dump(node.value)
    }
    if not derived:
        return None

    for node in ast.walk(runner_tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "owns_project":
            continue
        for argument in (*node.args, *(k.value for k in node.keywords)):
            if isinstance(argument, ast.Name) and argument.id in derived:
                return None

    return Finding(
        Reason.COMPOSE_IDENTITY_UNUSED,
        f"{sorted(derived)} is derived from the lease's Compose prefix and "
        "reaches no consumer — only an evidence string and a check that is true "
        "by construction. So item 1 passes carrying a pointer to a project "
        "Docker never created. Either pass it to the effects or stop deriving "
        "it; leaving both as they are is what this refuses",
        (str(RUNNER),),
    )


# ── the record ──────────────────────────────────────────────────────────────


def assess(root: Path) -> dict[str, object]:
    """The whole record, from source bytes and nothing else."""
    findings: list[Finding] = []

    collector, collector_error = _read(root, COLLECTOR)
    runner, runner_error = _read(root, RUNNER)
    findings.extend(f for f in (collector_error, runner_error) if f is not None)

    trees: dict[Path, ast.AST] = {}
    for relative in dict.fromkeys((BASELINE, *LANE3_RUNTIME)):
        if relative == RUNNER:
            text, error = runner, None  # already read, and any error recorded
        else:
            text, error = _read(root, relative)
        if text is None:
            findings.append(error)
            continue
        try:
            trees[relative] = ast.parse(text)
        except SyntaxError as exc:
            findings.append(
                Finding(
                    Reason.SOURCE_UNREADABLE,
                    f"{relative} does not parse ({exc}). A source that cannot be "
                    "read cannot be judged capable",
                    (str(relative),),
                )
            )
    runner_tree = trees.get(RUNNER)

    if collector is not None:
        findings.append(detect_far_end_sentinel(collector))
    if collector is not None and runner_tree is not None:
        findings.append(detect_service_state_asserted(collector, runner_tree))
        findings.append(detect_no_inside_vantage(collector, runner_tree))
    findings.append(detect_no_induced_failure(trees))
    closure, closure_findings = runtime_closure(root, trees)
    findings.extend(closure_findings)
    extra, extra_findings = repo_wide_hits(root, set(closure))
    findings.extend(extra_findings)
    findings.append(detect_runner_seeds(closure, extra))
    if runner_tree is not None:
        findings.append(detect_compose_identity_unused(runner_tree))

    reasons = [f for f in findings if f is not None]
    verdict = Verdict.NOT_CAPABLE if reasons else Verdict.CAPABLE
    return {
        "schema": SCHEMA,
        "verdict": str(verdict),
        "reasons": [f.as_dict() for f in reasons],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Decide whether this SOURCE could produce a Lane 3 rehearsal "
            "receipt. It cannot report whether a rehearsal ran or passed, and "
            "takes no input through which it could be told."
        )
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path("."),
        help="repository root to read the runner and collector from",
    )
    parser.add_argument("--out", type=Path, help="write the record here as JSON")
    parser.add_argument(
        "--summary", type=Path, help="append a human-readable summary here"
    )
    args = parser.parse_args(argv)

    record = assess(args.root)
    text = json.dumps(record, indent=2, sort_keys=True)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)

    reasons = record["reasons"]
    assert isinstance(reasons, list)
    if args.summary:
        lines = [f"### Lane 3 runner capability: `{record['verdict']}`", ""]
        lines += [
            f"- `{r['reason']}` — {r['detail']}"  # type: ignore[index]
            for r in reasons
        ] or ["- no refusals; this source could produce a receipt"]
        lines += [
            "",
            "This says the source COULD produce a receipt. It does not say a "
            "rehearsal ran, and it cannot: it reads source files and nothing "
            "else.",
        ]
        with args.summary.open("a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")

    if record["verdict"] == str(Verdict.NOT_CAPABLE):
        print(
            f"\nREFUSED: {len(reasons)} reason(s). Do not build a candidate at "
            "this revision — its runner cannot produce a rehearsal receipt.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
