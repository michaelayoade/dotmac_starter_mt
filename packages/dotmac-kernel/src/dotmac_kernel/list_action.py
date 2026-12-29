"""Run ONE declared action once: the single-record and list-level counterpart of
``list_bulk``.

``run_action`` is what a shared action route calls for a button, a form post or a
"New ..." page. It owns the checks every module used to repeat:

1. the action exists on the list, and the context holds the list's read
   permission AND the action's own (``ActionForbidden``, answered 403);
2. a record action's record exists for this tenant and viewer
   (``ActionNotFound``, answered 404: missing, another tenant's and not allowed
   all look the same) and the action applies to its state (``ActionRefused``);
3. the values are checked field by field (``FieldErrors`` carrying what was typed,
   so the form is drawn again with every value and the error beside its field);
4. one submission per ``key``: the same key is run at most once and a second
   send returns the first result (``replayed``), whatever state the record is in
   now; the same key with other values is a conflict;
5. the command runs inside its own savepoint, given the context, so it checks
   its own permission again.

An ``on="list"`` action returns the new record's id; the framework opens it
(``None`` from one declared ``opens=False``: the person stays on the list).
Pure functions over a context: no response object, no template.

The runner saves, once, with the request; a command that commits or rolls back is
refused. An action with a kind (``lists.ActionKind``) also gets, here: its reason,
one ``list.action`` audit line per record, a limit per person, a reading that
writes nothing, and errors that reach a person only as declared words or as a
reference number.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, Final
from uuid import UUID, uuid4

from sqlalchemy import event, select, text

from dotmac_kernel.audit import AuditEvent, audit_audience, write_audit_event
from dotmac_kernel.booking import BookedLine, LedgerRefusal, observed
from dotmac_kernel.confirm_self import Confirmed, confirm_self
from dotmac_kernel.exceptions import (
    SAID_TO_PEOPLE,
    BadRequestError,
    ConflictError,
    ReferencedError,
)
from dotmac_kernel.idempotency import IdempotencyConflict, execute_once
from dotmac_kernel.lists import (
    ACTION_WORDS,
    FIELD_ERROR_WORDS,
    HELP_ACTION_LIMIT,
    KIND_RULES,
    MAY_SHOW_ONCE,
    REASON_FIELD_NAME,
    REQUEST_KEY_HOURS,
    REQUEST_MEMO,
    STAFF,
    ActionKind,
    ActionRefused,
    ActionSpec,
    FieldError,
    FieldErrors,
    ListContext,
    ListSpec,
    RecordChanged,
    RecordLookup,
    Rights,
    SaidRefusal,
    VersionSpec,
    asked_fields,
    clean_action_values,
    counted_seal,
    purpose_key,
)
from dotmac_kernel.logging import request_id_var
from dotmac_kernel.records import installed_record_register
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_kernel.web_surfaces import LocalizedText

_log = logging.getLogger(__name__)

SCOPE: Final[str] = "list.action"
#: The audit action of the one line the runner writes for an action with a kind.
ACTION_EVENT: Final[str] = "list.action"
#: The refusals the runner itself gives; the screen words them.
_RUNNER_REASONS: Final = frozenset(
    {
        "not_applicable",
        "missing_version",
        "missing_key",
        "undeclared_field",
        "no_version_declared",
    }
)


class ActionError(Exception):
    """Base for a refused action; nothing was changed."""


class ActionForbidden(ActionError):
    """No permission for the list or the action (403)."""


class ActionNotFound(ActionError):
    """No such action, or no such record for this tenant and viewer (404)."""


class ActionFailed(ActionError, ReferencedError):
    """An unexpected error in an action with a kind (500). It carries the
    reference number under which the log holds it, and nothing else."""


class AlreadySent(ActionRefused):
    """This form's one-time key was used for other values."""


class NothingChanged(ActionError):
    """The person changed nothing: nothing ran and no line was written."""


class CommandSaved(RuntimeError):
    """A command committed or rolled back the runner's session."""


class CommandWrote(RuntimeError):
    """A command of a ``look`` action changed something."""


