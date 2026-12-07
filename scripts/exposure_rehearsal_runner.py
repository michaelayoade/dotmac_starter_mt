#!/usr/bin/env python3
"""Lane 3, driven by the CONTROLLER — snapshot, apply, observe, probe, roll back.

Until now Lane 3 was a fixture and a prose table. `scripts/exposure-rehearsal/`
held a descriptor and some recorded bytes that no test and no workflow ever
consumed, and the sixteen gate items lived in a hand-maintained markdown table.
That is not evidence, and its own header proved it: on 2026-08-29 it read
"14 of 16 CLOSED" while the rows beneath recorded four `partial` and one `n/a`.

This runner is the fix. It ORIGINATES every host MUTATION through the library —
the `ExposureEffects` seam over `ComposeHostExposureEffects` — rather than
shelling out beside it. That distinction is the whole point of the lane: a human running
the same eight commands proves the operator can do it, not that the code can.

## MUTATION, not "every action" — and the narrowing is structural

The invariant said "every action" until 2026-09-04. It was narrowed because it
could not be satisfied as written, and a rule that cannot be satisfied is not
upheld by leaving it written.

The reason a change must originate through the library is that a change to a
host has to be authorized, recorded and rollback-able. **An observation changes
nothing, so it needs none of those properties** — and the observation this lane
depends on most cannot be taken through the library at all. The far-end source
address is what the TARGET saw of a connection from the vantage, and that is
definitionally not the near end's to make: a vantage cannot certify where it
egresses from. It comes from a different host, structurally outside the
transaction's reach.

So: every mutation goes through the library, observation need not, and the split
is enforceable rather than stated — the collector path does not mutate. The
seeded foreign rules and the inert-chain provocation ARE mutations, which is
exactly why they are named acts in `lane3_provocation` on the transaction side
rather than something a collector does on the way past. If those two blurred,
this narrowing would become the hole its critics would expect.

## Every input is required, and the run refuses without it

    --foundation-revision   the commit whose RUNNER drives this rehearsal —
                            this workflow's own head SHA, and what the receipt
                            records and publication compares
    --candidate-source-revision
                            the commit the CANDIDATE WAS BUILT FROM, read from
                            the committed CandidateArtifact.v1. A DIFFERENT
                            question from the one above and never the same
                            argument, however often the two happen to agree
    --foundation-artifact   digest read from the candidate receipt after the
                            downloaded wheel was verified
    --authorization-run     Platform CP authorization run id. RECORDED and
                            compared against the lease; never believed as proof
    --authorization-document
                            the SIGNED authorization document, which an
                            installed `AuthorizationVerifier` must attest before
                            anything else in this list is read
    --controller-identity   fingerprint of the dedicated controller key
    --target                the leased host
    --probe-evidence        the external vantage's measurements
    --descriptor            the exact rehearsal fixture

There is no default for any of them and no `--skip`. A rehearsal missing one of
these is not a partial rehearsal, it is a different activity — and the receipt
this emits is only meaningful because none of its bindings can be absent.

## What it CANNOT do, deliberately

It cannot grant its own lease (`lease.load_lease` refuses a record that names no
authorization run), it cannot mint an authorization (Foundation must never do
that — `provenance` and `rehearsal` both refuse), and it cannot mark an item
`executed_passed` that it did not execute: every status is set from a measured
outcome in the phase that produced it, and `build_receipt` refuses a receipt
missing any of the sixteen.

## It cannot treat DISPATCH TEXT as authorization, and until 2026-09-05 it did

`--authorization-run` and an authorization document-digest flag arrived as
`workflow_dispatch` strings, and the only comparison ever made was
`lease.covers(authorization_run_id=...)` — a string equality against a lease
record the same operator writes. Nothing here imported `provenance.py` or
`authorization.py`; no `VerifiedAuthorization` and no `ExecutionGrant` ever
existed. Two matching strings LOOKED like a binding while no authorization
existed anywhere, so a fabricated run id and a locally computed digest drove the
lane green — the exact failure "Foundation cannot self-authorize" names.

`scripts/lane3_authorization.py` owns this question. Startup discovery refuses
before host contact if no installed V3 provider is available. With trusted
bindings installed, genuine authorization follows read-only role prestate
observation and V3 rendering, before the lease is taken. Missing authority
reports `unanswerable` and exits `EXIT_INDETERMINATE`; a context holding inputs
is never a grant. The document-digest flag is
GONE rather than deprecated: an argument that names proof and supplies none is
the defect itself, and the receipt's middle term now comes out of an attested
receipt instead of off the command line.

## It CLOSES the lease, and that is the other half of the contract

`load_lease` has always refused to BEGIN without a lease record. Nothing wrote
the END, so the only evidence a shared host was finished with was a process
being gone and a timestamp having passed — two inferences, neither a record.
This runner writes `HostLeaseRelease.v1` on every terminal outcome it can name:
a receipt, or one of the closed vocabulary's refusal members.

Five rules shape that write, and each of them is a way a host could otherwise be
wiped on an inference:

* **absence means HELD.** The write happens on a typed terminal outcome and
  nothing else — no `except Exception` anywhere near it. A crash leaves no
  record, and `expired_held` is the standing that produces.
* **a cleanup failure never rewrites a verdict.** `disarm_apply_failure` and
  `withdraw_foreign_rules` run after the receipt is fixed and discard their
  results by design. They are watched through the runner they already call, so
  each act's outcome reaches `cleanup` and the host's closure instead.
* **`released_by` is the authenticated workload**, read from the identity token
  the Actions runtime mints — never the CLI, never a person, never the
  controller key fingerprint, which is a separate fact in its own field —
  `controller_identity_fingerprint`, the same name and the same type the lease
  already uses for it. If it cannot be proven, nothing is written and the lease
  stays held.
* **a refusal under the lease is named, not dropped.** A `StepFailed` from a
  compose apply on the host used to have no member in the closed vocabulary at
  all, so a failed apply left the host mutated with no record and no closure —
  reachable on any run where the apply fails. `classify_refusal` answers on TWO
  facts, because there are three cases and one boolean has two values: with no
  exact lease in hand nothing is written and an expired lease stays
  `expired_held`; with the lease in hand a refusal this lane proved before host
  contact is `precondition_unfit`; and with the lease in hand any other refusal
  is `host_state_uncertified` EVEN IF nothing was mutated, because owning the
  host and being unable to say what state it is in is not the same claim as
  having attempted nothing.
* **create-only, atomically — and owned by the package.** A second release of
  one lease is a replay or two runs each believing they finished the same work,
  and neither overwrites the first. This runner does NOT publish: `lease.py`
  owns the store, so the record goes in through `lease_release.write_release`,
  whose `os.link` publish makes creating the name and failing on a taken name
  one syscall. A writer here would be a second answer to one question, and the
  destroy gate would read whichever one happened to run.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import contextlib
import dataclasses
import functools
import json
import os
import pathlib
import shlex
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from typing import Final

# This file's OWN directory, so `lane3_provocation` resolves however this module
# was loaded. Running `python scripts/exposure_rehearsal_runner.py` puts
# `scripts/` on `sys.path[0]` for free; loading it through `importlib` from a
# path — which `tests/unit/test_lane3_proxy_recreation_gate.py` does, to reach
# `judge_proxy_recreation` without a host — does not, and the sibling import
# then fails at collection time rather than at run time.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import lane3_evidence_finalization as evidence_finalization
import lane3_inside_vantage as inside_vantage
import lane3_receipt_v2 as receipt_v2
import lane3_topology_source as topology_source
from dotmac_deployment_foundation.controller_identity import (
    ControllerSshFingerprintV1,
)
from dotmac_deployment_foundation.digest import Digest
from dotmac_deployment_foundation.engine.lock import deployment_lock
from dotmac_deployment_foundation.engine.run import (
    CommandResult,
    bind_authorized_effects,
)
from dotmac_deployment_foundation.errors import (
    DeploymentFoundationError,
    PreconditionFailed,
    SpecError,
)
from dotmac_deployment_foundation.exposure import (
    ObservedProxy,
    refuse_non_recreating_apply,
    verify_exposure,
)
from dotmac_deployment_foundation.lease import HostLease, load_lease
from dotmac_deployment_foundation.lease_release import (
    CleanupDisposition,
    HostClosure,
    HostLeaseReleaseV1,
    ReleasingPrincipal,
    TerminalOutcome,
    TerminalRefusal,
    lease_digest,
    write_release,
)
from dotmac_deployment_foundation.policy import build_firewall_plan
from dotmac_deployment_foundation.providers.exposure_host import (
    ComposeHostExposureEffects,
)
from dotmac_deployment_foundation.rehearsal import (
    RequirementResult,
    RequirementStatus,
    render_status_document,
)
from dotmac_deployment_foundation.spec import ProductDeploymentSpec
from dotmac_deployment_foundation.vantage import (
    VantageQualification,
    qualify_vantage,
)
from lane3_authorization import (
    AuthorizationUnverifiable,
    Standing,
    establish_authorization,
    prepare_authorization,
)
from lane3_execution import TopologyRefused, load_topology
from lane3_exposure_evidence import (
    ExposureEvidenceRefused,
    exposure_calls_digest,
    require_exposure_join,
    serialize_exposure_calls,
)
from lane3_exposure_recording import (
    ExposureCallRecord,
    RecordingExposureEffects,
)

# 2026-12-07: the seeding and provocation live ONLY in
# `scripts/lane3_negative_baseline.py` (pre-lease; "No Runner seeding"), and this
# file must never call them (`lane3_runner_capability`: `runner_seeds`).
#
# `observed_foreign`, `provoke_apply_failure` and `seed_foreign_rules` are NOT
# imported any more and are deliberately NOT deleted from `lane3_provocation`.
# They are the provocation half of item 8, which is blocked rather than retired:
# the rehearsal is still the right one and only its driver is missing. Deleting
# them would mean rewriting them from the 2026-08-29 incident notes when the
# driver arrives, which is how a repository loses a measurement it already paid
# for. An unused export is cheap; a re-derived provocation is not.
from lane3_provocation import (
    SeededRule,
    disarm_apply_failure,
    inside_source_set,
    private_port,
    withdraw_foreign_rules,
)
from lane3_topology import TopologyRecordRefused

# 0 ran / 1 refused / 2 the question could not be answered — the same three the
# repository's other gates use (`scripts/check_allocation_serialized.py`), and
# the same rule: an indeterminate outcome must never read as a pass, and a
# refusal must never read as indeterminate. `EXIT_INDETERMINATE` was `EXIT_USAGE`
# and was referenced nowhere; argparse still exits 2 on a malformed command line,
# which is itself a question this runner could not answer.
EXIT_OK, EXIT_REFUSED, EXIT_INDETERMINATE = 0, 1, 2

PASSED = RequirementStatus.EXECUTED_PASSED
FAILED = RequirementStatus.EXECUTED_FAILED
BLOCKED = RequirementStatus.BLOCKED


# ── the terminal refusals, as TYPES and POSITIONS rather than line numbers ──
#
# `HostLeaseRelease.v1` needs to know WHICH refusal ended a run, and the
# vocabulary that answers it (`TerminalRefusal`) is closed and owned by
# Foundation. The mapping from this lane's refusals onto that vocabulary has to
# survive the file being edited, so it is carried by the exception CLASS and not
# by a site's position: three independent people derived the site list by
# grepping and got three different wrong answers, and a line number is exactly
# the thing a later commit moves.
#
# Every class below is a `DeploymentFoundationError`, so `main`'s handler and
# every existing caller behave as they did. What changes is that the handler can
# now say which member of the closed vocabulary the refusal belongs to instead
# of matching prose.
#
# Two of them are raised by `lane3_provocation` and one region by
# `lane3_inside_vantage`, files this change does not touch. They are translated
# at their CALL SITE below, which discriminates them exactly where the type
# cannot: `ProvocationError` covers both "the descriptor declares no private
# port" (a precondition) and "the foreign rule could not be seeded" (a mutation
# that failed), and those two demand opposite operator actions.
#
# The type is not the WHOLE answer, and it cannot be. A refusal raised below this
# lane carries none of these classes, and its own type does not discriminate it:
# `PreconditionFailed` is documented as "nothing has changed" and is raised by
# `Executor._reconcile_exposure` after the apply, and `SpecError` is raised both by
# `ProductDeploymentSpec.load` before host contact and by `build_receipt` after
# the whole transaction. `classify_refusal` therefore answers by TYPE first, and
# then by whether an exact lease was in hand at all — a refusal below this lane
# is `host_state_uncertified` whenever the run owned the host, mutated or not,
# and no member at all when it did not.


class ResultRecordedTwice(DeploymentFoundationError):
    """The runner's own record contradicted itself. -> `receipt_inconsistent`."""


