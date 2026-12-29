"""The series as a declared list: what may be done with one, and the questions.

The list and the series page are the module's own (`web.py`); the format, the
next number and a waiting change are actions here, so the shared form draws
them, shows what they come to while they are typed and asks before it saves.
Tenant plane only, as the page is."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_day, load_display
from dotmac_kernel.list_action import over_many
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    ActionSpec,
    FieldError,
    FieldErrors,
    ListContext,
    ListSpec,
    RecordChanged,
    VersionSpec,
    Worked,
)
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec

from dotmac_numbering import admin
from dotmac_numbering.declared import declared_series
from dotmac_numbering.formats import hold_series, series_version
from dotmac_numbering.models import NO_PERIOD, RESET_POLICIES
from dotmac_numbering.restore import EARLIER
from dotmac_numbering.service import (
    RESTORE_HELD,
    NumberingError,
    NumberingHeld,
    SeriesConfiguration,
    ensure_series,
)

CODE: Final = "numbering.series"
ROUTE: Final = "list"
READ: Final = "numbering.series.read"
FORMAT: Final = "numbering.series.format"
#: A new format is in force at once, or from its day: whoever saves it publishes.
PUBLISH: Final = "numbering.series.publish"
ADVANCE: Final = "numbering.series.advance"
FORMAT_CHANGED: Final = "numbering.series.format_changed"
ADVANCED: Final = "numbering.series.advanced"
ANSWERED: Final = "numbering.series.answered_after_restore"
ENTITY: Final = "number_series"

FIELD_LABELS: Final = {
    "prefix": "Prefix",
    "suffix": "Suffix",
    "separator": "Separator",
    "min_digits": "Digits",
    "include_year": "Year",
    "year_digits": "Year digits",
    "include_month": "Month",
    "join_year_month": "Year and month together",
    "reset_policy": "Reset",
}
FLAGS: Final = ("include_year", "include_month", "join_year_month")
RESETS: Final = {"never": "Never", "yearly": "Yearly", "monthly": "Monthly"}
#: The field a refusal belongs to.
_FIELD_OF: Final = {
    "numbering.invalid_min_digits": "min_digits",
    "numbering.invalid_year_digits": "year_digits",
    "numbering.incoherent_reset": "reset_policy",
    "numbering.incoherent_format": "include_month",
    "numbering.date_not_ahead": "effective_from",
    "numbering.not_upwards": "next_value",
    "numbering.unknown_period": "period_key",
}
#: Which box holds the last number of which period, by its place.
_SAID_BOXES: Final = ("last_earlier", "last_before", "last", "last_next")


def _word(key: str, default: str) -> LocalizedText:
    return LocalizedText(f"numbering.{key}", default)


#: The service's own sentence about one box.
_REASON: Final = _word("field.refused", "{reason}")
_PLANNED: Final = _word("refused.planned", "A change is scheduled.")
_NONE_PLANNED: Final = _word("refused.not_planned", "No change is scheduled.")
_FIXED: Final = _word("refused.fixed", "This format cannot be changed.")
_REFUSED: Final = _word("refused.other", "This series cannot be changed like this.")
_HELD: Final = _word("refused.held", RESTORE_HELD)
_ONE_ONLY: Final = _word(
    "refused.one_series", "Say this for one series at a time, on the series itself."
)
_NOTHING_WAITS: Final = _word("refused.nothing_waits", "Nothing waits for an answer.")


def _refused(refused: NumberingError, fields: frozenset[str]) -> Exception:
    """A service refusal as the form shows it: at its box, or above the form."""
    if refused.code == "numbering.changed_meanwhile":
        return RecordChanged(refused.message)
    named = _FIELD_OF.get(refused.code) or str(refused.details.get("field") or "")
    if named in fields:
        return FieldErrors({named: FieldError(_REASON, {"reason": refused.message})})
    return ActionRefused(_REFUSED)


class _Box(NumberingError):
    """Refused by the form itself, at one field."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__("form_refused", message)
        self.details["field"] = field


def _number(values: Mapping[str, Any], field: str, label: str) -> int:
    text = str(values.get(field) or "").strip()
    if not (text.isascii() and text.isdigit() and len(text) <= 18):
        raise _Box(field, f"{label} must be a whole number.")
    return int(text)


def _ticked(values: Mapping[str, Any], name: str) -> bool:
    return str(values.get(name) or "") not in ("", "0", "false", "off")


