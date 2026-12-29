"""Which optional modules this installation runs.

A platform operator may switch off any module on the Modules page, except one
whose manifest says why not (`stays_on`) and one another switched-on module
needs. The choice applies when the app and its job runner next start. A choice
the app can't be built with gives the last one that worked, else recovery
(sign-in, health and the Modules page); never everything. Off: the
module's pages, routes, jobs, handlers and rights are gone from what runs and
what is shown; its data and everybody's grants are kept, so switching it on
gives everything back. Nothing here ever stops reading one's own data or taking
the backup.

A module that holds money records is not switched off (`holds_money`); one
that never had a record may be. A table of a module switched off takes no new
row, whoever writes it (`switched_off`); stored rows may still be changed.
Before a module is switched off the page says what it would leave behind
(`preview`). Where the module that keeps the books is off, what is to be booked
is kept. Real removal of data is not built.
"""

from __future__ import annotations

import dataclasses
import logging
import os
import signal
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final, TypeVar
from uuid import UUID

from sqlalchemy import (
    column,
    event,
    func,
    inspect,
    literal,
    literal_column,
    select,
    table,
    text,
)
from sqlalchemy.orm import Session

from dotmac_kernel import module_absence
from dotmac_kernel.booking import set_books_aside, take_books_back
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.namespaces import MIGRATION_OWNER_LEDGER
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import DomainSetting, SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

if TYPE_CHECKING:
    from dotmac_kernel.assembly import ProductAssemblySpec

_LOG = logging.getLogger(__name__)
_App = TypeVar("_App")
DOMAIN: Final[SettingDomain] = SettingDomain("installation")

MODULES_OFF: SettingSpec[str] = SettingSpec(
    domain=DOMAIN,
    key="modules_off",
    value_type=SettingValueType("string"),
    default="",
    label="Modules switched off",
    description="Optional modules this installation does not run.",
    owned_by="installation.modules",
    change_in="Modules",
)
#: What a licence that does not include a module stops.
LICENCE_STOPS: SettingSpec[str] = SettingSpec(
    domain=DOMAIN,
    key="licence_stops",
    value_type=SettingValueType("string"),
    default="nothing",
    label="A module outside the licence",
    description="Nothing, or switching it on. Never data access or the backup.",
    owned_by="installation.modules",
    change_in="Modules",
)
STOPS: Final = ("nothing", "switching_on")
#: Counts the saved choices; every process says which one it runs.
MODULES_NUMBER: SettingSpec[str] = SettingSpec(
    domain=DOMAIN,
    key="modules_number",
    value_type=SettingValueType("string"),
    default="0",
    label="Number of the module choice",
    owned_by="installation.modules",
    change_in="Modules",
)
#: ``number|time|codes``: the last choice the web app was built with.
MODULES_LAST: SettingSpec[str] = SettingSpec(
    domain=DOMAIN,
    key="modules_last_worked",
    value_type=SettingValueType("string"),
    default="",
    label="Last module choice that worked",
    owned_by="installation.modules",
    change_in="Modules",
)
#: The number the web app could not be built with.
MODULES_FAILED: SettingSpec[str] = SettingSpec(
    domain=DOMAIN,
    key="modules_failed",
    value_type=SettingValueType("string"),
    default="",
    label="Module choice that could not be started",
    owned_by="installation.modules",
    change_in="Modules",
)
#: `module_absence.Records` as text.
MODULES_ABSENCE: SettingSpec[str] = SettingSpec(
    domain=DOMAIN,
    key="modules_absence",
    value_type=SettingValueType("string"),
    default="",
    label="Modules that were switched off",
    owned_by="installation.modules",
    change_in="Modules",
)
register_specs(
    [
        MODULES_OFF,
        LICENCE_STOPS,
        MODULES_NUMBER,
        MODULES_LAST,
        MODULES_FAILED,
        MODULES_ABSENCE,
    ]
)


def names(text: object) -> frozenset[str]:
    return frozenset(
        part.strip() for part in str(text or "").split(",") if part.strip()
    )


def _code(manifest: Any) -> str:
    return str(getattr(manifest, "code", None) or manifest.name)


def needed_by(manifests: Iterable[Any], off: Iterable[str]) -> dict[str, list[str]]:
    """For each module, the switched-on modules that need it: what each names
    as a dependency, and for the one that gives numbers, whoever's records take
    them (the start refuses without it, so it can't be switched off)."""
    from dotmac_kernel import record_numbers

    gone = set(off)
    giver = record_numbers.giver_module()
    found: dict[str, list[str]] = {}
    for manifest in manifests:
        if _code(manifest) not in gone:
            needs = {
                *getattr(manifest, "dependencies", ()),
                *getattr(manifest, "tenant_dependencies", ()),
            }
            if giver and record_numbers.takes_numbers(manifest):
                needs.add(giver)
            for dependency in needs - {_code(manifest)}:
                found.setdefault(dependency, []).append(_code(manifest))
    return {code: sorted(users) for code, users in found.items()}