@dataclass(frozen=True, slots=True)
class ActionTarget:
    """What an action runs on. A row of a list is one way to make one
    (``list_target``); a settings page or the last step of a wizard is another."""

    #: What the audit line, the run-once key and the limit are filed under.
    kind: str
    #: The record, or ``None`` when there is none.
    record_id: str | None
    #: The version the person saw.
    version: Any
    #: The right to see the target, needed besides the action's own.
    right: Rights
    action: ActionSpec
    #: How the stored version is read. Said by every caller: ``None`` means
    #: nothing to compare, which a record action is refused for.
    current: VersionSpec | None
    #: Reads the record, for "is this action allowed on it now".
    record: Callable[[ListContext, str], Any] | None = None
    #: For a ``hard`` action: the ``counted_seal`` of the numbers the person saw.
    counted: str | None = None


class CountsChanged(RecordChanged):
    """What a ``hard`` action would change is no longer what was previewed."""


def list_target(
    spec: ListSpec,
    action_code: str,
    record_id: str,
    expected_version: Any,
    counted: str | None = None,
) -> ActionTarget:
    """The target of a list's action; ``record_id`` and the version are dropped
    for an ``on="list"`` action."""
    try:
        action: ActionSpec = spec.action(action_code)
    except KeyError:
        raise ActionNotFound(action_code) from None
    on_record = action.on == "record"

    def record(ctx: ListContext, wanted: str) -> Any:
        return spec.reader.records(ctx, [wanted]).get(wanted)

    return ActionTarget(
        kind=spec.code,
        record_id=str(record_id) if on_record else None,
        version=expected_version,
        right=spec.read,
        action=action,
        current=spec.version if on_record else None,
        record=record if on_record else None,
        counted=counted,
    )


def _versioned(target: ActionTarget) -> bool:
    """Whether the version the person saw is compared before the command."""
    how = target.action.how
    return (how is None or KIND_RULES[how].versioned) and (
        target.action.on == "record" or target.current is not None
    )


DONE: Final[str] = "done"
REFUSED: Final[str] = "refused"
CHANGED: Final[str] = "changed"


_MANY: ContextVar[bool] = ContextVar("dotmac_over_many", default=False)


def over_many() -> bool:
    """Whether this preview or command is one row of a ``bulk="each"`` press, for
    an owner's rule that holds only over many (no void in a closed month)."""
    return _MANY.get()


@contextmanager
def many_rows() -> Iterator[None]:
    token = _MANY.set(True)
    try:
        yield
    finally:
        _MANY.reset(token)


def run_one(
    ctx: ListContext,
    spec: ListSpec,
    action: ActionSpec,
    record_id: str,
    values: Mapping[str, str],
    expected_version: Any,
    counted: str | None = None,
    booked: str | None = None,
    kept: list[BookedLine] | None = None,
) -> tuple[str, str | None]:
    """One record of a bulk run, in its own savepoint: ``(outcome, reason)``. The
    command gets the context (the operation's session, the person, THEIR
    permissions): its own permission check is a real one. The only other way into
    a command than ``run_action``, and it lives here so that this module is the
    one place that touches ``ActionSpec.command``."""
    if ctx.audience != STAFF:
        raise ActionForbidden(action.code)
    from dotmac_kernel.action_preview import asking

    # a booking row: "<seal of the whole preview>|<seal of its lines>"
    shown, _, sealed = (booked or "").partition("|")
    try:
        with _as_audience(ctx), conflict_savepoint(ctx.db), observed() as lines:
            target = list_target(
                spec, action.code, record_id, expected_version, counted
            )
            if action.works_out is not None:  # one seal: of the answer
                shown = booked or ""
            with asking(shown if action.books or action.works_out else None):
                _call_command(ctx, target, values, expected_version)
            if action.books:
                if why := not_in_bulk(lines):
                    raise ActionRefused(why)
                if booked_seal(lines) != sealed:  # not what was shown: undone
                    raise RecordChanged("it would book something else by now")
            elif action.bulk == "each" and lines:  # what pays out: not over many
                if why := not_in_bulk(lines):
                    raise ActionRefused(why)
    except ActionRefused as exc:
        if action.how is not None:
            exc = _declared(exc)
        return REFUSED, DeclaredReason(exc.word.default) if exc.word else exc.reason
    except FieldErrors:
        return REFUSED, "invalid"
    except (RecordChanged, ActionNotFound):
        return CHANGED, None
    except Exception as exc:
        if action.how is None:
            raise
        raise _failed(exc) from None
    if kept is not None:
        kept += lines
    return DONE, None


