"""AST fingerprints for the Foundation operator-job additivity guard (T14).

DESIGN (S2) invariant I-1: the deploy, rollback, recovery, support-job, render
and existing spec-parse code paths stay byte-identical when the operator-job
entry point lands. "Byte-identical" is checked on the PARSED tree, so comments
and formatting cannot hide or fake a change, and a changed statement cannot hide
inside an unchanged file name.

This module is import-light on purpose (stdlib only) so the committed baseline
can be regenerated from a pre-change commit with plain `python3 -I`:

    git show <base>:<path> | ...   # see `fingerprint_tree`

The guard is INVERTED: every existing `.py` under the package is whole-file
hashed EXCEPT the three files that must change, and a new module is refused
unless it is in `NEW_MODULES`. The three files get structured checks:

* **plan.py** - one `StepKind` member (`OPERATOR_JOB`) may be added.
* **spec.py** - every top-level node except `ComposeJob` is unchanged;
  `ComposeJob` is compared after removing the additive operator pieces; only
  the allow-listed new nodes may appear.
* **document.py** (the canonicalizer; on the deploy path) - hashed whole-file
  AFTER removing exactly ONE clause from the `_normalize` comprehension: the
  one whose `ast.dump` sha256 equals `DOCUMENT_CLAUSE_SHA`
  (`canonical_omit_when_none`). The removal count must be exactly 1, so a
  second clause, a changed clause or a missing clause all fail.
* **Deploy SIGTERM handler (WIDENING W-T14)** - three further files are no
  longer whole-file hashed, see the `DEPLOY_INTERRUPT_*` section at the foot:
  `deployment_evidence.py` is hashed after removing exactly the two
  `INTERRUPTED` enum members (and must equal the UNCHANGED whole-file baseline);
  `engine/run.py` and `providers/compose_host.py` are compared node by node
  against `foundation_deploy_interrupt_baseline.json` (taken from the base
  commit), with every changed or new node pinned to an exact `ast.dump` sha256.
* **cli.py** - every top-level definition except `build_parser` is unchanged;
  `build_parser` is compared after removing the statements that mention
  `run_job`; only `cmd_run_job` may be added.
"""

from __future__ import annotations

import ast
import copy
import hashlib
from pathlib import Path

#: The three existing files that must change; each has a structured check.
STRUCTURED_FILES: tuple[str, ...] = ("spec.py", "engine/plan.py", "cli.py")

#: New modules the change may add (relative to the package source directory).
NEW_MODULES: frozenset[str] = frozenset(
    {
        "operator_job.py",
        "operator_job_contract.py",
        "providers/compose_operator_job.py",
        "deploy_interrupt.py",
        "providers/compose_backup_client.py",
    }
)

#: The one StepKind member DESIGN section 9 allows to be added.
ADDED_STEP_KIND = "OPERATOR_JOB"

#: Identifier prefix marking an additive operator statement inside
#: `ComposeJob.parse` (DESIGN section 2: "the one optional field").
_OPERATOR_PREFIX = "operator"

#: In cli.py: the only function that may change, the statement-level names that
#: mark its one registration, and the only functions that may be added.
CLI_CHANGED_FUNCTION = "build_parser"
CLI_REGISTRATION_NAMES: frozenset[str] = frozenset({"run_job"})
CLI_NEW_FUNCTIONS: frozenset[str] = frozenset({"cmd_run_job"})


def _digest(node: ast.AST) -> str:
    return hashlib.sha256(ast.dump(node).encode("utf-8")).hexdigest()


def whole_file_hash(source: str) -> str:
    return _digest(ast.parse(source))


def _assigns_name(stmt: ast.stmt, name: str) -> bool:
    if isinstance(stmt, ast.Assign):
        return any(isinstance(t, ast.Name) and t.id == name for t in stmt.targets)
    if isinstance(stmt, ast.AnnAssign):
        return isinstance(stmt.target, ast.Name) and stmt.target.id == name
    return False


def plan_hash(source: str) -> str:
    """Hash of engine/plan.py with the one added StepKind member removed."""
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "StepKind":
            node.body = [
                stmt for stmt in node.body if not _assigns_name(stmt, ADDED_STEP_KIND)
            ]
    return _digest(tree)


