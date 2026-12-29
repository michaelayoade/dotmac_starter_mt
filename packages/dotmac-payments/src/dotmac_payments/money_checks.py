"""Provider payouts that do not fit the payments (the exceptions page)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Final
from uuid import UUID

from dotmac_kernel.money_checks import MoneyCheck, MoneyRow, register_money_checks
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_models import SettingValueType
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    register_specs,
    resolve_strict,
)
from sqlalchemy import text
from sqlalchemy.orm import Session

from dotmac_payments import purposes
from dotmac_payments.contracts import PaymentPurpose
from dotmac_payments.given_back import given_back
from dotmac_payments.models import SCHEMA

PAYOUT_WITHIN_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("payments"),
    key="payout_within_days",
    value_type=SettingValueType.integer,
    default=3,
    label="Days within which a provider pays out a payment",
)
PAYOUT_MOST_KEPT_PERCENT: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("payments"),
    key="payout_most_kept_percent",
    value_type=SettingValueType.integer,
    default=5,
    label="Most a provider may keep of a payout (percent)",
)
REPORT_OPEN_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("payments"),
    key="report_open_days",
    value_type=SettingValueType.integer,
    default=3,
    label="Days a provider report may stay open before it is an exception",
)
register_specs([PAYOUT_WITHIN_DAYS, PAYOUT_MOST_KEPT_PERCENT, REPORT_OPEN_DAYS])


@dataclass(frozen=True, slots=True)
class _Kept(MoneyCheck):
    """Its query takes ``:percent``."""

    def find(self, db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
        percent = resolve_strict(
            db, PAYOUT_MOST_KEPT_PERCENT, scope=SettingScope.tenant(tenant_id)
        )
        rows = db.execute(
            text(self.sql), {"tenant_id": tenant_id, "percent": int(percent)}
        )
        return tuple(MoneyRow(str(r.record), r.since, r.amount) for r in rows)


@dataclass(frozen=True, slots=True)
class _Waiting(MoneyCheck):
    """Its query takes ``:latest``: open since before then."""

    def find(self, db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
        days = resolve_strict(
            db, REPORT_OPEN_DAYS, scope=SettingScope.tenant(tenant_id)
        )
        latest = datetime.now(UTC) - timedelta(days=int(days))
        rows = db.execute(text(self.sql), {"tenant_id": tenant_id, "latest": latest})
        return tuple(MoneyRow(str(r.record), r.since, r.amount) for r in rows)


@dataclass(frozen=True, slots=True)
class _Aged(MoneyCheck):
    """Payments not paid out. Its query takes ``:latest``, the time the setting
    allows until, and names each payment's ``provider``. One given back in full
    is left out: no payout may ever name it (D-1943)."""

    def find(self, db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
        days = resolve_strict(
            db, PAYOUT_WITHIN_DAYS, scope=SettingScope.tenant(tenant_id)
        )
        latest = datetime.now(UTC) - timedelta(days=int(days))
        rows = db.execute(
            text(self.sql), {"tenant_id": tenant_id, "latest": latest}
        ).all()
        back: dict[UUID, Decimal] = {}
        for provider in {r.provider for r in rows}:
            back |= given_back(db, tenant_id, provider=provider)
        return tuple(
            MoneyRow(str(r.record), r.since, r.amount)
            for r in rows
            if back.get(r.record, Decimal(0)) < r.amount
        )


@dataclass(frozen=True, slots=True)
class _Unowned(MoneyCheck):
    """Its query takes ``:known``, the released words and the contributed ones."""

    def find(self, db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
        known = {str(purpose) for purpose in PaymentPurpose}
        known |= {
            p.code for p in purposes.contributed() if isinstance(p, purposes.Purpose)
        }
        rows = db.execute(
            text(self.sql), {"tenant_id": tenant_id, "known": sorted(known)}
        )
        return tuple(MoneyRow(str(r.record), r.since, r.amount) for r in rows)


CHECKS: Final = (
    _Unowned(
        "payments.purpose_unowned",
        0,
        "payments",
        "payments.reference.change",
        "Find which module takes this kind of payment, and switch it on.",
        f"""
        SELECT id AS record, opened_at AS since, requested_amount AS amount
        FROM {SCHEMA}.payment_intents
        WHERE tenant_id = :tenant_id AND NOT (purpose = ANY(:known))
        """,  # noqa: S608 - own schema and literals; values are bound
    ),
    MoneyCheck(
        "payments.payout_line_unmatched",
        0,
        "payments",
        "payments.payout.record",
        "Record the missing payment, or ask the provider.",
        f"""
        SELECT l.payout_id AS record, min(p.recorded_at) AS since,
               sum(l.gross_amount) AS amount
        FROM {SCHEMA}.provider_payout_lines l
        JOIN {SCHEMA}.provider_payouts p
          ON p.tenant_id = l.tenant_id AND p.id = l.payout_id
        LEFT JOIN {SCHEMA}.payment_confirmations c
          ON c.tenant_id = l.tenant_id AND c.provider_type = l.provider_type
         AND c.external_reference = l.external_reference
         AND c.currency_code = p.currency_code
         AND c.confirmed_amount = l.gross_amount
        WHERE l.tenant_id = :tenant_id AND NOT l.withdrawn
          AND (c.id IS NULL OR EXISTS (
              -- the reference was also said by another merchant account
              SELECT 1 FROM {SCHEMA}.provider_reports r
              WHERE r.tenant_id = l.tenant_id AND r.closed_at IS NULL
                AND r.kind = 'another_account'
                AND r.provider_type = l.provider_type
                AND r.external_reference = l.external_reference))
        GROUP BY l.payout_id
        """,  # noqa: S608 - own schema and literals; values are bound
    ),
    # What was kept is what the payments come to less what was taken off for
    # money given back, plus what was paid back for refunds that failed, less
    # what was paid out. The percent is of the payments; a payout with none
    # keeps nothing.
    _Kept(
        "payments.payout_keeps_too_much",
        0,
        "payments",
        "payments.payout.record",
        "Ask the provider what it kept.",
        f"""
        SELECT p.id AS record, p.recorded_at AS since,
               coalesce(sum(l.gross_amount), 0) - p.taken_off + p.brought_back
                   - p.net_amount AS amount
        FROM {SCHEMA}.provider_payouts p
        LEFT JOIN {SCHEMA}.provider_payout_lines l
          ON l.tenant_id = p.tenant_id AND l.payout_id = p.id
        WHERE p.tenant_id = :tenant_id AND p.withdrawn_at IS NULL
        GROUP BY p.id, p.recorded_at, p.net_amount, p.taken_off, p.brought_back
        HAVING coalesce(sum(l.gross_amount), 0) - p.taken_off + p.brought_back
                   < p.net_amount
            OR (coalesce(sum(l.gross_amount), 0) - p.taken_off + p.brought_back
                   - p.net_amount) * 100
               > coalesce(sum(l.gross_amount), 0) * :percent
        """,  # noqa: S608 - own schema and literals; values are bound
    ),
    MoneyCheck(
        "payments.taken_off_not_back",
        0,
        "payments",
        "payments.payout.record",
        "Ask the provider when it pays this failed refund back.",
        f"""
        SELECT id AS record, ended_at AS since, amount + loss AS amount
        FROM {SCHEMA}.provider_returns
        WHERE tenant_id = :tenant_id AND ended_as = 'failed'
          AND taken_off_in IS NOT NULL AND brought_back_in IS NULL
        """,  # noqa: S608 - own schema and literals; values are bound
    ),
    MoneyCheck(
        "payments.merchant_account_unanswered",
        0,
        "payments",
        "payments.provider_report.close",
        "Say whether this connection is the same merchant account.",
        f"""
        SELECT id AS record, seen_at AS since, 0 AS amount
        FROM {SCHEMA}.provider_accounts asked
        WHERE tenant_id = :tenant_id AND answer IS NULL AND NOT EXISTS (
            SELECT 1 FROM {SCHEMA}.provider_accounts later
            WHERE later.tenant_id = asked.tenant_id
              AND later.provider_type = asked.provider_type
              AND later.connection_id = asked.connection_id
              AND later.seen_at > asked.seen_at)
        """,  # noqa: S608 - own schema and literals; values are bound
    ),
    _Waiting(
        "payments.provider_report_open",
        0,
        "payments",
        "payments.provider_report.close",
        "Look at what the provider said, do what it needs, and close it.",
        f"""
        SELECT id AS record, seen_at AS since, amount
        FROM {SCHEMA}.provider_reports
        WHERE tenant_id = :tenant_id AND closed_at IS NULL
          AND seen_at <= :latest
        """,  # noqa: S608 - own schema and literals; values are bound
    ),
    # Only for a provider whose payouts are recorded here.
    _Aged(
        "payments.payment_not_paid_out",
        0,
        "payments",
        "payments.payout.record",
        "Record the payout, or ask the provider.",
        f"""
        SELECT c.id AS record, c.observed_at AS since,
               c.confirmed_amount AS amount, c.provider_type AS provider
        FROM {SCHEMA}.payment_confirmations c
        WHERE c.tenant_id = :tenant_id AND c.observed_at <= :latest
          AND c.observed_at >= (
              SELECT min(p.recorded_at) FROM {SCHEMA}.provider_payouts p
              WHERE p.tenant_id = c.tenant_id
                AND p.provider_type = c.provider_type
                AND p.withdrawn_at IS NULL)
          AND NOT EXISTS (
              SELECT 1 FROM {SCHEMA}.provider_payout_lines l
              WHERE l.tenant_id = c.tenant_id
                AND l.provider_type = c.provider_type
                AND l.external_reference = c.external_reference
                AND NOT l.withdrawn)
        """,  # noqa: S608 - own schema and literals; values are bound
    ),
)

register_money_checks(*CHECKS)

__all__ = ["CHECKS", "PAYOUT_MOST_KEPT_PERCENT", "PAYOUT_WITHIN_DAYS"]
