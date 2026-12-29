"""Stock's money checks (one list with the exceptions page)."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.money_checks import (
    MoneyCheck,
    MoneyTotal,
    register_money_checks,
    register_money_totals,
)

from dotmac_inventory.accounts import GROUPED_STOCK_SQL
from dotmac_inventory.models import SCHEMA

TOTALS: Final = (
    MoneyTotal(
        "inventory.stock",
        8,
        "inventory",
        f"""
        {GROUPED_STOCK_SQL}
        SELECT m.currency_code AS currency,
               coalesce(i.stock_account, g.account, s.stock_account) AS account,
               sum(m.value_delta) AS total
        FROM {SCHEMA}.stock_movements m
        JOIN {SCHEMA}.items i ON i.tenant_id = m.tenant_id AND i.id = m.item_id
        JOIN {SCHEMA}.stock_posting_accounts s
          ON s.tenant_id = m.tenant_id AND s.books
        LEFT JOIN grouped g ON g.id = i.category_id
        -- a movement's instant is noon UTC of the day its document says
        WHERE m.tenant_id = :tenant_id
          AND m.occurred_at
              < (CAST(:day AS date) + 1)::timestamp AT TIME ZONE 'UTC'
        GROUP BY m.currency_code,
                 coalesce(i.stock_account, g.account, s.stock_account)
        """,  # noqa: S608 - own schema and literals; values are bound
    ),
)

CHECKS: Final = (
    MoneyCheck(
        "inventory.balance_is_its_movements",
        8,
        "inventory",
        "inventory.stock_movement.book",
        "Count the stock and book the difference.",
        f"""
        SELECT b.item_id AS record,
               NULL::timestamptz AS since,
               b.total_value - coalesce(sum(m.value_delta), 0) AS amount
        FROM {SCHEMA}.stock_balances b
        LEFT JOIN {SCHEMA}.stock_movements m
          ON m.tenant_id = b.tenant_id AND m.item_id = b.item_id
         AND m.warehouse_id = b.warehouse_id
        WHERE b.tenant_id = :tenant_id
        GROUP BY b.item_id, b.warehouse_id, b.quantity_on_hand, b.total_value
        HAVING b.quantity_on_hand <> coalesce(sum(m.quantity_delta), 0)
            OR b.total_value <> coalesce(sum(m.value_delta), 0)
        """,  # noqa: S608 - own schema and literals; values are bound
        kind="inventory.item",
    ),
    MoneyCheck(
        "inventory.lot_is_its_movements",
        8,
        "inventory",
        "inventory.stock_movement.book",
        "Count the lot and book the difference.",
        f"""
        SELECT b.lot_id || ' ' || b.warehouse_id AS record,
               NULL::timestamptz AS since,
               b.quantity_on_hand - coalesce(sum(m.quantity_delta), 0) AS amount
        FROM {SCHEMA}.lot_balances b
        LEFT JOIN {SCHEMA}.stock_movements m
          ON m.tenant_id = b.tenant_id AND m.lot_id = b.lot_id
         AND m.warehouse_id = b.warehouse_id
        WHERE b.tenant_id = :tenant_id
        GROUP BY b.lot_id, b.warehouse_id, b.quantity_on_hand
        HAVING b.quantity_on_hand <> coalesce(sum(m.quantity_delta), 0)
        """,  # noqa: S608 - own schema and literals; values are bound
    ),
    MoneyCheck(
        "inventory.held_is_its_reservations",
        8,
        "inventory",
        "inventory.reservation.manage",
        "Release the holds of this item in this warehouse and reserve again.",
        f"""
        SELECT b.item_id || ' ' || b.warehouse_id AS record,
               NULL::timestamptz AS since,
               b.quantity_reserved - coalesce(sum(r.quantity_reserved
                 - r.quantity_fulfilled - r.quantity_released), 0) AS amount
        FROM {SCHEMA}.stock_balances b
        LEFT JOIN {SCHEMA}.stock_reservations r
          ON r.tenant_id = b.tenant_id AND r.item_id = b.item_id
         AND r.warehouse_id = b.warehouse_id
         AND r.status IN ('reserved', 'partially_fulfilled', 'short')
        WHERE b.tenant_id = :tenant_id
        GROUP BY b.item_id, b.warehouse_id, b.quantity_reserved
        HAVING b.quantity_reserved <> coalesce(sum(r.quantity_reserved
                 - r.quantity_fulfilled - r.quantity_released), 0)
        """,  # noqa: S608 - own schema and literals; values are bound
    ),
)

register_money_checks(*CHECKS)
register_money_totals(*TOTALS)

__all__ = ["CHECKS"]