#: spec.py nodes outside ComposeJob that may differ from the baseline, each
#: pinned by its parsed hash: AB5-F (ADR-0070 amendment 2026-11-30)
#: `ComposeTopology`, and F2 `BackupDataset` and `_validate_cross_field`.
SPEC_CHANGED_NODES: dict[str, str] = {
    "ClassDef:ComposeTopology": (
        "f9113d311684ffee4c8099dbf23559aca3cdc0670d42d179c3c3194a34bfc6b1"
    ),
    "ClassDef:BackupDataset": (
        "ad075c0225b4def1e193d2f44de92ddd10093c52a79e604888feeadd6f4e66fa"
    ),
    "FunctionDef:_validate_cross_field": (
        "abc0960ec5b5202b1af8b8e18bc5fc450876aff2a32e6914e835442480b4b784"
    ),
}


def _top_key(node: ast.stmt, ordinal: int) -> str:
    if isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
        return f"{type(node).__name__}:{node.name}"
    if isinstance(node, ast.Assign):
        names = ",".join(
            t.id if isinstance(t, ast.Name) else ast.dump(t) for t in node.targets
        )
        return f"Assign:{names}"
    if isinstance(node, ast.AnnAssign):
        target = node.target
        label = target.id if isinstance(target, ast.Name) else ast.dump(target)
        return f"AnnAssign:{label}"
    return f"{type(node).__name__}:{ordinal}"


def _mentions_operator(stmt: ast.stmt) -> bool:
    """Whether a statement ASSIGNS a name starting with the operator prefix."""
    targets: list[ast.expr] = []
    if isinstance(stmt, ast.Assign):
        targets = list(stmt.targets)
    elif isinstance(stmt, ast.AnnAssign):
        targets = [stmt.target]
    return any(
        isinstance(t, ast.Name) and t.id.startswith(_OPERATOR_PREFIX) for t in targets
    )


def _strip_operator_keyword(stmt: ast.stmt) -> ast.stmt:
    """Drop `operator=...` keyword arguments from `cls(...)` calls."""
    stmt = copy.deepcopy(stmt)
    for node in ast.walk(stmt):
        if isinstance(node, ast.Call):
            node.keywords = [k for k in node.keywords if k.arg != "operator"]
    return stmt


def compose_job_hash(node: ast.ClassDef) -> str:
    """ComposeJob with only the additive operator pieces removed."""
    node = copy.deepcopy(node)
    body: list[ast.stmt] = []
    for stmt in node.body:
        if _assigns_name(stmt, "operator"):
            continue
        if isinstance(stmt, ast.FunctionDef) and stmt.name == "parse":
            stmt.body = [
                _strip_operator_keyword(inner)
                for inner in stmt.body
                if not _mentions_operator(inner)
            ]
        body.append(stmt)
    node.body = body
    return _digest(node)


def _node_hashes(tree: ast.Module, *, skip: frozenset[str]) -> dict[str, str]:
    nodes: dict[str, str] = {}
    seen: dict[str, int] = {}
    for node in tree.body:
        # Unnamed statements are keyed by their ordinal AMONG THEIR KIND, so
        # inserting a function earlier in the file does not rename them.
        ordinal = seen.get(type(node).__name__, 0)
        seen[type(node).__name__] = ordinal + 1
        key = _top_key(node, ordinal)
        if key.split(":", 1)[-1] in skip:
            continue
        if key in nodes:
            key = f"{key}#{ordinal}"
        nodes[key] = _digest(node)
    return nodes


def spec_fingerprint(source: str) -> dict[str, object]:
    tree = ast.parse(source)
    compose_job = ""
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "ComposeJob":
            compose_job = compose_job_hash(node)
    return {
        "nodes": _node_hashes(tree, skip=frozenset({"ComposeJob"})),
        "compose_job": compose_job,
    }


def _mentions_registration(stmt: ast.stmt) -> bool:
    return any(
        isinstance(node, ast.Name) and node.id in CLI_REGISTRATION_NAMES
        for node in ast.walk(stmt)
    )


def build_parser_hash(node: ast.FunctionDef) -> str:
    """build_parser with only the one registration block removed."""
    node = copy.deepcopy(node)
    node.body = [s for s in node.body if not _mentions_registration(s)]
    return _digest(node)


def cli_fingerprint(source: str) -> dict[str, object]:
    tree = ast.parse(source)
    parser = ""
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == CLI_CHANGED_FUNCTION:
            parser = build_parser_hash(node)
    return {
        "nodes": _node_hashes(
            tree, skip=frozenset({CLI_CHANGED_FUNCTION}) | CLI_NEW_FUNCTIONS
        ),
        "build_parser": parser,
    }


