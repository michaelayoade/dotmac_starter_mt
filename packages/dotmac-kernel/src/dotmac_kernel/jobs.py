"""Background-job and task declarations (surface contract 1.2).

A module declares the recurring or due-time work it owns on
``ModuleManifest.jobs`` as :class:`JobSpec` rows.  The kernel only DESCRIBES and
VALIDATES the declaration; it never runs anything.  The runner that maps a due
timer to a handler lives in ``dotmac-durable-timers`` and reads
``ModuleRegistry.jobs()``.

Author contract
===============

A handler is a plain function addressed by an import path (``"package.module:function"``
or ``"package.module.function"``).  It is called as::

    handler(session, scope, run_context) -> JobOutcome

and **must be idempotent**: delivery is at-least-once and a lease can expire
mid-run.  ``JobOutcome`` and ``run_context`` are owned by the runner; the
kernel checks only that the path resolves to a callable accepting three
positional arguments.

Cadence is exactly one of ``interval_seconds`` (a fixed gap) or ``cron`` (a
five-field expression evaluated in the TENANT timezone).  ``plane`` is
mandatory and explicit: it says which database plane the runner opens for the
handler.  ``concurrency`` is ``"single"`` (one run of a job at a time per
scope) - the only mode the contract offers.

Handler rules (checked at registry construction): a plain synchronous function
(no coroutines, classes or builtins) defined in the declaring module's own
package, never the kernel, the standard library or another installed module.

A :class:`TaskSpec` (``ModuleManifest.tasks``) declares work that is queued on
demand with typed arguments, rather than on a cadence.  Its handler is called as
``handler(session, args, run_context)`` under the same handler rules.  A lane is
a name: which lanes exist and how they are sized is the runner's settings.

``TaskSpec.on_failed`` names another task of the same module that is queued, with
:class:`RunFailed` as its arguments, when a run ends for good without success.

Import-safe: pure data and ``importlib``; no engine, no I/O, no FastAPI.
"""

from __future__ import annotations

import importlib
import inspect
import re
import string
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final
from uuid import UUID

from pydantic import BaseModel

from dotmac_kernel.planes import ModulePlane

JOB_CONCURRENCY_SINGLE: Final[str] = "single"
MIN_INTERVAL_SECONDS: Final[int] = 5
MAX_ATTEMPTS_CEILING: Final[int] = 100
DEFAULT_LANE: Final[str] = "default"
TASK_MODES: Final[tuple[str, ...]] = ("transaction", "steps", "own_session")
#: Who may cancel a run: the runner's generic cancel, or only the owning module.
TASK_CANCEL: Final[tuple[str, ...]] = ("run", "owner")
#: Whose person a job or task may act as: who started it, or one it has stored.
ACTS_FOR: Final[tuple[str, ...]] = ("requester", "stored_person")

_CODE_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,79}$")
_LANE_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_HANDLER_RE = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*"
    r"(:[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*)?$"
)
_PERSON_COLUMN = re.compile(r"[\w.]+:\w+\.\w+")
# (low, high) inclusive per cron field: minute hour day-of-month month day-of-week
_CRON_FIELDS: Final[tuple[tuple[str, int, int], ...]] = (
    ("minute", 0, 59),
    ("hour", 0, 23),
    ("day-of-month", 1, 31),
    ("month", 1, 12),
    ("day-of-week", 0, 7),
)


class JobSpecError(ValueError):
    """A job declaration is malformed or its handler does not resolve."""


def validate_lane(lane: object) -> None:
    """A lane name is part of an event type, so it is a short plain identifier."""
    if not isinstance(lane, str) or not _LANE_RE.fullmatch(lane):
        raise JobSpecError(
            f"lane {lane!r} must be lowercase [a-z][a-z0-9_]* (max 40 characters)"
        )