class EvidenceUnreadable(DeploymentFoundationError):
    """Evidence existed and could not be read. -> `evidence_unreadable`."""


class EvidenceIncomplete(DeploymentFoundationError):
    """Evidence was read and a required fact was absent. -> `evidence_incomplete`."""


class ProbeRefused(DeploymentFoundationError):
    """A probe refused to run. -> `probe_refused`."""


class PreconditionUnfit(DeploymentFoundationError):
    """An input is unusable; no mutation attempted. -> `precondition_unfit`.

    Owner-approved read-only role observation may precede this refusal. All
    such preauthorization failures precede lease acquisition, so no terminal
    release is written; the mutation boundary remains load-bearing in `run`.
    """


class HostStateUncertified(DeploymentFoundationError):
    """Nobody has certified what state the host is in. -> `host_state_uncertified`.

    Raised by name where this lane knows it: the seeder failed to place the
    foreign rule, having already changed the chain part way.

    It is ALSO the member `classify_refusal` reaches for any refusal raised
    below this lane while an exact lease was in hand — whether or not a mutation
    was attempted, because owning the host and being unable to characterise it is
    the condition this member names. See there.
    """


#: Refusal class -> the closed vocabulary member. This table answers by TYPE and
#: it is not the whole answer: a `DeploymentFoundationError` raised below this
#: lane has no class here, and `classify_refusal` then answers POSITIONALLY.
_REFUSAL_BY_TYPE: Final[
    tuple[tuple[type[DeploymentFoundationError], TerminalRefusal], ...]
] = (
    (ResultRecordedTwice, TerminalRefusal.RECEIPT_INCONSISTENT),
    (EvidenceUnreadable, TerminalRefusal.EVIDENCE_UNREADABLE),
    (EvidenceIncomplete, TerminalRefusal.EVIDENCE_INCOMPLETE),
    (ProbeRefused, TerminalRefusal.PROBE_REFUSED),
    (PreconditionUnfit, TerminalRefusal.PRECONDITION_UNFIT),
    (HostStateUncertified, TerminalRefusal.HOST_STATE_UNCERTIFIED),
)


def classify_refusal(
    exc: BaseException, *, lease_in_hand: bool, host_mutated: bool
) -> TerminalRefusal | None:
    """The vocabulary member for this refusal — or none, and then no release.

    ## THREE cases, so TWO facts. One boolean could not carry them.

    This answered on `host_mutated` alone until 2026-09-04, and a single boolean
    has two values. The third case therefore had to borrow one of the other two's
    answers, and the one it borrowed was the answer that matters most: a generic
    failure that left nobody able to say what state the host is in, arriving
    before anything had been mutated, came back as `None` — no release, and a
    silence indistinguishable from a run that never started.

    The ruling names three cases and each takes a different answer:

    * **no exact `HostLease.v2` in hand** — a descriptor that will not parse, a
      lease that is missing, expired, or issued for another authorization run.
      `None`, and **no release is written at all**. The host keeps the standing
      it already had: an expired lease stays `EXPIRED_HELD`, which is
      `HostStanding`'s answer for a holder nobody can ask anything of, and it is
      not this function's to overwrite. Checked FIRST and without consulting the
      exception, because with no lease there is nothing to discharge and no
      digest to name a release by — `build_release` refuses on exactly that
      sentence, and answering a member here would only route it there.
    * **the lease in hand, and an invocation defect this lane PROVED before host
      contact or mutation** -> `PRECONDITION_UNFIT`. Proved, not assumed: the
      refusal carries one of this module's own classes from `_REFUSAL_BY_TYPE`,
      raised by a check `run` asks ahead of its first mutation.
    * **the lease in hand, and a generic failure that prevented host state from
      being established** -> `HOST_STATE_UNCERTIFIED`, **even with
      `host_mutated=False`.** This is the answer that reads wrong and is right.
      Holding the lease means this run OWNED the host; a refusal it cannot name
      means it could not establish what state that host is in. *"Nothing was
      attempted"* and *"nobody can say"* are different claims, and only the
      second is one this run can defend — so the closure is bounded to
      inspection or destruction by `lease_release._PERMITTED_CLOSURES` rather
      than advertising a machine nobody characterised as generally reusable.

    ## What `host_mutated` decides now that it is no longer the discriminator

    It is the CHECK on the second case's premise. `PRECONDITION_UNFIT`'s pole is
    *untouched and safely releasable*. Every check that raises `PreconditionUnfit`
    sits ahead of the first mutation in `run` today — and that is an arrangement
    of lines, which is precisely the thing a later commit moves. Three of these
    checks once drifted behind an applied compose stack and two rewritten filter
    chains, and a release written from there would have told a destroyer the host
    was untouched when it was not.

    So a `PreconditionUnfit` that arrives with mutation attempted does not keep
    its member: it degrades to `HOST_STATE_UNCERTIFIED`. The error is then in the
    direction that asks for an inspection nobody needed, never the one that
    advertises an unexamined host as clean.

    The other named members are deliberately unaffected. `EVIDENCE_UNREADABLE`
    and `PROBE_REFUSED` are raised after the apply BY DESIGN, and their poles
    assert nothing about the host being untouched. `PRECONDITION_UNFIT` is the
    only member in the closed vocabulary whose meaning is a claim about the
    machine, so it is the only one a mutation can falsify.

    ## The modality stays conservative

    `host_mutated` is set by `run` immediately before the public Executor helper, so a
    `LockUnavailableError` from the lock that transaction takes BEFORE its first
    effect degrades a precondition too. That is the member's own modality — *may*
    have begun, not *did*.

    ## One consequence, stated rather than left to be discovered

    `run` parses `--controller-identity` before it loads the lease, so a
    malformed fingerprint refuses with `PreconditionUnfit` while no lease is in
    hand and therefore records NO member. `TerminalRefusal`'s table still maps
    that refusal to `PRECONDITION_UNFIT` and the mapping is right; what changed
    is that no release can carry it from that site. Moving the parse behind
    `load_lease` would make it recordable and is NOT done here — it is a change
    to what `run` establishes and in which order, and it is named in
    `TerminalRefusal`'s docstring as open rather than decided in passing.
    """
    if not lease_in_hand:
        return None
    for kind, member in _REFUSAL_BY_TYPE:
        if isinstance(exc, kind):
            if member is TerminalRefusal.PRECONDITION_UNFIT and host_mutated:
                return TerminalRefusal.HOST_STATE_UNCERTIFIED
            return member
    return TerminalRefusal.HOST_STATE_UNCERTIFIED


def require_commit(value: str, *, field: str) -> str:
    """A full 40-character commit, or a refusal. Decidable from the argument.

    Same shape and same reason as parsing `--controller-identity`: whether a
    string IS a commit needs no host, no lease and no descriptor, so it is asked
    where "nothing was attempted" is still true.

    Short, empty and abbreviated revisions all refuse. An abbreviated one is the
    dangerous member of that set — it looks like an answer and compares equal to
    nothing, so a binding built on it would be a comparison that can only ever
    fail, silently reported as "the revisions disagree".
    """
    text = str(value).strip().lower()
    if len(text) != 40 or any(c not in "0123456789abcdef" for c in text):
        raise PreconditionUnfit(
            f"{field} {value!r} is not a full 40-character commit. A rehearsal "
            "binds three revisions and each of them is evidence about one exact "
            "commit or about nothing"
        )
    return text


@contextlib.contextmanager
def refusal_of(kind: type[DeploymentFoundationError]) -> Iterator[None]:
    """Translate a refusal raised in a file this lane does not own.

    Used only where the raising module cannot discriminate its own sites and
    this one can — the call site is the discriminator, and it is named at the
    call rather than inferred from a message.
    """
    try:
        yield
    except kind:
        raise
    except DeploymentFoundationError as exc:
        raise kind(str(exc)) from exc


@contextlib.contextmanager
def receipt_v2_refusals(
    *, refused_as: type[DeploymentFoundationError]
) -> Iterator[None]:
    """Translate the D4 producer's refusals into this lane's two families.

    `lane3_receipt_v2` refuses in its own vocabulary so it can run without this
    file. Here they meet the terminal record, which only knows two families:

    * "this environment cannot answer" (`AuthorityUnavailable`, an unadmitted
      `TopologyRefused`) becomes `AuthorizationUnverifiable` standing
      UNANSWERABLE, exit 2. It is the same fact the authorization gate reports
      when no verifier is installed, so it keeps that fact's status rather than
      borrowing a refusal's.
    * "an input contradicts what a receipt may bind" (`ReceiptRefused`) becomes
      `refused_as`, chosen AT THE CALL SITE: before any host mutation it is
      `PreconditionUnfit`, the honest "nothing attempted" — including a
      failed read-only prestate observation; at assembly, after the lease
      was held and the host observed, it is `SpecError`, which
      `classify_refusal` records as host state uncertified.
    """
    try:
        yield
    except (
        receipt_v2.AuthorityUnavailable,
        TopologyRefused,
        evidence_finalization.FinalizationUnavailable,
    ) as exc:
        raise AuthorizationUnverifiable(Standing.UNANSWERABLE, str(exc)) from exc
    except (
        receipt_v2.ReceiptRefused,
        evidence_finalization.FinalizationRefused,
    ) as exc:
        raise refused_as(str(exc)) from exc
    except AuthorizationUnverifiable as exc:
        # Only the prelease call sites may name a determinate authority refusal
        # as an unusable invocation. Missing authority keeps its status 2.
        if refused_as is PreconditionUnfit and exc.standing is Standing.UNATTESTABLE:
            raise PreconditionUnfit(str(exc)) from exc
        raise


@contextlib.contextmanager
def vantage_topology_refusals(
    *, refused_as: type[DeploymentFoundationError]
) -> Iterator[None]:
    """Translate the topology seam's refusals into this lane's two families.

    * No reader is provisioned (`TopologySourceUnavailable`): this environment
      cannot answer, so UNANSWERABLE, exit 2 — the same standing the
      authorization gate reports with no verifier installed.
    * The record was read and is malformed, or cannot bind this run
      (`TopologyRecordRefused`, `TopologyBindingRefused`): `refused_as`, chosen
      at the call site. Every one is raised before any target connection. The
      messages name fields only; no topology value reaches a refusal.
    """
    try:
        yield
    except topology_source.TopologySourceUnavailable as exc:
        raise AuthorizationUnverifiable(Standing.UNANSWERABLE, str(exc)) from exc
    except (TopologyRecordRefused, topology_source.TopologyBindingRefused) as exc:
        raise refused_as(str(exc)) from exc


def install_bound_topology(
    args: argparse.Namespace, ctx: TerminalContext, bound: topology_source.BoundTopology
) -> None:
    """Every topology value the run uses, from the bound record and nowhere else.

    `args.target` stays the lease IDENTITY (the Fleet `host_id`); transport goes
    to `address` and observation to `far_end`, which the parser holds equal.
    """
    args.target_address = bound.target_address
    args.far_end = bound.far_end
    args.vm_slot = bound.proxmox_slot
    args.probe_host = bound.probe_host
    args.inside_vantage = bound.inside_vantage
    args.observer_user = bound.observer_principal
    args.probe_vantage_ref = bound.probe_vantage_ref
    ctx.vantage_topology = bound.evidence()