#: `ast.dump` sha256 of the ONE clause document.py may add to `_normalize`.
DOCUMENT_CLAUSE_SHA = "463eb8f6c6fa77940edfc9e026b9688d71fb151145bbba48d47f8562116561d7"


def document_fingerprint(source: str) -> dict[str, object]:
    """document.py with the single pinned clause removed, plus the removal count."""
    tree = ast.parse(source)
    removed = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or node.name != "_normalize":
            continue
        for comp in ast.walk(node):
            if not isinstance(comp, ast.DictComp):
                continue
            for generator in comp.generators:
                for condition in generator.ifs:
                    if not isinstance(condition, ast.BoolOp):
                        continue
                    kept = [
                        value
                        for value in condition.values
                        if _digest(value) != DOCUMENT_CLAUSE_SHA
                    ]
                    removed += len(condition.values) - len(kept)
                    condition.values = kept
    return {"whole": _digest(tree), "clauses_removed": removed}


def package_files(src: Path) -> list[str]:
    return sorted(str(p.relative_to(src)) for p in src.rglob("*.py"))


def fingerprint_tree(src: Path) -> dict[str, object]:
    """The whole guard payload for the package source directory `src`."""
    whole: dict[str, str] = {}
    for relative in package_files(src):
        if (
            relative in STRUCTURED_FILES
            or relative in NEW_MODULES
            or relative in DEPLOY_INTERRUPT_NODE_FILES
            or relative in RECOVERY_DESTROY_NODE_FILES
        ):
            continue
        text = (src / relative).read_text(encoding="utf-8")
        if relative == "document.py":
            whole[relative] = document_fingerprint(text)["whole"]
        elif relative == DEPLOY_INTERRUPT_EVIDENCE_FILE:
            whole[relative] = evidence_fingerprint(text)["whole"]
        else:
            whole[relative] = whole_file_hash(text)
    read = lambda name: (src / name).read_text(encoding="utf-8")  # noqa: E731
    return {
        "whole_file": whole,
        "plan_py": plan_hash(read("engine/plan.py")),
        "spec_py": spec_fingerprint(read("spec.py")),
        "cli_py": cli_fingerprint(read("cli.py")),
        "document_py": document_fingerprint(read("document.py")),
    }


# ── deploy SIGTERM handler (WIDENING W-T14) ─────────────────────────────────
#
# Michael accepted W-3 (2026-11-29): for three files the whole-file proof
# becomes per-node exact pins, as #1149 did for document.py and cli.py. The
# operator-job baseline JSON is NOT regenerated; the two node files are compared
# with `foundation_deploy_interrupt_baseline.json` instead.

#: Compared node by node against the deploy-interrupt baseline.
DEPLOY_INTERRUPT_NODE_FILES: tuple[str, ...] = (
    "engine/run.py",
    "providers/compose_host.py",
)
#: Hashed after removing exactly the two `INTERRUPTED` members.
DEPLOY_INTERRUPT_EVIDENCE_FILE = "deployment_evidence.py"
DEPLOY_INTERRUPT_ENUMS: tuple[str, ...] = ("RunStanding", "StepStanding")
DEPLOY_INTERRUPT_MEMBER = "INTERRUPTED"
DEPLOY_INTERRUPT_MEMBERS_EXPECTED = 2


def evidence_fingerprint(source: str) -> dict[str, object]:
    """deployment_evidence.py minus the `INTERRUPTED` member of each enum."""
    tree = ast.parse(source)
    removed = 0
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name in DEPLOY_INTERRUPT_ENUMS:
            kept = [
                stmt
                for stmt in node.body
                if not _assigns_name(stmt, DEPLOY_INTERRUPT_MEMBER)
            ]
            removed += len(node.body) - len(kept)
            node.body = kept
    return {"whole": _digest(tree), "members_removed": removed}


def _import_key(node: ast.ImportFrom | ast.Import) -> str:
    if isinstance(node, ast.ImportFrom):
        names = ",".join(sorted(alias.name for alias in node.names))
        return f"ImportFrom:{'.' * node.level}{node.module or ''}:{names}"
    return "Import:" + ",".join(sorted(alias.name for alias in node.names))


