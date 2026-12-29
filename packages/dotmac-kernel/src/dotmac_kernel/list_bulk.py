"""The bulk runner: preview, confirm with a signed token, run once per record.

Four steps, no shortcut:

1. **Select** rows, or "all matching" (read through the list's one reader).
2. **Preview** (``preview_bulk``): how many will change and which are skipped,
   each with a reason CODE (the screen words it; nothing is worded here). Nothing
   changes. A selection above the cap (setting ``lists/bulk_cap``) is refused,
   never trimmed.
3. **Confirm** (``run_bulk``): the preview returns a signed token that holds the
   person, tenant, list, action, the exact set of ids WITH EACH RECORD'S VERSION,
   the values asked for, an expiry and a nonce. A record that differs now (its
   version, or gone, or no longer applicable) is shown as changed by someone else
   and not run; the others still run. The person is ``ctx.actor_id`` and the
   permissions are ``ctx.permissions``: the list's read and the action's own are
   both required, nothing else is accepted. A token is single-use (recorded through
   ``dotmac_kernel.idempotency``, same transaction as the effects), is refused
   for any other person, and is refused when forged, altered or expired.
4. **Run**: the action's own governed command once per record, in id order,
   inside its own savepoint, with its own permission check; the command writes
   its own audit entry. One refusal does not stop the others. An unexpected
   error propagates and the caller's transaction rolls back, so a crash before
   the end saves nothing. The result lists each record as done, refused with a
   reason, or changed by someone else.

There is no bulk delete: a delete is never declared ``bulk``.
Acting on your own account stays refused: ``ctx.actor_id`` and any ids the caller
names in ``own_ids`` are skipped with the code ``own_account``. A record row must
carry ``version``; one without is skipped with ``no_version``. The command gets
the context first (``ctx``, with its session, person and permissions) and the version
as its last argument and raises ``RecordChanged`` when it is stale.

Pure functions over a session, a reader and callbacks: no response object.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import partial
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from dotmac_kernel.action_preview import work_out, worked_seal
from dotmac_kernel.audit_record import same_asker
from dotmac_kernel.booking import BookedLine, banks_not_cash
from dotmac_kernel.commands import _all_named
from dotmac_kernel.idempotency import execute_once
from dotmac_kernel.list_action import (
    CHANGED,
    DONE,
    REFUSED,
    booked_seal,
    many_rows,
    over_many,
    run_one,
    show_one,
)
from dotmac_kernel.lists import (
    BULK_BOOKING_CAP,
    BULK_CAP,
    BULK_EACH_CAP,
    BULK_TOKEN_TTL_SECONDS,
    REQUEST_KEY_HOURS,
    ActionKind,
    ActionRefused,
    ActionSpec,
    FieldErrors,
    ListContext,
    ListSpec,
    RecordLookup,
    clean_action_values,
    counted_seal,
)
from dotmac_kernel.records import installed_record_register
from dotmac_kernel.session_runtime import resolve_database_runtime
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

SCOPE: Final[str] = "list.bulk"
#: One stored key for each row done by a ``bulk="each"`` press.
EACH_SCOPE: Final[str] = "list.bulk.each"
log = logging.getLogger(__name__)
#: Reason codes (the screen words them).
SKIP_NOT_FOUND: Final[str] = "not_found"
SKIP_NOT_APPLICABLE: Final[str] = "not_applicable"
SKIP_OWN_ACCOUNT: Final[str] = "own_account"
SKIP_NO_VERSION: Final[str] = "no_version"
#: Outcomes of ``run_each`` beside those of ``run_one``.
FAULT: Final[str] = "fault"
NOT_TRIED: Final[str] = "not_tried"


class BulkError(Exception):
    """Base for a refused bulk step; nothing was changed."""


class BulkForbidden(BulkError):
    """Not a bulk action of this list, or no permission for it."""


class BulkTooLarge(BulkError):
    def __init__(self, count: int, cap: int) -> None:
        super().__init__(f"{count} records exceeds the bulk cap of {cap}")
        self.count = count
        self.cap = cap


class BulkTokenInvalid(BulkError):
    """Forged, altered, expired, or issued to someone else or for something else."""


class BulkTokenUsed(BulkError):
    """The token was already confirmed once."""


class BulkFieldsInvalid(BulkError):
    """A value failed the action's field checks (the same checks a single run
    makes). Nothing was changed; ``errors`` and ``values`` redraw the form."""

    def __init__(self, exc: FieldErrors) -> None:
        super().__init__(str(exc))
        self.errors = exc.errors
        self.values = exc.values


class BulkSetChanged(BulkError):
    """The set that would change is no longer the one previewed: preview again."""


@dataclass(frozen=True, slots=True)
class BulkPreview:
    action: str
    ids: tuple[str, ...]
    skipped: tuple[tuple[str, str], ...]
    token: str
    #: A ``hard`` action: its counts added up over the records that will change.
    counts: Mapping[str, int] = field(default_factory=dict)
    #: A booking action, jointly: ``(record id, why it would be refused)``.
    refused: tuple[tuple[str, str], ...] = ()
    #: ``(currency, amount booked)``, the two sides being equal.
    totals: tuple[tuple[str, Decimal], ...] = ()
    #: ``(account, the right that shows it, currency, debit, credit)``.
    accounts: tuple[tuple[str, str, str, Decimal, Decimal], ...] = ()
    #: ``bulk="each"``: ``(record id, what its press comes to)``, row by row.
    lines: tuple[tuple[str, tuple[str, ...]], ...] = ()

    @property
    def will_change(self) -> int:
        return len(self.ids)


@dataclass(frozen=True, slots=True)
class BulkOutcome:
    id: str
    outcome: str
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class BulkResult:
    outcomes: tuple[BulkOutcome, ...]
    #: What the run really booked, as `BulkPreview`'s.
    totals: tuple[tuple[str, Decimal], ...] = ()
    accounts: tuple[tuple[str, str, str, Decimal, Decimal], ...] = ()

    def count(self, outcome: str) -> int:
        return sum(1 for o in self.outcomes if o.outcome == outcome)


def bulk_cap(db: Session, tenant_id: UUID) -> int:
    return int(resolve(db, BULK_CAP, tenant_id=tenant_id))


def _bulk_action(ctx: ListContext, spec: ListSpec, code: str) -> ActionSpec:
    """The action, only if it is declared bulk and the context holds BOTH the
    list's read permission and the action's own."""
    try:
        action = spec.action(code)
    except KeyError:
        raise BulkForbidden(code) from None
    if not (action.bulk and ctx.can(spec.read) and ctx.can(action.permission)):
        raise BulkForbidden(code)
    return action


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _mac(key: bytes, body: str) -> str:
    return hmac.new(key, body.encode(), hashlib.sha256).hexdigest()


def _clean_values(
    ctx: ListContext,
    action: ActionSpec,
    values: Mapping[str, str],
    records: RecordLookup | None,
) -> dict[str, str]:
    """The one set of field checks, shared with the single run
    (``clean_action_values``): kinds, length, range, choice, required, record."""
    try:
        return clean_action_values(
            ctx,
            action,
            values,
            records=installed_record_register() if records is None else records,
        )
    except FieldErrors as exc:
        raise BulkFieldsInvalid(exc) from exc
    except ActionRefused as exc:  # a field the action does not declare
        raise BulkError(exc.reason) from exc


def select_ids(
    ctx: ListContext,
    spec: ListSpec,
    *,
    query: Any = None,
    ids: Sequence[str] | None = None,
) -> tuple[str, ...]:
    """The selection: the explicit ids, or every row matching ``query`` through
    the list's own reader. Above the cap it is refused, never trimmed."""
    cap = bulk_cap(ctx.db, ctx.tenant_id)
    if ids is not None:
        chosen = sorted({str(i) for i in ids})
    else:
        chosen = sorted(str(i) for i in spec.reader.ids(ctx, query, limit=cap + 1))
    if len(chosen) > cap:
        raise BulkTooLarge(len(chosen), cap)
    return tuple(chosen)


