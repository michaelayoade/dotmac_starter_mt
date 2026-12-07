"""T14: the operator-job entry point is additive; deploy bytes are unchanged.

DESIGN S2 invariant I-1. The baseline JSON was taken by
`foundation_operator_job_ast.fingerprint_tree` over a `git archive` of the
pre-change commit (`base_commit` inside it). It hashes the PARSED tree, so
formatting cannot fake or hide a change. The guard is INVERTED: every existing
module is whole-file hashed except `spec.py`, `engine/plan.py` and `cli.py`,
which get structured checks, so a module outside any list cannot slip through.
Sensitivity is proved on in-memory source, never on a plant committed to disk.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

from tests.architecture import foundation_operator_job_ast as ast_guard

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "packages/dotmac-deployment-foundation/src/dotmac_deployment_foundation"
BASELINE = json.loads(
    (Path(__file__).parent / "foundation_operator_job_baseline.json").read_text(
        encoding="utf-8"
    )
)
#: Taken from the integration tip BEFORE the deploy SIGTERM handler
#: (`base_commit` inside it) with `deploy_interrupt_fingerprint`. Every pin of
#: this guard, the SIGTERM slice's included, lives in the E3-hashed operator-job
#: baseline above (E3-bind, Michael's ruling, Gate 2 v309); there is no
#: separate baseline file.
INTERRUPT_BASELINE = BASELINE[ast_guard.DEPLOY_INTERRUPT_SECTION]

#: The rehearsal-destroy pins live in the `recovery_destroy` section of the
#: operator-job baseline (taken from the integration tip BEFORE that change,
#: `base_commit` inside it). That file is the one the E3 publication digest
#: hashes, so the pins are bound by E3. This reverses the earlier
#: separate-baseline choice (Michael, option (b), 2026-12-01).
RECOVERY_DESTROY = BASELINE[ast_guard.RECOVERY_DESTROY_SECTION]

#: The only top-level names the change may ADD to spec.py (from the baseline).
ALLOWED_NEW_SPEC_KEYS = set(ast_guard.ALLOWED_NEW_SPEC_KEYS)


def test_t14_every_existing_module_is_byte_identical_except_the_three() -> None:
    current = ast_guard.fingerprint_tree(SRC)
    assert len(BASELINE["whole_file"]) > 50, "baseline is thin; this proves nothing"
    assert set(BASELINE["whole_file"]) >= {
        "engine/run.py",
        "providers/compose_host.py",
        "recovery.py",
        "render/compose.py",
        "execution_plan.py",
        "authorization_v3.py",
    }
    # engine/run.py and providers/compose_host.py are compared node by node
    # (the deploy-interrupt section below); deployment_evidence.py is hashed
    # after removing exactly the two INTERRUPTED members and must still equal
    # the UNCHANGED baseline entry.
    expected = {
        key: value
        for key, value in BASELINE["whole_file"].items()
        if key not in ast_guard.DEPLOY_INTERRUPT_NODE_FILES
        and key not in ast_guard.RECOVERY_DESTROY_NODE_FILES
    }
    assert current["whole_file"] == expected, (
        "an existing module changed, or a module outside the allow-list was "
        "added. Only spec.py, engine/plan.py and cli.py (operator job) and "
        "engine/run.py, providers/compose_host.py and the two INTERRUPTED enum "
        "members (deploy interrupt) may change, and only the allowed new "
        "modules may be added."
    )


def test_t14_the_new_modules_are_exactly_the_allowed_ones() -> None:
    present = set(ast_guard.package_files(SRC))
    assert ast_guard.NEW_MODULES <= present
    assert present - set(BASELINE["whole_file"]) - set(
        ast_guard.STRUCTURED_FILES
    ) == set(ast_guard.NEW_MODULES)
    assert "deploy_interrupt.py" in ast_guard.NEW_MODULES


def test_t14_plan_py_differs_only_by_the_one_step_kind_member() -> None:
    current = ast_guard.fingerprint_tree(SRC)
    assert current["plan_py"] == BASELINE["plan_py"]
    source = (SRC / "engine/plan.py").read_text(encoding="utf-8")
    assert 'OPERATOR_JOB = "operator_job"' in source


def test_t14_spec_py_existing_definitions_are_unchanged() -> None:
    current = ast_guard.fingerprint_tree(SRC)["spec_py"]
    baseline = BASELINE["spec_py"]
    changed = [
        key
        for key, digest in baseline["nodes"].items()
        if current["nodes"].get(key) != digest
    ]
    # The non-ComposeJob nodes allowed to differ are exactly the pinned ones
    # (AB5-F `ComposeTopology`; F2 `BackupDataset` and `_validate_cross_field`),
    # each only to its pin.
    assert changed == sorted(ast_guard.SPEC_CHANGED_NODES)
    assert all(
        current["nodes"][key] == pin
        for key, pin in ast_guard.SPEC_CHANGED_NODES.items()
    )
    assert set(current["nodes"]) - set(baseline["nodes"]) == ALLOWED_NEW_SPEC_KEYS
    assert current["compose_job"] == baseline["compose_job"], (
        "ComposeJob changed beyond the one optional `operator` field and its "
        "parse statements"
    )


def test_t14_cli_py_only_build_parser_registration_and_one_handler() -> None:
    current = ast_guard.fingerprint_tree(SRC)["cli_py"]
    baseline = BASELINE["cli_py"]
    # S1 (rehearsal target destroyed on every exit): exactly the pinned cli.py
    # nodes may differ from the operator-job baseline, each at its pinned digest.
    expected_nodes = {**baseline["nodes"], **RECOVERY_DESTROY["cli_nodes"]}
    assert current["nodes"] == expected_nodes, (
        "a cli.py definition other than build_parser and the one pinned "
        "restore-rehearsal handler changed or was added (deploy, rollback and "
        "recovery handlers must be untouched)"
    )
    assert current["build_parser"] == RECOVERY_DESTROY["cli_build_parser"]
    source = (SRC / "cli.py").read_text(encoding="utf-8")
    for name in ast_guard.CLI_NEW_FUNCTIONS:
        assert f"def {name}(" in source


# ── sensitivity, on in-memory source ────────────────────────────────────────


def test_the_guard_bites_a_changed_executor_statement() -> None:
    before = "def run():\n    a()\n    b()\n"
    after = "def run():\n    a()\n    b()\n    c()\n"
    assert ast_guard.whole_file_hash(before) != ast_guard.whole_file_hash(after)
    assert ast_guard.whole_file_hash(before) == ast_guard.whole_file_hash(
        "def run():\n    # comment\n    a()\n\n    b()\n"
    )


def test_the_guard_bites_a_second_step_kind_member() -> None:
    base = "class StepKind:\n    A = 1\n"
    with_one = base + '    OPERATOR_JOB = "operator_job"\n'
    with_two = with_one + '    OTHER = "x"\n'
    assert ast_guard.plan_hash(base) == ast_guard.plan_hash(with_one)
    assert ast_guard.plan_hash(base) != ast_guard.plan_hash(with_two)


_COMPOSE = (
    "class ComposeJob:\n"
    "    code: str\n"
    "{field}"
    "    @classmethod\n"
    "    def parse(cls, table):\n"
    "        code = 1\n"
    "{extra}"
    "        return cls(code=code{kw})\n"
)


def _compose(*, operator: bool, tamper: bool = False) -> str:
    field = "    operator: OperatorJob | None = None\n\n" if operator else "\n"
    extra = "        operator = _parse_operator_job(code)\n" if operator else ""
    if tamper:
        extra += "        code = 2\n"
    kw = ", operator=operator" if operator else ""
    return _COMPOSE.format(field=field, extra=extra, kw=kw)


def test_the_guard_accepts_only_the_operator_additions_to_compose_job() -> None:
    base = ast_guard.spec_fingerprint(_compose(operator=False))["compose_job"]
    assert ast_guard.spec_fingerprint(_compose(operator=True))["compose_job"] == base
    tampered = ast_guard.spec_fingerprint(_compose(operator=True, tamper=True))
    assert tampered["compose_job"] != base


def test_document_py_differs_only_by_the_one_pinned_clause() -> None:
    current = ast_guard.fingerprint_tree(SRC)["document_py"]
    assert current["clauses_removed"] == 1
    assert current["whole"] == BASELINE["whole_file"]["document.py"]


def test_the_document_guard_bites_a_second_or_changed_clause() -> None:
    real = (
        "def _normalize(value):\n"
        "    return {f.name: 1 for f in fields(value) if f.compare and not (\n"
        '        f.metadata.get("canonical_omit_when_none", False)\n'
        "        and getattr(value, f.name) is None\n"
        "    )}\n"
    )
    # The pinned sha is over the exact node in document.py, so a differently
    # spelled clause is NOT removed and the whole-file hash moves.
    spelled = ast_guard.document_fingerprint(real)
    plain = ast_guard.document_fingerprint(
        "def _normalize(value):\n"
        "    return {f.name: 1 for f in fields(value) if f.compare}\n"
    )
    assert spelled["clauses_removed"] == 0
    assert spelled["whole"] != plain["whole"]


def test_the_real_document_clause_removed_twice_would_still_be_visible() -> None:
    source = (SRC / "document.py").read_text(encoding="utf-8")
    assert ast_guard.document_fingerprint(source)["clauses_removed"] == 1
    clause = (
        "            and not (\n"
        '                field.metadata.get("canonical_omit_when_none", False)\n'
        "                and getattr(value, field.name) is None\n"
        "            )\n"
    )
    assert clause in source
    doubled = source.replace(clause, clause + clause, 1)
    assert ast_guard.document_fingerprint(doubled)["clauses_removed"] == 2
    extra = source.replace(
        clause,
        clause + "            and not (field.name == 'x')\n",
        1,
    )
    changed = ast_guard.document_fingerprint(extra)
    assert changed["clauses_removed"] == 1
    assert changed["whole"] != BASELINE["whole_file"]["document.py"]


def test_the_guard_bites_a_changed_existing_spec_definition() -> None:
    one = ast_guard.spec_fingerprint("def f():\n    return 1\n")
    two = ast_guard.spec_fingerprint("def f():\n    return 2\n")
    assert one["nodes"] != two["nodes"]


_CLI = (
    "def cmd_deploy(args):\n    return 1\n"
    "{extra_fn}"
    "def build_parser():\n"
    "    deploy = add('deploy')\n"
    "{registration}"
    "    return deploy\n"
)


def _cli(*, registration: bool = False, extra_fn: str = "", edit: bool = False) -> str:
    reg = (
        "    run_job = add('run-job')\n    run_job.add_argument('--execute')\n"
        if registration
        else ""
    )
    source = _CLI.format(extra_fn=extra_fn, registration=reg)
    return source.replace("return 1", "return 2") if edit else source


def test_the_guard_accepts_only_the_one_cli_addition() -> None:
    base = ast_guard.cli_fingerprint(_cli())
    added = ast_guard.cli_fingerprint(
        _cli(registration=True, extra_fn="def cmd_run_job(args):\n    return 0\n")
    )
    assert added == base


def test_the_guard_bites_a_changed_deploy_handler_in_cli() -> None:
    base = ast_guard.cli_fingerprint(_cli())
    assert ast_guard.cli_fingerprint(_cli(edit=True))["nodes"] != base["nodes"]


def test_the_guard_bites_an_unlisted_new_cli_function() -> None:
    base = ast_guard.cli_fingerprint(_cli())
    sneaky = ast_guard.cli_fingerprint(
        _cli(extra_fn="def cmd_deploy_fast(args):\n    return 0\n")
    )
    assert sneaky["nodes"] != base["nodes"]


def test_the_guard_bites_an_unregistered_build_parser_edit() -> None:
    base = ast_guard.cli_fingerprint(_cli())
    edited = _cli().replace("return deploy", "deploy.x = 1\n    return deploy")
    assert ast_guard.cli_fingerprint(edited)["build_parser"] != base["build_parser"]


def _omit_pins(names: object) -> set[tuple[str, str]]:
    return {tuple(name.split(".", 1)) for name in names}  # type: ignore[misc,union-attr]


def _omit_flagged_fields() -> set[tuple[str, str]]:
    """Every `Class.field` declaring the omit-when-None flag, across the package."""
    flagged: set[tuple[str, str]] = set()
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for cls in ast.walk(tree):
            if not isinstance(cls, ast.ClassDef):
                continue
            for stmt in cls.body:
                if not isinstance(stmt, ast.AnnAssign) or stmt.value is None:
                    continue
                if any(
                    isinstance(node, ast.Constant)
                    and node.value == "canonical_omit_when_none"
                    for node in ast.walk(stmt.value)
                ):
                    target = stmt.target
                    assert isinstance(target, ast.Name)
                    flagged.add((cls.name, target.id))
    return flagged


def test_only_compose_job_operator_may_omit_itself_when_none() -> None:
    # AB5-F adds ComposeTopology.compose_asset (ADR-0070 amendment 2026-11-30);
    # F2 adds BackupDataset.capture. The allowed set is pinned in the baseline.
    assert _omit_flagged_fields() == _omit_pins(ast_guard.OMIT_WHEN_NONE_FIELDS)


def test_compose_job_operator_stays_semantic_and_is_the_only_flagged_field() -> None:
    import dataclasses

    from dotmac_deployment_foundation.spec import ComposeJob

    fields = {f.name: f for f in dataclasses.fields(ComposeJob)}
    assert fields["operator"].compare is True
    assert fields["operator"].metadata == {"canonical_omit_when_none": True}
    others = [
        f.name for f in fields.values() if f.metadata.get("canonical_omit_when_none")
    ]
    assert others == ["operator"]


# ── deploy SIGTERM handler: per-node pins (W-3) ──────────────────────────────


def test_deploy_interrupt_baseline_is_taken_from_a_base_commit() -> None:
    assert len(INTERRUPT_BASELINE["base_commit"]) == 40
    assert set(INTERRUPT_BASELINE["nodes"]) == set(
        ast_guard.DEPLOY_INTERRUPT_NODE_FILES
    )
    assert all(len(nodes) > 100 for nodes in INTERRUPT_BASELINE["nodes"].values())


def test_deployment_evidence_differs_only_by_the_two_interrupted_members() -> None:
    source = (SRC / "deployment_evidence.py").read_text(encoding="utf-8")
    current = ast_guard.evidence_fingerprint(source)
    assert current["members_removed"] == ast_guard.DEPLOY_INTERRUPT_MEMBERS_EXPECTED
    # The whole-file baseline entry is the OLD one, never regenerated.
    assert current["whole"] == BASELINE["whole_file"]["deployment_evidence.py"]
    assert 'INTERRUPTED = "interrupted"' in source


def _pinned(relative: str, section: dict[str, Any] = INTERRUPT_BASELINE) -> list[str]:
    current = ast_guard.node_map((SRC / relative).read_text(encoding="utf-8"))
    return ast_guard.deploy_interrupt_violations(
        current,
        section["nodes"][relative],
        section["changed"][relative],
        section["new"][relative],
    )


def test_run_py_differs_only_by_the_pinned_nodes() -> None:
    assert _pinned("engine/run.py") == []


def test_compose_host_differs_only_by_the_pinned_nodes() -> None:
    assert _pinned("providers/compose_host.py") == []


def test_the_pins_name_exactly_the_designed_nodes() -> None:
    assert set(ast_guard.DEPLOY_INTERRUPT_CHANGED["engine/run.py"]) == {
        "Executor._run_consuming",
        "Executor._run_steps",
    }
    assert {
        key
        for key in ast_guard.DEPLOY_INTERRUPT_NEW["engine/run.py"]
        if key.startswith("Executor.")
    } == {"Executor._mark_interrupted"}
    assert set(ast_guard.DEPLOY_INTERRUPT_CHANGED["providers/compose_host.py"]) == {
        "ComposeHostEffects.__init__",
        "ComposeHostEffects._retained_v3_compose",
        "ComposeHostEffects.probe_candidate_materials",
        "ComposeHostEffects.run_migration_command",
        "ComposeHostEffects.run_support_job",
        "ComposeHostEffects.migration_heads",
        "ComposeHostEffects.start_candidate",
        # Client-mode backup capture (F2): a branch on `dataset.capture`.
        "ComposeHostEffects._prepare_backup",
        "ComposeHostEffects.preflight_backup",
        "ComposeHostEffects.backup",
        "ComposeHostEffects.verify_backup",
    }
    assert {
        key
        for key in ast_guard.DEPLOY_INTERRUPT_NEW["providers/compose_host.py"]
        if key.startswith("ComposeHostEffects.")
    } == {"ComposeHostEffects.stop_run_containers"}


def _planted(relative: str, old: str, new: str) -> list[str]:
    source = (SRC / relative).read_text(encoding="utf-8")
    assert source.count(old) >= 1, "the plant anchor is gone; this proves nothing"
    current = ast_guard.node_map(source.replace(old, new, 1))
    return ast_guard.deploy_interrupt_violations(
        current,
        INTERRUPT_BASELINE["nodes"][relative],
        ast_guard.DEPLOY_INTERRUPT_CHANGED[relative],
        ast_guard.DEPLOY_INTERRUPT_NEW[relative],
    )


def test_the_guard_bites_an_extra_statement_in_a_pinned_node() -> None:
    problems = _planted(
        "engine/run.py",
        "self._interrupt_outcome = outcome\n",
        "self._interrupt_outcome = outcome\n        self._extra = 1\n",
    )
    assert any("Executor._run_consuming" in problem for problem in problems)


def test_the_guard_bites_an_unlisted_changed_method() -> None:
    problems = _planted(
        "engine/run.py",
        "    def _annotate(self, event: str, plan: DeploymentPlan, *, detail: str = "
        '"") -> None:',
        "    def _annotate(self, event: str, plan: DeploymentPlan, *, detail: str = "
        '"") -> None:\n        self._extra = 1',
    )
    assert problems == ["changed without a pin: Executor._annotate"]


def test_the_guard_bites_an_unlisted_new_method_and_a_changed_pinned_new_one() -> None:
    problems = _planted(
        "providers/compose_host.py",
        "    def candidate_ready(self, role: str) -> bool:",
        "    def sneaky(self) -> None:\n        pass\n\n"
        "    def candidate_ready(self, role: str) -> bool:",
    )
    assert problems == ["unlisted new node: ComposeHostEffects.sneaky"]
    problems = _planted(
        "providers/compose_host.py",
        "        removed = 0\n        for container in listed.stdout.split():",
        "        removed = 1\n        for container in listed.stdout.split():",
    )
    assert problems == [
        "pinned new node differs from its pin: ComposeHostEffects.stop_run_containers"
    ]


def test_the_guard_bites_a_third_enum_member() -> None:
    source = (SRC / "deployment_evidence.py").read_text(encoding="utf-8")
    third = source.replace(
        '    FAILED = "failed"\n    # A trapped',
        '    FAILED = "failed"\n    OTHER = "other"\n    # A trapped',
        1,
    )
    assert third != source
    assert (
        ast_guard.evidence_fingerprint(third)["whole"]
        != BASELINE["whole_file"]["deployment_evidence.py"]
    )
    doubled = source.replace(
        '    INTERRUPTED = "interrupted"\n',
        '    INTERRUPTED = "interrupted"\n    INTERRUPTED = "interrupted"\n',
        1,
    )
    assert ast_guard.evidence_fingerprint(doubled)["members_removed"] == 3


# ── rehearsal target destroyed on every exit (S1): per-node pins ─────────────


def _destroy_violations(
    source: str, section: dict[str, Any] = RECOVERY_DESTROY
) -> list[str]:
    relative = "recovery_execution.py"
    current = ast_guard.node_map(source)
    baseline = section["nodes"][relative]
    return [
        *ast_guard.deploy_interrupt_violations(
            current,
            baseline,
            section["changed"],
            section["new"],
        ),
        *ast_guard.node_order_violations(current, baseline, section["new_after"]),
    ]


def test_recovery_destroy_baseline_is_taken_from_a_base_commit() -> None:
    assert len(RECOVERY_DESTROY["base_commit"]) == 40
    assert set(RECOVERY_DESTROY["nodes"]) == set(ast_guard.RECOVERY_DESTROY_NODE_FILES)
    assert len(RECOVERY_DESTROY["nodes"]["recovery_execution.py"]) > 30


def test_recovery_execution_differs_only_by_the_pinned_nodes() -> None:
    source = (SRC / "recovery_execution.py").read_text(encoding="utf-8")
    assert _destroy_violations(source) == []


def test_the_recovery_destroy_pins_name_exactly_the_designed_nodes() -> None:
    section = RECOVERY_DESTROY
    assert set(section["changed"]) == {
        "RecoveryOutcome.as_evidence",
        "RecoveryExecutor.run",
    }
    assert set(section["new"]) == {
        "RecoveryOutcome::AnnAssign:destroy_failed",
        "RecoveryOutcome::AnnAssign:destroy_error",
        "RecoveryExecutor._destroy_created_target",
    }
    assert set(RECOVERY_DESTROY["cli_nodes"]) == {
        "FunctionDef:_execute_restore_rehearsal"
    }


def test_the_guard_bites_an_unlisted_changed_recovery_method() -> None:
    source = (SRC / "recovery_execution.py").read_text(encoding="utf-8")
    anchor = "    def _verify_host_source(self) -> None:"
    assert anchor in source
    planted = source.replace(anchor, anchor + "\n        self._extra = 1", 1)
    problems = _destroy_violations(planted)
    assert problems == ["changed without a pin: RecoveryExecutor._verify_host_source"]


def test_the_guard_bites_an_edit_inside_a_pinned_recovery_node() -> None:
    source = (SRC / "recovery_execution.py").read_text(encoding="utf-8")
    anchor = "        outcome.destroyed = True\n"
    assert anchor in source
    problems = _destroy_violations(source.replace(anchor, "", 1))
    assert any("RecoveryExecutor._destroy_created_target" in p for p in problems)


def test_the_guard_bites_a_swap_of_two_recovery_outcome_fields() -> None:
    source = (SRC / "recovery_execution.py").read_text(encoding="utf-8")
    a = "    target: RestoreTarget | None = None\n"
    b = "    steps_completed: tuple[str, ...] = ()\n"
    assert a + b in source, "the plant anchor is gone; this proves nothing"
    planted = source.replace(a + b, b + a, 1)
    problems = _destroy_violations(planted)
    assert problems and all(p.startswith("reordered") for p in problems), problems


def test_the_guard_bites_a_new_field_moved_into_the_middle() -> None:
    source = (SRC / "recovery_execution.py").read_text(encoding="utf-8")
    fields = '    destroy_failed: bool = False\n    destroy_error: str = ""\n'
    anchor = "    proved: bool = False\n"
    assert fields in source and anchor in source, "plant anchor gone"
    planted = source.replace(fields, "", 1).replace(anchor, fields + anchor, 1)
    problems = _destroy_violations(planted)
    assert problems and all(p.startswith("reordered at") for p in problems), problems


def test_the_pinned_order_names_every_new_node() -> None:
    assert set(RECOVERY_DESTROY["new_after"]) == set(RECOVERY_DESTROY["new"])


# ── the pins are bound by E3: the operator-job baseline bytes ────────────────
#
# E3 (`foundation_publication_gate.recheck_e3`) signs the sha256 of THIS file,
# `foundation_operator_job_baseline.json`. The recovery-destroy baseline and
# every pin live inside it, so any change to them changes the E3 digest.

_E3_BASELINE_PATH = Path(__file__).parent / "foundation_operator_job_baseline.json"


def test_the_separate_recovery_destroy_baseline_file_no_longer_exists() -> None:
    assert not (
        Path(__file__).parent / "foundation_recovery_destroy_baseline.json"
    ).exists(), "the pins are bound by E3 only inside the operator-job baseline"


def test_the_e3_baseline_file_carries_every_recovery_pin() -> None:
    raw = json.loads(_E3_BASELINE_PATH.read_text(encoding="utf-8"))
    section = raw[ast_guard.RECOVERY_DESTROY_SECTION]
    assert set(section) == {
        "base_commit",
        "changed",
        "cli_build_parser",
        "cli_nodes",
        "new",
        "new_after",
        "nodes",
    }
    assert section == RECOVERY_DESTROY, "the guard must read the E3-hashed file"


def test_changing_one_byte_of_the_recovery_section_changes_the_e3_digest() -> None:
    import hashlib

    raw = _E3_BASELINE_PATH.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    pin = RECOVERY_DESTROY["changed"]["RecoveryExecutor.run"].encode()
    assert raw.count(pin) == 1
    flipped = pin[:-1] + (b"0" if pin[-1:] != b"0" else b"1")
    mutated = raw.replace(pin, flipped, 1)
    assert len(mutated) == len(raw)
    assert hashlib.sha256(mutated).hexdigest() != digest
    # ... and the mutated file fails the guard, so the change is not silent.
    section = json.loads(mutated)[ast_guard.RECOVERY_DESTROY_SECTION]
    source = (SRC / "recovery_execution.py").read_text(encoding="utf-8")
    assert _destroy_violations(source, section) == [
        "pinned node differs from its pin: RecoveryExecutor.run"
    ]
    # a baseline-node byte is bound the same way
    node_digest = RECOVERY_DESTROY["nodes"]["recovery_execution.py"][
        "RecoveryExecutor.__init__"
    ].encode()
    assert raw.count(node_digest) == 1
    flipped_node = node_digest[:-1] + (b"0" if node_digest[-1:] != b"0" else b"1")
    assert (
        hashlib.sha256(raw.replace(node_digest, flipped_node, 1)).hexdigest() != digest
    )


# ── E3-bind: every remaining pin is inside the E3-hashed baseline ────────────
#
# The pins of the SIGTERM slice (#1191), AB5-F (#1205) and F2 (#1204), the new
# module allow-list, the omit-set and the structural allowances live in named
# sections of `foundation_operator_job_baseline.json`. Each test below flips ONE
# character of one pin in the raw bytes, proves the E3 digest moves, and proves
# the guard then fails, so a weakened re-pin is never silent.

_E3_SECTIONS = (
    "deploy_interrupt",
    "spec_pins",
    "new_modules",
    "document_clause_sha",
    "omit_when_none",
    "structural_allowances",
    "recovery_destroy",
)


def _flip_char(token: str) -> str:
    return token[:-1] + ("0" if token[-1] != "0" else "1")


def _mutate_raw(token: str) -> tuple[bytes, dict[str, Any]]:
    """The E3 file with ONE occurrence of a quoted token changed by one character.

    Returns the mutated bytes and the parsed result. The E3 digest must differ.
    """
    import hashlib

    raw = _E3_BASELINE_PATH.read_bytes()
    quoted = f'"{token}"'.encode()
    assert raw.count(quoted) == 1, f"{token!r} must occur exactly once in the file"
    mutated = raw.replace(quoted, f'"{_flip_char(token)}"'.encode(), 1)
    assert len(mutated) == len(raw)
    assert hashlib.sha256(mutated).hexdigest() != hashlib.sha256(raw).hexdigest()
    return mutated, json.loads(mutated)


def test_the_separate_deploy_interrupt_baseline_file_no_longer_exists() -> None:
    assert not (
        Path(__file__).parent / "foundation_deploy_interrupt_baseline.json"
    ).exists(), "the pins are bound by E3 only inside the operator-job baseline"


def test_no_foundation_guard_baseline_file_other_than_the_e3_one_exists() -> None:
    found = sorted(p.name for p in Path(__file__).parent.glob("foundation_*.json"))
    assert found == ["foundation_operator_job_baseline.json"], found


def test_the_guard_module_carries_no_pin_literals() -> None:
    import re

    source = Path(ast_guard.__file__).read_text(encoding="utf-8")
    assert re.findall(r"[0-9a-f]{64}", source) == [], (
        "a sha256 pin is a literal in the guard module; pins belong in the "
        "E3-hashed baseline"
    )


def test_the_e3_baseline_carries_every_named_pin_section() -> None:
    raw = json.loads(_E3_BASELINE_PATH.read_text(encoding="utf-8"))
    assert set(_E3_SECTIONS) <= set(raw)
    assert set(raw["deploy_interrupt"]) == {"base_commit", "nodes", "changed", "new"}
    assert len(raw["deploy_interrupt"]["base_commit"]) == 40
    assert set(raw["spec_pins"]) == {"changed_nodes", "allowed_new_keys"}
    assert set(raw["structural_allowances"]) == {
        "structured_files",
        "added_step_kind",
        "cli_changed_function",
        "cli_registration_names",
        "cli_new_functions",
        "interrupt_evidence_file",
        "interrupt_enums",
        "interrupt_member",
        "interrupt_members_expected",
    }
    # the guard reads exactly these bytes
    assert raw == ast_guard.BASELINE
    assert INTERRUPT_BASELINE == raw["deploy_interrupt"]


def test_one_digit_flip_in_a_deploy_interrupt_changed_pin_fails_the_guard() -> None:
    pin = INTERRUPT_BASELINE["changed"]["engine/run.py"]["Executor._run_steps"]
    _, mutated = _mutate_raw(pin)
    assert _pinned("engine/run.py", mutated["deploy_interrupt"]) == [
        "pinned node differs from its pin: Executor._run_steps"
    ]


def test_one_digit_flip_in_a_deploy_interrupt_new_pin_fails_the_guard() -> None:
    pin = INTERRUPT_BASELINE["new"]["providers/compose_host.py"][
        "ComposeHostEffects.stop_run_containers"
    ]
    _, mutated = _mutate_raw(pin)
    assert _pinned("providers/compose_host.py", mutated["deploy_interrupt"]) == [
        "pinned new node differs from its pin: ComposeHostEffects.stop_run_containers"
    ]


def test_one_digit_flip_in_a_deploy_interrupt_baseline_node_fails_the_guard() -> None:
    nodes = INTERRUPT_BASELINE["nodes"]["engine/run.py"]
    key = next(
        k for k in nodes if k not in INTERRUPT_BASELINE["changed"]["engine/run.py"]
    )
    _, mutated = _mutate_raw(nodes[key])
    assert _pinned("engine/run.py", mutated["deploy_interrupt"]) == [
        f"changed without a pin: {key}"
    ]


def test_one_digit_flip_in_the_ab5f_and_f2_compose_host_pins_fails_the_guard() -> None:
    changed = INTERRUPT_BASELINE["changed"]["providers/compose_host.py"]
    for name in (
        "ComposeHostEffects.__init__",
        "ComposeHostEffects._retained_v3_compose",
        "ComposeHostEffects._prepare_backup",
        "ComposeHostEffects.preflight_backup",
        "ComposeHostEffects.backup",
        "ComposeHostEffects.verify_backup",
    ):
        _, mutated = _mutate_raw(changed[name])
        assert _pinned("providers/compose_host.py", mutated["deploy_interrupt"]) == [
            f"pinned node differs from its pin: {name}"
        ], name


def _spec_violations(section: dict[str, Any]) -> list[str]:
    current = ast_guard.fingerprint_tree(SRC)["spec_py"]["nodes"]  # type: ignore[index]
    baseline = BASELINE["spec_py"]["nodes"]
    problems = [
        f"changed without a pin: {key}"
        for key, digest in baseline.items()
        if current.get(key) != digest and key not in section["changed_nodes"]
    ]
    problems += [
        f"pinned node differs from its pin: {key}"
        for key, pin in section["changed_nodes"].items()
        if current.get(key) != pin
    ]
    problems += [
        f"unlisted new node: {key}"
        for key in sorted(
            set(current) - set(baseline) - set(section["allowed_new_keys"])
        )
    ]
    return problems


def test_the_spec_pins_pass_as_committed() -> None:
    assert _spec_violations(BASELINE["spec_pins"]) == []


def test_one_digit_flip_in_a_spec_pin_fails_the_guard() -> None:
    for key, pin in BASELINE["spec_pins"]["changed_nodes"].items():
        _, mutated = _mutate_raw(pin)
        assert _spec_violations(mutated["spec_pins"]) == [
            f"pinned node differs from its pin: {key}"
        ], key


def test_one_character_change_in_the_spec_new_key_allow_list_fails_the_guard() -> None:
    _, mutated = _mutate_raw("ClassDef:BackupCapture")
    assert _spec_violations(mutated["spec_pins"]) == [
        "unlisted new node: ClassDef:BackupCapture"
    ]


def _module_violations(new_modules: list[str]) -> list[str]:
    present = set(ast_guard.package_files(SRC))
    expected_new = (
        present - set(BASELINE["whole_file"]) - set(ast_guard.STRUCTURED_FILES)
    )
    return [
        *(f"unlisted new module: {m}" for m in sorted(expected_new - set(new_modules))),
        *(f"pinned module missing: {m}" for m in sorted(set(new_modules) - present)),
    ]


def test_one_character_change_in_the_new_module_allow_list_fails_the_guard() -> None:
    assert _module_violations(BASELINE["new_modules"]) == []
    _, mutated = _mutate_raw("providers/compose_backup_client.py")
    problems = _module_violations(mutated["new_modules"])
    assert "unlisted new module: providers/compose_backup_client.py" in problems


def test_one_digit_flip_in_the_document_clause_pin_fails_the_guard() -> None:
    _, mutated = _mutate_raw(BASELINE["document_clause_sha"])
    source = (SRC / "document.py").read_text(encoding="utf-8")
    result = ast_guard.document_fingerprint(
        source, clause_sha=mutated["document_clause_sha"]
    )
    assert result["clauses_removed"] == 0
    assert result["whole"] != BASELINE["whole_file"]["document.py"]


def test_one_character_change_in_the_omit_set_fails_the_guard() -> None:
    _, mutated = _mutate_raw("BackupDataset.capture")
    assert _omit_flagged_fields() != _omit_pins(mutated["omit_when_none"])


def test_one_character_change_in_a_structural_allowance_fails_the_guard(
    monkeypatch: Any,
) -> None:
    source = (SRC / "engine/plan.py").read_text(encoding="utf-8")
    _, mutated = _mutate_raw("OPERATOR_JOB")
    allow = mutated["structural_allowances"]
    assert (
        ast_guard.plan_hash(source, added=allow["added_step_kind"])
        != BASELINE["plan_py"]
    )
    _, mutated = _mutate_raw("cmd_run_job")
    monkeypatch.setattr(
        ast_guard,
        "CLI_NEW_FUNCTIONS",
        frozenset(mutated["structural_allowances"]["cli_new_functions"]),
    )
    cli = ast_guard.fingerprint_tree(SRC)["cli_py"]
    expected = {**BASELINE["cli_py"]["nodes"], **RECOVERY_DESTROY["cli_nodes"]}
    assert cli["nodes"] != expected
