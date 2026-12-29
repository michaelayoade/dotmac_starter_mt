"""What the app's administrator sees about its health: lines that modules declare.

A module puts `HealthSection`s in its manifest (`health_sections`). The page shows
every section of every enabled module and knows none of them by name.

Every line is working, not working or not known. Not known is the default: a
line says working only on a sign no older than the age in the settings. A section
is read on its own thread with its own session and time limit; one that fails or
does not answer shows as not known and the rest is served.

A `deployment` section says something about the whole installation (its parts,
backups, provider connections) and is read with the platform session. Where the
deployment declares one organisation, its administrator sees it; where it
declares several, only the platform operator does; where it declares neither,
nobody does. The organisation's page says so under the section's title.

A line's name and value are shown as the section gives them: never put an
address, a secret or a person's details in them.
"""

from __future__ import annotations

import contextvars
import json
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from dotmac_kernel.delivery_models import DISPATCH_PENDING, CommunicationDispatch
from dotmac_kernel.web_surfaces import LocalizedText

ORGANISATION = "organisation"
DEPLOYMENT = "deployment"
WORKING = "working"
NOT_WORKING = "not_working"
UNKNOWN = "unknown"
#: Why a deployment section is not read here.
OPERATOR = "operator"
UNDECLARED = "undeclared"

_SIGN_MAX_AGE = 900
_TIMEOUT = 2.0
_BACKUP_MAX_AGE = 7200
#: How far ahead of this clock a time may be and still be believed.
_TOLERANCE = 300
#: Connections of the app the page may hold at once.
_CONNECTIONS = 2
#: The status file `dotmac-deployment-foundation`'s backup checker writes.
BACKUP_STATUS_SCHEMA = "dotmac.foundation.backup-health.v1"


def _setting(app: Any, name: str, default: Any) -> Any:
    settings = getattr(app.state, "monitoring_settings", None)
    return getattr(settings, name, default)


@dataclass(frozen=True, slots=True)
class HealthContext:
    app: Any
    #: The session for the section's scope.
    db: Session
    #: None on the platform side, which serves only `deployment` sections.
    tenant_id: UUID | None

    def fresh(self, at: datetime | None) -> bool:
        """Whether something seen at `at` still says how things are."""
        if at is None:
            return False
        limit = _setting(self.app, "health_sign_max_age_seconds", _SIGN_MAX_AGE)
        age = (datetime.now(UTC) - aware(at)).total_seconds()
        return age <= limit and not self.ahead(at)

    def ahead(self, at: datetime | None) -> bool:
        """Whether `at` is further in the future than clocks may differ."""
        return at is not None and _ahead(self.app, at)


def _ahead(app: Any, at: datetime) -> bool:
    tolerance = _setting(app, "health_clock_tolerance_seconds", _TOLERANCE)
    return (aware(at) - datetime.now(UTC)).total_seconds() > tolerance


def aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class HealthLine:
    name: str
    value: str = ""
    state: str = UNKNOWN
    since: datetime | None = None
    #: What the section's action is given. Empty: no action on this line.
    ref: str = ""
    #: Set where ``value`` is a record's id: its type ("" not known). The page
    #: shows it only to who may read that record.
    of_record: str | None = None

    def __post_init__(self) -> None:
        if self.state not in (WORKING, NOT_WORKING, UNKNOWN):
            raise ValueError("unknown health state")


@dataclass(frozen=True, slots=True)
class HealthAction:
    """Something a person marks on a line. `run` gets the line's `ref` and the
    person's id, returns what was marked in words a later reader understands (a
    job's name and time), which the audit line keeps, and raises `LookupError`
    when there is nothing to mark."""

    label: LocalizedText
    run: Callable[[HealthContext, str, str], str]


@dataclass(frozen=True, slots=True)
class HealthSection:
    code: str
    title: LocalizedText
    read: Callable[[HealthContext], Sequence[HealthLine]]
    scope: str = ORGANISATION
    action: HealthAction | None = None
    order: int = 100
    #: The list behind the section, as `surface:route` of the declaring module.
    page: str = ""
    #: When a line that is not working warns somebody: "now", "workday" or never.
    alarm: str = ""

    def __post_init__(self) -> None:
        if self.scope not in (ORGANISATION, DEPLOYMENT):
            raise ValueError("unknown health scope")
        if self.alarm not in ("", "now", "workday"):
            raise ValueError("unknown health alarm")
        if self.page and len(self.page.split(":")) != 2:
            raise ValueError("a health page is surface:route")


