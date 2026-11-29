"""The deploy SIGTERM handler (`deploy_interrupt`, `Executor._run_consuming`).

Michael's go 2026-11-29. The deploy agent ends an over-budget run with
`killpg(SIGTERM)`, then SIGKILL after a 60 s grace. Foundation now traps
SIGTERM/SIGINT/SIGHUP, raises ONCE (a `BaseException`), writes the evidence
record with standing `interrupted`, then stops this run's one-off containers.

U1-U13 drive a real `Executor` with fake effects and real signals delivered to
this process. R1/R2 run the real thing in a subprocess through the real agent
`SubprocessRunner`. C1 pins the agent's grace against Foundation's budget.
The Docker test skips cleanly without a daemon (see its module).
"""

from __future__ import annotations

import ast
import hashlib
import inspect
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest
from dotmac_deployment_foundation import deploy_interrupt
from dotmac_deployment_foundation.deploy_interrupt import (
    INTERRUPT_BUDGET_SECONDS,
    INTERRUPT_MIN_CLEANUP_SECONDS,
    DeployInterruptTrap,
    DeploymentInterrupted,
    InterruptCleanupEffects,
)
from dotmac_deployment_foundation.deployment_evidence import (
    DeploymentEvidenceV1,
    RunStanding,
    StepEvidenceV1,
    StepStanding,
)
from dotmac_deployment_foundation.engine.plan import build_plan
from dotmac_deployment_foundation.engine.run import CommandResult, Executor
from dotmac_deployment_foundation.providers import compose_host

from tests.unit.deployment_lock_harness import held_lock
from tests.unit.host_source_stance import valid_host_source_kwargs
from tests.unit.test_deployment_foundation_compose_host import (
    ScriptedRunner,
    make_effects,
)
from tests.unit.test_deployment_foundation_failure_injection import (
    AcceptingVerifier,
    FakeClock,
    FakeEffects,
    _bound,
    evidence_policy,
    load,
)

REPO = Path(__file__).resolve().parents[2]
PACKAGE = (
    REPO / "packages/dotmac-deployment-foundation/src/dotmac_deployment_foundation"
)
TRAPPED = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)


# ── the rig ─────────────────────────────────────────────────────────────────


