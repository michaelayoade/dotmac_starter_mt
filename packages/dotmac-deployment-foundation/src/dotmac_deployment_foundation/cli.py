"""``dotmac-deploy`` — the one command every product's CI and host runs.

The whole facility is behind twelve subcommands. Three design choices are worth
stating because each is load-bearing:

**Every command that can mutate takes ``--dry-run``, and ``deploy`` defaults to
it.** A deployment tool whose default action deploys is a tool that eventually
deploys because somebody pressed up-arrow-enter. Printing the plan is free;
running it must be a thing you asked for.

**Rendering and checking are one command with a flag, not two.** `render` and
`render --check` share every line of logic by construction, so they cannot
drift into disagreeing about what the correct output is — which is the failure
that makes a `--check` mode worthless.

**The exit codes are a contract.** CI reads them: 0 ok, 1 refused (a gate said
no, a check found drift), 2 usage. A tool that returns 1 for both "the world is
wrong" and "you typed the wrong flag" cannot be wired into a pipeline.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - import cycle only matters to a checker
    from .authorization import ExecutionGrant
    from .backup_order import BackupOrder
    from .engine.run import DeploymentOutcome, Effects
    from .execution_bindings import ExecutionBindings
    from .execution_plan import HostPrestateV1
    from .exposure import ExposureEffects, VerificationReport
    from .spec import BackupDataset, BackupDocument

from .app.config import DEFAULT_SERVER, load_server, read_environment
from .authorization import OPERATIONS
from .errors import (
    DeploymentFoundationError,
    PreconditionFailed,
    RenderDrift,
    SpecError,
    StepFailed,
)
from .spec import BackupDataset, BackupDocument, ProductDeploymentSpec

EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_USAGE = 2
#: A backup was made and kept, but something about it needs a person.
EXIT_HELD = 4

DEFAULT_DESCRIPTOR = "deploy/product.toml"
DEFAULT_OUTPUT_DIR = "deploy/rendered"
DEFAULT_DEPLOY_DIR = "."
# The only provider this package ships (`providers/compose_host.py`) — the
# dedicated-VM Docker Compose profile. `--provider` is still a real flag,
# not a decoration: `_provider_name` refuses an unknown value as a usage error
# naming the entry-point discovery seam rather than silently falling back to
# this one, so a typo fails loudly instead of deploying through the wrong
# provider.
PROVIDER_COMPOSE_HOST = "compose-host"


# ── rendering registry ──────────────────────────────────────────────────────


def _rendered_assets(
    spec: ProductDeploymentSpec, thresholds: dict[str, str]
) -> dict[str, str]:
    """Every asset this descriptor produces, by relative path.

    Built here rather than in each renderer so that `render`, `render --check`
    and `drift` all enumerate the SAME set. A renderer the check does not know
    about is a renderer whose output can be hand-edited undetected.
    """
    from .alerts import render_alert_rules
    from .render.compose import render_compose
    from .render.nginx import render_nginx
    from .telemetry import render_collector_config

    assets: dict[str, str] = {
        "docker-compose.yml": render_compose(spec),
        "alerts.rules.yml": render_alert_rules(spec, thresholds=thresholds),
        # In its own directory: the collector bind-mounts that directory,
        # never the single file (see `Telemetry.collector_config_directory`).
        spec.telemetry.collector_config_asset: render_collector_config(
            spec, deployment_id="render", host="render"
        ),
    }
    nginx = render_nginx(spec)
    if nginx:
        assets[
            f"nginx/{spec.ingress.host}.conf" if spec.ingress else "nginx/site.conf"
        ] = nginx
    return assets


def _load(path: str) -> ProductDeploymentSpec:
    return ProductDeploymentSpec.load(path)


def _declared_provider_names() -> tuple[str, ...]:
    from .execution_bindings import declared_provider_names

    return declared_provider_names()


def _provider_name(value: str) -> str:
    """Parse a provider name without importing the provider implementation.

    ``argparse.choices`` says only "invalid choice" after an installed
    bindings distribution disappears.  That hides the repair: restore the
    distribution declaring the execution-bindings entry point.  Keep the
    metadata-only enumeration, but make the refusal name the discovery seam.
    """
    from .execution_bindings import ENTRY_POINT_GROUP

    allowed = (PROVIDER_COMPOSE_HOST, *_declared_provider_names())
    if value not in allowed:
        available = ", ".join(repr(name) for name in allowed)
        raise argparse.ArgumentTypeError(
            f"{value!r} is not declared by the {ENTRY_POINT_GROUP!r} entry-point "
            f"group; available providers: {available}"
        )
    return value


def _application_profile_digest() -> str:
    """The candidate's profile digest, or `""` when it declares none.

    REPORT-ONLY, and the distinction matters. This does not check whether the
    profile is complete, whether its bindings resolve, or whether its concerns
    are satisfied — ADR 0039 § 4's refusal is not composed into any deployment
    path, because that record stages the refusal per concern rather than
    switching it on for all thirteen at once.

    This paragraph used to give a count of how many concerns the fleet could
    bind. It was withdrawn on 2026-09-04: a maturity determination about the
    estate is not a fact this facility owns, can re-derive, or would learn of
    when it changed. `application_profile.py`'s own docstring carries the
    withdrawal and the reasoning.

    What it DOES do is carry the digest into the plan so it travels with the
    release and can be read back and compared (§ 8). An assembly declaring no
    profile yields `""`, which is a stated value, not a failure.

    A discovery REFUSAL still refuses, and that is not the completeness gate in
    disguise: two distributions declaring the profile group, or one that fails
    to import, is a broken deployment environment. Refusing there is the same
    judgement `discover_bindings` already makes, about the same kind of fact.
    """
    from .application_profile import discover_profile, profile_digest

    found = discover_profile()
    if found is None:
        return ""
    return profile_digest(found.as_document())


def _load_bindings(args: argparse.Namespace) -> ExecutionBindings | None:
    """Discover fixed installed assembly bindings, never from request fields.

    The CLI parser exposes no provider/attester/clock selector for authority.
    In-process embedders instead call the typed V3 library API with their own
    startup-fixed bindings; a Python object is not an unforgeable capability.
    """
    from .execution_bindings import discover_bindings

    return discover_bindings()


def _deployment_admission_provider(bindings: ExecutionBindings | None):
    """The admission provider `Executor` (deploy/rollback) is wired with.

    Exactly the discovered bindings' `deployment_admission_provider` when
    the assembly declared one; the refusing provider otherwise — refusal
    stays the default, never an accident of omission. Discovery already
    happened on the execute path that calls this; `validate` and dry
    runs never reach it, and nothing here reads request material.
    Isolated restore rehearsal uses its own scoped helper. Neither provider
    substitutes for the other, and neither authorizes production recovery.
    """
    from .host_source_admission import RefusingHostSourceAdmissionProvider

    if bindings is not None and bindings.deployment_admission_provider is not None:
        return bindings.deployment_admission_provider
    return RefusingHostSourceAdmissionProvider()


def _restore_rehearsal_admission_provider(bindings: ExecutionBindings | None):
    """Select only the installed assembly's isolated restore admission.

    Missing remains refusal. Deployment admission is never a fallback, and
    this helper supplies neither a session nor production recovery authority.
    """
    from .host_source_admission import RefusingHostSourceAdmissionProvider

    if (
        bindings is not None
        and bindings.restore_rehearsal_admission_provider is not None
    ):
        return bindings.restore_rehearsal_admission_provider
    return RefusingHostSourceAdmissionProvider()


def _build_exposure_effects(
    spec: ProductDeploymentSpec, args: argparse.Namespace, *, bindings=None
) -> ExposureEffects | None:
    """The `ExposureEffects` the executor reconciles firewall rules through.

    Mirrors `_build_effects` deliberately: same provider selection, same
    discovered-bindings precedence, same lazy import. Returns None when the
    selected provider offers no exposure factory — the executor then REFUSES a
    plan that authorizes exposure, rather than silently performing none.

    ## Why the PROTOCOL and not the concrete provider

    `object` was the first answer and it is the wrong one: it pushes narrowing
    to every call site, where it becomes a cast somebody eventually writes
    wrongly. Typed here, a factory returning the wrong shape is a type error at
    the boundary that discovered it.

    Between the protocol and the concrete class, the test is how many
    implementations are VALID today, and the answer is two: the in-package
    `ComposeHostExposureEffects` below, and whatever an assembly returns from
    `ExecutionBindings.build_exposure_effects` — a distribution that reaches
    its hosts over something other than a local docker socket is the entire
    reason that field exists. Annotating the concrete class would make the
    discovered path a lie the checker happens not to catch, because the
    binding's factory is `Callable[..., Any]`. So: `ExposureEffects`.

    Had the in-package provider been the only valid one, the concrete class
    would be the honest annotation and this paragraph would say so.
    `ExposureEffects` is a structural protocol, so this costs the discovered
    path nothing: an assembly's factory satisfies it by having the methods and
    does not have to inherit anything. Deliberately NOT `@runtime_checkable` —
    an `isinstance` against it would check method NAMES and no signature, which
    reads as a shape check and is not one.
    """
    if args.provider != PROVIDER_COMPOSE_HOST:
        if bindings is None or bindings.build_exposure_effects is None:
            return None
        return bindings.build_exposure_effects(spec, Path(args.deploy_dir))
    from .providers.compose_host import _default_runner
    from .providers.exposure_host import ComposeHostExposureEffects

    return ComposeHostExposureEffects(
        spec, deploy_dir=args.deploy_dir, runner=_default_runner
    )


def _build_effects(
    spec: ProductDeploymentSpec, args: argparse.Namespace, *, bindings=None
) -> Effects:
    """The `Effects` implementation `--execute` runs the plan against.

    `args.provider` is constrained by `_provider_name` (`build_parser`), so an
    unrecognised value never reaches here — it fails as a usage error before
    the descriptor is even loaded, naming the metadata group that must declare
    it. This function exists only to keep the one `if` legible as the facility
    grows a second provider, and to keep the import lazy like every other
    `cmd_*` handler in this module.
    """
    if args.provider != PROVIDER_COMPOSE_HOST:
        # A DISCOVERED provider. The menu offered this name from metadata; the
        # load already happened in `_load_bindings`, so a name with no bindings
        # behind it here means the environment changed between parse and use.
        if bindings is None or str(bindings.provider) != str(args.provider):
            raise PreconditionFailed(
                f"--provider {args.provider!r} was offered from declared entry "
                "points, but no loaded execution bindings answer to it. The "
                "environment changed between parsing and use; re-run, and if "
                "this persists the bindings distribution is broken"
            )
        if bindings.build_effects is None:
            raise PreconditionFailed(
                f"the execution bindings for {args.provider!r} declare no "
                "effects factory. They inject verifiers only, so select the "
                f"in-package provider ({PROVIDER_COMPOSE_HOST!r}) instead"
            )
        return bindings.build_effects(spec, Path(args.deploy_dir))
    if args.provider == PROVIDER_COMPOSE_HOST:
        from .providers.compose_host import ComposeHostEffects
        from .toolchain import DEFAULT_TOOLS, resolve_tool

        # The production constructor, and therefore where the filesystem half
        # of the tool pinning belongs. `ComposeHostEffects` already refuses a
        # non-absolute path on its own; this additionally proves the binary at
        # that path exists, is executable, and cannot be replaced by anyone but
        # its owner — which needs a real filesystem and so cannot live in a
        # constructor that unit tests drive with a scripted fake runner.
        tools = {
            name: resolve_tool(
                getattr(args, f"{name}_bin", "") or default, what=f"{name}_bin"
            )
            for name, default in DEFAULT_TOOLS.items()
        }
        return ComposeHostEffects(
            spec,
            Path(args.deploy_dir),
            docker_bin=tools["docker"],
            git_bin=tools["git"],
        )
    raise SpecError(
        f"unknown provider {args.provider!r}"
    )  # pragma: no cover - unreachable


def _thresholds(path: str | None) -> dict[str, str]:
    """Alert thresholds, which live OUTSIDE the process.

    `dotmac_integrator`'s rule 19 states it exactly: "Thresholds live in
    `deploy/alerts/`, never in the process. `/metrics` publishes facts. 'How
    late is too late' is a deployment's decision, and a number in the code
    would fork from the rule that fires on it."
    """
    if path is None:
        return {}
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SpecError("the thresholds file must be a JSON object", where=path)
    return {str(key): str(value) for key, value in data.items()}


# ── commands ────────────────────────────────────────────────────────────────


def cmd_validate(args: argparse.Namespace) -> int:
    spec = _load(args.descriptor)
    print(f"{args.descriptor}: valid {spec.descriptor_schema}")
    print(f"  product        {spec.product}")
    print(f"  image          {spec.image}")
    print(f"  revision       {spec.source_revision}")
    print(f"  roles          {', '.join(spec.startup_order)}")
    print(
        f"  migration      {spec.migration.compatibility}, heads "
        f"{list(spec.migration.expected_heads)}"
    )
    print(f"  ingress        {spec.ingress.host if spec.ingress else '(none)'}")
    datasets = [dataset.code for dataset in spec.backup_datasets]
    print(f"  backup         {datasets or '(none declared)'}")
    if not spec.backup_datasets:
        print(
            "  NOTE: no backup dataset is declared, so `dotmac-deploy deploy` will "
            "run no backup. If this product has durable state, that is a defect in "
            "the descriptor rather than a property of the deployment."
        )
    from .dataset_backup import FILES_NOT_NAMED, files_not_named

    uploads = any(role.volumes for role in spec.roles if role.replicas)
    if files_not_named(spec.backup_datasets, uploads=uploads):
        print(f"  NOTE: {FILES_NOT_NAMED}")
    return EXIT_OK


def cmd_render(args: argparse.Namespace) -> int:
    spec = _load(args.descriptor)
    assets = _rendered_assets(spec, _thresholds(args.thresholds))
    out = Path(args.output_dir)

    if args.check:
        # The drift half. Reports EVERY difference, because an operator who has
        # hand-edited one file has usually hand-edited two, and one-at-a-time
        # refusal turns a single fix into several review cycles.
        problems: list[str] = []
        for name, expected in sorted(assets.items()):
            target = out / name
            if not target.exists():
                problems.append(f"{target}: missing — run `dotmac-deploy render`")
                continue
            actual = target.read_text(encoding="utf-8")
            if actual != expected:
                problems.append(
                    f"{target}: differs from what {args.descriptor} renders. Edit the "
                    "descriptor and re-render; do not edit the result"
                )
        stray = sorted(
            str(path.relative_to(out))
            for path in out.rglob("*")
            if path.is_file() and str(path.relative_to(out)) not in assets
        )
        for name in stray:
            problems.append(
                f"{out / name}: present but not rendered by this descriptor — an "
                "untracked asset carrying configuration nothing approves"
            )
        if problems:
            for problem in problems:
                print(problem, file=sys.stderr)
            raise RenderDrift(
                f"{len(problems)} rendered asset(s) do not match the descriptor"
            )
        print(f"{len(assets)} rendered asset(s) match {args.descriptor}")
        return EXIT_OK

    for name, content in sorted(assets.items()):
        target = out / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        print(f"wrote {target}")
    return EXIT_OK


def cmd_image_audit(args: argparse.Namespace) -> int:
    from .image.audit import audit_image

    inspect = json.loads(Path(args.inspect).read_text(encoding="utf-8"))
    if isinstance(inspect, list):
        # `docker image inspect` returns an array even for one image.
        inspect = inspect[0] if inspect else {}
    history = (
        json.loads(Path(args.history).read_text(encoding="utf-8"))
        if args.history
        else []
    )
    layers = (
        Path(args.layers).read_text(encoding="utf-8").splitlines()
        if args.layers
        else []
    )
    report = audit_image(args.reference, inspect, history=history, layers=layers)
    sys.stdout.write(report.render())
    return EXIT_OK if report.passed else EXIT_REFUSED


def cmd_plan(args: argparse.Namespace) -> int:
    from .engine.plan import build_plan, format_plan

    spec = _load(args.descriptor)
    plan = build_plan(spec, previous_image=args.previous_image or "")
    sys.stdout.write(format_plan(plan))
    return EXIT_OK


def _require_grant(
    args: argparse.Namespace,
    spec: ProductDeploymentSpec,
    operation: str,
    *,
    execution_plan,
    bindings=None,
) -> ExecutionGrant:
    """Turn `--authorization` into an :class:`ExecutionGrant`, or refuse.

    `--execute` on its own reaches here and leaves through the first branch.
    That is the point of the whole change: the flag says what the operator
    INTENDS, and intent has never been authorization. What makes this a control
    rather than a nag is that there is no way past it — `Executor` cannot be
    constructed without the grant this returns.

    Raises `PreconditionFailed` rather than returning a sentinel so a caller
    cannot accidentally treat "refused" as "granted" by forgetting to check.
    """
    from .authorization_v3 import authorize_v3

    target, path = _require_execution_arguments(args, operation)
    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise PreconditionFailed(
            f"cannot read the authorization receipt {path}: {exc}"
        ) from exc
    except json.JSONDecodeError as exc:
        raise PreconditionFailed(
            f"the authorization receipt {path} is not valid JSON: {exc}"
        ) from exc
    if not isinstance(document, dict) or set(document) != {
        "authorization_material",
        "dispatch_material",
    }:
        raise PreconditionFailed(
            "--authorization must contain exactly the Control V2 authorization "
            "and dispatch material; a V1 receipt is non-authorizing"
        )
    if not isinstance(document["authorization_material"], dict) or not isinstance(
        document["dispatch_material"], dict
    ):
        raise PreconditionFailed("Control V2 pair members must be objects")
    return authorize_v3(
        bindings=bindings,
        authorization_material=document["authorization_material"],
        dispatch_material=document["dispatch_material"],
        plan=execution_plan,
        operation=operation,
        descriptor_digest=str(spec.to_canonical_document().sha256_digest()),
        target=target,
    )


def _require_execution_arguments(
    args: argparse.Namespace, operation: str
) -> tuple[str, str]:
    """Refuse missing execution inputs before even observing a target host."""
    target = getattr(args, "target", "") or ""
    if not target:
        raise PreconditionFailed(
            "--execute requires --target naming the host being deployed to. "
            "It is stated separately from the receipt on purpose: if this "
            "came from `receipt.target_ref`, the check below would compare "
            "the receipt with itself and approve every host"
        )
    path = getattr(args, "authorization", "") or ""
    if not path:
        raise PreconditionFailed(
            "--execute requires --authorization: a Platform CP authorization "
            "receipt naming this descriptor, this target and the "
            f"{operation!r} operation. --execute alone is the operator saying "
            "they meant it, which is not the same as being permitted, and this "
            "facility never authorizes its own deployments"
        )
    return target, path


def _render_local_execution_plan_v3(base_plan, *, bindings):
    """Render from fresh installed/Control facts, never receipt fields."""
    from .execution_plan_v2 import render_execution_plan_v2
    from .execution_plan_v3 import render_execution_plan_v3
    from .host_source import read_installed_artifact

    if bindings is None:
        raise PreconditionFailed("no startup-fixed V3 authority is installed")
    provider = bindings.authorization_v3_provider
    if provider is None:
        raise PreconditionFailed("no trusted V2 authorization provider is installed")
    facts = provider.observe()
    if facts.target_ref != base_plan.target or facts.operation != base_plan.operation:
        raise PreconditionFailed("observed target or operation differs from the plan")
    return render_execution_plan_v3(
        render_execution_plan_v2(base_plan),
        candidate_wheel_digest=str(read_installed_artifact().artifact_digest),
        target_id=facts.target_id,
        controller_ssh_fingerprint=facts.controller_ssh_fingerprint,
        host_id=facts.host_id,
        host_incarnation=facts.host_incarnation,
        host_enrolment_ref=facts.host_enrolment_ref,
    )


def _recovery_receipts(pairs: list[str]) -> dict[str, object]:
    """Parse `DATASET=PATH` pairs into envelopes, refusing anything ambiguous.

    A malformed pair is a REFUSAL rather than a skipped entry: an operator who
    typed the flag intends a receipt to be supplied, and silently dropping it
    would produce "no recovery receipt was supplied" for a receipt that is
    sitting right there on the command line.
    """
    receipts: dict[str, object] = {}
    for pair in pairs:
        dataset, separator, path = pair.partition("=")
        if not separator or not dataset.strip() or not path.strip():
            raise SpecError(
                f"--recovery-receipt {pair!r} is not DATASET=PATH. A receipt "
                "names the dataset it proves; one that did not could satisfy a "
                "gate for data it says nothing about"
            )
        if dataset in receipts:
            raise SpecError(
                f"--recovery-receipt names {dataset!r} twice. Two proofs for one "
                "dataset is a choice, and this facility does not make it"
            )
        receipts[dataset] = json.loads(Path(path).read_text(encoding="utf-8"))
    return receipts


def cmd_deploy(args: argparse.Namespace) -> int:
    from .engine.plan import build_plan, format_plan

    spec = _load(args.descriptor)
    plan = build_plan(
        spec,
        previous_image=args.previous_image or "",
        skip_backup=args.skip_backup,
        skip_backup_reason=args.skip_backup_reason or "",
    )
    sys.stdout.write(format_plan(plan))
    if not args.execute:
        print("\nDRY RUN. Nothing was executed. Re-run with --execute to deploy.")
        return EXIT_OK

    _require_execution_arguments(args, "deploy")

    from .engine.lock import deployment_lock
    from .engine.run import Executor
    from .execution_plan import HostPrestateV1, render_execution_plan

    bindings = _load_bindings(args)
    effects = _build_effects(spec, args, bindings=bindings)
    # Refuse a factory's independent descriptor before even its first host
    # observation. Executor repeats the join against frozen authority at run.
    Executor._require_provider_descriptor(
        effects, spec, spec.to_canonical_document().sha256_digest()
    )
    # THE MIDDLE TERM, RENDERED AND HANDED OVER. Nothing here chooses the
    # authorized digest -- that rides on the grant, which took it from the
    # attested receipt. This renders the plan the digest is recomputed FROM, so
    # `_require_execution_plan` compares what will run against what Control
    # froze. Before this, `cmd_deploy` passed neither and every deployment ran
    # unbound with an empty digest in its evidence.
    base_plan = render_execution_plan(
        spec,
        plan,
        target=args.target,
        operation="deploy",
        descriptor_digest=str(spec.to_canonical_document().sha256_digest()),
        # Observed through the SAME effects the run will mutate through, at
        # render time; the executor re-observes at the last moment before
        # mutation and refuses a host that moved in between.
        prestate=HostPrestateV1.from_observations(effects.observe_roles()),
        application_profile_digest=_application_profile_digest(),
    )
    execution_plan = _render_local_execution_plan_v3(base_plan, bindings=bindings)
    grant = _require_grant(
        args, spec, "deploy", execution_plan=execution_plan, bindings=bindings
    )
    executor = Executor(
        spec,
        effects,
        grant,
        execution_plan=execution_plan,
        # Receipts are HANDED OVER (one `--recovery-receipt CODE=PATH` per
        # externally executed dataset); the VERIFIERS and the trust policy come
        # from the assembly's discovered bindings, because this facility ships
        # no signature code of its own (ADR-0009/ADR-0070) and a weak stdlib
        # substitute would read as coverage. With no bindings installed every
        # verifying step still REFUSES, exactly as before — discovery makes the
        # admit representable, never the refusal weaker.
        recovery_receipts=_recovery_receipts(args.recovery_receipt),
        evidence_policy=bindings.evidence_policy if bindings else None,
        evidence_verifier=bindings.evidence_verifier if bindings else None,
        recovery_verifier=bindings.recovery_verifier if bindings else None,
        exposure_effects=_build_exposure_effects(spec, args, bindings=bindings),
        # Host-source admission comes only from the discovered bindings
        # (fixed at assembly installation, never request-selected); the
        # helper keeps the refusing provider whenever the assembly
        # declared none, preserving today's unconditional refusal.
        admission_provider=_deployment_admission_provider(bindings),
    )
    # The lock wraps the WHOLE run, not a piece of it: `_do_acquire_lock` and
    # `_do_release_lock` are no-op steps that say so in their own detail text
    # (`engine/run.py`) — a lock released when the first step returns is not
    # a lock, it is a lock-shaped gap between the check and the mutation the
    # 2026-07-12 incident (`engine/lock.py`) actually needed closed.
    #
    # The hold is now HANDED OVER rather than described. `held` is a
    # `DeploymentLockHeld` obtainable nowhere but inside this block, `run`
    # requires one, and it goes dead when the block exits — so the sentence
    # this comment has carried since the incident is finally something the
    # executor can check instead of something a reader has to believe.
    with deployment_lock(
        spec.product,
        label=f"dotmac-deploy deploy {plan.image_digest}",
        directory=args.lock_dir,
    ) as held:
        outcome = executor.run(plan, lock=held)
    print()
    _print_outcome(outcome)
    if outcome.succeeded:
        print(f"\nDEPLOYED {plan.image_digest}")
        return EXIT_OK
    failed = outcome.failed_step.value if outcome.failed_step else "(unknown step)"
    print(
        f"\nDEPLOY REFUSED at {failed}: {outcome.failure}\n"
        f"world mutated: {outcome.mutated}",
        file=sys.stderr,
    )
    return EXIT_REFUSED


def cmd_run_job(args: argparse.Namespace) -> int:
    """Registration only: the entry point lives in `operator_job.py`."""
    from .operator_job import cmd_run_job as run

    return run(args)


def _load_prestate(path: str) -> HostPrestateV1:
    """Read a HostPrestateV1 document from a file, refusing loudly.

    The file form exists because the digest is produced OFF-HOST: Platform CP
    renders the plan it will submit, and the host's state has to travel to it
    as a document. `observe-prestate` (below) is what produces one on the
    host, so the two ends of that trip share one shape and one parser.
    """
    from .execution_plan import HostPrestateV1

    try:
        document = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise PreconditionFailed(
            f"cannot read the prestate file {path}: {exc}"
        ) from exc
    except json.JSONDecodeError as exc:
        raise PreconditionFailed(
            f"the prestate file {path} is not valid JSON: {exc}"
        ) from exc
    return HostPrestateV1.from_document(document)


def cmd_observe_prestate(args: argparse.Namespace) -> int:
    """Print the host's CURRENT prestate document. Read-only, by construction.

    Run on the target host; feed the output to `execution-plan --prestate` so
    the plan Platform CP submits is bound to the state this host actually had.
    Only `observe_roles` is touched — nothing here can mutate.
    """
    spec = _load(args.descriptor)
    bindings = _load_bindings(args)
    effects = _build_effects(spec, args, bindings=bindings)
    from .execution_plan import HostPrestateV1

    prestate = HostPrestateV1.from_observations(effects.observe_roles())
    sys.stdout.write(
        json.dumps(prestate.as_document(), indent=2, sort_keys=True) + "\n"
    )
    return EXIT_OK


def cmd_execution_plan(args: argparse.Namespace) -> int:
    """Render `FoundationExecutionPlanV3` and print its `ExecutionPlanDigestV1`.

    This is step 1 of the controlled-deployment flow and the only place the
    digest is produced. Platform CP submits what `--format digest` prints,
    verbatim, together with the same `--operation`; Control freezes and signs
    it and never reconstructs the document. `--format json` is the document
    itself, for a reviewer -- Control may store it, and must not re-derive the
    digest from it, because a second canonicalizer is a second answer and two
    answers is exactly the state this contract replaces.
    """
    from .engine.plan import build_plan
    from .execution_plan import render_execution_plan

    spec = _load(args.descriptor)
    plan = build_plan(
        spec,
        previous_image=args.previous_image or "",
        skip_backup=args.skip_backup,
        skip_backup_reason=args.skip_backup_reason or "",
    )
    base_plan = render_execution_plan(
        spec,
        plan,
        target=args.target,
        operation=args.operation,
        # Stated by this caller rather than derived inside the renderer, so the
        # canonicalization that produced it is visible at the seam where two
        # canonicalizations diverging is the failure being repaired.
        descriptor_digest=str(spec.to_canonical_document().sha256_digest()),
        # Required, and a FILE rather than an implicit observation: this
        # subcommand runs off-host (Platform CP renders the digest it will
        # submit), so the host's state travels to it as a document produced by
        # `observe-prestate` on the target. An empty {"roles": []} document is
        # the explicit first-deploy claim, not a default.
        prestate=_load_prestate(args.prestate),
        application_profile_digest=_application_profile_digest(),
    )
    rendered = _render_local_execution_plan_v3(base_plan, bindings=_load_bindings(args))
    if args.format == "digest":
        print(rendered.digest())
        return EXIT_OK
    if args.format == "json":
        sys.stdout.write(rendered.canonical_bytes().decode("ascii") + "\n")
        return EXIT_OK
    shown = rendered.base
    print(f"execution plan for {shown.product} -> {shown.target}")
    print(f"  operation        {shown.operation}")
    print(f"  foundation       {shown.foundation_version}")
    print(f"  image            {shown.image_reference}")
    print(f"  image digest     {shown.image_digest}")
    print(f"  source revision  {shown.source_revision}")
    print(f"  manifest digest  {shown.manifest_digest}")
    print(f"  descriptor       {shown.descriptor_digest}")
    print(f"  strategy         {shown.strategy}")
    print(f"  prestate         {shown.host_prestate.as_document()['roles']}")
    print(f"  materials        {list(shown.environment_inventory)} (NAMES only)")
    print(f"  steps            {len(shown.steps)}")
    print(f"  candidate wheel  {rendered.candidate_wheel_digest}")
    print(f"  target id        {rendered.target_id}")
    print(f"  controller key   {rendered.controller_ssh_fingerprint}")
    print(f"  host id          {rendered.host_id}")
    print(f"  incarnation      {rendered.host_incarnation}")
    print(f"  enrolment        {rendered.host_enrolment_ref}")
    print(f"  ExecutionPlanDigestV1  {rendered.digest()}")
    return EXIT_OK


def cmd_backup(args: argparse.Namespace) -> int:
    from .backup import verification_plan

    spec = _load(args.descriptor)
    if not spec.backup_datasets:
        print(
            "no backup dataset is declared in the descriptor. That is a claim "
            "that nothing needs backing up — if the product has durable state, "
            "fix the descriptor rather than this command",
            file=sys.stderr,
        )
        return EXIT_REFUSED
    for dataset in spec.backup_datasets:
        checks = verification_plan(dataset)
        print(f"{dataset.code} ({dataset.kind}, material {dataset.material})")
        print(f"  retention        {dataset.retention_days} days")
        print(f"  encryption       {dataset.encryption}")
        print(f"  offsite          {dataset.offsite or '(none declared)'}")
        print(f"  verified when    {checks.describe()}")
        proofs = [("restore proof   ", dataset.restore_proof_max_age_days)]
        if dataset.offsite:
            proofs.append(("off-site opened ", dataset.offsite_proof_days))
        print("\n".join(f"  {name} at most {days} days old" for name, days in proofs))
        # Printed beside the window rather than merged into it. Cadence decides
        # STALENESS; the window above decides whether recovery has ever been
        # demonstrated. A product taking hourly backups nobody has restored
        # passes the first and fails the second.
        print(f"  backup cadence   every {dataset.expected_backup_interval_seconds}s")
        if dataset.external_executor is not None:
            executor = dataset.external_executor
            print(
                f"  executed by      {executor.kind}:{executor.identifier}"
                f"@{executor.version} (signing key {executor.key_id})"
            )
            print(f"  dataset lineage  {dataset.lineage}")
            print(
                "  NO backup step runs for this dataset. Another party executes "
                "recovery, so the plan carries verify_external_recovery_receipt "
                "instead -- a backup step here would attribute to this product "
                "an act it does not perform"
            )
    return EXIT_OK


def _backup_target(args: argparse.Namespace):
    """The declared dataset, its folder and environment, from `[backup]` alone."""
    from .dataset_backup import DEFAULT_ROOT, dataset_folder
    from .spec import load_backup

    document = load_backup(args.descriptor)
    dataset = document.dataset(args.dataset)
    if dataset.kind == "object_store":
        raise PreconditionFailed(
            f"dataset {dataset.code!r} is external object storage, which this "
            "tool does not back up"
        )
    if dataset.server is None and dataset.volume is None:
        raise PreconditionFailed(
            f"dataset {dataset.code!r} declares no [server] or [files] table, so "
            "there is nothing to work with outside a deployment"
        )
    environment = args.environment or document.environment
    if not environment:
        raise PreconditionFailed(
            "no environment: the file declares none, so give --environment. It "
            "keeps one installation's runs apart from another's"
        )
    root = Path(args.root) if args.root else DEFAULT_ROOT
    folder = dataset_folder(root, environment, document.product, dataset.code)
    return document, dataset, environment, root, folder


def _backup_docker(args: argparse.Namespace):  # type: ignore[no-untyped-def,unused-ignore]
    from .dataset_backup import Docker
    from .toolchain import DEFAULT_TOOLS, require_absolute_tool

    return Docker(
        require_absolute_tool(
            args.docker_bin or DEFAULT_TOOLS["docker"], what="docker_bin"
        )
    )


def _volume_here(
    args: argparse.Namespace,
    document: BackupDocument,
    dataset: BackupDataset,
    environment: str,
) -> tuple[str, tuple[str, ...]]:
    """The dataset's Docker volume here and the Compose projects of the app that
    mounts it. A volume of the roles has the name this server gives it: asked at
    every run, so that a run reads what the app uses now."""
    source = dataset.volume
    if source is None:
        raise PreconditionFailed(f"dataset {dataset.code!r} names no volume")
    if source.role_volume is None:
        return source.volume, ()
    here = read_environment(load_server(Path(args.server)), environment)
    if here.product != document.product:
        raise PreconditionFailed(
            f"environment {environment!r} is of {here.product!r}, the file is of "
            f"{document.product!r}"
        )
    return here.volume(source.role_volume), (*here.web_projects, here.work_project)


def _person() -> str:
    import getpass
    import os

    return os.environ.get("SUDO_USER") or getpass.getuser()


def _clear_rehearsals(docker, folder: Path) -> int:
    """Remove what a killed rehearsal of this folder left running."""
    import tempfile

    from .dataset_rehearsal import remove_leftovers

    if not folder.is_dir():
        return 0
    with tempfile.TemporaryFile() as log:
        return remove_leftovers(docker, folder, log, locked=False)


def _key_check(args: argparse.Namespace, *, image_alone: bool = False):
    """`image_alone`: a restore also uses the image to pause outside work."""
    from .dataset_rehearsal import AppKeyCheck

    if bool(args.app_image) != bool(args.key_dir) and not (
        image_alone and args.app_image
    ):
        raise PreconditionFailed("--app-image and --key-dir go together")
    if not args.key_dir:
        return None
    return AppKeyCheck(image=args.app_image, key_dir=Path(args.key_dir))


def _identity(args: argparse.Namespace) -> Path | None:
    return Path(args.identity_file) if args.identity_file else None


def _standing_order(
    args: argparse.Namespace,
    document: BackupDocument,
    environment: str,
    *,
    scheduled_backup: bool = False,
) -> BackupOrder:
    from .backup_order import STANDING, load_order

    return load_order(
        args.authorization or "",
        kind=STANDING,
        product=document.product,
        environment=environment,
        scheduled_backup=scheduled_backup,
    )


def _check_restore_clock(
    args: argparse.Namespace,
    document: BackupDocument,
    environment: str,
    datasets: Sequence[BackupDataset],
    order: BackupOrder,
) -> None:
    """A restore order lasts a day, so a wrong clock matters: compare with the
    second place when it answers, and otherwise say what is being assumed."""
    import tempfile
    import time

    from .backup_offsite import offsite_for
    from .backup_order import CLOCK_SKEW_SECONDS

    for dataset in datasets:
        if not dataset.offsite:
            continue
        try:
            offsite = offsite_for(
                dataset,
                product=document.product,
                environment=environment,
                timeout_seconds=min(args.timeout_seconds, 60),
                restore=True,
                age=_age_bin(args),
            )
            assert offsite is not None  # nosec B101 -- one is declared
            with tempfile.TemporaryFile() as log:
                there = offsite.listing(log)[0]
        except DeploymentFoundationError:
            continue
        if abs(there - time.time()) > CLOCK_SKEW_SECONDS:
            raise PreconditionFailed(
                "this server's clock is more than "
                f"{CLOCK_SKEW_SECONDS} seconds from the second place's"
            )
        return
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    print(
        "the clock is not compared with a second place: this server's time is "
        f"{now}, and the order runs {order.window}"
    )


def _files_to_restore(
    args: argparse.Namespace,
    document: BackupDocument,
    environment: str,
    root: Path,
    datasets: Sequence[BackupDataset],
) -> list[str]:
    """For the restore's dry run: what the run it would take says of files. Only
    the manifests in this server's folder are read."""
    from .dataset_backup import (
        MANIFEST_SUFFIX,
        dataset_folder,
        files_sentence,
        manifests,
    )

    lines = []
    for dataset in datasets:
        if dataset.kind != "postgres":
            continue
        if args.from_offsite:
            lines.append(
                f"{dataset.code}: database only; files: not read (second place)"
            )
            continue
        folder = dataset_folder(root, environment, document.product, dataset.code)
        runs = [(p.name.removesuffix(MANIFEST_SUFFIX), m) for p, m in manifests(folder)]
        if args.run:
            runs = [r for r in runs if r[0] == args.run.removesuffix(MANIFEST_SUFFIX)]
        if not runs:
            lines.append(f"{dataset.code}: database only; files: no run to read here")
            continue
        sound = [r for r in runs if not r[1]["holds"]]
        stem, manifest = (sound or runs)[-1]
        if said := files_sentence(manifest):
            held = " (held)" if manifest["holds"] else ""
            lines.append(f"{dataset.code}: {stem}{held}: {said}")
        if stem != runs[-1][0]:
            lines.append(
                f"{dataset.code}: a newer run is held and is not taken unnamed: "
                f"{runs[-1][0]}"
            )
    return lines