def usable_off(manifests: Iterable[Any], wanted: Iterable[str]) -> frozenset[str]:
    """The part of `wanted` that can be off. A stale or impossible choice never
    stops the start."""
    listed = list(manifests)
    off = set(wanted) & {_code(m) for m in listed if not getattr(m, "stays_on", "")}
    while needed := off & set(needed_by(listed, off)):
        off -= needed
    return frozenset(off)


def missing_from_licence(db: Session, manifest: Any) -> bool:
    """Whether the licence in force does not include this module."""
    from dotmac_kernel.entitlements import is_entitled
    from dotmac_kernel.tenancy import resolve_single_tenant

    codes = [getattr(c, "code", c) for c in getattr(manifest, "capabilities", ())]
    if not codes:
        return False
    tenant = resolve_single_tenant(db)
    return not all(
        is_entitled(db, tenant_id=tenant.id, capability_code=str(code)).allowed
        for code in codes
    )


#: The schemas of the modules the installation switched off in this process. Not
#: what is off by default: a platform module's tables are written by its pages.
_off_schemas: set[str] = set()
#: The modules this process started without, by the saved choice.
_applied: set[str] = set()


def applied_off() -> frozenset[str]:
    return frozenset(_applied)


#: The schema of each module switched off here, and the one whose owed work
#: (``even_off``) is running now.
_off_modules: dict[str, str] = {}
_owing: ContextVar[str] = ContextVar("module_owing", default="")


def switched_off(schema: str | None) -> bool:
    """Whether a table in ``schema`` belongs to a module switched off here, and
    may get no new row now."""
    return schema in _off_schemas and schema != _owing.get()


def still_owes(manifest: Any) -> bool:
    """Whether what ``manifest`` owes (``even_off``) goes on although it does not
    run: the installation switched it, or a module it joins, off."""
    return bool({_code(manifest), *getattr(manifest, "joins", ())} & _applied)


@contextmanager
def owing(module_code: str) -> Iterator[None]:
    """Owed work of ``module_code``: it may write its own rows while off."""
    token = _owing.set(_off_modules.get(module_code, ""))
    try:
        yield
    finally:
        _owing.reset(token)


def owing_call(
    module_code: str, call: Callable[..., Any], *, flush: bool = True
) -> Callable[..., Any]:
    """``call`` as owed work. What it added to a session is written before it
    returns: the refusal of new rows is asked at the flush."""

    def run(*args: Any, **kwargs: Any) -> Any:
        with owing(module_code):
            found = call(*args, **kwargs)
            if flush and module_code in _off_modules:
                for value in (*args, *kwargs.values()):
                    db = getattr(value, "db", value)
                    if isinstance(db, Session):
                        # asked from within a flush, that flush writes it
                        if not db._flushing:
                            db.flush()
                        break
            return found

    return run


class ModuleSwitchedOff(ConflictError):
    """A new record of a module that is switched off; nothing is saved."""

    def __init__(self, where: str) -> None:
        super().__init__(
            f"{where}: its module is switched off",
            code="switched_off",
            refusal="This part is switched off.",
        )


def _refuse_new(session: Session, context: Any, instances: Any) -> None:
    if not _off_schemas:
        return
    for row in session.new:
        held = getattr(type(row), "__table__", None)
        if held is not None and switched_off(held.schema):
            raise ModuleSwitchedOff(f"{held.schema}.{held.name}")


event.listen(Session, "before_flush", _refuse_new)


def holds_money(manifests: Iterable[Any], going: Iterable[str]) -> dict[str, list[str]]:
    """For each module about to go off that holds money records, what is in it.
    A count that cannot be taken is said and refuses like a record."""
    wanted = set(going)
    found = {
        _code(manifest): held
        for manifest in manifests
        if _code(manifest) in wanted and (held := _money_in(manifest))
    }
    return found


def _money_in(manifest: Any) -> list[str]:
    from dotmac_kernel.models import Tenant
    from dotmac_kernel.session_runtime import resolve_database_runtime

    declared = getattr(manifest, "money_tables", ())
    if getattr(manifest, "keeps_money", False) and not any(
        item.kind == "money" for item in declared
    ):
        return ["it does not yet say which of its tables hold money"]
    lines: list[str] = []
    platform = set(getattr(manifest, "platform_tables", ()))
    for item in declared:
        if item.kind != "money":
            continue
        name = item.table.rpartition(".")[2]
        counted = select(func.count()).select_from(
            table(name, column("id"), schema=manifest.db_schema)
        )
        try:
            runtime = resolve_database_runtime()
            with runtime.platform_session() as db:
                if item.table in platform:
                    number = db.scalar(counted) or 0
                    tenants: list[UUID] = []
                else:
                    number = 0
                    tenants = list(db.scalars(select(Tenant.id)))
            for tenant_id in tenants:
                with runtime.tenant_session(tenant_id) as db:
                    number += db.scalar(counted) or 0
        except Exception as exc:  # unknown is never "none"
            _LOG.warning("money records not counted: %s", type(exc).__name__)
            lines.append(f"{name} could not be counted")
            continue
        if number:
            lines.append(f"{number} in {name}")
    return lines