def _classify(
    ctx: ListContext,
    spec: ListSpec,
    action: ActionSpec,
    ids: Sequence[str],
    own_ids: Collection[str],
) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    """``({eligible id: version}, [(skipped id, reason code)])``. The person's
    own record is always skipped, whoever else the caller names."""
    records = spec.reader.records(ctx, ids)
    eligible: dict[str, Any] = {}
    skipped: list[tuple[str, str]] = []
    for record_id in ids:
        record = records.get(record_id)
        if record is None:
            skipped.append((record_id, SKIP_NOT_FOUND))
        elif record_id == ctx.actor_id or record_id in own_ids:
            skipped.append((record_id, SKIP_OWN_ACCOUNT))
        elif not action.applies(record):
            skipped.append((record_id, SKIP_NOT_APPLICABLE))
        elif record.get("version") is None:
            skipped.append((record_id, SKIP_NO_VERSION))
        else:
            eligible[record_id] = record["version"]
    return eligible, skipped


def preview_bulk(
    ctx: ListContext,
    spec: ListSpec,
    action_code: str,
    selection: Sequence[str],
    *,
    key: bytes,
    values: Mapping[str, str] | None = None,
    own_ids: Collection[str] = (),
    now: datetime | None = None,
    records: RecordLookup | None = None,
) -> BulkPreview:
    """Step 2. Changes nothing. ``selection`` comes from ``select_ids``."""
    action = _bulk_action(ctx, spec, action_code)
    cap = _cap(ctx, action)
    ids = tuple(sorted({str(i) for i in selection}))
    if len(ids) > cap:
        raise BulkTooLarge(len(ids), cap)
    clean = _clean_values(ctx, action, values or {}, records)
    eligible, skipped = _classify(ctx, spec, action, ids, own_ids)
    ttl = int(resolve(ctx.db, BULK_TOKEN_TTL_SECONDS, tenant_id=ctx.tenant_id))
    issued = now or ctx.now
    seals: dict[str, str] = {}
    totals: dict[str, int] = {}
    if action.how is ActionKind.HARD and action.counts is not None:
        rows = spec.reader.records(ctx, tuple(eligible))
        for record_id in eligible:
            counts = action.counts(ctx, rows[record_id])
            seals[record_id] = counted_seal(ctx, action.code, record_id, counts)
            for name, number in counts.items():
                totals[name] = totals.get(name, 0) + number
    refused: list[tuple[str, str]] = []
    lines: list[BookedLine] = []
    summed: dict[str, Decimal] = {}
    shown: list[tuple[str, tuple[str, ...]]] = []
    each = action.bulk == "each"
    if action.works_out is not None:  # each worked out: the sums, or why not
        for record_id in sorted(eligible):
            try:
                with many_rows() if each else nullcontext():
                    found = work_out(ctx, action.works_out, record_id, clean)
            except ActionRefused as exc:
                refused.append(
                    (record_id, exc.word.default if exc.word else exc.reason)
                )
                del eligible[record_id]
                continue
            seals[record_id] = worked_seal(ctx, action.code, record_id, clean, found)
            if each:
                said = tuple(
                    " ".join(cell for cell in row if cell) for row in found.rows
                )
                shown.append((record_id, said))
            for label, amount in found.totals:
                summed[label] = summed.get(label, Decimal(0)) + amount
    if eligible and (why_none := _not_now(ctx, action)):
        refused += [(record_id, why_none) for record_id in sorted(eligible)]
        eligible = {}
    if action.books:  # each done and undone: its own booking, or why not
        nonce = secrets.token_hex(16)
        _lock(ctx, action, sorted(eligible))
        for record_id in sorted(eligible):
            with _rows_named(action):
                found, seal, why = show_one(
                    replace(ctx, key=f"preview:{nonce}:{record_id}"),
                    spec,
                    action,
                    record_id,
                    clean,
                    eligible[record_id],
                )
            if why:
                refused.append((record_id, why))
                del eligible[record_id]
            else:
                seals[record_id] = f"{seal}|{booked_seal(found)}"
                lines += found
    claims = {
        "a": ctx.actor_id,
        "t": str(ctx.tenant_id),
        "l": spec.code,
        "c": action.code,
        "i": [[record_id, eligible[record_id]] for record_id in sorted(eligible)],
        "s": seals,
        "v": clean,
        "e": int(issued.timestamp()) + ttl,
        "n": secrets.token_hex(16),
    }
    body = _b64(json.dumps(claims, sort_keys=True, separators=(",", ":")).encode())
    return BulkPreview(
        action=action.code,
        ids=tuple(sorted(eligible)),
        skipped=tuple(skipped),
        token=f"{body}.{_mac(key, body)}",
        counts=totals,
        refused=tuple(refused),
        totals=_totals(lines) if action.works_out is None else tuple(summed.items()),
        accounts=_accounts(lines),
        lines=tuple(shown),
    )