def _list_restorable(
    args: argparse.Namespace,
    document: BackupDocument,
    environment: str,
    root: Path,
    datasets: Sequence[BackupDataset],
) -> None:
    """What a restore order has to name: the runs and each target's identifier."""
    import tempfile

    from .backup_offsite import offsite_for
    from .dataset_backup import MANIFEST_SUFFIX, dataset_folder, manifests
    from .dataset_rehearsal import server_identity

    with tempfile.TemporaryFile() as log:
        for dataset in datasets:
            if args.from_offsite:
                offsite = offsite_for(
                    dataset,
                    product=document.product,
                    environment=environment,
                    timeout_seconds=args.timeout_seconds,
                    restore=True,
                    age=_age_bin(args),
                )
                if offsite is None:
                    raise PreconditionFailed(f"{dataset.code} declares no second place")
                files = offsite.listing(log)[1]
                found = [
                    (name, (files[name].get("record") or {}).get("holds"))
                    for name in sorted(files)
                    if name.endswith(MANIFEST_SUFFIX)
                ]
            else:
                folder = dataset_folder(
                    root, environment, document.product, dataset.code
                )
                found = [(p.name, m["holds"]) for p, m in manifests(folder)]
            for name, holds in found:
                print(f"{dataset.code}: {name}{f' held: {holds}' if holds else ''}")
            assert dataset.server is not None  # nosec B101 -- the caller checked
            try:
                identifier = server_identity(
                    dataset.server,
                    dataset.kind,
                    _backup_docker(args),
                    log,
                    args.timeout_seconds,
                )
            except (DeploymentFoundationError, OSError) as error:
                identifier = f"not readable ({error})"
            print(
                f"{dataset.code}: the server of container "
                f"{dataset.server.container} is {identifier}"
            )