class Results:
    """Collects one outcome per item, refusing a second write for the same one.

    A rerun that overwrote an earlier failure with a later pass would be the
    quietest possible way to launder a red run, so the collector refuses rather
    than the reviewer having to notice.
    """

    def __init__(self) -> None:
        self._rows: dict[str, RequirementResult] = {}

    def record(
        self,
        code: str,
        status: RequirementStatus,
        detail: str,
        *evidence: str,
    ) -> None:
        if code in self._rows:
            raise ResultRecordedTwice(
                f"item {code!r} was recorded twice. Overwriting an outcome is "
                "how a failure becomes a pass without anyone deciding to"
            )
        self._rows[code] = RequirementResult(
            code=code, status=status, detail=detail, evidence=tuple(evidence)
        )

    def all(self) -> list[RequirementResult]:
        return list(self._rows.values())


def _ssh_runner(target: str, identity: str):
    """Every host command goes through the dedicated controller identity.

    Not the shared key. `authorized_keys` on the rehearsal target holds two keys
    every agent authenticates as, so a run under one of them cannot be
    attributed to the controller — which is the difference between a
    procedurally and an evidentially controller-driven rehearsal.
    """

    def run(argv, *, timeout=60, env=None, capture=True) -> CommandResult:
        remote = shlex.join(list(argv))
        command = [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-i",
            identity,
            target,
            remote,
        ]
        completed = subprocess.run(
            command, capture_output=capture, text=True, timeout=timeout, check=False
        )
        return CommandResult(
            exit_code=completed.returncode,
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
        )

    return run


def _capture_probe_evidence(path: pathlib.Path) -> tuple[bytes, dict]:
    """Read once: qualification and encryption must use the same private bytes."""
    try:
        with path.open("rb") as stream:
            payload = stream.read(evidence_finalization.MAX_MEMBER_BYTES + 1)
        if not payload or len(payload) > evidence_finalization.MAX_MEMBER_BYTES:
            raise ValueError("probe evidence size")
        evidence = json.loads(payload)
        if not isinstance(evidence, dict):
            raise ValueError("probe evidence object")
        return payload, evidence
    except (OSError, ValueError):
        # Neither a path nor a parser diagnostic belongs in public output.
        raise EvidenceUnreadable("probe evidence unavailable or invalid") from None


def _finalize_run_evidence(
    args: argparse.Namespace,
    ctx: TerminalContext,
    *,
    probe_evidence: bytes,
    execution_plan: object,
    encryption: evidence_finalization.EncryptionContext,
) -> bytes:
    """Freeze actual Executor records before encrypting and assembling a receipt.

    The caller retains the live plan/grant/outcome. This transport step does not
    certify the BLOCKED behavioral rows or create an offline verification result.
    """
    records = tuple(ctx.exposure_calls)
    try:
        require_exposure_join(records, execution_plan.exposure_reconciliations)
        calls = serialize_exposure_calls(records)
    except (ExposureEvidenceRefused, AttributeError):
        raise receipt_v2.ReceiptRefused(
            "exposure evidence finalization refused"
        ) from None
    return evidence_finalization.finalize_evidence(
        probe_evidence=probe_evidence,
        exposure_calls=calls,
        context=encryption,
        output=pathlib.Path(args.evidence_bundle_out),
    )


def _qualify(evidence: dict) -> VantageQualification:
    vantage = evidence.get("vantage", {})
    return qualify_vantage(
        VantageQualification(
            address_v4=str(vantage.get("address_v4", "")),
            address_v6=str(vantage.get("address_v6", "")),
            public_interface=str(vantage.get("public_interface", "")),
            interfaces={
                str(name): tuple(str(a) for a in addrs)
                for name, addrs in (vantage.get("interfaces") or {}).items()
            },
            link_kinds=tuple(str(k) for k in vantage.get("link_kinds", ())),
            routes_to_target={
                str(f): str(i) for f, i in (vantage.get("routes") or {}).items()
            },
            private_paths_unreachable={
                str(t): bool(v)
                for t, v in (vantage.get("private_paths_unreachable") or {}).items()
            },
            credential_markers={
                str(m): bool(v)
                for m, v in (vantage.get("credential_markers") or {}).items()
            },
            observed_source_v4=str(vantage.get("observed_source_v4", "")),
            observed_source_v6=str(vantage.get("observed_source_v6", "")),
        )
    )


def _probe(evidence: dict, key: str) -> dict:
    probe = (evidence.get("probes") or {}).get(key)
    if not isinstance(probe, dict):
        raise EvidenceIncomplete(
            f"the probe evidence carries no {key!r} result. An unmeasured probe "
            "is not a passing one"
        )
    return probe


def _observed_from(args: argparse.Namespace, *, jump_key: str) -> dict[str, str]:
    """The far end's report of a vantage's source address, per family.

    The same script the qualify phase uses, with the INSIDE vantage's jump key.
    Reading it again rather than reusing the outside value is the point: these
    are different vantages, and one of the two addresses is SLAAC-derived, so it
    is requalified every run rather than remembered.
    """
    script = (
        pathlib.Path(__file__).resolve().parent
        / "exposure-rehearsal"
        / "observe_far_end.sh"
    )
    argv = [
        str(script),
        args.inside_vantage,
        args.far_end,
        args.observer_user,
        args.observer_key,
        jump_key,
    ]
    completed = subprocess.run(
        argv, capture_output=True, text=True, timeout=args.timeout, check=False
    )
    if completed.returncode != 0:
        raise EvidenceUnreadable(
            f"could not read the inside vantage's observed source addresses: "
            f"{completed.stderr.strip() or 'no stderr'}"
        )
    try:
        return {str(k): str(v) for k, v in json.loads(completed.stdout).items()}
    except ValueError as exc:
        raise EvidenceUnreadable(
            f"the far-end observation emitted no readable JSON ({exc})"
        ) from exc


def _collect_probe_phase(args: argparse.Namespace) -> dict:
    """Run the collector's `probe` phase and return what it measured.

    Refuses rather than degrades. An unparseable or absent probe document would
    otherwise leave `evidence["probes"]` empty, every item would fail for a
    reason that looks like an exposure defect, and the real cause — that the
    collection never ran — would be invisible in the receipt.
    """
    script = (
        pathlib.Path(__file__).resolve().parent
        / "exposure-rehearsal"
        / "collect_probe_evidence.sh"
    )
    argv = [str(script), "probe", args.probe_host, args.target_address]
    completed = subprocess.run(
        argv, capture_output=True, text=True, timeout=args.timeout, check=False
    )
    if completed.returncode != 0:
        raise ProbeRefused(
            # No argv here: it carries the private vantage and target.
            "the probe phase refused: " f"{completed.stderr.strip() or 'no stderr'}"
        )
    try:
        return json.loads(completed.stdout)
    except ValueError as exc:
        raise EvidenceUnreadable(
            f"the probe phase emitted no readable JSON ({exc}). An unmeasured "
            "probe is not a passing one"
        ) from exc


def judge_proxy_recreation(
    before: Sequence[ObservedProxy], after: Sequence[ObservedProxy]
) -> tuple[RequirementStatus, str]:
    """Gate item 5 — "the `docker-proxy` PID is NEW" — as a pure decision.

    A surviving pid means the container was never recreated, so the apply
    proved nothing about the binding: the socket that answered afterwards is
    the same socket that answered before, and a wrong port mapping would look
    exactly as healthy.

    Extracted from :func:`run` so it can be exercised without a leased host, an
    SSH identity or a qualified vantage. That is not tidiness. This item was
    DEAD until recently — `ObservedProxy` discarded the pid entirely, so it
    could only ever be closed by a human reading `ps` — and the capture was
    fixed without the decision built on it ever being observed working. Lane 3
    cannot currently run (no issuer, no registered runner), so a unit test is
    the only thing that can establish this gate bites at all.

    Four outcomes, and the first is the one that is easy to get wrong:

    - a listing with NO pid column is ``BLOCKED``, never a pass. Comparing
      `None` against `None` and calling the result "new" is how a check reports
      success for having measured nothing;
    - no proxy at all is a failure — there is nothing publishing the port;
    - any surviving pid is a failure, named;
    - otherwise every pid is new, and the detail records both sets so the
      receipt shows what was compared rather than asserting a conclusion.
    """
    unknown = [proxy for proxy in after if proxy.pid is None]
    before_pids = {proxy.pid for proxy in before if proxy.pid is not None}
    after_pids = {proxy.pid for proxy in after if proxy.pid is not None}
    survivors = sorted(before_pids & after_pids)

    if unknown:
        return BLOCKED, (
            f"{len(unknown)} docker-proxy line(s) carried no pid, so 'the pid is "
            "new' cannot be established from this listing"
        )
    if not after_pids:
        return FAILED, "no docker-proxy process was observed"
    if survivors:
        return FAILED, (
            f"docker-proxy pid(s) {survivors} SURVIVED the apply — the container "
            "was not recreated, so the apply proved nothing about the binding"
        )
    return PASSED, (
        f"every docker-proxy pid is new ({sorted(after_pids)}); none survived "
        f"from the snapshot ({sorted(before_pids)})"
    )


# ─────────────────────────────────────────────────────────────────────────────
# The terminal record
#
# `HostLeaseRelease.v1` is Foundation's schema and this is its only writer.
# Nothing anywhere wrote one before, so `load_lease` refused to BEGIN without a
# record while the END of every run was an inference: a process was gone and a
# timestamp had passed. The lane it matters to is destruction — `expired_held`
# exists precisely so a crashed run's timeout cannot authorise a wipe — and that
# shapes every rule below.
#
# ## Absence means HELD
#
# So the write happens on a TYPED terminal outcome and on nothing else. There is
# no `except Exception` around it: a refusal this lane can name produces a
# refusal-release, and a crash — SIGKILL, the runner dying, a bug with no member
# in the closed vocabulary — produces no record and leaves the lease held. Those
# two must not collapse, because the collapse is how a killed run comes to
# authorise a destroy.
#
# ## A cleanup failure may not rewrite a recorded verdict
#
# `withdraw_foreign_rules` and `disarm_apply_failure` run after the verdict is
# recorded and ignore their failures deliberately, so their outcomes existed and
# were discarded. They are captured here — through the runner the effects
# already call, so nothing in `lane3_provocation` or the provider changes — and
# a failure among them lands in `cleanup`, never in the receipt.
# ─────────────────────────────────────────────────────────────────────────────

#: The OIDC audience the releasing principal is minted for. A knob with a
#: documented default rather than a literal, like every other env-specific value.
DEFAULT_PRINCIPAL_AUDIENCE: Final = "dotmac-lane3-release"

#: Worst-wins, for combining several acts into the schema's single field.
#: `NOT_ATTEMPTED` outranks `PURGED` on purpose: an act that never ran must not
#: be summarised as one that succeeded, and the schema calls `NOT_ATTEMPTED`
#: "a loud one for a run that should have".
_CLEANUP_RANK: Final[tuple[CleanupDisposition, ...]] = (
    CleanupDisposition.PURGED,
    CleanupDisposition.RETAINED_FOR_INSPECTION,
    CleanupDisposition.NOT_ATTEMPTED,
    CleanupDisposition.OUTCOME_UNKNOWN,
    CleanupDisposition.FAILED,
)