@dataclass(frozen=True, slots=True)
class ReadSection:
    owner: str
    section: HealthSection
    lines: tuple[HealthLine, ...]
    #: `OPERATOR` or `UNDECLARED` where the section is not read here.
    elsewhere: str = ""


def _parts(context: HealthContext) -> list[HealthLine]:
    from dotmac_kernel.monitoring.screen import monitoring_checks

    settings = getattr(context.app.state, "monitoring_settings", None)
    if settings is not None:
        # Within the section's own limit, so that a hung check is named.
        limit = min(
            settings.check_timeout_seconds,
            settings.health_section_timeout_seconds * 0.75,
        )
        settings = settings.model_copy(update={"check_timeout_seconds": limit})
    with _connection(context.app) as free:
        if not free:
            return [HealthLine("checks", "no free connection")]
        checks = monitoring_checks(context.app, settings)
    if not checks:
        return [HealthLine("checks", "not set up")]
    return [
        HealthLine(
            item.name,
            item.error or "",
            WORKING if item.state == "ok" else NOT_WORKING,
            since=item.since,
        )
        for item in checks
    ]


def _messages(context: HealthContext) -> list[HealthLine]:
    from dotmac_kernel.given_up import NOBODY, application_types, open_condition
    from dotmac_kernel.messaging.models import OutboxEvent
    from dotmac_kernel.messaging.relay import FAILING_MARK, parse_failing
    from dotmac_kernel.outbox_event_types import unheard_event_types

    mine = OutboxEvent.tenant_id == context.tenant_id
    pending = OutboxEvent.status == "pending"
    # what no running module nor the application hears does not wait for the relay
    unheard: frozenset[str] = frozenset()
    registry = getattr(context.app.state, "module_registry", None)
    if registry is not None:
        inventory = getattr(context.app.state, "module_inventory", None) or ()
        off = {row.code for row in inventory if not row.enabled}
        heard = {spec.event_type for _, spec in registry.event_handlers(off)}
        unheard = unheard_event_types(heard | application_types())
    awaited = OutboxEvent.event_type.not_in(sorted(unheard))

    def count(*where: Any) -> int:
        return (
            context.db.scalar(
                select(func.count()).select_from(OutboxEvent).where(mine, *where)
            )
            or 0
        )

    oldest = context.db.scalar(
        select(func.min(OutboxEvent.created_at)).where(
            mine,
            pending,
            awaited,
            or_(
                OutboxEvent.available_at <= datetime.now(UTC),
                OutboxEvent.last_error.is_not(None),
            ),
        )
    )
    sent = context.db.scalar(select(func.max(OutboxEvent.sent_at)).where(mine))
    # A message that has waited too long shows a relay that does not send; only a
    # recent delivery shows one that does.
    if context.ahead(oldest):
        relay = UNKNOWN
    elif oldest is not None and not context.fresh(oldest):
        relay = NOT_WORKING
    else:
        relay = WORKING if context.fresh(sent) else UNKNOWN
    failing = count(pending, OutboxEvent.attempts > 0)
    # held events are charged no attempt: their failures are said on the row
    held = [
        found
        for said in context.db.scalars(
            select(OutboxEvent.last_error).where(
                mine, pending, OutboxEvent.last_error.contains(FAILING_MARK)
            )
        )
        if (found := parse_failing(said))
    ]
    dead = count(open_condition())
    by_somebody = or_(
        OutboxEvent.last_error.is_(None), OutboxEvent.last_error != NOBODY
    )
    left = count(OutboxEvent.status == "dead", by_somebody) - dead
    return [
        HealthLine("waiting", str(count(pending, awaited)), relay, since=oldest),
        HealthLine("failing", str(failing), NOT_WORKING if failing else relay),
        HealthLine(
            "held_failing",
            f"{len(held)}, tried {max(times for times, _, _ in held)} times"
            if held
            else "0",
            NOT_WORKING if held else relay,
            since=min((since for _, since, _ in held), default=None),
        ),
        HealthLine("given_up", str(dead), NOT_WORKING if dead else relay),
        HealthLine("left_by_a_person", str(left), relay),
    ]


