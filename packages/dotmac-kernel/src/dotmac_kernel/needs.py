"""What is needed, said once for every road."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa

from dotmac_kernel.conditions import OPERATORS, holds, text_of
from dotmac_kernel.exceptions import ConflictError


@dataclass(frozen=True, slots=True)
class Must:
    """One need of a kind, beyond what the database holds. See :func:`must`."""

    names: tuple[str, ...]
    at: tuple[str, ...] = ()
    when: tuple[tuple[Any, str, Any], ...] = ()
    least: int = 1
    most: int | None = None
    having: tuple[tuple[str, str, Any], ...] = ()
    says: str = ""
    #: The module's own check refuses it on every road; said here so that a
    #: person sees it before pressing. The framework refuses nothing for it.
    checked_in_code: bool = False
    #: All of ``names`` are given, or none of them.
    pair: bool = False

    @property
    def counts(self) -> bool:
        """It counts records that point here."""
        return any(is_count(name) for name in self.names)


def is_count(name: str) -> bool:
    """``"lines:<kind>"`` or ``"<kind>.<link column>"``."""
    return ":" in name or "." in name


def must(
    *names: str,
    at: str | Sequence[str] = (),
    when: Sequence[tuple[Any, str, Any]] = (),
    least: int = 1,
    most: int | None = None,
    having: Sequence[tuple[str, str, Any]] = (),
    says: str = "",
    checked_in_code: bool = False,
) -> Must:
    """What is needed. One name: that field. Several: at least one of them.
    ``"lines:<kind>"`` or ``"<kind>.<link column>"``: records that point here.

    ``at``: the actions that ask it; none: when made and when changed. An action
    of another record that links here is ``"<module>.<kind>.<action>"``.
    ``at="file"``, alone and about one field: a file that brings the record must
    give it, and no other road asks (where the kind has an action "file", it
    means that action).
    ``when``: tests that all hold, ``(field, test, value)``; a field is a column,
    one step through a link (``"customer_id.category"``) or a setting. One that
    can't be read counts as asked. ``least``, ``most`` and ``having`` are for
    counts only; ``says`` replaces the worked-out sentence.

    ``checked_in_code``: compulsory, and already refused by the module's own
    code on every road. It is shown (box, preview, "Still missing") and never
    judged to refuse, so the need lives in one place."""
    at = (at,) if isinstance(at, str) else tuple(at)
    where = f"must({', '.join(names)})"
    if not names or not all(names):
        raise ValueError("must() names a field or what is counted")
    counts = [is_count(name) for name in names]
    if any(counts):
        if len(names) > 1:
            raise ValueError(f"{where}: one thing is counted at a time")
        if not at:
            raise ValueError(f"{where}: a count names the action that asks it")
        if least < 0 or (most is not None and most < max(least, 0)):
            raise ValueError(f"{where}: least and most don't fit")
    elif least != 1 or most is not None or having:
        raise ValueError(f"{where}: least, most and having are for counts")
    for _, test, _value in (*when, *having):
        if test not in OPERATORS:
            raise ValueError(f"{where}: {test!r} is no test")
    return Must(
        names,
        at,
        tuple(when),
        least,
        most,
        tuple(having),
        says.strip(),
        checked_in_code,
    )


#: The moment a need names that is no action: a record coming from a file.
FILE = "file"


def file_fields(declared: Any) -> tuple[str, ...]:
    """The fields a file must give: ``must(name, at="file")``."""
    if any(action.code == FILE for action in declared.record_actions):
        return ()
    return tuple(need.names[0] for need in declared.must if need.at == (FILE,))


def together(
    *names: str,
    at: str | Sequence[str] = (),
    when: Sequence[tuple[Any, str, Any]] = (),
    says: str = "",
    checked_in_code: bool = False,
) -> Must:
    """Fields that go together: all of them are given, or none. A rule about
    them as a pair, not a need of either; judged wherever a need is."""
    made = must(*names, at=at, when=when, says=says, checked_in_code=checked_in_code)
    if made.counts or len(set(names)) < 2:
        raise ValueError(f"together({', '.join(names)}) names two or more fields")
    return replace(made, pair=True)


def counted(name: str) -> tuple[str, str]:
    """``(kind, link column)`` of a count; no column: the kind's parent link."""
    if ":" in name:
        return name.partition(":")[2].rpartition(".")[2], ""
    parts = name.split(".")
    return parts[-2], parts[-1]


