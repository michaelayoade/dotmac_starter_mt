"""A record kind said once, in its class.

::

    class Place(Record):
        __tablename__ = "places"
        __kind__ = kind("place", "Place", read="place.read", change="place.change",
                        lifecycle=none("active or not"),
                        sees=EVERYONE_WITH_THE_RIGHT)
        name: Mapped[str] = text("Name", 160)
        parent: Mapped[UUID | None] = link("place", "Belongs to")

The class is an ordinary SQLAlchemy model. ``Record`` adds the key, the
organisation and the times; ``link`` adds the database key and its index;
``kind`` gives the two rights and, for a tree, the rule that refuses a circle.
What the database must also hold (row security, grants, triggers) is written
on the table as :class:`TableRules`; :func:`protection_sql` is its one text,
used by the Alembic draft and by the comparison. Nothing here touches a
database.

Columns, constraints and choices are SQLAlchemy's; history is
``audit_columns.audited``; ``uses`` are ``datasets.Use``.
"""

from __future__ import annotations

import enum
import importlib
import inspect
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, ClassVar, Final, TypeVar, cast
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.orm import Mapped, MappedColumn, Session, mapped_column

from dotmac_kernel import phone_numbers, write_rules
from dotmac_kernel.audit_columns import (
    audited,
    declaration_of,
    holds_secret,
    looks_sensitive,
)
from dotmac_kernel.contributions import ContributionError, loaded_modules
from dotmac_kernel.datasets import NEEDS, OTHERS, OWN, Use
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.field_cleaning import CLEANERS
from dotmac_kernel.models import Base, Tenant, TimestampMixin
from dotmac_kernel.money import Money
from dotmac_kernel.needs import (
    FILE,
    Must,
    counted,
    counted_in,
    must,
    set_worked_out,
)
from dotmac_kernel.permissions import STAFF_ROLE, PermissionSpec
from dotmac_kernel.record_secrets import SUFFIX as SECRET_SUFFIX
from dotmac_kernel.record_secrets import Secret
from dotmac_kernel.web_surfaces import CUSTOMER, STAFF

__all__ = [
    "BIN",
    "NamedBy",
    "named_by",
    "naming_table",
    "reference",
    "references_of",
    "children_of",
    "EVERYONE_WITH_THE_RIGHT",
    "TODAY",
    "map_area",
    "THROUGH_PARENT",
    "Must",
    "must",
    "Action",
    "Extends",
    "Kept",
    "Kind",
    "KindError",
    "lets_go",
    "takes_access",
    "Shown",
    "Lifecycle",
    "OutsideLink",
    "Record",
    "TableRules",
    "action",
    "FileAnswer",
    "outsider_action",
    "a_file",
    "amount",
    "check_kinds",
    "checks_of",
    "choice",
    "choices_of",
    "currency",
    "day",
    "described",
    "email",
    "phone",
    "restricted",
    "restricted_columns",
    "secret",
    "existing",
    "extends",
    "field_of",
    "flag",
    "forget",
    "kept",
    "RemovedOnly",
    "removed_only",
    "kind",
    "kind_named",
    "kind_of",
    "kind_permissions",
    "link",
    "helped",
    "link_outside",
    "role",
    "moment",
    "moved_by_facts",
    "none",
    "outside_links_of",
    "optional_references",
    "read_declarations",
    "referrers",
    "percentage",
    "protection_sql",
    "quantity",
    "reverse",
    "rules_of",
    "shown_to",
    "running",
    "seen_through",
    "seen_through_named",
    "steps",
    "text",
    "whole",
]

EVERYONE_WITH_THE_RIGHT: Final = "everyone_with_the_right"
#: Seen and changed only through a parent record the person may see.
THROUGH_PARENT: Final = "through_parent"
_FIELD: Final = "dotmac_field"


class _Today:
    """``start={"name": TODAY}``: a day question opens with the company's
    today."""


TODAY: Final = _Today()
_RULES: Final = "dotmac_table"
#: Where a numbered column (`record_numbers.numbered`) holds its rule.
NUMBER_RULE: Final = "dotmac.number"
#: Where `helped` keeps a field's sentence.
HELP: Final = "dotmac.help"
_T = TypeVar("_T")
#: A model class that is given its definition.
_Described = TypeVar("_Described")


class KindError(ValueError):
    """A declaration that could not work as written."""


@dataclass(frozen=True, slots=True)
class Asked:
    """How the kernel runs one asked command; see ``asked_actions``."""

    #: The references of which exactly one names the record (``lines.<field>``
    #: for each line's). Empty: the command makes a new record.
    on: tuple[str, ...] = ()
    #: ``(question of the asked command, field of this record or line)``.
    fill: tuple[tuple[str, str], ...] = ()


def asked(
    *, on: str | Sequence[str] = (), fill: Mapping[str, str] | None = None
) -> Asked:
    names = (on,) if isinstance(on, str) else tuple(on)
    per_line = {name.startswith(LINES) for name in names}
    if len(per_line) > 1:
        raise KindError("asked: on= names the record's references or its lines'")
    return Asked(names, tuple((fill or {}).items()))


@dataclass(frozen=True, slots=True)
class Action:
    """One named step of a record. Declared here; carried out and enforced by
    the kernel's commands."""

    #: Lasting name, unique within its kind.
    code: str
    label: str
    #: The right it asks.
    right: str
    #: The statuses it starts from, and the one it leaves (empty: unchanged).
    from_states: tuple[str, ...]
    to: str = ""
    reason: bool = False
    #: Fields that change in this action only.
    sets: tuple[str, ...] = ()
    #: It reverses what the record posted.
    reverses: bool = False
    #: For a reversal: the kinds whose records it opens again.
    opens_again: tuple[str, ...] = ()
    #: An automation rule may carry it out. Closed unless the definition says.
    by_rule: bool = False
    #: The commands of other modules it runs, as ``module.kind.action``.
    asks: tuple[str, ...] = ()
    #: It is nothing without the modules it asks: not offered while one is off.
    needs: bool = False
    #: What is asked before it is done, where "<label> this record?" says too
    #: little: what happens to money or to other records.
    warns: str = ""
    #: The questions of this action alone: a name and a field word
    #: (``day("Date")``, ``link("account", "From", only={...})``). The answers
    #: go to the command with ``values``; they are no fields of the record.
    ask: tuple[tuple[str, Any], ...] = ()
    #: What a question opens with: a field of the record, or a setting.
    start: tuple[tuple[str, Any], ...] = ()
    #: The questions, and the fields it writes, that may be left empty.
    optional: tuple[str, ...] = ()
    #: The asked commands the kernel runs; the rest the module's command does.
    runs: tuple[tuple[str, Asked], ...] = ()
    #: One answer over ticked rows, each row judged by itself. Never for what
    #: moves money or stock.
    bulk: bool = False
    #: ``bulk="booking"``: the rows book, behind one joint preview.
    books_in_bulk: bool = False
    #: It is somebody's decision (approve, send back, reject): what waits for
    #: it is listed under "Waiting for me".
    decides: bool = False
    #: ``works_out(ctx, record_id, values) -> Worked``: what it comes to, shown
    #: before the press in place of trying it.
    works_out: Callable[..., Any] | None = None
    #: ``("lines.<field>", ...)``: what is given for each new line it makes.
    adds_lines: tuple[str, ...] = ()
    #: The causes on which the owner's code takes this step though nobody
    #: pressed it (``acting(..., cause=)``).
    follows: tuple[str, ...] = ()
    #: Another action of the kind that undoes this one, or a sentence why
    #: nothing does. Said only where it can't be seen from the steps.
    undone_by: str = ""
    #: A fact the system records: only a job takes this step. No button and no
    #: rule, for nobody, whatever rights they hold.
    job_only: bool = False
    #: It takes back, ends, or records what has happened already: when code
    #: presses it, no switch and nothing missing holds it back. ``None``: not
    #: said. A reversal is so by itself.
    even_off: bool | None = None
    #: It takes access away: a company's own need never holds it up.
    takes_access: bool = False
    #: Why a person who presses it is asked for no reason, though it lets go.
    no_reason: str = ""
    #: A job's step that another command takes under ``acting``: the functions
    #: of the record's own package that do, as ``package.module:function``.
    #: It gives no right and opens no road; the lifecycle register checks it.
    inside: tuple[str, ...] = ()

    @property
    def asks_why(self) -> bool:
        """Whether a person pressing it gives a reason (page, API, import).
        ``reason=True`` asks it on every road; a step that stops, withdraws or
        takes back (``even_off``) and asks nothing else asks it of the person,
        unless ``no_reason`` says why not. Code, jobs and rules that press give
        none."""
        if self.reason or self.reverses:
            return True
        return bool(self.even_off) and not (self.ask or self.job_only or self.no_reason)

    @property
    def added_fields(self) -> tuple[str, ...]:
        return tuple(n.removeprefix(LINES) for n in self.adds_lines)

    @property
    def own_sets(self) -> tuple[str, ...]:
        """The record's own fields among ``sets``."""
        return tuple(n for n in self.sets if not n.startswith(LINES))

    @property
    def line_sets(self) -> tuple[str, ...]:
        """``sets=("lines.<field>", ...)``: what the action writes on each line."""
        return tuple(n.removeprefix(LINES) for n in self.sets if n.startswith(LINES))


#: How ``sets`` names a field of the record's lines.
LINES: Final = "lines."


def lines_of(code: str, fields: Sequence[str]) -> type[Record]:
    """The one kind of numbered line of ``code`` that has all of ``fields``."""
    found = []
    for kind_, model in _KINDS.values():
        if not (kind_.numbered and kind_.parent):
            continue
        table = _table(model)
        said = field_of(table.c[kind_.parent])
        if (
            said is not None
            and said.link == code
            and set(fields) <= set(table.c.keys())
        ):
            found.append(model)
    if len(found) != 1:
        raise KindError(
            f"{code}: sets={sorted(fields)} names fields of one kind of its lines"
        )
    return found[0]


#: ``ends=BIN``: removed when nobody uses it, and comes back.
BIN: Final = "recycle bin"


@dataclass(frozen=True, slots=True)
class Kept:
    """``ends=kept("why")``: never removed."""

    why: str


def kept(why: str) -> Kept:
    if not why.strip():
        raise KindError("say why the record is never removed")
    return Kept(why)


@dataclass(frozen=True, slots=True)
class RemovedOnly:
    """``ends=removed_only("when")``: removed for good under that condition only,
    which the module's own command judges; otherwise it stays."""

    when: str


def removed_only(when: str) -> RemovedOnly:
    if not when.strip():
        raise KindError("say when the record is removed")
    return RemovedOnly(when)


def action(
    code: str,
    label: str,
    *,
    right: str,
    from_states: Sequence[str],
    to: str = "",
    reason: bool = False,
    sets: Sequence[str] = (),
    by_rule: bool = False,
    asks: Sequence[str] | Mapping[str, Asked] = (),
    needs: bool = False,
    warns: str = "",
    ask: Mapping[str, Any] | None = None,
    start: Mapping[str, Any] | None = None,
    optional: Sequence[str] = (),
    bulk: bool | str = False,
    adds_lines: Sequence[str] = (),
    decides: bool = False,
    works_out: Callable[..., Any] | None = None,
    follows: Sequence[str] = (),
    undone_by: str = "",
    job_only: bool = False,
    even_off: bool | None = None,
    no_reason: str = "",
    inside: Sequence[str] = (),
) -> Action:
    """``ask`` names are lasting: they are the API's body names too. Use the
    same name for the same thing everywhere: ``paid_on`` (the date paid),
    ``paid_from`` (the account paid from), ``reference``, ``amount`` and
    ``last_day``. A question is answered, and a field in ``sets`` filled, unless
    named in ``optional``; a value on each line keeps the lines' own check.
    ``adds_lines`` makes a set of new lines, all or none, each through the
    line's own "new" with its checks."""
    asked = dict(ask or {})
    for name in asked:
        if (
            not name.isidentifier()
            or name != name.lower()
            or name in ("why", "on_day", "lines", "new_lines", "version", "reason")
            or name.startswith("set_")
        ):
            raise KindError(f"{code}: {name!r} is no name for a question")
    # the reason box is the action's own; it too may open filled
    if unknown := sorted(
        set(start or {}) - set(asked) - ({"why"} if reason else set())
    ):
        raise KindError(f"{code}: {unknown} is not asked")
    written = {name for name in sets if not name.startswith(LINES)}
    if unknown := sorted(set(optional) - set(asked) - written):
        raise KindError(f"{code}: {unknown} is neither asked nor written")
    if any(getattr(held, "is_secret", False) for held in (start or {}).values()):
        raise KindError(f"{code}: a secret setting opens no question")
    if job_only and (by_rule or asked or sets or adds_lines or bulk or decides):
        raise KindError(f"{code}: a job's step is asked of nobody and by no rule")
    if inside and not job_only:
        raise KindError(f"{code}: inside= is for a job's step (job_only=True)")
    if not all(all(name.partition(":")[::2]) for name in inside):
        raise KindError(f"{code}: inside= names each as package.module:function")
    if by_rule and asked:
        raise KindError(f"{code}: no rule answers, so it can't run this action")
    if works_out is not None and bulk == "booking":
        raise KindError(f"{code}: works_out= or bulk booking, not both")
    if needs and not asks:
        raise KindError(f"{code}: needs=True names the commands in asks=")
    if not code.isidentifier() or code != code.lower() or not right:
        raise KindError(f"{code!r}: an action has a lasting name and a right")
    if not from_states:
        raise KindError(f"{code}: say the statuses the action starts from")
    if by_rule and sets:
        raise KindError(f"{code}: no rule writes fields, so it can't run this action")
    if any(not name.startswith(LINES) for name in adds_lines):
        raise KindError(f'{code}: adds_lines names "lines.<field>"')
    if adds_lines and (bulk or by_rule):
        raise KindError(f"{code}: new lines are given to one record by a person")
    if bulk not in (False, True, "booking"):
        raise KindError(f'{code}: bulk is True, or "booking" for what books')
    if bulk and (asks or any("." in name for name in sets)):
        raise KindError(f"{code}: a value per line or record can't be given in bulk")
    if by_rule:
        _never_a_rule(code, right)
    return Action(
        code,
        label,
        right,
        tuple(from_states),
        to,
        reason,
        tuple(sets),
        by_rule=by_rule,
        asks=_asked(code, asks),
        needs=needs,
        warns=warns,
        ask=tuple(asked.items()),
        start=tuple((start or {}).items()),
        optional=tuple(optional),
        runs=tuple(asks.items()) if isinstance(asks, Mapping) else (),
        bulk=bool(bulk),
        books_in_bulk=bulk == "booking",
        adds_lines=tuple(adds_lines),
        decides=decides,
        works_out=works_out,
        follows=tuple(follows),
        undone_by=undone_by,
        job_only=job_only,
        even_off=even_off,
        no_reason=no_reason,
        inside=tuple(inside),
    )