def _mail(context: HealthContext) -> list[HealthLine]:
    """Messages that did not go out, in the last day: the queue counts what
    waits, not what a provider refused for good."""
    from dotmac_kernel.delivery_models import CommunicationDispatch as Sent

    hours = _setting(context.app, "health_undelivered_hours", 24)
    since = datetime.now(UTC) - timedelta(hours=hours)
    rows = context.db.execute(
        select(Sent.status, func.count())
        .where(
            Sent.tenant_id == context.tenant_id,
            Sent.status.in_(("failed", "dead")),
            Sent.terminal_at >= since,
        )
        .group_by(Sent.status)
    )
    found = {status: number for status, number in rows}
    return [
        HealthLine(name, str(count), NOT_WORKING if count else WORKING)
        for name, count in (
            ("refused", found.get("failed", 0)),
            ("given_up", found.get("dead", 0)),
        )
    ]


def _backups(context: HealthContext) -> list[HealthLine]:
    """One line a dataset: the newest copy at the second place and its alarm."""
    path = _setting(context.app, "backup_status_file", "")
    if not path:
        return [HealthLine("backups", "not set up")]
    status = json.loads(Path(path).read_text("utf-8"))
    if status["schema"] != BACKUP_STATUS_SCHEMA:
        raise ValueError("not a backup status file")
    checked = datetime.fromtimestamp(status["checked_at_epoch"], UTC)
    # The checker's own limit, so that this page and its alarm cannot differ.
    limit = status.get("max_check_age_seconds", _BACKUP_MAX_AGE)
    age = (datetime.now(UTC) - checked).total_seconds()
    stale = not -_TOLERANCE <= age <= limit
    ages = status.get("ages", {})
    files = status.get("files", {})
    lines = []
    for dataset, problems in sorted(status["datasets"].items()):
        age = ages.get(dataset)
        bad = {"missing", "damaged", "future-dated", "too-small"} & set(problems)
        newest = (
            None
            if age is None or bad
            else datetime.fromtimestamp(status["checked_at_epoch"] - age, UTC)
        )
        of_files = files.get(dataset, {})
        if stale:
            state = UNKNOWN
        elif problems:
            state = NOT_WORKING
        else:
            # Files in no backup: never shown as working.
            state = UNKNOWN if of_files.get("outside") else WORKING
        value = "; ".join(
            text for text in (", ".join(problems), of_files.get("said", "")) if text
        )
        lines.append(HealthLine(str(dataset), value, state, since=newest))
    return lines or [HealthLine("backups", "no dataset")]


def _database(context: HealthContext) -> list[HealthLine]:
    """How the database's migrations stand to the running code."""
    check = getattr(context.app.state, "schema_check", None)
    if check is None:
        return [HealthLine("migrations", "not declared by this app")]
    state = check.state(context.db)
    if not state.checked:
        return [HealthLine("migrations", "not checked on this database")]
    if state.behind:
        return [
            HealthLine(module, f"behind: expects {revision}", NOT_WORKING)
            for module, revision in state.behind
        ]
    if state.ahead:
        value = f"ahead of this version: {', '.join(state.ahead)}"
    else:
        value = "up to date"
    return [HealthLine("migrations", value, WORKING)]


def _follow_ups(context: HealthContext) -> list[HealthLine]:
    from dotmac_kernel.record_follow_ups import followed_types, outstanding

    assert context.tenant_id is not None
    found = outstanding(context.db, context.tenant_id)
    types = followed_types(context.db, context.tenant_id, [row[0] for row in found])
    lines = [
        HealthLine(what, record, NOT_WORKING, at, ref, of_record=types.get(ref, ""))
        for ref, what, record, at in found
    ]
    return lines or [HealthLine("actions", "0", WORKING)]