#: What credits cash or a bank is a payment: done on the record, one at a time.
PAYS_OUT: Final = LocalizedText(
    "lists.action.pays_out", "This pays money out; do it on the record."
)


BOOKS_NOTHING: Final = LocalizedText(
    "lists.action.books_nothing", "This books nothing; do it on the record."
)
CASH_UNKNOWN: Final = LocalizedText(
    "lists.action.cash_unknown",
    "Whether this pays money out can't be told; do it on the record.",
)


def pays_out(lines: Sequence[BookedLine]) -> bool:
    return any(line.cash and line.credit > 0 for line in lines)


def not_in_bulk(lines: Sequence[BookedLine]) -> LocalizedText | None:
    """Why what these lines book is not done for many records at once."""
    if not lines:
        return BOOKS_NOTHING
    if any(line.cash is None for line in lines):
        return CASH_UNKNOWN
    return PAYS_OUT if pays_out(lines) else None


def booked_seal(lines: Sequence[BookedLine]) -> str:
    """One record's booking as shown: accounts, currencies, amounts."""
    said = sorted(
        (
            str(line.account_id or line.account),
            str(line.day),
            line.currency,
            f"{line.debit.normalize():f}",
            f"{line.credit.normalize():f}",
        )
        for line in lines
    )
    return hashlib.sha256(json.dumps(said).encode()).hexdigest()


def show_one(
    ctx: ListContext,
    spec: ListSpec,
    action: ActionSpec,
    record_id: str,
    values: Mapping[str, str],
    expected_version: Any,
) -> tuple[list[BookedLine], str, str]:
    """What one record of a booking run would do, done and undone: its lines
    and the seal of the whole preview, or why it would be refused."""
    from dotmac_kernel.action_preview import PreviewAsked, asking

    if ctx.audience != STAFF:
        raise ActionForbidden(action.code)
    seal = ""
    with observed() as lines:
        try:
            with _as_audience(ctx), conflict_savepoint(ctx.db), asking(""):
                target = list_target(spec, action.code, record_id, expected_version)
                _call_command(ctx, target, values, expected_version)
        except PreviewAsked as asked:
            seal = asked.preview.seal
        except ActionRefused as exc:
            # the ledger's reason is for the person; else what one run shows
            why = exc.__context__
            if isinstance(why, LedgerRefusal):
                return [], "", str(why)
            word = _declared(exc).word
            return [], "", word.default if word else exc.reason
        except FieldErrors:
            return [], "", "invalid"
        except (ActionNotFound, RecordChanged):
            return [], "", "Changed since the list was shown."
    if not seal:
        return [], "", "Nothing would be done."
    if refusal := not_in_bulk(lines):
        return [], "", refusal.default
    return lines, seal, ""


@contextmanager
def _as_audience(ctx: ListContext) -> Iterator[None]:
    """Audit lines written while this runs carry the context's audience."""
    token = audit_audience.set(ctx.audience)
    try:
        yield
    finally:
        audit_audience.reset(token)


class DeclaredReason(str):
    """A bulk outcome's reason that is a declared word, so a screen may draw it."""


@contextmanager
def referenced_errors(passing: tuple[type[BaseException], ...] = ()) -> Iterator[None]:
    """For a screen: of an error that is not a refusal, a person sees only the
    reference number under which the log holds it."""
    try:
        yield
    except (
        ActionError,
        ActionRefused,
        FieldErrors,
        RecordChanged,
        IdempotencyConflict,
    ):
        raise
    except Exception as exc:
        if isinstance(exc, passing):
            raise
        raise _failed(exc) from None


def _declared(refusal: ActionRefused) -> ActionRefused:
    """The refusal a person may be shown: a declared word or one of the runner's
    own codes; anything else becomes the plain "not allowed"."""
    if refusal.word is not None or refusal.reason in _RUNNER_REASONS:
        return refusal
    return ActionRefused(ACTION_WORDS["refused"])


def _forget(ctx: ListContext) -> None:
    getattr(ctx.db, "info", {}).pop(REQUEST_MEMO, None)


def _said(error: FieldError, declared: Sequence[LocalizedText]) -> bool:
    """A declared word, with values only for the places it has for them."""
    return error.word in (*declared, *FIELD_ERROR_WORDS.values()) and set(
        error.params
    ) <= set(re.findall(r"\{(\w+)\}", error.word.default))