BANK_NOT_CASH: Final = LocalizedText(
    "lists.action.bank_not_cash",
    "A bank account's ledger account doesn't count as cash, so nothing is booked "
    "for many records at once.",
)


def _not_now(ctx: ListContext, action: ActionSpec) -> str:
    """Why nothing is booked for many records at once just now."""
    if not (action.books or action.bulk == "each"):
        return ""
    right, names = banks_not_cash(ctx.db, ctx.tenant_id)
    if not names:
        return ""
    said = ", ".join(names) if ctx.can(right) else str(len(names))
    return f"{BANK_NOT_CASH.default} ({said})"


def _rows_named(action: ActionSpec) -> AbstractContextManager[None]:
    """Booking rows were locked together: one that then wants another row is
    refused by itself and doesn't end the run."""
    return _all_named() if action.books else nullcontext()


def _lock(ctx: ListContext, action: ActionSpec, ids: Sequence[str]) -> None:
    if action.lock is not None and ids:
        action.lock(ctx, ids)


def _cap(ctx: ListContext, action: ActionSpec) -> int:
    cap = bulk_cap(ctx.db, ctx.tenant_id)
    if action.bulk == "each":
        cap = min(cap, int(resolve(ctx.db, BULK_EACH_CAP, tenant_id=ctx.tenant_id)))
    if action.books:
        most = resolve(ctx.db, BULK_BOOKING_CAP, tenant_id=ctx.tenant_id)
        cap = min(cap, int(most))
    return cap


