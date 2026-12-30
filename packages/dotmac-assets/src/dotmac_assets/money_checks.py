"""What the asset register should equal in the ledger: the cost of the assets
held, and what has been written off of them.

The register keeps today's standing, not a history by day: the totals are true
for today. A day before a later disposal or assessment can show a difference
that is none."""

from __future__ import annotations

from typing import Final
from uuid import UUID

from dotmac_kernel.money_checks import (
    MoneyCheck,
    MoneyRow,
    MoneyTotal,
    register_money_checks,
    register_money_totals,
)
from sqlalchemy.orm import Session

_SCHEMA: Final = "mod_assets"


def _total(code: str, amount: str, account: str, *, credit: bool) -> MoneyTotal:
    return MoneyTotal(
        code,
        9,
        "assets",
        f"""
        SELECT currency_code AS currency, {account} AS account,
               sum({amount}) AS total
        FROM {_SCHEMA}.asset_books
        WHERE tenant_id = :tenant_id AND status = 'active'
              AND {account} IS NOT NULL
        GROUP BY currency_code, {account}
        """,  # noqa: S608 - own schema and literals; values are bound
        credit=credit,
    )


#: Written off, in the two accounts the books credit it to: the runs' part on
#: the written-off account, what was impaired (and took the reserve) on the
#: impairment account, or the written-off one where there is none.
_WRITTEN_OFF: Final = MoneyTotal(
    "assets.written_off",
    9,
    "assets",
    f"""
    SELECT currency, account, sum(amount) AS total
    FROM (
        SELECT currency_code AS currency, written_off_account_id AS account,
               written_off - impaired - reserve_used AS amount
        FROM {_SCHEMA}.asset_books
        WHERE tenant_id = :tenant_id AND status = 'active'
        UNION ALL
        SELECT currency_code,
               coalesce(impairment_account_id, written_off_account_id),
               impaired + reserve_used
        FROM {_SCHEMA}.asset_books
        WHERE tenant_id = :tenant_id AND status = 'active'
    ) parts
    WHERE account IS NOT NULL
    GROUP BY currency, account
    """,  # noqa: S608 - own schema and literals; values are bound
    credit=True,
)

#: A sale's invoice books to the sale account and the disposal takes it off
#: again, so the account of every booked sale stands at nought.
_SALE_ACCOUNT: Final = MoneyTotal(
    "assets.sale_account",
    9,
    "assets",
    f"""
    SELECT b.currency_code AS currency, d.money_account_id AS account, 0 AS total
    FROM {_SCHEMA}.asset_disposals d
    JOIN {_SCHEMA}.asset_books b
      ON b.tenant_id = d.tenant_id AND b.asset_id = d.asset_id
      AND b.book_kind_id IS NULL
    WHERE d.tenant_id = :tenant_id AND d.status = 'booked' AND d.method = 'sale'
          AND d.money_account_id IS NOT NULL
    GROUP BY b.currency_code, d.money_account_id
    """,  # noqa: S608 - own schema and literals; values are bound
    credit=True,
)

TOTALS: Final = (
    _total("assets.cost", "cost", "asset_account_id", credit=False),
    _WRITTEN_OFF,
    _SALE_ACCOUNT,
)

register_money_totals(*TOTALS)

#: A book's running total cannot be locked, so it is proved: what is written off
#: is what the booked runs and impairments since the last revaluation took.
register_money_checks(
    MoneyCheck(
        "assets.book_written_off",
        9,
        "assets",
        "assets.write_off.reverse",
        "Take the wrong run or value assessment back and book it again.",
        sql=f"""
        WITH revalued AS (
            SELECT asset_id, book_kind_id AS kind, max(booked_at) AS at
            FROM {_SCHEMA}.asset_valuations
            WHERE tenant_id = :tenant_id AND status = 'booked'
                  AND way = 'revaluation'
            GROUP BY asset_id, book_kind_id
        ), taken AS (
            SELECT b.id AS book_id, l.amount
            FROM {_SCHEMA}.write_off_lines l
            JOIN {_SCHEMA}.write_off_runs r
              ON r.tenant_id = l.tenant_id AND r.id = l.run_id
            JOIN {_SCHEMA}.asset_books b
              ON b.tenant_id = l.tenant_id AND b.id = l.book_id
            LEFT JOIN revalued v ON v.asset_id = b.asset_id
              AND v.kind IS NOT DISTINCT FROM b.book_kind_id
            WHERE l.tenant_id = :tenant_id AND r.status = 'booked'
                  AND (v.at IS NULL OR r.booked_at > v.at)
            UNION ALL
            SELECT b.id, -(a.to_result + a.to_reserve)
            FROM {_SCHEMA}.asset_valuations a
            JOIN {_SCHEMA}.asset_books b
              ON b.tenant_id = a.tenant_id AND b.asset_id = a.asset_id
              AND b.book_kind_id IS NOT DISTINCT FROM a.book_kind_id
            LEFT JOIN revalued v ON v.asset_id = a.asset_id
              AND v.kind IS NOT DISTINCT FROM a.book_kind_id
            WHERE a.tenant_id = :tenant_id AND a.status = 'booked'
                  AND a.way = 'impairment'
                  AND (v.at IS NULL OR a.booked_at > v.at)
            UNION ALL
            SELECT b.id, o.written_off
            FROM {_SCHEMA}.asset_book_openings o
            JOIN {_SCHEMA}.asset_books b
              ON b.tenant_id = o.tenant_id AND b.asset_id = o.asset_id
              AND b.book_kind_id IS NOT DISTINCT FROM o.book_kind_id
            LEFT JOIN revalued v ON v.asset_id = o.asset_id
              AND v.kind IS NOT DISTINCT FROM o.book_kind_id
            WHERE o.tenant_id = :tenant_id AND o.status = 'confirmed'
                  AND v.at IS NULL
            UNION ALL
            SELECT CAST(j.key AS uuid), CAST(j.value ->> 'amount' AS numeric)
            FROM {_SCHEMA}.asset_disposals d
            CROSS JOIN LATERAL json_each(d.caught_up) j
            WHERE d.tenant_id = :tenant_id
                  AND d.status IN ('booked', 'completed')
        )
        SELECT b.asset_id AS record, b.updated_at AS since,
               b.written_off - coalesce(sum(t.amount), 0) AS amount
        FROM {_SCHEMA}.asset_books b
        LEFT JOIN taken t ON t.book_id = b.id
        WHERE b.tenant_id = :tenant_id
        GROUP BY b.id, b.asset_id, b.updated_at, b.written_off
        HAVING b.written_off <> coalesce(sum(t.amount), 0)
        """,  # noqa: S608 - own schema and literals; values are bound
    )
)


def _waiting(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    from dotmac_assets.sale import waiting_rows

    return waiting_rows(db, tenant_id)


register_money_checks(
    MoneyCheck(
        "assets.sale_waiting",
        9,
        "assets",
        "assets.disposal.book",
        "Book the disposal, take the invoice back, or reverse the disposal.",
        rows=_waiting,
        tables=(f"{_SCHEMA}.asset_disposals",),
        kind="assets.asset_disposal",
    )
)