def _failed(error: Exception) -> ActionFailed:
    """Log the error under a reference number. The log set-up writes its type and
    places, never its text."""
    reference = request_id_var.get() or str(uuid4())
    _log.error("list action failed", exc_info=error, extra={"request_id": reference})
    return ActionFailed(reference)


#: A statement that ends a transaction. ``ROLLBACK TO`` a savepoint does not.
_ENDS: Final = re.compile(
    r"\s*(?:commit|end|abort|rollback(?!\s+to\b))\b", re.IGNORECASE
)


@contextmanager
def _runner_saves(db: Any) -> Iterator[None]:
    """The command runs inside the runner's transaction and may not end it."""
    root = db.get_transaction()
    tried: list[bool] = []

    def refuse(session: Any) -> None:
        # a savepoint the command releases is its own; the outermost one is not
        if session.get_nested_transaction() is None:
            tried.append(True)
            raise CommandSaved("a command never commits: the runner saves")

    def refuse_connection(connection: Any) -> None:
        tried.append(True)
        raise CommandSaved("a command never commits: the runner saves")

    def refuse_statement(
        connection: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        if _ENDS.match(statement):
            refuse_connection(connection)

    connection = db.connection()
    listeners = (
        (db, "before_commit", refuse),
        (connection, "commit", refuse_connection),
        (connection, "rollback", refuse_connection),
        (connection, "before_cursor_execute", refuse_statement),
    )
    for target, name, listener in listeners:
        event.listen(target, name, listener)
    try:
        yield
    finally:
        for target, name, listener in listeners:
            event.remove(target, name, listener)
    if tried or db.get_transaction() is not root:
        raise CommandSaved("a command never commits or rolls back")


class _Undo(Exception):
    """Internal: undo the savepoint of a command that only reads."""


def _read_only(ctx: ListContext, run: Any) -> str | None:
    """Run a command that only reads: what it flushes is refused, and its
    savepoint is undone whatever it did."""
    wrote: list[bool] = []

    def flushed(session: Any, context: Any) -> None:
        wrote.append(True)

    made: list[str | None] = []
    try:
        with conflict_savepoint(ctx.db):
            event.listen(ctx.db, "after_flush", flushed)
            try:
                made.append(run())
                if wrote or ctx.db.new or ctx.db.dirty or ctx.db.deleted:
                    raise CommandWrote("a look action reads only")
            finally:
                event.remove(ctx.db, "after_flush", flushed)
            raise _Undo
    except _Undo:
        pass
    return made[0]


def take_turn(ctx: ListContext, kind: str, code: str) -> None:
    """On PostgreSQL one person's runs of one action queue on a lock held until
    they are saved."""
    if ctx.db.get_bind().dialect.name == "postgresql":
        name = f"{ctx.tenant_id}:{ctx.actor_id}:{kind}:{code}"
        ctx.db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": name}
        )


def refuse_over_limit(
    ctx: ListContext, kind: str, code: str, limit: int, within: timedelta
) -> None:
    """Counted from the audit lines; call ``take_turn`` first."""
    lines = ctx.db.scalars(
        select(AuditEvent.details).where(
            AuditEvent.tenant_id == ctx.tenant_id,
            AuditEvent.action == ACTION_EVENT,
            AuditEvent.actor_id == ctx.actor_id,
            AuditEvent.entity_type == kind,
            AuditEvent.occurred_at > ctx.now - within,
        )
    )
    if sum((line or {}).get("action") == code for line in lines) >= limit:
        raise ActionRefused(ACTION_WORDS["too_often"])


def _check_limit(ctx: ListContext, kind: str, action: ActionSpec) -> None:
    """At most so many runs of one action by one person in a minute. Two at once
    cannot both be the last one allowed."""
    take_turn(ctx, kind, action.code)
    limit = int(resolve(ctx.db, HELP_ACTION_LIMIT, tenant_id=ctx.tenant_id))
    refuse_over_limit(ctx, kind, action.code, limit, timedelta(minutes=1))


def _record_line(
    ctx: ListContext,
    kind: str,
    action: ActionSpec,
    record_id: str | None,
    reason: str | None,
    *,
    own_code: bool = False,
) -> None:
    assert action.how is not None
    details: dict[str, object] = {
        "action": action.code,
        "kind": action.how.value,
        "audience": ctx.audience,
    }
    if reason:
        details["reason"] = reason
    if own_code:
        details["confirmed"] = "with own code"
    person = getattr(ctx.actor, "id", None)
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_party_id=person if isinstance(person, UUID) else None,
        actor_type="user",
        actor_id=ctx.actor_id,
        action=ACTION_EVENT,
        entity_type=kind,
        entity_id=record_id,
        occurred_at=ctx.now,
        details=details,
    )