def _proposed(
    code: str, values: Mapping[str, Any]
) -> tuple[SeriesConfiguration, date | None]:
    """The format and its first day, from the form."""
    effective = None
    if values.get("starts") == "date":
        try:
            effective = date.fromisoformat(str(values.get("effective_from") or ""))
        except ValueError:
            raise _Box("effective_from", "Give a date.") from None
    configuration = SeriesConfiguration(
        series_code=code,
        prefix=str(values.get("prefix") or ""),
        suffix=str(values.get("suffix") or ""),
        separator=str(values.get("separator") or ""),
        min_digits=_number(values, "min_digits", FIELD_LABELS["min_digits"]),
        year_digits=_number(values, "year_digits", FIELD_LABELS["year_digits"]),
        reset_policy=str(values.get("reset_policy") or ""),
        **{flag: _ticked(values, flag) for flag in FLAGS},
    )
    configuration.validate()
    return configuration, effective


def shown_value(value: object) -> str:
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return RESETS.get(str(value), str(value))


def _changes(
    before: SeriesConfiguration, after: SeriesConfiguration
) -> list[dict[str, Any]]:
    return [
        {"field": name, "old": getattr(before, name), "new": getattr(after, name)}
        for name in FIELD_LABELS
        if getattr(before, name) != getattr(after, name)
    ]


def _scope(ctx: ListContext) -> TenantScope:
    return TenantScope(ctx.tenant_id)


def _today(ctx: ListContext) -> date:
    return company_day(ctx.db, ctx.tenant_id, ctx.now)


def _day(ctx: ListContext, day: date) -> str:
    return day.strftime(load_display(ctx.db, ctx.tenant_id).date_format)


def _view(ctx: ListContext, code: str) -> admin.SeriesView:
    return admin.series_view(
        ctx.db, scope=_scope(ctx), series_code=code, on=_today(ctx)
    )


def _by(ctx: ListContext) -> str:
    return str(getattr(ctx.actor, "display_name", "") or "")


def _record(ctx: ListContext, action: str, code: str, details: dict[str, Any]) -> None:
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_party_id=UUID(ctx.actor_id),
        actor_type="user",
        actor_id=ctx.actor_id,
        actor_label=_by(ctx),
        action=action,
        entity_type=ENTITY,
        entity_id=code,
        details=details,
    )


def _hold(ctx: ListContext, code: str, seen: str) -> None:
    """Lock the series as the person saw it (a declared one is made first), then
    work the answer out again: another one by now saves nothing."""
    declared = declared_series(ctx.db, _scope(ctx)).get(code)
    if declared is not None:
        ensure_series(ctx.db, scope=_scope(ctx), configuration=declared.default)
    hold_series(ctx.db, scope=_scope(ctx), series_code=code, seen=seen)
    confirm_worked()


# -- what an action comes to, before it is pressed ---------------------------

_COLUMNS: Final = ("", "Number")
_UNCHANGED: Final = ("Existing numbers", "Unchanged")


def _format_lines(
    ctx: ListContext, now: str | None, new: str | None, effective: date | None
) -> Worked:
    return Worked(
        _COLUMNS,
        (
            ("Current", now or "—"),
            ("New", new or "—"),
            ("From", _day(ctx, effective) if effective else "Next number"),
            _UNCHANGED,
        ),
        # numbers given meanwhile are nobody's edit
        compared=False,
    )


def _format_works_out(ctx: ListContext, code: str, values: Mapping[str, Any]) -> Worked:
    try:
        configuration, effective = _proposed(code, values)
        new = admin.next_number(
            ctx.db,
            scope=_scope(ctx),
            series_code=code,
            on=effective or _today(ctx),
            proposed=configuration,
        )
    except NumberingHeld:
        new = None  # no number is given yet: nothing to show
    except NumberingError as refused:
        raise _refused(refused, _FORMAT_BOXES) from None
    return _format_lines(ctx, _view(ctx, code).next_number, new, effective)


