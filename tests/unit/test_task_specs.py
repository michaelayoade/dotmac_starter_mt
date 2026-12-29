"""Task declarations are refused at start when they are wrong."""

from __future__ import annotations

import pytest
from dotmac_kernel.jobs import Backoff, JobSpec, JobSpecError, RunFailed, TaskSpec
from dotmac_kernel.modules import ModuleManifest, ModuleRegistry, ModuleRegistryError
from dotmac_kernel.outbox_event_types import OutboxEventTypeRegistry
from pydantic import BaseModel, SecretStr


class Args(BaseModel):
    device_id: str


HANDLER = "tests.unit.task_probe:run"


def _task(**kwargs: object) -> TaskSpec:
    values: dict[str, object] = {
        "code": "send",
        "handler": HANDLER,
        "args_model": Args,
        "safe_to_repeat": True,
    }
    values.update(kwargs)
    return TaskSpec(**values)  # type: ignore[arg-type]


def _module(*tasks: object, **kwargs: object) -> ModuleManifest:
    return ModuleManifest(
        code="invented",
        version="1.0.0",
        tasks=tasks,  # type: ignore[arg-type]
        job_package="tests",
        **kwargs,  # type: ignore[arg-type]
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"code": "Bad Code"},
        {"handler": "not a path"},
        {"args_model": dict},
        {"lane": "Bulk.lane"},
        {"mode": "threads"},
        {"max_attempts": 0},
        {"max_attempts": 101},
        {"soft_limit_seconds": 10, "hard_limit_seconds": 5},
        {"soft_limit_seconds": 10, "hard_limit_seconds": 10},
        {"hard_limit_seconds": 0},
        {"retry_on": (int,)},
        {"safe_to_repeat": False},
        {"concurrency_key": "device:{serial}"},
        {"concurrency_key": "device:{device_id!r}"},
        {"concurrency_key": "device:{"},
        {"backoff": (30,)},
    ],
)
def test_a_bad_task_spec_is_refused(bad: dict[str, object]) -> None:
    with pytest.raises(JobSpecError):
        _task(**bad)


class Credential(BaseModel):
    password: SecretStr


class Nested(BaseModel):
    credentials: list[Credential]


@pytest.mark.parametrize("model", [Credential, Nested])
def test_a_secret_field_is_refused_at_declaration(model: type[BaseModel]) -> None:
    with pytest.raises(JobSpecError, match="secret field"):
        _task(args_model=model)


def test_a_task_that_cannot_repeat_declares_one_attempt() -> None:
    assert _task(safe_to_repeat=False, max_attempts=1).max_attempts == 1
    assert _task(concurrency_key="device:{device_id}").lane == "default"


def test_backoff_grows_and_stops_at_its_ceiling() -> None:
    delays = [Backoff(30, 4, 3600).delay_seconds(n) for n in (1, 2, 3, 4, 5, 500)]
    assert delays == [30, 120, 480, 1920, 3600, 3600]
    assert Backoff(30, 1, 60).delay_seconds(10**9) == 30
    with pytest.raises(JobSpecError):
        Backoff(first_seconds=10, max_seconds=5)


def test_job_specs_carry_a_lane_limit_and_pausable() -> None:
    spec = JobSpec(code="purge", handler=HANDLER, plane="tenant", interval_seconds=60)
    assert (spec.lane, spec.hard_limit_seconds, spec.pausable) == (
        "default",
        None,
        True,
    )
    with pytest.raises(JobSpecError):
        JobSpec(
            code="purge",
            handler=HANDLER,
            plane="tenant",
            interval_seconds=60,
            hard_limit_seconds=0,
        )


def test_the_registry_resolves_task_handlers() -> None:
    ModuleRegistry([_module(_task())])
    for handler in ("tests.unit.task_probe:absent", "tests.unit.task_probe:wrong"):
        with pytest.raises(ModuleRegistryError):
            ModuleRegistry([_module(_task(handler=handler))])


def test_a_module_declares_each_task_once_and_only_task_specs() -> None:
    with pytest.raises(ModuleRegistryError, match="twice"):
        _module(_task(), _task())
    with pytest.raises(ModuleRegistryError, match="TaskSpec"):
        _module("send")


def test_the_installed_vocabulary_knows_each_modules_tasks() -> None:
    task = _task()
    vocabulary = OutboxEventTypeRegistry.from_manifests([_module(task)])
    assert vocabulary.task("invented", "send") is task
    assert vocabulary.task("other", "send") is None


def test_every_task_must_say_whether_it_is_safe_to_repeat() -> None:
    with pytest.raises((TypeError, JobSpecError), match="safe_to_repeat"):
        TaskSpec(  # type: ignore[call-arg]
            code="x", handler="tests.unit.task_probe:run", args_model=BaseModel
        )


def _signalling(**target: object) -> ModuleManifest:
    values: dict[str, object] = {
        "code": "ended",
        "args_model": RunFailed,
        "retry_on": (Exception,),
        "cancel": "owner",
    }
    values.update(target)
    return _module(_task(on_failed="ended"), _task(**values))


def test_on_failed_names_another_task_of_the_module() -> None:
    assert _signalling().tasks[0].on_failed == "ended"
    assert _signalling(concurrency_key="end:{run_id}").tasks


@pytest.mark.parametrize(
    "bad",
    [
        {"on_failed": "send"},
        {"on_failed": "other:ended"},
        {"on_failed": ""},
        {"cancel": "nobody"},
        {"cancel": "owner", "concurrency_key": "{device_id}", "strict_key_order": True},
    ],
)
def test_a_bad_on_failed_or_cancel_is_refused(bad: dict[str, object]) -> None:
    with pytest.raises(JobSpecError):
        _task(**bad)


class Narrowed(RunFailed):
    reason: str


@pytest.mark.parametrize(
    ("target", "message"),
    [
        ({"args_model": Args}, "RunFailed"),
        ({"args_model": Narrowed}, "RunFailed"),
        ({"on_failed": "send"}, "of its own"),
        ({"safe_to_repeat": False, "max_attempts": 1}, "safe to repeat"),
        ({"retry_on": ()}, "retry any failure"),
        ({"retry_on": (ValueError,)}, "retry any failure"),
        ({"max_attempts": 1}, "retry any failure"),
        ({"cancel": "run"}, "cancel='owner'"),
        ({"concurrency_key": "end:{args}"}, "args"),
    ],
)
def test_a_target_that_cannot_take_the_signal_is_refused(
    target: dict[str, object], message: str
) -> None:
    with pytest.raises(ModuleRegistryError, match=message):
        _signalling(**target)


def test_an_unknown_target_is_refused_even_if_another_module_has_it() -> None:
    ModuleManifest(
        code="elsewhere",
        version="1.0.0",
        tasks=(_task(code="ended", args_model=RunFailed),),
        job_package="tests",
    )
    with pytest.raises(ModuleRegistryError, match="not a task of this module"):
        _module(_task(on_failed="ended"))
