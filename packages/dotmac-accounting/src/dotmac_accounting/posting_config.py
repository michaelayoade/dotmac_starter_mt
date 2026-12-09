"""Governed writes of posting rules and output-VAT timing, with their validators.

The generic settings editor never upserts ``rules.<owner>`` or
``output_tax_timing`` directly: these commands run the database-aware checks of
design sections 3 and 5.8 first (refuse at save), then write through the kernel
settings writer so history, actor and reason are recorded. They add/flush only:
no session is created, nothing is committed.

Refusal codes (``PostingConfigRefused.code``): ``role_not_in_catalogue``,
``wildcard_not_allowed``, ``rule_key_invalid``, ``account_not_found``,
``account_not_postable``, ``account_class_not_allowed``,
``unknown_tax_code``, ``tax_timing_mapping_conflict``,
``tu_mapping_without_settlement_timing``, ``deferred_tax_balance_open``,
``tax_timing_not_future_period_start``, ``tax_timing_not_withdrawable``,
``dual_control_mechanism_undecided``.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import date, datetime
from typing import Protocol, runtime_checkable
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.idempotency import execute_once, fingerprint_of
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import (
    SettingChangeContext,
    resolve_strict,
    upsert_by_key,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_accounting.contracts import (
    AccountKind,
    PeriodStatus,
    PostingConfigRefused,
    SavePostingRules,
    ScheduleOutputTaxTiming,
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
    RULES_DUAL_CONTROL,
    TIMINGS,
    normalise_rules,
    parse_timing_rows,
    rules_spec,
    timing_rows_to_value,
)

TAX_CODE_KEY = "tax_code_id"

Rules = dict[str, dict[str, str]]


@runtime_checkable
class TaxKeyDirectory(Protocol):
    """Assembly-bound read port onto the tax module's published read contract.

    Accounting never imports dotmac-tax; the assembly supplies this.
    """

    def is_known_tax_key(self, db: Session, tenant_id: UUID, value: str) -> bool: ...


def rules_digest(rules: Mapping[str, Mapping[str, str]]) -> str:
    return hashlib.sha256(
        canonical_json_bytes(
            {r: dict(sorted(m.items())) for r, m in sorted(rules.items())}
        )
    ).hexdigest()


def rules_approval_reference(owner: str, rules: Mapping[str, Mapping[str, str]]) -> str:
    """``posting_rules:<owner>@<rules_sha12>``: recorded on every journal."""
    return f"posting_rules:{owner}@{rules_digest(rules)[:12]}"


def timing_digest(rows: list[tuple[date, str]]) -> str:
    return hashlib.sha256(canonical_json_bytes(timing_rows_to_value(rows))).hexdigest()


# ---- validators ------------------------------------------------------------


def _require_no_dual_control(db: Session, tenant_id: UUID) -> None:
    if resolve_strict(db, RULES_DUAL_CONTROL, scope=SettingScope.tenant(tenant_id)):
        raise PostingConfigRefused(
            "dual_control_mechanism_undecided",
            "rules_dual_control is on but no enforcement mechanism is decided",
        )


def validate_rules(
    db: Session,
    tenant_id: UUID,
    rules: Rules,
    catalogue: RoleCatalogue,
    tax_keys: TaxKeyDirectory,
) -> None:
    """Per-owner checks that do not depend on timing."""
    account_ids = {UUID(a) for mapping in rules.values() for a in mapping.values()}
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
    for role, mapping in sorted(rules.items()):
        spec = catalogue.roles.get(role)
        if spec is None:
            raise PostingConfigRefused("role_not_in_catalogue", role)
        for key, account_id in sorted(mapping.items()):
            if key == WILDCARD:
                # A keyless role maps through its single "*" entry (provisional
                # shape, see the PR's open questions); only a keyed role's
                # wildcard is governed by ``wildcard_allowed``.
                if spec.mapping_keys and not spec.wildcard_allowed:
                    raise PostingConfigRefused("wildcard_not_allowed", role)
            elif not spec.mapping_keys:
                raise PostingConfigRefused("rule_key_invalid", f"{role}: keyless role")
            elif TAX_CODE_KEY in spec.mapping_keys and not tax_keys.is_known_tax_key(
                db, tenant_id, key
            ):
                raise PostingConfigRefused("unknown_tax_code", f"{role}:{key}")
            found = accounts.get(UUID(account_id))
            if found is None:
                raise PostingConfigRefused("account_not_found", f"{role}:{key}")
            account, category = found
            if (
                not account.is_active
                or not account.posting_allowed
                or account.kind is not AccountKind.POSTING
            ):
                raise PostingConfigRefused("account_not_postable", f"{role}:{key}")
            if not spec.admits_class(category.account_class):
                raise PostingConfigRefused("account_class_not_allowed", f"{role}:{key}")


def _phase_maps(
    rules: Rules, catalogue: RoleCatalogue
) -> tuple[dict[str, str], dict[str, str]]:
    deferred: dict[str, str] = {}
    due: dict[str, str] = {}
    for role, spec in catalogue.roles.items():
        target = {"deferred": deferred, "due": due}.get(spec.tax_phase or "")
        if target is not None:
            target.update(rules.get(role, {}))
    return deferred, due


def check_timing_mapping(
    timing_rows: list[tuple[date, str]], rules: Rules, catalogue: RoleCatalogue
) -> None:
    """Design 5.8: the role mapping must agree with the timing setting."""
    deferred, due = _phase_maps(rules, catalogue)
    if not any(spec.tax_phase for spec in catalogue.roles.values()):
        return
    if any(timing == ON_SETTLEMENT for _, timing in timing_rows):
        for key in sorted(set(deferred) | set(due)):
            if deferred.get(key) is None or deferred[key] == due.get(key):
                raise PostingConfigRefused("tax_timing_mapping_conflict", key)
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
            raise PostingConfigRefused("deferred_tax_balance_open", key)


def _read_rules(db: Session, tenant_id: UUID, owner: str) -> Rules:
    return normalise_rules(
        resolve_strict(db, rules_spec(owner), scope=SettingScope.tenant(tenant_id))
    )


def _read_timing(db: Session, tenant_id: UUID) -> list[tuple[date, str]]:
    return parse_timing_rows(
        resolve_strict(db, OUTPUT_TAX_TIMING, scope=SettingScope.tenant(tenant_id))
    )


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
        _require_no_dual_control(session, tenant_id)
        rules = normalise_rules(command.rules)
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
    overrides: Mapping[str, Mapping[str, Mapping[str, str]]] | None,
) -> dict[str, Rules]:
    out: dict[str, Rules] = {}
    for owner in sorted(catalogues.owners()):
        if overrides and owner in overrides:
            out[owner] = normalise_rules(overrides[owner])
        else:
            out[owner] = _read_rules(db, tenant_id, owner)
    return out


def _rows_of(result: Mapping[str, object]) -> list[dict[str, str]]:
    rows = result["rows"]
    if not isinstance(rows, list):
        raise PostingConfigRefused("replay_result_invalid")
    return [dict(row) for row in rows]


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
    after the business date of every posted or waiting intake row; anything else
    is refused ``tax_timing_not_future_period_start``. Existing rows are never
    edited. A switch moves no balance and generates no journal: each document
    keeps the regime in force on its issue date.
    """
    payload = command.fingerprint_payload()
    tenant_id = scope.tenant_id

    def operation(session: Session) -> Mapping[str, object]:
        _require_no_dual_control(session, tenant_id)
        if command.timing not in TIMINGS:
            raise PostingConfigRefused("tax_timing_invalid", command.timing)
        rows = _read_timing(session, tenant_id)
        period = _period_starting(session, tenant_id, command.effective_from)
        latest_business = session.scalar(
            select(func.max(PostingIntakeRow.business_date)).where(
                PostingIntakeRow.tenant_id == tenant_id,
                PostingIntakeRow.state.in_(("posted", "waiting")),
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
        new_rows = [*rows, (command.effective_from, command.timing)]
        owner_rules = _all_owner_rules(session, tenant_id, catalogues, command.rules)
        context = _context(
            str(payload["reason"]), str(payload["actor"]), command.actor_party_id
        )
        for owner, rules in owner_rules.items():
            catalogue = catalogues.get(owner)
            validate_rules(session, tenant_id, rules, catalogue, tax_keys)
            check_timing_mapping(new_rows, rules, catalogue)
            if command.rules and owner in command.rules:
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
    idempotency_key: str,
    idempotency_expires_at: datetime | None,
) -> list[dict[str, str]]:
    """Withdraw a scheduled row while its fiscal period is still FUTURE.

    The baseline (first) row is never withdrawable. The remaining list must
    still agree with every owner's mapping.
    """
    payload = command.fingerprint_payload()
    tenant_id = scope.tenant_id

    def operation(session: Session) -> Mapping[str, object]:
        _require_no_dual_control(session, tenant_id)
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
        remaining = [r for i, r in enumerate(rows) if i != index]
        for owner, rules in _all_owner_rules(
            session, tenant_id, catalogues, None
        ).items():
            check_timing_mapping(remaining, rules, catalogues.get(owner))
        value = timing_rows_to_value(remaining)
        upsert_by_key(
            session,
            DOMAIN,
            OUTPUT_TAX_TIMING.key,
            value,
            tenant_id=tenant_id,
            changed_by=_context(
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


__all__ = [
    "AT_ISSUE",
    "TaxKeyDirectory",
    "check_deferred_balances",
    "check_timing_mapping",
    "rules_approval_reference",
    "rules_digest",
    "save_posting_rules",
    "schedule_output_tax_timing",
    "timing_digest",
    "validate_rules",
    "withdraw_output_tax_timing",
]