def _totals(lines: Sequence[BookedLine]) -> tuple[tuple[str, Decimal], ...]:
    found: dict[str, Decimal] = {}
    for line in lines:
        found[line.currency] = found.get(line.currency, Decimal(0)) + line.debit
    return tuple(sorted(found.items()))


def _accounts(
    lines: Sequence[BookedLine],
) -> tuple[tuple[str, str, str, Decimal, Decimal], ...]:
    found: dict[tuple[str, str, str], tuple[Decimal, Decimal]] = {}
    for line in lines:
        key = (line.account, line.right, line.currency)
        debit, credit = found.get(key, (Decimal(0), Decimal(0)))
        found[key] = (debit + line.debit, credit + line.credit)
    return tuple((*key, *sums) for key, sums in sorted(found.items()))


def _open_token(token: str, key: bytes) -> dict[str, Any]:
    try:
        body, mac = token.split(".")
        if not hmac.compare_digest(mac, _mac(key, body)):
            raise BulkTokenInvalid("signature")
        claims = json.loads(_unb64(body))
    except BulkTokenInvalid:
        raise
    except (ValueError, TypeError):
        raise BulkTokenInvalid("malformed") from None
    if not isinstance(claims, dict):
        raise BulkTokenInvalid("malformed")
    return claims


def _read_claims(
    ctx: ListContext, spec: ListSpec, token: str, key: bytes, now: datetime | None
) -> tuple[ActionSpec, dict[str, Any], dict[str, str], str, dict[str, str], int]:
    """``(action, versions, answers, nonce, seals, ends)`` of a token this person
    was given for this list, still alive, whose rights they still hold."""
    claims = _open_token(token, key)
    try:
        if (
            claims["a"] != ctx.actor_id
            or claims["t"] != str(ctx.tenant_id)
            or claims["l"] != spec.code
        ):
            raise BulkTokenInvalid("not issued to this person for this list")
        ends = int(claims["e"])
        if int((now or ctx.now).timestamp()) > ends:
            raise BulkTokenInvalid("expired")
        action = spec.action(str(claims["c"]))
        versions = {str(i): v for i, v in claims["i"]}
        values = {str(k): str(v) for k, v in dict(claims["v"]).items()}
        nonce = str(claims["n"])
        seals = {str(k): str(v) for k, v in dict(claims["s"]).items()}
    except (KeyError, TypeError, ValueError):
        raise BulkTokenInvalid("malformed") from None
    if not (action.bulk and ctx.can(spec.read) and ctx.can(action.permission)):
        raise BulkForbidden(action.code)
    return action, versions, values, nonce, seals, ends