def _followed(context: HealthContext, ref: str, person_id: str) -> str:
    from dotmac_kernel.record_follow_ups import mark_done, outstanding

    assert context.tenant_id is not None
    for _, what, record, _at in outstanding(context.db, context.tenant_id, ref=ref):
        # written here, so the line clears from whichever page runs the mark
        mark_done(context.db, context.tenant_id, ref, person_id)
        return f"{what} {record}"
    raise LookupError(ref)


def _no_modules(context: HealthContext) -> list[HealthLine]:
    return [HealthLine("modules", "not declared by this app")]


def _books(context: HealthContext) -> list[HealthLine]:
    """An app without books says so, with what it keeps to be booked."""
    from dotmac_kernel.booking import has_books, kept_not_sent
    from dotmac_kernel.models import BookingOrder

    if has_books():
        return [HealthLine("books", "installed", WORKING)]
    assert context.tenant_id is not None
    kept = len(kept_not_sent(context.db, context.tenant_id))
    if not kept:
        return [HealthLine("books", "none, and nothing is kept", WORKING)]
    since = context.db.scalar(
        select(func.min(BookingOrder.created_at)).where(
            BookingOrder.tenant_id == context.tenant_id,
            BookingOrder.ended_on.is_(None),
        )
    )
    return [
        HealthLine(
            "books",
            f"this app keeps bookings but has no books: {kept} kept",
            NOT_WORKING,
            since,
        )
    ]


def _address(context: HealthContext) -> list[HealthLine]:
    """Without the application's address nothing with a link goes out."""
    from dotmac_kernel.branding import get_brand
    from dotmac_kernel.page_addresses import (
        ADDRESS_NOT_SET,
        typed_address,
        usable_address,
    )

    base = typed_address(context.db) or usable_address(get_brand().get("app_url"))
    if base:
        return [HealthLine("address", base, WORKING)]
    return [
        HealthLine(
            "address",
            f"{ADDRESS_NOT_SET.default}: nothing with a link goes out",
            NOT_WORKING,
        )
    ]


def _history(context: HealthContext) -> list[HealthLine]:
    """The seals of the history: that they are being made, and what the last
    check of them found."""
    from dotmac_kernel.audit import AuditEvent
    from dotmac_kernel.history_seals import (
        CHECK_EVERY,
        HOUR,
        LATE,
        TURNS,
        UNSEALED_AFTER,
    )
    from dotmac_kernel.models import AuditSeal, AuditSealCheck

    mine = AuditSeal.tenant_id == context.tenant_id
    sealed, first, upper = context.db.execute(
        select(
            func.max(AuditSeal.sealed_at),
            func.min(AuditSeal.sealed_at),
            func.max(AuditSeal.upper_at),
        ).where(mine, AuditSeal.kind == HOUR)
    ).one()
    at = AuditEvent.created_at
    waiting = select(AuditEvent.id).where(
        AuditEvent.tenant_id == context.tenant_id,
        at < datetime.now(UTC) - UNSEALED_AFTER,
    )
    if upper is not None:
        waiting = waiting.where(at >= upper)
    behind = context.db.scalar(waiting.limit(1)) is not None
    stale = datetime.now(UTC) - 2 * CHECK_EVERY
    found = context.db.scalar(
        select(AuditSealCheck)
        .where(AuditSealCheck.tenant_id == context.tenant_id)
        .order_by(AuditSealCheck.checked_at.desc())
        .limit(1)
    )
    if found is None:
        overdue = first is not None and aware(first) < stale
        check = HealthLine(
            "check", "not checked yet", NOT_WORKING if overdue else UNKNOWN
        )
    else:
        fresh = aware(found.checked_at) > stale
        said = found.said
        if not found.problems:
            said = (
                f"{found.seals} seals; what is new and the newest week match, "
                f"older hours are read again in turn ({TURNS} checks)"
            )
        if found.removed:
            said += f"; {found.removed} rows removed under the law"
        if found.late:
            said += f"; {found.late} lines came late"
            entries = context.db.scalar(
                select(AuditSeal.entries)
                .where(mine, AuditSeal.kind == LATE)
                .order_by(AuditSeal.number.desc())
                .limit(1)
            )
            day = context.db.scalar(
                select(func.max(at)).where(
                    AuditEvent.tenant_id == context.tenant_id,
                    AuditEvent.id.in_([UUID(key) for key in entries or ()]),
                )
            )
            if day is not None:
                said += f", the last of {aware(day).date().isoformat()}"
        state = WORKING if fresh and not found.problems else NOT_WORKING
        check = HealthLine("check", said, state, since=aware(found.checked_at))
    said, state = "", WORKING
    if behind:
        said, state = "history older than three hours is not sealed", NOT_WORKING
    elif sealed is None:
        said, state = "none yet", UNKNOWN
    return [
        HealthLine(
            "last seal",
            said,
            state,
            since=None if sealed is None else aware(sealed),
        ),
        check,
    ]


