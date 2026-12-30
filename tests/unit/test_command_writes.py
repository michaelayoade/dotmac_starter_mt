"""What a command writes, read from its source. Written, not run."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import insert

from scripts.command_writes import Walk, judge


class Held:
    __table__ = SimpleNamespace(schema="mine", name="held")


def _made(ctx: object) -> None:
    Held()


def _rule(ctx: object) -> None:
    _made(ctx)


_rule.__module__ = _made.__module__ = "dotmac_made_up"


def test_a_row_made_and_not_declared_is_found() -> None:
    command = SimpleNamespace(
        name="made.up.press",
        rule=_rule,
        consequence=None,
        blocked=None,
        ground_content=None,
        bookings=lambda: (),
        find=lambda db, tenant_id, value: {},
        root=object,
        record=object,
        writes=(),
    )
    faults = judge(command, Walk({("mine", "held")}, {}))
    assert any("doesn't declare it" in fault for fault in faults)


def _worked_out(db: object) -> None:
    with db.no_autoflush:
        _made(db)


_worked_out.__module__ = _made.__module__


def _command(**parts: object) -> SimpleNamespace:
    said = {
        "name": "made.up.press",
        "rule": _rule,
        "consequence": None,
        "blocked": None,
        "ground_content": None,
        "bookings": lambda: (),
        "find": lambda db, tenant_id, value: {},
        "root": object,
        "record": object,
        "writes": (),
    }
    return SimpleNamespace(**{**said, **parts})


def test_a_preview_is_not_read_as_a_write() -> None:
    assert not judge(_command(rule=_worked_out), Walk({("mine", "held")}, {}))


def _keep(db: object, row: object) -> None:
    db.add(row)


def _loaded_and_changed(db: object) -> None:
    with db.no_autoflush:
        row = db.get(Held, 1)
        row.name = "x"


def _added_after(db: object) -> None:
    with db.no_autoflush:
        row = Held()
    db.add(row)


def _returned(db: object) -> object:
    with db.no_autoflush:
        row = Held()
        return row


def _inserted(db: object) -> None:
    with db.no_autoflush:
        db.execute(insert(Held))


def _added_elsewhere(db: object) -> None:
    with db.no_autoflush:
        row = Held()
        _keep(db, row)


def _named(row: Held) -> None:
    row.name = "x"


def _named_in_the_preview(db: object) -> None:
    with db.no_autoflush:
        row = Held()
        _named(row)


_NOT_PREVIEWS = (
    _loaded_and_changed,
    _added_after,
    _returned,
    _inserted,
    _added_elsewhere,
)
for _part in (*_NOT_PREVIEWS, _keep, _named, _named_in_the_preview):
    _part.__module__ = _made.__module__


@pytest.mark.parametrize("rule", _NOT_PREVIEWS)
def test_a_write_under_no_autoflush_is_found(rule) -> None:
    assert judge(_command(rule=rule), Walk({("mine", "held")}, {}))


def test_a_preview_may_change_the_row_it_made() -> None:
    command = _command(rule=_named_in_the_preview)
    assert not judge(command, Walk({("mine", "held")}, {}))


def test_the_rows_an_actions_step_locks_are_locked() -> None:
    def also(db: object) -> object:
        return {Held: []}

    also.__module__ = _made.__module__

    def kernels_own(step: object) -> object:
        def find(db: object, tenant_id: object, value: object) -> object:
            return step.also(db)

        find.__module__ = "dotmac_kernel.made_up"
        return find

    def change(row: Held) -> None:
        row.name = "x"

    change.__module__ = _made.__module__
    command = _command(
        rule=change,
        find=kernels_own(SimpleNamespace(also=also)),
        record=object,
        writes=(Held,),
    )
    assert not judge(command, Walk({("mine", "held")}, {}))
