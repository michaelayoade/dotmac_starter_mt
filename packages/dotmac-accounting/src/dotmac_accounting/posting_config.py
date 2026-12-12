"""Governed writes of posting rules and output-VAT timing, with their validators.

The generic settings editor never upserts ``rules.<owner>`` or
``output_tax_timing`` directly: these commands run the database-aware checks of
design sections 3 and 5.8 first (refuse at save), then write through the kernel
settings writer so history, actor and reason are recorded. They add/flush only:
no session is created, nothing is committed.

Rule-map shape: ``{role: account_id}`` for a keyless role;
``{role: {key_name: {value | "*": account_id}}}`` for a keyed role. Tax-phase
maps are keyed by ``(key_name, value)``, so the two key namespaces never collide.

Refusal codes (``PostingConfigRefused.code``): ``role_not_in_catalogue``,
``wildcard_not_allowed``, ``rule_key_invalid``, ``account_not_found``,
``account_not_postable``, ``account_class_not_allowed``,
``unknown_tax_code``, ``tax_timing_mapping_conflict``,
``tu_mapping_without_settlement_timing``, ``deferred_tax_balance_open``,
``tax_timing_not_future_period_start``, ``tax_timing_not_withdrawable``,
``tax_timing_invalid``, ``baseline_not_allowed_intake_exists``,
``baseline_not_allowed_owner_enabled``,
``rule_shape_invalid``.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import date, datetime
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.idempotency import execute_once, fingerprint_of
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import (
    SettingChangeContext,
    resolve_strict,
    upsert_by_key,
)
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from dotmac_accounting.contracts import (
    AccountKind,
    PeriodStatus,
    PostingConfigRefused,
    SavePostingRules,
    ScheduleOutputTaxTiming,
    SetOutputTaxTimingBaseline,
    WithdrawOutputTaxTiming,
)
from dotmac_accounting.models import (
    Account,
    AccountCategory,
    FiscalPeriod,
    PostedLedgerLine,
    PostingIntakeRow,
)
from dotmac_accounting.posting_catalogue import (
    WILDCARD,
    RoleCatalogue,
    RoleCatalogueRegistry,
)
from dotmac_accounting.posting_contract import canonical_json_bytes
from dotmac_accounting.posting_settings import (
    AT_ISSUE,
    DOMAIN,
    ON_SETTLEMENT,
    OUTPUT_TAX_TIMING,
    TIMINGS,
    enabled_spec,
    normalise_rules,
    parse_timing_rows,
    rules_spec,
    timing_rows_to_value,
)

TAX_CODE_KEY = "tax_code_id"

#: Normalised rule map (see ``normalise_rules``).
Rules = dict[str, Any]
#: One mapping entry: (role, key_name | None, key_value | None, account id).
Entry = tuple[str, str | None, str | None, str]


@runtime_checkable
class TaxKeyDirectory(Protocol):
    """Assembly-bound read port onto the tax module's published read contract.

    Accounting never imports dotmac-tax; the assembly supplies this.
    """

    def is_known_tax_key(self, db: Session, tenant_id: UUID, value: str) -> bool: ...


def rules_digest(rules: Mapping[str, object]) -> str:
    return hashlib.sha256(canonical_json_bytes(rules)).hexdigest()


def rules_approval_reference(owner: str, rules: Mapping[str, object]) -> str:
    """``posting_rules:<owner>@<rules_sha12>``: recorded on every journal."""
    return f"posting_rules:{owner}@{rules_digest(rules)[:12]}"


def timing_digest(rows: list[tuple[date, str]]) -> str:
    return hashlib.sha256(canonical_json_bytes(timing_rows_to_value(rows))).hexdigest()


def _normalise(raw: object) -> Rules:
    try:
        return normalise_rules(raw)
    except ValueError as exc:
        raise PostingConfigRefused("rule_shape_invalid", str(exc)) from None


def _entries(rules: Rules) -> list[Entry]:
    out: list[Entry] = []
    for role, entry in sorted(rules.items()):
        if isinstance(entry, str):
            out.append((role, None, None, entry))
        else:
            for key_name, values in sorted(entry.items()):
                for value, account in sorted(values.items()):
                    out.append((role, key_name, value, account))
    return out


# ---- validators ------------------------------------------------------------


def validate_rules(
    db: Session,
    tenant_id: UUID,
    rules: Rules,
    catalogue: RoleCatalogue,
    tax_keys: TaxKeyDirectory,
) -> None:
    """Per-owner checks that do not depend on timing."""
    entries = _entries(rules)
    account_ids = {UUID(account) for *_, account in entries}
    accounts: dict[UUID, tuple[Account, AccountCategory]] = {}
    if account_ids:
        for account, category in db.execute(
            select(Account, AccountCategory)
            .join(
                AccountCategory,
                (AccountCategory.tenant_id == Account.tenant_id)
                & (AccountCategory.id == Account.category_id),
            )
            .where(Account.tenant_id == tenant_id, Account.id.in_(account_ids))
        ):
            accounts[account.id] = (account, category)
    for role, key_name, key_value, account_id in entries:
        spec = catalogue.roles.get(role)
        if spec is None:
            raise PostingConfigRefused("role_not_in_catalogue", role)
        label = f"{role}:{key_name}:{key_value}"
        if spec.mapping_keys:
            if key_name is None or key_name not in spec.mapping_keys:
                raise PostingConfigRefused("rule_key_invalid", label)
            if key_value == WILDCARD:
                if not spec.wildcard_allowed:
                    raise PostingConfigRefused("wildcard_not_allowed", role)
            elif key_name == TAX_CODE_KEY and not tax_keys.is_known_tax_key(
                db, tenant_id, str(key_value)
            ):
                raise PostingConfigRefused("unknown_tax_code", label)
        elif key_name is not None:
            raise PostingConfigRefused("rule_key_invalid", f"{role}: keyless role")
        found = accounts.get(UUID(account_id))
        if found is None:
            raise PostingConfigRefused("account_not_found", label)
        account, category = found
        if (
            not account.is_active
            or not account.posting_allowed
            or account.kind is not AccountKind.POSTING
        ):
            raise PostingConfigRefused("account_not_postable", label)
        if not spec.admits_class(category.account_class):
            raise PostingConfigRefused("account_class_not_allowed", label)


def _phase_maps(
    rules: Rules, catalogue: RoleCatalogue
) -> tuple[dict[tuple[str, str], str], dict[tuple[str, str], str]]:
    """Deferred and due maps keyed by ``(key_name, value)``."""
    deferred: dict[tuple[str, str], str] = {}
    due: dict[tuple[str, str], str] = {}
    for role, key_name, key_value, account in _entries(rules):
        spec = catalogue.roles.get(role)
        if spec is None or key_name is None or key_value is None:
            continue
        target = {"deferred": deferred, "due": due}.get(spec.tax_phase or "")
        if target is not None:
            target[(key_name, key_value)] = account
    return deferred, due


def check_timing_mapping(
    timing_rows: list[tuple[date, str]], rules: Rules, catalogue: RoleCatalogue
) -> None:
    """Design 5.8: the role mapping must agree with the timing setting."""
    if not any(spec.tax_phase for spec in catalogue.roles.values()):
        return
    deferred, due = _phase_maps(rules, catalogue)
    if any(timing == ON_SETTLEMENT for _, timing in timing_rows):
        for key in sorted(set(deferred) | set(due)):
            if deferred.get(key) is None or deferred[key] == due.get(key):
                raise PostingConfigRefused("tax_timing_mapping_conflict", ":".join(key))
    elif deferred:
        raise PostingConfigRefused("tu_mapping_without_settlement_timing", "")


def _has_balance(db: Session, tenant_id: UUID, account_id: UUID) -> bool:
    debit, credit = db.execute(
        select(
            func.coalesce(func.sum(PostedLedgerLine.debit), 0),
            func.coalesce(func.sum(PostedLedgerLine.credit), 0),
        ).where(
            PostedLedgerLine.tenant_id == tenant_id,
            PostedLedgerLine.account_id == account_id,
        )
    ).one()
    return bool(debit != credit)


def check_deferred_balances(
    db: Session,
    tenant_id: UUID,
    old: Rules,
    new: Rules,
    catalogue: RoleCatalogue,
) -> None:
    """Removing or repointing a deferred-tax mapping is refused while the old
    account still carries a posted balance."""
    old_deferred, _ = _phase_maps(old, catalogue)
    new_deferred, _ = _phase_maps(new, catalogue)
    for key, account in sorted(old_deferred.items()):
        if new_deferred.get(key) != account and _has_balance(
            db, tenant_id, UUID(account)
        ):
            raise PostingConfigRefused("deferred_tax_balance_open", ":".join(key))


def _read_rules(db: Session, tenant_id: UUID, owner: str) -> Rules:
    return normalise_rules(
        resolve_strict(db, rules_spec(owner), scope=SettingScope.tenant(tenant_id))
    )


def _read_timing(db: Session, tenant_id: UUID) -> list[tuple[date, str]]:
    return parse_timing_rows(
        resolve_strict(db, OUTPUT_TAX_TIMING, scope=SettingScope.tenant(tenant_id))
    )


def wake_waiting_rows(db: Session, tenant_id: UUID, owner: str | None = None) -> None:
    """A rule or timing change re-evaluates waiting rows on the next retry pass
    (design 2.2): clear their backoff. Writes only ``next_attempt_at``."""
    stmt = (
        update(PostingIntakeRow)
        .where(
            PostingIntakeRow.tenant_id == tenant_id, PostingIntakeRow.state == "waiting"
        )
        .values(next_attempt_at=None)
    )
    if owner is not None:
        stmt = stmt.where(PostingIntakeRow.owner == owner)
    db.execute(stmt)


def _context(reason: str, actor: str, party: UUID | None) -> SettingChangeContext:
    return SettingChangeContext(
        actor_party_id=party, reason=f"{reason} [actor={actor}]"
    )


# ---- commands --------------------------------------------------------------


def _write_rules(
    db: Session,
    tenant_id: UUID,
    owner: str,
    rules: Rules,
    context: SettingChangeContext,
) -> None:
    upsert_by_key(
        db,
        DOMAIN,
        rules_spec(owner).key,
        rules,
        tenant_id=tenant_id,
        changed_by=context,
    )


def save_posting_rules(
    db: Session,
    *,
    scope: TenantScope,
    command: SavePostingRules,
    catalogues: RoleCatalogueRegistry,
    tax_keys: TaxKeyDirectory,
    idempotency_key: str,
    idempotency_expires_at: datetime | None,
) -> str:
    """Validate and save ``rules.<owner>``; returns its ``posting_rules:`` reference.

    A change after first use is allowed and affects only rows not yet posted.
    """
    payload = command.fingerprint_payload()
    tenant_id = scope.tenant_id
    owner = str(payload["owner"])

    def operation(session: Session) -> Mapping[str, object]:
        from dotmac_accounting.service import _tenant_lock

        _tenant_lock(session, tenant_id)  # exclusive: a configuration command
        rules = _normalise(command.rules)
        catalogue = catalogues.get(owner)
        validate_rules(session, tenant_id, rules, catalogue, tax_keys)
        check_timing_mapping(_read_timing(session, tenant_id), rules, catalogue)
        check_deferred_balances(
            session, tenant_id, _read_rules(session, tenant_id, owner), rules, catalogue
        )
        _write_rules(
            session,
            tenant_id,
            owner,
            rules,
            _context(
                str(payload["reason"]), str(payload["actor"]), command.actor_party_id
            ),
        )
        wake_waiting_rows(session, tenant_id, owner)
        return {"reference": rules_approval_reference(owner, rules)}

    outcome = execute_once(
        db,
        tenant_id=tenant_id,
        scope="accounting.save_posting_rules",
        key=idempotency_key,
        operation=operation,
        fingerprint=fingerprint_of(payload),
        expires_at=idempotency_expires_at,
    )
    return str(outcome.result["reference"])


def _period_starting(db: Session, tenant_id: UUID, day: date) -> FiscalPeriod | None:
    return db.scalar(
        select(FiscalPeriod).where(
            FiscalPeriod.tenant_id == tenant_id,
            FiscalPeriod.start_date == day,
            FiscalPeriod.is_adjustment.is_(False),
        )
    )


def _all_owner_rules(
    db: Session,
    tenant_id: UUID,
    catalogues: RoleCatalogueRegistry,
    overrides: Mapping[str, Mapping[str, object]] | None,
) -> dict[str, Rules]:
    out: dict[str, Rules] = {}
    for owner in sorted(catalogues.owners()):
        if overrides and owner in overrides:
            out[owner] = _normalise(overrides[owner])
        else:
            out[owner] = _read_rules(db, tenant_id, owner)
    return out


def _rows_of(result: Mapping[str, object]) -> list[dict[str, str]]:
    rows = result["rows"]
    if not isinstance(rows, list):
        raise PostingConfigRefused("replay_result_invalid")
    return [dict(row) for row in rows]


def _commit_timing(
    session: Session,
    tenant_id: UUID,
    *,
    new_rows: list[tuple[date, str]],
    overrides: Mapping[str, Mapping[str, object]] | None,
    catalogues: RoleCatalogueRegistry,
    tax_keys: TaxKeyDirectory | None,
    context: SettingChangeContext,
) -> list[dict[str, str]]:
    """Validate ``new_rows`` against every owner's mapping (supplied rule maps
    replace the stored ones, in this transaction), then write rules and timing.

    Takes the exclusive tenant configuration lock first, so a timing change can
    never race an intake delivery (R1b nit f; PR 1235 review B-1)."""
    from dotmac_accounting.service import _tenant_lock

    _tenant_lock(session, tenant_id)
    owner_rules = _all_owner_rules(session, tenant_id, catalogues, overrides)
    for owner, rules in owner_rules.items():
        catalogue = catalogues.get(owner)
        supplied = bool(overrides) and owner in (overrides or {})
        if supplied:
            if tax_keys is None:
                raise PostingConfigRefused("tax_directory_required", owner)
            validate_rules(session, tenant_id, rules, catalogue, tax_keys)
        check_timing_mapping(new_rows, rules, catalogue)
        if supplied:
            check_deferred_balances(
                session,
                tenant_id,
                _read_rules(session, tenant_id, owner),
                rules,
                catalogue,
            )
            _write_rules(session, tenant_id, owner, rules, context)
    value = timing_rows_to_value(new_rows)
    upsert_by_key(
        session,
        DOMAIN,
        OUTPUT_TAX_TIMING.key,
        value,
        tenant_id=tenant_id,
        changed_by=context,
    )
    wake_waiting_rows(session, tenant_id)
    return value


def schedule_output_tax_timing(
    db: Session,
    *,
    scope: TenantScope,
    command: ScheduleOutputTaxTiming,
    catalogues: RoleCatalogueRegistry,
    tax_keys: TaxKeyDirectory,
    idempotency_key: str,
    idempotency_expires_at: datetime | None,
) -> list[dict[str, str]]:
    """Append an effective-dated timing row (design 5.8); returns the new list.

    ``effective_from`` must be the first day of a fiscal period still FUTURE and
    after the business date of every received, posted or waiting intake row;
    anything else is refused ``tax_timing_not_future_period_start``. Existing
    rows are never edited. A switch moves no balance and generates no journal:
    each document keeps the regime in force on its issue date.
    """
    payload = command.fingerprint_payload()
    tenant_id = scope.tenant_id

    def operation(session: Session) -> Mapping[str, object]:
        from dotmac_accounting.service import _tenant_lock

        # before the "after every posted or waiting row" read below: a delivery
        # in flight must commit first, a new one waits for this command
        _tenant_lock(session, tenant_id)
        if command.timing not in TIMINGS:
            raise PostingConfigRefused("tax_timing_invalid", command.timing)
        rows = _read_timing(session, tenant_id)
        period = _period_starting(session, tenant_id, command.effective_from)
        latest_business = session.scalar(
            select(func.max(PostingIntakeRow.business_date)).where(
                PostingIntakeRow.tenant_id == tenant_id,
                PostingIntakeRow.state.in_(("received", "posted", "waiting")),
            )
        )
        if (
            period is None
            or period.status is not PeriodStatus.FUTURE
            or command.effective_from <= rows[-1][0]
            or (
                latest_business is not None
                and command.effective_from <= latest_business
            )
        ):
            raise PostingConfigRefused(
                "tax_timing_not_future_period_start", command.effective_from.isoformat()
            )
        value = _commit_timing(
            session,
            tenant_id,
            new_rows=[*rows, (command.effective_from, command.timing)],
            overrides=command.rules,
            catalogues=catalogues,
            tax_keys=tax_keys,
            context=_context(
                str(payload["reason"]), str(payload["actor"]), command.actor_party_id
            ),
        )
        return {"rows": value}

    outcome = execute_once(
        db,
        tenant_id=tenant_id,
        scope="accounting.schedule_output_tax_timing",
        key=idempotency_key,
        operation=operation,
        fingerprint=fingerprint_of(payload),
        expires_at=idempotency_expires_at,
    )
    return _rows_of(outcome.result)


def withdraw_output_tax_timing(
    db: Session,
    *,
    scope: TenantScope,
    command: WithdrawOutputTaxTiming,
    catalogues: RoleCatalogueRegistry,
    tax_keys: TaxKeyDirectory,
    idempotency_key: str,
    idempotency_expires_at: datetime | None,
) -> list[dict[str, str]]:
    """Withdraw a scheduled row while its fiscal period is still FUTURE.

    The baseline (first) row is never withdrawable. The remaining list must
    still agree with every owner's mapping; ``command.rules`` replaces rule
    maps in the same transaction, so a deferred-tax mapping set for the
    withdrawn row can go with it.
    """
    payload = command.fingerprint_payload()
    tenant_id = scope.tenant_id

    def operation(session: Session) -> Mapping[str, object]:
        from dotmac_accounting.service import _tenant_lock

        _tenant_lock(session, tenant_id)
        rows = _read_timing(session, tenant_id)
        period = _period_starting(session, tenant_id, command.effective_from)
        index = next(
            (i for i, (d, _) in enumerate(rows) if d == command.effective_from), None
        )
        if (
            index is None
            or index == 0
            or period is None
            or period.status is not PeriodStatus.FUTURE
        ):
            raise PostingConfigRefused(
                "tax_timing_not_withdrawable", command.effective_from.isoformat()
            )
        value = _commit_timing(
            session,
            tenant_id,
            new_rows=[r for i, r in enumerate(rows) if i != index],
            overrides=command.rules,
            catalogues=catalogues,
            tax_keys=tax_keys,
            context=_context(
                str(payload["reason"]), str(payload["actor"]), command.actor_party_id
            ),
        )
        return {"rows": value}

    outcome = execute_once(
        db,
        tenant_id=tenant_id,
        scope="accounting.withdraw_output_tax_timing",
        key=idempotency_key,
        operation=operation,
        fingerprint=fingerprint_of(payload),
        expires_at=idempotency_expires_at,
    )
    return _rows_of(outcome.result)


def set_output_tax_timing_baseline(
    db: Session,
    *,
    scope: TenantScope,
    command: SetOutputTaxTimingBaseline,
    catalogues: RoleCatalogueRegistry,
    tax_keys: TaxKeyDirectory,
    idempotency_key: str,
    idempotency_expires_at: datetime | None,
) -> list[dict[str, str]]:
    """Replace the whole timing list while the tenant has NO intake row.

    Explicit widening of the future-period-start rule (R1, Q7): with no intake
    row for any owner nothing has been posted or is waiting through the intake,
    so no document has yet taken a regime. Validated with the supplied rules in
    the same transaction. Once any intake row exists this is refused
    ``baseline_not_allowed_intake_exists`` and only ``schedule`` applies.
    """
    payload = command.fingerprint_payload()
    tenant_id = scope.tenant_id

    def operation(session: Session) -> Mapping[str, object]:
        # Serialise with ``set_posting_enabled`` (same tenant-row lock) and
        # refuse while ANY owner is enabled: intake rows can only appear for an
        # enabled owner, so "no row and none enabled" cannot be raced by a first
        # delivery (R1b nit f; the intake refuses rows for a disabled owner).
        from dotmac_accounting.service import _tenant_lock

        _tenant_lock(session, tenant_id)
        for owner in sorted(catalogues.owners()):
            if resolve_strict(
                session, enabled_spec(owner), scope=SettingScope.tenant(tenant_id)
            ):
                raise PostingConfigRefused("baseline_not_allowed_owner_enabled", owner)
        if session.scalar(
            select(func.count())
            .select_from(PostingIntakeRow)
            .where(PostingIntakeRow.tenant_id == tenant_id)
        ):
            raise PostingConfigRefused("baseline_not_allowed_intake_exists")
        try:
            new_rows = parse_timing_rows(timing_rows_to_value(list(command.rows)))
        except ValueError as exc:
            raise PostingConfigRefused("tax_timing_invalid", str(exc)) from None
        value = _commit_timing(
            session,
            tenant_id,
            new_rows=new_rows,
            overrides=command.rules,
            catalogues=catalogues,
            tax_keys=tax_keys,
            context=_context(
                str(payload["reason"]), str(payload["actor"]), command.actor_party_id
            ),
        )
        return {"rows": value}

    outcome = execute_once(
        db,
        tenant_id=tenant_id,
        scope="accounting.set_output_tax_timing_baseline",
        key=idempotency_key,
        operation=operation,
        fingerprint=fingerprint_of(payload),
        expires_at=idempotency_expires_at,
    )
    return _rows_of(outcome.result)


__all__ = [
    "AT_ISSUE",
    "TaxKeyDirectory",
    "check_deferred_balances",
    "check_timing_mapping",
    "rules_approval_reference",
    "rules_digest",
    "save_posting_rules",
    "schedule_output_tax_timing",
    "set_output_tax_timing_baseline",
    "timing_digest",
    "wake_waiting_rows",
    "validate_rules",
    "withdraw_output_tax_timing",
]