@dataclass(frozen=True, slots=True)
class FileAnswer:
    """A question answered with a file: the proof of a transfer."""

    label: str


def a_file(label: str) -> FileAnswer:
    """For an `outsider_action` only. The file is stored by the files module's
    ordinary road, on the record, and the answer is its id."""
    return FileAnswer(label)


def lets_go(step: Action) -> Action:
    """``step`` lets somebody stop, withdraw, return, end or give up an
    obligation: something missing never holds up code or an outsider there, so
    it is ``even_off``, and a company may ask a need at it. A step that starts
    something is not one."""
    return replace(step, even_off=True)


def takes_access(step: Action) -> Action:
    """``step`` takes access away (stop a sign-in, block, switch off): as
    :func:`lets_go`, and a company's own need only notes what is missing there,
    also for staff."""
    return replace(step, even_off=True, takes_access=True)


def outsider_action(
    code: str,
    label: str,
    *,
    ask: Mapping[str, Any] | None = None,
    optional: Sequence[str] = (),
    reason: bool = False,
    warns: str = "",
) -> Action:
    """Something a person of another audience does with a record that has no
    steps: pay an invoice. It is named in ``kind(acts=...)`` and in that
    audience's ``shown_to(actions=...)``, and carried by the module's own
    command (``carried_by(..., audiences=...)``). It is not the staff's."""
    held = action(
        code,
        label,
        right="outsider",
        from_states=("any",),
        reason=reason,
        warns=warns,
        ask=ask,
        optional=optional,
    )
    return replace(held, right="", from_states=())


def _check_acts(
    code: str,
    acts: Sequence[Action],
    lifecycle: Lifecycle,
    shown: Sequence[Shown],
) -> None:
    if any(
        isinstance(asked, FileAnswer)
        for step in lifecycle.actions
        for _, asked in step.ask
    ):
        raise KindError(f"{code}: a file is asked by an outsider_action only")
    if not acts:
        return
    if lifecycle.actions:
        raise KindError(f"{code}: a kind with steps says what is done as steps")
    names = [a.code for a in acts]
    if len(set(names)) != len(names):
        raise KindError(f"{code}: an action's name stands once in its kind")
    offered = {name for said in shown for name in said.actions}
    if unseen := sorted(set(names) - offered):
        raise KindError(f"{code}: nobody is shown {unseen}")
    if any(a.right or a.to or a.from_states for a in acts):
        raise KindError(f"{code}: acts= takes outsider_action(...)")


#: Words of an action or its right that are a person's decision or move money:
#: approvals, reversals, payments, bank details and rights.
NEVER_BY_RULE: Final[frozenset[str]] = frozenset(
    "approve approval reject decide reverse reversal void refund pay payment "
    "payee post book bank grant revoke permission permissions role roles "
    "amount price discount write_off".split()
)


def _never_a_rule(code: str, right: str) -> None:
    words_ = {code, right.rsplit(".", 1)[-1]}
    words_.update(part for word in tuple(words_) for part in word.split("_"))
    words_.update(right.split("."))
    if found := sorted(words_ & NEVER_BY_RULE):
        raise KindError(f"{code}: no rule may run it ({', '.join(found)})")


def _asked(code: str, asks: Sequence[str]) -> tuple[str, ...]:
    if any(len(name.split(".")) != 3 for name in asks):
        raise KindError(f"{code}: asks names commands as module.kind.action")
    if code == "reverse" and isinstance(asks, Mapping):
        raise KindError("reverse: what it asks the module's command does")
    return tuple(asks)


def reverse(
    *,
    right: str,
    from_states: Sequence[str],
    to: str,
    opens_again: Sequence[str] = (),
    asks: Sequence[str] = (),
    ask: Mapping[str, Any] | None = None,
    optional: Sequence[str] = (),
) -> Action:
    """The one reversal of a posting record: a new, opposite entry, once, with a
    reason. The accounting rule itself is built once, not per kind."""
    if not right or not from_states or not to:
        raise KindError("a reversal says its right and the statuses before and after")
    return Action(
        "reverse",
        "Reverse",
        right,
        tuple(from_states),
        to,
        reason=True,
        reverses=True,
        undone_by="can't be undone, because a reversal is itself the correction",
        opens_again=tuple(opens_again),
        asks=_asked("reverse", asks),
        ask=tuple((ask or {}).items()),
        optional=tuple(optional),
    )


@dataclass(frozen=True, slots=True)
class Lifecycle:
    none_because: str = ""
    #: The status field, and the statuses in which a record is still running.
    column: str = ""
    running: tuple[str, ...] = ()
    #: The status of a new record, and the steps between statuses.
    start: str = ""
    actions: tuple[Action, ...] = ()
    #: After the first status a record's fields are fixed. These stay open:
    #: (field, the statuses); ``"*"`` is every field, or every status.
    open: tuple[tuple[str, tuple[str, ...]], ...] = ()
    #: Later statuses a record may be born in. Never for money.
    may_start: tuple[str, ...] = ()
    #: Statuses a record still leaves, by something other than a step that names
    #: where it goes: receipts, an answer, a command of another record.
    left_otherwise: tuple[str, ...] = ()
    #: For a status nobody presses (:func:`moved_by_facts`): from each status,
    #: the statuses it may become.
    moves: tuple[tuple[str, tuple[str, ...]], ...] = ()
    #: With ``moves``: for each status a move leads to, the functions that write
    #: it, as ``package.module:function``.
    movers: tuple[tuple[str, tuple[str, ...]], ...] = ()

    def lines_open(self, line_kind: str, status: str) -> bool:
        """Whether lines of ``line_kind`` may still change in ``status``:
        named as ``lines:<kind>``; ``"*"`` never reaches lines."""
        if not self.actions or status == self.start:
            return True
        return any(
            name == f"lines:{line_kind}" and (status in states or "*" in states)
            for name, states in self.open
        )

    def is_open(self, field: str, status: str) -> bool:
        """Whether ``field`` may still be changed in ``status``."""
        if not self.actions or status == self.start:
            return True
        return any(
            name in (field, "*") and (status in states or "*" in states)
            for name, states in self.open
        )


def steps(
    column: str,
    *,
    start: str,
    actions: Sequence[Action],
    running: Sequence[str] = (),
    open: Mapping[str, Sequence[str]] | None = None,
    may_start: Sequence[str] = (),
    left_otherwise: Sequence[str] = (),
) -> Lifecycle:
    """A status field that changes by these actions only. Outside ``start`` a
    record's fields are fixed on every road, except those ``open`` names with
    the statuses they stay open in (``"*"``: all). ``left_otherwise``: the
    statuses that no step leaves and that are still not the end."""
    codes = [item.code for item in actions]
    if not column.isidentifier() or not start or not codes:
        raise KindError("name the status field, the first status and the actions")
    if len(set(codes)) != len(codes):
        raise KindError("an action's name stands once in its kind")
    for item in actions:
        named = item.undone_by
        if named.isidentifier() and (named == item.code or named not in codes):
            raise KindError(f"{item.code}: undone_by names another action")
    return Lifecycle(
        column=column,
        running=tuple(running),
        start=start,
        actions=tuple(actions),
        open=tuple((name, tuple(states)) for name, states in (open or {}).items()),
        may_start=tuple(may_start),
        left_otherwise=tuple(left_otherwise),
    )


def none(reason: str) -> Lifecycle:
    """No steps, and why."""
    if not reason.strip():
        raise KindError("say why there is no lifecycle")
    return Lifecycle(reason)


def moved_by_facts(
    column: str,
    why: str,
    *,
    start: str,
    moves: Mapping[str, Sequence[str]],
    movers: Mapping[str, Sequence[str]],
    running: Sequence[str] = (),
) -> Lifecycle:
    """A status that follows what happens elsewhere: no steps, no rights. A new
    record is born in ``start`` and changes only along ``moves``; the kernel
    judges every write, in a command or not. ``movers`` says, for each status a
    move leads to, which functions write it (``package.module:function``): the
    status reader lists a write made anywhere else. ``running`` keeps the
    module on while any record holds one of those statuses."""
    said = none(why)
    if not column.isidentifier() or not start or not moves:
        raise KindError("name the status field, the first status and the moves")
    if not all(moves.values()):
        raise KindError("a move says what the status becomes")
    targets = {state for to in moves.values() for state in to}
    if unnamed := sorted(targets - {state for state, by in movers.items() if by}):
        raise KindError(f"movers= names no function for {unnamed}")
    if other := sorted(set(movers) - targets):
        raise KindError(f"movers= names {other}, to which no move leads")
    if not all(all(name.partition(":")[::2]) for by in movers.values() for name in by):
        raise KindError("name a mover as package.module:function")
    return replace(
        said,
        column=column,
        start=start,
        running=tuple(running),
        moves=tuple((held, tuple(to)) for held, to in moves.items()),
        movers=tuple((state, tuple(by)) for state, by in movers.items()),
    )


def running(column: str, *states: str) -> Lifecycle:
    """The status field, and the statuses in which a record still runs."""
    if not column.isidentifier() or not states:
        raise KindError("name the status field and the statuses that still run")
    if not all(state.isidentifier() for state in states):
        raise KindError("a status is one word")
    return Lifecycle(column=column, running=states)


@dataclass(frozen=True, slots=True)
class Kind:
    code: str
    name: str
    read: str
    change: str
    lifecycle: Lifecycle
    sees: str
    former: tuple[str, ...] = ()
    #: Links of the kind to itself that together may never form a circle.
    no_circle: tuple[str, ...] = ()
    #: The field that names a record, and the heading of the list of them.
    title: str = "name"
    plural: str = ""
    #: With ``sees=THROUGH_PARENT``: the link column to the record it belongs
    #: to, and whether it is a numbered line of that record.
    parent: str = ""
    numbered: bool = False
    #: Set for a module's own fields on another module's kind.
    extends: Extends | None = None
    #: Further parents, for a link with details. Each one filled in must be
    #: seen, and at least one is filled in.
    also: tuple[str, ...] = ()
    #: The number of a numbered line.
    line: str = "line"

    #: Why these records are never taken out in a file, or loaded from one.
    #: Empty: they are, by someone holding the right for it.
    no_export: str = ""
    no_import: str = ""
    #: The audiences besides staff that see this kind. Empty: staff only.
    shown: tuple[Shown, ...] = ()
    #: Columns whose content the history never holds: it says that they
    #: changed, by whom and when. Lists and pages show them as before.
    unrecorded: tuple[str, ...] = ()
    #: Why these records are only ever seen on their pages: no export, no
    #: import and no API, whatever else is declared later.
    screen_only: str = ""
    #: The column holding, record by record, the code of the right that shows it.
    row_right: str = ""
    #: The one point of its module that fills ``row_right``. Empty: any of them.
    row_right_from: str = ""
    #: It holds pay or bank details of staff: see :func:`never_outward`.
    staff_money: bool = False
    #: Why nobody may add fields of their own: a payment, a posted entry, a
    #: return or a pay line. Empty: they may, where the tables hold no money.
    no_own_fields: str = ""
    #: Staff add files on its page: ``None`` not at all, ``()`` always, else the
    #: statuses that take them.
    files: tuple[str, ...] | None = None
    #: Everybody with a staff account sees these records: the role Staff starts
    #: with the right to read them.
    staff_reads: bool = False
    #: With ``parent``: the link to the other end of a link that carries facts
    #: of its own (a customer and a person). It does not decide who sees a
    #: record; ``also`` does that.
    other_end: str = ""
    #: How a record ends: ``BIN``, the name of the field that ends it (and
    #: brings it back), or ``kept("why")``. Empty: worked out from the steps,
    #: or not said.
    ends: str | Kept | RemovedOnly = ""
    #: Why it is never changed after it is made. It is then never removed.
    fixed: str = ""
    #: The record goes to the recycle bin while others still point at it.
    #: Said of a kind whose links may be left pointing at a binned record.
    bin_lets_go: bool = False
    #: ``"command"``: only a command of the module that declares the table makes,
    #: changes or deletes a row. No form and no import.
    written_by: str = ""
    #: What creates its rows besides a form: commands, jobs, tasks, event
    #: handlers or a money table's doors, by name. The lifecycle register checks
    #: that each exists and may write the table.
    made_by: tuple[str, ...] = ()
    #: In place of ``made_by`` where the register can't name the maker: words.
    #: Beginning ``module:function;`` the register checks that the function is
    #: there and used, and counts the record as said by hand; words alone leave
    #: it "not said". It permits nothing and nothing at run time reads it.
    made_note: str = ""
    #: What is needed beyond what the database holds.
    must: tuple[Must, ...] = ()
    #: What another audience does with a record of a kind without steps.
    acts: tuple[Action, ...] = ()
    #: Words for who else sees a record on a screen of its module, for the
    #: relationship register. It gives nobody anything.
    seen_also: str = ""
    #: A file never makes a document with lines, or a record with a step that
    #: moves money or stock or posts, unless its definition says why it may.
    from_file: str = ""
    #: Its file carries a price the record's columns don't show: the import is
    #: a money import, all or nothing.
    file_money: bool = False
    #: Why no file ever makes this record; shown on the imports page.
    never_from_file: str = ""
    #: What of a file's row makes it the same record as one already there:
    #: each a field of the file, or ``field:column`` where the names differ. An
    #: import names that record and leaves the row out.
    same_record: tuple[str, ...] = ()
    #: Why these records never go outward (:mod:`dotmac_kernel.never_out`):
    #: only their own pages give them, to whom their rule shows them.
    never_out: str = ""
    #: Each record is a person or a company: a name alone never says that two
    #: rows are the same one.
    a_party: bool = False

    @property
    def record_actions(self) -> tuple[Action, ...]:
        """Its steps, or what an outsider does with a record without them."""
        return (*self.lifecycle.actions, *self.acts)

    @property
    def export_right(self) -> str:
        return "" if self.no_export else f"{self.read.rsplit('.', 1)[0]}.export"

    @property
    def import_right(self) -> str:
        """Asked together with the change right."""
        return "" if self.no_import else f"{self.read.rsplit('.', 1)[0]}.import"

    def audience_right(self, audience: str, action: str = "") -> str:
        """The right someone of ``audience`` holds to see, or to do ``action``."""
        base = f"{self.read.rsplit('.', 1)[0]}.{audience}"
        return f"{base}.{action}" if action else base

    @property
    def parents(self) -> tuple[str, ...]:
        return (self.parent, *self.also) if self.parent else ()


