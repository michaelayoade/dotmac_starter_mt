"""The restore EXECUTOR: it performs the ten steps, and obeys the adjudicator.

`recovery.py` could describe a recovery in exact detail and could not perform
one — `RESTORE_PROCEDURE`'s ten steps are `RestoreStepSpec` TEXT, and the
deployment `Effects` protocol has no restore method among its twenty-four. That
is the same shape as `ExecutionPlanDigestV1` before a5: built, tested, and
unreachable from anything that touches a host.

## `RecoveryExecutor.run` used to refuse UNCONDITIONALLY — now sequence-testable

`_verify_host_source` delegates to `self._admission_provider.admit_host_source()`
(`host_source_admission.py`). `admission_provider` is a REQUIRED constructor
parameter with no default: a caller that wants today's unconditional refusal
constructs `RefusingHostSourceAdmissionProvider()` explicitly (`_executor`,
below) — it still always refuses, a typed refusal with zero effects, in every
environment — so `RecoveryExecutor.run(...)` still cannot reach
`_do_fresh_target` through it. A caller that supplies a synthetic
`HostSourceAdmissionProvider` (this suite's `accepting_admission_provider()`,
from `tests.unit.host_source_stance`) can exercise every step past the gate.
That provider bypasses provenance solely to test sequencing; it is not
trusted admission evidence.

An earlier repair (`061cf4bd`) drove the ten steps through `_drive_steps`, a
test helper that replicated `run()`'s dispatch loop — `restore_plan`, the
procedure-drift check, the `for`/`_dispatch` loop, the `StepFailed`/
`PreconditionFailed` handling — MINUS the `_verify_host_source()` call.
Michael's ruling on review: **`_drive_steps` was an unguarded second recovery
executor**, and it had already drifted from the real one on its first day —
its docstring called it a "byte-for-byte replica" while it silently omitted
the procedure-drift refusal (`run()`'s own `if tuple(...) != tuple(...):
raise PreconditionFailed` check has no equivalent in `_drive_steps`). A
replica that drifts on day one is the strongest argument against keeping one
at all, not a reason to fix the drift and keep going. `_drive_steps` stays
deleted — the tests below reinstate the SAME assertions the pre-`061cf4bd`
version made (a real `.run()` call, no reimplemented sequencing), now
admitted through the provider seam instead of a receipts-directory bypass.

What this file holds:

* each `_do_*` step handler, called directly with a manually-prepared
  `RecoveryOutcome` (never through `_dispatch`, never through a loop this
  file owns) — `test_do_fresh_target_...`, `test_do_adjudicate_...`,
  `test_do_prove_catalog_...`, `test_do_start_product_image_...` below;
* the full ten-step sequence, walked through the REAL `run()`/`_dispatch`
  with `admission_provider=accepting_admission_provider()` — the positive
  walk (`test_an_admitted_clean_restore_walks_every_step_...`) and a
  mid-sequence negative case that fails at a specific later step rather than
  earlier or later (`test_an_admitted_catalog_mismatch_stops_at_prove_catalog_...`);
* `tests/architecture/
  test_deployment_foundation_recovery_execution_host_source_coverage.py`
  for STRUCTURAL proof, over the real `run()` method's own source, that
  `_verify_host_source` precedes `restore_plan` and the dispatch loop —
  not a re-driven copy of any of them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from dotmac_deployment_foundation.errors import PreconditionFailed, StepFailed
from dotmac_deployment_foundation.host_source import (
    ABSENT,
    DISAGREES,
    NO_RECEIPT,
    WRONG_KIND,
)
from dotmac_deployment_foundation.host_source_admission import (
    RefusingHostSourceAdmissionProvider,
)
from dotmac_deployment_foundation.recovery import (
    RESTORE_PROCEDURE,
    CatalogEvidence,
    Disposition,
    RestoreAttempt,
)
from dotmac_deployment_foundation.recovery_execution import (
    RecoveryEffects,
    RecoveryExecutor,
    RecoveryOutcome,
    RestoreTarget,
)

from tests.unit.host_source_stance import accepting_admission_provider
from tests.unit.test_deployment_foundation_recovery_bundle import (
    _evidence,
    _manifest,
    _spec,
)

HOST_SOURCE_CODES = {ABSENT, WRONG_KIND, DISAGREES, NO_RECEIPT}

CLEAN = RestoreAttempt(exit_status=0, tables_present=45, duration_seconds=12)

#: The measured Vendor CP failure, verbatim: exit 1 with 114 missing-role
#: errors, leaving 45 tables, 23 policies and 16 RLS-enabled tables behind. A
#: wrapper returning on the status alone would report a clean failure and leave
#: that database sitting there looking recovered.
VENDOR_CP_PARTIAL = RestoreAttempt(
    exit_status=1,
    tables_present=45,
    policies_present=23,
    rls_tables_present=16,
    missing_role_errors=114,
    stderr_excerpt="role does not exist",
)

IMAGE = "ghcr.io/example/app@sha256:" + "a" * 64

TARGET = RestoreTarget(identifier="recovery-1", major_version=16)


class RecordingRecoveryEffects:
    """Every host effect recorded, every observation answerable.

    Defaults to the healthy world so a test that expects a step to be reached
    can reach it; each test makes exactly one thing wrong.
    """

    def __init__(
        self,
        *,
        attempt: RestoreAttempt = CLEAN,
        roles_attempt: RestoreAttempt = CLEAN,
        restored: CatalogEvidence | None = None,
        image_ready: bool = True,
        destroy_error: BaseException | None = None,
        observe_error: BaseException | None = None,
        create_error: BaseException | None = None,
    ) -> None:
        self.calls: list[str] = []
        self.destroy_error = destroy_error
        self.observe_error = observe_error
        self.create_error = create_error
        self.attempt = attempt
        self.roles_attempt = roles_attempt
        self.restored = restored if restored is not None else _evidence()
        self.image_ready = image_ready
        self.destroyed: list[str] = []
        self.created: list[int] = []

    def create_fresh_target(self, *, major_version: int) -> RestoreTarget:
        self.calls.append("create_fresh_target")
        if self.create_error is not None:
            raise self.create_error
        self.created.append(major_version)
        return RestoreTarget(identifier="recovery-1", major_version=major_version)

    def restore_roles(
        self, target: RestoreTarget, *, bundle: Mapping[str, Any]
    ) -> RestoreAttempt:
        self.calls.append("restore_roles")
        return self.roles_attempt

    def restore_objects(
        self, target: RestoreTarget, *, bundle: Mapping[str, Any]
    ) -> RestoreAttempt:
        self.calls.append("restore_objects")
        return self.attempt

    def destroy_target(self, target: RestoreTarget) -> None:
        self.calls.append("destroy_target")
        if self.destroy_error is not None:
            raise self.destroy_error
        self.destroyed.append(target.identifier)

    def install_login_material(self, target: RestoreTarget) -> None:
        self.calls.append("install_login_material")

    def observe_catalog(self, target: RestoreTarget) -> CatalogEvidence:
        self.calls.append("observe_catalog")
        if self.observe_error is not None:
            raise self.observe_error
        return self.restored

    def observe_plane_isolation(self, target: RestoreTarget) -> Sequence[Any]:
        self.calls.append("observe_plane_isolation")
        return ()

    def start_product_image(self, target: RestoreTarget, *, image: str) -> bool:
        self.calls.append("start_product_image")
        return self.image_ready


def _executor(effects: RecordingRecoveryEffects) -> RecoveryExecutor:
    return RecoveryExecutor(
        _spec(),
        _manifest(),
        effects,
        source_evidence=_evidence(),
        product_image=IMAGE,
        # This helper is for the refusal-path tests below, which never
        # exercise anything past `_verify_host_source` — the explicit
        # refusing provider preserves exactly what this helper always
        # produced, back when the parameter still defaulted to it.
        admission_provider=RefusingHostSourceAdmissionProvider(),
    )


# ── the seam is a protocol a product can satisfy ────────────────────────────


def test_the_recording_effects_satisfies_the_protocol() -> None:
    """If the fake drifts from the seam, every test below is exercising a shape
    no provider has to implement."""
    assert isinstance(RecordingRecoveryEffects(), RecoveryEffects)


# ── individual handlers, called directly — real subjects, no reimplemented
# sequencing. Each test prepares the ONE piece of `RecoveryOutcome` state the
# handler under test needs and calls that handler alone; none of them drive
# `_dispatch`, a loop, or `restore_plan`. ──────────────────────────────────


def test_do_fresh_target_creates_from_the_manifests_postgres_major() -> None:
    """`_do_fresh_target` is step 1 and needs no prior state."""
    effects = RecordingRecoveryEffects()
    executor = _executor(effects)
    outcome = RecoveryOutcome()

    executor._do_fresh_target({}, outcome)

    assert outcome.target is not None
    assert effects.created == [_manifest().postgres_major], (
        "the major version must come from the BUNDLE/manifest — a restore "
        "across majors is a migration wearing a recovery's clothes"
    )


def test_do_adjudicate_destroys_a_partial_restore_before_anything_inspects_it() -> None:
    """THE refusal this module exists for, with the measured failure as input.

    A non-zero restore that left 45 tables, 23 policies and 16 RLS-enabled
    tables is not "failed, therefore nothing happened" — it is a database
    that will pass a table count, a policy listing and an RLS check. The
    verdict is `adjudicate_restore`'s; performing it is `_do_adjudicate`'s.
    """
    effects = RecordingRecoveryEffects(attempt=VENDOR_CP_PARTIAL)
    executor = _executor(effects)
    outcome = RecoveryOutcome(target=TARGET, attempt=VENDOR_CP_PARTIAL)

    with pytest.raises(StepFailed) as failed:
        executor._do_adjudicate({}, outcome)

    assert "destroyed" in str(failed.value)
    assert outcome.adjudication is not None
    assert outcome.adjudication.disposition is Disposition.DESTROY
    assert outcome.destroyed is True
    assert effects.destroyed == ["recovery-1"]
    assert effects.calls == ["destroy_target"], (
        "nothing else was called: the target is destroyed and NOTHING "
        "inspects it afterward, in the same call"
    )


def test_do_adjudicate_does_not_destroy_a_clean_exit() -> None:
    """The positive control. Without it, the refusal above is equally
    consistent with a handler that destroys every target it judges."""
    effects = RecordingRecoveryEffects()
    executor = _executor(effects)
    outcome = RecoveryOutcome(target=TARGET, attempt=CLEAN)

    executor._do_adjudicate({}, outcome)

    assert outcome.destroyed is False
    assert effects.destroyed == []
    assert outcome.adjudication is not None
    assert outcome.adjudication.disposition is Disposition.PROCEED


def test_do_prove_catalog_stops_on_a_catalog_that_differs_from_the_bundle() -> None:
    """`verify_recovery` returns findings rather than raising, so an operator
    sees them all at once. `_do_prove_catalog` must still STOP: a recovery
    reported as proved with findings attached is one nobody reads the
    findings of."""
    lost_roles = CatalogEvidence(
        **{
            **{f: getattr(_evidence(), f) for f in _evidence().__dataclass_fields__},
            "roles": (),
        }
    )
    effects = RecordingRecoveryEffects(restored=lost_roles)
    executor = _executor(effects)
    outcome = RecoveryOutcome(target=TARGET)

    with pytest.raises(StepFailed):
        executor._do_prove_catalog({}, outcome)

    assert outcome.findings, "the findings must be carried, not just the failure"


def test_do_prove_catalog_stays_silent_on_an_agreeing_catalog() -> None:
    """NEAR-MISS, MUST BE SILENT. The positive control for the stop above."""
    effects = RecordingRecoveryEffects()
    executor = _executor(effects)
    outcome = RecoveryOutcome(target=TARGET)

    executor._do_prove_catalog({}, outcome)

    assert outcome.findings == ()


def test_do_start_product_image_fails_when_the_image_never_becomes_ready() -> None:
    """A database that restores and cannot run the application is a copy,
    not a recovery."""
    effects = RecordingRecoveryEffects(image_ready=False)
    executor = _executor(effects)
    outcome = RecoveryOutcome(target=TARGET)

    with pytest.raises(StepFailed) as failed:
        executor._do_start_product_image({}, outcome)

    assert "did not become ready" in str(failed.value)


def test_do_start_product_image_succeeds_when_the_image_becomes_ready() -> None:
    """NEAR-MISS, MUST BE SILENT."""
    effects = RecordingRecoveryEffects(image_ready=True)
    executor = _executor(effects)
    outcome = RecoveryOutcome(target=TARGET)

    executor._do_start_product_image({}, outcome)  # must not raise


# ── the real ten-step sequence, exercised through the provider seam ─────────
#
# Everything above drives one handler at a time. These drive the REAL
# `run()`/`_dispatch` loop — `restore_plan`, the procedure-drift check, the
# `for` loop, the `StepFailed`/`PreconditionFailed` handling — exactly as
# shipped, exercised past `_verify_host_source` by a synthetic
# `HostSourceAdmissionProvider` rather than a reimplemented copy of the loop
# (`_drive_steps`, deleted at `061cf4bd` for being exactly that).


def _admitted_executor(effects: RecordingRecoveryEffects) -> RecoveryExecutor:
    return RecoveryExecutor(
        _spec(),
        _manifest(),
        effects,
        source_evidence=_evidence(),
        product_image=IMAGE,
        admission_provider=accepting_admission_provider(),
    )


def test_an_admitted_clean_restore_walks_every_step_of_the_declared_procedure() -> None:
    """POSITIVE WALK. All ten `RESTORE_PROCEDURE` steps execute, through the
    real `run()`, in the contract's declared order — proved two ways: the
    logical steps recorded on the outcome, and the underlying host effects
    each step performs, recorded by `RecordingRecoveryEffects` in call order."""
    effects = RecordingRecoveryEffects()
    outcome = _admitted_executor(effects).run(bundle={})

    assert outcome.failure == "", outcome.failure
    assert outcome.proved is True
    assert outcome.destroyed is True, "the rehearsal target is destroyed on success"
    assert outcome.destroy_failed is False
    assert outcome.steps_completed == tuple(
        step.step.value for step in RESTORE_PROCEDURE
    ), "the executor walked a different procedure than the contract declares"
    assert len(outcome.steps_completed) == len(RESTORE_PROCEDURE) == 10

    # The underlying effects, in the order the ten steps actually invoke
    # them: fresh_target(1) creates; restore_roles(2)/restore_objects(3)
    # restore; adjudicate(4) performs no effect on a clean exit;
    # install_login_material(5); prove_catalog(6)/prove_plane_isolation(7)/
    # prove_revocations(8) each re-observe the catalog rather than trusting
    # an earlier read (`observe_plane_isolation` only inside step 7);
    # start_product_image(9); emit_receipt(10) performs no effect.
    assert effects.calls == [
        "create_fresh_target",
        "restore_roles",
        "restore_objects",
        "install_login_material",
        "observe_catalog",
        "observe_catalog",
        "observe_plane_isolation",
        "observe_catalog",
        "start_product_image",
        "destroy_target",
    ]
    assert effects.destroyed == ["recovery-1"]
    assert effects.created == [_manifest().postgres_major], (
        "the major version must come from the BUNDLE/manifest — a restore "
        "across majors is a migration wearing a recovery's clothes"
    )


def test_an_admitted_catalog_mismatch_stops_at_prove_catalog_not_earlier_or_later() -> (
    None
):
    """NEGATIVE, WITHIN THE SEQUENCE — not the admission-gate refusal (covered
    elsewhere). A catalog missing its roles is only detectable once the
    restored catalog is observed, at step 6 (`prove_catalog`). This proves
    the declared order is actually enforced: steps 1-5 must have run for the
    failure to be reachable at all, and steps 7-10 must never run once it
    fires."""
    lost_roles = CatalogEvidence(
        **{
            **{f: getattr(_evidence(), f) for f in _evidence().__dataclass_fields__},
            "roles": (),
        }
    )
    effects = RecordingRecoveryEffects(restored=lost_roles)
    outcome = _admitted_executor(effects).run(bundle={})

    assert outcome.proved is False
    assert outcome.failure, "the sequence must record why it stopped"
    assert outcome.findings, "the findings must be carried, not just the failure"

    # Steps 1-5 (in order) completed; prove_catalog (6) did not, and nothing
    # after it did either.
    assert outcome.steps_completed == (
        "fresh_target",
        "restore_roles",
        "restore_objects",
        "adjudicate",
        "install_login_material",
    )
    assert "prove_catalog" not in outcome.steps_completed
    assert effects.calls == [
        "create_fresh_target",
        "restore_roles",
        "restore_objects",
        "install_login_material",
        "observe_catalog",
        "destroy_target",
    ], (
        "the walk must stop exactly at prove_catalog's single observe_catalog "
        "call — an earlier stop means an earlier step is wrongly refusing, a "
        "later one means the mismatch was not caught where it should be — and "
        "the target is then destroyed"
    )
    assert "observe_plane_isolation" not in effects.calls
    assert "start_product_image" not in effects.calls


def test_roles_failure_is_not_hidden_by_successful_objects_restore() -> None:
    """A successful objects restore cannot erase a failed roles restore."""
    roles_failed = RestoreAttempt(
        exit_status=1, missing_role_errors=2, stderr_excerpt="role missing"
    )
    effects = RecordingRecoveryEffects(roles_attempt=roles_failed, attempt=CLEAN)

    outcome = _admitted_executor(effects).run(bundle={})

    assert outcome.roles_attempt == roles_failed
    assert outcome.objects_attempt == CLEAN
    assert outcome.attempt is roles_failed
    assert outcome.as_evidence()["exit_status"] == 1
    assert outcome.adjudication is not None
    assert outcome.adjudication.disposition is Disposition.DESTROY
    assert outcome.failure.startswith("adjudicate: the restore was adjudicated DESTROY")
    assert "roles restore:" in outcome.failure
    assert effects.calls == [
        "create_fresh_target",
        "restore_roles",
        "restore_objects",
        "destroy_target",
    ]


def test_successful_roles_and_objects_restores_still_proceed() -> None:
    """Retaining two successful results must not turn the clean path into a refusal."""
    effects = RecordingRecoveryEffects(roles_attempt=CLEAN, attempt=CLEAN)

    outcome = _admitted_executor(effects).run(bundle={})

    assert outcome.failure == ""
    assert outcome.attempt is CLEAN
    assert outcome.as_evidence()["exit_status"] == 0
    assert outcome.adjudication is not None
    assert outcome.adjudication.disposition is Disposition.PROCEED


# ── the target is destroyed on EVERY exit once it was created (S1) ──────────


def test_a_proved_rehearsal_destroys_its_target_and_says_so() -> None:
    effects = RecordingRecoveryEffects()
    outcome = _admitted_executor(effects).run(bundle={})

    assert outcome.proved is True
    assert outcome.destroyed is True
    assert outcome.destroy_failed is False
    assert effects.calls[-1] == "destroy_target"
    assert effects.calls.count("destroy_target") == 1
    evidence = outcome.as_evidence()
    assert evidence["destroyed"] is True
    assert evidence["destroy_failed"] is False
    assert evidence["destroy_error"] == ""
    assert evidence["proved"] is True


@pytest.mark.parametrize(
    ("kwargs", "failed_after"),
    [
        (
            {
                "restored": CatalogEvidence(
                    **{
                        **{
                            f: getattr(_evidence(), f)
                            for f in _evidence().__dataclass_fields__
                        },
                        "roles": (),
                    }
                )
            },
            "install_login_material",
        ),
        ({"image_ready": False}, "prove_revocations"),
    ],
    ids=["prove_catalog", "start_product_image"],
)
def test_a_step_failure_after_creation_destroys_the_target(
    kwargs: dict[str, Any], failed_after: str
) -> None:
    effects = RecordingRecoveryEffects(**kwargs)
    outcome = _admitted_executor(effects).run(bundle={})

    assert outcome.proved is False
    assert outcome.failure
    assert outcome.steps_completed[-1] == failed_after
    assert outcome.destroyed is True
    assert effects.destroyed == ["recovery-1"]
    assert effects.calls.count("destroy_target") == 1
    assert effects.calls[-1] == "destroy_target"
    assert outcome.as_evidence()["destroyed"] is True


def test_an_adjudicated_destroy_is_not_destroyed_a_second_time() -> None:
    effects = RecordingRecoveryEffects(attempt=VENDOR_CP_PARTIAL)
    outcome = _admitted_executor(effects).run(bundle={})

    assert outcome.destroyed is True
    assert outcome.proved is False
    assert effects.calls.count("destroy_target") == 1


def test_an_effects_exception_destroys_the_target_then_reraises() -> None:
    effects = RecordingRecoveryEffects(observe_error=RuntimeError("docker exploded"))
    with pytest.raises(RuntimeError, match="docker exploded") as caught:
        _admitted_executor(effects).run(bundle={})

    assert effects.destroyed == ["recovery-1"]
    assert effects.calls[-1] == "destroy_target"
    assert getattr(caught.value, "__notes__", []) == ["target DESTROYED"]


def test_a_keyboard_interrupt_destroys_the_target_then_reraises() -> None:
    effects = RecordingRecoveryEffects(observe_error=KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        _admitted_executor(effects).run(bundle={})

    assert effects.destroyed == ["recovery-1"]
    assert effects.calls.count("destroy_target") == 1


def test_a_failed_target_creation_has_nothing_to_destroy() -> None:
    effects = RecordingRecoveryEffects(create_error=RuntimeError("no cluster"))
    with pytest.raises(RuntimeError, match="no cluster"):
        _admitted_executor(effects).run(bundle={})

    assert effects.calls == ["create_fresh_target"]


def test_a_destroy_failure_after_a_clean_run_is_never_proved() -> None:
    effects = RecordingRecoveryEffects(destroy_error=RuntimeError("rm refused"))
    outcome = _admitted_executor(effects).run(bundle={})

    assert outcome.proved is False, "a target that may still exist is not a proof"
    assert outcome.destroyed is False
    assert outcome.destroy_failed is True
    assert "NOT DESTROYED" in outcome.failure
    assert "rm refused" in outcome.destroy_error
    evidence = outcome.as_evidence()
    assert evidence["proved"] is False
    assert evidence["destroyed"] is False
    assert evidence["destroy_failed"] is True
    assert "rm refused" in str(evidence["destroy_error"])


def test_a_destroy_failure_after_a_step_failure_keeps_both_reasons() -> None:
    effects = RecordingRecoveryEffects(
        image_ready=False, destroy_error=RuntimeError("rm refused")
    )
    outcome = _admitted_executor(effects).run(bundle={})

    assert outcome.proved is False
    assert outcome.destroy_failed is True
    assert "did not become ready" in outcome.failure
    assert "NOT DESTROYED" in outcome.failure


def test_a_destroy_failure_during_an_exception_reraises_the_original() -> None:
    effects = RecordingRecoveryEffects(
        observe_error=RuntimeError("docker exploded"),
        destroy_error=RuntimeError("rm refused"),
    )
    with pytest.raises(RuntimeError, match="docker exploded") as caught:
        _admitted_executor(effects).run(bundle={})

    notes = getattr(caught.value, "__notes__", [])
    assert any("NOT DESTROYED" in note and "rm refused" in note for note in notes)


def test_a_failed_adjudicator_destroy_is_retried_once_and_reported() -> None:
    effects = RecordingRecoveryEffects(
        attempt=VENDOR_CP_PARTIAL, destroy_error=RuntimeError("rm refused")
    )
    with pytest.raises(RuntimeError, match="rm refused") as caught:
        _admitted_executor(effects).run(bundle={})

    assert effects.calls.count("destroy_target") == 2
    assert any(
        "NOT DESTROYED" in note for note in getattr(caught.value, "__notes__", [])
    )


# ── the CLI reports it, and a failed destroy can never print PROVED ─────────


def _drive_cli(monkeypatch, tmp_path, effects):  # type: ignore[no-untyped-def]
    import argparse
    from types import SimpleNamespace

    from dotmac_deployment_foundation import cli

    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(_manifest().to_json(), encoding="utf-8")
    bindings = SimpleNamespace(
        build_recovery_session=lambda spec, manifest: _session(
            effects=effects, source_evidence=_evidence()
        )
    )
    monkeypatch.setattr(cli, "_load_bindings", lambda args: bindings)
    monkeypatch.setattr(
        cli,
        "_restore_rehearsal_admission_provider",
        lambda _bindings: accepting_admission_provider(),
    )
    return cli._execute_restore_rehearsal(
        argparse.Namespace(manifest=str(manifest_path)), _spec()
    )


def test_the_cli_reports_a_destroyed_target_on_a_proved_rehearsal(
    monkeypatch, tmp_path, capsys
) -> None:  # type: ignore[no-untyped-def]
    effects = RecordingRecoveryEffects()
    code = _drive_cli(monkeypatch, tmp_path, effects)
    out = capsys.readouterr()

    assert code == 0
    assert "target DESTROYED" in out.out
    assert "RESTORE REHEARSAL PROVED" in out.out
    assert effects.destroyed == ["recovery-1"]


def test_the_cli_refuses_and_never_prints_proved_when_destroy_fails(
    monkeypatch, tmp_path, capsys
) -> None:  # type: ignore[no-untyped-def]
    effects = RecordingRecoveryEffects(destroy_error=RuntimeError("rm refused"))
    code = _drive_cli(monkeypatch, tmp_path, effects)
    out = capsys.readouterr()

    assert code == 1
    assert "target NOT DESTROYED" in out.err
    assert "PROVED" not in out.out
    assert "REFUSED" in out.err


def test_the_cli_help_states_the_destroy_guarantee_truthfully() -> None:
    from dotmac_deployment_foundation import cli

    parser = cli.build_parser()
    text = parser.format_help()
    sub = next(a for a in parser._actions if getattr(a, "choices", None)).choices[
        "restore-rehearsal"
    ]
    help_text = " ".join(sub.format_help().split())
    assert "destroys it on every exit once created" in help_text
    assert "failed destroy refuses" in help_text
    assert text


# ── the host-source gate: SAFETY-ONLY, unconditional, no admit path ─────────


def test_a_bare_recovery_executor_refuses_by_default() -> None:
    """`RecoveryExecutor.run` calls `_verify_host_source` before its first
    effect, which always calls `require_host_source(receipt=None)` — there is
    no parameter through which a caller could supply anything else, so this
    always refuses, in every environment."""
    effects = RecordingRecoveryEffects()
    executor = _executor(effects)
    with pytest.raises(PreconditionFailed) as refusal:
        executor.run(bundle={})
    assert refusal.value.code in HOST_SOURCE_CODES, (
        f"refused with {refusal.value.code!r}, not one of the host-source "
        f"codes {HOST_SOURCE_CODES}"
    )
    assert (
        effects.calls == []
    ), f"the gate did not fire before the first effect: {effects.calls}"


def test_recovery_executor_init_accepts_no_host_source_parameter() -> None:
    """THE NEGATIVE CONTROL the independent review demanded, this class's
    half. There is no `host_source_metadata`/`host_source_receipts_dir`/
    `host_source_receipt` parameter left on `RecoveryExecutor.__init__` at
    all — supplying any of them, even ones a caller believes agree with each
    other, is not silently ignored, it is a `TypeError` at construction."""
    with pytest.raises(TypeError):
        RecoveryExecutor(  # type: ignore[call-arg]
            _spec(),
            _manifest(),
            RecordingRecoveryEffects(),
            source_evidence=_evidence(),
            product_image=IMAGE,
            host_source_metadata=object(),
        )


def test_the_verification_call_happens_exactly_once(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """NON-VACUITY, on the refusal path — the default (no provider supplied)
    still refuses unconditionally. `recovery_execution.py` no longer imports
    `require_host_source` at all — `_verify_host_source` delegates to
    `self._admission_provider.admit_host_source()`, and it is
    `RefusingHostSourceAdmissionProvider` (`host_source_admission.py`) that
    actually calls `require_host_source`, so that is the module patched
    here — the same move `test_deployment_foundation_host_source_gate.py`
    made for `Executor`'s half of this same seam."""
    from unittest.mock import MagicMock

    import dotmac_deployment_foundation.host_source_admission as admission_module

    real = admission_module.require_host_source
    spy = MagicMock(side_effect=real)
    monkeypatch.setattr(admission_module, "require_host_source", spy)

    effects = RecordingRecoveryEffects()
    with pytest.raises(PreconditionFailed):
        _executor(effects).run(bundle={})

    assert (
        spy.call_count == 1
    ), f"require_host_source was called {spy.call_count} time(s), not exactly once"
    assert effects.calls == []