def cmd_backup_rehearse(args: argparse.Namespace) -> int:
    """Restore a run into a throwaway server and compare it."""
    from .backup_offsite import offsite_for
    from .dataset_mongo import NOT_ONE_MOMENT
    from .dataset_rehearsal import (
        DATA_ONLY,
        HELD,
        RESTORABLE,
        rehearse,
        rehearse_offsite,
    )

    document, dataset, environment, root, folder = _backup_target(args)
    source = "the second place" if args.from_offsite else str(folder)
    print(f"{dataset.code}: rehearse the newest run without a hold from {source}")
    if not args.execute:
        print("DRY RUN. Nothing was read or restored. Re-run with --execute.")
        return EXIT_OK
    _standing_order(args, document, environment)
    offsite = None
    if args.from_offsite:
        offsite = offsite_for(
            dataset,
            product=document.product,
            environment=environment,
            timeout_seconds=args.timeout_seconds,
            restore=True,
            age=_age_bin(args),
        )
        if offsite is None:
            raise PreconditionFailed("this dataset declares no second place")
    docker, key_check = _backup_docker(args), _key_check(args)
    held_reason, by = args.accept_held.strip(), _person()
    if offsite is None:
        result = rehearse(
            product=document.product,
            environment=environment,
            dataset=dataset,
            server=dataset.server,
            docker=docker,
            root=root,
            run=args.run,
            held_reason=held_reason,
            by=by,
            key_check=key_check,
            timeout_seconds=args.timeout_seconds,
        )
    else:
        result = rehearse_offsite(
            offsite,
            identity=_identity(args),
            product=document.product,
            environment=environment,
            dataset=dataset,
            server=dataset.server,
            docker=docker,
            root=root,
            run=args.run,
            held_reason=held_reason,
            by=by,
            key_check=key_check,
            timeout_seconds=args.timeout_seconds,
        )
    if result.passed_over:
        print(f"newer held run(s) not taken: {', '.join(result.passed_over)}")
    print(f"backup-rehearse {document.product}/{dataset.code}: {result.outcome}")
    said = f" ({result.files})" if result.files else ""
    if result.outcome == RESTORABLE:
        print(f"restorable: {result.manifest_path.name}{said}")
        if not result.one_moment:
            print(NOT_ONE_MOMENT)
        return EXIT_OK
    headline = {
        DATA_ONLY: "data restored, secrets NOT recoverable",
        HELD: "it restores, but it is not restorable",
    }.get(result.outcome, "the restore FAILED")
    print(f"error: {headline}: {'; '.join(result.problems)}{said}", file=sys.stderr)
    return EXIT_REFUSED