def _positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _refuse_secret_fields(name: str, model: type[BaseModel]) -> None:
    """Arguments are stored: a secret field would be saved masked and the task
    would later run with the mask. A secret held in a plain `str` cannot be
    detected; pass an id and read the secret in the handler."""
    try:
        pending: list[object] = [model.model_json_schema()]
    except Exception as exc:
        raise JobSpecError(
            f"{name} args_model has no JSON schema: {type(exc).__name__}"
        ) from None
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            if node.get("writeOnly") is True:
                raise JobSpecError(
                    f"{name} args_model has a secret field; pass an id and read "
                    "the secret in the handler"
                )
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)


def _validate_cron_field(name: str, text: str, low: int, high: int) -> None:
    for part in text.split(","):
        if not part:
            raise JobSpecError(f"cron {name} field has an empty list item")
        base, _, step = part.partition("/")
        if step:
            if not step.isdecimal() or int(step) < 1:
                raise JobSpecError(
                    f"cron {name} step {step!r} is not a positive integer"
                )
        if base == "*":
            continue
        start, dash, end = base.partition("-")
        for bound in (start, end) if dash else (start,):
            if not bound.isdecimal() or not low <= int(bound) <= high:
                raise JobSpecError(
                    f"cron {name} value {bound!r} is outside {low}-{high}"
                )
        if dash and int(start) > int(end):
            raise JobSpecError(f"cron {name} range {base!r} runs backwards")


def validate_cron(expression: str) -> None:
    """Refuse anything but a plain five-field cron expression."""
    fields = expression.split()
    if len(fields) != len(_CRON_FIELDS):
        raise JobSpecError(
            f"cron {expression!r} must have exactly 5 fields "
            "(minute hour day-of-month month day-of-week)"
        )
    for (name, low, high), text in zip(_CRON_FIELDS, fields, strict=True):
        _validate_cron_field(name, text, low, high)


@dataclass(frozen=True, slots=True)
class JobOutcome:
    """What a job handler returns on success. Failure is an exception, never a
    value. Here, beside `JobSpec`, so a module can declare a job without
    importing the module that runs it."""

    detail: str | None = None
    counters: Mapping[str, int] = field(default_factory=dict)


def _check_acts_for(spec: Any) -> None:
    if spec.acts_for and spec.acts_for not in ACTS_FOR:
        raise JobSpecError(f"{spec.code!r}: acts_for is one of {ACTS_FOR}")
    if spec.acts_for and spec.permissions:
        raise JobSpecError(
            f"{spec.code!r}: a run has its own rights or a person's, never both"
        )
    named = _PERSON_COLUMN.fullmatch(spec.stored_person) is not None
    if (spec.acts_for == "stored_person") != named or (
        spec.stored_person and not named
    ):
        raise JobSpecError(
            f"{spec.code!r}: stored_person names the column "
            "'package.module:Model.column', with acts_for='stored_person' only"
        )