def _api_keys(context: HealthContext) -> list[HealthLine]:
    """Which secret API keys are hashed with, and what changing it ends."""
    from dotmac_kernel.config import machine_key_errors, settings
    from dotmac_kernel.machine_auth import machine_key_source

    source = machine_key_source()
    if source:
        said = (
            f"from {source}. Changing it ends every API key, connections "
            "between applications included"
        )
        if source == "SESSION_HASH_SECRET":
            said += "; so does setting MACHINE_CREDENTIAL_HMAC_KEY later"
        return [HealthLine("secret", said, WORKING)]
    wrong = machine_key_errors(settings)
    why = wrong[0] if wrong else "SESSION_HASH_SECRET is not set on this installation"
    said = f"missing: {why}; no API key can be made or used"
    return [HealthLine("secret", said, NOT_WORKING)]


def _left_out_links(context: HealthContext) -> list[HealthLine]:
    """What two modules would do together and don't here, and why."""
    registry = getattr(context.app.state, "module_registry", None)
    lines = []
    for joins, missing in getattr(registry, "left_out_links", ()):
        said = f"Left out: {', '.join(missing)} is not installed"
        if "approvals" in missing:
            said += ". A switch that asks for an approval here cannot be met"
        lines.append(HealthLine(" and ".join(joins), said, WORKING))
    return lines or [HealthLine("links", "none left out", WORKING)]


def waiting_after_restore(
    context: HealthContext,
    roads: Sequence[tuple[str, Any, tuple[Any, ...]]],
) -> list[HealthLine]:
    """What waits on each road of a module, read only: of ``(name, the column
    that says when a row was made, the conditions that make it waiting)``. The
    section that shows it links its list through `HealthSection.page`."""
    from dotmac_kernel.app_keys import outside_paused, pause_of

    if not outside_paused(context.db):
        return [HealthLine("waiting", "nothing waits", WORKING)]
    pause = pause_of(context.db)
    # as `confirm-restore` counts: made in the pause's own second is old
    cut = pause.at + timedelta(seconds=1) if pause and pause.at else None
    lines = []
    for name, made, where in roads:
        total, oldest = context.db.execute(
            select(func.count(made), func.min(made)).where(*where)
        ).one()
        since = 0
        if cut is not None:
            since = context.db.scalar(
                select(func.count(made)).where(*where, made >= cut)
            )
        said = f"{total - since} from before the pause, {since} since"
        lines.append(
            HealthLine(
                name,
                said if total else "none",
                NOT_WORKING if total else WORKING,
                since=aware(oldest) if oldest else None,
            )
        )
    return lines