def _require_current(ctx: ListContext, target: ActionTarget, seen: Any) -> str:
    """Read the version fresh, with the row locked, and refuse the one the person
    saw when it is not the stored one. Returns the stored version."""
    read = None if target.current is None else target.current.read
    if read is None:
        raise ActionRefused("no_version_declared")
    current = read(ctx, target.record_id or "")
    _forget(ctx)  # from here on the record is read as it stands under the lock
    if current is None:
        raise ActionNotFound(target.action.code)
    if str(seen) != current:
        raise RecordChanged("the record changed since it was shown")
    return current


def _require_counts(ctx: ListContext, target: ActionTarget) -> None:
    """Count again, under the version's lock: other numbers, preview again."""
    action = target.action
    record = None
    if target.record is not None and target.record_id is not None:
        record = target.record(ctx, target.record_id)
    if record is None or action.counts is None:
        raise ActionNotFound(action.code)
    now = counted_seal(
        ctx, action.code, target.record_id or "", action.counts(ctx, record)
    )
    if not hmac.compare_digest(str(target.counted or ""), now):
        raise CountsChanged("what would change is not what was shown")


@contextmanager
def _declared_once(may: bool) -> Iterator[None]:
    token = MAY_SHOW_ONCE.set(may)
    try:
        yield
    finally:
        MAY_SHOW_ONCE.reset(token)


def _owner_sentence(why: ConflictError | BadRequestError) -> str:
    """The sentence of an owner's own refusal that a person may read; "" where
    it is none."""
    from dotmac_kernel.audit_record import StatusByAction

    # a second send of a form is answered as such, and a status written beside
    # its action is a fault in the code
    if isinstance(why, IdempotencyConflict | StatusByAction):
        return ""
    if getattr(why, "code", "") == "switched_off":
        return str(why.refusal)  # type: ignore[union-attr]  # not the table
    return str(why).strip()


def _call_command(
    ctx: ListContext,
    target: ActionTarget,
    values: Mapping[str, str],
    expected_version: Any,
    confirmed: Confirmed | None = None,
) -> str | None:
    """THE one place an action's command is called (single run and bulk both come
    here; a structural test fails on any other touch of ``ActionSpec.command``).

    It first reads the version fresh, with the row locked, and refuses a stale
    one itself: a command that ignores versions can never accept stale data. The
    command then gets the version as text. A ``look`` or ``help`` action
    compares no version.

    The reason of an action with a kind is the runner's: it goes to the audit
    line, never to the command."""
    action = target.action
    record_id = target.record_id or ""
    if action.confirm_self and (
        confirmed is None or confirmed.actor_id != ctx.actor_id
    ):
        raise ActionRefused(ACTION_WORDS["own_code_needed"])
    if action.how is ActionKind.SHOW_SECRET:
        raise ActionRefused(ACTION_WORDS["unavailable"])
    rules = KIND_RULES[action.how] if action.how is not None else None
    if _versioned(target):
        expected_version = _require_current(ctx, target, expected_version)
    if action.how is ActionKind.HARD:
        _require_counts(ctx, target)
    given = dict(values)
    reason = None
    if rules is not None and rules.reason:
        reason = given.pop(REASON_FIELD_NAME, None)
    if rules is not None and rules.limited:
        _check_limit(ctx, target.kind, action)

    def run() -> str | None:
        with _runner_saves(ctx.db), _declared_once(action.shows_once):
            if action.works_out is None:
                return action.command(ctx, record_id, given, expected_version)
            from dotmac_kernel.action_preview import calculated

            with calculated(ctx, action.code, record_id, given, action.works_out):
                return action.command(ctx, record_id, given, expected_version)

    try:
        if rules is not None and not rules.writes:
            return _read_only(ctx, run)
        made = run()
        _forget(ctx)
    except SAID_TO_PEOPLE as why:
        # The owner's refusal of an action with a kind is written for the person
        # (the steps of a record say theirs the same way). Without a kind nothing
        # that was not declared is drawn.
        said = _owner_sentence(why) if rules is not None else ""
        if not said:
            raise
        raise SaidRefusal(said) from why
    except ActionRefused as exc:
        # a kind's command says only the words it declared
        if (
            rules is not None
            and not isinstance(exc, SaidRefusal)
            and exc.word is not None
            and exc.word not in (*action.refusals, *ACTION_WORDS.values())
        ):
            raise _failed(exc) from None
        raise
    except FieldErrors as exc:
        if rules is not None and not all(
            _said(error, action.refusals) for error in exc.errors.values()
        ):
            raise _failed(exc) from None
        raise
    if rules is not None and rules.recorded:
        _record_line(
            ctx,
            target.kind,
            action,
            record_id or made,
            reason,
            own_code=confirmed is not None,
        )
    return made