def counted_in(name: str) -> str:
    """The module a count is written with (``"lines:module.kind"``,
    ``"module.kind.column"``); empty where none is."""
    if ":" in name:
        return name.partition(":")[2].rpartition(".")[0]
    parts = name.split(".")
    return parts[0] if len(parts) == 3 else ""


def blank(value: object) -> bool:
    """Nothing was given: none, only spaces, or an empty list. 0, No and 0.00
    are values."""
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return isinstance(value, list | tuple | set | frozenset | dict) and not value


def blank_texts(
    table: sa.Table, values: Mapping[str, Any], row: Any = None
) -> tuple[str, ...]:
    """The texts of ``values`` the table needs and that hold only spaces or
    nothing. A column with a first value may be empty, except that a change
    doesn't empty one its owner keeps filled (``text(kept_filled=True)``). On a
    change, what was left as it was is not judged, so an old record stays
    usable."""
    from dotmac_kernel.doctype import field_of

    found = []
    for name, value in values.items():
        column = table.columns.get(name)
        if (
            column is None
            or not isinstance(column.type, sa.String)
            or column.nullable
            or (
                (column.default is not None or column.server_default is not None)
                and not (
                    row is not None
                    and (said := field_of(column)) is not None
                    and said.kept_filled
                )
            )
            or not isinstance(value, str)
            or not blank(value)
            or (row is not None and getattr(row, name) == value)
        ):
            continue
        found.append(name)
    return tuple(found)


# ── what is missing ─────────────────────────────────────────────────────────
# The definitions are read when asked, not when imported: they import this.


@dataclass(frozen=True, slots=True)
class Missing:
    """One need that isn't met. It names fields by their labels, never a value."""

    names: tuple[str, ...]
    labels: tuple[str, ...]
    sentence: str
    at: str = ""
    source: str = "module"
    #: Who may fill it, where the person asking may not.
    who_can: str = ""
    #: The name of the linked record that lacks it; empty: this record.
    record: str = ""
    record_kind: str = ""
    record_id: UUID | None = None
    #: A count only: how far from what is allowed.
    short: int = 0


class Incomplete(ConflictError):
    """A step or a save that lacks something; carries the list."""

    def __init__(self, missing: Sequence[Missing]) -> None:
        super().__init__(" ".join(m.sentence for m in missing), code="incomplete")
        self.missing = tuple(missing)


#: kind -> name -> ``read(db, scope, ids, viewer)`` of a worked-out column a need
#: names. Filled at start.
_worked: dict[str, Mapping[str, Callable[..., Mapping[Any, Any]]]] = {}


def set_worked_out(
    kind_code: str, reads: Mapping[str, Callable[..., Mapping[Any, Any]]]
) -> None:
    _worked[kind_code] = dict(reads)


def _work_out(ctx: Any, kind_code: str, name: str, row: Any) -> Any:
    """One worked-out value of one record, or ``None``. Read without the asking
    person's list rights: only whether it is filled leaves here, never the value."""
    from dotmac_kernel.cache import TenantScope
    from dotmac_kernel.datasets import Viewer
    from dotmac_kernel.web_surfaces import STAFF

    read = _worked.get(kind_code, {}).get(name)
    if row is None or read is None:
        return None
    nobody = Viewer(UUID(int=0), lambda _: False, STAFF, db=ctx.db)
    return read(ctx.db, TenantScope(ctx.tenant_id), [row.id], nobody).get(row.id)


# ── a step a job could not take ─────────────────────────────────────────────

#: (kind, record, step) while a job runner is listening. The caller's save is
#: undone with the step, so the note is written after the run.
_notes: ContextVar[set[tuple[str, UUID, str]] | None] = ContextVar(
    "dotmac_missing_notes", default=None
)


#: What stands for a needed field the person may not see.
HIDDEN: Final = "Something you may not see"

#: Before the step of a note: it went on with something missing, so the note is
#: said whatever status the record has by now.
WENT_ON: Final = "past:"


@contextmanager
def noting() -> Iterator[set[tuple[str, UUID, str]]]:
    notes: set[tuple[str, UUID, str]] = set()
    token = _notes.set(notes)
    try:
        yield notes
    finally:
        _notes.reset(token)


def note(kind_code: str, record_id: UUID, step: str) -> None:
    if (held := _notes.get()) is not None:
        held.add((kind_code, record_id, step))