def _expires(ctx: ListContext, ends: int) -> datetime:
    """Never before the token itself ends: a purged row must not run again."""
    hours = int(resolve(ctx.db, REQUEST_KEY_HOURS, tenant_id=ctx.tenant_id))
    return max(ctx.now + timedelta(hours=hours), datetime.fromtimestamp(ends, UTC))


class _NotDone(Exception):
    """A row that was not done: nothing of it is kept, the key included."""

    def __init__(self, outcome: str, reason: str | None = None) -> None:
        super().__init__(outcome)
        self.outcome, self.reason = outcome, reason


def run_each(
    ctx: ListContext,
    spec: ListSpec,
    token: str,
    *,
    key: bytes,
    own_ids: Collection[str] = (),
    now: datetime | None = None,
    records: RecordLookup | None = None,
    session: Callable[[], AbstractContextManager[Session]] | None = None,
    context: Callable[[Session], ListContext] | None = None,
) -> BulkResult:
    """``bulk="each"``: each ticked row in a session and transaction of its own,
    so no row holds another's locks. The caller's session is committed first, or
    it could be waited on. ``context(db)`` is the person asked again for a row
    (their rights as they are then). A refused or changed row is left and the
    next one runs; a fault stops the rest. A row done stays done, and the same
    token sent again only does the rows still not done."""
    action, versions, values, nonce, seals, ends = _read_claims(
        ctx, spec, token, key, now
    )
    if action.bulk != "each":
        raise BulkForbidden(action.code)
    values = _clean_values(ctx, action, values, records)
    ids = sorted(versions)
    cap = _cap(ctx, action)
    if len(ids) > cap:
        raise BulkTooLarge(len(ids), cap)
    why_none = _not_now(ctx, action)
    expires = _expires(ctx, ends)
    fingerprint = hashlib.sha256(token.encode()).hexdigest()
    ctx.db.commit()  # nothing of this press may hold a lock while the rows run
    if session is None:
        runtime = resolve_database_runtime()

        def session() -> AbstractContextManager[Session]:
            return runtime.tenant_session(ctx.tenant_id)

    booked: list[BookedLine] = []

    def row(db: Session, record_id: str) -> Mapping[str, object]:
        asked = context(db) if context is not None else replace(ctx, db=db)
        asked = replace(asked, db=db, key=f"{nonce}:{record_id}")
        if not (asked.can(spec.read) and asked.can(action.permission)):
            raise _NotDone(REFUSED, "permission")
        current, _ = _classify(asked, spec, action, [record_id], own_ids)
        if current.get(record_id) != versions[record_id]:
            raise _NotDone(CHANGED)
        if why_none:
            raise _NotDone(REFUSED, why_none)
        lines: list[BookedLine] = []
        with same_asker(ctx.db, db, tenant_id=ctx.tenant_id), many_rows():
            outcome, reason = run_one(
                asked,
                spec,
                action,
                record_id,
                values,
                versions[record_id],
                booked=seals.get(record_id),
                kept=lines,
            )
        if outcome != DONE:
            raise _NotDone(outcome, reason)
        booked.extend(lines)
        return {}

    outcomes: list[BulkOutcome] = []
    stopped = False
    for record_id in ids:
        if stopped:
            outcomes.append(BulkOutcome(record_id, NOT_TRIED))
            continue
        kept = len(booked)
        try:
            with session() as db:
                execute_once(
                    db,
                    tenant_id=ctx.tenant_id,
                    scope=EACH_SCOPE,
                    key=f"{nonce}:{record_id}",
                    operation=partial(row, record_id=record_id),
                    operation_name=f"{spec.code}:{action.code}",
                    fingerprint=fingerprint,
                    expires_at=expires,
                )
        except _NotDone as left:
            outcomes.append(BulkOutcome(record_id, left.outcome, left.reason))
        except Exception:
            del booked[kept:]  # not saved
            log.exception("%s: %s stopped on a fault", spec.code, action.code)
            outcomes.append(BulkOutcome(record_id, FAULT))
            stopped = True
        else:
            outcomes.append(BulkOutcome(record_id, DONE))
    return BulkResult(
        tuple(outcomes), totals=_totals(booked), accounts=_accounts(booked)
    )