def cmd_backup_restore(args: argparse.Namespace) -> int:
    """Restore the product's databases, or one, and set new role passwords."""
    import tempfile

    from .backup_offsite import offsite_for
    from .backup_order import RESTORE, load_order
    from .dataset_backup import DEFAULT_ROOT
    from .dataset_rehearsal import restore, server_identity
    from .restore_mark import APP_KEY_ROOT, write_restore_mark
    from .spec import load_backup

    document = load_backup(args.descriptor)
    environment = args.environment or document.environment
    if not environment:
        raise PreconditionFailed("no environment: give --environment")
    root = Path(args.root) if args.root else DEFAULT_ROOT
    datasets = (
        [document.dataset(args.dataset)]
        if args.dataset
        else [d for d in document.datasets if d.server is not None]
    )
    if not datasets or any(d.server is None for d in datasets):
        raise PreconditionFailed("there is no dataset with a [server] to restore")
    if args.list:
        _list_restorable(args, document, environment, root, datasets)
        return EXIT_OK
    source = "the second place" if args.from_offsite else str(root)
    for dataset in datasets:
        assert dataset.server is not None  # nosec B101 -- checked above
        print(
            f"{dataset.code}: restore from {source} into database "
            f"{dataset.server.database} in container {dataset.server.container}"
        )
    print(f"new passwords into {args.secrets_dir}")
    if not args.execute:
        for line in _files_to_restore(args, document, environment, root, datasets):
            print(line)
        print("DRY RUN. Nothing was restored. Re-run with --execute.")
        return EXIT_OK
    order = load_order(
        args.authorization or "",
        kind=RESTORE,
        product=document.product,
        environment=environment,
    )
    named = dict(order.runs or {})
    codes = [args.dataset] if args.dataset else sorted(named)
    if other := [code for code in codes if code not in named]:
        raise PreconditionFailed(f"the order does not cover {other}")
    datasets = [document.dataset(code) for code in codes]
    if any(d.server is None for d in datasets):
        raise PreconditionFailed("the order names a dataset with no [server]")
    if args.run and (
        len(codes) != 1
        or args.run.removesuffix(".dmbackup.json")
        != named[codes[0]].removesuffix(".dmbackup.json")
    ):
        raise PreconditionFailed("the order names another run")
    _check_restore_clock(args, document, environment, datasets, order)
    docker = _backup_docker(args)
    with tempfile.TemporaryFile() as log:
        for dataset in datasets:
            assert dataset.server is not None  # nosec B101 -- checked above
            found = server_identity(
                dataset.server, dataset.kind, docker, log, args.timeout_seconds
            )
            if found != order.server:
                raise PreconditionFailed(
                    f"{dataset.code}: this is database server {found}, not the "
                    f"server the order names ({order.server})"
                )
    offsites = None
    if args.from_offsite:
        offsites = {}
        for dataset in datasets:
            offsite = offsite_for(
                dataset,
                product=document.product,
                environment=environment,
                timeout_seconds=args.timeout_seconds,
                restore=True,
                age=_age_bin(args),
            )
            if offsite is None:
                raise PreconditionFailed(f"{dataset.code} declares no second place")
            offsites[dataset.code] = offsite
    marked: list[bool] = []
    mark_dir = Path(args.key_dir or f"{APP_KEY_ROOT}/{document.product}")
    done, remaining = restore(
        mark=lambda: marked.append(write_restore_mark(mark_dir)),
        key_folder=mark_dir,
        replaces=args.replaces,
        order=order,
        product=document.product,
        environment=environment,
        datasets=datasets,
        docker=docker,
        secrets_dir=Path(args.secrets_dir),
        root=root,
        offsites=offsites,
        identity=_identity(args),
        run=args.run,
        held_reason=args.accept_held.strip(),
        by=_person(),
        key_check=_key_check(args, image_alone=True),
        app_image=args.app_image,
        data_only=args.data_only,
        timeout_seconds=args.timeout_seconds,
    )
    if marked != [True]:
        print(
            f"notice: no app key folder at {mark_dir}, so no restore mark was "
            "written; copying between apps will not notice the data went back",
            file=sys.stderr,
        )
    if args.data_only:
        print("data only: stored passwords and keys cannot be recovered")
    if args.replaces:
        print(f"Don't open {args.replaces} for work again.")
    for code, path in done.runs.items():
        if done.passed_over.get(code):
            print(f"{code}: newer held run(s) not taken: {done.passed_over[code]}")
        print(f"{code}: restored {path.name}")
        if done.paused[code]:
            print(
                f"{code}: outside work is paused until `dotmac-app-key "
                "confirm-restore` (without --apply it says what to type)"
            )
        else:
            print(f"{code}: pause skipped, this app has no app keys")
    for role, path in done.passwords.items():
        print(f"new password for {role} written to {path}")
    if remaining:
        print(
            "error: data restored, secrets NOT recoverable: do not open the app: "
            + "; ".join(remaining),
            file=sys.stderr,
        )
        return EXIT_REFUSED
    return EXIT_OK