# ── construction-time refusals ──────────────────────────────────────────────


def test_a_recovery_with_no_product_image_is_refused_at_construction() -> None:
    """Step 9 cannot be performed without one, and an executor that discovers
    that at step 9 has already created a cluster and restored into it."""
    with pytest.raises(PreconditionFailed, match="no product image"):
        RecoveryExecutor(
            _spec(),
            _manifest(),
            RecordingRecoveryEffects(),
            source_evidence=_evidence(),
            product_image="  ",
            admission_provider=RefusingHostSourceAdmissionProvider(),
        )


def test_a_target_with_no_identifier_is_refused() -> None:
    """The DESTROY verdict must always be actionable; a handle that cannot name
    what to destroy makes the one unconditional refusal unperformable."""
    with pytest.raises(PreconditionFailed, match="cannot be destroyed"):
        RestoreTarget(identifier="", major_version=16)


# ── the evidence shape ────────────────────────────────────────────────────


def test_the_outcome_records_what_happened_including_a_destruction() -> None:
    """Built from a manually-driven `_do_adjudicate` call (see above), not a
    full run — `.as_evidence()` is a pure function of `RecoveryOutcome`'s own
    fields and is exercised as such."""
    effects = RecordingRecoveryEffects(attempt=VENDOR_CP_PARTIAL)
    executor = _executor(effects)
    outcome = RecoveryOutcome(target=TARGET, attempt=VENDOR_CP_PARTIAL)
    with pytest.raises(StepFailed):
        executor._do_adjudicate({}, outcome)

    evidence = outcome.as_evidence()
    assert evidence["schema"] == "RecoveryExecution.v1"
    assert evidence["disposition"] == "destroy"
    assert evidence["destroyed"] is True
    assert evidence["exit_status"] == 1
    assert evidence["adjudication_reasons"], "a DESTROY must say why"
    assert evidence["target"] == "recovery-1"