@dataclass(frozen=True)
class JobSpec:
    """One background job a module declares it OWNS."""

    code: str
    handler: str
    plane: ModulePlane | str
    interval_seconds: int | None = None
    cron: str | None = None
    max_attempts: int = 5
    # Seconds to wait before attempt 2, 3, ...; the last value repeats.
    backoff_seconds: tuple[int, ...] = (30, 120, 600)
    concurrency: str = JOB_CONCURRENCY_SINGLE
    description: str = ""
    lane: str = DEFAULT_LANE
    hard_limit_seconds: int | None = None
    # "own_session": the handler is given ``TaskSessions`` in place of a session
    # and opens its own short transactions, as a task of that mode does.
    mode: str = "transaction"
    # False for a job whose schedule is fixed (purge, reconcile); it can still
    # be paused.
    pausable: bool = True
    # The range an administrator may move the schedule within. A job that is
    # not pausable keeps the schedule declared here.
    min_interval_seconds: int = 60
    max_interval_seconds: int = 31 * 86_400
    # The permissions this job acts with when it runs a command; none unless
    # declared here.
    permissions: tuple[str, ...] = ()
    # "requester" or "stored_person": the run acts with that person's rights
    # (`audit_record.acting_for`), and then has none of its own.
    acts_for: str = ""
    # With "stored_person": the column that names them, "package.module:Model.column".
    stored_person: str = ""
    # False for a job that nobody may switch off.
    switchable: bool = True
    # ``(from, to)``: a changed schedule fires only in these hours of the
    # company's day. For a job that moves money.
    change_hours: tuple[int, int] | None = None
    # The whole job is one transaction that sees the database as it was at its
    # start (REPEATABLE READ), for figures that must agree with each other. A
    # change under it makes the run fail and be tried again, never half done.
    snapshot: bool = False
    #: It takes back, ends, or records what has happened already: no switch holds
    #: it back, neither a link's nor its module's.
    even_off: bool = False
    held_because: str = ""
    #: Set by the link's manifest: its switch. Not for a declaration to give.
    held_by: Any = None

    def __post_init__(self) -> None:
        _check_acts_for(self)
        if self.snapshot and self.mode != "transaction":
            raise JobSpecError(
                f"job {self.code!r}: a snapshot job is one transaction; "
                "it can't open a transaction of its own for each row"
            )
        if self.snapshot and self.plane != ModulePlane.TENANT:
            raise JobSpecError(
                f"job {self.code!r}: a snapshot job is an organisation's job"
            )
        if self.change_hours is not None:
            first, after = self.change_hours
            if not 0 <= first < after <= 24:
                raise JobSpecError(
                    f"job {self.code!r}: change_hours are hours of a day"
                )
        if not isinstance(self.code, str) or not _CODE_RE.fullmatch(self.code):
            raise JobSpecError(
                f"job code {self.code!r} must be lowercase "
                "[a-z][a-z0-9_.-]* (max 80 characters)"
            )
        if not isinstance(self.handler, str) or not _HANDLER_RE.fullmatch(self.handler):
            raise JobSpecError(
                f"job {self.code!r} handler {self.handler!r} must be an import "
                "path 'package.module:function' (or dotted)"
            )
        try:
            plane = ModulePlane(self.plane)
        except ValueError as exc:
            raise JobSpecError(
                f"job {self.code!r} must declare plane 'tenant' or 'platform', "
                f"got {self.plane!r}"
            ) from exc
        object.__setattr__(self, "plane", plane)
        if (self.interval_seconds is None) == (self.cron is None):
            raise JobSpecError(
                f"job {self.code!r} must declare exactly one of "
                "`interval_seconds` or `cron`"
            )
        if self.interval_seconds is not None and (
            isinstance(self.interval_seconds, bool)
            or not isinstance(self.interval_seconds, int)
            or self.interval_seconds < MIN_INTERVAL_SECONDS
        ):
            raise JobSpecError(
                f"job {self.code!r} interval_seconds must be an integer >= "
                f"{MIN_INTERVAL_SECONDS}"
            )
        if self.cron is not None:
            try:
                validate_cron(self.cron)
            except JobSpecError as exc:
                raise JobSpecError(f"job {self.code!r}: {exc}") from exc
        if (
            isinstance(self.max_attempts, bool)
            or not isinstance(self.max_attempts, int)
            or not 1 <= self.max_attempts <= MAX_ATTEMPTS_CEILING
        ):
            raise JobSpecError(
                f"job {self.code!r} max_attempts must be 1-{MAX_ATTEMPTS_CEILING}"
            )
        backoff = tuple(self.backoff_seconds)
        if not backoff or any(
            isinstance(s, bool) or not isinstance(s, int) or s < 0 for s in backoff
        ):
            raise JobSpecError(
                f"job {self.code!r} backoff_seconds must be a non-empty tuple "
                "of non-negative integers"
            )
        object.__setattr__(self, "backoff_seconds", backoff)
        if self.concurrency != JOB_CONCURRENCY_SINGLE:
            raise JobSpecError(
                f"job {self.code!r} concurrency must be {JOB_CONCURRENCY_SINGLE!r}"
            )
        validate_lane(self.lane)
        if self.hard_limit_seconds is not None and not _positive_int(
            self.hard_limit_seconds
        ):
            raise JobSpecError(
                f"job {self.code!r} hard_limit_seconds must be a positive integer"
            )
        if not (
            _positive_int(self.min_interval_seconds)
            and _positive_int(self.max_interval_seconds)
            and MIN_INTERVAL_SECONDS
            <= self.min_interval_seconds
            <= self.max_interval_seconds
        ):
            raise JobSpecError(
                f"job {self.code!r} interval range must be integers with "
                f"{MIN_INTERVAL_SECONDS} <= min <= max"
            )
        # What can't be switched off can't be put off for more than a day either.
        if not self.switchable and self.max_interval_seconds > 86_400:
            raise JobSpecError(
                f"job {self.code!r} is always on: its greatest interval is one day"
            )