def cmd_backup_restore_files(args: argparse.Namespace) -> int:
    """A run of files into a new volume. Nothing that exists is written."""
    from .volume_backup import restore_into_new

    document, dataset, environment, root, _ = _backup_target(args)
    if dataset.volume is None:
        raise PreconditionFailed(f"dataset {dataset.code!r} has no [files] table")
    print(f"{dataset.code}: restore {args.run} into new volume {args.into}")
    if not args.execute:
        print("DRY RUN. Nothing was read or restored. Re-run with --execute.")
        return EXIT_OK
    count = restore_into_new(
        product=document.product,
        environment=environment,
        dataset=dataset,
        docker=_backup_docker(args),
        into=args.into,
        run=args.run,
        root=root,
        timeout_seconds=args.timeout_seconds,
    )
    print(
        f"{count} file(s) restored and compared. The app still uses its old "
        "volume. When you have looked, name the new one under [volumes] in "
        "environment.toml and start the app again: the backup follows it."
    )
    return EXIT_OK


def cmd_monitoring_render(args: argparse.Namespace) -> int:
    """The collector's configuration and the monitoring server's rules."""
    from .monitoring_collector import (
        Scraped,
        central_dashboard,
        central_rules,
        collector_config,
    )

    scraped = []
    for item in args.read:
        parts = item.split(",")
        if len(parts) != 3:
            raise PreconditionFailed("--read takes JOB,INSTANCE,HOST:PORT")
        scraped.append(Scraped(*parts))
    out = Path(args.output_dir)
    files = {
        "config.alloy": collector_config(args.server, scraped, args.extra_name),
        "dotmac-apps.rules.yml": central_rules(
            args.expect or sorted({each.instance for each in scraped})
        ),
        "dotmac-apps.dashboard.json": central_dashboard(),
    }
    for name, text in files.items():
        if not args.execute:
            print(f"# {out / name}\n{text}")
            continue
        out.mkdir(parents=True, exist_ok=True)
        (out / name).write_text(text, "utf-8")
        print(f"wrote {out / name}")
    if not args.execute:
        print("DRY RUN. Nothing was written. Re-run with --execute.")
    return EXIT_OK


def _with_files(  # type: ignore[no-untyped-def]
    result,
    dataset: BackupDataset,
    datasets: Sequence[BackupDataset],
    root: str | None,
    environment: str,
    product: str,
):
    """The newest local run's sentence on files, on its health."""
    from dataclasses import replace

    from .dataset_backup import (
        dataset_folder,
        files_in_no_backup,
        files_not_named,
        files_sentence,
        manifests,
    )

    if dataset.kind != "postgres":
        return result
    if not root:
        return replace(result, files="database only; files: not read here")
    runs = manifests(dataset_folder(Path(root), environment, product, dataset.code))
    if not runs:
        return result
    newest = runs[-1][1]
    # Said while the hold stands, not after somebody has ended it.
    held = any(str(h).startswith("files-outside:") for h in newest["holds"])
    problems = result.problems
    if files_not_named(datasets, uploads=held):
        problems = (*problems, "files-not-named")
    return replace(
        result,
        problems=problems,
        files=files_sentence(newest),
        files_unbacked=files_in_no_backup(newest),
    )


def cmd_backup_health(args: argparse.Namespace) -> int:
    """Read the second place and report. Changes nothing but the report files."""
    import tempfile
    from dataclasses import replace

    from .backup_health import (
        DatasetHealth,
        assess,
        local_health,
        with_space,
        write_alert_rules,
        write_reports,
    )
    from .backup_offsite import offsite_for
    from .dataset_backup import dataset_folder
    from .spec import load_backup

    document = load_backup(args.descriptor)
    environment = args.environment or document.environment
    if not environment:
        raise PreconditionFailed("no environment: give --environment")
    left: set[str] = set()
    if args.root:
        # On the database's own server, this check also clears what a killed
        # rehearsal left running, and says so.
        for dataset in document.datasets:
            folder = dataset_folder(
                Path(args.root), environment, document.product, dataset.code
            )
            if _clear_rehearsals(_backup_docker(args), folder):
                left.add(dataset.code)
    datasets = [
        d for d in document.datasets if d.server is not None or d.volume is not None
    ]
    if not datasets:
        raise PreconditionFailed("the file declares no dataset this tool backs up")

    def report(found: list[DatasetHealth]) -> None:
        write_reports(
            found,
            product=document.product,
            environment=environment,
            status_file=Path(args.status_file),
            metrics_file=Path(args.metrics_file) if args.metrics_file else None,
            check_interval_seconds=args.check_interval_seconds,
        )

    if args.rules_file:
        write_alert_rules(
            Path(args.rules_file),
            product=document.product,
            environment=environment,
            datasets=[d.code for d in datasets],
            check_interval_seconds=args.check_interval_seconds,
        )
    # "Not well" first: a check that dies must not leave the last good answer.
    report([DatasetHealth(d.code, ("check-not-finished",)) for d in datasets])
    results = []
    with tempfile.TemporaryFile() as log:
        for dataset in datasets:
            try:
                offsite = offsite_for(
                    dataset, product=document.product, environment=environment
                )
            except PreconditionFailed:
                offsite = None
            local = (
                dataset_folder(
                    Path(args.root), environment, document.product, dataset.code
                )
                if args.root
                else None
            )
            results.append(
                assess(dataset, offsite, log, folder=local)
                if offsite is not None
                else local_health(dataset.code, local)
            )
    if args.warn_nights < 1:
        raise PreconditionFailed("--warn-nights is at least 1")
    results = with_space(results, warn_nights=args.warn_nights)
    results = [
        _with_files(
            result, dataset, document.datasets, args.root, environment, document.product
        )
        for result, dataset in zip(results, datasets, strict=True)
    ]
    results = [
        replace(r, problems=(*r.problems, "rehearsal-left-a-copy"))
        if r.dataset in left and "rehearsal-left-a-copy" not in r.problems
        else r
        for r in results
    ]
    report(results)
    for result in results:
        well = "files not known" if result.files_unbacked else "well"
        print(
            f"backup-health {document.product}/{result.dataset}: "
            f"{', '.join(result.problems) or well}"
            f"{f' ({result.files})' if result.files else ''}"
        )
    return EXIT_REFUSED if any(r.problems for r in results) else EXIT_OK


def _age_bin(args: argparse.Namespace) -> str:
    from .backup_age import AGE_BIN

    return args.age_bin or AGE_BIN


def cmd_backup_run(args: argparse.Namespace) -> int:
    """One dataset's capture. Reads only the file's `[backup]` table."""
    from .backup_health import report_attempt
    from .backup_offsite import apply_retention, offsite_for, send_pending
    from .dataset_backup import (
        GLOBALS_EXIT,
        BackupRun,
        files_in_no_backup,
        files_sentence,
        known_databases,
        run_backup,
    )
    from .dataset_mongo import NOT_ONE_MOMENT
    from .volume_backup import run_volume_backup

    document, dataset, environment, root, folder = _backup_target(args)
    if dataset.volume is not None:
        volume, projects = _volume_here(args, document, dataset, environment)
        print(f"{dataset.code}: files of volume {volume}, into {folder}")
    else:
        print(
            f"{dataset.code}: database {dataset.server.database} in container "
            f"{dataset.server.container}, into {folder}"
        )
    if not args.execute:
        print("DRY RUN. Nothing was read or written. Re-run with --execute.")
        if dataset.offsite_recipients_fault:
            raise PreconditionFailed(
                f"the copy would be refused: {dataset.offsite_recipients_fault}"
            )
        return EXIT_OK
    order = _standing_order(args, document, environment, scheduled_backup=True)
    if order.run_out:
        print(f"the order ran out ({order.window}): nothing old is removed")
    offsite = offsite_for(
        dataset,
        product=document.product,
        environment=environment,
        timeout_seconds=args.timeout_seconds,
        age=_age_bin(args),
    )
    done: list[str] = []

    def copy_and_clean(run: BackupRun) -> None:
        if offsite is not None:
            done.extend(f"copied {s}" for s in send_pending(folder, offsite))
        elif dataset.offsite_recipients_fault:
            # Keys and no `offsite` line: somebody expects a copy.
            raise StepFailed(
                "offsite", f"not copied: {dataset.offsite_recipients_fault}"
            )
        if order.run_out:
            return
        done.extend(
            f"removed {s}"
            for s in apply_retention(
                folder,
                dataset,
                needs_offsite=offsite is not None,
                order_not_after=order.not_after,
            )
        )

    accept = {}
    for item in args.accept:
        hold, _, reason = item.partition("=")
        if not hold or not reason.strip():
            raise PreconditionFailed("--accept takes HOLD=reason")
        accept[hold] = reason.strip()
    docker = _backup_docker(args)
    leftovers = _clear_rehearsals(docker, folder)
    outcome, step = "failed", "unknown"
    try:
        if dataset.volume is not None:
            run = run_volume_backup(
                after=copy_and_clean,
                product=document.product,
                environment=environment,
                dataset=dataset,
                volume=volume,
                projects=projects,
                docker=docker,
                root=root,
                timeout_seconds=args.timeout_seconds,
                reserve_bytes=args.reserve_mb * 1024 * 1024,
            )
        else:
            run = run_backup(
                after=copy_and_clean,
                known=known_databases(document.datasets, dataset.server.container),
                accept=accept,
                accepted_by=_person() if accept else "",
                datasets=document.datasets,
                product=document.product,
                environment=environment,
                dataset=dataset,
                server=dataset.server,
                docker=docker,
                root=root,
                timeout_seconds=args.timeout_seconds,
                reserve_bytes=args.reserve_mb * 1024 * 1024,
            )
        outcome, step = ("held" if run.holds else "ok"), ""
    except StepFailed as error:
        step = error.step
        # One line per run for the server's journal, failures included.
        print(f"backup-run {document.product}/{dataset.code}: FAILED")
        if error.step == "offsite" or error.exit_code != GLOBALS_EXIT:
            raise
        print(f"error: {error}", file=sys.stderr)
        return GLOBALS_EXIT
    finally:
        report_attempt(
            folder,
            offsite,
            outcome=outcome,
            step=step,
            order_not_after=order.not_after,
            leftovers=leftovers,
            reserve_bytes=args.reserve_mb * 1024 * 1024,
        )
    state = "complete"
    if run.holds:
        state = "incomplete"
    elif files_in_no_backup(run.manifest):
        state = "database only, not the files"
    if said := files_sentence(run.manifest):
        state = f"{state} ({said})"
    print(f"backup-run {document.product}/{dataset.code}: {state}")
    print(f"kept: {run.manifest_path}")
    for name in run.manifest.get("kept_databases", {}):
        print(f"notice: database {name} was left by a restore and is not backed up")
    if not run.manifest.get("one_moment", True):
        print(NOT_ONE_MOMENT)
    for line in done:
        print(line)
    if run.holds:
        print(
            f"error: the run is kept, but {list(run.holds)}. Nothing is deleted "
            "until this is put right, or accepted with --accept HOLD=reason",
            file=sys.stderr,
        )
        return EXIT_HELD
    return EXIT_OK


def cmd_restore_rehearsal(args: argparse.Namespace) -> int:
    from .backup import restore_rehearsal

    spec = _load(args.descriptor)
    codes = [args.dataset] if args.dataset else [d.code for d in spec.backup_datasets]
    if not codes:
        print("no backup dataset is declared", file=sys.stderr)
        return EXIT_REFUSED
    for code in codes:
        rehearsal = restore_rehearsal(spec, code)
        print(rehearsal.describe())
        print(
            "  the target MUST be disposable and destroyed afterwards. A "
            "rehearsal that restores anywhere the product can reach is not a "
            "rehearsal, it is a restore"
        )
    if not args.execute:
        print(
            "\nCONTRACT ONLY. Nothing was executed. Re-run with --execute "
            "--manifest PATH to drive the restore procedure against the "
            "assembly's recovery session."
        )
        return EXIT_OK
    return _execute_restore_rehearsal(args, spec)