@dataclass(frozen=True, slots=True)
class ActionOutcome:
    #: The record the action created (``on="list"``); ``None`` for a record action.
    record_id: str | None
    #: True when this key had already been run: nothing ran again, and
    #: ``record_id`` is the first run's result.
    replayed: bool = False


def run_action(
    ctx: ListContext,
    spec: ListSpec,
    action_code: str,
    record_id: str,
    values: Mapping[str, str],
    expected_version: Any,
    *,
    key: str,
    records: RecordLookup | None = None,
    counted: str | None = None,
    own_code: str = "",
    kept: Mapping[str, str] | None = None,
) -> ActionOutcome:
    """Run one action of a list once: ``run_target`` on the list's row."""
    return run_target(
        ctx,
        list_target(spec, action_code, record_id, expected_version, counted),
        values,
        key=key,
        records=records,
        own_code=own_code,
        kept=kept,
    )


def run_target(
    ctx: ListContext,
    target: ActionTarget,
    values: Mapping[str, str],
    *,
    key: str,
    records: RecordLookup | None = None,
    own_code: str = "",
    kept: Mapping[str, str] | None = None,
) -> ActionOutcome:
    """Run one action once.

    An action with a kind lets only declared words out, and the sentence of its
    owner's own ``ConflictError`` or ``BadRequestError``: any other refusal is
    the plain "not allowed", and an unexpected error is ``ActionFailed``.

    A record action without the version the person saw is refused
    (``ActionRefused("missing_version")``). ``key`` is the form's one-time value
    and may not be blank. Sending the same form twice returns the first run's
    result (``replayed=True``) without looking at the record again, so a second
    send of "close" is never answered "not applicable".

    ``records`` answers a box that names a record; without one, the installed
    register does, and with neither the box is refused."""
    action = target.action
    if records is None:
        records = installed_record_register()
    # rights say what, the audience says who: no other audience has actions yet
    if ctx.audience != STAFF or not (
        ctx.can(target.right) and ctx.can(action.permission)
    ):
        raise ActionForbidden(action.code)
    if action.when is not None and not action.when(ctx):
        raise ActionForbidden(action.code)

    def run() -> ActionOutcome:
        with _as_audience(ctx):
            return _run(
                ctx,
                target,
                values,
                key=key,
                records=records,
                own_code=own_code,
                kept=kept,
            )

    if action.how is None:
        return run()
    try:
        return run()
    except ActionRefused as exc:
        raise _declared(exc) from None
    except IdempotencyConflict:
        raise AlreadySent(ACTION_WORDS["refused"]) from None
    except (ActionError, FieldErrors, RecordChanged):
        raise
    except Exception as exc:
        raise _failed(exc) from None