def holds_open(manifests: Iterable[Any], going: Iterable[str]) -> dict[str, list[str]]:
    """For each module about to go off, what only it can still end
    (`OpenWork.keeps_on`): how many rows and the module's words for them. A
    link that gives the point ending them (`OpenWork.ended_by`) is held by the
    same rows, also when it goes alone. A count that cannot be taken is said
    and refuses like a row."""
    wanted = set(going)
    listed = [(_code(manifest), manifest) for manifest in manifests]
    givers = {code: _gives(manifest) for code, manifest in listed if code in wanted}
    found: dict[str, list[str]] = {}
    for owner, manifest in listed:
        for item in getattr(manifest, "still_open", None) or ():
            if not item.keeps_on:
                continue
            ends = getattr(item, "ended_by", "")
            held = sorted(
                code
                for code, points in givers.items()
                if code == owner or (ends and ends in points)
            )
            if held and (line := _open_line(manifest, item)):
                for code in held:
                    found.setdefault(code, []).append(line)
    return found


def _gives(manifest: Any) -> frozenset[str]:
    """The points this module or link gives something to."""
    return frozenset(one.point for one in getattr(manifest, "contributions", ()))


def _open_line(manifest: Any, item: Any) -> str:
    """How many rows of ``item`` stand, in words; empty: none."""
    from dotmac_kernel.models import Tenant
    from dotmac_kernel.session_runtime import resolve_database_runtime

    platform = {
        name.rpartition(".")[2] for name in getattr(manifest, "platform_tables", ())
    }
    counted = (
        select(func.count())
        .select_from(table(item.table, schema=manifest.db_schema))
        .where(text(item.where))
    )
    try:
        runtime = resolve_database_runtime()
        number = 0
        with runtime.platform_session() as db:
            if item.table in platform:
                number = db.scalar(counted) or 0
                tenants: list[UUID] = []
            else:
                tenants = list(db.scalars(select(Tenant.id)))
        for tenant_id in tenants:
            with runtime.tenant_session(tenant_id) as db:
                number += db.scalar(counted) or 0
    except Exception as exc:  # unknown is never "none"
        _LOG.warning("open rows not counted: %s", type(exc).__name__)
        return f"{item.table} could not be counted"
    if not number:
        return ""
    first = _first_named(manifest, item) if item.named_by else ""
    return f"{number} {item.reason}{first}"


def _first_named(manifest: Any, item: Any) -> str:
    """``: A, B`` of the first five open rows. Unreadable names say nothing:
    the count refuses all the same."""
    from dotmac_kernel.models import Tenant
    from dotmac_kernel.session_runtime import resolve_database_runtime

    query = (
        select(literal_column(item.named_by))
        .select_from(table(item.table, schema=manifest.db_schema))
        .where(text(item.where))
        .limit(5)
    )
    try:
        runtime = resolve_database_runtime()
        with runtime.platform_session() as db:
            tenants = list(db.scalars(select(Tenant.id)))
        found: list[str] = []
        for tenant_id in tenants:
            with runtime.tenant_session(tenant_id) as db:
                found += [str(x) for x in db.scalars(query)]
    except Exception as exc:
        _LOG.warning("open rows not named: %s", type(exc).__name__)
        return ""
    return f": {', '.join(found[:5])}"


#: What the preview always says about what happens while a module is off.
_MEANWHILE: Final = (
    "Events that only it handles wait, and are all delivered when it is back",
    "Events that others handle too, and dates of its rules and jobs, are lost to it",
)


#: What else a module says about the records of schemas about to be switched off,
#: asked in the organisation's session (a rule that acts on them, for example).
LeftBehind = Callable[["Session", UUID, frozenset[str]], Sequence[str]]
_left_behind: list[LeftBehind] = []


def left_behind(say: LeftBehind) -> None:
    if say not in _left_behind:
        _left_behind.append(say)


#: What a module ends at once when it is switched off, in the same press:
#: ``end(db, tenant_id, schemas, at, by)``, ``by`` the administrator who pressed.
SwitchingOff = Callable[["Session", UUID, frozenset[str], datetime, str], None]
_switching_off: list[SwitchingOff] = []


def on_switching_off(end: SwitchingOff) -> None:
    if end not in _switching_off:
        _switching_off.append(end)