def _execute_restore_rehearsal(
    args: argparse.Namespace, spec: ProductDeploymentSpec
) -> int:
    """Drive `RESTORE_PROCEDURE` against the assembly's recovery session.

    NO `ExecutionGrant`, and the premise is enforceable rather than asserted:
    this executor acts only on a target it created itself through
    `create_fresh_target`, and `RecoveryEffects` has no method that names,
    reaches or mutates a running deployment. `deploy` and `rollback` need a
    grant because `Executor` mutates the product host; this cannot.

    That premise stops exactly where the act does. Recovering a FAILED
    PRODUCTION SYSTEM mutates something that already exists and needs the whole
    chain — an authorization binding, the replay coordinate, a settleable signed
    result. That separate production-recovery subject is not this command's.

    `recover` is deliberately absent from `authorization.OPERATIONS`, and it is
    NOT scheduled to return merely because that capability lands: the vocabulary
    divergence with Control is Control's to repair, and the reasoning is at that
    constant rather than restated here.
    """
    from .execution_bindings import ENTRY_POINT_GROUP
    from .recovery import load_manifest
    from .recovery_execution import (
        SESSION_ABSENT,
        RecoveryExecutor,
        RecoverySession,
    )

    if not args.manifest:
        raise PreconditionFailed(
            "--execute requires --manifest naming the recovery bundle manifest "
            "to rehearse. The procedure is derived from the bundle, so a "
            "rehearsal with no manifest has nothing to drive"
        )
    manifest = load_manifest(Path(args.manifest).read_text(encoding="utf-8"))

    bindings = _load_bindings(args)
    factory = getattr(bindings, "build_recovery_session", None) if bindings else None
    if factory is None:
        raise PreconditionFailed(
            "a restore rehearsal needs a RecoverySession and this facility "
            "cannot build one: it ships no database driver, opens no socket, "
            "and deliberately parses no bundle bytes, so the SOURCE "
            "CatalogEvidence a restore is compared against can only come from "
            "the assembly that captured it. Install the assembly's bindings "
            f"distribution (one {ENTRY_POINT_GROUP!r} entry point) declaring "
            "`build_recovery_session`. Refusing rather than rehearsing against "
            "an empty source catalogue, which compares clean against an empty "
            "restored one and would report a created database as a proved "
            "recovery",
            code=SESSION_ABSENT,
        )

    session = factory(spec, manifest)
    if not isinstance(session, RecoverySession):
        raise PreconditionFailed(
            f"build_recovery_session returned {type(session).__name__}, not a "
            "RecoverySession. The typed object is the contract; a look-alike "
            "is exactly what the type exists to refuse"
        )

    try:
        outcome = RecoveryExecutor(
            spec,
            manifest,
            session.effects,
            source_evidence=session.source_evidence,
            product_image=session.product_image,
            # This isolated path reads only its own installation-fixed
            # provider. Unwired assemblies still refuse before target creation
            # or effects.
            admission_provider=_restore_rehearsal_admission_provider(bindings),
        ).run(session.bundle)
    except BaseException as exc:
        # `run` attaches "target DESTROYED" / "target NOT DESTROYED" to every
        # exception that leaves it after a target existed; `main` prints only
        # the message, so say it here before re-raising.
        for note in getattr(exc, "__notes__", ()):
            if isinstance(note, str) and note.startswith("target "):
                print(f"  {note}", file=sys.stderr)
        raise

    print()
    for step in outcome.steps_completed:
        print(f"  ok    {step}")
    if outcome.destroyed:
        print("  target DESTROYED")
    if outcome.destroy_failed:
        print(f"  target NOT DESTROYED: {outcome.destroy_error}", file=sys.stderr)
    for finding in outcome.findings:
        print(f"  finding: {finding}", file=sys.stderr)
    if outcome.proved and not outcome.destroy_failed:
        print("\nRESTORE REHEARSAL PROVED")
        return EXIT_OK
    print(f"\nRESTORE REHEARSAL REFUSED: {outcome.failure}", file=sys.stderr)
    return EXIT_REFUSED


def cmd_recovery_bundle(args: argparse.Namespace) -> int:
    """Describe the bundle a proved recovery needs, or adjudicate one in hand.

    With no `--manifest` this PRINTS the contract: every component, what its
    digest covers, and what its absence means. With one, it reads the manifest
    and either produces the ordered restore procedure or refuses — and the
    refusal an operator will actually meet is "this is a database-only dump".
    """
    from .recovery import COMPONENTS, REQUIRED_COMPONENTS, load_manifest, restore_plan

    spec = _load(args.descriptor)
    if spec.database is None:
        print(
            "the descriptor declares no [database] contract, so there is nothing "
            "to check a recovery against. A product cannot prove a restore "
            "without first saying which roles, schemas and isolation invariants "
            "its database has",
            file=sys.stderr,
        )
        return EXIT_REFUSED

    if not args.manifest:
        print(f"recovery bundle contract for {spec.product}")
        print(f"  postgres major   {spec.database.postgres_major}")
        print(f"  declared roles   {[r.name for r in spec.database.roles]}")
        print(f"  invariants       {[i.code for i in spec.database.isolation]}")
        print(f"  tablespaces      {spec.database.tablespaces}")
        print("  components:")
        for component in REQUIRED_COMPONENTS:
            detail = COMPONENTS[component]
            print(f"    {component.value}")
            print(f"      digest covers  {detail.covers}")
            print(f"      absent means   {detail.absent_means}")
        return EXIT_OK

    manifest = load_manifest(Path(args.manifest).read_bytes())
    steps = restore_plan(spec, manifest)
    print(f"bundle {manifest.sha256_digest()}")
    print(f"  product          {manifest.product}")
    print(f"  postgres major   {manifest.postgres_major}")
    print(f"  role closure     {sorted(manifest.role_closure)}")
    print(f"  migration heads  {list(manifest.migration_heads)}")
    print("  restore procedure:")
    for step in steps:
        print(f"    {step.order:>2}. {step.what}")
        print(f"        refuses: {step.refuses}")
    return EXIT_OK


def cmd_observe(args: argparse.Namespace) -> int:
    from .telemetry import RESOURCE_ATTRIBUTES, resource_attributes

    spec = _load(args.descriptor)
    print(f"required resource attributes: {list(RESOURCE_ATTRIBUTES)}")
    for role in spec.startup_order:
        attributes = resource_attributes(
            spec,
            role=role,
            deployment_id=args.deployment_id or "unset",
            host=args.host or "unset",
        )
        print(f"\n{role}:")
        print(f"  OTEL_RESOURCE_ATTRIBUTES={attributes.as_otel_env()}")
    return EXIT_OK


def cmd_ingress_policy(args: argparse.Namespace) -> int:
    """The NON-MUTATING projection: what this descriptor exposes, and its digest.

    Nothing here touches a host, a socket or a firewall. It is the value a
    product's CI prints for review and the value `dotmac-deployment-control`
    places inside `desired_spec` so that ingress enters `plan_digest`.
    """
    from .ingress import PROVIDERS
    from .policy import (
        build_edge_plan,
        build_firewall_plan,
        ingress_policy_document,
        public_endpoint_tokens,
    )

    spec = _load(args.descriptor)
    canonical = spec.to_canonical_document()
    document = ingress_policy_document(spec)
    digest = canonical.sha256_digest()
    if args.format == "digest":
        print(digest)
        return EXIT_OK
    if args.format == "json":
        print(json.dumps({"digest": digest, "document": document}, indent=2))
        return EXIT_OK

    print(f"{document['schema']} (facility {canonical.foundation_version})")
    print(f"{canonical.schema} digest: {digest}")
    print("\npublications:")
    if not document["publications"]:
        print("  (none declared)")
    for publication in document["publications"]:
        # The MATERIAL name, because the document holds no resolved address.
        # A loopback publication needs none — its literal is derived from
        # exposure plus family — so it prints as `derived`.
        binds = (
            ", ".join(
                f"{entry['family']}={entry['material'] or 'derived'}"
                for entry in publication["binds"]
            )
            or "no socket"
        )
        print(
            f"  {publication['role']} {publication['host_port']}"
            f"/{publication['protocol']} exposure={publication['exposure']} "
            f"family={publication['address_family']} -> {binds}"
        )
    print("\nedge:")
    edge = document["edge"]
    if not edge["declared"]:
        print("  (none declared)")
    else:
        print(f"  host={edge['host']} exposure={edge['exposure']}")
        for endpoint in build_edge_plan(spec):
            print(f"    {endpoint.path} -> {endpoint.role}:{endpoint.upstream_port}")
    print("\nderived firewall plan (defense in depth, never the primary control):")
    rules = build_firewall_plan(spec)
    if not rules:
        print("  (nothing routable to filter)")
    for rule in rules:
        print(f"  {rule.family} {rule.chain}: {rule.render()}")
    print("\npublic endpoints:")
    for token in public_endpoint_tokens(spec):
        print(f"  {token}")
    if not public_endpoint_tokens(spec):
        print("  (none)")
    if args.providers:
        print("\nprovider capability matrix:")
        for code in sorted(PROVIDERS):
            capability = PROVIDERS[code]
            print(
                f"  {code}: families={sorted(capability.families)} "
                f"protocols={sorted(capability.protocols)} "
                f"authentication={sorted(capability.authentications)} "
                f"source_policy={capability.enforces_source_policy} "
                f"tls={capability.enforces_tls}"
            )
            print(f"      {capability.note}")
    return EXIT_OK


def cmd_exposure_apply(args: argparse.Namespace) -> int:
    """Report whether this host ALREADY matches the declared exposure.

    ## Why this no longer applies anything

    It used to. `--execute` drove `exposure.ExposureTransaction`, which took
    its own lock, recreated the product's containers, replaced this product's
    rules in `DOCKER-USER` and `INPUT`, re-observed, verified and compensated —
    a complete deployment procedure against a production host, reached through
    a subcommand with **no `--authorization` flag in its parser at all**. Every
    other mutating path in this facility requires a Control receipt, an
    `ExecutionGrant` that only `authorize_v3()` can issue, and a frozen plan
    digest recomputed before the first effect. This one required a boolean the
    operator supplied to themselves, which is precisely the advisory
    authorization `authorization.py` was written to abolish.

    Adding `--authorization` here would have been the smaller change and the
    wrong one: it would have left two executors, one of them re-deriving its
    own ordering and its own compensation. So the ACT moved to
    `Executor._reconcile_exposure`, driven from
    the authorized execution plan's exposure reconciliations, under the caller's
    lock, and this subcommand keeps the half that was always safe — looking.

    Looking is not a lesser capability. It answers "would this host pass?"
    without touching it, and `exposure-verify` answers the same question
    off-host from recorded text months later. What is gone is the ability to
    change a shared firewall chain because someone typed a flag.
    """
    from .exposure import verify_exposure
    from .providers.compose_host import _default_runner
    from .providers.exposure_host import ComposeHostExposureEffects

    spec = _load(args.descriptor)
    effects = ComposeHostExposureEffects(
        spec, deploy_dir=args.deploy_dir, runner=_default_runner
    )
    report = verify_exposure(spec, effects.observe())
    print(f"OBSERVED ONLY — nothing applied. descriptor {report.descriptor_digest}")
    _print_exposure_report(report)
    return EXIT_OK if report.ok else EXIT_REFUSED


def _print_exposure_report(report: VerificationReport) -> None:
    from .exposure import Severity

    for token in report.verified:
        print(f"  ok       {token}")
    for finding in report.findings:
        marker = "REFUSED" if finding.severity is Severity.REFUSE else "note   "
        print(f"  {marker}  [{finding.code}] {finding.detail}")