def node_map(source: str) -> dict[str, str]:
    """Every node of a module as `key -> ast.dump sha256`.

    Methods are keyed `Class.method`; a class's header (bases, decorators) as
    `Class#header`; any other class-body statement as `Class::<top key>`;
    imports by their CONTENT (an inserted import cannot rename its neighbours);
    anything else by `_top_key`.
    """
    tree = ast.parse(source)
    nodes: dict[str, str] = {}

    def put(key: str, node: ast.AST) -> None:
        candidate = key
        index = 1
        while candidate in nodes:
            index += 1
            candidate = f"{key}#{index}"
        nodes[candidate] = _digest(node)

    seen: dict[str, int] = {}
    for node in tree.body:
        ordinal = seen.get(type(node).__name__, 0)
        seen[type(node).__name__] = ordinal + 1
        if isinstance(node, ast.ImportFrom | ast.Import):
            put(_import_key(node), node)
        elif isinstance(node, ast.ClassDef):
            header = copy.deepcopy(node)
            header.body = [ast.Pass()]
            put(f"{node.name}#header", header)
            inner: dict[str, int] = {}
            for stmt in node.body:
                position = inner.get(type(stmt).__name__, 0)
                inner[type(stmt).__name__] = position + 1
                if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef):
                    put(f"{node.name}.{stmt.name}", stmt)
                else:
                    put(f"{node.name}::{_top_key(stmt, position)}", stmt)
        else:
            put(_top_key(node, ordinal), node)
    return nodes


def deploy_interrupt_fingerprint(src: Path) -> dict[str, object]:
    """The baseline payload: the node map of each node-compared file."""
    return {
        relative: node_map((src / relative).read_text(encoding="utf-8"))
        for relative in DEPLOY_INTERRUPT_NODE_FILES
    }


#: Existing nodes allowed to change, each pinned to its exact post-change
#: `ast.dump` sha256. Any other changed byte in a pinned node fails.
DEPLOY_INTERRUPT_CHANGED: dict[str, dict[str, str]] = {
    "engine/run.py": {
        "Executor._run_consuming": (
            "009cb37f607263ad8aa11e9b2308472c4d62557a8da627932d20a3194a965eb7"
        ),
        "Executor._run_steps": (
            "9f91e06a4be058cfae9609b22dd48e60b72ec4015fb6fcb518dc62ed471e055c"
        ),
    },
    "providers/compose_host.py": {
        "ComposeHostEffects.__init__": (
            "beaf67f76afda22951355665510f0d2fe6d5c048260c87464d21cfc4c115c89c"
        ),
        # AB5-F: the opt-in derived Compose asset (constructor gate + the
        # in-memory render). Re-pinned with ADR-0070's 2026-11-30 amendment.
        "ComposeHostEffects._retained_v3_compose": (
            "f1763415a4190ee2e6d68de922882cc2524c508be5fd58a05cddcba213945875"
        ),
        "ComposeHostEffects.probe_candidate_materials": (
            "ed68b164ebb0f34ee7a7ccea6d4718846a96ad29c73c33cc7f413e46d70f7887"
        ),
        "ComposeHostEffects.run_migration_command": (
            "4e8b33c4d06aaa7b7f3e66e5a13efc622981c135e334839a18404ebf460e6393"
        ),
        "ComposeHostEffects.run_support_job": (
            "59816918c2ab8d68ec7add5368c345698e8070f133c42d7e55af36d7801f558c"
        ),
        "ComposeHostEffects.migration_heads": (
            "55ab72e9f9312de6f85e8a6b1739608e6afd779da9f0fe1646dc1a46a793d523"
        ),
        "ComposeHostEffects.start_candidate": (
            "a84b92f7b3ae1f1434adfde9160d7d6786a37ff9064c0ef2af92db2a30818662"
        ),
        "ComposeHostEffects._prepare_backup": (
            "8ba19e52250f9d958b5540adbff54f133ad6a630c338cd5b65a623bb272e1370"
        ),
        "ComposeHostEffects.preflight_backup": (
            "cefa5bae62b0cc00ede965ee73c86573fcee1262eef45830fd39de60806806fd"
        ),
        "ComposeHostEffects.backup": (
            "235c6d63d9ec1940de7dd599dcf7696ae0dc2978b162fe78caecd3b987fcfeaf"
        ),
        "ComposeHostEffects.verify_backup": (
            "a0cdac1ae5d8ce070c9f1dad0a9901dd99f600ee6a3b9dbab69cc214b4c1da40"
        ),
    },
}