def _advance_works_out(
    ctx: ListContext, code: str, values: Mapping[str, Any]
) -> Worked:
    try:
        now, new, skipped = admin.advanced_number(
            ctx.db,
            scope=_scope(ctx),
            view=_view(ctx, code),
            period_key=str(values.get("period_key") or ""),
            next_value=_number(values, "next_value", "Next number"),
            on=_today(ctx),
        )
    except NumberingHeld:
        raise ActionRefused(_HELD) from None
    except NumberingError as refused:
        raise _refused(refused, _ADVANCE_BOXES) from None
    numbers = "number" if skipped == 1 else "numbers"
    return Worked(
        _COLUMNS,
        (
            ("Current", now or "—"),
            ("New", new or "—"),
            *(
                (("Skipped", f"{skipped} {numbers} will be skipped"),)
                if skipped
                else ()
            ),
            _UNCHANGED,
        ),
        compared=False,
    )


def _withdraw_works_out(
    ctx: ListContext, code: str, values: Mapping[str, Any]
) -> Worked:
    view = _view(ctx, code)
    if view.planned is None:
        raise ActionRefused(_NONE_PLANNED)
    try:
        new = admin.next_number(
            ctx.db, scope=_scope(ctx), series_code=code, on=view.planned[0]
        )
    except NumberingError:
        new = None
    return _format_lines(ctx, view.next_number, new, view.planned[0])


# -- the commands -------------------------------------------------------------


def _format(ctx: ListContext, code: str, values: Mapping[str, str], seen: Any) -> None:
    view = _view(ctx, code)
    if view.fixed:
        raise ActionRefused(_FIXED)
    if view.planned is not None:
        raise ActionRefused(_PLANNED)
    try:
        configuration, effective = _proposed(code, values)
        with ctx.db.begin_nested():
            _hold(ctx, code, str(seen))
            before, after = admin.set_format(
                ctx.db,
                scope=_scope(ctx),
                configuration=configuration,
                on=_today(ctx),
                effective_from=effective,
                seen=str(seen),
                actor=ctx.actor_id,
                actor_name=_by(ctx),
            )
    except NumberingError as refused:
        raise _refused(refused, _FORMAT_BOXES) from None
    _record(
        ctx,
        FORMAT_CHANGED,
        code,
        {
            "changes": _changes(before, after),
            "starts": effective.isoformat() if effective else "next number",
        },
    )


def _withdraw(
    ctx: ListContext, code: str, values: Mapping[str, str], seen: Any
) -> None:
    if _view(ctx, code).planned is None:
        raise ActionRefused(_NONE_PLANNED)
    try:
        with ctx.db.begin_nested():
            _hold(ctx, code, str(seen))
            planned, stays = admin.withdraw_planned(
                ctx.db,
                scope=_scope(ctx),
                series_code=code,
                on=_today(ctx),
                seen=str(seen),
                actor=ctx.actor_id,
                actor_name=_by(ctx),
            )
    except NumberingError as refused:
        raise _refused(refused, frozenset()) from None
    _record(
        ctx,
        FORMAT_CHANGED,
        code,
        {"changes": _changes(planned, stays), "starts": "withdrawn"},
    )


def _advance(ctx: ListContext, code: str, values: Mapping[str, str], seen: Any) -> None:
    period = str(values.get("period_key") or "")
    reason = str(values.get("reason") or "").strip()
    try:
        value = _number(values, "next_value", "Next number")
        if not reason:
            raise _Box("reason", "Give a reason.")
        with ctx.db.begin_nested():
            _hold(ctx, code, str(seen))
            repair = admin.advance_next_number(
                ctx.db,
                scope=_scope(ctx),
                series_code=code,
                period_key=period,
                next_value=value,
                reason=reason,
                seen=str(seen),
                actor=ctx.actor_id,
                actor_name=_by(ctx),
            )
    except NumberingError as refused:
        raise _refused(refused, _ADVANCE_BOXES) from None
    _record(
        ctx,
        ADVANCED,
        code,
        {
            "changes": [
                {
                    "field": "next_number",
                    "old": repair.previous_next_value,
                    "new": repair.new_next_value,
                },
                {"field": "reason", "new": reason},
            ],
            "period": period,
        },
    )


# -- after a restore (D-1902) -------------------------------------------------