def cmd_exposure_verify(args: argparse.Namespace) -> int:
    """Verify RECORDED host output against the declared exposure.

    Off-host on purpose. The inputs are the text an operator already has —
    `ss -tlnp`, a process listing, `iptables-save` and `ip6tables-save` — so
    the same verifier that runs during an apply can be replayed against an
    incident's pasted output months later, with no host present and nothing
    mutated.
    """
    from .exposure import Severity, observation_from_text, verify_exposure

    spec = _load(args.descriptor)
    saves: dict[str, str] = {}
    if args.iptables_v4:
        saves["ipv4"] = Path(args.iptables_v4).read_text(encoding="utf-8")
    if args.iptables_v6:
        saves["ipv6"] = Path(args.iptables_v6).read_text(encoding="utf-8")
    observation = observation_from_text(
        socket_listing=(
            Path(args.sockets).read_text(encoding="utf-8") if args.sockets else ""
        ),
        process_listing=(
            Path(args.processes).read_text(encoding="utf-8") if args.processes else ""
        ),
        iptables_save=saves,
        closed_port_behaviour=args.closed_port_behaviour,
    )
    report = verify_exposure(spec, observation)
    print(f"descriptor digest: {report.descriptor_digest}")
    for token in report.verified:
        print(f"  ok       {token}")
    for finding in report.findings:
        marker = "REFUSED" if finding.severity is Severity.REFUSE else "note   "
        print(f"  {marker}  [{finding.code}] {finding.detail}")
    if not report.ok:
        return EXIT_REFUSED
    if not report.verified:
        # Not a pass. A verifier with nothing to verify reports green for the
        # wrong reason, and "no findings" over an empty binding set is exactly
        # the shape of a check that has silently stopped looking.
        print(
            "error: no declared publication was verified — the descriptor "
            "declares none, or the observation was empty. Green over an empty "
            "set is not a proof",
            file=sys.stderr,
        )
        return EXIT_REFUSED
    return EXIT_OK


def cmd_drift(args: argparse.Namespace) -> int:
    from .drift import Observation, compare

    spec = _load(args.descriptor)
    observed = json.loads(Path(args.observed).read_text(encoding="utf-8"))
    assets = _rendered_assets(spec, _thresholds(args.thresholds))
    from hashlib import sha256

    approved = {
        name: "sha256:" + sha256(content.encode("utf-8")).hexdigest()
        for name, content in assets.items()
    }
    report = compare(
        spec,
        Observation(
            role_image_digests=observed.get("role_image_digests", {}),
            config_digests=observed.get("config_digests", {}),
            manifest_digest=observed.get("manifest_digest", ""),
        ),
        approved_config_digests=approved,
        approved_image_digest=observed.get("approved_image_digest", ""),
    )
    sys.stdout.write(report.render())
    return EXIT_OK if report.clean else EXIT_REFUSED


# Not registered: `rollback` is `app rollback` now. Removed with the old engine.
def cmd_rollback(args: argparse.Namespace) -> int:
    from .engine.plan import build_plan, steps_for_rollback

    spec = _load(args.descriptor)
    plan = build_plan(spec, previous_image=args.previous_image or "")
    steps = steps_for_rollback(plan)
    if not steps:
        print(f"rollback REFUSED: {plan.rollback_reason}", file=sys.stderr)
        if not spec.migration.is_online:
            print(
                "Recovery for a maintenance_required release is a restore from "
                "the pre-migration backup. A migration is never automatically "
                "downgraded: `downgrade()` correctness is an assumption no "
                "deployment tool may make on a production database.",
                file=sys.stderr,
            )
        return EXIT_REFUSED
    print(f"rollback permitted: {plan.rollback_reason}\n")
    for index, step in enumerate(steps, start=1):
        print(f"{index}. {step.kind.value} — {step.description}")
    if not args.execute:
        print("\nDRY RUN. Nothing was executed. Re-run with --execute to roll back.")
        return EXIT_OK

    _require_execution_arguments(args, "rollback")

    from .engine.lock import deployment_lock
    from .engine.run import Executor
    from .execution_plan import HostPrestateV1, render_execution_plan

    # A SEPARATE grant from the deploy's. One approval that covered both would
    # let a single decision make a change and then erase it.
    bindings = _load_bindings(args)
    effects = _build_effects(spec, args, bindings=bindings)
    Executor._require_provider_descriptor(
        effects, spec, spec.to_canonical_document().sha256_digest()
    )
    # A SEPARATE plan too, and for the same reason: one descriptor yields a
    # different plan per operation, so a deploy's frozen digest must not
    # recompute equal to a rollback's.
    base_plan = render_execution_plan(
        spec,
        plan,
        target=args.target,
        operation="rollback",
        descriptor_digest=str(spec.to_canonical_document().sha256_digest()),
        prestate=HostPrestateV1.from_observations(effects.observe_roles()),
        application_profile_digest=_application_profile_digest(),
    )
    execution_plan = _render_local_execution_plan_v3(base_plan, bindings=bindings)
    grant = _require_grant(
        args, spec, "rollback", execution_plan=execution_plan, bindings=bindings
    )
    executor = Executor(
        spec,
        effects,
        grant,
        execution_plan=execution_plan,
        evidence_policy=bindings.evidence_policy if bindings else None,
        evidence_verifier=bindings.evidence_verifier if bindings else None,
        recovery_verifier=bindings.recovery_verifier if bindings else None,
        exposure_effects=_build_exposure_effects(spec, args, bindings=bindings),
        # Same rule as `cmd_deploy`: admission only from the discovered
        # bindings via the helper; refusing provider when none declared.
        admission_provider=_deployment_admission_provider(bindings),
    )
    # Same rule as `cmd_deploy`: the lock wraps the whole run, and the hold is
    # handed to it rather than asserted around it.
    with deployment_lock(
        spec.product,
        label=f"dotmac-deploy rollback {plan.previous_image}",
        directory=args.lock_dir,
    ) as held:
        outcome = executor.rollback(plan, lock=held)
    print()
    _print_outcome(outcome)
    if outcome.succeeded:
        print(f"\nROLLED BACK to {plan.previous_image}")
        return EXIT_OK
    failed = outcome.failed_step.value if outcome.failed_step else "(unknown step)"
    print(f"\nROLLBACK REFUSED at {failed}: {outcome.failure}", file=sys.stderr)
    return EXIT_REFUSED


def _print_outcome(outcome: DeploymentOutcome) -> None:
    """The step-by-step record every executed run prints, deploy or rollback."""
    for record in outcome.records:
        status = "ok" if record.ok else "FAILED"
        print(f"{record.kind.value:<24} {status:<6} {record.detail}")
    for note in outcome.notes:
        print(f"NOTE  {note}")
    print(f"evidence: {outcome.evidence_path or '(not written; see notes)'}")


def cmd_preflight(args: argparse.Namespace) -> int:
    from .engine.plan import build_plan

    spec = _load(args.descriptor)
    plan = build_plan(spec)
    print(f"{len(plan.gate_steps)} gate(s) run before anything is mutated:\n")
    for index, step in enumerate(plan.gate_steps, start=1):
        print(f"{index}. {step.kind.value}: {step.description}")
        if step.command:
            print(f"   $ {' '.join(step.command)}")
    return EXIT_OK


def cmd_migrate(args: argparse.Namespace) -> int:
    spec = _load(args.descriptor)
    migration = spec.migration
    print(f"command          {' '.join(migration.command)}")
    print(f"owner material   {migration.owner_material}")
    print(f"expected heads   {list(migration.expected_heads)}")
    print(f"compatibility    {migration.compatibility}")
    print(
        f"lock             {migration.lock_timeout_seconds}s, "
        f"{migration.lock_retries} attempt(s), retried ONLY on lock contention"
    )
    if not migration.is_online:
        print(
            "\nThis release is maintenance_required. Ingress, the application, "
            "every worker and the scheduler stop BEFORE DDL, and the previous "
            "image is NOT a valid rollback target afterwards."
        )
    return EXIT_OK