def _after_restore(context: HealthContext) -> list[HealthLine]:
    """What a restored database waits for (D-1558, D-1582)."""
    # here, not at the top: app_keys imports what declares health sections
    from dotmac_kernel.app_keys import file_mark, outside_paused, pause_of

    if not outside_paused(context.db):
        lines = [HealthLine("outside work", "nothing waits", WORKING)]
        if not file_mark():  # D-2406: `publish` and `ensure` write none
            said = (
                "Closed: no restore mark can be read. On the server: "
                "dotmac-app-key pause, then dotmac-app-key confirm-restore "
                "(remove a damaged restore.mark first)."
            )
            lines.append(HealthLine("published lists", said, NOT_WORKING))
        return lines
    pause = pause_of(context.db)
    if pause is None:  # no app key recorded, or a test copy
        said = "Waits: no app key, or a test copy"
        return [HealthLine("outside work", said, NOT_WORKING)]

    def shown(at: datetime | None) -> str:
        return f"{at:%Y-%m-%d %H:%M} UTC" if at else "not known"

    since = shown(pause.backup_at) if pause.backup_at else "the backup"
    said = (
        ("data of", shown(pause.backup_at)),
        ("paused", shown(pause.at)),
        (
            "payments",
            f"Payments since {since} are read again after the confirm. Those "
            "started since appear under provider reports.",
        ),
        (
            "bank files",
            f"Files for the bank taken since {since} aren't known here: compare "
            "with the bank's statement before making a new one.",
        ),
        ("charging", "Needs a new press"),
        (
            "access",
            f"People who left, lost a role or a key since {since} have it back; "
            "so do changed passwords and second steps, support and remote access, "
            "and links to one record that were taken back. Take it away again "
            "first: Users here, and Keys for other "
            "applications.",
        ),
        (
            "remote access",
            f"Remote access given since {since} isn't known here: look at the device.",
        ),
        ("on the server", "dotmac-app-key confirm-restore"),
    )
    mail = (
        "mail",
        CommunicationDispatch.created_at,
        (
            CommunicationDispatch.tenant_id == context.tenant_id,
            CommunicationDispatch.status == DISPATCH_PENDING,
        ),
    )
    lines = [
        HealthLine(name, value, NOT_WORKING, since=pause.at) for name, value in said
    ]
    return lines + waiting_after_restore(context, (mail,))


#: The kernel's own sections; it has no manifest to declare them in.
KERNEL_SECTIONS = (
    HealthSection(
        "kernel.restore",
        LocalizedText("kernel.health.restore", "After a restore"),
        _after_restore,
        order=5,
    ),
    HealthSection(
        "kernel.api_keys",
        LocalizedText("kernel.health.api_keys", "API keys"),
        _api_keys,
        order=28,
    ),
    HealthSection(
        "kernel.links",
        LocalizedText("kernel.health.links", "Left out between modules"),
        _left_out_links,
        order=31,
    ),
    HealthSection(
        "kernel.parts",
        LocalizedText("kernel.health.parts", "Parts"),
        _parts,
        scope=DEPLOYMENT,
        order=10,
        alarm="now",
    ),
    HealthSection(
        "kernel.address",
        LocalizedText("kernel.health.address", "Application address"),
        _address,
        order=12,
        alarm="now",
    ),
    HealthSection(
        "kernel.books",
        LocalizedText("kernel.health.books", "Books"),
        _books,
        order=20,
    ),
    HealthSection(
        "kernel.database",
        LocalizedText("kernel.health.database", "Database"),
        _database,
        scope=DEPLOYMENT,
        order=15,
        alarm="now",
    ),
    HealthSection(
        "kernel.history",
        LocalizedText("kernel.health.history", "History seals"),
        _history,
        order=25,
        alarm="now",
    ),
    HealthSection(
        "kernel.backups",
        LocalizedText("kernel.health.backups", "Backups"),
        _backups,
        scope=DEPLOYMENT,
        order=20,
    ),
    HealthSection(
        "kernel.messages",
        LocalizedText("kernel.health.messages", "Messages"),
        _messages,
        order=50,
        alarm="workday",
    ),
    HealthSection(
        "kernel.undelivered",
        LocalizedText("kernel.health.undelivered", "Not delivered"),
        _mail,
        order=52,
        alarm="workday",
    ),
    HealthSection(
        "kernel.follow_ups",
        LocalizedText("kernel.health.follow_ups", "Not followed up"),
        _follow_ups,
        order=55,
        action=HealthAction(
            LocalizedText("kernel.health.follow_ups.done", "Done by hand"), _followed
        ),
        alarm="workday",
    ),
)
_MODULES_MISSING = HealthSection(
    "kernel.modules",
    LocalizedText("kernel.health.modules", "Modules"),
    _no_modules,
    order=30,
)


def _enabled_modules(app: Any) -> Sequence[Any]:
    registry = app.state.module_registry
    inventory = getattr(app.state, "module_inventory", None)
    if inventory is None:
        return registry.enabled_order()
    enabled = {row.code for row in inventory if row.enabled}
    return [m for m in registry.startup_order() if m.code in enabled]