def _run(
    ctx: ListContext,
    target: ActionTarget,
    values: Mapping[str, str],
    *,
    key: str,
    records: RecordLookup | None,
    own_code: str,
    kept: Mapping[str, str] | None,
) -> ActionOutcome:
    """``run_target`` after the rights were checked."""
    action = target.action
    action_code = action.code
    expected_version = target.version
    if action.how is ActionKind.SHOW_SECRET:
        # no secret field exists yet, so there is nothing this could show
        raise ActionRefused(ACTION_WORDS["unavailable"])
    if not key.strip():
        raise ActionRefused("missing_key")
    wanted = target.record_id or ""
    typed = {str(k): str(v) for k, v in values.items()}
    confirmed: Confirmed | None = None

    def operation(session: Any) -> Mapping[str, object]:
        inner = replace(ctx, db=session, key=key)
        record = None
        if target.record_id is not None:
            if target.record is None:
                raise ActionNotFound(action_code)
            record = target.record(inner, wanted)
            if record is None:
                raise ActionNotFound(action_code)
        if action.first is not None and target.record_id is not None:
            action.first(inner, target.record_id)
        if target.record_id is not None or _versioned(target):
            if expected_version is None:
                raise ActionRefused("missing_version")
            # the version first: a stale form is "changed", never "not applicable"
            if _versioned(target):
                _require_current(inner, target, expected_version)
        if record is not None and not action.applies(record):
            raise ActionRefused("not_applicable")
        clean = clean_action_values(
            inner,
            action,
            values,
            records=records,
            record_id=target.record_id,
            kept=kept,
        )
        if action.untouched is not None and not set(clean) - {REASON_FIELD_NAME}:
            raise NothingChanged(action_code)
        try:
            made = _call_command(inner, target, clean, expected_version, confirmed)
        except FieldErrors as exc:
            # A rule across fields: the module names the fields, the framework
            # keeps what was typed.
            raise FieldErrors(
                exc.errors,
                {
                    f.name: str(values.get(f.name) or "")
                    for f in asked_fields(inner, action, target.record_id)
                },
            ) from exc
        return {"record_id": made or None}

    if action.how is not None and not KIND_RULES[action.how].writes:
        operation(ctx.db)  # reads only: nothing to run once or to record
        return ActionOutcome(None)

    ledger: dict[str, Any] = {
        "tenant_id": ctx.tenant_id,
        "scope": SCOPE,
        "key": f"{target.kind}:{action.code}:{key}",
        "operation_name": f"{target.kind}:{action.code}",
        # keyed: a typed number cannot be found from it by trying them all
        "fingerprint": hmac.new(
            purpose_key("lists.request"),
            json.dumps(
                [ctx.actor_id, wanted, typed, str(expected_version)], sort_keys=True
            ).encode(),
            hashlib.sha256,
        ).hexdigest(),
        "expires_at": ctx.now
        + timedelta(
            hours=int(resolve(ctx.db, REQUEST_KEY_HOURS, tenant_id=ctx.tenant_id))
        ),
    }
    if action.confirm_self:
        # A repeat of a press is answered before its code is looked at: the same
        # code again is refused as used, and counted as a wrong try.
        first = _first_result(ctx, ledger)
        if first is None:
            # the answers before the code: one that is spent cannot be typed again
            clean_action_values(
                replace(ctx, key=key),
                action,
                values,
                records=records,
                record_id=target.record_id,
            )
            try:
                confirmed = confirm_self(ctx.tenant_id, ctx.actor_id, own_code)
            except ActionRefused:
                first = _first_result(ctx, ledger)
                if first is None:
                    raise
        if first is not None:
            return _outcome(first)
    try:
        done = execute_once(ctx.db, operation=operation, **ledger)
    except (ActionRefused, ActionNotFound, RecordChanged):
        # Two sends of one form at once: the second waited on the first's lock
        # and then found the record moved on. Read the key AGAIN; if the first
        # send has committed by now, show its result instead of a refusal.
        done = _first_result(ctx, ledger)
        if done is None:
            raise
    return _outcome(done)


def _outcome(done: Any) -> ActionOutcome:
    created = done.result.get("record_id")
    return ActionOutcome(str(created) if created else None, done.replayed)


class _NoFirstSend(Exception):
    """Internal: the key has no result yet."""


def _first_result(ctx: ListContext, ledger: Mapping[str, Any]) -> Any:
    """The result recorded under this key, or ``None``. Looks the key up through
    ``execute_once`` with an operation that never runs (it only fires when the
    key is absent), so a different request under the same key still conflicts."""

    def absent(session: Any) -> Mapping[str, object]:
        raise _NoFirstSend

    try:
        return execute_once(ctx.db, operation=absent, **ledger)
    except _NoFirstSend:
        return None


__all__ = [
    "ACTION_EVENT",
    "ActionFailed",
    "DeclaredReason",
    "referenced_errors",
    "CommandSaved",
    "CommandWrote",
    "CHANGED",
    "DONE",
    "REFUSED",
    "run_one",
    "ActionError",
    "ActionForbidden",
    "ActionNotFound",
    "ActionOutcome",
    "run_action",
    "ActionTarget",
    "CountsChanged",
    "list_target",
    "run_target",
]
