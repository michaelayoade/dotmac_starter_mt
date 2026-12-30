"""Keeping times: how long a module keeps a kind of thing before it may go.

Every time starts at 0, which is "always". Setting one has its own right and
asks the person's own authenticator code: no settings page, import or API
writes it (``owned_by``). A module shows its times with `times_list`.

Every removal by time, of any module, asks one question: `removal_held`.
Whoever keeps legal holds answers it with `register_hold`, and is asked even
where it is switched off. A hold stops what it covers; what can't say whom or
what it is about is covered by any hold that names people.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from sqlalchemy.orm import Session

from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    ActionSpec,
    ListContext,
    ListSpec,
    VersionSpec,
)
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingChangeContext,
    SettingSpec,
    resolve_value,
    write_owned,
)
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec

SET_RIGHT: Final = "keeping.times.set"
COMMAND: Final = "keeping.set_time"
#: The most months that can be set: fifty years.
_MOST: Final = 600


@dataclass(frozen=True, slots=True)
class Held:
    #: The hold in the way, in words a person can find it by.
    name: str
    #: The hold names this very thing; else it stops it because it can't be told.
    told: bool


#: ``over(db, tenant_id, about=, series=, file_id=) -> Held | None``
_HOLDS: list[Callable[..., Held | None]] = []


def register_hold(over: Callable[..., Held | None]) -> None:
    if over not in _HOLDS:
        _HOLDS.append(over)


def hold_over(
    db: Session,
    tenant_id: UUID,
    *,
    about: frozenset[UUID] | None = None,
    series: str | None = None,
    file_id: UUID | None = None,
) -> Held | None:
    """The legal hold that stops the removal of this, if any. ``about``: the
    people it is about, ``None`` when that can't be told; ``series``: its
    record series; ``file_id``: its file."""
    found: Held | None = None
    for asked in _HOLDS:
        held = asked(db, tenant_id, about=about, series=series, file_id=file_id)
        if held is not None and not held.told:
            return held
        found = found or held
    return found


#: ``kept(db, tenant_id, party_id) -> the one that stays``
_SAME: list[Callable[[Session, UUID, UUID], UUID]] = []


def register_same_person(kept: Callable[[Session, UUID, UUID], UUID]) -> None:
    """Who one person or company became, where records are merged."""
    if kept not in _SAME:
        _SAME.append(kept)


def kept_as(db: Session, tenant_id: UUID, party_id: UUID) -> UUID:
    for kept in _SAME:
        party_id = kept(db, tenant_id, party_id)
    return party_id


def removal_held(db: Session, tenant_id: UUID, *, file_id: UUID | None = None) -> bool:
    """The question of a removal by time that can't say whom it is about."""
    return hold_over(db, tenant_id, file_id=file_id) is not None


def keeping_setting(
    domain: SettingDomain,
    key: str,
    label: str,
    description: str,
    *,
    write_check: Callable[[Any, UUID | None, object], None] | None = None,
) -> SettingSpec[int]:
    """Whole months; 0, the start: kept always."""
    return SettingSpec(
        domain=domain,
        key=key,
        value_type=SettingValueType.integer,
        default=0,
        min_value=0,
        max_value=_MOST,
        label=label,
        description=description,
        owned_by=COMMAND,
        change_in="the keeping times page",
        write_check=write_check,
    )


class _Times:
    """One row for each keeping time of a module."""

    permissions = frozenset({SET_RIGHT})

    def __init__(self, specs: Callable[[], Sequence[SettingSpec[int]]]) -> None:
        self._declared = specs

    @property
    def specs(self) -> dict[str, SettingSpec[int]]:
        # asked each time: a module switched off has no time to set
        return {spec.key: spec for spec in self._declared()}

    def _all(self, ctx: ListContext) -> list[dict[str, Any]]:
        rows = []
        for key, spec in self.specs.items():
            months = int(
                resolve_value(ctx.db, spec.domain, key, tenant_id=ctx.tenant_id)
            )
            rows.append(
                {
                    "id": key,
                    "what": spec.label,
                    "months": "Always" if months <= 0 else f"{months} months",
                }
            )
        return rows

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        return self._all(ctx)[query.offset : query.offset + query.per_page]

    def count(self, ctx: ListContext, query: Any) -> int:
        return len(self.specs)

    def rows(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[Any]:
        return self._all(ctx)[:limit]

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[str]:
        return list(self.specs)[:limit]

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        return {row["id"]: row for row in self._all(ctx) if row["id"] in ids}


def times_list(
    code: str,
    title: LocalizedText,
    route: str,
    specs: Sequence[SettingSpec[int]] | Callable[[], Sequence[SettingSpec[int]]],
    *,
    not_yet: LocalizedText | None = None,
) -> tuple[ListSpec, ColumnCatalogueSpec]:
    """``not_yet``: no time above 0 can be set here yet, and this says why."""
    reader = _Times(specs if callable(specs) else lambda: specs)

    def set_time(
        ctx: ListContext, record_id: str, values: Any, expected: Any = None
    ) -> str:
        if not_yet is not None and int(values["months"]) > 0:
            raise ActionRefused(not_yet)
        write_owned(
            ctx.db,
            reader.specs[record_id],
            int(values["months"]),
            command=COMMAND,
            scope=SettingScope.tenant(ctx.tenant_id),
            changed_by=SettingChangeContext(actor_party_id=UUID(ctx.actor_id)),
            reason=values["why"],
        )
        return record_id

    def column(key: str, label: str, sortable: bool = False) -> ColumnSpec:
        name = LocalizedText(f"{code}.col.{key}", label)
        return ColumnSpec(key, name, True, priority=1, sortable=sortable)

    catalogue = ColumnCatalogueSpec(
        code,
        (column("what", "What", True), column("months", "Kept")),
        default_sort="what",
        default_direction="asc",
        page_size=25,
        page_sizes=(25,),
    )

    def now(ctx: ListContext, record_id: str) -> str | None:
        row = reader.records(ctx, [record_id]).get(record_id)
        return None if row is None else row["months"]

    listed = ListSpec(
        code=code,
        title=title,
        route=route,
        read=SET_RIGHT,
        columns=code,
        reader=reader,
        version=VersionSpec(of=lambda row: row["months"], read=now),
        actions=(
            ActionSpec(
                "set",
                LocalizedText(f"{code}.set", "Set"),
                SET_RIGHT,
                set_time,
                tone="warning",
                confirm=LocalizedText(
                    f"{code}.confirm",
                    "What is older may then be removed for good. 0 keeps it always.",
                ),
                fields=(
                    ActionField(
                        "months",
                        LocalizedText(f"{code}.ask.months", "Months"),
                        "number",
                        required=True,
                    ),
                    ActionField(
                        "why",
                        LocalizedText(f"{code}.why", "Why"),
                        "text",
                        required=True,
                        max_length=200,
                    ),
                ),
                confirm_self=True,
                refusals=() if not_yet is None else (not_yet,),
            ),
        ),
    )
    return listed, catalogue


__all__ = [
    "COMMAND",
    "SET_RIGHT",
    "Held",
    "hold_over",
    "keeping_setting",
    "kept_as",
    "register_hold",
    "register_same_person",
    "removal_held",
    "times_list",
]