def health_sections(app: Any) -> list[tuple[str, HealthSection]]:
    """Every section, with its owner: the kernel's and each enabled module's."""
    found = [("kernel", section) for section in KERNEL_SECTIONS]
    if getattr(app.state, "module_registry", None) is None:
        found.append(("kernel", _MODULES_MISSING))
    else:
        for manifest in _enabled_modules(app):
            found += [(manifest.code, section) for section in manifest.health_sections]
    codes = [section.code for _, section in found]
    if len(set(codes)) != len(codes):
        raise ValueError("two health sections have one code")
    return sorted(found, key=lambda pair: (pair[1].order, pair[1].code))


def declared_tenancy() -> str | None:
    """ "single" or "multi" when the deployment says which, else None."""
    from dotmac_kernel.config import settings
    from dotmac_kernel.tenancy import bound_single_tenant

    if bound_single_tenant() is not None:
        return "single"
    return settings.tenancy if "tenancy" in settings.model_fields_set else None


def withheld(section: HealthSection, tenant_id: UUID) -> str:
    """Why this organisation's administrator does not get the section, or ""."""
    from dotmac_kernel.tenancy import bound_single_tenant

    if section.scope == ORGANISATION:
        return ""
    mode = declared_tenancy()
    if mode == "multi":
        return OPERATOR
    bound = bound_single_tenant()
    if mode == "single" and bound is not None and bound.id == tenant_id:
        return ""
    return UNDECLARED


def context_for(
    app: Any,
    section: HealthSection,
    tenant_id: UUID,
    db: Session,
    platform_db: Session,
) -> HealthContext | None:
    """For a mark. None where the section is not for this administrator."""
    if withheld(section, tenant_id):
        return None
    return HealthContext(
        app, platform_db if section.scope == DEPLOYMENT else db, tenant_id
    )


def _sessions(scope: str, tenant_id: UUID | None) -> AbstractContextManager[Session]:
    from dotmac_kernel.session_runtime import resolve_database_runtime

    runtime = resolve_database_runtime()
    if scope == DEPLOYMENT:
        return runtime.platform_session()
    return runtime.tenant_session(tenant_id)


_slots: dict[tuple[int, int], threading.BoundedSemaphore] = {}


@contextmanager
def _connection(app: Any, wait: float | None = None) -> Iterator[bool]:
    """One of the connections the page may hold; False when none came free."""
    size = _setting(app, "health_max_connections", _CONNECTIONS)
    slot = _slots.setdefault((id(app), size), threading.BoundedSemaphore(size))
    if wait is None:
        wait = _setting(app, "health_section_timeout_seconds", _TIMEOUT)
    free = slot.acquire(timeout=max(wait, 0))
    try:
        yield free
    finally:
        if free:
            slot.release()


class _NoConnection(Exception):
    pass


class _Deferred:
    """A section's session, opened only if the section uses it."""

    def __init__(
        self,
        app: Any,
        open_session: Callable[[], AbstractContextManager[Session]],
        limit: float,
    ) -> None:
        self._app = app
        self._open_session = open_session
        self._limit = limit
        # Giving up on a free connection leaves time to say so.
        self._deadline = time.monotonic() + limit * 0.75
        self._db: Session | None = None
        #: What must be left again, in reverse order.
        self.held: list[AbstractContextManager[Any]] = []

    def __getattr__(self, name: str) -> Any:
        if self._db is None:
            slot = _connection(self._app, self._deadline - time.monotonic())
            if not slot.__enter__():
                slot.__exit__(None, None, None)
                raise _NoConnection
            self.held.append(slot)
            session = self._open_session()
            db = session.__enter__()
            self.held.append(session)
            if db.get_bind().dialect.name == "postgresql":
                # So that a hung query ends too, not only the wait for it.
                db.execute(
                    text("SELECT set_config('statement_timeout', :ms, true)"),
                    {"ms": str(int(self._limit * 1000))},
                )
            self._db = db
        return getattr(self._db, name)