@dataclass(frozen=True)
class Backoff:
    """The wait before the next attempt: growing from `first_seconds` by
    `factor`, never above `max_seconds`."""

    first_seconds: int = 30
    factor: int = 4
    max_seconds: int = 3600

    def __post_init__(self) -> None:
        if not all(
            _positive_int(v)
            for v in (self.first_seconds, self.factor, self.max_seconds)
        ):
            raise JobSpecError("backoff values must be positive integers")
        if self.first_seconds > self.max_seconds:
            raise JobSpecError("backoff first_seconds exceeds max_seconds")

    def delay_seconds(self, failed_attempts: int) -> int:
        """The wait after the `failed_attempts`-th failure (1 is the first)."""
        delay = self.first_seconds
        for _ in range(failed_attempts - 1):
            if delay >= self.max_seconds or self.factor == 1:
                break
            delay *= self.factor
        return min(delay, self.max_seconds)


class RunFailed(BaseModel):
    """The arguments of an ``on_failed`` task: the run that ended, the
    arguments it had, how it ended, the class of its last error, and whether any
    attempt had started: then something may have been done, whatever the status."""

    run_id: UUID
    args: dict[str, Any]
    status: str
    error_type: str | None
    started: bool


@dataclass(frozen=True)
class TaskSpec:
    """One on-demand task a module declares it OWNS. Values here are the
    declared defaults; a runner's settings may override them.

    ``max_attempts`` alone retries little. A failure is tried again only when
    its class is in ``retry_on``, or, for a task that is ``safe_to_repeat``,
    when it is a short database fault. Name the failures worth another attempt
    in ``retry_on``."""

    code: str
    handler: str
    args_model: type[BaseModel]
    lane: str = DEFAULT_LANE
    mode: str = "transaction"
    max_attempts: int = 5
    backoff: Backoff = field(default_factory=Backoff)
    soft_limit_seconds: int = 240
    hard_limit_seconds: int = 300
    # "device:{device_id}": runs sharing the resulting text never overlap.
    concurrency_key: str | None = None
    # Failures worth another attempt; any other exception fails the run.
    retry_on: tuple[type[Exception], ...] = ()
    # Whether running it again after a lost or stopped attempt does no harm.
    # No default: the task's author decides.
    safe_to_repeat: bool = field(kw_only=True)
    description: str = ""
    # The runs of one concurrency key start in the order they were queued: a
    # later one waits while an earlier one is waiting for a retry or cannot be
    # started. Without this a run that cannot be started is passed over.
    strict_key_order: bool = False
    # Another task of the same module, queued in the same save when a run of
    # this one ends for good without success, also when it is refused.
    on_failed: str | None = None
    # "owner": the generic cancel is not available; the owning module cancels.
    cancel: str = "run"
    # The permissions this task acts with when it runs a command.
    permissions: tuple[str, ...] = ()
    # As `JobSpec.acts_for` and `JobSpec.stored_person`.
    acts_for: str = ""
    stored_person: str = ""
    # As `JobSpec.even_off` and `JobSpec.held_by`.
    even_off: bool = False
    held_because: str = ""
    held_by: Any = None
    # It sends to, changes or fetches from outside: while outside work waits on
    # this database (`app_keys.outside_paused`) its runs are held, not started.
    reaches_outside: bool = False

    def __post_init__(self) -> None:
        _check_acts_for(self)
        if not isinstance(self.code, str) or not _CODE_RE.fullmatch(self.code):
            raise JobSpecError(
                f"task code {self.code!r} must be lowercase "
                "[a-z][a-z0-9_.-]* (max 80 characters)"
            )
        name = f"task {self.code!r}"
        if not isinstance(self.handler, str) or not _HANDLER_RE.fullmatch(self.handler):
            raise JobSpecError(
                f"{name} handler {self.handler!r} must be an import path "
                "'package.module:function' (or dotted)"
            )
        if not (
            isinstance(self.args_model, type) and issubclass(self.args_model, BaseModel)
        ):
            raise JobSpecError(f"{name} args_model must be a pydantic BaseModel")
        _refuse_secret_fields(name, self.args_model)
        validate_lane(self.lane)
        if self.mode not in TASK_MODES:
            raise JobSpecError(f"{name} mode must be one of {', '.join(TASK_MODES)}")
        if (
            not _positive_int(self.max_attempts)
            or self.max_attempts > MAX_ATTEMPTS_CEILING
        ):
            raise JobSpecError(f"{name} max_attempts must be 1-{MAX_ATTEMPTS_CEILING}")
        if not isinstance(self.backoff, Backoff):
            raise JobSpecError(f"{name} backoff must be a Backoff")
        if not (
            _positive_int(self.soft_limit_seconds)
            and _positive_int(self.hard_limit_seconds)
            and self.soft_limit_seconds < self.hard_limit_seconds
        ):
            raise JobSpecError(
                f"{name} limits must be positive integers with soft < hard"
            )
        retry_on = tuple(self.retry_on)
        if not all(isinstance(e, type) and issubclass(e, Exception) for e in retry_on):
            raise JobSpecError(f"{name} retry_on must list exception classes")
        object.__setattr__(self, "retry_on", retry_on)
        if not isinstance(self.safe_to_repeat, bool):
            raise JobSpecError(f"{name} safe_to_repeat must be True or False")
        if not self.safe_to_repeat and self.max_attempts != 1:
            raise JobSpecError(
                f"{name} is not safe to repeat, so it must declare max_attempts=1"
            )
        if not isinstance(self.strict_key_order, bool):
            raise JobSpecError(f"{name} strict_key_order must be True or False")
        if self.strict_key_order and self.concurrency_key is None:
            raise JobSpecError(f"{name} strict_key_order needs a concurrency_key")
        if self.concurrency_key is not None:
            self._validate_concurrency_key(name, self.concurrency_key)
        if self.on_failed is not None and (
            not isinstance(self.on_failed, str)
            or not _CODE_RE.fullmatch(self.on_failed)
            or self.on_failed == self.code
        ):
            raise JobSpecError(
                f"{name} on_failed must be the code of another task of the module"
            )
        if self.cancel not in TASK_CANCEL:
            raise JobSpecError(f"{name} cancel must be one of {', '.join(TASK_CANCEL)}")
        # A run that cannot be started keeps its key until someone cancels it.
        if self.cancel == "owner" and self.strict_key_order:
            raise JobSpecError(f"{name} strict_key_order needs cancel='run'")

    def _validate_concurrency_key(self, name: str, template: str) -> None:
        try:
            parts = list(string.Formatter().parse(template))
        except (ValueError, TypeError):
            raise JobSpecError(f"{name} concurrency_key is not a template") from None
        for _, placeholder, spec, conversion in parts:
            if placeholder is None:
                continue
            if spec or conversion or placeholder not in self.args_model.model_fields:
                raise JobSpecError(
                    f"{name} concurrency_key may only name argument fields, "
                    f"got {placeholder!r}"
                )