@dataclass(frozen=True, slots=True)
class Extends:
    """This kind is another module's block of fields on a kind: one row per
    record in its own table, under that record's rule and its own rights. The
    row's ``id`` is that record's ``id``. ``module`` is ``"kernel"`` for a
    kernel kind."""

    module: str
    kind: str
    #: The named prerequisite that makes the other table's key available.
    prerequisite: str


def extends(module: str, kind: str, *, prerequisite: str) -> Extends:
    if not module or not kind.isidentifier() or not prerequisite:
        raise KindError("name the other module, its kind and the prerequisite")
    return Extends(module, kind, prerequisite)


@dataclass(frozen=True, slots=True)
class NamedBy:
    """That a row of another kind says whose a record is: the invitation that
    names a vendor, the service a login belongs to. The record is theirs while
    such a row holds, and no copy of the account is kept on the record."""

    #: ``module.kind``, by text: nothing of that module is imported. Where it is
    #: not running, the audience sees nothing.
    of: str
    #: The column of that row holding the account; empty with ``held_by``.
    account: str
    #: The column of that row matched with ``column`` of the record: the row
    #: names the record, the record names the row, or both hold the same value.
    record: str
    column: str
    #: The row holds while these columns (choices or yes/no) have these values.
    while_: tuple[tuple[str, tuple[object, ...]], ...]
    #: The id matched is kept as text on one side.
    as_text: bool = False
    #: In place of ``account``: the row is theirs while this other row says so
    #: (an invitation names a vendor, and the person belongs to that vendor).
    #: Its ``column`` is a column of the first row.
    held_by: NamedBy | None = None
    #: ``account`` holds the signed-in person, not one of the accounts the
    #: application says they act for.
    signed_in: bool = False


def named_by(
    of: str,
    *,
    account: str = "",
    record: str = "id",
    column: str = "id",
    while_: Mapping[str, Sequence[object]] | None = None,
    as_text: bool = False,
    held_by: NamedBy | None = None,
    signed_in: bool = False,
) -> NamedBy:
    module, _, code = of.partition(".")
    if not module or not code.isidentifier():
        raise KindError("name the other module and its kind")
    if bool(account) == bool(held_by) or (signed_in and not account):
        raise KindError(f"{of}: say its account column, or the row it is held by")
    if record == column == "id":
        raise KindError(f"{of}: say which column names the other")
    rows = tuple((name, tuple(values)) for name, values in (while_ or {}).items())
    if not all(values for _, values in rows):
        raise KindError(f"{of}: name the values while which the row holds")
    if not rows:
        raise KindError(f"{of}: say when the row ends (while_=)")
    return NamedBy(of, account, record, column, rows, as_text, held_by, signed_in)


@dataclass(frozen=True, slots=True)
class Shown:
    """That an audience besides staff sees a kind: these fields, of their own
    records only, and may do these actions. What is not named is staff's."""

    audience: str
    fields: tuple[str, ...]
    #: The column holding the id of the account a record belongs to (``id`` for
    #: the account's own record). Empty: seen through the parent.
    account: str = ""
    actions: tuple[str, ...] = ()
    #: They may take what they see out in a file.
    files: bool = False
    #: The fields they may change on their own record.
    changes: tuple[str, ...] = ()
    #: Column name and the values of the rows they are shown; all must hold.
    only: tuple[tuple[str, Any], ...] = ()
    #: Hidden values they may give on their own record: they see only whether
    #: one is set, and type a new one. The old one is never shown to them.
    secrets: tuple[str, ...] = ()
    #: The fields they give when they send a new record of their own.
    creates: tuple[str, ...] = ()
    #: The name of their list ("My customers"); empty: the kind's plural.
    named: str = ""
    #: A moment column set when somebody of this audience first opens the record,
    #: and the statuses in which it is set (empty: a kind without steps).
    seen: str = ""
    seen_in: tuple[str, ...] = ()
    #: Actions carried out only while the page still says what was shown.
    sealed: tuple[str, ...] = ()
    #: Whose a record is, as another row says it, in place of ``account``.
    through: NamedBy | None = None
    #: On their own record, while it is a draft, they add files to it and take
    #: their own away (``open={"files": ...}`` keeps it longer).
    #: They add files to the record: ``True`` (staff, their own) while it is a
    #: draft, or in the statuses named.
    attaches: bool | tuple[str, ...] = False
    #: Things they do that start from no record (check in): each a
    #: ``resource(own_do=...)`` of the module.
    does: tuple[str, ...] = ()
    #: Their words to whoever decides (a reason, an explanation): the person
    #: gives and sees them on their own record. No staff list, form, export,
    #: API or history holds them; a decision screen reads them itself.
    private: tuple[str, ...] = ()
    #: Of customers: what a person of a company must have been given to see
    #: these records. Empty: a person's own accounts only.
    needs: str = ""
    #: What doing something needs: ``(word, need)``, the word an action's code,
    #: ``create`` or ``change``. A word not named: own accounts only.
    acting: tuple[tuple[str, str], ...] = ()
    #: The given field that names a record for them; "": the kind's own title.
    title: str = ""

    #: Words that share one switch, off at the start: ``(label, words)``. Every
    #: thing a customer may do has a switch of its own (`outside_switches`).
    switches: tuple[tuple[str, tuple[str, ...]], ...] = ()
    #: What starts on; anything not named here starts off.
    starts_on: tuple[str, ...] = ()
    #: One act has one switch: ``(word, label)`` where a setting of its owner,
    #: asked by the command, already is that switch. No second one is made.
    follows: tuple[tuple[str, str], ...] = ()
    #: Ways back (resume, withdraw): never switched off, so nobody is stranded.
    always: tuple[str, ...] = ()
    #: The group of the audience's menu and start page (`AREAS`).
    area: str = ""
    #: Its records stand on the start page with what they say.
    on_start: bool = False
    #: A record waits for them while a field holds one of these values (none
    #: named: any amount that isn't nought) ...
    waits: tuple[tuple[str, tuple[str, ...]], ...] = ()
    #: ... or while one of these actions is offered to them on it.
    waits_for: tuple[str, ...] = ()
    #: With ``account="id"``: the column that says whose the record is, so that
    #: a record named beside another is still followed up to its owner.
    owned_by: str = ""

    def need_for(self, word: str) -> str | None:
        return dict(self.acting).get(word)

    #: Actions on their own record they may still do while suspended.
    way_in: tuple[str, ...] = ()
    #: A given field holding the last day they can act: a record waits for them
    #: while it holds one, and the day is said with it.
    waits_until: str = ""
    #: Why only their own accounts, see ``shown_to``.
    own_only: str = ""


#: The groups of an outsider's menu and start page, in their order.
AREAS: Final = ("service", "money", "help", "documents", "me")


def shown_to(
    audience: str,
    *,
    fields: Sequence[str],
    account: str = "",
    actions: Sequence[str] = (),
    files: bool = False,
    changes: Sequence[str] = (),
    only: Mapping[str, Sequence[str] | Callable[[], Sequence[str]]] | None = None,
    secrets: Sequence[str] = (),
    creates: Sequence[str] = (),
    named: str = "",
    seen: str = "",
    seen_in: Sequence[str] = (),
    sealed: Sequence[str] = (),
    through: NamedBy | None = None,
    attaches: bool | Sequence[str] = False,
    does: Sequence[str] = (),
    private: Sequence[str] = (),
    needs: str = "",
    acting: Mapping[str, str] | None = None,
    way_in: Sequence[str] = (),
    title: str = "",
    switches: Mapping[str, Sequence[str]] | None = None,
    starts_on: Sequence[str] = (),
    follows: Mapping[str, str] | None = None,
    always: Sequence[str] = (),
    area: str = "",
    on_start: bool = False,
    waits: Mapping[str, Sequence[str]] | None = None,
    waits_for: Sequence[str] = (),
    owned_by: str = "",
    waits_until: str = "",
    own_only: str = "",
) -> Shown:
    """``needs``: what somebody helping on another's account must have been given
    to see it there. Without one they don't; ``own_only`` says why that is meant."""
    if audience == STAFF:  # their own records only; see ``OWN_KINDS``
        audience = OWN
    if audience not in OTHERS | {OWN}:
        raise KindError(f"a kind is shown to one of {sorted(OTHERS)}")
    if not fields:
        raise KindError(f"shown to {audience}: name the fields")
    if private and (audience != OWN or set(private) & set(fields)):
        raise KindError(f"shown to {audience}: private fields are the person's own")
    if set(changes) - set(fields) - set(private):
        raise KindError(f"shown to {audience}: they change only what they see")
    # a function is asked at each reading, for values not known at start
    rows = tuple(
        (name, values if callable(values) else tuple(values))
        for name, values in (only or {}).items()
    )
    if not all(values for _, values in rows):
        raise KindError(f"shown to {audience}: name the values of the rows shown")
    if set(secrets) & set(fields):
        raise KindError(f"shown to {audience}: a hidden value is no shown field")
    if set(way_in) - set(actions) or (way_in and audience != OWN):
        raise KindError(f"shown to {audience}: only their own actions stay open")
    if set(sealed) - set(actions):
        raise KindError(f"shown to {audience}: only their own actions are sealed")
    if seen_in and not seen:
        raise KindError(f"shown to {audience}: name the moment they first saw it")
    if set(creates) - set(fields) - set(private):
        raise KindError(f"shown to {audience}: they give only what they see")
    if through and account:
        raise KindError(f"shown to {audience}: say whose it is once")
    if owned_by and account != "id":
        raise KindError(f"shown to {audience}: owned_by goes with the record's own id")
    if creates and (account == "id" or through):
        raise KindError(f"shown to {audience}: say the column that will hold them")
    if own_only and (audience != CUSTOMER or needs or not (account or through)):
        raise KindError(
            f"shown to {audience}: own_only is for customers' own accounts, no needs"
        )
    words = dict(acting or {})
    if needs or words:
        if audience != CUSTOMER:
            raise KindError(f"shown to {audience}: only customers have needs")
        if unknown := sorted(({needs, *words.values()} - {""}) - NEEDS):
            raise KindError(f"shown to {audience}: no such need {unknown}")
        if needs and not (account or through):
            raise KindError(f"shown to {audience}: the parent says what seeing needs")
        if words and (account or through) and not needs:
            raise KindError(f"shown to {audience}: say what seeing needs first")
        known = set(actions) | ({"create"} if creates else set())
        known |= {"change"} if changes or secrets or attaches else set()
        if unknown := sorted(set(words) - known):
            raise KindError(f"shown to {audience}: they do no {unknown}")
    off = {label: tuple(found) for label, found in (switches or {}).items()}
    if off and audience != CUSTOMER:
        raise KindError(f"shown to {audience}: only customers' things are switched")
    offered = set(actions) | ({"create"} if creates else set())
    offered |= {"change"} if changes or secrets or attaches else set()
    if set(starts_on) - (offered if audience == CUSTOMER else set()):
        raise KindError(f"shown to {audience}: starts_on names what a customer does")
    if set(starts_on) & {word for found in off.values() for word in found}:
        raise KindError(f"shown to {audience}: what starts off can't start on")
    followed = dict(follows or {})
    named_once = [*followed, *always, *starts_on]
    named_once += [word for found in off.values() for word in found]
    if set(followed) | set(always) and audience != CUSTOMER:
        raise KindError(f"shown to {audience}: only customers' things are switched")
    if (set(followed) | set(always)) - offered:
        raise KindError(f"shown to {audience}: follows and always name what they do")
    if len(named_once) != len(set(named_once)):
        raise KindError(f"shown to {audience}: one act has one switch")
    if area and area not in AREAS:
        raise KindError(f"shown to {audience}: no such area {area!r}")
    if title and title not in fields:
        raise KindError(f"shown to {audience}: its title is a field shown to them")
    if set(waits or ()) - set(fields) or set(waits_for) - set(actions):
        raise KindError(f"shown to {audience}: what waits is shown to them")
    if waits_until and waits_until not in fields:
        raise KindError(f"shown to {audience}: what waits is shown to them")
    for label, found in off.items():
        if not found or set(found) - offered:
            raise KindError(f"shown to {audience}: switch {label!r} holds what they do")
    if does and audience != OWN:
        raise KindError(f"shown to {audience}: only staff, on their own records")
    if attaches is True and audience != OWN:
        raise KindError(f"shown to {audience}: name the statuses that take files")
    return Shown(
        audience,
        tuple(fields),
        account,
        tuple(actions),
        files,
        tuple(changes),
        rows,
        tuple(secrets),
        tuple(creates),
        named,
        seen,
        tuple(seen_in),
        tuple(sealed),
        through,
        attaches if isinstance(attaches, bool) else tuple(attaches),
        tuple(does),
        tuple(private),
        needs,
        tuple(words.items()),
        title,
        tuple(off.items()),
        tuple(starts_on),
        tuple(followed.items()),
        tuple(always),
        area,
        on_start,
        tuple((name, tuple(values)) for name, values in (waits or {}).items()),
        tuple(waits_for),
        owned_by,
        way_in=tuple(way_in),
        waits_until=waits_until,
        own_only=own_only,
    )


