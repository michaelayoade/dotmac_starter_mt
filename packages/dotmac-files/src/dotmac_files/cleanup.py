"""The one job that deletes stored bytes.

It is switched off until someone turns it on, per declared use (the setting
``<use>.purge``; files with no use: ``purge_without_use``). While a use is off,
nothing of it is marked or deleted. It first removes the objects of rows marked
for deletion by an earlier, committed run (or by `request_deletion`), then marks
files no record has used for their declared time: only a use that declares
``unused_after_days``, and never a file with an active link or hold, one a
declared column still holds, or a taken-over file. Links and holds are asked
again before bytes go. A run gives up after ``FAILURES_IN_A_ROW`` failed
deletions (the storage is down), and looks at no more than ``HELD_PER_RUN``
files that are kept, starting each run further on so the files behind them are
reached. Deleting an object twice is harmless, so a run that stops anywhere is
run again. The application says which storage it uses, once, at
start, with `install_storage`.
"""

from __future__ import annotations

import logging
from calendar import monthrange
from datetime import datetime, timedelta
from typing import Any, Final

from dotmac_kernel.app_keys import outside_paused
from dotmac_kernel.cache import Scope, TenantScope
from dotmac_kernel.jobs import JobOutcome, JobSpec
from dotmac_kernel.keeping_times import removal_held
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import Session

from dotmac_files.contracts import (
    FileHeld,
    FileInUse,
    FileState,
    PurgeResult,
    RetainedOriginal,
)
from dotmac_files.models import (
    PlatformFileHold,
    PlatformFileLink,
    PlatformStoredFile,
    TenantFileHold,
    TenantFileLink,
    TenantRemovedObject,
    TenantStoredFile,
)
from dotmac_files.physical import delete_object, scope_prefix
from dotmac_files.providers import StorageBoundaryViolation, StorageProvider
from dotmac_files.references import is_referenced
from dotmac_files.service import (
    _has_row,
    active_link,
    deletion_target,
    finalize_purge,
    has_active_hold,
    request_deletion,
)
from dotmac_files.uses import (
    file_uses,
    keep_unused_months,
    purge_enabled_uses,
    purge_without_use,
    storage_code,
    unused_after_days,
)

BATCH: Final[int] = 100
DEFAULT_PURGE_LIMIT: Final[int] = 500
FAILURES_IN_A_ROW: Final[int] = 100
HELD_PER_RUN: Final[int] = 1000
INTERVAL_SECONDS: Final[int] = 6 * 3600

logger = logging.getLogger(__name__)

_PROVIDERS: dict[str, StorageProvider] = {}
#: What a link brought, beside the application's own: never the default.
_BROUGHT: dict[str, StorageProvider] = {}
_purge_limit = DEFAULT_PURGE_LIMIT
#: What the application bound: fixed for the life of the process.
_bound: tuple[tuple[StorageProvider, ...], int] | None = None


def _after(when: Any, key: Any, last: tuple[Any, ...] | None) -> tuple[Any, ...]:
    """The rows behind the last one read, in the order of (when, key)."""
    if last is None:
        return ()
    return (or_(when > last[0], and_(when == last[0], key > last[1])),)


class StorageNotInstalled(RuntimeError):
    """Files wait to be deleted and the application gave no storage for them."""


def install_storage(
    *providers: StorageProvider, purge_limit: int = DEFAULT_PURGE_LIMIT
) -> None:
    """Give the job the storage it deletes from, and its limit per run.

    Once per process: the same again does nothing, anything else is refused."""
    global _PROVIDERS, _bound, _purge_limit
    if type(purge_limit) is not int or purge_limit < 1:
        raise ValueError("the purge limit is a positive whole number")
    wanted = (providers, purge_limit)
    if _bound == wanted:
        return  # a storage added since stays
    if _bound is not None:
        raise RuntimeError("the files storage is already installed differently")
    own = {provider.code: provider for provider in providers}
    for provider in providers:
        if own[provider.code] != provider:
            # rows keep the code: the last one is where they were written so far
            raise RuntimeError(
                f"two storages are called {provider.code!r}: give the one that "
                "holds no files a code of its own"
            )
    for code, brought in _BROUGHT.items():
        if own.get(code, brought) != brought:
            raise RuntimeError(f"the storage {code!r} is already installed")
    _bound = wanted
    # the application's own first: its first one is the default
    _PROVIDERS = {**own, **_BROUGHT} if own else {}
    _purge_limit = purge_limit