def save_notes(db: Any, tenant_id: UUID, notes: set[tuple[str, UUID, str]]) -> None:
    """One row per record and step; no value is kept."""
    from dotmac_kernel.models import MissingNote

    for kind_code, record_id, step in sorted(notes):
        held = db.scalar(
            sa.select(MissingNote.id).where(
                MissingNote.tenant_id == tenant_id,
                MissingNote.kind == kind_code,
                MissingNote.record_id == record_id,
                MissingNote.step == step,
            )
        )
        if held is None:
            db.add(
                MissingNote(
                    tenant_id=tenant_id,
                    kind=kind_code,
                    record_id=record_id,
                    step=step,
                )
            )
    db.flush()


def forget_note(
    db: Any, tenant_id: UUID, kind_code: str, record_id: UUID, step: str, pressed: str
) -> None:
    """The step was done. Asked of the database only where a need names it."""
    from dotmac_kernel.doctype import kinds_by_table
    from dotmac_kernel.models import MissingNote

    company = company_needs(SimpleNamespace(db=db, tenant_id=tenant_id))
    if not any(
        (declared.code == kind_code and step in need.at) or pressed in need.at
        for declared, _ in list(kinds_by_table().values())
        for need, _source in needs_of(declared, company)
    ):
        return
    db.execute(
        sa.delete(MissingNote).where(
            MissingNote.tenant_id == tenant_id,
            MissingNote.kind == kind_code,
            MissingNote.record_id == record_id,
            MissingNote.step == step,
        )
    )


# ── a company's own needs ───────────────────────────────────────────────────

#: ``(db, tenant_id)`` -> kind code -> the needs the company added. Only added:
#: there is no row that takes a module's need away.
_company: list[Callable[[Any, UUID], Mapping[str, Sequence[Must]]]] = []


def set_company_needs(
    reader: Callable[[Any, UUID], Mapping[str, Sequence[Must]]],
) -> None:
    _company[:] = [reader]


def has_company_needs() -> bool:
    """Whether something composed lets a company add needs."""
    return bool(_company)


def company_needs(ctx: Any) -> Mapping[str, Sequence[Must]]:
    if not _company or ctx.db is None:
        return {}
    return _company[0](ctx.db, ctx.tenant_id)


def needs_of(
    declared: Any, company: Mapping[str, Sequence[Must]]
) -> tuple[tuple[Must, str], ...]:
    """``(need, whose)`` of a kind: its module's, then the company's."""
    return (
        *((need, "module") for need in declared.must),
        *((need, "company") for need in company.get(declared.code, ())),
    )


def box_marks(
    declared: Any,
    company: Mapping[str, Sequence[Must]],
    filled: Mapping[str, str] | None = None,
) -> dict[str, tuple[str, ...]]:
    """Column name to the tests under which a form's box is marked as needed
    (none: always), written as ``data-shown-when`` writes them. Only a need of
    one field, asked at every save, with tests a browser can read: the server
    decides, the mark only says it early.

    ``filled``: column -> the form question that fills it; its box is marked, and
    a test that reads the column reads that box."""
    filled = filled or {}
    out: dict[str, tuple[str, ...]] = {}
    for need, _source in needs_of(declared, company):
        if need.at or need.counts or len(need.names) != 1:
            continue
        if _reads_private(declared, need):
            continue  # its condition is never written on the page
        tests = [
            _box_test(filled.get(field, field), test, value)
            if isinstance(field, str)
            else None
            for field, test, value in need.when
        ]
        if all(test is not None for test in tests):
            name = filled.get(need.names[0], need.names[0])
            if name not in out or not tests:
                out[name] = tuple(test for test in tests if test is not None)
    return out


def _reads_private(declared: Any, need: Must) -> bool:
    from dotmac_kernel.doctype import kind_named, restricted_columns

    found = kind_named(declared.code)
    kept = set(declared.unrecorded)
    if found is not None:
        kept |= set(restricted_columns(found[1]))
    return any(
        isinstance(field, str) and field.partition(".")[0] in kept
        for field, _, _ in need.when
    )


def _box_test(field: Any, test: str, value: Any) -> str | None:
    text = text_of(value)
    if not isinstance(field, str) or "." in field or test != "is":
        return None
    if not text or set(text) & set(" |="):
        return None
    if isinstance(value, bool):
        return field if value else None
    return f"{field}={text}"