def handler_package(handler: str) -> str:
    """Top-level package named by a handler import path."""
    module_path = handler.partition(":")[0]
    if ":" not in handler:
        module_path = module_path.rpartition(".")[0]
    return module_path.partition(".")[0]


def resolve_job_handler(spec: JobSpec) -> Callable[..., object]:
    """Import and return the handler, refusing anything but a plain, synchronous,
    module-level-style function owned by the declaring package.

    Refused: coroutine functions (the runner calls handlers synchronously and
    would receive a coroutine), classes/builtins/partials (``inspect.isfunction``),
    a handler re-exported from a different package than the path names, and any
    handler in the kernel or the standard library. The registry additionally
    refuses a handler living in ANOTHER installed module's package (modules never
    import each other).
    """
    handler = resolve_declared_handler(
        "job", spec.code, spec.handler, "(session, scope, run_context)"
    )
    if spec.held_by is None:
        return handler
    skipped = JobOutcome(detail="held back: the link's switch is off")
    return _held_run(handler, spec.held_by, skipped)


def _held_run(
    handler: Callable[..., object], switch: Any, skipped: object
) -> Callable[..., object]:
    """A link's job or task runs only while its switch is on for the
    organisation when it starts. An unreadable switch is a failed run. Both are
    called ``(session or sessions, scope or args, context)``."""

    def held(given: Any, second: Any, context: Any) -> object:
        from sqlalchemy.orm import Session

        from dotmac_kernel.contributions import switch_on

        if hasattr(given, "transaction") and not isinstance(given, Session):
            with given.transaction() as db:
                on = switch_on(db, context.tenant_id, switch)
        else:
            on = switch_on(given, context.tenant_id, switch)
        if not on:
            return skipped
        return handler(given, second, context)

    return held