def add_storage(provider: StorageProvider) -> None:
    """One more storage beside the application's own, before or after
    ``install_storage``. Found by its code, never the default. Nothing bound
    changes: a code already taken is refused."""
    global _PROVIDERS
    bound = _PROVIDERS.get(provider.code) or _BROUGHT.get(provider.code)
    if bound is not None and bound != provider:
        raise RuntimeError(f"the storage {provider.code!r} is already installed")
    _BROUGHT[provider.code] = provider
    if _PROVIDERS:
        _PROVIDERS = {**_PROVIDERS, provider.code: provider}


def application_storage() -> StorageProvider:
    """Where the application said files are kept. None said: refused, so that
    nothing lands on a disk nobody chose."""
    if not _PROVIDERS:
        raise StorageNotInstalled(
            "say where files are kept: call dotmac_files.install_storage at start"
        )
    return next(iter(_PROVIDERS.values()))


def installed_provider(code: str) -> StorageProvider:
    """The storage the application installed under this code."""
    provider = _PROVIDERS.get(code) or _BROUGHT.get(code)
    if provider is None:
        raise StorageNotInstalled(f"no storage {code!r} is installed")
    return provider


def upload_provider(db: Session, *, scope: Scope) -> StorageProvider:
    """Where new files of this scope go, by setting."""
    code = storage_code(db, scope=scope)
    if code:
        return installed_provider(code)
    return application_storage()


def _months_before(when: datetime, months: int) -> datetime:
    """The same day that many months earlier, or the month's last."""
    year, month = divmod(when.year * 12 + when.month - 1 - months, 12)
    day = min(when.day, monthrange(year, month + 1)[1])
    return when.replace(year=year, month=month + 1, day=day)


def _unused_before(
    db: Session, scope: Scope, use: str, now: datetime
) -> datetime | None:
    """Files of this kind unused since before this may go; None: none may. The
    declared days and the set keeping time both hold: the longer wins."""
    found = []
    if days := unused_after_days(db, scope=scope, use_code=use):
        found.append(now - timedelta(days=days))
    if months := keep_unused_months(db, scope=scope, use_code=use):
        found.append(_months_before(now, months))
    return min(found, default=None)