def test_an_unstarted_outcome_carries_no_invented_facts() -> None:
    outcome = RecoveryOutcome()
    evidence = outcome.as_evidence()
    assert evidence["target"] == ""
    assert evidence["exit_status"] is None
    assert evidence["disposition"] == ""
    assert evidence["proved"] is False


# ── Shape B: reachable, and the premise for needing no ExecutionGrant ────────


def test_every_recovery_effect_acts_on_a_target_this_executor_created() -> None:
    """THE ENFORCEABLE PREMISE, checked as a property rather than asserted.

    `deploy` and `rollback` need an `ExecutionGrant` because `Executor` mutates
    the product host. This executor needs none, and the reason has to be
    checkable or it is an exemption wearing a premise's clothes: every method on
    `RecoveryEffects` either CREATES a target or takes one as a parameter, so
    there is no method by which it can name, reach or mutate a running
    deployment.

    Signature inspection, not a name list. Adding `restart_product_role(self,
    role: str)` to the protocol fails HERE — which is the point, because that
    method would silently give a grant-free executor a way onto the product
    host, and nothing else in this package would notice.
    """
    import inspect

    from dotmac_deployment_foundation.recovery_execution import RecoveryEffects

    methods = {
        name: getattr(RecoveryEffects, name)
        for name in vars(RecoveryEffects)
        if not name.startswith("_") and callable(getattr(RecoveryEffects, name))
    }
    assert methods, "the protocol exposes no methods; this check would be vacuous"

    offenders = []
    for name, method in sorted(methods.items()):
        params = inspect.signature(method).parameters
        if name == "create_fresh_target":
            continue
        annotations = {str(p.annotation) for p in params.values()}
        if not any("RestoreTarget" in item for item in annotations):
            offenders.append(name)
    assert not offenders, (
        f"RecoveryEffects methods {offenders} do not take a RestoreTarget. "
        "Every effect must act on a target this executor created, or the "
        "premise for running without an ExecutionGrant no longer holds and "
        "this executor needs the authorization chain a7 builds"
    )