def run_bulk(
    ctx: ListContext,
    spec: ListSpec,
    token: str,
    *,
    key: bytes,
    own_ids: Collection[str] = (),
    now: datetime | None = None,
    records: RecordLookup | None = None,
) -> BulkResult:
    """Steps 3 and 4. Verifies the token, re-checks the set, runs each record."""
    action, versions, values, nonce, seals, ends = _read_claims(
        ctx, spec, token, key, now
    )
    if action.bulk == "each":  # never many of them in one transaction
        raise BulkForbidden(action.code)
    ids = sorted(versions)
    # The token is signed, but what a field may hold can change after the
    # preview (a select's options): check again, the same way a single run does.
    values = _clean_values(ctx, action, values, records)
    cap = _cap(ctx, action)
    if len(ids) > cap:
        raise BulkTooLarge(len(ids), cap)
    # What each record is NOW. One changed since the preview is refused (shown as
    # changed by someone else) and the others still run.
    current, _ = _classify(ctx, spec, action, ids, own_ids)

    booked: list[BookedLine] = []

    def operation(session: Session) -> Mapping[str, object]:
        if action.books:  # all of them first, in one order
            _lock(replace(ctx, db=session), action, [i for i in ids if i in current])
        outcomes: list[dict[str, str | None]] = []
        why_none = _not_now(replace(ctx, db=session), action)
        with _rows_named(action):
            for record_id in ids:
                seen = versions[record_id]
                if record_id not in current or current[record_id] != seen:
                    outcomes.append(
                        {"id": record_id, "outcome": CHANGED, "reason": None}
                    )
                    continue
                if why_none:
                    outcomes.append(
                        {"id": record_id, "outcome": REFUSED, "reason": why_none}
                    )
                    continue
                outcome, reason = run_one(
                    replace(ctx, db=session, key=f"{nonce}:{record_id}"),
                    spec,
                    action,
                    record_id,
                    values,
                    versions[record_id],
                    None if action.books or action.works_out else seals.get(record_id),
                    booked=seals.get(record_id)
                    if action.books or action.works_out
                    else None,
                    kept=booked if action.books else None,
                )
                outcomes.append({"id": record_id, "outcome": outcome, "reason": reason})
        return {"outcomes": outcomes}

    done = execute_once(
        ctx.db,
        tenant_id=ctx.tenant_id,
        scope=SCOPE,
        key=nonce,
        operation=operation,
        operation_name=f"{spec.code}:{action.code}",
        fingerprint=hashlib.sha256(token.encode()).hexdigest(),
        expires_at=_expires(ctx, ends),
    )
    if done.replayed:
        raise BulkTokenUsed(action.code)
    return BulkResult(
        tuple(
            BulkOutcome(o["id"], o["outcome"], o["reason"])
            for o in done.result["outcomes"]  # type: ignore[attr-defined]
        ),
        totals=_totals(booked),
        accounts=_accounts(booked),
    )


__all__ = [
    "CHANGED",
    "DONE",
    "FAULT",
    "NOT_TRIED",
    "REFUSED",
    "SKIP_NO_VERSION",
    "SKIP_NOT_APPLICABLE",
    "SKIP_NOT_FOUND",
    "SKIP_OWN_ACCOUNT",
    "BulkError",
    "BulkFieldsInvalid",
    "BulkForbidden",
    "BulkOutcome",
    "BulkPreview",
    "BulkResult",
    "BulkSetChanged",
    "BulkTokenInvalid",
    "BulkTokenUsed",
    "BulkTooLarge",
    "bulk_cap",
    "over_many",
    "preview_bulk",
    "run_bulk",
    "run_each",
    "select_ids",
]