#: What a module sets right when modules are switched on, in the same press:
#: ``begin(db, tenant_id, codes, at, by)``, ``codes`` of the modules coming on.
SwitchingOn = Callable[["Session", UUID, frozenset[str], datetime, str], None]
_switching_on: list[SwitchingOn] = []


def on_switching_on(begin: SwitchingOn) -> None:
    if begin not in _switching_on:
        _switching_on.append(begin)


def end_at_switching_on(codes: frozenset[str], *, at: datetime, by: str) -> None:
    """As ``end_at_switching_off``, for the modules coming on. A failure is
    logged and refuses nothing."""
    from dotmac_kernel.session_runtime import resolve_database_runtime
    from dotmac_kernel.tenancy import resolve_single_tenant

    for begin in _switching_on:
        try:
            runtime = resolve_database_runtime()
            with runtime.platform_session() as db:
                tenant_id = resolve_single_tenant(db).id
            with runtime.tenant_session(tenant_id) as db:
                begin(db, tenant_id, codes, at, by)
        except Exception as exc:
            _LOG.error("not set at switching on: %s", type(exc).__name__)


def end_at_switching_off(schemas: frozenset[str], *, at: datetime, by: str) -> None:
    """Each in the organisation's own session, after the choice is saved. A
    failure is logged and refuses nothing: the module's job does it again."""
    from dotmac_kernel.session_runtime import resolve_database_runtime
    from dotmac_kernel.tenancy import resolve_single_tenant

    for end in _switching_off:
        try:
            runtime = resolve_database_runtime()
            with runtime.platform_session() as db:
                tenant_id = resolve_single_tenant(db).id
            with runtime.tenant_session(tenant_id) as db:
                end(db, tenant_id, schemas, at, by)
        except Exception as exc:
            _LOG.error("not ended at switching off: %s", type(exc).__name__)


_saved_off: ContextVar[bool] = ContextVar("module_saved_off", default=False)


def saved_off() -> bool:
    """Whether the Modules page is asking a module that is already saved off
    what it still owes: nothing more happens with a save."""
    return _saved_off.get()


def still_owed(
    manifests: Iterable[Any], off: Iterable[str]
) -> list[tuple[str, list[str]]]:
    """For each module saved off whose job goes on: what it still owes. A count
    that cannot be taken is said."""
    wanted = set(off)
    token = _saved_off.set(True)
    try:
        return [
            (_code(manifest), lines)
            for manifest in manifests
            if _code(manifest) in wanted
            and any(
                getattr(j, "even_off", False) for j in getattr(manifest, "jobs", ())
            )
            and (lines := _open(getattr(manifest, "db_schema", None)))
        ]
    finally:
        _saved_off.reset(token)


def preview(
    manifests: Iterable[Any], going: Iterable[str], off: Iterable[str]
) -> list[tuple[str, list[str]]]:
    """For each module about to be switched off, what that leaves: the modules
    that lose parts, and the records still running."""
    listed = list(manifests)
    return [
        (
            _code(manifest),
            [
                *(
                    f"{_code(other)} loses the parts it has with {_code(manifest)}"
                    for other in listed
                    if _code(other) not in set(off)
                    and _code(manifest) in getattr(other, "works_with", ())
                ),
                *_stopping(manifest),
                *_open(getattr(manifest, "db_schema", None)),
                *_MEANWHILE,
            ],
        )
        for manifest in listed
        if _code(manifest) in set(going)
    ]


def _stopping(manifest: Any) -> list[str]:
    """The jobs that stop, and those that finish what was begun."""
    jobs = sorted(getattr(manifest, "jobs", ()), key=lambda job: job.code)
    return [
        f"Job goes on: {job.code}"
        if getattr(job, "even_off", False)
        else f"Job stops: {job.code}"
        for job in jobs
    ]


def _open(schema: str | None) -> list[str]:
    """Records in a running status, and what other modules say. A count that
    cannot be taken is said, never shown as none."""
    from dotmac_kernel.doctype import _KINDS
    from dotmac_kernel.session_runtime import resolve_database_runtime
    from dotmac_kernel.tenancy import resolve_single_tenant

    if schema is None:
        return []
    lines: list[str] = []
    try:
        runtime = resolve_database_runtime()
        with runtime.platform_session() as db:
            tenant_id = resolve_single_tenant(db).id
        for code, (kind, model) in sorted(_KINDS.items()):
            if model.__table__.schema != schema or not kind.lifecycle.running:
                continue
            column = getattr(model, kind.lifecycle.column)
            with runtime.tenant_session(tenant_id) as db:
                number = db.scalar(
                    select(func.count())
                    .select_from(model)
                    .where(column.in_(kind.lifecycle.running))
                )
            if number:
                lines.append(f"{number} {code} still running")
        for say in _left_behind:
            with runtime.tenant_session(tenant_id) as db:
                lines.extend(say(db, tenant_id, frozenset({schema})))
    except Exception as exc:  # the page still has to be usable
        _LOG.warning("open work not counted: %s", type(exc).__name__)
        lines.append("Open work could not be counted")
    return lines