def held_in(lifecycle: Any, need: Must) -> frozenset[str]:
    """The statuses a need holds in: every way there from the start passes an
    action that asks it."""

    def reached(without: frozenset[str]) -> set[str]:
        seen = {lifecycle.start}
        while True:
            more = {
                a.to
                for a in lifecycle.actions
                if a.to and a.code not in without and seen & set(a.from_states)
            } - seen
            if not more:
                return seen
            seen |= more

    if not need.at or not lifecycle.actions:
        return frozenset()
    asked = set(need.at)
    asked |= {
        job.code
        for job in lifecycle.actions
        if job.job_only
        and any(
            a.code in need.at
            and a.to == job.to
            and set(a.from_states) & set(job.from_states)
            for a in lifecycle.actions
        )
    }
    return frozenset(reached(frozenset()) - reached(frozenset(asked)))


def missing(
    ctx: Any,
    model: type,
    row: Any,
    step: str = "",
    given: Mapping[str, Any] | None = None,
    *,
    recount: bool = False,
    standing: bool = False,
    shown: bool = False,
) -> tuple[Missing, ...]:
    """What the needs of ``model`` lack for this record and this ``step``.

    ``given`` lies over ``row`` (``None``: the record is being made). Without a
    step it judges a save: the needs of making and changing, and those the
    record's status holds, each only where the save touches it; ``recount``:
    the counts its status holds, after a line was taken out; ``standing``:
    everything the record as it is lacks, whatever anybody touched.

    ``shown``: for a screen, with what the module's code checks itself."""
    declared = getattr(model, "__kind__", None)
    if declared is None:
        return ()
    given = given or {}
    found: list[Missing] = []
    life = declared.lifecycle
    status = ""
    if row is not None and life.actions:
        status = text_of(getattr(row, life.column))
    for need, source in needs_of(declared, company_needs(ctx)):
        if need.checked_in_code and not shown:
            continue
        if step:
            if step not in need.at:
                continue
        elif recount:
            if not need.counts or status not in held_in(life, need):
                continue
        elif need.counts and not standing:
            continue
        elif need.at and status not in held_in(life, need):
            continue
        elif not standing and row is not None and not _touched(need, row, given):
            continue
        found += [
            replace(one, source=source)
            for one in _judge(ctx, model, row, need, step, given)
        ]
    return tuple(found)


def missing_elsewhere(
    ctx: Any, model: type, row: Any, pressed: str, *, shown: bool = False
) -> tuple[Missing, ...]:
    """What the records this one links to lack for ``pressed``, an action named
    ``<module>.<kind>.<action>``."""
    from dotmac_kernel.doctype import field_of, kinds_by_table
    from dotmac_kernel.module_choice import switched_off

    found: list[Missing] = []
    table: Any = model.__table__  # type: ignore[attr-defined]
    company = company_needs(ctx)
    for declared, other in list(kinds_by_table().values()):
        if switched_off(other.__table__.schema):  # type: ignore[attr-defined]
            continue
        for need, source in needs_of(declared, company):
            if pressed not in need.at or (need.checked_in_code and not shown):
                continue
            for column in table.columns:
                said = field_of(column)
                target = said and (said.link or (said.outside and said.outside.kind))
                if target != declared.code or getattr(row, column.key) is None:
                    continue
                held: Any = ctx.db.get(other, getattr(row, column.key))
                if held is not None and held.tenant_id == ctx.tenant_id:
                    found += [
                        replace(
                            one,
                            record=declared.name,
                            record_kind=declared.code,
                            record_id=held.id,
                            source=source,
                            sentence=f"{declared.name}: {one.sentence}",
                        )
                        for one in _judge(ctx, other, held, need, pressed, {})
                    ]
    return tuple(found)


def _touched(need: Must, row: Any, given: Mapping[str, Any]) -> bool:
    """Whether the save changes what the need is about."""
    about = {*need.names}
    about |= {
        field.partition(".")[0] for field, _, _ in need.when if isinstance(field, str)
    }
    for name in about & set(given):
        held = getattr(row, name, None)
        if given[name] != held and not (blank(given[name]) and blank(held)):
            return True
    return False


def _running(module: str) -> bool:
    from dotmac_kernel.contributions import ContributionError, loaded_modules

    try:
        return module in loaded_modules().codes
    except ContributionError:  # nothing composed: a test of the definition
        return True