class InterruptibleEffects(FakeEffects):
    """FakeEffects plus the cleanup capability and an ordered call log."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self.order: list[str] = []
        self.stops: list[tuple[int, float]] = []
        self.stop_raises: Exception | None = None
        self.on_migrate: Callable[[], None] | None = None
        self.on_annotation: Callable[[str], None] | None = None
        self.on_write: Callable[[], None] | None = None

    def run_migration_command(  # type: ignore[no-untyped-def,override]
        self, command, *, timeout_seconds, materials=(), image
    ):
        if self.on_migrate is not None and list(command)[:2] == [
            "alembic",
            "upgrade",
        ]:
            self.on_migrate()
        return super().run_migration_command(
            command, timeout_seconds=timeout_seconds, materials=materials, image=image
        )

    def write_evidence(self, evidence: Mapping[str, object]) -> str:
        if self.on_write is not None:
            self.on_write()
        self.order.append("write_evidence")
        return super().write_evidence(evidence)

    def emit_annotation(self, annotation: Mapping[str, str]) -> None:
        if self.on_annotation is not None:
            self.on_annotation(annotation["event"])
        super().emit_annotation(annotation)

    def stop_run_containers(self, *, stop_seconds: int, deadline: float) -> int:
        self.order.append("stop_run_containers")
        self.stops.append((stop_seconds, deadline))
        if self.stop_raises is not None:
            raise self.stop_raises
        return 0


def executor_for(
    effects: FakeEffects,
    *,
    spec=None,  # type: ignore[no-untyped-def]
    on_grant: Callable[[object], None] | None = None,
):  # type: ignore[no-untyped-def]
    spec = spec or load()
    plan = build_plan(spec)
    clock = FakeClock()
    grant, execution_plan = _bound(spec, plan, effects=effects)
    if on_grant is not None:
        on_grant(grant)
    executor = Executor(
        spec,
        effects,
        grant,
        execution_plan=execution_plan,
        sleep=clock.sleep,
        clock=clock.read,
        evidence_policy=evidence_policy(),
        evidence_verifier=AcceptingVerifier(),
        **valid_host_source_kwargs(),
    )
    return spec, plan, executor


def run_it(effects: FakeEffects, **kwargs):  # type: ignore[no-untyped-def]
    spec, plan, executor = executor_for(effects, **kwargs)
    return executor.run(plan, lock=held_lock(spec.product))


def kill_self(number: int) -> None:
    os.kill(os.getpid(), number)


def die_in_migrate(number: int = signal.SIGTERM) -> Callable[[], None]:
    def hook() -> None:
        kill_self(number)
        time.sleep(30)  # the handler must raise out of this; never reached

    return hook


def handlers() -> dict[int, object]:
    return {number: signal.getsignal(number) for number in TRAPPED}


# ── U1: main thread only; previous handlers restored ────────────────────────


def test_u1_handlers_are_installed_during_the_run_and_restored_on_every_path() -> None:
    before = handlers()
    seen: list[dict[int, object]] = []

    def probe() -> None:
        seen.append(handlers())

    ok = InterruptibleEffects(spec=load())
    ok.on_migrate = probe
    assert run_it(ok).succeeded
    assert handlers() == before
    assert seen and all(seen[0][n] != before[n] for n in before), "trap not installed"

    failing = InterruptibleEffects(
        spec=load(),
        command_results={"alembic": CommandResult(1, stderr="boom")},
    )
    assert not run_it(failing).succeeded
    assert handlers() == before

    interrupted = InterruptibleEffects(spec=load())
    interrupted.on_migrate = die_in_migrate()
    assert run_it(interrupted).standing is RunStanding.INTERRUPTED
    assert handlers() == before


def test_u1_off_the_main_thread_nothing_is_installed() -> None:
    before = handlers()
    seen: list[dict[int, object]] = []
    effects = InterruptibleEffects(spec=load())
    effects.on_migrate = lambda: seen.append(handlers())
    result: list[object] = []
    thread = threading.Thread(target=lambda: result.append(run_it(effects)))
    thread.start()
    thread.join(30)
    assert result and result[0].succeeded  # type: ignore[attr-defined]
    assert seen and all(s == before for s in seen), "trap installed off main thread"
    assert handlers() == before


# ── U2: the headline case ───────────────────────────────────────────────────


def test_u2_sigterm_in_a_mutating_step_writes_one_interrupted_record_fast() -> None:
    effects = InterruptibleEffects(spec=load())
    effects.on_migrate = die_in_migrate()
    started = time.monotonic()
    outcome = run_it(effects)
    elapsed = time.monotonic() - started
    assert elapsed < 2, "the raise did not interrupt the (300 s) wait"
    assert len(effects.evidence_written) == 1
    record = effects.evidence_written[-1]
    assert record["standing"] == "interrupted"
    assert record["failed_step"] == "migrate"
    assert record["succeeded"] is False and record["mutated"] is True
    assert record["steps"][-1]["kind"] == "migrate"
    assert record["steps"][-1]["standing"] == "interrupted"
    assert record["schema"].endswith(".v2")
    assert record["control_consumption_ref"].startswith("control-dispatch:")
    assert outcome.standing is RunStanding.INTERRUPTED and not outcome.succeeded


# ── U3: a signal that arrived before the arm raises inside the try ──────────


def test_u3_a_signal_pending_at_arm_time_is_recorded_not_lost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The consume has already returned when the trap is armed. A signal that
    landed after `install()` and before `arm()` (DEFERRED) raises ONCE at
    `arm()`, inside the try, so the evidence is still written and the ref kept.

    A signal BEFORE `install()` (host admission, the consume itself) meets the
    default disposition: that is the unchanged status quo (the executor-wrapper
    and consumption-order guards pin the statements before the try), and it is
    not testable in-process because the default action ends the test runner.
    """
    effects = InterruptibleEffects(spec=load())
    original = DeployInterruptTrap.arm

    def late_arm(self: DeployInterruptTrap) -> None:
        kill_self(signal.SIGTERM)  # DEFERRED after install(): marks only
        original(self)

    monkeypatch.setattr(DeployInterruptTrap, "arm", late_arm)
    outcome = run_it(effects)
    record = effects.evidence_written[-1]
    assert record["standing"] == "interrupted"
    assert record["failed_step"] == ""
    assert record["mutated"] is False
    assert record["control_consumption_ref"].startswith("control-dispatch:")
    assert effects.migration_images == [], "a step ran after the interrupt"
    assert outcome.standing is RunStanding.INTERRUPTED
    assert effects.order[-1] == "stop_run_containers"


# ── U4: exposure is never split ─────────────────────────────────────────────