#: How this process got its modules: "chosen", "last" or "recovery".
#: ``seen`` is the saved number this process read at its start.
_state: dict[str, str] = {"state": "chosen", "number": "0", "seen": "0"}


def held_events(modules: Iterable[Any]) -> dict[str, frozenset[str]]:
    """What the relay may not settle, and who may not have it yet, of what
    `for_worker` read: see `module_absence.held_handlers`. ``modules``:
    everything installed, links too."""
    records = module_absence.load(_state.get("absence", ""))
    return module_absence.held_handlers(modules, records, _applied)


#: ``number|time``: the choice the web app is starting with.
MODULES_TRYING: SettingSpec[str] = SettingSpec(
    domain=DOMAIN,
    key="modules_trying",
    value_type=SettingValueType("string"),
    default="",
    label="Module choice being started",
    owned_by="installation.modules",
    change_in="Modules",
)
register_specs([MODULES_TRYING])
#: Every module that ran at a start that worked. It only grows.
MODULES_RAN: SettingSpec[str] = SettingSpec(
    domain=DOMAIN,
    key="modules_ran",
    value_type=SettingValueType("string"),
    default="",
    label="Modules that have run",
    owned_by="installation.modules",
    change_in="Modules",
)
register_specs([MODULES_RAN])
#: Seconds after which a start that was never reported as working has failed.
_TRIAL: Final = 120


def running() -> tuple[str, str]:
    """``(state, number of the choice)`` of this process."""
    return _state["state"], _state["number"]


class ChoiceUnreadable(RuntimeError):
    """In production the saved choice could not be read. Nothing is assumed."""


@dataclasses.dataclass(frozen=True)
class _Saved:
    off: frozenset[str] = frozenset()
    number: str = "0"
    #: ``(number, time, codes)`` of the last choice that worked.
    last: tuple[str, str, frozenset[str]] | None = None
    failed: str = ""
    absence: str = ""
    ran: str = ""
    #: ``(number, when first tried)``.
    trying: tuple[str, str] = ("", "")


def _no_table(exc: Exception) -> bool:
    """A new installation before its tables: no choice was ever made."""
    original = getattr(exc, "orig", None)
    return getattr(original, "sqlstate", None) == "42P01" or "no such table" in str(exc)


def _read() -> _Saved:
    from dotmac_kernel.session_runtime import resolve_database_runtime

    # The rows themselves: no registry is installed this early in a start.
    try:
        with resolve_database_runtime().platform_session() as db:
            rows = db.execute(
                select(DomainSetting.key, DomainSetting.value_text).where(
                    DomainSetting.tenant_id.is_(None),
                    DomainSetting.domain == str(DOMAIN),
                    DomainSetting.key.in_(
                        (
                            MODULES_OFF.key,
                            MODULES_NUMBER.key,
                            MODULES_LAST.key,
                            MODULES_FAILED.key,
                            MODULES_ABSENCE.key,
                            MODULES_RAN.key,
                            MODULES_TRYING.key,
                        )
                    ),
                    DomainSetting.is_active.is_(True),
                )
            ).all()
    except Exception as exc:
        if _no_table(exc):
            return _Saved()
        raise
    held = {key: value or "" for key, value in rows}
    parts = held.get(MODULES_LAST.key, "").split("|")
    return _Saved(
        names(held.get(MODULES_OFF.key)),
        held.get(MODULES_NUMBER.key) or "0",
        (parts[0], parts[1], names(parts[2])) if len(parts) == 3 else None,
        held.get(MODULES_FAILED.key, ""),
        held.get(MODULES_ABSENCE.key, ""),
        held.get(MODULES_RAN.key, ""),
        _pair(held.get(MODULES_TRYING.key, "")),
    )


def _pair(text: str) -> tuple[str, str]:
    number, _, when = text.partition("|")
    return number, when


def _never_started(saved: _Saved) -> bool:
    """Tried for a while and never reported working: a start check refuses it,
    and starting it again would go on for ever."""
    number, when = saved.trying
    if number != saved.number or (saved.last and saved.last[0] == number):
        return False
    try:
        since = datetime.now(UTC) - datetime.fromisoformat(when)
    except ValueError:
        return False
    return since.total_seconds() > _TRIAL


