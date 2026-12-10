"""``accounting.posting.*`` settings: declarations, defaults and pure validators.

Mapping rules are settings with defaults (design sections 3 and 5.8). This module
only DECLARES them, like ``dotmac_expenses.settings``: nothing is registered at
import time, because the Starter assembly does not compose accounting and a
registered spec naming an undeclared domain would fail the assembly's own
declaration gate. The adopting assembly calls ``register_posting_settings`` once
(after installing the module manifest, which declares the domain).

``rules.<owner>``, ``enabled.<owner>`` and ``output_tax_timing`` are written
only through the accounting commands in ``posting_config`` (they run
database-aware validators); ``command_owned_keys`` lists them so a generic
settings editor can exclude them.

Defaults are product defaults and fail closed: no rule is mapped (the intake
waits ``account_unmapped``), nothing is enabled, VAT is due at issue. A
deployment's seed values (for example Dotmac's cash-basis timing) are deployment
configuration, never defaults here.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from typing import Any, Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

from dotmac_accounting.contracts import PostingConfigRefused

DOMAIN: Final = SettingDomain("accounting.posting")

AT_ISSUE: Final = "at_issue"
ON_SETTLEMENT: Final = "on_settlement"
TIMINGS: Final = frozenset({AT_ISSUE, ON_SETTLEMENT})

NEXT_OPEN_PERIOD: Final = "next_open_period"
HOLD: Final = "hold"

_OWNER = re.compile(r"^[a-z][a-z0-9_]{0,39}$")

DEFAULT_TIMING_ROWS: Final = ({"effective_from": "2000-01-01", "timing": AT_ISSUE},)
DEFAULT_HISTORY_FLOOR: Final = "2000-01-01"
DEFAULT_JOURNAL_NUMBER_PREFIX: Final = "PST-"


# ---- validators (value-only; raise ValueError, wrapped by the kernel) -------


def _validate_timezone(value: object) -> None:
    if value == "":
        return  # empty means "the tenant's display timezone" (resolved by the intake)
    try:
        ZoneInfo(str(value))
    except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
        raise ValueError("unknown IANA timezone") from exc


def _validate_iso_date(value: object) -> None:
    try:
        date.fromisoformat(str(value))
    except ValueError as exc:
        raise ValueError("expected an ISO date (YYYY-MM-DD)") from exc


def _validate_currency(value: object) -> None:
    if value != "" and re.fullmatch(r"[A-Z]{3}", str(value)) is None:
        raise ValueError("expected an ISO 4217 code (three capital letters)")


def _validate_prefix(value: object) -> None:
    if re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{0,15}", str(value)) is None:
        raise ValueError("journal number prefix: 1-16 of A-Z 0-9 _ -")


def parse_timing_rows(value: object) -> list[tuple[date, str]]:
    """Parse and validate an ``output_tax_timing`` list (strictly ascending)."""
    if not isinstance(value, Sequence) or isinstance(value, str | bytes) or not value:
        raise ValueError("output_tax_timing must be a non-empty list")
    rows: list[tuple[date, str]] = []
    for item in value:
        if not isinstance(item, Mapping) or set(item) != {"effective_from", "timing"}:
            raise ValueError("each timing row is {effective_from, timing}")
        if item["timing"] not in TIMINGS:
            raise ValueError("timing must be at_issue or on_settlement")
        try:
            rows.append(
                (date.fromisoformat(str(item["effective_from"])), item["timing"])
            )
        except ValueError as exc:
            raise ValueError("effective_from must be an ISO date") from exc
    dates = [d for d, _ in rows]
    if dates != sorted(set(dates)):
        raise ValueError("timing rows must have strictly ascending effective_from")
    return rows


def _validate_timing_rows(value: object) -> None:
    parse_timing_rows(value)


def timing_rows_to_value(rows: Iterable[tuple[date, str]]) -> list[dict[str, str]]:
    return [{"effective_from": d.isoformat(), "timing": t} for d, t in rows]


def timing_in_force(rows: Sequence[tuple[date, str]], issue_date: date) -> str:
    """The regime in force on a document's ISSUE date (its tax point).

    Fails closed when ``issue_date`` predates the first row: there is no
    regime, and guessing one would book VAT on the wrong basis.
    """
    chosen: str | None = None
    for effective_from, timing in rows:
        if effective_from <= issue_date:
            chosen = timing
    if chosen is None:
        raise PostingConfigRefused(
            "tax_timing_undefined_for_date", "issue date precedes the first timing row"
        )
    return chosen


def _validate_rules_shape(value: object) -> None:
    normalise_rules(value)


def normalise_rules(value: object) -> dict[str, Any]:
    """Shape check of a rule map; ids are UUIDs, normalised to canonical text.

    ``{role: account_id}`` for a keyless role;
    ``{role: {key_name: {value | "*": account_id}}}`` for a keyed role.
    Whether a role is keyed, which key names it allows and whether ``*`` is
    permitted are catalogue facts, checked by ``posting_config.validate_rules``.
    Resolution order (A2): the exact value under the line's mapping key, then
    that key's ``*`` where the role allows a wildcard.
    """
    from uuid import UUID

    def account(raw: object) -> str:
        try:
            return str(UUID(str(raw)))
        except ValueError as exc:
            raise ValueError("rule values must be account ids (UUID)") from exc

    if not isinstance(value, Mapping):
        raise ValueError("rules must be an object keyed by role")
    out: dict[str, Any] = {}
    for role, entry in value.items():
        if not isinstance(role, str) or not role:
            raise ValueError("rule roles must be non-empty text")
        if isinstance(entry, str):
            out[role] = account(entry)
            continue
        if not isinstance(entry, Mapping) or not entry:
            raise ValueError("each role maps to an account id or {key: {value: id}}")
        by_key: dict[str, dict[str, str]] = {}
        for key_name, values in entry.items():
            if (
                not isinstance(key_name, str)
                or not key_name
                or not isinstance(values, Mapping)
                or not values
            ):
                raise ValueError("a keyed role maps key names to {value: account id}")
            by_key[key_name] = {}
            for key_value, raw in values.items():
                if (
                    not isinstance(key_value, str)
                    or not key_value
                    or key_value != key_value.strip()
                ):
                    raise ValueError("rule key values must be non-empty text")
                by_key[key_name][key_value] = account(raw)
        out[role] = by_key
    return out


def owner_name(owner: str) -> str:
    if _OWNER.fullmatch(owner) is None:
        raise ValueError("owner must match [a-z][a-z0-9_]{0,39}")
    return owner


# ---- declarations -----------------------------------------------------------


def rules_spec(owner: str) -> SettingSpec[dict[str, Any]]:
    """``rules.<owner>``. ``inherits=False``: account ids identify one tenant's
    ledger, so no platform row may ever answer for a tenant."""
    return SettingSpec(
        domain=DOMAIN,
        key=f"rules.{owner_name(owner)}",
        value_type=SettingValueType.json,
        default={},
        label=f"Posting rules for {owner}",
        description=(
            "Maps each role a producer sends (and its key value, or * where "
            "allowed) to a ledger account id. Empty by default: every role is "
            "unmapped and the intake waits (account_unmapped). Written only "
            "through the accounting save-rules command."
        ),
        inherits=False,
        validator=_validate_rules_shape,
    )


def enabled_spec(owner: str) -> SettingSpec[bool]:
    return SettingSpec(
        domain=DOMAIN,
        key=f"enabled.{owner_name(owner)}",
        value_type=SettingValueType.boolean,
        default=False,
        label=f"Post consequences from {owner}",
        description="Off by default (inert). Facts queue at the producer while off.",
        inherits=False,
    )


POSTING_TIMEZONE: SettingSpec[str] = SettingSpec(
    domain=DOMAIN,
    key="posting_timezone",
    value_type=SettingValueType.string,
    default="",
    label="Posting timezone",
    description=(
        "IANA timezone that turns an instant into the business date. Empty "
        "means the tenant's display timezone."
    ),
    validator=_validate_timezone,
)
CLOSED_PERIOD_POLICY: SettingSpec[str] = SettingSpec(
    domain=DOMAIN,
    key="closed_period_policy",
    value_type=SettingValueType.string,
    default=NEXT_OPEN_PERIOD,
    label="Closed-period policy",
    description=(
        "next_open_period: a consequence dated in a soft-closed, locked or "
        "adjustment period posts on the first date of the next open period. "
        "hold: a soft-closed period waits; a locked period still moves."
    ),
    allowed={NEXT_OPEN_PERIOD, HOLD},
)
OUTPUT_TAX_TIMING: SettingSpec[list[Any]] = SettingSpec(
    domain=DOMAIN,
    key="output_tax_timing",
    value_type=SettingValueType.list,
    default=[dict(row) for row in DEFAULT_TIMING_ROWS],
    label="Output VAT timing",
    description=(
        "Effective-dated list of {effective_from, timing}; timing is at_issue "
        "or on_settlement. The regime in force on a document's issue date "
        "applies to it. Written only through the schedule command. Never "
        "inherited: a platform row must not answer for a tenant's periods."
    ),
    inherits=False,
    validator=_validate_timing_rows,
)
OPENING_ITEMS: SettingSpec[str] = SettingSpec(
    domain=DOMAIN,
    key="opening_items",
    value_type=SettingValueType.string,
    default="clearing",
    label="Opening items",
    description=(
        "carried: opening items already sit in a signed opening trial balance. "
        "clearing: they post against a visible clearing account."
    ),
    allowed={"carried", "clearing"},
)
SETTLE_SECONDS: SettingSpec[int] = SettingSpec(
    domain=DOMAIN,
    key="settle_seconds",
    value_type=SettingValueType.integer,
    default=300,
    label="Window settle seconds",
    min_value=0,
    max_value=86400,
)
RESUMMARIZE_DAYS: SettingSpec[int] = SettingSpec(
    domain=DOMAIN,
    key="resummarize_days",
    value_type=SettingValueType.integer,
    default=45,
    label="Re-summarise days",
    min_value=1,
    max_value=3650,
)
RESCAN_DAYS: SettingSpec[int] = SettingSpec(
    domain=DOMAIN,
    key="rescan_days",
    value_type=SettingValueType.integer,
    default=7,
    label="Rescan days",
    min_value=1,
    max_value=3650,
)
RESCAN_BATCH: SettingSpec[int] = SettingSpec(
    domain=DOMAIN,
    key="rescan_batch",
    value_type=SettingValueType.integer,
    default=24,
    label="Rescan batch size",
    min_value=1,
    max_value=1000,
)
HISTORY_FLOOR: SettingSpec[str] = SettingSpec(
    domain=DOMAIN,
    key="history_floor",
    value_type=SettingValueType.string,
    default=DEFAULT_HISTORY_FLOOR,
    label="History floor",
    description="Earliest business date the intake reconciles (ISO date).",
    validator=_validate_iso_date,
)
JOURNAL_NUMBER_PREFIX: SettingSpec[str] = SettingSpec(
    domain=DOMAIN,
    key="journal_number_prefix",
    value_type=SettingValueType.string,
    default=DEFAULT_JOURNAL_NUMBER_PREFIX,
    label="Journal number prefix",
    validator=_validate_prefix,
)
FUNCTIONAL_CURRENCY: SettingSpec[str] = SettingSpec(
    domain=DOMAIN,
    key="functional_currency",
    value_type=SettingValueType.string,
    default="",
    label="Functional currency",
    description=(
        "ISO 4217 code of the ledger's functional currency. The intake posts "
        "only consequences in this currency (rate 1); any other currency waits "
        "fx_unsupported. Empty by default: enabling a producer is refused until "
        "it is set. Frozen once the tenant has an intake row."
    ),
    validator=_validate_currency,
)
STATIC_SPECS: Final[tuple[SettingSpec[Any], ...]] = (
    POSTING_TIMEZONE,
    CLOSED_PERIOD_POLICY,
    OUTPUT_TAX_TIMING,
    OPENING_ITEMS,
    SETTLE_SECONDS,
    RESUMMARIZE_DAYS,
    RESCAN_DAYS,
    RESCAN_BATCH,
    HISTORY_FLOOR,
    JOURNAL_NUMBER_PREFIX,
    FUNCTIONAL_CURRENCY,
)

#: Settings that cannot change once the tenant has an intake row (they would
#: reinterpret evidence already received); written by ``SetFrozenPostingSetting``.
FROZEN_KEYS: Final = frozenset(
    {
        POSTING_TIMEZONE.key,
        OPENING_ITEMS.key,
        HISTORY_FLOOR.key,
        FUNCTIONAL_CURRENCY.key,
    }
)


def posting_setting_specs(owners: Iterable[str]) -> list[SettingSpec[Any]]:
    """Every spec for the given producer owners (static ones plus per-owner)."""
    specs: list[SettingSpec[Any]] = list(STATIC_SPECS)
    for owner in sorted(set(owners)):
        specs.append(rules_spec(owner))
        specs.append(enabled_spec(owner))
    return specs


def register_posting_settings(owners: Iterable[str]) -> list[SettingSpec[Any]]:
    """Register the specs (idempotent). Called by the adopting assembly."""
    specs = posting_setting_specs(owners)
    register_specs(list(specs))
    return specs


def command_owned_keys(owners: Iterable[str]) -> frozenset[tuple[str, str]]:
    """``(domain, key)`` pairs a generic settings editor must not upsert
    directly; the accounting commands own their writes."""
    keys = {(str(DOMAIN), OUTPUT_TAX_TIMING.key)}
    keys |= {(str(DOMAIN), key) for key in FROZEN_KEYS}
    for owner in owners:
        keys.add((str(DOMAIN), f"rules.{owner}"))
        keys.add((str(DOMAIN), f"enabled.{owner}"))
    return frozenset(keys)


__all__ = [
    "AT_ISSUE",
    "CLOSED_PERIOD_POLICY",
    "DOMAIN",
    "FROZEN_KEYS",
    "FUNCTIONAL_CURRENCY",
    "HISTORY_FLOOR",
    "HOLD",
    "NEXT_OPEN_PERIOD",
    "ON_SETTLEMENT",
    "OPENING_ITEMS",
    "OUTPUT_TAX_TIMING",
    "POSTING_TIMEZONE",
    "STATIC_SPECS",
    "command_owned_keys",
    "enabled_spec",
    "normalise_rules",
    "parse_timing_rows",
    "posting_setting_specs",
    "register_posting_settings",
    "rules_spec",
    "timing_in_force",
    "timing_rows_to_value",
]