def _judge(
    ctx: Any,
    model: type,
    row: Any,
    need: Must,
    step: str,
    given: Mapping[str, Any],
) -> list[Missing]:
    """The need against one record; empty where it is met or not asked."""
    from dotmac_kernel.doctype import field_of

    table: Any = model.__table__  # type: ignore[attr-defined]
    if not _applies(ctx, table, row, given, need.when):
        return []
    if need.counts:
        found = _judge_count(ctx, model, row, need, step)
        if right := _unseen_condition(ctx, table, need.when):
            found = [_withheld(ctx, model, one, right, step) for one in found]
        return found
    unseen = _unseen_condition(ctx, table, need.when)
    names, labels, rights = [], [], []
    #: The right of a blank field this person may not see: its name stays with us.
    hidden = ""
    given_one = False
    for name in need.names:
        column = table.columns.get(name)
        said = None if column is None else field_of(column)
        if said is not None and said.of and not _running(said.of.split(".")[0]):
            if need.pair:
                return []  # no pair without both halves
            continue  # a field of a module that is off is not asked
        if name in given:
            value = given[name]
        elif column is not None:
            value = None if row is None else getattr(row, name)
        else:
            value = _work_out(ctx, model.__kind__.code, name, row)  # type: ignore[attr-defined]
        if not blank(value):
            if need.pair:
                given_one = True
                continue
            return []  # one of them is enough
        if unseen or (said is not None and said.right and not ctx.can(said.right)):
            hidden = unseen or said.right
            continue
        names.append(name)
        labels.append(
            said.label if said is not None else name.replace("_", " ").capitalize()
        )
        rights.append(said.right if said is not None else "")
    if need.pair:
        if not (given_one and (names or hidden)):
            return []  # all of them, or none
        fields = [field_of(table.columns[name]) for name in need.names]
        # which half is filled says something about one kept from this person
        kept = next(
            (f.right for f in fields if f and f.right and not ctx.can(f.right)), ""
        )
        if kept:
            names, hidden = [], kept
        elif not need.says:
            said_of = " and ".join(f.label for f in fields if f)
            need = replace(need, says=f"Give {said_of} together, or neither")
    if not names:
        if not hidden:
            return []
        # not the owner's sentence either: it may say the name
        need, labels, rights = replace(need, says=""), [HIDDEN], [hidden]
    who = ""
    # staff's roles are not named to anybody else
    if ctx.audience == "staff" and all(
        right and not ctx.can(right) for right in rights
    ):
        who = _who(ctx, rights[0])
    return [_said(model, need, tuple(names), tuple(labels), step, who)]


def _unseen_condition(
    ctx: Any, table: Any, when: Sequence[tuple[Any, str, Any]]
) -> str:
    """The right of a field a condition reads that this person may not see, or
    empty. Naming what is needed would tell them what that field holds."""
    from dotmac_kernel.doctype import field_of

    for field, _, _ in when:
        if not isinstance(field, str):
            continue
        said = field_of(table.columns[field.partition(".")[0]])
        if said is not None and said.right and not ctx.can(said.right):
            return said.right
    return ""


def _withheld(ctx: Any, model: type, one: Missing, right: str, step: str) -> Missing:
    who = _who(ctx, right) if ctx.audience == "staff" else ""
    return _said(model, Must(("",)), (), (HIDDEN,), step, who)


def _said(
    model: type,
    need: Must,
    names: tuple[str, ...],
    labels: tuple[str, ...],
    step: str,
    who: str,
) -> Missing:
    declared = model.__kind__  # type: ignore[attr-defined]
    doing = next((a.label for a in declared.record_actions if a.code == step), "")
    sentence = need.says or " or ".join(labels) + " is needed"
    if not need.says and doing:
        sentence += f" to {doing.lower()}"
    sentence = sentence.rstrip(".") + "."
    if who:
        sentence += f" Ask {who}."
    return Missing(names, labels, sentence, step, "module", who)


def _who(ctx: Any, right: str) -> str:
    """The names of the roles that give ``right`` here, as the administrator
    set them."""
    from dotmac_kernel.models import Role
    from dotmac_kernel.role_rights import roles_with

    names = ctx.db.scalars(
        sa.select(Role.name).where(
            Role.tenant_id == ctx.tenant_id,
            Role.slug.in_(roles_with(ctx.db, ctx.tenant_id, right)),
            Role.retired_at.is_(None),
        )
    ).all()
    return ", ".join(sorted(names)) or "an administrator"