#: Proposed in this order; the TYPE decides which survives. The two constraints
#: — what the refusal permits and what the cleanup outcome permits — are
#: composed by intersection inside `HostLeaseReleaseV1`, and asking there rather
#: than re-deriving the tables here is what keeps one owner for the rule. A
#: second copy would drift, and the direction it drifts is always permissive.
_CLOSURE_PREFERENCE: Final[tuple[HostClosure, ...]] = (
    HostClosure.REUSABLE,
    HostClosure.INSPECTION_REQUIRED,
    HostClosure.DESTROY_ONLY,
)


class PrincipalUnprovable(Exception):
    """The authenticated workload could not be proven, so nothing is released.

    Deliberately NOT a `DeploymentFoundationError`: it must never be mistaken
    for one of this lane's own refusals and classified as one.
    """


class ReleaseNotWritable(Exception):
    """A truthful release cannot be built or stored, so none is written."""


@dataclasses.dataclass(frozen=True, slots=True)
class Captured:
    """One command a cleanup act issued, and what it answered."""

    argv: tuple[str, ...]
    exit_code: int
    output: str

    @property
    def ok(self) -> bool:
        return self.exit_code == 0

    def as_document(self) -> dict[str, object]:
        return {
            "command": shlex.join(self.argv),
            "exit_code": self.exit_code,
            "output": self.output,
        }


@dataclasses.dataclass(frozen=True, slots=True)
class CleanupAct:
    """What became of ONE thing the lease created."""

    name: str
    disposition: CleanupDisposition
    detail: str
    commands: tuple[Captured, ...] = ()

    def as_document(self) -> dict[str, object]:
        return {
            "act": self.name,
            "disposition": self.disposition.value,
            "detail": self.detail,
            "commands": [c.as_document() for c in self.commands],
        }


class CapturingRunner:
    """The controller runner, with a window that keeps what a cleanup discarded.

    `_delete_owned` passes `allow_failure=True` and `withdraw_foreign_rules` is
    best-effort by design, so both of them throw their results away. Wrapping
    the runner both of them ultimately call is what lets this lane see those
    results without changing either — and without a second SSH seam, which would
    be a second writer to the host.
    """

    def __init__(self, inner: Callable[..., CommandResult]) -> None:
        self._inner = inner
        self._window: list[Captured] | None = None

    @contextlib.contextmanager
    def watching(self) -> Iterator[list[Captured]]:
        previous: list[Captured] | None = self._window
        window: list[Captured] = []
        self._window = window
        try:
            yield window
        finally:
            self._window = previous

    def __call__(
        self,
        argv: Sequence[str],
        *,
        timeout: int = 60,
        env: dict[str, str] | None = None,
        capture: bool = True,
    ) -> CommandResult:
        result = self._inner(list(argv), timeout=timeout, env=env, capture=capture)
        if self._window is not None:
            self._window.append(
                Captured(
                    argv=tuple(str(a) for a in argv),
                    exit_code=result.exit_code,
                    output=(result.stderr or result.stdout or "").strip()[:200],
                )
            )
        return result


def disposition_of(name: str, observed: Sequence[Captured]) -> CleanupAct:
    """Read a completed act's outcome off the commands it actually issued.

    Three answers, and the third is the one that is easy to lose. An act that
    ran and issued nothing observable is `outcome_unknown`, never `purged` and
    never `not_attempted`: "we tried and do not know" is a different fact from
    both, and the borrowed answer is always the one that looks safer.
    """
    failures = [c for c in observed if not c.ok]
    if failures:
        return CleanupAct(
            name,
            CleanupDisposition.FAILED,
            f"{len(failures)} of {len(observed)} command(s) failed; something "
            f"the lease created is still there: {shlex.join(failures[0].argv)} "
            f"-> {failures[0].exit_code} {failures[0].output}",
            tuple(observed),
        )
    if not observed:
        return CleanupAct(
            name,
            CleanupDisposition.OUTCOME_UNKNOWN,
            "the act ran and issued no observable command, so nothing certifies "
            "what became of what it was to remove",
            (),
        )
    return CleanupAct(
        name,
        CleanupDisposition.PURGED,
        f"{len(observed)} command(s), all successful",
        tuple(observed),
    )


def attempt_cleanup(
    name: str, controller: CapturingRunner, act: Callable[[], None]
) -> CleanupAct:
    """Run one cleanup act and record its outcome without letting it escape.

    The verdict is already in the receipt by the time this runs. A cleanup
    failure is a fact about the HOST, and it belongs in `cleanup` and in the
    closure the host is released into — not in an item's status.
    """
    with controller.watching() as observed:
        try:
            act()
        except DeploymentFoundationError as exc:
            return CleanupAct(
                name,
                CleanupDisposition.FAILED,
                f"the act refused after {len(observed)} command(s): {exc}"[:400],
                tuple(observed),
            )
        except Exception as exc:
            return CleanupAct(
                name,
                CleanupDisposition.OUTCOME_UNKNOWN,
                f"the act raised {type(exc).__name__} after {len(observed)} "
                f"command(s), so whether it finished is not known: {exc}"[:400],
                tuple(observed),
            )
    return disposition_of(name, observed)


@dataclasses.dataclass
class TerminalContext:
    """Everything a terminal record binds, accumulated as the run establishes it.

    Every field starts at the value that claims nothing. A refusal at the first
    line therefore produces either a truthful record or none, never a confident
    one built from defaults.
    """

    lease: HostLease | None = None
    #: The controller key, PARSED. Held here rather than re-read off `args` at
    #: the end, for the same reason the lease is: the release names what this run
    #: actually mutated the host with, and a value that could not be established
    #: as a fingerprint never gets that far — `run` parses it before it reads the
    #: descriptor, so every later refusal already has it.
    controller_identity: ControllerSshFingerprintV1 | None = None
    #: A mutation was ATTEMPTED. Not "succeeded" — the attempt is what makes
    #: `precondition_unfit`'s "the host was never touched" false, which is the
    #: one thing `classify_refusal` still consults it for: a precondition refusal
    #: arriving past this point degrades to `host_state_uncertified` rather than
    #: keeping a member that asserts an untouched machine.
    host_mutated: bool = False
    #: The inert rule was offered to the chain, so a disarm has something to do
    #: even if the arming call itself failed part way.
    arm_attempted: bool = False
    vm_installation_id: str = ""
    receipt_digest: str = ""
    #: The vantage topology this run bound, VALUE-FREE: record path, KV version,
    #: `probe_vantage_ref`, the parser's counts and the Fleet `host_id`. None
    #: until the record is read and bound, so a refusal before that claims none.
    vantage_topology: dict[str, object] | None = None
    #: Private Executor-boundary exposure records for a later evidence join.
    #: The sink exists before execution so a terminal path can still read it;
    #: the runner's own snapshot and cleanup calls do not write here.
    exposure_calls: list[ExposureCallRecord] = dataclasses.field(
        default_factory=list, repr=False
    )
    acts: list[CleanupAct] = dataclasses.field(default_factory=list)
    notes: list[str] = dataclasses.field(default_factory=list)

    @property
    def lease_in_hand(self) -> bool:
        """An EXACT, live `HostLease.v2` covering THIS authorization run was taken.

        Derived from `lease` rather than tracked as its own flag, and the
        derivation is only sound because of where `run` assigns it: `load_lease`
        refuses a missing record, a non-V2 record and an unparseable one, and
        `covers` refuses an expired window or a foreign authorization run —
        BOTH before `ctx.lease` is set. So this is false for every case the
        ruling groups under "no exact V2 lease acquired", and there is no state
        in which a rejected lease is held here.

        Without it there is nothing to discharge, so `classify_refusal` names no
        member and no release is written. A separate boolean set beside the
        assignment would be a second answer to the same question, free to drift.
        """
        return self.lease is not None

    def record_cleanup(self, act: CleanupAct) -> None:
        self.acts.append(act)

    def cleanup_disposition(self) -> CleanupDisposition:
        if not self.acts:
            return CleanupDisposition.NOT_ATTEMPTED
        return max((a.disposition for a in self.acts), key=_CLEANUP_RANK.index)


def _decode_workload_claims(token: str) -> dict[str, object]:
    """The claims a workload identity token carries.

    The signature is NOT verified here and this is the limit of what the record
    establishes: the token was minted by the request endpoint the Actions
    runtime injected, using the request secret it injected with it. That is why
    the endpoint is read from the environment and never accepted as an argument
    — a subject handed in on a command line is exactly what `released_by` may
    not be.
    """
    parts = token.split(".")
    if len(parts) != 3:
        raise PrincipalUnprovable(
            "the workload identity token is not a three-part JWT, so no subject "
            "can be read from it"
        )
    payload = parts[1]
    try:
        raw = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        claims = json.loads(raw.decode("utf-8"))
    except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
        raise PrincipalUnprovable(
            f"the workload identity token's claims could not be read ({exc})"
        ) from exc
    if not isinstance(claims, dict):
        raise PrincipalUnprovable("the workload identity token carries no claims")
    return claims