def test_u4_sigterm_inside_exposure_lets_apply_and_verify_finish_first() -> None:
    from dotmac_deployment_foundation.engine.run import RoleObservation
    from dotmac_deployment_foundation.execution_plan import (
        HostPrestateV1,
        render_execution_plan,
    )
    from dotmac_deployment_foundation.execution_plan_v2 import (
        render_execution_plan_v2,
    )
    from dotmac_deployment_foundation.spec import ProductDeploymentSpec

    from tests.unit.exposure_reconciliation import reconciliations
    from tests.unit.foundation_v3_support import v3_plan
    from tests.unit.test_deployment_foundation_exposure import (
        _DESCRIPTOR,
        _MANIFEST_DIGEST,
        _FakeEffects,
        _observation,
    )
    from tests.unit.test_deployment_foundation_failure_injection import (
        TEST_TARGET,
    )

    spec = ProductDeploymentSpec.loads(_DESCRIPTOR, source="<u4>")
    digest = "sha256:" + "b" * 64
    effects = InterruptibleEffects(
        spec=spec,
        manifest=_MANIFEST_DIGEST,
        candidate_digest=digest,
        heads=["abc123"],
        roles={"app": RoleObservation("app", True, digest, 0)},
    )
    plan = build_plan(spec)
    base = render_execution_plan(
        spec,
        plan,
        target=TEST_TARGET,
        operation="deploy",
        descriptor_digest=str(spec.to_canonical_document().sha256_digest()),
        prestate=HostPrestateV1.from_observations(effects.observe_roles()),
        application_profile_digest="",
    )
    v3 = v3_plan(
        render_execution_plan_v2(base, exposure_reconciliations=reconciliations())
    )
    grant, _ = _bound(spec, plan, effects=effects)
    from tests.unit.foundation_v3_support import grant_for_plan

    grant = grant_for_plan(spec, v3)

    class Exposure(_FakeEffects):
        fired = False

        def replace_rules(self, family, chain, rules):  # type: ignore[no-untyped-def]
            if not Exposure.fired:
                Exposure.fired = True
                kill_self(signal.SIGTERM)  # deferred
            super().replace_rules(family, chain, rules)

    exposure = Exposure(spec=spec, before=_observation(), after=_observation())
    clock = FakeClock()
    executor = Executor(
        spec,
        effects,
        grant,
        execution_plan=v3,
        sleep=clock.sleep,
        clock=clock.read,
        exposure_effects=exposure,  # type: ignore[arg-type]
        evidence_policy=evidence_policy(),
        evidence_verifier=AcceptingVerifier(),
        **valid_host_source_kwargs(),
    )
    outcome = executor.run(plan, lock=held_lock(spec.product))
    assert Exposure.fired, outcome.failure
    assert exposure.calls[0] == "observe" and exposure.calls[-1] == "observe"
    assert [c for c in exposure.calls if c.startswith("replace_rules")] == [
        "replace_rules:ipv4",
        "replace_rules:ipv6",
    ], "apply was split by the raise"
    assert "restore_chains" not in exposure.calls
    assert outcome.standing is RunStanding.INTERRUPTED
    kinds = [(r.kind.value, r.ok) for r in outcome.records]
    assert ("apply_exposure", True) in kinds, "the exposure record is missing"
    assert outcome.failed_step is not None
    assert outcome.failed_step.value == "apply_exposure"
    assert effects.evidence_written[-1]["standing"] == "interrupted"


# ── U5: the truth rule ──────────────────────────────────────────────────────


def test_u5_a_signal_after_success_keeps_succeeded_and_identical_bytes() -> None:
    quiet = InterruptibleEffects(spec=load())
    assert run_it(quiet).succeeded
    baseline = json.dumps(quiet.evidence_written[-1], sort_keys=True)

    late = InterruptibleEffects(spec=load())
    late.on_annotation = lambda event: (
        kill_self(signal.SIGTERM) if event == "deployment.success" else None
    )
    outcome = run_it(late)
    assert outcome.succeeded and outcome.standing is RunStanding.SUCCEEDED
    assert json.dumps(late.evidence_written[-1], sort_keys=True) == baseline


# ── U6: the finalization race ───────────────────────────────────────────────