def _applies(
    ctx: Any,
    table: Any,
    row: Any,
    given: Mapping[str, Any],
    when: Sequence[tuple[Any, str, Any]],
) -> bool:
    """Whether every condition holds. One that can't be read counts as holding:
    the field is asked."""
    for field, test, wanted in when:
        known, actual = _read(ctx, table, row, given, field)
        if known and not _test(ctx, table, row, given, field, actual, test, wanted):
            return False
    return True


def _read(
    ctx: Any, table: Any, row: Any, given: Mapping[str, Any], field: Any
) -> tuple[bool, Any]:
    from dotmac_kernel.doctype import field_of, kind_named
    from dotmac_kernel.settings_resolver import SettingSpec, resolve

    if isinstance(field, SettingSpec):
        return True, resolve(ctx.db, field, tenant_id=ctx.tenant_id)
    name, _, further = field.partition(".")
    if name in given:
        value = given[name]
    elif row is not None:
        value = getattr(row, name)
    else:
        column = table.columns[name]
        default = column.default
        value = default.arg if default is not None and default.is_scalar else None
    if not further:
        return True, value
    if blank(value):
        return True, None
    said = field_of(table.columns[name])
    target = said.link or said.outside.kind  # type: ignore[union-attr]
    found = kind_named(target)
    if found is None:
        return False, None
    other = found[1]
    held = ctx.db.execute(
        sa.select(other.c[further]).where(
            other.c.id == UUID(str(value)), other.c.tenant_id == ctx.tenant_id
        )
    ).first()
    return (False, None) if held is None else (True, held[0])


def _test(
    ctx: Any,
    table: Any,
    row: Any,
    given: Mapping[str, Any],
    field: Any,
    actual: Any,
    test: str,
    wanted: Any,
) -> bool:
    """False only where the test is known to fail."""
    from dotmac_kernel.doctype import field_of
    from dotmac_kernel.money import Money
    from dotmac_kernel.settings_resolver import SettingSpec, resolve

    if isinstance(wanted, SettingSpec):
        amount = wanted.value_type == "money"
        wanted = resolve(ctx.db, wanted, tenant_id=ctx.tenant_id)
        if amount and wanted is None:
            return False  # no limit set: nothing is above or below it
    if isinstance(wanted, Money):
        said = field_of(table.columns[field]) if isinstance(field, str) else None
        if said is None or not said.currency:
            return True
        code = given.get(said.currency, getattr(row, said.currency, None))
        if text_of(code) != wanted.currency.code:
            return True  # compared in its own currency only
        wanted = wanted.amount
    if (
        test in ("is", "is_not")
        and isinstance(actual, int | Decimal)
        and not isinstance(actual, bool)
    ):
        try:
            same = Decimal(actual) == Decimal(str(wanted))
        except InvalidOperation:
            return True
        return same is (test == "is")
    item = {"field": "x", "op": test, "value": text_of(wanted)}
    return holds({"x": actual}, item) is not False


def _judge_count(
    ctx: Any, model: type, row: Any, need: Must, step: str
) -> list[Missing]:
    """The records that point here, counted."""
    from dotmac_kernel.doctype import kind_named
    from dotmac_kernel.module_choice import switched_off

    if row is None:
        return []  # a new record has none yet; a count names its action
    kind_code, column = counted(need.names[0])
    found = kind_named(kind_code)
    if found is None or switched_off(found[1].schema):
        return []
    child, column = found[1], column or found[0].parent
    rows = ctx.db.execute(
        sa.select(child).where(
            child.c.tenant_id == ctx.tenant_id, child.c[column] == row.id
        )
    ).mappings()
    number = sum(
        all(
            _test(ctx, child, None, one, name, one[name], test, wanted)
            for name, test, wanted in need.having
        )
        for one in rows
    )
    label = found[0].name if need.least == 1 else found[0].plural
    short = max(need.least - number, number - (need.most or number), 0)
    if number < need.least:
        sentence = f"At least {need.least} {label.lower()} needed"
    elif need.most is not None and number > need.most:
        sentence = f"At most {need.most} {found[0].plural.lower()} allowed"
    else:
        return []
    sentence = (need.says or sentence).rstrip(".") + "."
    return [Missing(need.names, (label,), sentence, step, short=short)]


__all__ = [
    "Incomplete",
    "Missing",
    "Must",
    "blank",
    "file_fields",
    "missing",
    "must",
    "together",
]