def test_the_executor_is_on_the_packages_public_surface() -> None:
    """It was importable only as a private submodule, which is not reachability.
    An embedder could not reach it through `__all__`, and the CLI did not call
    it — so every seam was real in principle and unreachable in practice."""
    import dotmac_deployment_foundation as facility

    for name in (
        "RecoveryExecutor",
        "RecoveryEffects",
        "RecoverySession",
        "RecoveryOutcome",
        "RestoreTarget",
    ):
        assert name in facility.__all__, name
        assert hasattr(facility, name), name


def test_recover_is_not_an_authorizable_operation() -> None:
    """Withdrawn in a6. The executor performs an isolated REHEARSAL; `recover`
    names recovering a failed production system, which it cannot do. See
    `authorization.OPERATIONS` for the reasoning and the a7 successor."""
    from dotmac_deployment_foundation.authorization import OPERATIONS

    assert "recover" not in OPERATIONS
    assert set(OPERATIONS) == {"deploy", "rollback"}


# ── the session, refused on typed CODES ─────────────────────────────────────


def _session(**overrides):
    from dotmac_deployment_foundation.recovery import CatalogEvidence
    from dotmac_deployment_foundation.recovery_execution import RecoverySession

    fields = {
        "effects": RecordingRecoveryEffects(),
        "source_evidence": CatalogEvidence(),
        "product_image": "ghcr.io/x@sha256:" + "a" * 64,
        "bundle": {},
    }
    fields.update(overrides)
    return RecoverySession(**fields)