def _apply(
    spec: ProductAssemblySpec,
    wanted: frozenset[str],
    number: str,
    state: str = "chosen",
) -> ProductAssemblySpec:
    off = usable_off(spec.modules, wanted)
    # A record written between the choice and this start keeps its module on.
    if holding := holds_money(spec.modules, off):
        _LOG.error("left on, they hold money records: %s", ", ".join(sorted(holding)))
        off = usable_off(spec.modules, off - set(holding))
    if holding := holds_open(spec.modules, off):
        _LOG.error(
            "left on, only they can end what is open: %s", ", ".join(sorted(holding))
        )
        off = usable_off(spec.modules, off - set(holding))
    take_books_back()
    if any(getattr(m, "keeps_books", False) for m in spec.modules if _code(m) in off):
        set_books_aside()
    _state.update(state=state, number=number)
    # off by the application's own configuration counts as running: platform
    # pages write such a module's tables
    _state["runs"] = ",".join(sorted({_code(m) for m in spec.modules} - off))
    _state["empty"] = _still_empty(spec, off)
    _applied.clear()
    _applied.update(off)
    _off_modules.clear()
    _off_modules.update(
        (_code(m), str(schema))
        for m in spec.modules
        if _code(m) in off and (schema := getattr(m, "db_schema", None))
    )
    _off_schemas.clear()
    _off_schemas.update(_off_modules.values())
    offered = replace(spec, module_choice=True)
    if not off:
        return offered
    return replace(
        offered,
        disabled_modules=spec.disabled_modules | off,
        platform_web_modules=spec.platform_web_modules - off,
    )


def _recovery(spec: ProductAssemblySpec) -> ProductAssemblySpec:
    """Nothing is composed differently, so that it can't fail to be built; the
    gate refuses every page and call, and no optional module takes a new row."""
    optional = usable_off(spec.modules, {_code(m) for m in spec.modules})
    take_books_back()
    _state.update(state="recovery", number="0")
    _applied.clear()
    _off_schemas.clear()
    _off_schemas.update(
        str(schema)
        for m in spec.modules
        if _code(m) in optional and (schema := getattr(m, "db_schema", None))
    )
    return replace(spec, module_choice=True)


#: Tests set this: they have no database, and no choice to lose.
_unread_is_released: list[bool] = []


def assume_released_when_unread() -> None:
    _unread_is_released[:] = [True]


#: Seconds between tries: a database often comes up just after its server.
_WAITS: Final = (1, 2, 4, 8, 16)


def _read_in_time() -> _Saved:
    for wait in _WAITS:
        try:
            return _read()
        except Exception as exc:
            _LOG.warning("module choice not read, again: %s", type(exc).__name__)
            time.sleep(wait)
    return _read()


def chosen(spec: ProductAssemblySpec) -> ProductAssemblySpec:
    """`spec` with the installation's choice applied. Unreadable after a short
    wait: in production `ChoiceUnreadable`, so that the process does not start
    and its supervisor starts it again; elsewhere (no database at hand) as
    released."""
    if not dataclasses.is_dataclass(spec) or not hasattr(spec, "module_choice"):
        return spec
    saved = _saved()
    return _apply(spec, saved.off, saved.number)


def _saved() -> _Saved:
    try:
        saved = _read() if _unread_is_released else _read_in_time()
    except Exception as exc:
        from dotmac_kernel.config import settings

        if settings.is_production and not _unread_is_released:
            raise ChoiceUnreadable(type(exc).__name__) from None
        _LOG.warning("module choice not read: %s", type(exc).__name__)
        saved = _Saved()
    _state["seen"] = saved.number
    _state["absence"] = saved.absence
    _state["ran"] = saved.ran
    # started or saved a choice before: it may have been on before any record
    _state["older"] = "yes" if saved.last or saved.number != "0" else ""
    _state["stuck"] = "yes" if _never_started(saved) else ""
    _state["trying"] = saved.trying[0]
    return saved


class ChoiceWaiting(RuntimeError):
    """The web app has not yet said whether the saved choice can be started."""


def for_worker(spec: ProductAssemblySpec, *, wait: bool = True) -> ProductAssemblySpec:
    """`spec` for a process that follows the web app (relay, job runner, its
    child processes): the saved choice once the web app has started with it, the
    last working one where it could not; before that `ChoiceWaiting`, so that
    nothing is claimed. ``wait=False``: the last working one meanwhile."""
    if not dataclasses.is_dataclass(spec) or not hasattr(spec, "module_choice"):
        return spec
    saved = _saved()
    off, number = saved.off, saved.number
    if number != "0" and not (saved.last and saved.last[0] == number):
        if saved.last is None or (wait and saved.failed != number):
            raise ChoiceWaiting("the web app has not started with the saved choice")
        number, off = saved.last[0], saved.last[2]
    elif saved.last and saved.last[0] == number:
        off = saved.last[2]
    return _apply(spec, off, number)