#: The kinds a staff member sees their own of without a right, and the column
#: that says whose a record is (empty: seen through its parent). Each entry is an
#: access decision; a kind or column not named here is refused.
OWN_KINDS: Final[Mapping[str, str]] = {
    "assets.asset_handout": "holder_id",
    "customers.place_change": "holder_party_id",
    "expenses.card_line": "holder_party_id",
    "expenses.cash_advance": "person_party_id",
    "expenses.expense_claim": "claimant_party_id",
    "expenses.expense_claim_line": "",
    "payroll.pay_account": "employee_ref",
    "payroll.payslip": "employee_ref",
    "payroll.staff_loan": "borrower_party_id",
    "people.attendance_correction": "employee_id",
    "people.attendance_day": "employee_id",
    "people.discipline_case": "employee_id",
    "people.employee_private": "employee_id",
    "people.grievance": "employee_id",
    "people.event_invitation": "employee_id",
    "people.leave_request": "employee_id",
    "people.leaving_notice": "employee_id",
    "people.rota_shift": "employee_id",
    "performance.appraisal": "employee_id",
    "performance.appraisal_appeal": "employee_id",
    "performance.appraisal_area": "",
    "performance.appraisal_feedback": "from_employee_id",
    "performance.improvement_plan": "employee_id",
    "performance.improvement_item": "",
    "performance.improvement_review": "",
    "performance.scorecard": "employee_id",
    "performance.scorecard_row": "",
    "performance.goal": "employee_id",
    "performance.goal_measure": "",
    "projects.task": "assignee_id",
}
#: Where the decision names the actions too: these and no other. A cash advance
#: is submitted by its person, who may correct its amount while it is a draft;
#: the payee's account goes by the hidden-value road.
OWN_ACTIONS: Final[Mapping[str, frozenset[str]]] = {
    # the technician on a visit says what is wrong; a person confirms it
    "customers.place_change": frozenset({"propose"}),
    "performance.appraisal": frozenset({"send_self"}),
    "performance.appraisal_appeal": frozenset(
        {"send", "remove", "restore", "take_back"}
    ),
    "performance.appraisal_feedback": frozenset({"send"}),
    # a card's holder says what it was for, that it was private, or disputes it
    "expenses.card_line": frozenset({"explain", "private", "dispute"}),
    "expenses.cash_advance": frozenset({"submit", "change_amount"}),
    "people.discipline_case": frozenset({"answer"}),
    "people.event_invitation": frozenset({"say_yes", "say_no"}),
    # asks for a swap; whoever decides swaps moves the shift
    "people.rota_shift": frozenset({"ask_swap"}),
    # their own draft and its sending; taking it back
    "people.grievance": frozenset(
        {"say_about", "send", "remove", "restore", "take_back"}
    ),
    # hand in a document; mark done a step of a list about oneself that proves nothing
    "projects.task": frozenset({"hand_in", "own_done"}),
    "assets.asset_handout": frozenset({"received", "not_received"}),
}


#: Lists with no owner of which an audience sees the names, and nothing else, so
#: that it can choose one on a record of its own: no page, no other field. Each
#: entry is an access decision; this is the one place they are listed.
NAME_LISTS: Final[Mapping[str, frozenset[str]]] = {
    "expenses.expense_category": frozenset({OWN}),
    "people.leave_type": frozenset({OWN}),
    # offered on a new ticket only where the organisation requires one
    "ticketing.ticket_category": frozenset({CUSTOMER}),
}


def named_to(kind_: Any) -> frozenset[str]:
    """The audiences that see the names of this kind's records only."""
    named = f"{kind_.read.split('.', 1)[0]}.{kind_.code}"
    given = frozenset(s.audience for s in kind_.shown)
    return NAME_LISTS.get(named, frozenset()) - given


def _check_own(code: str, read: str, shown: Sequence[Shown]) -> None:
    named = f"{read.split('.', 1)[0]}.{code}"
    for item in shown:
        if item.audience != OWN:
            continue
        if named not in OWN_KINDS:
            raise KindError(f"{named}: not in OWN_KINDS; staff don't see it as own")
        if item.account != OWN_KINDS[named]:
            raise KindError(f"{named}: whose it is says {OWN_KINDS[named]!r}")
        allowed = OWN_ACTIONS.get(named)
        if allowed is not None and (more := sorted(set(item.actions) - allowed)):
            raise KindError(f"{named}: its person is not given {more}")


def _check_shown(
    code: str,
    shown: Sequence[Shown],
    lifecycle: Lifecycle,
    parent: str,
    extends: Extends | None,
    acts: Sequence[Action] = (),
) -> None:
    if not shown:
        return
    if extends:
        raise KindError(f"{code}: a block of fields is staff's")
    if len({s.audience for s in shown}) != len(shown):
        raise KindError(f"{code}: show each audience once")
    steps = {step.code: step for step in (*lifecycle.actions, *acts)}
    for said in shown:
        if isinstance(said.attaches, tuple) and said.attaches:
            if not lifecycle.actions or parent:
                raise KindError(f"{code}: attaches= names statuses of a record")
    for item in shown:
        if not item.account and not parent and not item.through:
            raise KindError(f"{code}: say whose records {item.audience} sees")
        if item.creates and not item.account and not parent:
            raise KindError(f"{code}: say the column that will hold {item.audience}")
        owned = {parent, item.account, lifecycle.column}
        if item.through and (item.changes or item.secrets or item.actions):
            level: NamedBy | None = item.through
            while level is not None:
                if level.column == "id":
                    # several accounts see it: one would change it for all
                    raise KindError(
                        f"{code}: rows name this record, so {item.audience} only "
                        "sees it"
                    )
                level = level.held_by
        if item.through and item.through.column != "id":
            owned.add(item.through.column)
        if refused := sorted(set(item.changes) & owned):
            raise KindError(f"{code}: {item.audience} never changes {refused}")
        if refused := sorted(set(item.creates) & owned):
            raise KindError(f"{code}: {item.audience} never gives {refused}")
        if "create" in item.actions and item.creates:
            raise KindError(f"{code}: 'create' is the right to send a new record")
        if (item.changes or item.secrets) and "change" in item.actions:
            raise KindError(f"{code}: 'change' is the right to change their record")
        for name in item.actions:
            step = steps.get(name)
            if step is None or step.reverses:
                raise KindError(f"{code}: {name!r} is no action others may do")
            if step.line_sets or step.adds_lines:
                raise KindError(f"{code}: {name!r} writes lines; that is staff's")
            if set(step.sets) - set(item.fields):
                raise KindError(f"{code}: {name!r} sets fields they are not given")


def _files_open(
    code: str, files: bool | Sequence[str], lifecycle: Lifecycle
) -> tuple[str, ...] | None:
    """``files=``: ``True`` takes files while the record is at its start (always,
    without statuses); a list names the statuses that take them."""
    if files is False:
        return None
    if files is True:
        return (lifecycle.start,) if lifecycle.actions else ()
    if not lifecycle.actions or not files:
        raise KindError(f"{code}: files= names statuses of a kind that has them")
    return tuple(files)


def kind(
    code: str,
    name: str,
    *,
    read: str,
    change: str,
    lifecycle: Lifecycle,
    sees: str,
    former: Sequence[str] = (),
    no_circle: Sequence[str] = (),
    title: str = "name",
    plural: str = "",
    parent: str = "",
    numbered: bool = False,
    extends: Extends | None = None,
    also: Sequence[str] = (),
    line: str = "line",
    no_export: str = "",
    no_import: str = "",
    from_file: str = "",
    file_money: bool = False,
    never_from_file: str = "",
    same_record: Sequence[str] = (),
    a_party: bool = False,
    shown: Sequence[Shown] = (),
    unrecorded: Sequence[str] = (),
    screen_only: str = "",
    row_right: str = "",
    row_right_from: str = "",
    staff_money: bool = False,
    never_out: str = "",
    no_own_fields: str = "",
    files: bool | Sequence[str] = False,
    staff_reads: bool = False,
    other_end: str = "",
    ends: str | Kept | RemovedOnly = "",
    fixed: str = "",
    bin_lets_go: bool = False,
    written_by: str = "",
    made_by: Sequence[str] = (),
    made_note: str = "",
    must: Sequence[Must] = (),
    acts: Sequence[Action] = (),
    seen_also: str = "",
) -> Kind:
    if not code.isidentifier() or code != code.lower():
        raise KindError(f"{code!r} is not a lasting name")
    if not read or not change:
        raise KindError(f"{code}: say the right to read and the right to change")
    if sees not in (EVERYONE_WITH_THE_RIGHT, THROUGH_PARENT):
        raise KindError(f"{code}: say who sees a record")
    if (sees == THROUGH_PARENT) != bool(parent) or (numbered and not parent):
        raise KindError(f"{code}: seen through its parent names the parent link")
    if (also and not parent) or len({parent, *also}) != 1 + len(also):
        raise KindError(f"{code}: name each parent link once, the first as parent")
    if other_end and (not parent or other_end in (parent, *also)):
        raise KindError(f"{code}: other_end is a second link beside the parent")
    if isinstance(ends, str) and ends not in ("", BIN) and not ends.isidentifier():
        raise KindError(f"{code}: ends= is BIN, a field's name or kept(why)")
    if fixed and ends and not isinstance(ends, Kept):
        raise KindError(f"{code}: what is fixed is never removed")
    if written_by not in ("", "command"):
        raise KindError(f'{code}: written_by= is "command"')
    if never_out:
        # its pages are the only road: no file in or out, no API
        screen_only = screen_only or never_out
        if any(item.audience != OWN for item in shown):
            raise KindError(f"{code}: never_out records are shown to staff only")
        if ends == BIN:
            raise KindError(
                f"{code}: never_out records are kept or removed, not binned"
            )
    if len(set(made_by)) != len(made_by) or not all(
        "." in n or ":" in n for n in made_by
    ):
        raise KindError(f"{code}: made_by= names each thing once, by its full name")
    if made_note and (made_by or not made_note.strip()):
        raise KindError(f"{code}: made_note= is words, and only without made_by=")
    if written_by:
        no_import = no_import or "written by a command"
    if from_file and never_from_file:
        raise KindError(f"{code}: from a file, or never: not both")
    _check_acts(code, acts, lifecycle, shown)
    _check_shown(code, shown, lifecycle, parent, extends, acts)
    if screen_only and any(item.files for item in shown):
        raise KindError(f"{code}: screen_only records are taken out by nobody")
    _check_own(code, read, shown)
    if row_right_from and not row_right:
        raise KindError(f"{code}: row_right_from says what fills row_right")
    return Kind(
        code,
        name,
        read,
        change,
        lifecycle,
        sees,
        tuple(former),
        tuple(no_circle),
        title,
        plural or f"{name}s",
        parent,
        numbered,
        extends,
        tuple(also),
        line,
        no_export or screen_only,
        no_import or screen_only,
        tuple(shown),
        tuple(unrecorded),
        screen_only,
        row_right,
        row_right_from,
        staff_money,
        no_own_fields,
        _files_open(code, files, lifecycle),
        from_file=from_file,
        file_money=file_money,
        never_from_file=never_from_file,
        same_record=tuple(same_record),
        a_party=a_party,
        staff_reads=staff_reads,
        other_end=other_end,
        ends=ends,
        fixed=fixed,
        bin_lets_go=bin_lets_go,
        written_by=written_by,
        made_by=tuple(made_by),
        made_note=made_note,
        must=tuple(must),
        acts=tuple(acts),
        seen_also=seen_also,
        never_out=never_out,
    )


@dataclass(frozen=True, slots=True)
class TableRules:
    """What the database holds for a table beyond its columns and keys."""

    #: Row security by organisation, and the application login's four rights.
    tenant_rows: bool = True
    no_circle: tuple[str, ...] = ()
    #: False: the table already exists and is only described; never drafted.
    drafted: bool = True
    #: False: its records are not made or changed by a form, the API or an
    #: import; the module's own commands write them.
    forms: bool = True


def rules_of(table: sa.Table) -> TableRules | None:
    found = table.info.get(_RULES)
    return found if isinstance(found, TableRules) else None


def described(*, tenant_rows: bool = True) -> Callable[[_T], _T]:
    """Say what an existing table's database holds, without ever drafting it."""

    def declare(target: _T) -> _T:
        table = cast(sa.Table, getattr(target, "__table__", target))
        table.info[_RULES] = TableRules(tenant_rows=tenant_rows, drafted=False)
        return target

    return declare


def protection_sql(table: sa.Table, schema: str | None = None) -> list[str]:
    """The statements for a table's rules, in ``schema`` (default: its own)."""
    rules = rules_of(table)
    if rules is None:
        return []
    name = table.name
    where = f"{schema or table.schema or 'public'}.{name}"
    out: list[str] = []
    if rules.tenant_rows:
        same = "tenant_id = public.app_current_tenant_id()"
        out += [
            f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY",
            f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY",
            f"CREATE POLICY {name}_tenant_isolation ON {where} "
            f"USING ({same}) WITH CHECK ({same})",
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user",
        ]
    for column in table.columns:
        if isinstance(column.type, Secret):
            # the database refuses a value under a key that is no longer active
            out.append(
                f"CREATE TRIGGER app_key_guard_{column.name} BEFORE INSERT OR UPDATE "
                f"ON {where} FOR EACH ROW EXECUTE FUNCTION "
                f"public.app_key_guard('{column.name}')"
            )
    if rules.no_circle:
        links = ", ".join(f"'{column}'" for column in rules.no_circle)
        columns = ", ".join(("id", "tenant_id", *rules.no_circle))
        out += [
            f"CREATE TRIGGER {name}_lock_tree BEFORE INSERT OR UPDATE ON {where} "
            "FOR EACH STATEMENT EXECUTE FUNCTION public.dotmac_lock_tree()",
            f"CREATE TRIGGER {name}_no_circle BEFORE INSERT OR UPDATE OF {columns} "
            f"ON {where} FOR EACH ROW EXECUTE FUNCTION "
            f"public.dotmac_refuse_circle({links})",
        ]
    return out


# ── fields ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class _Field:
    label: str
    uses: Use | None = None
    former: tuple[str, ...] = ()
    link: str | None = None
    choices: tuple[str, ...] = ()
    #: With choices: whether a form offers and takes a value in this composition.
    offered: Callable[[str], bool] | None = None
    #: The same, where the answer is the company's: ``(db, tenant_id, value)``.
    offered_for: Callable[[Any, Any, str], bool] | None = None
    #: Why this id is no link (``reference``).
    reference: str = ""
    #: With ``of``: the column both this record and that kind are narrowed by.
    shares: str = ""
    #: The kind of an optional module the id names, ``module.kind``, and the
    #: column that keeps that record's name as it was at saving.
    of: str = ""
    kept: str = ""
    #: The column's own rule, as SQL over ``{c}``.
    check: str = ""
    #: The field naming an amount's currency.
    currency: str = ""
    #: A currency code, which an amount may name.
    is_currency: bool = False
    #: A figure that never takes a float; a moment that never comes without a zone.
    exact: bool = False
    zoned: bool = False
    #: Set when the record is made and never changed.
    fixed: bool = False
    #: New may leave it empty because something fills it; a change may not
    #: empty it.
    kept_filled: bool = False
    outside: OutsideLink | None = None
    #: A yes/no field turned on and off by actions, never on a form.
    switches: bool = False
    #: A role of the organisation, by its slug.
    role: bool = False
    #: The day the record stopped being there; with one it is not offered for a
    #: new choice.
    ends: bool = False
    #: A number's smallest and largest value.
    least: int | None = None
    most: int | None = None
    #: What a link may be chosen from (``link(only=)``).
    only: tuple[tuple[str, str], ...] = ()
    #: ``of`` names a kind only some compositions of its module declare.
    of_variant: bool = False
    #: How its text is cleaned (``field_cleaning.CLEANERS``).
    form: str = ""
    #: A hidden password or key; who may show it ("": nobody) and the field
    #: that says when it changed.
    secret: bool = False
    show: str = ""
    changed: str = ""
    #: What clearing a hidden field does, said before it is done.
    clearing: str = ""
    #: The right a person needs, beside the record's own, to see or write it.
    right: str = ""


