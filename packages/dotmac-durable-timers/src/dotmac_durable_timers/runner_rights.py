"""What the timers' own tables give a limited runner login.

A runner holds the jobs and tasks of the modules its assembly composes
(:func:`held_work`); its rows of the timer tables are fenced to exactly those,
and an owner-run function is listed only for a job that is held."""

from __future__ import annotations

from dataclasses import dataclass

from dotmac_kernel.assembly import ProductAssemblySpec
from dotmac_kernel.modules import ModuleRegistry
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.runner_rights import (
    DELETE,
    INSERT,
    SELECT,
    UPDATE,
    Fence,
    FunctionPin,
    RightsPart,
    TableRight,
)

from dotmac_durable_timers.jobs import JOB_DUE_EVENT
from dotmac_durable_timers.tasks import task_event_type

_OWNER = "app_admin"
#: As ``dt_0004`` left them.
_SETTINGS = ("search_path=pg_catalog, pg_temp",)


def _pin(signature: str, purpose: str, language: str, body: str) -> FunctionPin:
    return FunctionPin(
        signature,
        purpose,
        owner=_OWNER,
        language=language,
        settings=_SETTINGS,
        executors=("app_user",),
        body_md5=body,
    )


@dataclass(frozen=True, slots=True)
class HeldWork:
    """``(module, code)`` of every tenant job and task the runner holds."""

    jobs: frozenset[tuple[str, str]]
    tasks: frozenset[tuple[str, str]]
    lanes: frozenset[str]

    @property
    def event_types(self) -> tuple[str, ...]:
        """The wake-ups of this work."""
        return (JOB_DUE_EVENT, *sorted(map(task_event_type, self.lanes)))


def held_work(spec: ProductAssemblySpec) -> HeldWork:
    registry = ModuleRegistry(spec.modules)
    disabled = set(spec.disabled_modules)
    jobs = [
        (code, job)
        for code, job in registry.jobs(disabled, module_planes=spec.module_planes)
        if ModulePlane(job.plane) == ModulePlane.TENANT
    ]
    tasks = [
        (manifest.code, task)
        for manifest in registry.startup_order()
        if manifest.code not in disabled
        for task in getattr(manifest, "tasks", ())
    ]
    return HeldWork(
        frozenset((code, job.code) for code, job in jobs),
        frozenset((code, task.code) for code, task in tasks),
        frozenset(item.lane for _, item in (*jobs, *tasks)),
    )


def timers_part(held: HeldWork) -> RightsPart:
    jobs = tuple(sorted(held.jobs))
    own_jobs = Fence(("module_code", "job_code"), jobs)
    runs = Fence(("module_code", "task_code"), tuple(sorted(held.jobs | held.tasks)))
    pins = [
        _pin(
            "mod_timers.transition_timer(uuid,uuid,text,text,timestamp with time zone)",
            "end a timer",
            "plpgsql",
            "8173b54ce2e96a38c2f88c5c480ca032",
        ),
        _pin(
            "mod_timers.lock_timer_identity(uuid,text,text,text,text)",
            "one writer for a timer",
            "plpgsql",
            "951fb89af076c0ecee004d49a921e7a2",
        ),
    ]
    if ("durable_timers", "timer_history_purge") in held.jobs:
        pins.append(
            _pin(
                "mod_timers.purge_timer_history(uuid,timestamp with time zone,integer)",
                "the history purge job",
                "plpgsql",
                "b7ea14909e4d42e421fb529c8921fcb2",
            )
        )
    return RightsPart(
        owner="durable_timers",
        framework=True,
        schemas=("mod_timers",),
        tables=(
            TableRight(
                "mod_timers.timers",
                (SELECT, INSERT),
                "arm the held jobs",
                fence=Fence(("owner", "entity_id"), jobs),
            ),
            TableRight("mod_timers.timer_acceptances", (SELECT, INSERT), "arming"),
            TableRight("mod_timers.timer_rejections", (SELECT, INSERT), "arming"),
            TableRight(
                "mod_timers.job_states",
                (SELECT, INSERT, UPDATE),
                "the held jobs' last runs",
                fence=own_jobs,
            ),
            TableRight(
                "mod_timers.task_runs",
                (SELECT, INSERT, UPDATE, DELETE),
                "run the held work; delete for the purge",
                fence=runs,
            ),
        ),
        pins=tuple(pins),
    )


__all__ = ["HeldWork", "held_work", "timers_part"]