def changed() -> bool:
    """Whether another choice has been saved since this process read it. A
    choice that cannot be read now is not a change."""
    try:
        return _read().number != _state["seen"]
    except Exception as exc:
        _LOG.warning("module choice not read: %s", type(exc).__name__)
        return False


def watch(stop: Callable[[], None], every: float = 10.0) -> None:
    """Call ``stop`` once when the saved choice changes, so that this process
    ends and its supervisor starts it with the new one."""
    if _unread_is_released:
        return

    def look() -> None:
        while True:
            time.sleep(every)
            if changed():
                _LOG.warning("the module choice changed: stopping to start again")
                stop()
                return

    threading.Thread(target=look, name="module-choice", daemon=True).start()


def _keep(setting: SettingSpec[str], value: str) -> None:
    from dotmac_kernel.session_runtime import resolve_database_runtime
    from dotmac_kernel.settings_resolver import upsert_by_key

    try:
        with resolve_database_runtime().platform_session() as db:
            upsert_by_key(db, DOMAIN, setting.key, value, tenant_id=None)
            db.commit()
    except Exception as exc:  # no database at hand, or before its tables
        _LOG.warning("%s not kept: %s", setting.key, type(exc).__name__)


def _record_worked() -> None:
    value = "|".join(
        (_state["number"], datetime.now(UTC).isoformat(), ",".join(sorted(_applied)))
    )
    _keep(MODULES_LAST, value)
    ran = names(_state.get("ran")) | names(_state.get("runs"))
    if not names(_state.get("ran")) and _state.get("older"):
        ran |= _applied  # the first record: what is off already counts as used
    if ran != names(_state.get("ran")):
        _keep(MODULES_RAN, ",".join(sorted(ran)))


def never_on() -> frozenset[str]:
    """The installed modules switched off here that never held anything in this
    installation, so they are nobody: switched off with every table empty (and
    still so at this start), or never run since the list of what ran is kept.
    What is not known was on."""
    try:
        records = module_absence.load(_state.get("absence", ""))
    except ValueError:
        return frozenset()
    ran = names(_state.get("ran"))
    unused = frozenset(_applied) - ran - set(records) if ran else frozenset()
    return unused | (names(_state.get("empty")) & _applied)


def holds_nothing(manifest: Any) -> bool:
    """Whether no table of the module holds a row, in any organisation. A
    module with no tables, or a count that cannot be taken, is not "nothing"."""
    from dotmac_kernel.models import Tenant
    from dotmac_kernel.session_runtime import resolve_database_runtime

    platform = {
        name.rpartition(".")[2] for name in getattr(manifest, "platform_tables", ())
    }
    owned = {
        name.rpartition(".")[2] for name in getattr(manifest, "tables", ())
    } - platform
    if not owned and not platform:
        return False

    def any_row(db: Session, tables: set[str]) -> bool:
        return any(
            db.scalar(
                select(literal(1))
                .select_from(table(name, schema=manifest.db_schema))
                .limit(1)
            )
            is not None
            for name in sorted(tables)
        )

    try:
        runtime = resolve_database_runtime()
        with runtime.platform_session() as db:
            if any_row(db, platform):
                return False
            tenants = list(db.scalars(select(Tenant.id)))
        for tenant_id in tenants:
            with runtime.tenant_session(tenant_id) as db:
                if any_row(db, owned):
                    return False
    except Exception as exc:  # unknown is never "nothing"
        _LOG.warning("tables not counted: %s", type(exc).__name__)
        return False
    return True


def _still_empty(spec: ProductAssemblySpec, off: frozenset[str]) -> str:
    """Of the modules switched off while empty, those that are empty now."""
    try:
        records = module_absence.load(_state.get("absence", ""))
    except ValueError:
        return ""
    return ",".join(
        sorted(
            _code(m)
            for m in spec.modules
            if _code(m) in off
            and records.get(_code(m), {}).get("empty")
            and holds_nothing(m)
        )
    )


def was_on(db: Session, code: str) -> bool:
    """Whether module ``code`` may hold data in this installation. ``False``:
    read it as nothing, and read nothing of it. ``True`` while it is off: its
    data may not be read as nothing; refuse or ask it.

    Installed: it runs, or was switched off (a record of that), or ran at a
    start that was kept. Not installed: the kernel's ledger names its schema
    and tables are left behind there. Not known is ``True``."""
    installed = names(_state.get("runs")) | _applied
    if code in installed:
        return code not in never_on()
    wanted = code.replace("-", "_")
    for owner in MIGRATION_OWNER_LEDGER:
        if owner.owner.replace("-", "_") == wanted:
            return inspect(db.connection()).has_schema(owner.db_schema)
    return True