def restricted(column: Any, right: str) -> Any:
    """``restricted(money("Limit"), "credit.limits.see")``: only a holder of
    ``right`` sees or writes the field, on every road: form, record page, list,
    file, API, import, data, rules. Its values are never held in history, and it
    is neither searched nor sorted."""
    if not right:
        raise KindError("restricted() names a right")
    info = column.column.info
    info[_FIELD] = replace(info[_FIELD], right=right)
    return column


def restricted_columns(table: sa.Table) -> dict[str, str]:
    """Column name to the right it asks."""
    return {
        c.name: said.right
        for c in table.columns
        if (said := c.info.get(_FIELD)) is not None and said.right
    }


def _check_restricted(declared: Kind, table: sa.Table) -> None:
    """A field that names a record, or that others show without asking, asks no
    right of its own."""
    held = restricted_columns(table)
    if not held:
        return
    open_to_all = {declared.title, declared.lifecycle.column, "id", "tenant_id"}
    open_to_all.update((declared.parent, declared.line))
    for step in declared.lifecycle.actions:
        open_to_all.update(step.own_sets)
    if named := sorted(set(held) & open_to_all):
        raise KindError(
            f"{declared.code}: {named} name the record or are set by a step"
        )
    if declared.extends:
        raise KindError(f"{declared.code}: blocks ask no right per field")
    for name in held:
        said = table.c[name].info[_FIELD]
        if said.secret or said.form in ("point", "path", "area"):
            raise KindError(f"{declared.code}.{name}: it has its own rights")


def _info(label: str, uses: Use | None, former: Sequence[str], **more: Any) -> Any:
    return {_FIELD: _Field(label, uses, tuple(former), **more)}


def reference(
    label: str,
    *,
    why: str,
    uses: Use | None = None,
    former: Sequence[str] = (),
    of: str = "",
    kept: str = "",
    shares: str = "",
    only: Mapping[str, Any] | None = None,
    of_variant: bool = False,
) -> Any:
    """An id the database does not guard: history, or any kind of document.
    ``why`` says which, so that nothing is a bare id.

    ``of="module.kind"`` names a record of a module in ``works_with``. With that
    module on, a form offers its picker and every save looks the record up again;
    with it off the field is not offered and the stored id stays. ``kept`` is the
    text column of the same table that keeps the record's name, so that a page
    can say it either way. It may be filtered by the id (a record page's list
    and button), never searched or sorted. The column is optional. Removing a
    record that is referred to so is refused: close it instead.

    ``shares`` names a column of this record that the other kind also filters
    by, ``"customer_id"``: where this record has it, only records of the same
    one are offered on its form and taken at a save. ``only`` narrows what may
    be chosen, as a link's does; goes with of=.

    ``of_variant``: only some compositions of that module declare the kind.
    Where it is on without it, the reference reads as with the module off."""
    if not why.strip():
        raise KindError(f"{label}: say why this id is no link")
    if of:
        parts = of.split(".")
        if len(parts) != 2 or not all(part.isidentifier() for part in parts):
            raise KindError(f"{label}: of= is module.kind")
        # A filter by the id stands with the module off; search and order need
        # the other record's words.
        if uses is not None and uses & (Use.SEARCH | Use.SORT):
            raise KindError(f"{label}: an optional reference is not searched or sorted")
    elif kept:
        raise KindError(f"{label}: kept= goes with of=")
    if of_variant and not of:
        raise KindError(f"{label}: of_variant= goes with of=")
    if (shares or only) and not of:
        raise KindError(f"{label}: shares= and only= go with of=")
    said = _info(
        label,
        uses,
        former,
        reference=why,
        of=of,
        kept=kept,
        shares=shares,
        only=_narrowed(only),
        of_variant=of_variant,
    )
    return mapped_column(sa.Uuid(), info=said)


def _narrowed(only: Mapping[str, Any] | None) -> tuple[tuple[str, str], ...]:
    """What may be chosen, as the filters of the other kind's list."""
    return tuple(
        (
            name,
            {True: "true", False: "false"}[value]
            if isinstance(value, bool)
            else str(value),
        )
        for name, value in (only or {}).items()
    )


def read_declarations(module: str) -> None:
    """Declare the records of ``module``'s package now, where it is installed:
    an optional reference reads what it names as it is declared."""
    with suppress(ImportError):
        importlib.import_module(f"dotmac_{module}.models")


def optional_references(table: sa.Table) -> dict[str, tuple[str, str]]:
    """Column to ``(module.kind, the column keeping the name)``."""
    return {
        column.name: (said.of, said.kept)
        for column in table.columns
        if (said := column.info.get(_FIELD)) is not None and said.of
    }


#: By the full name of a referred table: who refers to it, ``(table, column)``.
#: Worked out from the installed modules when the application is put together.
_USED_BY: dict[str, list[tuple[sa.Table, str]]] = {}


def referrers(db: Session, row: Any) -> tuple[str, ...]:
    """The tables that name ``row`` through an optional reference."""
    table = type(row).__table__
    found = []
    for source, column in _USED_BY.get(table.fullname, ()):
        query = sa.select(source.c[column]).where(
            source.c.tenant_id == row.tenant_id, source.c[column] == row.id
        )
        if db.execute(query.limit(1)).first() is not None:
            found.append(source.name)
    return tuple(found)


@event.listens_for(Session, "before_flush")
def _used_stays(session: Session, context: object, instances: object) -> None:
    """A record another module refers to is closed, never removed."""
    if not _USED_BY or not session.deleted:
        return
    with session.no_autoflush:
        for row in session.deleted:
            table = getattr(type(row), "__table__", None)
            if table is not None and table.fullname in _USED_BY:
                if referrers(session, row):
                    raise ConflictError(
                        "This record is in use. Close it instead.", code="used"
                    )


def references_of(table: sa.Table) -> dict[str, str]:
    return {
        column.name: said.reference
        for column in table.columns
        if (said := column.info.get(_FIELD)) is not None and said.reference
    }


def text(
    label: str,
    length: int | None = None,
    *,
    uses: Use | None = None,
    former: Sequence[str] = (),
    fixed: bool = False,
    kept_filled: bool = False,
) -> Any:
    """``fixed``: the program refuses to change it once the record is saved.

    ``kept_filled``: the column's first value is nothing only so that New may
    leave it to something that fills it; a change may not empty it."""
    held = sa.Text() if length is None else sa.String(length)
    said = _info(label, uses, former, fixed=fixed, kept_filled=kept_filled)
    return mapped_column(held, info=said)


def helped(made: Any, sentence: str) -> Any:
    """A field with one sentence the form shows under it:
    ``helped(text("Note", 200), "The customer reads this")``."""
    made.column.info[HELP] = sentence
    return made


def role(label: str, *, uses: Use | None = None, former: Sequence[str] = ()) -> Any:
    """One of the organisation's roles, chosen; its slug is kept."""
    info = _info(label, uses, former, role=True)
    return mapped_column(sa.String(80), info=info)


def position(label: str, *, uses: Use | None = None, former: Sequence[str] = ()) -> Any:
    """A point on the map, "latitude,longitude". A kind that has one is a map
    layer, read with the kind's read right."""
    return mapped_column(sa.String(40), info=_info(label, uses, former, form="point"))


def path(label: str, *, uses: Use | None = None, former: Sequence[str] = ()) -> Any:
    """A line on the map: points separated by ``;``."""
    return mapped_column(sa.Text(), info=_info(label, uses, former, form="path"))


def map_area(label: str) -> Any:
    """An area on the map, kept as pieces of [latitude, longitude] points. Only
    the map reads it: it is in no list, form or file."""
    return mapped_column(sa.JSON(), info=_info(label, None, (), form="area"))


def email(
    label: str,
    *,
    uses: Use | None = None,
    former: Sequence[str] = (),
    fixed: bool = False,
) -> Any:
    """An e-mail address, trimmed and in small letters."""
    said = _info(label, uses, former, fixed=fixed, form="email")
    return mapped_column(sa.String(320), info=said)


def phone(
    label: str,
    *,
    uses: Use | None = None,
    former: Sequence[str] = (),
    fixed: bool = False,
) -> Any:
    """A phone number: digits, with "+" when the country is given."""
    said = _info(label, uses, former, fixed=fixed, form="phone")
    return mapped_column(sa.String(16), info=said)


def secret(
    label: str,
    *,
    changed: str,
    show: str = "",
    clearing: str = "",
    former: Sequence[str] = (),
) -> Any:
    """A password, key or community string. The column's name ends in
    ``_secret_sealed``; ``changed`` names a :func:`moment` field of the same
    record; ``show`` is the right that may show it ("": it is never shown);
    ``clearing`` says beside the button what clearing it does."""
    said = _info(
        label,
        None,
        former,
        secret=True,
        show=show,
        changed=changed,
        clearing=clearing,
    )
    return mapped_column(Secret(), nullable=True, info=said)


def choice(
    label: str,
    values: type[enum.StrEnum],
    *,
    default: enum.StrEnum | None = None,
    uses: Use | None = None,
    former: Sequence[str] = (),
    offered: Callable[[str], bool] | None = None,
    offered_for: Callable[[Any, Any, str], bool] | None = None,
) -> Any:
    """``offered``: a value it says no to is not on a form and not taken there,
    because nothing composed can carry it; records holding it still show it.
    ``offered_for(db, tenant_id, value)``: the same, by the company's say."""
    held = tuple(str(item.value) for item in values)
    given: dict[str, Any] = {}
    if default is not None:
        given = {"default": default, "server_default": str(default.value)}
    return mapped_column(
        sa.Enum(
            values,
            native_enum=False,
            values_callable=lambda cls: [item.value for item in cls],
            length=max(map(len, held)),
        ),
        info=_info(
            label,
            uses,
            former,
            choices=held,
            offered=offered,
            offered_for=offered_for,
        ),
        **given,
    )


def flag(
    label: str,
    default: bool,
    *,
    uses: Use | None = None,
    former: Sequence[str] = (),
    switches: bool = False,
) -> Any:
    """``switches``: the record is switched on and off by two actions; while off
    it is not offered for a new choice."""
    return mapped_column(
        sa.Boolean(),
        nullable=False,
        default=default,
        server_default=sa.true() if default else sa.false(),
        info=_info(label, uses, former, switches=switches),
    )


def link(
    code: str,
    label: str,
    *,
    uses: Use | None = None,
    former: Sequence[str] = (),
    only: Mapping[str, Any] | None = None,
) -> Any:
    """One record of the kind ``code``: a key within the organisation, RESTRICT.

    ``only`` narrows what may be chosen, on every road: filters of that kind's
    list and their values, ``{"is_cash": True}`` or ``{"holder": "me"}``."""
    info = _info(label, uses, former, link=code, only=_narrowed(only))
    return mapped_column(sa.Uuid(), info=info)


@dataclass(frozen=True, slots=True)
class OutsideLink:
    """A link to a kind of another, declared, module."""

    module: str
    kind: str
    prerequisite: str


def link_outside(
    module: str,
    code: str,
    label: str,
    *,
    prerequisite: str,
    uses: Use | None = None,
    former: Sequence[str] = (),
) -> Any:
    """One record of another module's kind. ``prerequisite`` names what makes
    that key available; the application binds it."""
    if not module or not code.isidentifier() or not prerequisite:
        raise KindError("name the other module, its kind and the prerequisite")
    said = OutsideLink(module, code, prerequisite)
    return mapped_column(sa.Uuid(), info=_info(label, uses, former, outside=said))


def outside_links_of(table: sa.Table) -> dict[str, OutsideLink]:
    return {
        column.name: said.outside
        for column in table.columns
        if (said := column.info.get(_FIELD)) is not None and said.outside
    }


def whole(
    label: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
    uses: Use | None = None,
    former: Sequence[str] = (),
) -> Any:
    """A whole number."""
    bounds = [
        f"{{c}} {sign} {int(bound)}"
        for sign, bound in ((">=", minimum), ("<=", maximum))
        if bound is not None
    ]
    check = " AND ".join(bounds)
    said = _info(label, uses, former, check=check, least=minimum, most=maximum)
    return mapped_column(sa.Integer(), info=said)


def amount(
    label: str,
    *,
    currency: str,
    uses: Use | None = None,
    former: Sequence[str] = (),
) -> Any:
    """Money, exact to six decimals, never a float. ``currency`` names the
    :func:`currency` field of the same record; an amount never stands without
    one."""
    held = sa.Numeric(20, 6)
    return mapped_column(
        held, info=_info(label, uses, former, currency=currency, exact=True)
    )


def currency(label: str, *, uses: Use | None = None, former: Sequence[str] = ()) -> Any:
    """The currency of one or more amounts: three capital letters."""
    return mapped_column(
        sa.String(3),
        info=_info(label, uses, former, check="{c} ~ '^[A-Z]{{3}}$'", is_currency=True),
    )


def quantity(
    label: str,
    *,
    minimum: int | None = 0,
    uses: Use | None = None,
    former: Sequence[str] = (),
) -> Any:
    """An amount of goods, exact to six decimals, never a float."""
    check = "" if minimum is None else f"{{c}} >= {int(minimum)}"
    held = sa.Numeric(20, 6)
    said = _info(label, uses, former, check=check, exact=True, least=minimum)
    return mapped_column(held, info=said)


def percentage(
    label: str,
    *,
    minimum: int | None = 0,
    maximum: int | None = 100,
    uses: Use | None = None,
    former: Sequence[str] = (),
) -> Any:
    """Per hundred (15 is 15 percent), exact to four decimals, never a float."""
    bounds = [
        f"{{c}} {sign} {int(bound)}"
        for sign, bound in ((">=", minimum), ("<=", maximum))
        if bound is not None
    ]
    held = sa.Numeric(9, 4)
    check = " AND ".join(bounds)
    said = _info(
        label, uses, former, check=check, exact=True, least=minimum, most=maximum
    )
    return mapped_column(held, info=said)