@pytest.mark.parametrize("fails", [False, True])
def test_u6_a_raise_landing_on_the_disarm_call_still_yields_one_record(
    fails: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real signal's handler raises ON `disarm()`: first call on the failing
    path (it is the `finally`'s), first call on the success path too (the one
    that commits success). The inner guard swallows that one raise; the record
    is written once, `interrupted`, and the run returns normally."""
    command_results = {"alembic": CommandResult(1, stderr="boom")} if fails else {}
    quiet = InterruptibleEffects(spec=load(), command_results=command_results)
    run_it(quiet)
    effects = InterruptibleEffects(spec=load(), command_results=command_results)
    original = DeployInterruptTrap.disarm
    calls: list[int] = []

    def racing(self: DeployInterruptTrap) -> None:
        calls.append(1)
        if len(calls) == 1:
            kill_self(signal.SIGTERM)  # armed: the handler raises right here
            time.sleep(5)  # never reached
        original(self)

    monkeypatch.setattr(DeployInterruptTrap, "disarm", racing)
    outcome = run_it(effects)
    assert calls, "the race was never staged"
    assert len(effects.evidence_written) == len(quiet.evidence_written)
    assert effects.evidence_written[-1]["standing"] == "interrupted"
    assert outcome.standing is RunStanding.INTERRUPTED
    assert effects.order.count("stop_run_containers") == 1


# ── U7 / U8: raise once; each signal alone ──────────────────────────────────


def test_u7_later_signals_never_raise_and_one_record_is_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    effects = InterruptibleEffects(spec=load())
    original = DeployInterruptTrap.arm

    def burst(self: DeployInterruptTrap) -> None:
        # All DEFERRED (installed, not yet armed): marks, never raises.
        for number in (
            signal.SIGTERM,
            signal.SIGTERM,
            signal.SIGTERM,
            signal.SIGINT,
            signal.SIGHUP,
        ):
            kill_self(number)
        original(self)  # the single raise

    monkeypatch.setattr(DeployInterruptTrap, "arm", burst)
    outcome = run_it(effects)
    assert len(effects.evidence_written) == 1
    assert outcome.standing is RunStanding.INTERRUPTED
    assert f"signal {int(signal.SIGTERM)}" in outcome.failure, "the FIRST one counts"


def test_u7_signals_during_the_persist_and_cleanup_never_raise() -> None:
    effects = InterruptibleEffects(spec=load())
    effects.on_migrate = die_in_migrate()
    sent: list[int] = []

    def burst() -> None:
        # The `finally` is persisting and the trap is disarmed: these must not
        # raise or kill the process, however many arrive.
        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            kill_self(number)
            sent.append(int(number))

    effects.on_write = burst
    outcome = run_it(effects)
    assert len(sent) == 3, "the burst was never delivered"
    assert len(effects.evidence_written) == 1
    assert outcome.standing is RunStanding.INTERRUPTED
    assert effects.order[-1] == "stop_run_containers"


@pytest.mark.parametrize("number", TRAPPED)
def test_u8_each_trapped_signal_alone_behaves_as_sigterm(number: int) -> None:
    effects = InterruptibleEffects(spec=load())
    effects.on_migrate = die_in_migrate(number)
    outcome = run_it(effects)
    record = effects.evidence_written[-1]
    assert len(effects.evidence_written) == 1
    assert record["standing"] == "interrupted" and record["failed_step"] == "migrate"
    assert f"signal {int(number)}" in outcome.failure


# ── U9: cleanup order, deadline, failure, absence ───────────────────────────


def test_u9_cleanup_runs_once_after_the_evidence_inside_the_budget() -> None:
    effects = InterruptibleEffects(spec=load())
    effects.on_migrate = die_in_migrate()
    low = time.monotonic()
    run_it(effects)
    high = time.monotonic()
    assert effects.order[-2:] == ["write_evidence", "stop_run_containers"]
    assert effects.order.count("stop_run_containers") == 1
    ((stop_seconds, deadline),) = effects.stops
    assert stop_seconds == deploy_interrupt.INTERRUPT_STOP_SECONDS
    assert low + INTERRUPT_BUDGET_SECONDS <= deadline <= high + INTERRUPT_BUDGET_SECONDS


def test_u9_a_cleanup_failure_leaves_the_evidence_intact() -> None:
    effects = InterruptibleEffects(spec=load())
    effects.on_migrate = die_in_migrate()
    effects.stop_raises = RuntimeError("docker is gone")
    outcome = run_it(effects)
    assert len(effects.evidence_written) == 1
    assert effects.evidence_written[0]["standing"] == "interrupted"
    assert any("interrupt cleanup failed" in note for note in outcome.notes)


class DelegatingEffects:
    """Shaped like CP's self-deploy effects: a `__getattr__` delegating proxy."""

    def __init__(self, inner: object) -> None:
        object.__setattr__(self, "_inner", inner)

    def __getattr__(self, name: str) -> object:
        return getattr(object.__getattribute__(self, "_inner"), name)


def test_u9b_cleanup_runs_through_a_delegating_effects_wrapper() -> None:
    inner = InterruptibleEffects(spec=load())
    inner.on_migrate = die_in_migrate()
    wrapper = DelegatingEffects(inner)
    # The failure the review found: a runtime-Protocol check sees no
    # `stop_run_containers` on the wrapper's type (static lookup on 3.12).
    if sys.version_info[:2] == (3, 12):
        assert not isinstance(wrapper, InterruptCleanupEffects)
    spec = load()
    plan = build_plan(spec)
    clock = FakeClock()
    grant, execution_plan = _bound(spec, plan, effects=wrapper)
    outcome = Executor(
        spec,
        wrapper,  # type: ignore[arg-type]
        grant,
        execution_plan=execution_plan,
        sleep=clock.sleep,
        clock=clock.read,
        evidence_policy=evidence_policy(),
        evidence_verifier=AcceptingVerifier(),
        **valid_host_source_kwargs(),
    ).run(plan, lock=held_lock(spec.product))
    assert outcome.standing is RunStanding.INTERRUPTED
    assert inner.order.count("stop_run_containers") == 1
    assert inner.order[-2:] == ["write_evidence", "stop_run_containers"]


def test_u9_cleanup_is_not_called_when_no_signal_fired() -> None:
    effects = InterruptibleEffects(spec=load())
    assert run_it(effects).succeeded
    assert effects.stops == []


# ── U10: annotations ────────────────────────────────────────────────────────


def test_u10_no_annotation_on_interrupt_and_annotations_otherwise_unchanged() -> None:
    interrupted = InterruptibleEffects(spec=load())
    interrupted.on_migrate = die_in_migrate()
    run_it(interrupted)
    assert [a["event"] for a in interrupted.annotations] == ["deployment.start"]

    failing = InterruptibleEffects(
        spec=load(), command_results={"alembic": CommandResult(1, stderr="x")}
    )
    run_it(failing)
    assert [a["event"] for a in failing.annotations] == [
        "deployment.start",
        "deployment.failure",
    ]
    fine = InterruptibleEffects(spec=load())
    run_it(fine)
    assert [a["event"] for a in fine.annotations] == [
        "deployment.start",
        "deployment.success",
    ]


# ── U11: the closed vocabulary ──────────────────────────────────────────────


def test_u11_the_closed_type_accepts_interrupted_with_an_unchanged_key_set() -> None:
    quiet = InterruptibleEffects(spec=load())
    run_it(quiet)
    interrupted = InterruptibleEffects(spec=load())
    interrupted.on_migrate = die_in_migrate()
    run_it(interrupted)
    assert set(quiet.evidence_written[-1]) == set(interrupted.evidence_written[-1])
    assert set(quiet.evidence_written[-1]["steps"][0]) == set(
        interrupted.evidence_written[-1]["steps"][-1]
    )
    document = DeploymentEvidenceV1(
        product="p",
        image_reference="i",
        image_digest="d",
        source_revision="r",
        manifest_digest="m",
        execution_plan_digest="e",
        descriptor_digest="x",
        control_plan_digest="c",
        execution_sequence=1,
        attempt_no=1,
        operation="deploy",
        strategy="s",
        standing=RunStanding.INTERRUPTED,
        succeeded=False,
        mutated=True,
        failed_step="migrate",
        steps=(
            StepEvidenceV1(
                kind="migrate",
                target="t",
                standing=StepStanding.INTERRUPTED,
                duration_seconds=0.0,
            ),
        ),
    ).as_document()
    assert document["standing"] == "interrupted"
    assert document["steps"][0]["standing"] == "interrupted"
    assert RunStanding("interrupted") and StepStanding("interrupted")


# ── U12: the exception type and the package's handlers ──────────────────────


def test_u12_the_interrupt_is_not_an_exception_and_cannot_be_swallowed() -> None:
    from dotmac_deployment_foundation.errors import DeploymentError

    assert issubclass(DeploymentInterrupted, BaseException)
    assert not issubclass(DeploymentInterrupted, Exception)
    assert not issubclass(DeploymentInterrupted, DeploymentError)


def _handler_violations(source: str) -> list[str]:
    problems = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.ExceptHandler):
            continue
        if node.type is None:
            problems.append(f"bare except at line {node.lineno}")
        elif (
            isinstance(node.type, ast.Name)
            and node.type.id == "BaseException"
            and not any(isinstance(n, ast.Raise) for n in ast.walk(node))
        ):
            problems.append(f"`except BaseException` without raise at {node.lineno}")
    return problems