#: New nodes allowed to appear, each pinned the same way.
DEPLOY_INTERRUPT_NEW: dict[str, dict[str, str]] = {
    "engine/run.py": {
        "ImportFrom:..deploy_interrupt:DeployInterruptTrap,DeploymentInterrupted,INTERRUPT_BUDGET_SECONDS,INTERRUPT_STOP_SECONDS": (  # noqa: E501
            "18863859d14604c36e2eed211e653cb4d280b8587a7814a7224080d10bfa4d38"
        ),
        "Executor._mark_interrupted": (
            "beb78f8c8af6a44ce0e993655577d2cf3f2f29acc76c8394becda3b343777966"
        ),
    },
    "providers/compose_host.py": {
        "ImportFrom:..deploy_interrupt:INTERRUPT_MIN_CLEANUP_SECONDS,RUN_LABEL_KEY": (
            "b7e58a679c8ae4e2ac98f8747b4058183372cf94db1b8d7f6878a904a711e3be"
        ),
        "ImportFrom:.compose_backup_client:AGE_SUFFIX,build_client_argv,capture_client_backup,client_preflight,read_recipients,verify_age_backup": (  # noqa: E501
            "99658381ed3bbd2ac801bf8a94e8b371d53c26aeb11357ed3faaa68470fdd13c"
        ),
        "ComposeHostEffects.stop_run_containers": (
            "8e67c717355d7974658747b0a7e4c31e59fc59e791459f645df4a6239e717162"
        ),
    },
}


def deploy_interrupt_violations(
    current: dict[str, str],
    baseline: dict[str, str],
    changed: dict[str, str],
    new: dict[str, str],
) -> list[str]:
    """Why `current` is not `baseline` plus exactly the pinned changes."""
    problems: list[str] = []
    for key, digest in baseline.items():
        if key not in current:
            problems.append(f"removed: {key}")
        elif key in changed:
            if current[key] != changed[key]:
                problems.append(f"pinned node differs from its pin: {key}")
        elif current[key] != digest:
            problems.append(f"changed without a pin: {key}")
    for key in changed:
        if key not in baseline:
            problems.append(f"pinned as changed but absent from the baseline: {key}")
    for key, digest in current.items():
        if key in baseline:
            continue
        if key not in new:
            problems.append(f"unlisted new node: {key}")
        elif digest != new[key]:
            problems.append(f"pinned new node differs from its pin: {key}")
    for key in new:
        if key not in current:
            problems.append(f"pinned new node missing: {key}")
    return problems


# ── rehearsal target destroyed on every exit (S1, WIDENING) ──────────────────
#
# `recovery_execution.py` is no longer whole-file hashed: it is compared node by
# node against the `recovery_destroy` section of
# `foundation_operator_job_baseline.json` (taken from the integration tip before
# the change), reusing `deploy_interrupt_violations`. That section also carries
# every pin (changed, new, anchors, and the two cli.py nodes), so the one file
# the E3 publication digest already hashes binds them all (Michael, option (b),
# 2026-12-01: this reverses the earlier separate-baseline choice). In `cli.py`
# exactly two nodes changed (the `--execute` help text in `build_parser`, and the
# result printing in `_execute_restore_rehearsal`); every other cli.py node must
# still equal the operator-job baseline.
RECOVERY_DESTROY_NODE_FILES: tuple[str, ...] = ("recovery_execution.py",)

#: Where the pin section sits inside the operator-job baseline JSON.
RECOVERY_DESTROY_SECTION = "recovery_destroy"


def expected_node_order(
    baseline: dict[str, str], new_after: dict[str, str]
) -> list[str]:
    """The baseline key order with each new node inserted after its anchor."""
    order = list(baseline)
    for key, anchor in new_after.items():
        order.insert(order.index(anchor) + 1, key)
    return order


def node_order_violations(
    current: dict[str, str], baseline: dict[str, str], new_after: dict[str, str]
) -> list[str]:
    """Every node, base AND new, must sit at its pinned position (`node_map` is
    ordered), so swapping or moving two dataclass fields or methods fails."""
    expected = expected_node_order(baseline, new_after)
    actual = list(current)
    if actual == expected:
        return []
    for index, (want, got) in enumerate(zip(expected, actual, strict=False)):
        if want != got:
            return [f"reordered at {index}: expected {want}, found {got}"]
    return [f"node count differs: expected {len(expected)}, found {len(actual)}"]