def test_a_valid_recovery_session_constructs() -> None:
    """POSITIVE CONTROL. A refusal suite whose subject can never be built
    proves nothing about the refusals."""
    assert _session().product_image


def test_a_session_whose_effects_are_a_look_alike_is_refused_by_code() -> None:
    from dotmac_deployment_foundation.errors import PreconditionFailed
    from dotmac_deployment_foundation.recovery_execution import (
        SESSION_EFFECTS_INVALID,
    )

    class LookAlike:
        pass

    with pytest.raises(PreconditionFailed) as caught:
        _session(effects=LookAlike())
    assert caught.value.code == SESSION_EFFECTS_INVALID


def test_a_session_without_real_source_evidence_is_refused_by_code() -> None:
    """No default and no empty-CatalogEvidence fallback anywhere upstream: an
    empty source catalogue compares clean against an empty restored one, so a
    defaulted session reports a created database as a proved recovery."""
    from dotmac_deployment_foundation.errors import PreconditionFailed
    from dotmac_deployment_foundation.recovery_execution import (
        SESSION_EVIDENCE_INVALID,
    )

    with pytest.raises(PreconditionFailed) as caught:
        _session(source_evidence={"roles": []})
    assert caught.value.code == SESSION_EVIDENCE_INVALID


def test_a_session_with_no_product_image_is_refused_by_code() -> None:
    from dotmac_deployment_foundation.errors import PreconditionFailed
    from dotmac_deployment_foundation.recovery_execution import (
        SESSION_IMAGE_MISSING,
    )

    with pytest.raises(PreconditionFailed) as caught:
        _session(product_image="   ")
    assert caught.value.code == SESSION_IMAGE_MISSING


