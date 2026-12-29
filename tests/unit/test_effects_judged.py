"""An effect a rule may run is judged by the same words as an action."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from dotmac_kernel.automation_port import Effect, effects, may_a_rule, offer_effect
from dotmac_kernel.command_guard import (
    RuleWriteRefused,
    by_rule,
    close_to_rules,
    rule_closed,
)
from dotmac_kernel.doctype import KindError


def _effect(code: str, right: str) -> Effect:
    return Effect(code, "Made up", right, (), lambda *args: "")


@pytest.mark.parametrize(
    ("code", "right"),
    [
        ("made.approve", "made.work"),
        ("made.refund", "made.work"),
        ("made.post_entry", "made.work"),
        ("made.note", "made.bank"),
        ("made.note", "admin.roles.manage"),
    ],
)
def test_no_rule_may_be_offered_money_approvals_or_rights(
    code: str, right: str
) -> None:
    with pytest.raises(KindError):
        offer_effect(_effect(code, right))
    assert code not in effects() or effects()[code].right != right
    assert not may_a_rule(_effect(code, right))


def test_an_ordinary_one_passes() -> None:
    assert may_a_rule(_effect("made.tag", "inbox.work"))


@pytest.mark.parametrize(
    "table", ["party_role_grants", "roles", "domain_settings", "auth_sessions"]
)
def test_an_innocent_effect_that_writes_what_it_may_not_is_refused(
    table: str,
) -> None:
    """A planted effect with a harmless name and right writes all the same."""
    money = sa.Table("made_up_money", sa.MetaData(), sa.Column("id", sa.Integer))
    close_to_rules([_module(money)])
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql(f"CREATE TABLE {table} (id integer)")
        connection.exec_driver_sql("CREATE TABLE made_up_money (id integer)")

    def tidy(connection: sa.Connection, target: str) -> None:
        connection.exec_driver_sql(f"INSERT INTO {target} (id) VALUES (1)")

    for target in (table, "made_up_money"):
        with engine.begin() as connection, by_rule() as tried:
            with pytest.raises(RuleWriteRefused):
                tidy(connection, target)
            assert tried == [target]
    with engine.begin() as connection:  # a person's own save is not judged
        tidy(connection, table)


@pytest.mark.parametrize(
    "code", ["payments", "money_flows", "collections", "sales", "subscriptions"]
)
def test_modules_that_decide_prices_and_charges_are_closed_whole(code: str) -> None:
    module: Any = SimpleNamespace(code=code, tables=("any_table",), money_tables=())
    assert rule_closed(module) == {"any_table"}


def test_the_accounts_customers_pay_into_are_closed_to_rules() -> None:
    module: Any = SimpleNamespace(
        code="billing", tables=("invoice_payment_choices",), money_tables=()
    )
    assert rule_closed(module) == {"invoice_payment_choices"}


def _module(table: sa.Table) -> Any:
    return SimpleNamespace(
        code="made",
        db_schema=None,
        tables=(table.name,),
        money_tables=(SimpleNamespace(table=table.name, kind="money"),),
    )