def resolve_task_handler(spec: TaskSpec) -> Callable[..., object]:
    """`resolve_job_handler`'s rules for a task handler."""
    handler = resolve_declared_handler(
        "task", spec.code, spec.handler, "(session, args, run_context)"
    )
    return handler if spec.held_by is None else _held_run(handler, spec.held_by, None)


def resolve_declared_handler(
    kind: str, code: str, handler: str, parameters: str
) -> Callable[..., object]:
    """Resolve a manifest's handler path; `parameters` names what it is called
    with, e.g. "(event, tenant_db)"."""
    name = f"{kind} {code!r} handler {handler!r}"
    module_path, sep, attr = handler.partition(":")
    if not sep:
        module_path, _, attr = handler.rpartition(".")
        if not module_path:
            raise JobSpecError(f"{name} names no module")
    package = module_path.partition(".")[0]
    if package == "dotmac_kernel" or package in sys.stdlib_module_names:
        raise JobSpecError(
            f"{name} lives in {package!r}; a handler must be the declaring "
            "module's own function"
        )
    try:
        target: object = importlib.import_module(module_path)
        for part in attr.split("."):
            target = getattr(target, part)
    except (ImportError, AttributeError) as exc:
        raise JobSpecError(f"{name} does not resolve: {exc}") from exc
    if not inspect.isfunction(target):
        raise JobSpecError(f"{name} must be a plain function")
    if inspect.iscoroutinefunction(target):
        raise JobSpecError(
            f"{name} is a coroutine function; the contract is synchronous"
        )
    owner = str(getattr(target, "__module__", "")).partition(".")[0]
    if owner != package:
        raise JobSpecError(
            f"{name} is defined in {owner!r}, not in the package its path names "
            f"({package!r})"
        )
    try:
        inspect.signature(target).bind(*parameters.split(","))
    except TypeError as exc:
        raise JobSpecError(f"{name} must accept {parameters}: {exc}") from exc
    return target


_ACTIVE_JOBS: list[tuple[str, JobSpec]] = []


def install_jobs(jobs: tuple[tuple[str, JobSpec], ...]) -> None:
    """The composed modules' jobs, for reports that say who holds a right."""
    _ACTIVE_JOBS[:] = list(jobs)


def active_jobs() -> tuple[tuple[str, JobSpec], ...]:
    return tuple(_ACTIVE_JOBS)


__all__ = [
    "Backoff",
    "DEFAULT_LANE",
    "JOB_CONCURRENCY_SINGLE",
    "MAX_ATTEMPTS_CEILING",
    "MIN_INTERVAL_SECONDS",
    "TASK_CANCEL",
    "TASK_MODES",
    "JobOutcome",
    "JobSpec",
    "JobSpecError",
    "RunFailed",
    "TaskSpec",
    "active_jobs",
    "handler_package",
    "install_jobs",
    "resolve_declared_handler",
    "resolve_job_handler",
    "resolve_task_handler",
    "validate_cron",
    "validate_lane",
]