def day(
    label: str,
    *,
    uses: Use | None = None,
    former: Sequence[str] = (),
    ends: bool = False,
) -> Any:
    """A calendar date. ``ends``: the day the record stopped being there; one
    that has it stays readable and is not offered for a new choice."""
    return mapped_column(sa.Date(), info=_info(label, uses, former, ends=ends))


def moment(label: str, *, uses: Use | None = None, former: Sequence[str] = ()) -> Any:
    """A point in time, always with its zone."""
    held = sa.DateTime(timezone=True)
    return mapped_column(held, info=_info(label, uses, former, zoned=True))


def field_of(column: Any) -> _Field | None:
    """What the definition says of a column; ``None``: said nowhere."""
    said = column.info.get(_FIELD)
    return said if isinstance(said, _Field) else None


def checks_of(table: sa.Table) -> dict[str, str]:
    """``column name -> SQL`` of the rule each field helper gives its column."""
    out = {}
    for column in table.columns:
        said = column.info.get(_FIELD)
        if said is None:
            continue
        if said.choices:
            listed = ", ".join("'" + v.replace("'", "''") + "'" for v in said.choices)
            out[column.name] = f"{column.name} IN ({listed})"
        elif said.currency:
            out[column.name] = f"{column.name} IS NULL OR {said.currency} IS NOT NULL"
        elif said.check:
            out[column.name] = said.check.format(c=column.name)
    return out


def _guard_steps(table: sa.Table) -> None:
    """A kind with steps changes its status by them, with or without history."""
    from dotmac_kernel.audit_record import guard_steps  # it stands on this module

    guard_steps(table)


def _guard(cls: type, table: sa.Table) -> None:
    """Refuse a float for an exact figure, a time without a zone, and an amount
    whose currency field is not one."""
    for column in table.columns:
        said = column.info.get(_FIELD)
        if said is None:
            continue
        if said.currency:
            named = table.columns.get(said.currency)
            target = None if named is None else named.info.get(_FIELD)
            if target is None or not target.is_currency:
                raise KindError(
                    f"{table.name}.{column.name}: {said.currency!r} is no currency "
                    "field"
                )
        if said.form == "phone":
            phone_numbers.watch(cls, column.key)
        if said.secret:
            kind = cls.__kind__  # type: ignore[attr-defined]
            if kind.numbered or kind.extends:
                raise KindError(
                    f"{table.name}.{column.name}: a secret is on a record with a "
                    "page of its own, not on a line or a block"
                )
            when = table.columns.get(said.changed)
            stamp = None if when is None else when.info.get(_FIELD)
            if not column.name.endswith(SECRET_SUFFIX):
                raise KindError(
                    f"{table.name}.{column.name}: a secret's name ends in "
                    f"{SECRET_SUFFIX}"
                )
            if looks_sensitive(said.changed):
                # read by name as a secret or as personal data: it couldn't be listed
                raise KindError(
                    f"{table.name}.{said.changed}: name the changed field without "
                    "a word for a secret"
                )
            if stamp is None or not stamp.zoned:
                raise KindError(
                    f"{table.name}.{column.name}: {said.changed!r} is no moment field"
                )
        if said.form:
            event.listen(
                getattr(cls, column.key), "set", _cleaning(said.form), retval=True
            )
        if said.exact or said.zoned:
            event.listen(
                getattr(cls, column.key), "set", _refuse_float if said.exact else _zone
            )


def _check_musts(declared: Kind, table: sa.Table) -> None:
    """What a need names exists and can be filled. What is in another kind is
    checked at start (:func:`check_kinds`); a name that is no column is a column
    worked out for the list, checked where that list is made."""
    actions = {item.code: item for item in declared.record_actions}
    filled_by_action = {
        name
        for item in actions.values()
        for name in (*item.own_sets, *(asked for asked, _ in item.ask))
    }
    for need in declared.must:
        where = f"{declared.code}: must({', '.join(need.names)})"
        # "file" is a known moment, unless the kind has an action of that name
        if FILE in need.at and FILE not in actions:
            column = table.columns.get(need.names[0])
            said = None if column is None else column.info.get(_FIELD)
            if (
                need.at != (FILE,)
                or len(need.names) != 1
                or need.counts
                or need.when
                or need.least != 1
            ):
                raise KindError(f'{where}: at="file" is one field, with nothing else')
            if not (said and said.uses and said.uses & Use.CREATE):
                raise KindError(f"{where}: no create form fills what a file gives")
            continue
        if unknown := [a for a in need.at if "." not in a and a not in actions]:
            raise KindError(f"{where}: no action {unknown}")
        for field, test, value in need.when:
            _check_condition(where, table, field, test, value)
        if need.counts:
            continue
        for name in need.names:
            column = table.columns.get(name)
            if column is None:
                if not need.at:
                    raise KindError(f"{where}: no field {name}")
                continue
            said = column.info.get(_FIELD)
            if said is None:
                raise KindError(f"{where}: {name} is no field of the definition")
            if isinstance(column.type, sa.Boolean):
                raise KindError(f"{where}: {name} is yes or no, which is never empty")
            on_form = said.uses and said.uses & (Use.CREATE | Use.CHANGE)
            if not (on_form or (need.at and name in filled_by_action)):
                raise KindError(f"{where}: no form or action fills {name}")
    for shown in declared.shown:
        for need in declared.must:
            if need.pair:
                for said_ in (shown.creates, shown.changes):
                    asked = set(need.names) & set(said_)
                    if asked and asked != set(need.names):
                        raise KindError(
                            f"{declared.code}: {shown.audience} is asked half of "
                            f"together({', '.join(need.names)})"
                        )
                continue
            if (
                shown.creates
                and not need.at
                and not set(need.names) & {*shown.creates, shown.account}
                and not set(need.names) & set(declared.parents)
            ):
                raise KindError(
                    f"{declared.code}: {shown.audience} makes it and isn't asked "
                    f"{', '.join(need.names)}"
                )


def _check_condition(
    where: str,
    table: sa.Table,
    field: Any,
    test: str,
    value: Any,
) -> None:
    for part in (field, value):
        if getattr(part, "is_secret", False):
            raise KindError(f"{where}: no secret setting in a condition")
    if not isinstance(field, str):
        return  # a setting
    name, _, further = field.partition(".")
    column = table.columns.get(name)
    if column is None:
        raise KindError(f"{where}: no field {name}")
    said = column.info.get(_FIELD)
    # a private field may be read: the program works it out, and who may not see
    # it is not told what it is about
    if holds_secret(column) or (said and said.secret):
        raise KindError(f"{where}: {name} is a secret")
    amount = getattr(value, "value_type", None) == "money"  # a money setting
    if further:
        if "." in further or not (said and (said.link or said.outside)):
            raise KindError(f"{where}: {field} is not one step through a link")
        if amount or isinstance(value, Money):
            raise KindError(f"{where}: an amount is compared on this record only")
    elif amount and not (said and said.currency):
        raise KindError(f"{where}: {name} is no amount")
    elif said and said.currency and test in ("is", "is_not", "greater", "less"):
        # an amount is compared in its own currency only
        if not (
            amount
            or isinstance(value, Money)
            or (isinstance(value, int) and value == 0)
        ):
            raise KindError(
                f"{where}: compare {name} with 0, with Money or a money setting"
            )


def _check_musts_across(installed: Mapping[str, Any]) -> None:
    """At start: every other record and field a definition names exists. A name
    that nothing answers to would be a need that never asks anything, so it is a
    fault. Only what is written with its module is passed over, and only where
    that module isn't installed."""
    schemas = {getattr(m, "db_schema", None) for m in installed.values()}
    for declared, cls in _KINDS.values():
        table = _table(cls)
        if installed and table.schema is not None and table.schema not in schemas:
            continue  # imported, not installed here: its neighbours may not be
        for name, _ in declared.lifecycle.open:
            if name.startswith("lines:") and name[6:] not in _KINDS:
                raise KindError(f"{declared.code}: no kind {name[6:]} to keep open")
        for action in declared.record_actions:
            for asked in action.asks:
                _check_asked(installed, f"{declared.code}.{action.code}", asked)
        for need in declared.must:
            where = f"{declared.code}: must({', '.join(need.names)})"
            for step in need.at:
                if "." not in step:
                    continue
                other = _check_asked(installed, where, step)
                if other is not None and not _links_to(other, declared.code):
                    raise KindError(f"{where}: {step} does not link here")
            for field, _, _ in need.when:
                if isinstance(field, str) and "." in field:
                    _check_read_through(installed, where, table, field)
            if need.counts:
                _check_count(installed, where, declared, need)


def _check_asked(
    installed: Mapping[str, Any], where: str, asked: str
) -> sa.Table | None:
    """``module.kind.action``: the action exists; the table of its kind. ``None``
    where the module isn't installed."""
    module, kind_code, code = asked.split(".")
    if module not in installed:
        return None
    other = _KINDS.get(kind_code)
    # "create" and "change" are every record's own
    if other is None or code not in {
        "create",
        "change",
        *(a.code for a in other[0].record_actions),
    }:
        raise KindError(f"{where}: no action {asked}")
    return _table(other[1])


def _check_read_through(
    installed: Mapping[str, Any], where: str, table: sa.Table, field: str
) -> None:
    name, _, further = field.partition(".")
    said = table.columns[name].info[_FIELD]
    if said.outside and installed and said.outside.module not in installed:
        if said.outside.module != "kernel":
            return
    found = _KINDS.get(said.link or said.outside.kind)
    if found is None:
        raise KindError(f"{where}: no kind to read {field} from")
    other = _table(found[1])
    if further not in other.columns or further in restricted_columns(other):
        raise KindError(f"{where}: no field {field} to read")


def _check_count(
    installed: Mapping[str, Any], where: str, declared: Kind, need: Must
) -> None:
    kind_code, column = counted(need.names[0])
    module = counted_in(need.names[0])
    if module and module not in installed:
        return
    if (found := _KINDS.get(kind_code)) is None:
        raise KindError(f"{where}: no kind {kind_code}")
    child = _table(found[1])
    column = column or found[0].parent
    if column not in _links_to(child, declared.code):
        raise KindError(f"{where}: {kind_code} does not link here")
    for name, _, _ in need.having:
        if name not in child.columns:
            raise KindError(f"{where}: no field {name} on {kind_code}")


def _check_worked(installed: Mapping[str, Any]) -> None:
    """At start: a name of a need that is no column is a column its kind's data
    works out; how it is read is kept here."""
    from dotmac_kernel.doctype_resource import _data_code, resource_of

    schemas = {getattr(m, "db_schema", None) for m in installed.values()}
    for declared, cls in list(_KINDS.values()):
        table = _table(cls)
        names = sorted(
            {
                name
                for need in declared.must
                if not need.counts
                for name in need.names
                if name not in table.columns
            }
        )
        if not names or (table.schema is not None and table.schema not in schemas):
            continue  # nothing worked out, or imported and not installed here
        code = _data_code(declared)
        data = next(
            (
                one
                for module in installed.values()
                for one in getattr(module, "datasets", ())
                if one.code == code
            ),
            None,
        )
        if data is None and (item := resource_of(code)) is not None:
            data = item.data
        answered = getattr(data.reader, "answered", {}) if data else {}
        if unknown := [name for name in names if name not in answered]:
            known = sorted({c.name for c in table.columns if field_of(c)} | {*answered})
            raise KindError(
                f"{declared.code}: must() names {unknown}; it may name {known}"
            )
        set_worked_out(declared.code, {n: answered[n].read for n in names})


def _links_to(table: sa.Table, code: str) -> tuple[str, ...]:
    """The columns of ``table`` that link to the kind ``code``."""
    return tuple(
        column.name
        for column in table.columns
        if (said := field_of(column))
        and code in (said.link, said.outside.kind if said.outside else "")
    )


def _check_statuses(declared: Kind, table: sa.Table) -> None:
    """The names a lifecycle uses exist on the record."""
    life = declared.lifecycle
    values = choices_of(table).get(life.column, ())
    if life.moves:
        if life.column not in table.c:
            raise KindError(f"{declared.code}: no field {life.column}")
        named = {life.start}
        for held, becomes in life.moves:
            named.update((held, *becomes))
        # a plain text field names no values to compare with
        if values and (unknown := sorted(named - set(values))):
            raise KindError(f"{declared.code}: {life.column} has no value {unknown}")
    # also without steps: a mistyped one would count no record as running (D-1910)
    if values and (unknown := sorted(set(life.running) - set(values))):
        raise KindError(f"{declared.code}: {life.column} has no value {unknown}")
    if not life.actions:
        return
    named = {life.start, *life.running, *life.may_start, *life.left_otherwise}
    if said := sorted(
        state
        for state in life.left_otherwise
        if any(
            state in item.from_states and item.to and item.to != state
            for item in life.actions
        )
    ):
        raise KindError(f"{declared.code}: a step leaves {said} already")
    for name, states in life.open:
        if name != "*" and name not in table.c and not name.startswith("lines:"):
            raise KindError(f"{declared.code}: no field {name} to keep open")
        named.update(state for state in states if state != "*")
    for item in life.actions:
        named.update(item.from_states)
        named.add(item.to or life.start)
        asked = dict(item.ask)
        if wrong := [
            name
            for name, held in item.start
            if held is TODAY
            and not isinstance(getattr(asked.get(name), "column", None), sa.Column)
            or held is TODAY
            and type(asked[name].column.type) is not sa.Date
        ]:
            raise KindError(f"{declared.code}.{item.code}: {wrong} is no day")
        if missing := [name for name in item.own_sets if name not in table.c]:
            raise KindError(f"{declared.code}.{item.code}: no field {missing}")
        if missing := [
            held
            for _, held in item.start
            if isinstance(held, str) and held not in table.c
        ]:
            raise KindError(f"{declared.code}.{item.code}: no field {missing}")
    if unknown := sorted(named - set(values)):
        raise KindError(f"{declared.code}: {life.column} has no value {unknown}")


def _keep_fixed(mapper: Any, connection: object, target: object) -> None:
    state = sa.inspect(target)
    assert state is not None
    for attribute in mapper.column_attrs:
        said = attribute.columns[0].info.get(_FIELD)
        if said is None or not said.fixed:
            continue
        changed = state.attrs[attribute.key].history
        if changed.added and list(changed.added) != list(changed.deleted):
            raise ValueError(f"{said.label} is fixed after the record is made")


def _cleaning(form: str) -> Callable[..., Any]:
    """Every write of the field, by any road, stores the cleaned form."""

    def clean(target: object, value: object, *_: object) -> object:
        if not isinstance(value, str) or not value.strip():
            return None if value == "" else value
        return CLEANERS[form](value)

    return clean