def _said(
    values: Mapping[str, Any], asked: Sequence[admin.AskedPeriod]
) -> dict[str, int]:
    """The typed numbers by period. A box that applies to no period of this
    series says nothing and may not be filled."""
    if len(asked) and asked[0].period_key == NO_PERIOD:
        places = {"last": NO_PERIOD}
    else:
        later = next((p.period_key for p in asked if p.later), "")
        earlier = sorted(p.period_key for p in asked if not p.later)
        places = {"last_next": later, "last_earlier": EARLIER}
        if earlier:
            places["last"] = earlier[-1]
        if len(earlier) > 1:
            places["last_before"] = earlier[0]
    found = {}
    for box in _SAID_BOXES:
        if not str(values.get(box) or "").strip():
            continue
        if not places.get(box):
            raise _Box(box, "This series has no such period waiting.")
        found[places[box]] = _number(values, box, "Last number given")
    return found


def _answer_of(
    ctx: ListContext, code: str, values: Mapping[str, Any]
) -> tuple[str, dict[str, int], str, list[admin.AskedPeriod]]:
    asked = admin.asked_after_restore(ctx.db, scope=_scope(ctx), series_code=code)
    if not asked:
        raise ActionRefused(_NOTHING_WAITS)
    answer = str(values.get("answer") or "")
    said = _said(values, asked)
    prefix = str(values.get("new_prefix") or "").strip()
    if answer in (admin.LAST_GIVEN, admin.NEW_PREFIX) and over_many():
        raise ActionRefused(_ONE_ONLY)
    return answer, said, prefix, asked


def _restore_works_out(
    ctx: ListContext, code: str, values: Mapping[str, Any]
) -> Worked:
    try:
        answer, said, prefix, asked = _answer_of(ctx, code, values)
    except NumberingError as refused:
        raise _refused(refused, _RESTORE_BOXES) from None
    lines = []
    for period in asked:
        named = "Next number" if period.period_key == NO_PERIOD else period.period_key
        last = said.get(period.period_key) if answer == admin.LAST_GIVEN else None
        goes_on = max(period.proposed, (last or 0) + 1)
        text = (
            f"last known {period.known if period.known is not None else 'none'}; "
            f"{period.given_lately} given in 31 days; "
        )
        if answer == admin.NEW_PREFIX:
            text += f"new prefix {prefix or '—'}"
        else:
            text += f"goes on at {goes_on}"
        lines.append((named, text))
    if asked[0].period_key != NO_PERIOD:
        floor = said.get(EARLIER) if answer == admin.LAST_GIVEN else None
        how = "by the estimate" if floor is None else f"goes on above {floor}"
        lines.insert(0, ("Earlier periods", how))
    return Worked(_COLUMNS, tuple(lines), compared=False)


def _after_restore(
    ctx: ListContext, code: str, values: Mapping[str, str], seen: Any
) -> None:
    try:
        answer, said, prefix, _ = _answer_of(ctx, code, values)
        with ctx.db.begin_nested():
            _hold(ctx, code, str(seen))
            done = admin.answer_after_restore(
                ctx.db,
                scope=_scope(ctx),
                series_code=code,
                answer=answer,
                said=said,
                prefix=prefix,
                on=_today(ctx),
                seen=str(seen),
                actor=ctx.actor_id,
                actor_name=_by(ctx),
            )
    except NumberingError as refused:
        raise _refused(refused, _RESTORE_BOXES) from None
    _record(
        ctx,
        ANSWERED,
        code,
        {
            "answer": answer,
            "said": said,
            "new_prefix": prefix if answer == admin.NEW_PREFIX else "",
            "periods": [
                {"period": period, "old": old, "new": new} for period, old, new in done
            ],
        },
    )


# -- the questions ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Periods:
    """The periods of one series whose counter can be moved now."""

    code: str = ""

    def __call__(self, ctx: ListContext) -> Sequence[tuple[str, str]]:
        if not self.code:
            return ()
        view = _view(ctx, self.code)
        held = admin.counters(ctx.db, scope=_scope(ctx), series_code=self.code)
        held.setdefault(view.period_key, view.next_value)
        return [
            (key, f"{key} (next {value})" if key != NO_PERIOD else f"next {value}")
            for key, value in sorted(held.items(), reverse=True)
            if admin.is_period(key, view.configuration.reset_policy)
        ]

    def named(
        self, ctx: ListContext, values: Sequence[str]
    ) -> Sequence[tuple[str, str]]:
        return [one for one in self(ctx) if one[0] in values]

    def find(self, ctx: ListContext, words: str) -> Sequence[tuple[str, str]]:
        return [one for one in self(ctx) if words.casefold() in one[1].casefold()]

    def more(self, ctx: ListContext) -> bool:
        return False

    def for_record(self, ctx: ListContext, record_id: str) -> _Periods:
        return replace(self, code=record_id)