def _main_via_cli(monkeypatch, tmp_path, effects):  # type: ignore[no-untyped-def]
    """Drive the rehearsal through `cli.main`, as the installed command does."""
    from dotmac_deployment_foundation import cli

    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(_manifest().to_json(), encoding="utf-8")
    from types import SimpleNamespace

    bindings = SimpleNamespace(
        build_recovery_session=lambda spec, manifest: _session(
            effects=effects, source_evidence=_evidence()
        )
    )
    monkeypatch.setattr(cli, "_load_bindings", lambda args: bindings)
    monkeypatch.setattr(
        cli,
        "_restore_rehearsal_admission_provider",
        lambda _bindings: accepting_admission_provider(),
    )
    monkeypatch.setattr(
        cli,
        "cmd_restore_rehearsal",
        lambda args: cli._execute_restore_rehearsal(args, _spec()),
    )
    return cli.main(
        ["restore-rehearsal", "--execute", "--manifest", str(manifest_path)]
    )


def test_the_cli_says_not_destroyed_when_an_oserror_and_the_destroy_both_fail(
    monkeypatch, tmp_path, capsys
) -> None:  # type: ignore[no-untyped-def]
    effects = RecordingRecoveryEffects(
        observe_error=OSError("docker socket gone"),
        destroy_error=RuntimeError("rm refused"),
    )
    code = _main_via_cli(monkeypatch, tmp_path, effects)
    err = capsys.readouterr().err

    assert code != 0
    assert "target NOT DESTROYED" in err
    assert "rm refused" in err
    assert "docker socket gone" in err