def test_u12_no_package_handler_can_swallow_the_interrupt() -> None:
    offenders = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        problems = _handler_violations(path.read_text(encoding="utf-8"))
        if problems:
            offenders[str(path.relative_to(PACKAGE))] = problems
    assert offenders == {}


def test_u12_the_detector_bites() -> None:
    assert _handler_violations("try:\n    f()\nexcept:\n    pass\n")
    assert _handler_violations("try:\n    f()\nexcept BaseException:\n    pass\n")
    assert not _handler_violations(
        "try:\n    f()\nexcept BaseException:\n    g()\n    raise\n"
    )


# ── U13: argv and the cleanup filter ────────────────────────────────────────


def _label(effects) -> str:  # type: ignore[no-untyped-def]
    return f"dotmac.deploy_run={effects._run_token}"


def test_u13_each_one_off_carries_the_run_label_exactly_once(tmp_path: Path) -> None:
    runner = ScriptedRunner()
    runner.when(lambda a: "current" in a, CommandResult(0, "a003 (head)\n"))
    runner.when(lambda a: "upgrade" in a, CommandResult(0, ""))
    runner.when(lambda a: "--no-deps" in a, CommandResult(0, ""))
    runner.when(lambda a: True, CommandResult(1, "", "stop"))
    effects = make_effects(tmp_path, runner=runner)
    image = "ghcr.io/example/app@sha256:" + "a" * 64
    effects.migration_heads(image=image)
    effects.run_migration_command(
        ["alembic", "upgrade", "heads"], timeout_seconds=5, image=image
    )
    with pytest.raises(Exception):  # noqa: B017 - only the launch argv matters
        effects.start_candidate("app", timeout_seconds=5, image=image)
    launches = [call for call in runner.calls if "run" in call and "compose" in call]
    assert len(launches) == 3
    for argv in launches:
        assert argv.count("--label") == 1
        assert argv[argv.index("--label") + 1] == _label(effects)
        assert argv.index("--label") == argv.index("run") + 1


