"""A person may agree an order's new total when the tax changed: the VAT and the
totals that hold it can move, and the database refuses a change of any price.

Revision ID: sa_0023_order_tax_agreed
Revises: sa_0022_yes_asked
"""

from __future__ import annotations

from alembic import op

revision = "sa_0023_order_tax_agreed"
down_revision = "sa_0022_yes_asked"
branch_labels = None
depends_on = None

_MOVES = (("sales_order_lines", "amount"), ("sales_orders", "total"))


def upgrade() -> None:
    for table, held in _MOVES:
        tax = "tax_amount" if table == "sales_order_lines" else "tax_total"
        op.execute(
            f"CREATE FUNCTION mod_sales.{table}_price_stays() RETURNS trigger "
            "LANGUAGE plpgsql AS $$ BEGIN "
            f"IF NEW.{held} - NEW.{tax} IS DISTINCT FROM OLD.{held} - OLD.{tax} THEN "
            "RAISE EXCEPTION 'the price of an order does not move'; "
            "END IF; RETURN NEW; END $$"
        )
        op.execute(
            f"CREATE TRIGGER {table}_price_stays BEFORE UPDATE ON mod_sales.{table} "
            f"FOR EACH ROW EXECUTE FUNCTION mod_sales.{table}_price_stays()"
        )
        op.execute(f"GRANT UPDATE ({tax}, {held}) ON mod_sales.{table} TO app_user")


def downgrade() -> None:
    for table, held in _MOVES:
        tax = "tax_amount" if table == "sales_order_lines" else "tax_total"
        op.execute(f"REVOKE UPDATE ({tax}, {held}) ON mod_sales.{table} FROM app_user")
        op.execute(f"DROP TRIGGER {table}_price_stays ON mod_sales.{table}")
        op.execute(f"DROP FUNCTION mod_sales.{table}_price_stays()")