def prove_principal(*, audience: str, timeout: int) -> tuple[ReleasingPrincipal, str]:
    """The authenticated workload, and the run it is bound to, from ONE token.

    Both come out of the same signed document on purpose. `released_by` must be
    bound to the run that produced it, and deriving the subject from one source
    and the run id from another (`GITHUB_RUN_ID`, say) would let a mismatched
    pair look like a derivation.

    Never the CLI, never a display name, and never the controller/SSH key
    fingerprint — that key mutated the host and is retained as its own separate
    evidence. If this cannot be proven the caller writes nothing and the lease
    stays held, which is the designed outcome and not an error to route around.
    """
    url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL", "").strip()
    request_token = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "").strip()
    if not url or not request_token:
        raise PrincipalUnprovable(
            "no workload identity endpoint is present in this environment "
            "(ACTIONS_ID_TOKEN_REQUEST_URL / _TOKEN are injected by the runtime, "
            "and the job must request `id-token: write`). Without it the "
            "releasing principal cannot be proven, so nothing is released"
        )
    if not url.lower().startswith("https://"):
        raise PrincipalUnprovable(
            f"the workload identity endpoint {url!r} is not https, and a "
            "principal is not read off a plaintext channel"
        )
    endpoint = f"{url}&audience={urllib.parse.quote(audience)}"
    request = urllib.request.Request(  # noqa: S310 - scheme checked immediately above
        endpoint, headers={"Authorization": f"Bearer {request_token}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            body = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise PrincipalUnprovable(
            f"the workload identity endpoint did not answer ({exc})"
        ) from exc
    token = str((body or {}).get("value", "")) if isinstance(body, dict) else ""
    if not token:
        raise PrincipalUnprovable("the workload identity endpoint returned no token")
    claims = _decode_workload_claims(token)
    subject = str(claims.get("sub", "")).strip()
    repository = str(claims.get("repository", "")).strip()
    run_id = str(claims.get("run_id", "")).strip()
    attempt = str(claims.get("run_attempt", "")).strip()
    if not subject:
        raise PrincipalUnprovable("the workload identity token names no subject")
    if not repository or not run_id:
        raise PrincipalUnprovable(
            "the workload identity token names no repository/run, so the "
            "principal cannot be bound to the run that produced it"
        )
    rehearsal_run_id = f"github-actions:{repository}:{run_id}"
    if attempt:
        rehearsal_run_id = f"{rehearsal_run_id}:{attempt}"
    try:
        principal = ReleasingPrincipal(
            kind="github_actions_workload",
            subject=subject,
            run_binding=rehearsal_run_id,
        )
    except SpecError as exc:
        raise PrincipalUnprovable(
            f"the proven subject {subject!r} is not a shape "
            f"`ReleasingPrincipal` accepts ({exc})"
        ) from exc
    return principal, rehearsal_run_id


def build_release(
    ctx: TerminalContext, args: argparse.Namespace, outcome: TerminalOutcome
) -> HostLeaseReleaseV1:
    """Assemble the record, or refuse and leave the lease held."""
    lease = ctx.lease
    if lease is None:
        raise ReleaseNotWritable(
            "no lease was in hand when the run ended, so there is nothing to "
            "release and no digest to name it by"
        )
    principal, rehearsal_run_id = prove_principal(
        audience=args.principal_audience, timeout=args.timeout
    )
    if principal.subject != str(lease.workload_principal):
        raise ReleaseNotWritable(
            f"the proven principal {principal.subject!r} is not the workload "
            f"{lease.workload_principal!r} this lease was issued to. Writing it "
            "anyway would make the host read as RELEASED while the destroy gate "
            "refuses it as foreign — the worst of both answers"
        )
    controller_identity = ctx.controller_identity
    if controller_identity is None:
        raise ReleaseNotWritable(
            "the controller identity was never established as a key "
            "fingerprint, so nothing can record what mutated the host"
        )
    # Compared as DECODED DIGESTS. A well-formed fingerprint of the WRONG key is
    # refused HERE as well as at the destroy gate: parsing proves shape, and
    # this is where identity is proven on the writing side.
    if controller_identity != lease.controller_identity_fingerprint:
        raise ReleaseNotWritable(
            f"the host was mutated with {controller_identity} and the "
            f"lease names {lease.controller_identity_fingerprint}. Same "
            "reason: a record the destroy gate refuses as foreign would still "
            "flip this host's standing to RELEASED"
        )
    cleanup = ctx.cleanup_disposition()
    common = {
        "lease_digest": lease_digest(lease),
        "vm_slot": args.vm_slot,
        "vm_installation_id": ctx.vm_installation_id,
        "candidate_version": args.candidate_version,
        # TWO revisions, from TWO arguments. `candidate_source_revision` used to
        # be `source_revision` fed `args.foundation_revision` — so a record whose
        # own documentation says it names WHICH ARTIFACT RAN actually named which
        # RUNNER ran, and a destroyer reading it would have attributed the bytes
        # to the wrong commit. The publication revision is deliberately not here:
        # this runner cannot observe which commit will later publish.
        "candidate_source_revision": args.candidate_source_revision,
        "runner_revision": args.foundation_revision,
        "authorization_run_id": args.authorization_run,
        "rehearsal_run_id": rehearsal_run_id,
        "outcome": outcome,
        "released_at": datetime.now(UTC).isoformat(),
        "released_by": principal,
        "controller_identity_fingerprint": controller_identity,
        "cleanup": cleanup,
    }
    # Every field EXCEPT the closure, checked once against the pole every
    # constrained set contains. Without this probe a malformed `vm_slot` would
    # come back as "no closure was permitted", which is a true sentence about
    # the wrong thing.
    try:
        HostLeaseReleaseV1(closure=HostClosure.DESTROY_ONLY, **common)
    except SpecError as exc:
        raise ReleaseNotWritable(f"the release does not construct: {exc}") from exc
    rejected: list[str] = []
    for closure in _CLOSURE_PREFERENCE:
        try:
            return HostLeaseReleaseV1(closure=closure, **common)
        except SpecError as exc:
            rejected.append(f"{closure.value} ({exc})")
    raise ReleaseNotWritable(
        "no closure was permitted for this release: " + "; ".join(rejected)
    )


def record_terminal(
    ctx: TerminalContext,
    args: argparse.Namespace,
    outcome: TerminalOutcome | None,
) -> str:
    """Write the terminal record, and the evidence of the attempt either way.

    ``outcome`` is ``None`` when the run ended on a refusal with no member in
    the closed vocabulary. That is not a receipt and not a refusal this lane can
    name, so no release is written and the lease stays held — but the ATTEMPT is
    still recorded, because a run that leaves nothing behind is
    indistinguishable from one that never happened.

    Never raises. A record that failed to be written must not become a second,
    different verdict on top of the one already reached.
    """
    digest = ""
    written = ""
    try:
        if outcome is None:
            raise ReleaseNotWritable(
                "the refusal has no member in the closed terminal vocabulary"
            )
        release = build_release(ctx, args, outcome)
    except (ReleaseNotWritable, PrincipalUnprovable) as exc:
        ctx.notes.append(f"NO RELEASE WRITTEN: {exc}")
    else:
        try:
            # `lease.py` owns this store — it owns `load_lease` and derives the
            # release path beside it — so the record goes in through the
            # package's writer rather than one of this runner's own. A second
            # publisher would be two answers to "how does a release reach the
            # store", and the destroy gate would then be reading whichever
            # answer happened to run.
            #
            # `PreconditionFailed` is caught BY NAME because `write_release`
            # documents it as its contract: the `FileExistsError` from the
            # atomic publish is a store primitive's signal, and the meaning of a
            # duplicate release belongs to the module that owns releases. A
            # handler that caught only `OSError` would let it escape a function
            # that promises never to raise — and on the receipt path it would
            # unwind into `main`, be classified as unnameable, and report a
            # green rehearsal as a refusal.
            stored = write_release(
                release, target=args.target, directory=args.lease_dir
            )
        except (PreconditionFailed, ReleaseNotWritable, OSError) as exc:
            ctx.notes.append(f"NO RELEASE WRITTEN: {exc}")
        else:
            digest, written = release.digest(), str(stored)
            ctx.notes.append(f"released {written} ({digest})")
            # The store is the ledger; this is a COPY of what it holds, taken
            # after the write succeeded, so the `if: always()` artifact step has
            # something to upload from a workspace it can reach. Never a
            # parallel write path: if the store refused, there is nothing to
            # copy, and that absence is the correct outcome rather than a gap to
            # paper over.
            if args.release_out:
                try:
                    shutil.copyfile(stored, pathlib.Path(args.release_out))
                except OSError as exc:
                    ctx.notes.append(
                        f"the stored release could not be copied for upload: {exc}"
                    )

    # The PRIVATE exposure records leave memory only when the launcher
    # named a carrier for them, and only as the closed canonical document.
    # The terminal evidence below stays value-free: count and digest, so
    # a reader can bind the private bytes without the sidecar holding
    # host rules of its own. A serialization refusal is noted, never a
    # second verdict on the run.
    exposure_calls_written = ""
    exposure_calls_digest_value = ""
    exposure_calls_out = getattr(args, "exposure_calls_out", "")
    if exposure_calls_out:
        try:
            calls_out = pathlib.Path(exposure_calls_out)
            calls_out.parent.mkdir(parents=True, exist_ok=True)
            calls_partial = calls_out.parent / (
                f".{calls_out.name}.{os.getpid()}.partial"
            )
            calls_partial.write_bytes(serialize_exposure_calls(ctx.exposure_calls))
            os.replace(calls_partial, calls_out)
        except (ExposureEvidenceRefused, OSError) as exc:
            ctx.notes.append(f"exposure calls not written: {exc}")
        else:
            exposure_calls_written = str(calls_out)
            ctx.notes.append(
                f"exposure calls written {exposure_calls_written} "
                f"({len(ctx.exposure_calls)} records)"
            )
    try:
        exposure_calls_digest_value = exposure_calls_digest(ctx.exposure_calls)
    except ExposureEvidenceRefused as exc:
        ctx.notes.append(f"exposure calls do not serialize: {exc}")

    evidence = {
        "document": "lane3-terminal-evidence",
        "version": 1,
        "exposure_calls": {
            "count": len(ctx.exposure_calls),
            "digest": exposure_calls_digest_value,
            "path": exposure_calls_written,
        },
        "target": str(args.target),
        "vantage_topology": ctx.vantage_topology,
        "authorization_run_id": str(args.authorization_run),
        # THREE revisions, named separately, on the record this run leaves
        # behind. The release revision is not this run's to state -- it belongs
        # to whichever release run later reads the receipt -- so the two this
        # run can establish are stated, and the third is bound at the gate that
        # holds it, through the artifact digest below.
        "runner_revision": str(args.foundation_revision),
        "candidate_source_revision": str(args.candidate_source_revision),
        "candidate_artifact_digest": str(args.foundation_artifact),
        "outcome": (
            outcome.as_document()
            if outcome is not None
            else {"receipt_digest": "", "refusal": ""}
        ),
        # BOTH facts the classifier answers on, so a reader of this sidecar can
        # tell the three terminal cases apart without re-deriving them from the
        # notes. An absent refusal with `lease_in_hand: false` is "no exact V2
        # lease was ever taken"; with `lease_in_hand: true` it is a release that
        # could be named and could not be written, and the notes say why.
        "lease_in_hand": ctx.lease_in_hand,
        "host_mutation_attempted": ctx.host_mutated,
        "cleanup": ctx.cleanup_disposition().value,
        "cleanup_acts": [act.as_document() for act in ctx.acts],
        "release_digest": digest,
        "release_path": written,
        "notes": list(ctx.notes),
    }
    try:
        out = pathlib.Path(args.terminal_evidence_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        partial = out.parent / f".{out.name}.{os.getpid()}.partial"
        partial.write_text(
            json.dumps(evidence, sort_keys=True, indent=2) + "\n", encoding="utf-8"
        )
        os.replace(partial, out)
    except OSError as exc:
        print(f"terminal evidence not written: {exc}", file=sys.stderr)
    for note in ctx.notes:
        print(note, file=sys.stderr)
    print(f"lease_release={digest or 'NOT WRITTEN — the lease stays HELD'}")
    return digest


def inside_probe_harness() -> pathlib.Path:
    """The inside-vantage probe script, named in ONE place.

    Two callers now ask for it — the probe itself, and the precondition check
    that runs long before it — and a second literal path would be a second
    answer to "which harness is this run about".
    """
    return (
        pathlib.Path(__file__).resolve().parent
        / "exposure-rehearsal"
        / "probe_inside_vantage.sh"
    )


def require_inside_probe_harness(
    args: argparse.Namespace, *, target_v6: str, port: int
) -> None:
    """Ask, BEFORE the host is touched, whether the inside probe can be invoked.

    `probe_inside_vantage.sh` wraps its `ssh` in `|| true` and its `case` falls
    through to `unknown`, so every way the vantage can be unavailable is
    reported as DATA. It exits non-zero only on its `${...:?}` guards: a missing
    positional argument, or `LANE3_JUMP_KEY` unset. Those are facts about the
    INVOCATION, decidable here, with the host untouched — which is the state
    `precondition_unfit` claims and the state the run is actually in at this
    point.

    Note that the script reads `LANE3_JUMP_KEY` from the AMBIENT environment
    rather than from `--inside-jump-key`, which is the runner's separate
    argument for `observe_far_end.sh`. The environment variable is checked here
    because it is the one the script actually reads.
    """
    script = inside_probe_harness()
    if not script.is_file():
        raise PreconditionUnfit(
            f"the inside-vantage probe harness is not at {script}. Items 12 and "
            "16 have no measurement without it"
        )
    if not os.access(script, os.X_OK):
        raise PreconditionUnfit(
            f"the inside-vantage probe harness at {script} is not executable"
        )
    missing = [
        name
        for name, value in (
            ("--inside-vantage", args.inside_vantage),
            ("the topology target address", args.target_address),
            ("the vantage's `target_v6`", target_v6),
        )
        if not str(value).strip()
    ]
    if missing:
        raise PreconditionUnfit(
            f"the inside-vantage probe would be invoked with empty {missing}, "
            "which its usage guards refuse"
        )
    if port <= 0:
        raise PreconditionUnfit(
            f"the descriptor's private port resolved to {port}, which the "
            "inside-vantage probe cannot be invoked with"
        )
    if not os.environ.get("LANE3_JUMP_KEY", "").strip():
        raise PreconditionUnfit(
            "`LANE3_JUMP_KEY` is unset, so the inside-vantage probe refuses "
            "before opening a single connection. Nothing is attempted and "
            "nothing is measured; the repair is configuring the jump identity, "
            "never inspecting the target"
        )


def read_installation_id(controller: CapturingRunner) -> str:
    """The guest's machine-id, or `""` — a STATED "not recorded".

    An observation, taken while the controller channel is known good, so a
    release can bind the INSTALLATION as well as the slot: a slot re-provisioned
    between release and destroy is the one case the slot alone cannot catch. A
    value that could not be read is stated as absent rather than invented.
    """
    try:
        result = controller(["cat", "/etc/machine-id"], timeout=30)
    except Exception:
        return ""
    if not result.ok:
        return ""
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    return lines[0] if lines else ""


def run_cleanup(
    ctx: TerminalContext,
    controller: CapturingRunner,
    effects: ComposeHostExposureEffects,
    seeded: Sequence[SeededRule],
) -> None:
    """Undo what the provocation created, recording each act SEPARATELY.

    Separately because they are separate facts about the host: the inert IPv6
    rule and each family's foreign seed fail independently, and one combined
    answer would let a failure hide behind two successes. `HostLeaseRelease.v1`
    carries a single `cleanup` field, so they are combined worst-wins for it and
    kept per act in the terminal evidence written beside it.
    """
    if ctx.arm_attempted:
        ctx.record_cleanup(
            attempt_cleanup(
                "provocation_disarm",
                controller,
                lambda: disarm_apply_failure(effects),
            )
        )
    else:
        ctx.record_cleanup(
            CleanupAct(
                "provocation_disarm",
                CleanupDisposition.NOT_ATTEMPTED,
                "no inert rule was ever offered to the chain, so there is "
                "nothing to take back out",
            )
        )
    for rule in reversed(tuple(seeded)):
        ctx.record_cleanup(
            attempt_cleanup(
                f"foreign_rule_withdrawal:{rule.family}",
                controller,
                functools.partial(withdraw_foreign_rules, controller, (rule,)),
            )
        )
    if not seeded:
        ctx.record_cleanup(
            CleanupAct(
                "foreign_rule_withdrawal",
                CleanupDisposition.NOT_ATTEMPTED,
                "no foreign seed survived to be withdrawn",
            )
        )


def run(
    args: argparse.Namespace,
    ctx: TerminalContext,
    *,
    topology_src: topology_source.TopologySource | None = None,
) -> int:
    started = datetime.now(UTC).isoformat()
    results = Results()

    # FIRST, before the descriptor is even opened. `--controller-identity` is an
    # OpenSSH fingerprint — `SHA256:` and 43 characters of base64, as
    # `ssh-keygen -lf` emits — and whether the value IS one is decidable from the
    # argument alone. Asking here means a malformed identity refuses as
    # `precondition_unfit` with the host genuinely untouched, and means every
    # later refusal already holds the parsed value, so a run that ends between
    # here and the first mutation can still write a truthful release.
    with refusal_of(PreconditionUnfit):
        controller_identity = ControllerSshFingerprintV1.parse(
            args.controller_identity, field="--controller-identity"
        )
    ctx.controller_identity = controller_identity

    # The SECOND and THIRD revisions this run binds, asked in the same place and
    # for the same reason: both are decidable from the arguments alone, so a
    # malformed one refuses with the host genuinely untouched.
    #
    # They are kept as separate values on purpose. `--foundation-revision` is
    # the commit whose RUNNER is executing, and it is what the receipt records
    # and publication compares; `--candidate-source-revision` is the commit the
    # ARTIFACT was built from, read from the committed CandidateArtifact.v1.
    # They agree on a run that rehearses a candidate built from the same commit
    # and they do not have to — `foundation-candidate.yml` exists precisely
    # because the candidate must be buildable BEFORE the commit that rehearses
    # it. One variable serving both would make that difference unrepresentable,
    # and unrepresentable is how it stops being noticed.
    with refusal_of(PreconditionUnfit):
        require_commit(args.foundation_revision, field="--foundation-revision")
        require_commit(
            args.candidate_source_revision, field="--candidate-source-revision"
        )

    # The FOURTH binding, and the last one decidable without the host: which
    # Actions run this is. `RehearsalReceipt.v2` names it, and the oracle
    # refuses a receipt whose run is not the one it selected
    # (`require_execution_run`). Asked here, a run outside the pinned execution
    # surface, an unadmitted topology, or an API record that contradicts this
    # job's runtime refuses before the descriptor is opened, so no receipt that
    # could never be accepted is produced and the host is genuinely untouched.
    with receipt_v2_refusals(refused_as=PreconditionUnfit):
        topology = load_topology(pathlib.Path(args.topology))
        if not args.api_run:
            raise receipt_v2.ReceiptRefused(
                "no --api-run: the launcher passes the run as the Actions API "
                "reports it, and a run without that second witness cannot be "
                "bound"
            )
        execution_run = receipt_v2.execution_run_from_environment(
            os.environ, topology=topology
        )
        receipt_v2.require_api_agreement(
            receipt_v2.load_api_run(pathlib.Path(args.api_run)),
            environ=os.environ,
            binding=execution_run,
            topology=topology,
        )

    # The FIFTH binding: the private vantage topology, read ONLY through the
    # injected seam (`lane3_topology_source`). Never a repository variable,
    # dispatch input or file. Read before the descriptor and before any host
    # contact, so a missing reader is UNANSWERABLE and a malformed record or an
    # unbindable host is `precondition_unfit` with the host untouched. The
    # script resolved the same record for its own pre-runner steps; a different
    # KV version here is a different topology and refuses.
    source = (
        topology_src if topology_src is not None else topology_source.default_source()
    )
    with vantage_topology_refusals(refused_as=PreconditionUnfit):
        bound = topology_source.bind(
            source.read(),
            host_id=args.host_id,
            expected_version=args.topology_version or None,
        )
    install_bound_topology(args, ctx, bound)

    descriptor = pathlib.Path(args.descriptor)
    fixture_bytes = descriptor.read_bytes()
    spec = ProductDeploymentSpec.loads(
        fixture_bytes.decode("utf-8"), source=str(descriptor)
    )
    descriptor_digest = spec.to_canonical_document().sha256_digest()

    # Resolve installation-fixed trust once and hold the exact Control pair.
    # This context is not a grant. Read-only role prestate and V3 authorization
    # precede the lease, as decided by the owner; only execution takes the lock.
    # Remote targets require the trusted factory, never local-effects fallback.
    with receipt_v2_refusals(refused_as=PreconditionUnfit):
        prepared = prepare_authorization(
            authorization_document=args.authorization_document,
            require_build_effects=True,
        )
    bindings = prepared.bindings

    # ── the external vantage, qualified BEFORE its refusals are believed ────
    # Protected public recipient/tool enrollment is checked before any host
    # contact, lease acquisition or mutation. No private decryption key is used.
    with receipt_v2_refusals(refused_as=PreconditionUnfit):
        encryption = evidence_finalization.prepare_encryption()
    probe_bytes, evidence = _capture_probe_evidence(pathlib.Path(args.probe_evidence))
    _qualify(evidence)

    # ── pure invocation preconditions, before read-only host observation ───
    #
    # `private_port`, `inside_source_set` and the inside-probe harness used to
    # be reached only after `transaction.run()` had applied the compose stack
    # and rewritten both filter chains. All three refuse with
    # `precondition_unfit`, whose recorded meaning is "nothing attempted,
    # nothing mutated ... the repair is fixing an input, never inspecting a
    # machine". Asked where they used to be asked, that sentence was FALSE about
    # the machine, and a release carrying it would have told a destroyer the
    # host was untouched when it was not.
    #
    # They are pure questions about the descriptor and the invocation, so asking
    # them here changes nothing for a fit input and makes the answer true for an
    # unfit one.
    with refusal_of(PreconditionUnfit):
        private = private_port(spec)
        accepted_source_set = inside_source_set(spec)
        target_v6 = str(
            (evidence.get("vantage") or {}).get("target_v6", args.target_address)
        )
        require_inside_probe_harness(args, target_v6=target_v6, port=private)

    # Read-only role observation is permitted before authority/lease. Retain
    # this exact effects instance and DeploymentPlan: Executor later rechecks
    # the frozen prestate under the product lock before any mutation.
    with (
        receipt_v2_refusals(refused_as=PreconditionUnfit),
        refusal_of(PreconditionUnfit),
    ):
        base_plan, deployment_plan, deployment_effects = receipt_v2.build_base_plan(
            spec,
            target=args.target,
            deploy_dir=args.deploy_dir,
            bindings=bindings,
        )
        execution_plan = receipt_v2.acquire_execution_plan(
            base_plan, bindings=bindings, spec=spec
        )
        with vantage_topology_refusals(refused_as=PreconditionUnfit):
            if execution_plan.host_id != bound.host_id:
                raise topology_source.TopologyBindingRefused("host_id")
        grant = establish_authorization(
            descriptor_digest=descriptor_digest,
            target=args.target,
            authorization_document=None,
            execution_plan=execution_plan,
            prepared=prepared,
        )
        if execution_plan.controller_ssh_fingerprint != str(controller_identity):
            raise PreconditionUnfit("the authorized plan does not name the controller")
        # The plan carries the descriptor-derived exposure families. If the
        # descriptor derives none, refuse before taking a lease or deploying a
        # partial rehearsal. No exposure success can be inferred from ordinary
        # deployment; no rules are seeded.
        if not execution_plan.exposure_reconciliations:
            raise PreconditionUnfit(
                "Lane 3 exposure rehearsal is blocked: the trusted plan has "
                "no exposure reconciliations; no deployment or provocation ran"
            )

    # Full authorization precedes acquiring the exact controller-bound lease.
    lease = load_lease(args.target, directory=args.lease_dir)
    lease.covers(now=datetime.now(UTC), authorization_run_id=args.authorization_run)
    if controller_identity != lease.controller_identity_fingerprint:
        raise PreconditionUnfit("the controller identity does not match the held lease")
    # Release only the held record, never whichever record is present later.
    ctx.lease = lease
    # These host/run/controller checks do not prove spec.product is covered by
    # the lease project prefix; that remains a CP operational admission duty.

    # One caller-held product lock covers exposure prestate, the sole public
    # Executor and poststate characterization. It is passed through unchanged.
    with deployment_lock(
        spec.product,
        label=f"lane3 rehearsal {deployment_plan.image_digest}",
        directory=args.lock_dir,
    ) as held:
        held.require_held(product=spec.product)
        # ONE seam onto the host, wrapped so that what a best-effort cleanup throws
        # away is still seen. A second `_ssh_runner` would be a second writer.
        controller = CapturingRunner(
            _ssh_runner(args.target_address, args.controller_key)
        )
        effects = ComposeHostExposureEffects(
            spec,
            deploy_dir=args.deploy_dir,
            runner=controller,
            timeout_seconds=args.timeout,
        )
        # Only the object handed to the Executor is recorded. The raw effects
        # retain the runner's pre-change snapshot and cleanup paths, so those
        # observations cannot be mistaken for the transaction's boundaries.
        executor_exposure = RecordingExposureEffects(effects, ctx.exposure_calls)
        ctx.vm_installation_id = read_installation_id(controller)

        # ── item 3, before anything mutates ─────────────────────────────────────
        refused = False
        try:
            refuse_non_recreating_apply(["restart"])
        except DeploymentFoundationError:
            refused = True
        results.record(
            "non_recreating_refused",
            PASSED if refused else FAILED,
            "`docker compose restart` refused by the real controller path"
            if refused
            else "a non-recreating apply was NOT refused",
            "refuse_non_recreating_apply(['restart'])",
        )

        # ── items 1, 2, 4, 5, 6, 10: the transaction itself ─────────────────────
        snapshot = effects.observe()
        results.record(
            "pre_change_snapshot",
            PASSED,
            f"{len(snapshot.sockets)} sockets, {len(snapshot.chains)} chains captured "
            "before mutation",
            "effects.observe() before any mutation",
        )

        bind_authorized_effects(deployment_effects, execution_plan)

        # Recheck the held lease and identity immediately before entering the
        # only mutating authority. Executor retains its own prestate drift guard.
        lease.covers(now=datetime.now(UTC), authorization_run_id=args.authorization_run)
        if (
            execution_plan.host_id != bound.host_id
            or execution_plan.host_id != args.target
            or execution_plan.controller_ssh_fingerprint != str(controller_identity)
            or controller_identity != lease.controller_identity_fingerprint
        ):
            raise SpecError(
                "the authorized plan does not name the leased host/controller"
            )
        held.require_held(product=spec.product)
        with receipt_v2_refusals(refused_as=SpecError):
            ctx.host_mutated = True
            execution_outcome = receipt_v2.execute_authorized_plan(
                execution_plan,
                grant,
                spec=spec,
                deployment_plan=deployment_plan,
                effects=deployment_effects,
                exposure_effects=executor_exposure,
                bindings=bindings,
                lock=held,
            )

        # ── item 4 is BLOCKED, and the block is the honest answer ───────────────
        #
        # This item drove `ExposureTransaction`, which no longer exists: applying a
        # product's exposure is now `Executor._reconcile_exposure`, performed from
        # `FoundationExecutionPlanV3.exposure_reconciliations` under an
        # `ExecutionGrant`. This workflow does not yet receive the trusted
        # CP-rendered V3 plan and exact Control V2 authorization-and-dispatch pair,
        # so `establish_authorization` refuses above before this phase is reached.
        #
        # The three things this must not do, in the order they were tempting:
        #
        # 1. Order the effects here. `effects.replace_rules` is right there and the
        #    sequence is twenty lines. Writing it would make this script the second
        #    executor that boundary 1 exists to remove, in a directory the package's
        #    own guard did not scan until this commit widened it.
        # 2. Mint a grant. Foundation must never self-authorize; this file's own
        #    docstring records the 2026-09-05 defect where dispatch TEXT was
        #    compared against a lease and no `ExecutionGrant` ever existed.
        # 3. Report `not_executed` or quietly drop the item. `blocked` is a distinct
        #    status precisely because "nothing ran it" and "a prerequisite is
        #    missing" send an operator in different directions, and
        #    `verify_publication` refuses on either — loudly, which is the point.
        #
        # CONSEQUENCE, stated here rather than discovered at the publication gate:
        # a Lane 3 receipt from this runner can no longer be all-`executed_passed`
        # while this holds, so it cannot satisfy `verify_publication`. Closing it
        # needs the trusted CP V3 provider composition, which is a cross-repository
        # dependency.
        #
        # A successful ordinary execution does not prove the rehearsal-specific
        # exposure assertions; this item remains blocked pending that proof.
        results.record(
            "apply_under_lock",
            BLOCKED,
            "the exposure apply moved to `Executor._reconcile_exposure`, driven "
            "from `FoundationExecutionPlanV3.exposure_reconciliations`. This lane "
            "has no trusted CP-rendered V3 plan and Control V2 pair, so no "
            "ExecutionGrant names this act. "
            "Foundation cannot mint one and this runner will not order the effects "
            "itself: either would rebuild the second executor boundary 1 removed",
            f"project={spec.product}",
        )

        observed = effects.observe()
        sockets = {(s.address, s.port) for s in observed.sockets}
        # S104 is about BINDING to all interfaces. This is the opposite: the
        # wildcard addresses are what the lane exists to prove ABSENT, so the
        # literal here is a refusal predicate rather than a bind.
        wildcards = ("0.0.0.0", "::", "*")  # noqa: S104
        wildcard = [p for a, p in sockets if a in wildcards]
        results.record(
            "socket_reobservation",
            PASSED if not wildcard else FAILED,
            f"{len(sockets)} sockets re-observed; wildcard binds: {wildcard or 'none'}",
            "ss -tlnp",
        )
        results.record(
            "none_emits_no_socket",
            PASSED if not any(p == 18444 for _a, p in sockets) else FAILED,
            'the exposure = "none" port emits no socket',
            "ss -tlnp",
        )
        proxy_status, proxy_detail = judge_proxy_recreation(
            snapshot.proxies, observed.proxies
        )
        results.record(
            "proxy_reobservation", proxy_status, proxy_detail, "ps -eo pid,args"
        )

        planned = build_firewall_plan(spec)
        landed = []
        for rule in planned:
            chain = observed.chain(rule.family, rule.chain)
            landed.append(bool(chain and chain.rules_for(rule.host_port)))
        terminal_drop = any(rule.action == "DROP" and rule.terminal for rule in planned)
        firewall_ok = bool(planned) and all(landed) and terminal_drop
        results.record(
            "firewall_reobservation",
            PASSED if firewall_ok else FAILED,
            f"{len(planned)} derived rules; landed={sum(landed)}/{len(planned)}; "
            f"terminal DROP={terminal_drop}",
            "iptables-save",
            "ip6tables-save",
        )

        v6_docker_user = observed.chain("ipv6", "DOCKER-USER")
        results.record(
            "inert_v6_chain",
            PASSED if v6_docker_user is not None else BLOCKED,
            "ip6tables DOCKER-USER captured; a v6 rule there is inert because the "
            "chain is jumped only from FORWARD while a v6 publish terminates on INPUT"
            if v6_docker_user is not None
            else "the ip6tables DOCKER-USER chain could not be read",
            "ip6tables -L DOCKER-USER -v -n",
        )

        # ── items 13-16: the external half, measured from the qualified vantage ─
        # ── the probe phase, taken while the stack is UP ────────────────────────
        #
        # The qualify phase ran before the controller touched anything, so the
        # vantage was enumerated rather than trusted. These probes could not run
        # then: a negative measured before the apply is an accurate measurement of
        # the wrong instant, and item 13 requires the negative to be measured
        # against a RUNNING service. So they are taken here — after the apply,
        # before any teardown — and `service_running` is read from the target's own
        # socket table at that moment rather than asserted.
        #
        # Shelling out to the collector is observation, not mutation, and the
        # invariant this runner states is about mutations. See the module docstring
        # for why that narrowing is structural rather than convenient.
        probe_phase = _collect_probe_phase(args)
        evidence["probes"] = probe_phase.get("probes", {})
        if "closed_port_behaviour" in probe_phase:
            evidence["closed_port_behaviour"] = probe_phase["closed_port_behaviour"]

        external = (
            (
                "external_positive_v6",
                "positive_v6",
                True,
                "tcp/22 over IPv6, THIS target",
            ),
            (
                "external_negative_v6",
                "negative_v6",
                False,
                "the loopback-bound v6 socket, service RUNNING",
            ),
            ("external_v4", "v4_pair", False, "IPv4 negative with its tcp/22 control"),
        )
        for code, key, want_reachable, note in external:
            probe = _probe(evidence, key)
            reachable = bool(probe.get("reachable"))
            control = bool(probe.get("positive_control_fired", True))
            # ABSENCE FAILS. `probe.get("service_running", True)` read an evidence
            # file that simply omitted the key as a running service — an unmeasured
            # negative reading as an enforced one, which is the defect item 13
            # exists to catch arriving through the reader instead of the collector.
            if "service_running" not in probe:
                raise EvidenceIncomplete(
                    f"the {key!r} probe carries no `service_running`. A negative "
                    "probe against a port where nothing is listening measures an "
                    "absent service, not an enforced exposure, and an unmeasured "
                    "one must never read as a pass"
                )
            running = bool(probe["service_running"])
            ok = reachable == want_reachable and control and running
            results.record(
                code,
                PASSED if ok else FAILED,
                f"{note}: reachable={reachable} (wanted {want_reachable}), "
                f"positive control fired={control}, service running={running}",
                f"probe:{key}",
            )

        behaviour = evidence.get("closed_port_behaviour")
        results.record(
            "closed_port_behaviour",
            PASSED if behaviour in ("reset", "drop") else FAILED,
            f"target closed-port behaviour recorded as {behaviour!r}",
            "workstation probe",
        )
        # ── items 12 and 16: measured from a vantage INSIDE the source set ─────
        #
        # Both used to be literals emitted by a collector that is outside the set by
        # construction. They are now taken through a restricted jump whose key runs
        # no command on the vantage, so the TCP connection originates inside while
        # nothing executes there.
        #
        # `lane3_inside_vantage.collect` raises a bare `DeploymentFoundationError`
        # from two sites — the harness exiting non-zero, and unreadable JSON — and
        # nothing outside that function can tell them apart. Matching the message is
        # the guesswork every stable code exists to avoid, so the whole region is
        # recorded as `evidence_unreadable`, which is what that member's own
        # definition already covers: "Includes a reader subprocess exiting non-zero:
        # to a destroy decision that is the same fact as malformed output."
        #
        # The mapping table files the non-zero-exit site under `precondition_unfit`
        # instead. That cannot be honoured HERE: `precondition_unfit` asserts the
        # host was never touched, and this call is reached long after the apply.
        # That site's own preconditions are asked above, before any mutation, where
        # the sentence is true.
        with refusal_of(EvidenceUnreadable):
            inside_probe = inside_vantage.collect(
                str(inside_probe_harness()),
                jump=args.inside_vantage,
                target_v4=args.target_address,
                target_v6=target_v6,
                port=private,
                timeout=args.timeout,
            )
        inside_observed = _observed_from(args, jump_key=args.inside_jump_key)
        seen = inside_vantage.vantages(inside_probe, inside_observed)
        control_ok = inside_vantage.control_is_meaningful(inside_probe)

        # Item 16. ONE receipt row, because `build_receipt` enforces a closed set of
        # sixteen codes and splitting one would be refused — but the SOURCE MODEL is
        # per family, and the detail carries both. Michael's "model inside/outside
        # IPv4 and IPv6 independently" is about which addresses are inside which
        # set, not about the receipt's vocabulary.
        #
        # PASSED requires BOTH families to have reached. A pass on one would be a
        # v4 result wearing a dual-stack claim, and this vantage is exactly the case
        # where that goes wrong: its v4 is on the target's segment and its v6 is not.
        both_reached = all(
            vantage.outcome is inside_vantage.InsideOutcome.REACHED for vantage in seen
        )
        observed_all = all(vantage.observed_source for vantage in seen)
        per_family = "; ".join(
            f"{vantage.family}: outcome={vantage.outcome}, observed as "
            f"{vantage.observed_source or 'NOTHING'} ({vantage.cidr})"
            for vantage in seen
        )
        control_note = (
            "jump-scope control prohibited as expected"
            if control_ok
            else "jump-scope control DID NOT FIRE — a permitopen that refused "
            "everything would look identical to one correctly scoped"
        )
        results.record(
            "private_from_source",
            PASSED if both_reached and observed_all and control_ok else FAILED,
            f"the private port from inside its source set, per family. {per_family}. "
            f"{control_note}",
            *(f"inside:{vantage.family}:{vantage.cidr}" for vantage in seen),
            "requalified-every-run",
        )

        # Item 12, and the branch it fires on is checked rather than assumed.
        endpoint = f"{spec.product}:{private}"
        verdicts = [
            inside_vantage.refusal_fired_for_the_right_reason(
                vantage,
                endpoint_token=endpoint,
                accepted_source_sets=(accepted_source_set,),
            )
            for vantage in seen
        ]
        refused_ok = all(ok for ok, _ in verdicts) and control_ok
        results.record(
            "privileged_vantage_refused",
            PASSED if refused_ok else FAILED,
            "accept_public_exposure_evidence refused a real probe from inside an "
            "accepted source set, on the privileged-vantage branch rather than the "
            "membership one: "
            + "; ".join(
                f"{v.family}={detail}"
                for v, (_, detail) in zip(seen, verdicts, strict=False)
            ),
            f"accepted_source_set:{accepted_source_set}",
        )

        # 2026-12-07: ruled home of the provocation is the pre-lease
        # `lane3_negative_baseline.py`; this runner never seeds.
        # ── item 8 is BLOCKED, and NOTHING IS SEEDED ────────────────────────────
        #
        # This item provoked a real rollback: seed foreign rules into shared chains,
        # arm an apply that cannot verify, let the transaction meet its own failure
        # and compensate, then prove the bystanders survived. Every part of that is
        # still the right rehearsal. What is gone is the thing that performed it —
        # the compensation now lives in `Executor._restore_exposure`, reached only
        # through an authorized V3 plan and consumed Control V2 dispatch that this
        # workflow does not yet receive (see the `apply_under_lock` block above for
        # why this runner may neither mint one nor order the effects itself).
        #
        # THE SEEDING DOES NOT RUN, and that ordering is the whole care in this
        # edit. `seed_foreign_rules` writes real rules into `DOCKER-USER` and
        # `INPUT` on a shared host; it is safe only because a provocation follows
        # it and a `finally` withdraws it. Seeding first and blocking afterwards
        # would leave a host dirtied to rehearse something that never ran, with the
        # unwind's own failure modes exercised for no reason. A blocked item
        # touches nothing.
        #
        # `provoke_apply_failure` and `seed_foreign_rules` keep their homes in
        # `lane3_provocation.py`. They are not dead: they are the provocation half
        # of the rehearsal, waiting on a driver, and deleting them would mean
        # rewriting them from the incident notes when the driver arrives.
        results.record(
            "provoked_rollback",
            BLOCKED,
            "the compensation moved to `Executor._restore_exposure` and is reached "
            "only through an authorized `FoundationExecutionPlanV3` carrying an "
            "exposure reconciliation and a consumed Control V2 dispatch, which "
            "this workflow does not yet receive. No foreign "
            "rule was seeded: a blocked item must not dirty a shared host to "
            "rehearse something that will not run",
            "Executor._reconcile_exposure -> verify_exposure -> _restore_exposure",
        )

        # ── item 9: the v2 chain, enforced by build_receipt_v2 ──────────────────
        #
        # Item 9 is no longer three digests asserted equal. It is a CHAIN:
        # descriptor -> the trusted `FoundationExecutionPlanV3` -> the
        # `ExecutionGrant` issued against that plan -> the `DeploymentOutcome` of
        # executing it, each link checked by `build_receipt_v2`. The v1 path is gone
        # in the same change (D-S2c C2), so nothing in this lane can publish a
        # `RehearsalReceipt.v1` any more.
        #
        # The controller's term is still a verification of the host this run
        # actually observed, never `descriptor_digest` restated: a term read from
        # the variable the others come from would compare something with itself.
        execution_report = verify_exposure(spec, observed).descriptor_digest
        results.record(
            "digest_equality",
            PASSED if execution_report == descriptor_digest else FAILED,
            "descriptor -> authorized V3 plan -> grant -> deployment outcome; the "
            f"observed host verifies to {execution_report}",
            "build_receipt_v2(chain)",
        )

    # Finalize this execution's evidence in the same process that retains its
    # genuine plan, grant and outcome. Prebuilt ciphertext cannot contain the
    # records just created by the Executor and is no longer an accepted input.
    with receipt_v2_refusals(refused_as=SpecError):
        ciphertext = _finalize_run_evidence(
            args,
            ctx,
            probe_evidence=probe_bytes,
            execution_plan=execution_plan,
            encryption=encryption,
        )
        receipt = receipt_v2.assemble_receipt(
            foundation_revision=args.foundation_revision,
            foundation_artifact_digest=args.foundation_artifact,
            descriptor_digest=descriptor_digest,
            execution_plan=execution_plan,
            grant=grant,
            execution_outcome=execution_outcome,
            fixture_digest=str(Digest.of(fixture_bytes)),
            evidence_bundle=ciphertext,
            controller_identity=str(controller_identity),
            lease_id=lease.authorization_run_id,
            probe_vantage_ref=args.probe_vantage_ref,
            execution_run=execution_run,
            started_at=started,
            finished_at=datetime.now(UTC).isoformat(),
            results=results.all(),
        )
        ctx.receipt_digest = receipt_v2.write_receipt(
            receipt, pathlib.Path(args.receipt_out)
        )
    if args.status_out:
        pathlib.Path(args.status_out).write_text(
            render_status_document(receipt), encoding="utf-8"
        )
    print(f"receipt_digest={ctx.receipt_digest}")
    failed = [r for r in receipt.results if not r.status.satisfies_publication]
    for row in failed:
        print(f"NOT PASSED: {row.code} = {row.status.value}: {row.detail}")
    # A receipt is a terminal outcome whether or not every item passed, so the
    # lease is released here too. `satisfies_publication` decides what may be
    # PUBLISHED; it does not decide whether the run finished with the host.
    record_terminal(ctx, args, TerminalOutcome(receipt_digest=ctx.receipt_digest))
    return EXIT_REFUSED if failed else EXIT_OK


def main(
    argv: list[str] | None = None,
    *,
    topology_src: topology_source.TopologySource | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        prog="exposure_rehearsal_runner.py",
        description="Execute Lane 3 through the controller and emit a receipt.",
    )
    for flag, help_text in (
        (
            "--foundation-revision",
            "the commit whose Lane 3 RUNNER drives this rehearsal",
        ),
        (
            "--candidate-source-revision",
            "the commit the candidate artifact was BUILT FROM",
        ),
        (
            "--foundation-artifact",
            "digest read from the verified candidate receipt",
        ),
        ("--authorization-run", "Platform CP authorization run id"),
        ("--controller-identity", "fingerprint of the dedicated controller key"),
        ("--controller-key", "path to the controller private key (a POINTER)"),
        # The target, its slot and every vantage come from the topology
        # record (`lane3_topology_source`), bound by this Fleet host_id.
        ("--host-id", "the Fleet host_id of the leased rehearsal target"),
        ("--candidate-version", "the Foundation candidate version under test"),
        ("--inside-jump-key", "private key for the inside vantage jump"),
        ("--observer-key", "private key for that observation identity"),
        ("--probe-evidence", "JSON of the external vantage's measurements"),
        ("--descriptor", "the exact rehearsal fixture"),
        ("--receipt-out", "where to write RehearsalReceipt.v2 (create-only)"),
    ):
        parser.add_argument(flag, required=True, help=help_text)
    # NOT in the required block above, and the difference is the whole finding.
    #
    # Required inputs are things a rehearsal cannot proceed without and that a
    # dispatcher can supply today. Nothing can issue this document — no Control
    # instance is deployed and no verifier is installed to judge one — so making
    # it `required=True` would produce an argparse usage error, which is a
    # complaint about a command line rather than a report about an authorization
    # chain. It is optional at the parser and MANDATORY at the gate: absent with
    # a verifier installed is a refusal (exit 1), and absent with none installed
    # is indeterminate (exit 2), each saying which it is.
    parser.add_argument(
        "--authorization-document",
        default="",
        help="the signed Platform CP authorization document (a path)",
    )
    parser.add_argument("--status-out", default="", help="generated status document")
    # The v2 inputs (D-S2c C2). Optional at the PARSER for the same reason as
    # `--authorization-document`: the org launcher supplies them (C3) and
    # nothing can today, so a usage error would describe a command line rather
    # than the run. Each is mandatory where it is used: an absent API run
    # refuses before the descriptor is opened; missing encryption enrollment
    # refuses before host contact. The vantage reference derives from topology.
    parser.add_argument(
        "--topology",
        default=str(
            pathlib.Path(__file__).resolve().parents[1]
            / ".github"
            / "lane3-execution.json"
        ),
        help="the pinned Lane 3 execution surface",
    )
    parser.add_argument(
        "--api-run",
        default="",
        help="the launcher's saved GET .../actions/runs/{run_id} response",
    )
    parser.add_argument(
        "--evidence-bundle-out",
        default="evidence-bundle.age",
        help="new ciphertext output; no prebuilt evidence bundle is accepted",
    )
    # Not a source of the topology: the KV version the script resolved, which
    # the runner's own read must equal. `probe_vantage_ref` is derived from the
    # record (`<key>@<version>`) and is no longer an input.
    parser.add_argument(
        "--topology-version",
        type=int,
        default=0,
        help="the vantage-topology KV version lane3_rehearse.sh resolved",
    )
    parser.add_argument("--deploy-dir", default="/srv/lane3")
    parser.add_argument("--lease-dir", default=None)
    parser.add_argument("--lock-dir", default="/var/lock/dotmac")
    parser.add_argument("--timeout", type=int, default=120)
    # NOT where the release lives. `lease.release_path` derives that from the
    # lease, and `write_release` takes no override, because the store is the
    # ledger and a second location would be a second ledger. This is where a
    # COPY of the stored record is placed for artifact upload, and it is only
    # ever written after the store write has succeeded.
    parser.add_argument("--release-out", default="")
    parser.add_argument(
        "--terminal-evidence-out", default="lane3-terminal-evidence.json"
    )
    # The PRIVATE canonical exposure records, for the encrypted evidence
    # bundle. Empty writes none: a run the launcher has not taught to
    # carry them into the bundle must not scatter private host evidence
    # into a workspace artifact of its own authority.
    parser.add_argument("--exposure-calls-out", default="")
    parser.add_argument("--principal-audience", default=DEFAULT_PRINCIPAL_AUDIENCE)
    args = parser.parse_args(argv)
    if args.lease_dir is None:
        from dotmac_deployment_foundation.lease import DEFAULT_LEASE_DIR

        args.lease_dir = DEFAULT_LEASE_DIR

    # `target` is the lease identity, the Fleet host_id. The transport values
    # start EMPTY and are installed only by `install_bound_topology`, so a
    # refusal before the record is bound records none of them.
    args.target = args.host_id
    for name in (
        "target_address",
        "far_end",
        "vm_slot",
        "probe_host",
        "inside_vantage",
        "observer_user",
        "probe_vantage_ref",
    ):
        setattr(args, name, "")

    ctx = TerminalContext()
    try:
        return run(args, ctx, topology_src=topology_src)
    # `AuthorizationUnverifiable` is caught ALONGSIDE this lane's own refusals
    # rather than translated into one, because translating it would discard the
    # single fact it exists to carry: whether the environment could answer the
    # question at all. `classify_refusal` still decides the terminal record —
    # with no lease in hand it answers `None`, which is correct, and if the check
    # ever moves behind `load_lease` it answers `host_state_uncertified` without
    # this handler having to be taught anything.
    except (AuthorizationUnverifiable, DeploymentFoundationError) as exc:
        # A TYPED terminal outcome, and only that. There is deliberately no
        # `except Exception` here: an unexpected exception has no member in the
        # closed vocabulary, so it writes no release and the lease stays HELD —
        # the same as a SIGKILL or the runner dying. Absence means held, and
        # collapsing "we refused for a reason we can name" into "the process
        # stopped" is how a killed run comes to authorise a destroy.
        print(f"REFUSED: {exc}", file=sys.stderr)
        member = classify_refusal(
            exc, lease_in_hand=ctx.lease_in_hand, host_mutated=ctx.host_mutated
        )
        if member is None:
            ctx.notes.append(
                f"NO RELEASE WRITTEN: {type(exc).__name__} was raised with no "
                "exact HostLease.v2 in hand — missing, expired, foreign to this "
                "authorization run, or refused before the lease was reached. "
                "There is nothing to discharge and no lease digest to name a "
                "release by, so none is written and the host keeps the standing "
                "it already had. An expired lease stays EXPIRED_HELD, which is "
                "the answer for a holder nobody can ask anything of"
            )
        record_terminal(
            ctx, args, None if member is None else TerminalOutcome(refusal=member)
        )
        # A refusal is 1 and an unanswerable question is 2, and neither borrows
        # the other's status. `Standing.exit_status` owns the mapping so there is
        # one answer to it; everything else this lane refuses for is a refusal.
        return (
            exc.exit_status
            if isinstance(exc, AuthorizationUnverifiable)
            else EXIT_REFUSED
        )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