def _field(name: str, label: str, kind: str = "text", **how: Any) -> ActionField:
    return ActionField(name, _word(f"field.{name}", label), kind, **how)


def _box(name: str, kind: str = "text", **how: Any) -> ActionField:
    return _field(name, FIELD_LABELS[name], kind, **how)


_FORMAT_FIELDS: Final = (
    _box("prefix"),
    _box("suffix"),
    _box("separator"),
    _box("min_digits", "number", required=True),
    _box("include_year", "checkbox"),
    _box(
        "year_digits",
        "select",
        options=(("4", _word("years.four", "4")), ("2", _word("years.two", "2"))),
    ),
    _box("include_month", "checkbox"),
    _box("join_year_month", "checkbox"),
    _box(
        "reset_policy",
        "select",
        required=True,
        options=tuple(
            (key, _word(f"reset.{key}", RESETS[key])) for key in RESET_POLICIES
        ),
    ),
    _field(
        "starts",
        "From",
        "select",
        required=True,
        options=(
            ("next", _word("starts.next", "Next number")),
            ("date", _word("starts.date", "Date")),
        ),
        default="next",
    ),
    _field("effective_from", "Date", "date"),
)
_ADVANCE_FIELDS: Final = (
    _field("period_key", "Period", "select", required=True, options=_Periods()),
    _field("next_value", "Next number", "number", required=True),
    _field("reason", "Reason", required=True, max_length=500),
)
_RESTORE_FIELDS: Final = (
    _field(
        "answer",
        "Answer",
        "select",
        required=True,
        options=(
            (
                admin.NOT_ABOVE,
                _word(
                    "answer.not_above",
                    "I looked: the last number given isn't above the proposal",
                ),
            ),
            (
                admin.LAST_GIVEN,
                _word("answer.last_given", "The last number given was"),
            ),
            (
                admin.NEW_PREFIX,
                _word("answer.new_prefix", "Nobody can say: use a new prefix"),
            ),
        ),
    ),
    _field("last_earlier", "Highest number in any earlier period", "number"),
    _field("last_before", "Last number given in the period before", "number"),
    _field("last", "Last number given", "number"),
    _field("last_next", "Last number given in the next period", "number"),
    _field("new_prefix", "New prefix", max_length=32),
)
_RESTORE_BOXES: Final = frozenset(f.name for f in _RESTORE_FIELDS)
_FORMAT_BOXES: Final = frozenset(f.name for f in _FORMAT_FIELDS)
_ADVANCE_BOXES: Final = frozenset(f.name for f in _ADVANCE_FIELDS)


def _now_format(ctx: ListContext, record: Mapping[str, Any]) -> dict[str, str]:
    look = _view(ctx, str(record["id"])).configuration
    held = {name: getattr(look, name) for name in FIELD_LABELS}
    return {
        **{
            name: ("1" if value else "") if name in FLAGS else str(value)
            for name, value in held.items()
        },
        "starts": "next",
    }


def _now_period(ctx: ListContext, record: Mapping[str, Any]) -> dict[str, str]:
    return {"period_key": _view(ctx, str(record["id"])).period_key}


# -- the list ------------------------------------------------------------------


def _column(key: str, label: str, **how: Any) -> ColumnSpec:
    return ColumnSpec(key, _word(f"col.{key}", label), True, **how)


CATALOGUE: Final = ColumnCatalogueSpec(
    CODE,
    (
        _column("name", "Series", kind="record_link", sortable=True, priority=1),
        _column("next", "Next number", priority=1),
        _column("reset", "Reset", priority=2),
        _column("scheduled", "Scheduled", kind="date", priority=2),
        _column("last_used", "Last used", kind="date", priority=3),
    ),
    default_sort="name",
    default_direction="asc",
    page_size=25,
    page_sizes=(10, 25, 50, 100),
)


def _row(ctx: ListContext, view: admin.SeriesView) -> dict[str, Any]:
    return {
        "id": view.code,
        "name": view.name,
        "next": view.next_number or "",
        "reset": shown_value(view.configuration.reset_policy),
        "fixed": view.fixed,
        "planned": view.planned is not None,
        "scheduled": view.planned[0] if view.planned else None,
        "held": bool(
            admin.asked_after_restore(ctx.db, scope=_scope(ctx), series_code=view.code)
        ),
        "last_used": company_day(ctx.db, ctx.tenant_id, view.last_used)
        if view.last_used
        else None,
        "version": view.version,
    }