def test_u13_the_token_is_per_instance_and_up_carries_no_label(tmp_path: Path) -> None:
    first = make_effects(tmp_path, runner=ScriptedRunner())
    second = make_effects(tmp_path, runner=ScriptedRunner())
    assert first._run_token != second._run_token
    assert len(first._run_token) == 16
    source = (PACKAGE / "providers/compose_host.py").read_text(encoding="utf-8")
    sites = 0
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.List):
            continue
        constants = [e.value for e in node.elts if isinstance(e, ast.Constant)]
        mentions_label = any(
            isinstance(e, ast.Starred)
            and isinstance(e.value, ast.Attribute)
            and e.value.attr == "_run_label_args"
            for e in node.elts
        )
        if "run" in constants and "--no-deps" in constants:
            sites += 1
            index = next(
                i
                for i, e in enumerate(node.elts)
                if isinstance(e, ast.Constant) and e.value == "run"
            )
            follower = node.elts[index + 1]
            assert isinstance(follower, ast.Starred), "a one-off launch lacks the label"
            assert mentions_label
        if "up" in constants:
            assert not mentions_label, "`up` must never carry the run label"
    assert sites == 6, "the six compose-run launch sites"


def _cleanup_runner(ids: str) -> ScriptedRunner:
    runner = ScriptedRunner()
    runner.when(lambda a: "ps" in a, CommandResult(0, ids))
    runner.when(lambda a: "stop" in a or "rm" in a, CommandResult(0, ""))
    return runner


def test_u13_the_cleanup_filter_needs_all_three_labels_and_stops_then_removes(
    tmp_path: Path,
) -> None:
    runner = _cleanup_runner("aaaaaaaaaaaa\nbbbbbbbbbbbb\nnot-an-id; rm -rf /\n")
    effects = make_effects(tmp_path, runner=runner)
    removed = effects.stop_run_containers(
        stop_seconds=10, deadline=time.monotonic() + 100
    )
    assert removed == 2
    listing = runner.calls[0]
    assert listing[1:4] == ["ps", "-aq", "--filter"]
    filters = [listing[i + 1] for i, v in enumerate(listing) if v == "--filter"]
    assert sorted(filters) == sorted(
        [
            f"label={_label(effects)}",
            "label=com.docker.compose.project=example",
            "label=com.docker.compose.oneoff=True",
        ]
    )
    rest = [call[1:] for call in runner.calls[1:]]
    assert rest == [
        ["stop", "-t", "10", "aaaaaaaaaaaa"],
        ["rm", "-f", "aaaaaaaaaaaa"],
        ["stop", "-t", "10", "bbbbbbbbbbbb"],
        ["rm", "-f", "bbbbbbbbbbbb"],
    ]