def _checked(app: Any, line: object) -> HealthLine:
    """A line as the page can show it; anything else fails its section."""
    if not isinstance(line, HealthLine):
        raise TypeError("a section returns health lines")
    texts = (line.name, line.value, line.ref)
    if not all(isinstance(value, str) for value in texts) or not (
        line.since is None or isinstance(line.since, datetime)
    ):
        raise TypeError("a health line holds texts and a time")
    if line.state == WORKING and line.since is not None and _ahead(app, line.since):
        return replace(line, state=UNKNOWN)
    return line


class _Reading:
    def __init__(
        self, app: Any, section: HealthSection, tenant_id: UUID | None, limit: float
    ) -> None:
        self.lines: tuple[HealthLine, ...] | None = None
        self.started = time.monotonic()
        # A test, or an app with sessions of its own, sets `health_sessions`.
        opener = getattr(app.state, "health_sessions", None) or _sessions

        def read() -> None:
            db = _Deferred(app, lambda: opener(section.scope, tenant_id), limit)
            try:
                try:
                    lines = section.read(
                        HealthContext(app, cast(Session, db), tenant_id)
                    )
                    self.lines = tuple(_checked(app, line) for line in lines)
                finally:
                    error = sys.exc_info()
                    while db.held:
                        db.held.pop().__exit__(*error)
            except _NoConnection:
                self.lines = (HealthLine("read", "no free connection"),)
            except Exception as error:
                self.lines = (HealthLine("read", type(error).__name__),)

        context = contextvars.copy_context()
        self.thread = threading.Thread(
            target=context.run, args=(read,), daemon=True, name="health-section"
        )


_running: dict[tuple[int, str, UUID | None], _Reading] = {}
_lock = threading.Lock()


def _start(app: Any, section: HealthSection, tenant_id: UUID | None) -> _Reading:
    """One reading of a section at a time, so hung ones do not pile up."""
    limit = _setting(app, "health_section_timeout_seconds", _TIMEOUT)
    key = (id(app), section.code, tenant_id)
    with _lock:
        reading = _running.get(key)
        if reading is None or not reading.thread.is_alive():
            reading = _running[key] = _Reading(app, section, tenant_id, limit)
            reading.thread.start()
    return reading


def _read_all(
    app: Any, found: Sequence[tuple[str, HealthSection, str]], tenant_id: UUID | None
) -> list[ReadSection]:
    limit = _setting(app, "health_section_timeout_seconds", _TIMEOUT)
    readings = [
        None if reason else _start(app, section, tenant_id)
        for _, section, reason in found
    ]
    result = []
    for (owner, section, reason), reading in zip(found, readings, strict=True):
        if reading is None:
            result.append(ReadSection(owner, section, (), elsewhere=reason))
            continue
        reading.thread.join(max(reading.started + limit - time.monotonic(), 0))
        lines = reading.lines
        if lines is None:
            lines = (HealthLine("read", "no answer in time"),)
        result.append(ReadSection(owner, section, lines))
    return result


def read_sections(app: Any, tenant_id: UUID) -> list[ReadSection]:
    """Every section for an organisation's administrator."""
    found = [
        (owner, section, withheld(section, tenant_id))
        for owner, section in health_sections(app)
    ]
    return _read_all(app, found, tenant_id)


def read_deployment_sections(app: Any) -> list[ReadSection]:
    """The sections about the whole installation, for the platform operator."""
    reason = "" if declared_tenancy() else UNDECLARED
    found = [
        (owner, section, reason)
        for owner, section in health_sections(app)
        if section.scope == DEPLOYMENT
    ]
    return _read_all(app, found, None)


__all__ = [
    "BACKUP_STATUS_SCHEMA",
    "DEPLOYMENT",
    "HealthAction",
    "HealthContext",
    "HealthLine",
    "HealthSection",
    "KERNEL_SECTIONS",
    "NOT_WORKING",
    "OPERATOR",
    "ORGANISATION",
    "ReadSection",
    "UNDECLARED",
    "UNKNOWN",
    "WORKING",
    "aware",
    "context_for",
    "declared_tenancy",
    "health_sections",
    "read_deployment_sections",
    "read_sections",
    "waiting_after_restore",
    "withheld",
]