def _refuse_float(target: object, value: object, *_: object) -> None:
    if isinstance(value, float):
        raise TypeError("an exact figure is never a float; give a Decimal")


def _zone(target: object, value: object, *_: object) -> None:
    if isinstance(value, datetime) and value.utcoffset() is None:
        raise ValueError("a moment says its time zone")


# ── the kinds of this process ───────────────────────────────────────────────

_KINDS: dict[str, tuple[Kind, type[Record]]] = {}
write_rules.listen()  # what may never be changed or deleted, listed
#: Links whose target kind is not declared yet: (table, column, code).
_WAITING: list[tuple[sa.Table, str, str]] = []
#: Links of tables that already exist, checked against their keys.
_EXISTING_LINKS: list[tuple[sa.Table, str, str]] = []


def kinds_by_table() -> dict[str, tuple[Kind, type[Record]]]:
    """Every declared kind, by its table's full name."""
    return {_table(model).fullname: (kind_, model) for kind_, model in _KINDS.values()}


def kind_named(code: str) -> tuple[Kind, sa.Table] | None:
    found = _KINDS.get(code)
    return None if found is None else (found[0], _table(found[1]))


def choices_of(table: sa.Table) -> dict[str, tuple[str, ...]]:
    """The choice fields of a table: column name to its values."""
    return {
        column.name: said.choices
        for column in table.columns
        if (said := column.info.get(_FIELD)) is not None and said.choices
    }


def kind_of(table: sa.Table) -> Kind | None:
    return next((k for k, cls in _KINDS.values() if _table(cls) is table), None)


def _table(cls: type[Record]) -> sa.Table:
    table = cls.__table__
    assert isinstance(table, sa.Table)
    return table


def _declare_link(source: sa.Table, column: str, code: str) -> None:
    target = _table(_KINDS[code][1])
    # The key of a module's block is the record's own id; its index is the
    # table's key.
    block = column == "id"
    said = source.c[column].info.get(_FIELD)
    outside = block or (said is not None and said.outside is not None)
    if target.schema != source.schema and not outside:
        raise KindError(
            f"{source.name}.{column}: a database key to another module's kind "
            f"({code}) is not supported yet"
        )
    source.append_constraint(
        sa.ForeignKeyConstraint(
            ["tenant_id", column],
            [target.c.tenant_id, target.c.id],
            name=f"fk_{source.name}_{column}",
            ondelete="RESTRICT",
        )
    )
    if not block:
        sa.Index(f"ix_{source.name}_{column}", source.c.tenant_id, source.c[column])


def seen_through(table: sa.Table) -> tuple[tuple[str, str], ...]:
    """The records a row of ``table`` is seen through: ``(column, kind code)``.
    Empty for a table everyone with the right sees."""
    found = kind_of(table)
    if found is None:
        return ()
    out = [("id", found.extends.kind)] if found.extends else []
    outside = outside_links_of(table)
    for name in found.parents:
        code = (
            outside[name].kind if name in outside else table.c[name].info[_FIELD].link
        )
        out.append((name, code))
    return tuple(out)


def children_of(code: str) -> tuple[tuple[str, sa.Table, str], ...]:
    """What is part of a record of kind ``code``: ``(kind code, table, column)``
    for its lines, its links with details and the blocks of fields other modules
    add, the column being the one that names the record."""
    found: list[tuple[str, sa.Table, str]] = []
    for child, (declared, cls) in _KINDS.items():
        table = _table(cls)
        if declared.extends is not None and declared.extends.kind == code:
            found.append((child, table, "id"))
        for column in declared.parents:
            said = table.c[column].info.get(_FIELD)
            if said is not None and said.link == code:
                found.append((child, table, column))
    return tuple(sorted(found, key=lambda item: (item[0], item[2])))


def seen_through_named(name: str) -> tuple[tuple[str, str], ...]:
    """:func:`seen_through` for a table known by its full name."""
    for _, cls in _KINDS.values():
        if _table(cls).fullname == name:
            return seen_through(_table(cls))
    return ()


#: Kinds of a module that holds staff's pay.
_STAFF_MONEY: set[str] = set()


def never_outward(code: str) -> bool:
    """Whether records of the kind ``code`` are marked ``never_out``, or hold
    pay or bank details of staff (by their own mark or their module's). Such a
    kind is offered to no outgoing message to another system, no automation and
    no AI."""
    found = _KINDS.get(code)
    if found is None or found[0].staff_money or code in _STAFF_MONEY:
        return True
    return bool(found[0].never_out)


def _mark_staff_money(modules: Sequence[Any]) -> None:
    for module in modules:
        if not getattr(module, "holds_staff_money", False):
            continue
        schema = f"mod_{module.short_code}"
        _STAFF_MONEY.update(
            code for code, (_, cls) in _KINDS.items() if _table(cls).schema == schema
        )


def check_kinds(modules: Sequence[Any] = ()) -> None:
    """At start: every link names a declared kind, no record is seen through
    itself, and a key into another module is into the module it names, which the
    module declares it depends on. ``modules`` are the installed manifests."""
    if _WAITING:
        named = sorted(f"{t.name}.{c} -> {code}" for t, c, code in _WAITING)
        raise KindError(f"links that name no kind: {', '.join(named)}")
    _check_circles()
    _check_musts_across({m.code: m for m in modules})
    _mark_staff_money(modules)
    for table, column, code in _EXISTING_LINKS:
        target = _KINDS.get(code)
        if target is None:
            raise KindError(f"{table.name}.{column} -> {code}: no kind has that name")
        if not any(
            column in key.column_keys
            and all(
                item.target_fullname.startswith(f"{_table(target[1]).fullname}.")
                for item in key.elements
            )
            for key in table.foreign_key_constraints
        ):
            raise KindError(f"{table.name}.{column}: the table has no key to {code}")
    if not modules:
        return
    installed = {m.code: m for m in modules}
    by_schema = {m.db_schema: m for m in modules if m.db_schema}
    _check_worked(installed)
    _check_optional(installed, by_schema)
    _check_named(installed)
    for found, cls in _KINDS.values():
        table = _table(cls)
        source = by_schema.get(table.schema)
        if table.schema is not None and source is None:
            continue  # imported, not installed here
        leaving = [
            (f, said.module, said.kind) for f, said in outside_links_of(table).items()
        ]
        if found.extends:
            leaving.append(("id", found.extends.module, found.extends.kind))
        for column, module, code in leaving:
            where = f"{found.code}.{column}"
            if module != "kernel" and module not in installed:
                raise KindError(f"{where}: module {module!r} is not installed")
            schema = None if module == "kernel" else installed[module].db_schema
            if _table(_KINDS[code][1]).schema != schema:
                raise KindError(f"{where}: {code!r} is not a kind of {module!r}")
            if (
                source is not None
                and module not in ("kernel", source.code)
                and module not in source.dependencies
            ):
                raise KindError(
                    f"{where}: {source.code!r} does not depend on {module!r}; a link "
                    "between such modules belongs to the application"
                )


def naming_table(of: str) -> sa.Table | None:
    """The table of a ``named_by`` row, where its module is running."""
    module, _, code = of.partition(".")
    found = kind_named(code)
    if found is None:
        return None
    try:
        if module != "kernel" and module not in loaded_modules().codes:
            return None
    except ContributionError:  # nothing composed: a test of the definition
        pass
    return found[1]


def _check_named(installed: Mapping[str, Any]) -> None:
    """Where the module of a ``named_by`` row is installed: the row names what
    it says it names, an account, and it can end."""
    for found, cls in _KINDS.values():
        for said in found.shown:
            if said.through is None:
                continue
            where = f"{found.code}: shown to {said.audience}"
            _check_row(installed, said.through, _table(cls), found.code, where)


def _points_at(table: sa.Table, column: str) -> str:
    """The kind a column is declared to link; empty for any other column."""
    held = field_of(table.c[column])
    if held is None:
        return ""
    if held.outside:
        return str(held.outside.kind)
    return str(held.link or held.of.rpartition(".")[2] or "")


def _is_account(code: str) -> bool:
    """A party, or a kind that some audience sees as its own record."""
    found = _KINDS.get(code)
    return code == "party" or (
        found is not None and any(s.account == "id" for s in found[0].shown)
    )


def _check_row(
    installed: Mapping[str, Any],
    through: NamedBy,
    outer: sa.Table,
    outer_code: str,
    where: str,
) -> None:
    where = f"{where} through {through.of}"
    if through.column not in outer.c:
        raise KindError(f"{where}: no column {through.column!r} to match")
    module, _, code = through.of.partition(".")
    if module != "kernel" and module not in installed:
        return  # nothing is seen
    target = kind_named(code)
    schema = None if module == "kernel" else installed[module].db_schema
    if target is None or target[1].schema != schema:
        raise KindError(f"{where}: {code!r} is not a kind of {module!r}")
    table = target[1]
    names = [through.record, "tenant_id"]
    names += [through.account] if through.account else []
    names += [name for name, _ in through.while_]
    if missing := sorted(set(names) - set(table.c.keys())):
        raise KindError(f"{where}: the row has no {missing}")

    def kept_as_text(side: sa.Table, column: str) -> bool:
        return through.as_text and isinstance(side.c[column].type, sa.String)

    if through.column == "id":  # the row names the record
        matched = _points_at(table, through.record) == outer_code
        matched = matched or kept_as_text(table, through.record)
    elif through.record == "id":  # the record names the row
        matched = _points_at(outer, through.column) == code
        matched = matched or kept_as_text(outer, through.column)
    else:  # both name the same thing
        same = _points_at(outer, through.column)
        matched = bool(same) and _points_at(table, through.record) == same
    if not matched:
        raise KindError(
            f"{where}: {through.column!r} and {through.record!r} are no declared "
            "link between the two"
        )
    if through.account and not (through.account == "id" and _is_account(code)):
        account = _points_at(table, through.account)
        if not (account and _is_account(account)):
            raise KindError(f"{where}: {through.account!r} is no link to an account")
    for name, values in through.while_:
        held: tuple[object, ...] = choices_of(table).get(name) or ()
        if isinstance(table.c[name].type, sa.Boolean):
            held = (True, False)
        if not held or set(values) - set(held) or not set(held) - set(values):
            raise KindError(
                f"{where}: {name!r} is a choice or yes/no, with one value or more "
                "that ends the row"
            )
    if through.held_by is not None:
        _check_row(installed, through.held_by, table, code, where)


def _check_optional(installed: Mapping[str, Any], by_schema: Mapping[str, Any]) -> None:
    """``of=`` names a module the source works with or needs; where it is on,
    the kind is one of its own."""
    _USED_BY.clear()
    for found, cls in _KINDS.values():
        table = _table(cls)
        source = by_schema.get(table.schema or "")
        if source is None:
            continue
        for column, (of, kept) in optional_references(table).items():
            where = f"{found.code}.{column}"
            module, code = of.split(".")
            reached = (source.code, *source.dependencies, *source.works_with)
            if module not in reached:
                raise KindError(
                    f"{where}: {source.code!r} neither works with nor needs {module!r}"
                )
            if kept and kept not in table.c:
                raise KindError(f"{where}: no column {kept!r} keeps the name")
            if not table.c[column].nullable:
                raise KindError(f"{where}: an optional reference may be empty")
            if module not in installed:
                continue
            target = _KINDS.get(code)
            # a kind over a table the kernel holds (party) is in no module's schema
            held = (installed[module].db_schema, None)
            if target is None or _table(target[1]).schema not in held:
                said = field_of(table.c[column])
                if said is not None and said.of_variant:
                    continue  # this composition of the module has no such kind
                raise KindError(f"{where}: {module!r} has no kind {code!r}")
            _USED_BY.setdefault(_table(target[1]).fullname, []).append((table, column))


def _check_circles() -> None:
    done: set[str] = set()

    def walk(code: str, path: tuple[str, ...]) -> None:
        if code in path:
            raise KindError(f"records seen through themselves: {', '.join(path)}")
        if code in done or code not in _KINDS:
            return
        for _, parent in seen_through(_table(_KINDS[code][1])):
            walk(parent, (*path, code))
        done.add(code)

    for code in _KINDS:
        walk(code, ())


def _check_ends(declared: Kind, table: sa.Table) -> None:
    ends = declared.ends
    if not isinstance(ends, str) or ends in ("", BIN):
        return
    column = table.columns.get(ends)
    if column is None or not isinstance(
        column.type, sa.Boolean | sa.Date | sa.DateTime
    ):
        raise KindError(f"{declared.code}: ends={ends!r} is no yes-or-no or date field")


def not_yet_ended(column: Any) -> Any:
    """No day or moment of the end is set, or it is still to come: later than
    the company's today (the end day itself counts as ended), or than now. The
    data object fills the two parameters each time it is asked."""
    if isinstance(column.type, sa.DateTime):
        ahead = column > sa.bindparam("dotmac_now", type_=column.type)
    else:
        ahead = column > sa.bindparam("dotmac_today", type_=sa.Date())
    return sa.or_(column.is_(None), ahead)


#: Tables retired by a status word: full name to (column, the word).
_RETIRED_WORDS: dict[str, tuple[str, str]] = {}


def retired_by_word(table: sa.Table, column: str, word: str) -> None:
    _RETIRED_WORDS[table.fullname] = (column, word)


def _ends_by(
    table: sa.Table, declared: Kind
) -> tuple[tuple[str, str] | None, str | None]:
    """What says a record of the kind is retired: (the status column and its
    word, the ``ends`` field). The one answer both the choice lists and a write
    are held to."""
    name = declared.ends
    if not isinstance(name, str) or name in ("", BIN):
        name = None
    return _RETIRED_WORDS.get(table.fullname), name


def retired_name(
    db: Any, tenant_id: Any, table: sa.Table, record_id: Any, now: Any
) -> str | None:
    """The name of the record when it is retired or ended, else None. What is
    asked wherever a record is newly chosen; what already points at it is never
    asked again."""
    found = kinds_by_table().get(table.fullname)
    if found is None or "tenant_id" not in table.c:
        return None
    declared = found[0]
    by_word, name = _ends_by(table, declared)
    ended: list[Any] = []
    if by_word is not None:
        ended.append(table.c[by_word[0]] == by_word[1])
    if name is not None:
        held = table.c[name]
        if isinstance(held.type, sa.Boolean):
            ended.append(held.is_(False))
        elif isinstance(held.type, sa.DateTime):
            ended.append(held <= now)
        else:
            ended.append(held <= company_day(db, tenant_id, now))
    if not ended:
        return None
    title = table.c.get(declared.title, table.c.id)
    row = db.execute(
        sa.select(title).where(
            table.c.tenant_id == tenant_id,
            table.c.id == record_id,
            sa.or_(*ended),
        )
    ).first()
    return None if row is None else str(row[0])