def test_the_cli_says_destroyed_when_an_oserror_is_raised_and_the_destroy_works(
    monkeypatch, tmp_path, capsys
) -> None:  # type: ignore[no-untyped-def]
    effects = RecordingRecoveryEffects(observe_error=OSError("docker socket gone"))
    code = _main_via_cli(monkeypatch, tmp_path, effects)
    err = capsys.readouterr().err

    assert code != 0
    assert "target DESTROYED" in err
    assert "NOT DESTROYED" not in err
    assert effects.destroyed == ["recovery-1"]


def test_the_cli_exits_1_and_reports_the_destroy_on_a_spec_error(
    monkeypatch, tmp_path, capsys
) -> None:  # type: ignore[no-untyped-def]
    from dotmac_deployment_foundation.errors import SpecError

    effects = RecordingRecoveryEffects(
        observe_error=SpecError("bad descriptor"),
        destroy_error=RuntimeError("rm refused"),
    )
    code = _main_via_cli(monkeypatch, tmp_path, effects)
    err = capsys.readouterr().err

    assert code == 1
    assert "target NOT DESTROYED" in err

    effects = RecordingRecoveryEffects(observe_error=SpecError("bad descriptor"))
    code = _main_via_cli(monkeypatch, tmp_path, effects)
    err = capsys.readouterr().err
    assert code == 1
    assert "target DESTROYED" in err
    assert "NOT DESTROYED" not in err


def test_the_cli_prints_only_target_notes(monkeypatch, tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    error = OSError("docker socket gone")
    error.add_note("secret-looking effect note")
    error.__notes__.append(5)  # a non-str note must not break the catch-all
    effects = RecordingRecoveryEffects(observe_error=error)
    _main_via_cli(monkeypatch, tmp_path, effects)
    err = capsys.readouterr().err

    assert "target DESTROYED" in err
    assert "secret-looking effect note" not in err