class _Reader:
    def _codes(self, ctx: ListContext, query: Any) -> list[str]:
        found = admin.find_series(
            ctx.db,
            scope=_scope(ctx),
            wanted=getattr(query, "search", "") or "",
            on=_today(ctx),
        )
        return [
            code for code, _ in sorted(found, key=lambda o: (o[1].casefold(), o[0]))
        ]

    def _rows(self, ctx: ListContext, codes: list[str]) -> list[dict[str, Any]]:
        return [
            _row(ctx, view)
            for view in admin.series_views(
                ctx.db, scope=_scope(ctx), codes=codes, on=_today(ctx)
            )
        ]

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        codes = self._codes(ctx, query)
        return self._rows(ctx, codes[query.offset : query.offset + query.per_page])

    def count(self, ctx: ListContext, query: Any) -> int:
        return len(self._codes(ctx, query))

    def rows(
        self, ctx: ListContext, query: Any, *, limit: int
    ) -> Sequence[dict[str, Any]]:
        return self._rows(ctx, self._codes(ctx, query)[:limit])

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[str]:
        return sorted(self._codes(ctx, query))[:limit]

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        known = {code for code, _ in admin.all_series(ctx.db, scope=_scope(ctx))}
        return {r["id"]: r for r in self._rows(ctx, [i for i in ids if i in known])}


def _read_version(ctx: ListContext, code: str) -> str | None:
    """The series as it stands, locked; a declared one has no row to lock yet."""
    try:
        hold_series(ctx.db, scope=_scope(ctx), series_code=code, seen=None)
    except NumberingError:
        if code not in declared_series(ctx.db, _scope(ctx)):
            return None
    return series_version(ctx.db, scope=_scope(ctx), series_code=code)


ACTIONS: Final = (
    ActionSpec(
        code="format",
        label=_word("action.format", "Edit format"),
        permission=(FORMAT, PUBLISH),
        command=_format,
        fields=_FORMAT_FIELDS,
        initial=_now_format,
        works_out=_format_works_out,
        submit=_word("action.format_save", "Save format"),
        applies_to=lambda row: not row["fixed"] and not row["planned"],
        refusals=(_PLANNED, _FIXED, _REFUSED),
    ),
    ActionSpec(
        code="withdraw",
        label=_word("action.withdraw", "Cancel scheduled change"),
        permission=(FORMAT, PUBLISH),
        command=_withdraw,
        tone="negative",
        confirm=_word("action.withdraw_effect", "The format stays as it is."),
        works_out=_withdraw_works_out,
        applies_to=lambda row: row["planned"] and not row["fixed"],
        refusals=(_NONE_PLANNED, _REFUSED),
    ),
    ActionSpec(
        code="advance",
        label=_word("action.advance", "Advance number"),
        permission=ADVANCE,
        command=_advance,
        fields=_ADVANCE_FIELDS,
        initial=_now_period,
        works_out=_advance_works_out,
        submit=_word("action.advance_save", "Advance number"),
        refusals=(_REFUSED, _HELD),
    ),
    ActionSpec(
        code="after_restore",
        label=_word("action.after_restore", "After a restore"),
        permission=ADVANCE,
        command=_after_restore,
        fields=_RESTORE_FIELDS,
        works_out=_restore_works_out,
        bulk="each",
        confirm=_word(
            "action.after_restore_effect",
            "Numbers go on from the proposal, or above the number you say.",
        ),
        submit=_word("action.after_restore_save", "Answer"),
        applies_to=lambda row: row["held"],
        refusals=(_REFUSED, _NOTHING_WAITS, _ONE_ONLY),
    ),
)

LIST: Final = ListSpec(
    code=CODE,
    title=LocalizedText("numbering.page.series", "Document numbering"),
    route=ROUTE,
    read=READ,
    columns=CODE,
    reader=_Reader(),
    actions=ACTIONS,
    row_page=("detail", "code"),
    # every declared series is listed before its first number: nothing here means
    # nothing composed numbers its records
    empty_message=_word("empty", "No record here takes numbers."),
    version=VersionSpec(of=lambda row: row["version"], read=_read_version),
)

__all__ = ["CATALOGUE", "LIST", "ROUTE"]