def offered_when(model: Any, declared: Kind) -> list[Any]:
    """What a record of the kind must still be to be chosen anew: not retired by
    its word, and where its ending is a field, the yes-or-no still yes or
    :func:`not_yet_ended`. What already points at an ended record stays."""
    by_word, name = _ends_by(model.__table__, declared)
    wanted: list[Any] = []
    if by_word is not None:
        wanted.append(getattr(model, by_word[0]).is_distinct_from(by_word[1]))
    if name is not None:
        held = getattr(model, name)
        if isinstance(model.__table__.c[name].type, sa.Boolean):
            wanted.append(held.is_(True))
        else:
            wanted.append(not_yet_ended(held))
    return wanted


def _check_parents(declared: Kind, table: sa.Table, *, exists: bool = False) -> None:
    links = outside_links_of(table)
    for name in declared.parents:
        column = table.columns.get(name)
        said = None if column is None else column.info.get(_FIELD)
        if said is None or not (said.link or name in links):
            raise KindError(f"{declared.code}: parent {name!r} is no link")
        if (links[name].kind if name in links else said.link) == declared.code:
            raise KindError(f"{declared.code}: {name!r} cannot be a parent of itself")
    if declared.other_end:
        column = table.columns.get(declared.other_end)
        said = None if column is None else column.info.get(_FIELD)
        if said is None or not (said.link or declared.other_end in links):
            raise KindError(f"{declared.code}: {declared.other_end!r} is no link")
    if declared.parent and not declared.also and table.c[declared.parent].nullable:
        raise KindError(f"{declared.code}: {declared.parent!r} must always be filled")
    if declared.numbered:
        line = table.columns.get(declared.line)
        if line is None or line.nullable or not isinstance(line.type, sa.Integer):
            raise KindError(
                f"{declared.code}: numbered lines need {declared.line} = whole(...)"
            )
        wanted = {declared.parent, declared.line}
        if exists:
            held = [
                {c.name for c in item.columns} - {"tenant_id"}
                for item in (*table.constraints, *table.indexes)
                if isinstance(item, sa.UniqueConstraint)
                or (isinstance(item, sa.Index) and item.unique)
            ]
            if wanted not in held:
                raise KindError(f"{declared.code}: no unique rule numbers its lines")
            return
        table.append_constraint(
            sa.UniqueConstraint(
                table.c.tenant_id,
                table.c[declared.parent],
                line,
                name=f"uq_{table.name}_line",
            )
        )


#: Records that are defined and have no list, form, API or search until somebody
#: has reviewed what those would show.
_UNLISTED: dict[sa.Table, str] = {}


def unlisted(model: type, why: str) -> None:
    """Refuse a list of ``model``'s records (`doctype_resource.resource`)."""
    _UNLISTED[cast(sa.Table, getattr(model, "__table__"))] = why  # noqa: B009


def refuse_unlisted(table: sa.Table) -> None:
    if why := _UNLISTED.get(table):
        raise KindError(f"{table.name}: no list, form or API until reviewed: {why}")


def kind_permissions() -> tuple[PermissionSpec, ...]:
    """The rights the declared kinds of the host schema own, and the kernel's
    own right to set keeping times."""
    out: dict[str, PermissionSpec] = {
        "keeping.times.set": PermissionSpec(
            "keeping.times.set",
            "Set keeping times",
            default_roles=("admin",),
            sensitive=True,
        )
    }
    for found, cls in _KINDS.values():
        if _table(cls).schema is None:
            roles = ("admin", STAFF_ROLE) if found.staff_reads else ("admin",)
            out[found.read] = PermissionSpec(found.read, f"See {found.name}", roles)
            out[found.change] = PermissionSpec(found.change, f"Change {found.name}")
    return tuple(out.values())


def forget(cls: type[Record]) -> None:
    """Take a kind out again. For tests that declare their own."""
    table = _table(cls)
    for code, (_, declared) in list(_KINDS.items()):
        if declared is cls:
            del _KINDS[code]
    _WAITING[:] = [item for item in _WAITING if item[0] is not table]
    _EXISTING_LINKS[:] = [i for i in _EXISTING_LINKS if i[0] is not table]
    cls.metadata.remove(table)


def _check_lasting(cls: type, declared: Kind) -> None:
    taken = {
        name for found, _ in _KINDS.values() for name in (found.code, *found.former)
    }
    if clash := sorted(taken & {declared.code, *declared.former}):
        raise KindError(f"{cls.__name__}: the name {clash[0]!r} is already taken")


#: The ``__x__`` values a record class may hold: the ones Python, SQLAlchemy or
#: the kernel read. Any other is a declaration that does nothing.
_READ_DUNDERS: Final = frozenset(
    {
        "__abstract__",
        "__annotations__",
        "__annotations_cache__",
        "__classcell__",
        "__dict__",
        "__doc__",
        "__firstlineno__",
        "__hash__",
        "__kind__",
        "__mapper__",
        "__mapper_args__",
        "__module__",
        "__orig_bases__",
        "__parameters__",
        "__qualname__",
        "__slots__",
        "__static_attributes__",
        "__table__",
        "__table_args__",
        "__tablename__",
        "__weakref__",
    }
)


def _check_unread(cls: type) -> None:
    """Refuses a ``__x__`` value on the class or a mixin of it that nothing
    reads, such as what a person sees written beside the kind, not in it."""
    for owner in cls.__mro__:
        if owner in Record.__mro__:
            continue
        for name, value in vars(owner).items():
            if not (name.startswith("__") and name.endswith("__")):
                continue
            if name in _READ_DUNDERS or inspect.isroutine(value):
                continue
            if isinstance(value, property):
                continue
            raise KindError(
                f"{owner.__name__}.{name}: nothing reads it; say it in the kind"
            )


def _check_names(cls: type, declared: Kind) -> None:
    _check_lasting(cls, declared)
    seen: set[str] = set()
    for attribute, value in vars(cls).items():
        if not isinstance(value, MappedColumn):
            continue
        said = value.column.info.get(_FIELD)
        for name in (attribute, *(said.former if said else ())):
            if name in seen:
                raise KindError(f"{declared.code}: the field name {name!r} is taken")
            seen.add(name)


def _same_type(held: Any, said: Any) -> bool:
    """Whether a declared field reads the column as the database holds it."""
    if isinstance(said, sa.Enum):
        if isinstance(held, sa.Enum):
            return set(held.enums) == set(said.enums)
        # A choice may sit on a text column wide enough for every value; the
        # module's revision adds the check (`migrations.choice_checks`).
        widest = max(map(len, said.enums))
        return isinstance(held, sa.String) and (held.length or widest) >= widest
    if isinstance(held, sa.Enum):
        return False
    for family in (sa.Boolean, sa.Integer, sa.Numeric, sa.Date, sa.Uuid):
        if isinstance(said, family):
            return isinstance(held, family)
    if isinstance(said, sa.DateTime):
        return isinstance(held, sa.DateTime) and held.timezone == said.timezone
    if isinstance(said, sa.JSON):
        return isinstance(held, sa.JSON)
    return isinstance(held, sa.String) and held.length == said.length


def existing(
    model: type[_Described],
    declared: Kind,
    *,
    forms: bool = False,
    private: Sequence[str] = (),
    **fields: Any,
) -> type[_Described]:
    """The definition of a table that already exists, said beside its model:
    ``fields`` are column name to the same helper a new record uses. Nothing is
    added to the table and nothing is drafted; what differs from it is refused.

    ``forms``: forms, the API and imports may make and change its records. Leave
    it off for a table whose module has commands of its own.

    ``private``: columns of the table that are in no list, form, import, export,
    API or search, and whose values the history withholds.
    """
    table = cast(sa.Table, getattr(model, "__table__"))  # noqa: B009
    where = declared.code
    _check_unread(model)
    _check_lasting(model, declared)  # type: ignore[arg-type]
    if list(table.primary_key.columns.keys()) != ["id"] or "tenant_id" not in table.c:
        raise KindError(f"{where}: {table.name} needs the key id and a tenant_id")
    if kind_of(table) is not None:
        raise KindError(f"{where}: {table.name} already has an owner")
    if declared.no_circle or declared.extends:
        raise KindError(f"{where}: a guard or block is not added to an existing table")
    named = {declared.title, declared.lifecycle.column, *fields}
    for step in declared.lifecycle.actions:
        named.update(step.own_sets)
    for name in private:
        if name not in table.c or name in ("id", "tenant_id") or name in named:
            raise KindError(f"{where}: {name!r} can't be private: missing or in use")
    held_private = declaration_of(table)
    withheld = {*private, *declared.unrecorded}
    if held_private is not None and withheld - held_private.private:
        raise KindError(
            f"{where}: declare {sorted(withheld)} private where it is audited"
        )
    said: dict[str, _Field] = {}
    for name, made in fields.items():
        column = table.columns.get(name)
        if column is None or name != column.key or not hasattr(model, name):
            raise KindError(f"{where}: {table.name} has no column {name!r}")
        found = made.column.info[_FIELD]
        if found.secret:
            if not isinstance(column.type, Secret):
                # the model says Secret(); `seal_column` is its upgrade step
                raise KindError(f"{where}.{name}: the model's column is not a Secret")
            said[name] = found
            continue
        if found.outside:
            found_code = found.outside.kind
        else:
            found_code = found.link or ""
        if not found_code and not _same_type(column.type, made.column.type):
            raise KindError(f"{where}.{name}: the column holds {column.type}")
        if found_code and not isinstance(column.type, sa.Uuid):
            raise KindError(f"{where}.{name}: a link is a uuid column")
        if found.switches and column.nullable:
            raise KindError(f"{where}.{name}: a switch is never empty")
        if found_code == where and forms and found.uses and found.uses & Use.CHANGE:
            raise KindError(f"{where}.{name}: no guard refuses a circle; fix it")
        said[name] = found
    for name, found in said.items():
        table.c[name].info[_FIELD] = found
        for key in (NUMBER_RULE, "dotmac_number_taken", HELP):
            if (numbering := fields[name].column.info.get(key)) is not None:
                table.c[name].info[key] = numbering
    try:
        _check_parents(declared, table, exists=True)
        _check_ends(declared, table)
        _check_statuses(declared, table)
        for name, found in said.items():
            table.c[name].info[_FIELD] = found
        _check_restricted(declared, table)
        _check_musts(declared, table)
        if held_private is not None and set(restricted_columns(table)) - set(
            held_private.private
        ):
            raise KindError(f"{where}: a field with a right is private where audited")
    except KindError:
        for name in said:
            del table.c[name].info[_FIELD]
        raise
    for name, found in said.items():
        target = found.outside.kind if found.outside else found.link
        if target:
            _EXISTING_LINKS.append((table, name, target))
    held = rules_of(table)
    table.info[_RULES] = TableRules(
        tenant_rows=True if held is None else held.tenant_rows,
        drafted=False,
        forms=forms,
    )
    model.__kind__ = declared  # type: ignore[attr-defined]
    _KINDS[declared.code] = (declared, model)  # type: ignore[assignment]
    _guard_steps(table)
    for item in [w for w in _WAITING if w[2] in _KINDS]:
        _declare_link(*item)
        _WAITING.remove(item)
    _guard(model, table)  # type: ignore[arg-type]
    if any(f.fixed for f in said.values()):
        event.listen(model, "before_update", _keep_fixed)
    if held_private is None:
        sealed = (name for name, found in said.items() if found.secret)
        guarded = restricted_columns(table)
        audited(private=(*withheld, *sealed, *guarded))(model)  # type: ignore[type-var]
    return model


class Record(Base, TimestampMixin):
    """One record of a kind: ``id``, ``tenant_id``, unique together."""

    __abstract__ = True
    __kind__: ClassVar[Kind]

    id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(
        sa.Uuid(),
        sa.ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"),
        nullable=False,
    )

    def __init_subclass__(cls, **kwargs: Any) -> None:
        if vars(cls).get("__abstract__"):
            super().__init_subclass__(**kwargs)
            return
        declared = vars(cls).get("__kind__")
        if not isinstance(declared, Kind):
            raise KindError(f"{cls.__name__}: a Record says its __kind__")
        _check_unread(cls)
        _check_names(cls, declared)
        if any(
            _table(other).name == vars(cls).get("__tablename__")
            for _, other in _KINDS.values()
        ):
            raise KindError(
                f"{cls.__name__}: {vars(cls)['__tablename__']} already has an owner"
            )
        super().__init_subclass__(**kwargs)
        table = _table(cls)
        if missing := [n for n in declared.no_circle if n not in table.c]:
            raise KindError(f"{declared.code}: no_circle names no column {missing}")
        for constraint in table.foreign_key_constraints:
            if constraint.column_keys == ["tenant_id"]:
                constraint.name = f"fk_{table.name}_tenant"
        table.append_constraint(
            sa.UniqueConstraint(
                table.c.tenant_id, table.c.id, name=f"uq_{table.name}_tenant_id_id"
            )
        )
        for column in list(table.columns):
            said = column.info.get(_FIELD)
            if said is None:
                continue
            if rule := checks_of(table).get(column.name):
                table.append_constraint(
                    sa.CheckConstraint(
                        column.in_(said.choices) if said.choices else sa.text(rule),
                        name=f"ck_{table.name}_{column.name}",
                    )
                )
            if said.link:
                _WAITING.append((table, column.name, said.link))
            if said.outside:
                _WAITING.append((table, column.name, said.outside.kind))
        _check_parents(declared, table)
        _check_ends(declared, table)
        if declared.extends:
            _WAITING.append((table, "id", declared.extends.kind))
        table.info[_RULES] = TableRules(no_circle=declared.no_circle)
        _KINDS[declared.code] = (declared, cls)
        for item in [w for w in _WAITING if w[2] in _KINDS]:
            _declare_link(*item)
            _WAITING.remove(item)
        _check_statuses(declared, table)
        _check_restricted(declared, table)
        _check_musts(declared, table)
        _guard(cls, table)
        _guard_steps(table)
        if any(c.info.get(_FIELD) and c.info[_FIELD].fixed for c in table.columns):
            event.listen(cls, "before_update", _keep_fixed)
        sealed = [c for c in table.columns if isinstance(c.type, Secret)]
        audited(
            private=(
                *(c.name for c in sealed),
                *declared.unrecorded,
                *restricted_columns(table),
            )
        )(cls)