def test_u13_cleanup_respects_the_remaining_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    timeouts: list[int] = []

    class Recording(ScriptedRunner):
        def __call__(self, argv, *, timeout, env=None, capture=True):  # type: ignore[no-untyped-def]
            timeouts.append(timeout)
            return super().__call__(argv, timeout=timeout, env=env, capture=capture)

    runner = Recording()
    runner.when(lambda a: "ps" in a, CommandResult(0, "aaaaaaaaaaaa\nbbbbbbbbbbbb\n"))
    runner.when(lambda a: "stop" in a or "rm" in a, CommandResult(0, ""))
    effects = make_effects(tmp_path, runner=runner)
    assert INTERRUPT_MIN_CLEANUP_SECONDS == 15
    now = [0.0]
    monkeypatch.setattr(compose_host.time, "monotonic", lambda: now[0])
    # 100 s left: defaults are kept (ps 30, stop 10+5, rm 30).
    assert effects.stop_run_containers(stop_seconds=10, deadline=100.0) == 2
    assert timeouts == [30, 15, 30, 15, 30]
    # 20 s left for the first container: every timeout is capped at 20 ...
    timeouts.clear()
    runner.calls.clear()
    now[0] = 80.0
    assert effects.stop_run_containers(stop_seconds=10, deadline=100.0) == 2
    assert max(timeouts) <= 20 and min(timeouts) >= 1
    # ... and with 10 s left (< 15) nothing is stopped at all.
    timeouts.clear()
    runner.calls.clear()
    now[0] = 90.0
    assert effects.stop_run_containers(stop_seconds=10, deadline=100.0) == 0
    assert [c[1] for c in runner.calls] == ["ps"]
    assert timeouts == [10]


def test_u13_the_cleanup_capability_is_a_separate_runtime_protocol(
    tmp_path: Path,
) -> None:
    assert isinstance(
        make_effects(tmp_path, runner=ScriptedRunner()), InterruptCleanupEffects
    )
    assert not isinstance(FakeEffects(spec=load()), InterruptCleanupEffects)


# ── the trap in isolation ───────────────────────────────────────────────────


def test_trap_states_defer_arm_disarm() -> None:
    trap = DeployInterruptTrap()
    trap.install()
    try:
        kill_self(signal.SIGTERM)  # deferred: no raise
        assert trap.fired and trap.signum == signal.SIGTERM
        with pytest.raises(DeploymentInterrupted):
            trap.arm()
        trap.arm()  # a second arm never raises again
        kill_self(signal.SIGINT)  # later signals never raise
    finally:
        trap.restore()


def test_trap_defer_surfaces_a_pending_interrupt_on_exit_not_over_an_error() -> None:
    trap = DeployInterruptTrap()
    trap.install()
    try:
        trap.arm()
        with pytest.raises(DeploymentInterrupted):
            with trap.defer():
                kill_self(signal.SIGTERM)
    finally:
        trap.restore()
    trap = DeployInterruptTrap()
    trap.install()
    try:
        trap.arm()
        with pytest.raises(ValueError):
            with trap.defer():
                kill_self(signal.SIGTERM)
                raise ValueError("the block's own error wins")
        assert trap.fired
    finally:
        trap.restore()


# ── C1: the agent's grace outlives Foundation's budget ──────────────────────


def test_c1_the_agent_term_grace_exceeds_foundations_interrupt_budget() -> None:
    from dotmac_deploy_agent.runner import SubprocessRunner

    default = (
        inspect.signature(SubprocessRunner.__init__)
        .parameters["term_grace_seconds"]
        .default
    )
    assert default >= INTERRUPT_BUDGET_SECONDS + 15
    cli = (
        REPO / "packages/dotmac-deploy-agent/src/dotmac_deploy_agent/cli.py"
    ).read_text(encoding="utf-8")
    assert (
        "term_grace_seconds" not in cli
    ), "the agent CLI now overrides the grace; this contract must be re-read"


# ── R1 / R2: the real thing, in a subprocess ────────────────────────────────

