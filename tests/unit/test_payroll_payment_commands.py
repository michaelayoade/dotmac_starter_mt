"""The commands of a payroll payment: rights, books and the one move."""

from __future__ import annotations

from importlib import import_module

from dotmac_payroll import payment_commands as commands
from dotmac_payroll.manifest import module


def test_each_press_keeps_its_right() -> None:
    assert commands.RECORD.permission == "payroll.run.pay"
    assert commands.TAKE_BACK.permission == "payroll.payment.take_back"
    assert commands.PART_BACK.permission == "payroll.run.pay"
    asked, _ = commands.asked(None, commands.RECORD, "payroll.statutory.pay")  # type: ignore[arg-type]
    assert asked.permission == "payroll.statutory.pay"


def test_recording_books_and_taking_back_reverses() -> None:
    assert not commands.RECORD.booking.reverses
    assert commands.TAKE_BACK.booking.reverses
    assert commands.TAKE_BACK.booking.kind == commands.RECORD.booking.kind
    assert commands.TAKE_BACK.move.from_states == ("recorded",)
    assert commands.PART_BACK.booking.kind == "salary_return"


def test_an_entry_is_what_the_rule_left() -> None:
    asked, press = commands.asked(None, commands.RECORD)  # type: ignore[arg-type]
    assert asked.booking.entry(None, None, None) is None
    press.made.append(object())  # type: ignore[arg-type]
    assert asked.booking.entry(None, None, None) is press.made[0]


def test_every_payroll_table_that_holds_money_has_its_place() -> None:
    written = {
        model.__tablename__
        for command in (commands.RECORD, commands.TAKE_BACK, commands.PART_BACK)
        for model in command.writes
    }
    assert written <= set(module.lock_order)


def test_payments_and_what_they_settle_are_written_by_commands_only() -> None:
    road = {item.table for item in module.money_tables if item.status == "road"}
    assert road == {
        "payroll_payments",
        "payroll_liability_settlements",
        "payroll_settlement_reversals",
    }
    migration = import_module(
        "dotmac_payroll.migrations.versions.py_0008_road_payments"
    )
    assert set(migration._TABLES) == road
    # every road table has a command that declares it
    written = {
        model.__tablename__
        for command in (commands.RECORD, commands.TAKE_BACK, commands.PART_BACK)
        for model in command.writes
    }
    assert road <= written