def left_out_holding(db: Session, code: str) -> bool:
    """Whether this application was released without module ``code`` although
    the database keeps it: recorded at an upgrade and never taken off
    (``removal``, which counts what is open first), or, where no upgrade ever
    recorded it, its schema is there. What it holds can't be read here, so it is
    never read as nothing open. ``False``: never here, taken off with nothing
    open, or here (running or switched off)."""
    from dotmac_kernel.contributions import lacks_module
    from dotmac_kernel.namespaces import module_schema
    from dotmac_kernel.removal import ModuleState

    if not lacks_module(code):
        return False
    if inspect(db.connection()).has_table(ModuleState.__tablename__):
        state = db.scalar(select(ModuleState.state).where(ModuleState.module == code))
        if state is not None:
            return state != "off"
    return inspect(db.connection()).has_schema(module_schema(code))


def compose(
    spec: ProductAssemblySpec, create: Callable[[ProductAssemblySpec], _App]
) -> _App:
    """The web app with the saved choice. Where it can't be built with it, the
    last choice that worked; where there is none, recovery. Never everything."""
    applied = chosen(spec)
    number = _state["number"]
    try:
        if _state.get("stuck"):
            raise RuntimeError("the app never finished starting with this choice")
        # Said once for a number: the time it was first tried stands.
        if number != "0" and _state.get("trying") != number:
            _keep(MODULES_TRYING, f"{number}|{datetime.now(UTC).isoformat()}")
        app = create(applied)
    except Exception as exc:
        _LOG.error("the app can't be built with the module choice: %s", exc)
        if applied.disabled_modules != spec.disabled_modules:
            _keep(MODULES_FAILED, number)
        last = None
        try:
            last = _read().last
        except Exception as unread:
            _LOG.warning("last choice not read: %s", type(unread).__name__)
        if last is not None and last[2] != _applied:
            try:
                fallback = create(_apply(spec, last[2], last[0], "last"))
                # Also where nothing is off (all switched on again): others
                # must not wait for a choice that never works.
                _keep(MODULES_FAILED, number)
                _when_started(fallback)
                return fallback
            except Exception as again:
                _LOG.error("nor with the last working one: %s", again)
        if applied.disabled_modules == spec.disabled_modules:
            raise  # no choice is involved: the fault is the code's
        gated = _gated(create(_recovery(spec)))
        _when_started(gated, worked=False)
        return gated
    _when_started(app)
    return app


def _when_started(app: Any, *, worked: bool = True) -> None:
    """When the start has passed its checks: say the choice worked, and watch
    for another one (in production: finish what runs, end, be started again)."""
    router = getattr(app, "router", None)
    inner = getattr(router, "lifespan_context", None)
    if router is None or inner is None:
        return

    @asynccontextmanager
    async def started(running_app: Any) -> Any:
        from dotmac_kernel.config import settings

        async with inner(running_app) as state:
            if worked:
                _record_worked()
            if settings.is_production:
                watch(lambda: os.kill(os.getpid(), signal.SIGTERM))
            yield state

    router.lifespan_context = started


#: What answers in recovery: sign-in, health and the Modules page.
_RECOVERY_PATHS: Final = frozenset(
    {
        "/health",
        "/platform",
        "/platform/login",
        "/platform/logout",
        "/platform/session/renew",
        "/platform/modules",
    }
)


def allowed_in_recovery(path: str) -> bool:
    return path.startswith("/static/") or (path.rstrip("/") or "/") in _RECOVERY_PATHS


def _gated(app: _App) -> _App:
    from starlette.responses import PlainTextResponse

    async def only_recovery(request: Any, call_next: Any) -> Any:
        if not allowed_in_recovery(request.url.path):
            return PlainTextResponse("Recovery: not available", status_code=503)
        return await call_next(request)

    add = getattr(app, "middleware", None)
    if add is None:  # nothing to gate: never hand it over open
        raise RuntimeError("recovery needs an app that takes middleware")
    add("http")(only_recovery)
    return app


__all__ = [
    "DOMAIN",
    "LICENCE_STOPS",
    "MODULES_ABSENCE",
    "MODULES_RAN",
    "left_out_holding",
    "never_on",
    "holds_nothing",
    "was_on",
    "MODULES_FAILED",
    "MODULES_OFF",
    "MODULES_LAST",
    "MODULES_NUMBER",
    "MODULES_TRYING",
    "STOPS",
    "ChoiceUnreadable",
    "ChoiceWaiting",
    "LeftBehind",
    "ModuleSwitchedOff",
    "allowed_in_recovery",
    "applied_off",
    "assume_released_when_unread",
    "changed",
    "chosen",
    "compose",
    "for_worker",
    "held_events",
    "holds_money",
    "end_at_switching_off",
    "end_at_switching_on",
    "left_behind",
    "on_switching_off",
    "on_switching_on",
    "saved_off",
    "still_owed",
    "missing_from_licence",
    "names",
    "needed_by",
    "preview",
    "running",
    "switched_off",
    "usable_off",
    "watch",
]