HARNESS = """
import json, os, sys
repo, work = sys.argv[1], sys.argv[2]
sys.path.insert(0, repo)
from pathlib import Path
work = Path(work)
from dotmac_deployment_foundation import authorization_v3
from dotmac_deployment_foundation.digest import Digest
from dotmac_deployment_foundation.host_source import InstalledArtifact
from tests.unit.foundation_v3_support import WHEEL
authorization_v3.read_installed_artifact = lambda: InstalledArtifact(
    distribution="dotmac-deployment-foundation", version="test",
    artifact_digest=Digest.parse(WHEEL),
    installed_content_digest=Digest.parse("sha256:" + "9" * 64),
    read_from="test synthetic PEP 610")
from dotmac_deployment_foundation.providers.compose_host import _default_runner
from tests.unit.test_deployment_foundation_compose_host import (
    ScriptedRunner, make_effects)
from tests.unit.test_foundation_deploy_interrupt import (
    InterruptibleEffects, executor_for)
from tests.unit.test_deployment_foundation_failure_injection import load

(work / "pid").write_text(str(os.getpid()))
real = make_effects(work, runner=ScriptedRunner())

class Harness(InterruptibleEffects):
    def run_migration_command(self, command, *, timeout_seconds, materials=(), image):
        if list(command)[:2] != ["alembic", "upgrade"]:
            return super().run_migration_command(
                command,
                timeout_seconds=timeout_seconds,
                materials=materials,
                image=image,
            )
        (work / "ready").write_text("1")
        _default_runner(["/bin/sleep", "300"], timeout=400)
        raise AssertionError("the sleep ended on its own")
    def write_evidence(self, evidence):
        return real.write_evidence(evidence)
    def read_evidence(self, path):
        return real.read_evidence(path)
    def stop_run_containers(self, *, stop_seconds, deadline):
        (work / "cleanup").write_text("1")
        return 0

spec, plan, executor = executor_for(Harness(spec=load()))
from tests.unit.deployment_lock_harness import held_lock
outcome = executor.run(plan, lock=held_lock(spec.product))
(work / "done").write_text(outcome.standing.value)
sys.exit(0 if outcome.succeeded else 1)
"""


def _write_harness(tmp_path: Path) -> Path:
    path = tmp_path / "harness.py"
    path.write_text(HARNESS, encoding="utf-8")
    return path


def _records(work: Path) -> list[Path]:
    return sorted((work / "evidence-records").glob("*.json"))


def test_r1_a_real_sigterm_from_the_agent_runner_yields_one_interrupted_receipt(
    tmp_path: Path,
) -> None:
    from dotmac_deploy_agent.runner import RunSpec, SubprocessRunner

    work = tmp_path / "work"
    work.mkdir()
    harness = _write_harness(tmp_path)
    runner = SubprocessRunner(
        (sys.executable, "-I", str(harness), str(REPO), str(work)),
        # Not 2 s: interpreter start and imports must finish before the
        # SIGTERM or the default disposition (no trap yet) would be tested.
        8,
        term_grace_seconds=60.0,
    )
    spec = RunSpec("d", "t/ref", "example", "sha256:" + "a" * 64, tmp_path / "p", None)
    started = time.monotonic()
    result = runner.run(spec)
    elapsed = time.monotonic() - started
    assert result.timed_out is True
    assert elapsed < 8 + INTERRUPT_BUDGET_SECONDS, "it needed the SIGKILL, not SIGTERM"
    assert (work / "ready").exists(), "the harness never reached the migrate step"
    # Reached its own epilogue: not SIGKILLed, and the CLI exit would be 1.
    assert (work / "done").read_text() == "interrupted"
    assert (work / "cleanup").exists(), "cleanup did not run after the evidence"
    records = _records(work)
    assert len(records) == 1
    body = records[0].read_bytes()
    assert hashlib.sha256(body).hexdigest() == records[0].stem
    document = json.loads(body)
    assert document["standing"] == "interrupted"
    assert document["failed_step"] == "migrate"
    pgid = int((work / "pid").read_text())
    with pytest.raises(ProcessLookupError):
        os.killpg(pgid, 0)  # nothing is left in the group


def test_r2_a_sigkill_leaves_no_receipt_or_a_detectably_torn_one(
    tmp_path: Path,
) -> None:
    """Documents the limit: SIGKILL cannot be trapped."""
    work = tmp_path / "work"
    work.mkdir()
    harness = _write_harness(tmp_path)
    process = subprocess.Popen(  # noqa: S603  # nosec B603
        [sys.executable, "-I", str(harness), str(REPO), str(work)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 60
        while not (work / "ready").exists():
            assert process.poll() is None, "the harness died before the migrate step"
            assert time.monotonic() < deadline, "the harness never became ready"
            time.sleep(0.1)
        os.killpg(process.pid, signal.SIGKILL)
        assert process.wait(30) == -signal.SIGKILL
    finally:
        if process.poll() is None:  # pragma: no cover
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
    assert not (work / "done").exists()
    for record in _records(work):
        assert hashlib.sha256(record.read_bytes()).hexdigest() != record.stem, (
            "a record whose name is its own hash is a receipt, and SIGKILL "
            "must not have produced one"
        )