# ── argument parsing ────────────────────────────────────────────────────────


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dotmac-deploy",
        description=(
            "Build- and deploy-time facility for Dotmac product assemblies. "
            "Reads deploy/product.toml (ProductDeploymentSpec.v1 or .v2)."
        ),
    )
    parser.add_argument(
        "-f",
        "--descriptor",
        default=DEFAULT_DESCRIPTOR,
        help=f"default {DEFAULT_DESCRIPTOR}",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add(
        name: str,
        handler: Callable[[argparse.Namespace], int],
        help_text: str,
    ) -> argparse.ArgumentParser:
        child = sub.add_parser(name, help=help_text)
        child.set_defaults(handler=handler)
        return child

    add("validate", cmd_validate, "parse and validate the descriptor")

    render = add("render", cmd_render, "render every deployment asset")
    render.add_argument("--check", action="store_true", help="fail on any difference")
    render.add_argument("-o", "--output-dir", default=DEFAULT_OUTPUT_DIR)
    render.add_argument("--thresholds", help="JSON file of alert thresholds")

    monitor = add(
        "monitoring-render",
        cmd_monitoring_render,
        "the collector's configuration and the central rules (DRY RUN unless "
        "--execute)",
    )
    monitor.add_argument("--server", required=True, help="this server's name")
    monitor.add_argument(
        "--read", action="append", required=True, metavar="JOB,INSTANCE,HOST:PORT"
    )
    monitor.add_argument(
        "--expect",
        action="append",
        default=[],
        help="every instance, on every server, that must report",
    )
    monitor.add_argument("--extra-name", action="append", default=[])
    monitor.add_argument("-o", "--output-dir", required=True)
    monitor.add_argument("--execute", action="store_true")

    audit = add(
        "image-audit", cmd_image_audit, "audit a built image against the contract"
    )
    audit.add_argument("reference")
    audit.add_argument("--inspect", required=True, help="`docker image inspect` JSON")
    audit.add_argument(
        "--history", help="JSON array of `docker history` CreatedBy strings"
    )
    audit.add_argument("--layers", help="newline-separated filesystem listing")

    add("preflight", cmd_preflight, "show the gates that run before any mutation")
    add("migrate", cmd_migrate, "show the migration contract")
    add("backup", cmd_backup, "show the backup policy and what verification means")

    capture = add(
        "backup-run",
        cmd_backup_run,
        "back up one declared dataset (DRY RUN unless --execute)",
    )
    capture.add_argument("--reserve-mb", type=int, default=1024)
    capture.add_argument(
        "--server",
        default=DEFAULT_SERVER,
        help="the server's own file, which says the name of a volume of the roles; "
        f"default {DEFAULT_SERVER}",
    )
    capture.add_argument(
        "--accept",
        action="append",
        default=[],
        metavar="HOLD=reason",
        help="accept one named hold; who and why are recorded",
    )
    check = add(
        "backup-health",
        cmd_backup_health,
        "report whether the second place holds a recent, rehearsed copy",
    )
    check.add_argument("--status-file", required=True)
    check.add_argument("--metrics-file")
    check.add_argument("--rules-file", help="write the alarm rules here")
    check.add_argument(
        "--warn-nights",
        type=int,
        default=7,
        help="good nights the space alarm leaves (default 7)",
    )
    check.add_argument(
        "--check-interval-seconds",
        type=int,
        default=3600,
        help="how often this runs; overdue after twice that",
    )
    check.add_argument("--environment", help="default: the file's own")
    check.add_argument("--root", help="local runs, when checked on their server")
    check.add_argument("--docker-bin", default="", help="absolute path to docker")
    restore = add(
        "backup-rehearse",
        cmd_backup_rehearse,
        "restore the newest run into a throwaway server (DRY RUN unless --execute)",
    )
    onto = add(
        "backup-restore",
        cmd_backup_restore,
        "restore onto a new, empty server, run as root (DRY RUN unless --execute)",
    )
    onto.add_argument(
        "--secrets-dir", required=True, help="where new role passwords are written"
    )
    onto.add_argument(
        "--replaces",
        default="",
        help="<container>/<database> being replaced, its app stopped: the highest "
        "document numbers are read there first",
    )
    for child in (restore, onto):
        child.add_argument(
            "--app-image",
            help="the app image: checks the keys; a restore pauses outside work",
        )
        child.add_argument(
            "--key-dir", help="key files restored from the separately kept copy"
        )
    for child in (restore, onto):
        child.add_argument("--run", help="a run by name; default: newest not held")
        child.add_argument(
            "--accept-held", default="", help="why a held run named by --run is used"
        )
        child.add_argument(
            "--from-offsite",
            action="store_true",
            help="fetch from the second place with the restore login",
        )
        child.add_argument(
            "--identity-file",
            help="the age opening key, a file only you can read, for this run",
        )
    onto.add_argument("--list", action="store_true", help="name the local runs")
    onto.add_argument(
        "--data-only",
        action="store_true",
        help="restore without the app keys: stored passwords and keys cannot be "
        "recovered. Recorded with the restore",
    )
    for child in (capture, restore, onto):
        # A restore with no --dataset takes every database of the product.
        child.add_argument("--dataset", required=child is not onto)
        child.add_argument("--execute", action="store_true")
        child.add_argument(
            "--authorization",
            help="the signed backup order (order.json beside order.json.sig), "
            "needed with --execute. Not a Control Plane receipt. A restore "
            "runs as root",
        )
        child.add_argument("--environment", help="default: the file's own")
        child.add_argument("--root", help="local folder for runs")
        child.add_argument("--docker-bin", default="", help="absolute path to docker")
        child.add_argument("--age-bin", default="", help="absolute path to age")
        child.add_argument("--timeout-seconds", type=int, default=3600, help="per step")

    files = add(
        "backup-restore-files",
        cmd_backup_restore_files,
        "restore a run of files into a new volume (DRY RUN unless --execute)",
    )
    files.add_argument("--dataset", required=True)
    files.add_argument("--run", required=True, help="the run by name")
    files.add_argument("--into", required=True, help="a volume that does not exist")
    files.add_argument("--execute", action="store_true")
    files.add_argument("--environment", help="default: the file's own")
    files.add_argument("--root", help="local folder for runs")
    files.add_argument("--docker-bin", default="", help="absolute path to docker")
    files.add_argument("--timeout-seconds", type=int, default=3600, help="per step")

    rehearse = add(
        "restore-rehearsal",
        cmd_restore_rehearsal,
        "show the restore proof required, or DRIVE it with --execute",
    )
    rehearse.add_argument("--dataset")
    rehearse.add_argument(
        "--manifest", help="recovery bundle manifest to rehearse (with --execute)"
    )
    rehearse.add_argument(
        "--execute",
        action="store_true",
        help=(
            "drive RESTORE_PROCEDURE against the assembly's recovery session. "
            "Creates its OWN isolated target and destroys it on every exit once "
            "created (proved, refused or failed); a failed destroy refuses the "
            "rehearsal. Never touches the product host, which is why it needs "
            "no authorization receipt"
        ),
    )

    bundle = add(
        "recovery-bundle",
        cmd_recovery_bundle,
        "show the recovery-bundle contract, or adjudicate a manifest",
    )
    bundle.add_argument(
        "--manifest",
        help=(
            "a PostgresRecoveryBundle.v1 manifest to check. A custom-format dump "
            "offered here is refused: it is a data export, not a bundle"
        ),
    )

    plan = add("plan", cmd_plan, "build and print the ordered deployment plan")
    plan.add_argument("--previous-image")

    execution = add(
        "execution-plan",
        cmd_execution_plan,
        "render FoundationExecutionPlanV3 and print its ExecutionPlanDigestV1",
    )
    execution.add_argument(
        "--target",
        required=True,
        help=(
            "the host this plan is bound to. Required and never inferred: a "
            "plan with no target is one that authorizes every host"
        ),
    )
    execution.add_argument(
        "--operation",
        required=True,
        choices=list(OPERATIONS),
        help=(
            "deploy or rollback, frozen separately -- one decision must not "
            "both make a change and erase it"
        ),
    )
    execution.add_argument(
        "--prestate",
        required=True,
        help=(
            "path to the HostPrestateV1 document `observe-prestate` printed on "
            "the target. Required: a plan that does not state its starting "
            'point binds to every starting point. {"roles": []} is the '
            "explicit first-deploy claim"
        ),
    )
    execution.add_argument(
        "--format",
        default="text",
        choices=["text", "json", "digest"],
        help=(
            "`digest` is the ExecutionPlanDigestV1 to submit to Control, "
            "verbatim; `json` is the canonical document itself"
        ),
    )
    execution.add_argument("--previous-image")
    execution.add_argument("--skip-backup", action="store_true")
    execution.add_argument("--skip-backup-reason", default="")

    deploy = add("deploy", cmd_deploy, "deploy (DRY RUN unless --execute)")
    deploy.add_argument("--previous-image")
    deploy.add_argument("--execute", action="store_true")
    deploy.add_argument(
        "--target",
        default="",
        help=(
            "the host this deployment targets, matched against the "
            "authorization receipt's target_ref. REQUIRED with --execute"
        ),
    )
    deploy.add_argument(
        "--authorization",
        default="",
        help=(
            "path to the Platform CP authorization receipt permitting this "
            "operation on this descriptor and target. REQUIRED with "
            "--execute; the flag alone is intent, not permission"
        ),
    )
    deploy.add_argument(
        "--recovery-receipt",
        action="append",
        default=[],
        metavar="DATASET=PATH",
        help=(
            "a signed RecoveryReceipt.v1 for one externally executed dataset. "
            "Repeatable. Receipts are passed in, never discovered: a search "
            "cannot tell 'no proof exists' from 'no proof was offered', and "
            "will happily find last quarter's"
        ),
    )
    deploy.add_argument("--skip-backup", action="store_true")
    deploy.add_argument("--skip-backup-reason", default="")
    deploy.add_argument(
        "--deploy-dir",
        default=DEFAULT_DEPLOY_DIR,
        help=(
            "the host directory `--execute` runs against, "
            f"default {DEFAULT_DEPLOY_DIR!r}"
        ),
    )
    deploy.add_argument(
        "--provider",
        default=PROVIDER_COMPOSE_HOST,
        # The in-package provider plus every DECLARED binding name. Names come
        # from package metadata only — parsing this value imports no assembly
        # code, so `validate` and a dry run stay side-effect free. Loading
        # happens once, on the execute path (`_load_bindings`).
        type=_provider_name,
        metavar="PROVIDER",
        help="the Effects implementation `--execute` runs the plan against",
    )

    run_job = add(
        "run-job",
        cmd_run_job,
        "run ONE dispatched operator job (preflight list unless --execute)",
    )
    run_job.add_argument("--execute", action="store_true")
    run_job.add_argument("--target", default="")
    run_job.add_argument(
        "--authorization",
        default="",
        help="the Control V2 authorization and dispatch pair; REQUIRED with --execute",
    )
    run_job.add_argument("--docker-bin", dest="docker_bin", default="")
    run_job.add_argument("--systemctl-bin", dest="systemctl_bin", default="")

    policy = add(
        "ingress-policy",
        cmd_ingress_policy,
        "show the declared exposure contract, its plans and its digest",
    )
    policy.add_argument(
        "--format",
        default="text",
        choices=["text", "json", "digest"],
        help="`json` is the canonical document; `digest` is what a plan carries",
    )
    policy.add_argument(
        "--providers",
        action="store_true",
        help="also print the provider capability matrix",
    )

    # NO `--execute`, and its absence is the point rather than an oversight.
    # This subcommand observed a host and then mutated it — recreating
    # containers and rewriting shared firewall chains — with no authorization
    # flag to offer and no frozen plan to check against. The act now belongs to
    # `Executor`, under a grant and the caller's lock; what is left here reads.
    # `test_every_execute_subcommand_offers_an_authorization` is what keeps the
    # next one from arriving the same way.
    apply_exposure_cmd = add(
        "exposure-apply",
        cmd_exposure_apply,
        "report whether this host matches the declared exposure (never applies)",
    )
    apply_exposure_cmd.add_argument("--deploy-dir", default=DEFAULT_DEPLOY_DIR)

    verify = add(
        "exposure-verify",
        cmd_exposure_verify,
        "check RECORDED host output against the declared exposure",
    )
    verify.add_argument("--sockets", help="`ss -tlnp` output")
    verify.add_argument("--processes", help="a process listing containing docker-proxy")
    verify.add_argument("--iptables-v4", help="`iptables-save` output")
    verify.add_argument("--iptables-v6", help="`ip6tables-save` output")
    verify.add_argument(
        "--closed-port-behaviour",
        default="unknown",
        choices=["unknown", "drop", "reset"],
        help=(
            "how this host answers a closed port. On a DROPPING host an "
            "external probe cannot tell loopback-bound from "
            "wildcard-bound-and-dropped, so the conclusion stays inconclusive "
            "without on-host socket evidence"
        ),
    )

    observe = add(
        "observe", cmd_observe, "show the resource attributes each role stamps"
    )
    observe.add_argument("--deployment-id")
    observe.add_argument("--host")

    drift_cmd = add("drift", cmd_drift, "compare running state with the approved plan")
    drift_cmd.add_argument("--observed", required=True, help="JSON of observed digests")
    drift_cmd.add_argument("--thresholds")

    from .app.cli import (
        ORDERS,
        add_backup_status_arguments,
        add_carry_out_arguments,
        add_order_arguments,
    )

    group = sub.add_parser("app", help="prepare, deploy and recover one app")
    orders = group.add_subparsers(dest="order_name", required=True)
    for order in ORDERS:
        add_order_arguments(orders.add_parser(order), order)
    add_carry_out_arguments(orders.add_parser("carry-out"))
    add_backup_status_arguments(orders.add_parser("backup-status"))
    from .app.image_facts import add_arguments as add_image_facts_arguments

    add_image_facts_arguments(
        sub.add_parser("image-facts", help="write an image's /dotmac/deploy")
    )
    add_order_arguments(
        sub.add_parser("rollback", help="go back to the previous version"),
        "rollback",
    )

    # Derived from the host-tool registry rather than listed again, so a tool
    # entering or leaving that registry cannot leave a flag behind that
    # configures nothing.
    observe = add(
        "observe-prestate",
        cmd_observe_prestate,
        "print the host's current HostPrestateV1 document (read-only)",
    )
    observe.add_argument(
        "--deploy-dir",
        default=DEFAULT_DEPLOY_DIR,
        help=f"the host directory to observe, default {DEFAULT_DEPLOY_DIR!r}",
    )
    observe.add_argument(
        "--provider",
        default=PROVIDER_COMPOSE_HOST,
        type=_provider_name,
        metavar="PROVIDER",
        help="the Effects implementation whose observation this is",
    )

    from .engine.lock import DEFAULT_LOCK_DIR as _LOCK_DIR

    for _sub in (deploy,):
        _sub.add_argument(
            "--lock-dir",
            default=_LOCK_DIR,
            help=(
                f"directory holding the product deployment lock, default "
                f"{_LOCK_DIR!r}. Overridable per deployment (never hardcoded), "
                "and what lets a release smoke take ITS lock in a private "
                "directory instead of contending for the host-global one"
            ),
        )

    from .toolchain import DEFAULT_TOOLS as _HOST_TOOLS

    for _sub in (deploy, observe):
        for _tool in _HOST_TOOLS:
            _sub.add_argument(
                f"--{_tool.replace('_', '-')}-bin",
                dest=f"{_tool}_bin",
                default="",
                help=(
                    f"absolute path to the {_tool} binary. Overridable per "
                    "deployment; the default is absolute on purpose, because a "
                    "bare name would let PATH choose which binary supplies this "
                    "deployment's evidence"
                ),
            )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result: int = args.handler(args)
        return result
    except DeploymentFoundationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except (json.JSONDecodeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