def request_unused_deletions(
    db: Session, *, scope: Scope, now: datetime, limit: int = BATCH
) -> int:
    """Mark unused files of declared uses for deletion; returns how many."""
    tenant = isinstance(scope, TenantScope)
    stored: Any = TenantStoredFile if tenant else PlatformStoredFile
    link: Any = TenantFileLink if tenant else PlatformFileLink
    hold: Any = TenantFileHold if tenant else PlatformFileHold
    enabled = set(purge_enabled_uses(db, scope=scope))
    uses = [
        (use, cutoff)
        for use in file_uses()
        if use.code in enabled and (cutoff := _unused_before(db, scope, use.code, now))
    ]
    marked = 0
    for use, cutoff in uses:
        if marked >= limit:
            break
        query = select(stored.created_at, stored.id).where(
            stored.use_code == use.code,
            # one the storage lost goes by its keeping time all the same
            stored.state.in_(
                (FileState.AVAILABLE, FileState.MISSING, FileState.DAMAGED)
            ),
            stored.taken_over_at.is_(None),
            stored.created_at < cutoff,
            ~exists().where(
                link.file_id == stored.id,
                (link.released_at.is_(None)) | (link.released_at >= cutoff),
            ),
            ~exists().where(hold.file_id == stored.id, hold.released_at.is_(None)),
        )
        if isinstance(scope, TenantScope):
            query = query.where(
                stored.tenant_id == scope.tenant_id,
                # one in the recycle bin is the bin's to end
                stored.deleted_at.is_(None),
            )
        marked += _mark_from_window(
            db,
            scope=scope,
            query=query,
            order=(stored.created_at, stored.id),
            now=now,
            limit=limit - marked,
            held_limit=max(1, HELD_PER_RUN // len(uses)),
        )
    return marked


def _mark_from_window(
    db: Session,
    *,
    scope: Scope,
    query: Any,
    order: tuple[Any, Any],
    now: datetime,
    limit: int,
    held_limit: int,
) -> int:
    """Mark what is unused, oldest first, looking at no more than `held_limit`
    files that are kept. Where there are more candidates than that, each run
    starts that much further on (by the clock, so nothing is stored) and wraps
    round, so every file is looked at in some run."""
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    start = 0
    if total > held_limit:
        start = int(now.timestamp() // INTERVAL_SECONDS) * held_limit % total
    ordered = query.order_by(*order)
    last: tuple[Any, ...] | None = None
    if start:
        last = tuple(db.execute(ordered.offset(start - 1).limit(1)).one())
    marked = held = looked = 0
    while marked < limit and held < held_limit and looked < total:
        page = list(db.execute(ordered.where(*_after(*order, last)).limit(BATCH)))
        if not page:
            if last is None:
                break
            last = None  # round to the oldest
            continue
        last = tuple(page[-1])
        for _, file_id in page:
            if marked >= limit or held >= held_limit or looked >= total:
                break
            looked += 1
            tenant_id = scope.tenant_id if isinstance(scope, TenantScope) else None
            if (
                tenant_id is not None and removal_held(db, tenant_id, file_id=file_id)
            ) or is_referenced(db, tenant_id=tenant_id, file_id=file_id):
                held += 1
                continue
            try:
                request_deletion(db, scope=scope, file_id=file_id, now=now)
            except (FileInUse, FileHeld):
                held += 1
                continue
            marked += 1
    return marked


def _held_outside(db: Session) -> set[str]:
    """Storage whose files wait: outside, while outside work is paused."""
    outside = {
        code
        for code, provider in _PROVIDERS.items()
        if getattr(provider, "reaches_outside", False)
    }
    return outside if outside and outside_paused(db) else set()


def purge_pending_deletions(
    db: Session,
    *,
    scope: Scope,
    requested_before: datetime,
    now: datetime,
    limit: int | None = None,
) -> PurgeResult:
    """Delete the objects of rows marked before ``requested_before``, oldest
    first, until the installed limit is purged or none is left to try.

    With no storage installed at all, waiting rows raise `StorageNotInstalled`.
    A provider that is not installed leaves its rows pending; a file that fails
    waits for the next run without stopping the others, until
    ``FAILURES_IN_A_ROW`` fail one after another. A taken-over row is
    purged without touching its object and is reported in ``retained``.
    """
    tenant = isinstance(scope, TenantScope)
    stored: Any = TenantStoredFile if tenant else PlatformStoredFile
    waiting = select(stored.deletion_requested_at, stored.id).where(
        stored.state == FileState.DELETION_PENDING,
        stored.deletion_requested_at < requested_before,
    )
    if isinstance(scope, TenantScope):
        waiting = waiting.where(stored.tenant_id == scope.tenant_id)
    switched_on = stored.use_code.in_(purge_enabled_uses(db, scope=scope))
    if purge_without_use(db, scope=scope):
        switched_on = or_(switched_on, stored.use_code.is_(None))
    waiting = waiting.where(switched_on)
    if not _PROVIDERS:
        own = waiting.where(stored.taken_over_at.is_(None)).limit(1)
        if db.scalar(own) is not None:
            raise StorageNotInstalled("call dotmac_files.install_storage at start")
    may = sorted(set(_PROVIDERS) - _held_outside(db))
    query = waiting.where(
        stored.provider_code.in_(may) | stored.taken_over_at.is_not(None)
    ).order_by(stored.deletion_requested_at, stored.id)
    wanted = limit or _purge_limit
    purged = failed = in_a_row = 0
    retained: list[RetainedOriginal] = []
    # A file that fails stays among the oldest: read on past it.
    last: tuple[Any, ...] | None = None
    while purged < wanted and in_a_row < FAILURES_IN_A_ROW:
        behind = _after(stored.deletion_requested_at, stored.id, last)
        page = list(db.execute(query.where(*behind).limit(BATCH)))
        if not page:
            break
        last = tuple(page[-1])
        for _, file_id in page:
            if purged >= wanted or in_a_row >= FAILURES_IN_A_ROW:
                break
            if isinstance(scope, TenantScope) and removal_held(
                db, scope.tenant_id, file_id=file_id
            ):
                continue  # a legal hold opened since: it waits
            try:
                with conflict_savepoint(db):
                    target = deletion_target(db, scope=scope, file_id=file_id)
                    if active_link(
                        db, scope=scope, file_id=file_id
                    ) is not None or has_active_hold(db, scope=scope, file_id=file_id):
                        raise FileInUse(f"file {file_id} is linked or held")
                    if not target.taken_over:
                        delete_object(_PROVIDERS[target.provider_code], target=target)
                    finalize_purge(db, target=target, now=now)
            except Exception as error:  # one bad file must not stop the run
                logger.error(
                    "file purge failed file=%s error=%s", file_id, type(error).__name__
                )
                failed += 1
                in_a_row += 1
                continue
            in_a_row = 0
            if target.taken_over:
                retained.append(
                    RetainedOriginal(
                        target.id, target.provider_code, target.storage_key
                    )
                )
            purged += 1
    return PurgeResult(purged=purged, failed=failed, retained=tuple(retained))


def purge_removed_objects(
    db: Session, *, scope: TenantScope, limit: int
) -> tuple[int, int]:
    """Delete the bytes of files removed from the recycle bin, oldest first,
    of the uses switched on; returns (deleted, failed).

    An object another file row still names is kept and only leaves the queue."""
    if removal_held(db, scope.tenant_id):  # a legal hold: their subject is gone
        return 0, 0
    switched_on = TenantRemovedObject.use_code.in_(purge_enabled_uses(db, scope=scope))
    if purge_without_use(db, scope=scope):
        switched_on = or_(switched_on, TenantRemovedObject.use_code.is_(None))
    if held := _held_outside(db):
        switched_on = and_(switched_on, TenantRemovedObject.provider_code.not_in(held))
    queued = db.scalars(
        select(TenantRemovedObject)
        .where(TenantRemovedObject.tenant_id == scope.tenant_id, switched_on)
        .order_by(TenantRemovedObject.created_at, TenantRemovedObject.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    ).all()
    purged = failed = 0
    for item in queued:
        try:
            with conflict_savepoint(db):
                if not item.storage_key.startswith(scope_prefix(scope)):
                    raise StorageBoundaryViolation("queued key is outside the tenant")
                if not _has_row(
                    db, scope.tenant_id, item.provider_code, item.storage_key
                ):
                    installed_provider(item.provider_code).delete(item.storage_key)
                    purged += 1
                db.delete(item)
                db.flush()
        except Exception as error:  # one bad object must not stop the run
            logger.error(
                "removed file purge failed file=%s error=%s",
                item.file_id,
                type(error).__name__,
            )
            failed += 1
    return purged, failed


def run_file_cleanup(session: Session, scope: Scope, run_context: Any) -> JobOutcome:
    now = run_context.started_at
    result = purge_pending_deletions(
        session, scope=scope, requested_before=now, now=now
    )
    removed = failed = 0
    if isinstance(scope, TenantScope):
        removed, failed = purge_removed_objects(
            session, scope=scope, limit=max(0, _purge_limit - result.purged)
        )
    marked = request_unused_deletions(session, scope=scope, now=now)
    return JobOutcome(
        detail=(
            f"marked {marked}, purged {result.purged + removed}, "
            f"failed {result.failed + failed}; "
            f"{len(result.retained)} originals still exist (see the audit trail)"
        ),
        counters={
            "marked": marked,
            "purged": result.purged + removed,
            "failed": result.failed + failed,
            "originals_retained": len(result.retained),
        },
    )


CLEANUP_JOBS: Final[tuple[JobSpec, ...]] = (
    JobSpec(
        code="file_cleanup",
        handler="dotmac_files.cleanup:run_file_cleanup",
        plane="tenant",
        interval_seconds=INTERVAL_SECONDS,
        description=(
            "Delete the bytes of files marked for deletion, and mark files unused "
            "for longer than their declared use allows."
        ),
        # The schedule is fixed; what it may delete is switched on per use.
        pausable=False,
    ),
)

__all__ = [
    "CLEANUP_JOBS",
    "DEFAULT_PURGE_LIMIT",
    "StorageNotInstalled",
    "install_storage",
    "installed_provider",
    "upload_provider",
    "purge_pending_deletions",
    "request_unused_deletions",
    "run_file_cleanup",
]
