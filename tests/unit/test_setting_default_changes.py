"""A changed default comes with its line (D-1667): the helper and the check."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_kernel.setting_default_changes import REASON, default_changed
from dotmac_kernel.settings_models import DomainSetting, DomainSettingHistory
from sqlalchemy import select

from alembic.migration import MigrationContext
from alembic.operations import Operations
from scripts import setting_defaults as check

STEP = "0099_example"


def _run(db, *, existing: str, old: object = 0, new: object = 7) -> None:
    with Operations.context(MigrationContext.configure(db.connection())):
        default_changed("sales", "days", old, new, existing=existing, step=STEP)
    db.expire_all()


def _rows(db):
    return db.scalars(select(DomainSetting).where(DomainSetting.key == "days")).all()


def _lines(db):
    return db.scalars(
        select(DomainSettingHistory).where(DomainSettingHistory.key == "days")
    ).all()


def _platform_row(db, value: str) -> DomainSetting:
    row = DomainSetting(
        domain="sales", key="days", value_type="integer", value_text=value
    )
    db.add(row)
    db.flush()
    return row


def test_keeps_writes_the_old_value_where_there_is_an_organisation(
    db, tenant_row
) -> None:
    _run(db, existing="keeps")
    (row,) = _rows(db)
    assert (row.tenant_id, row.value_text) == (None, "0")
    (line,) = _lines(db)
    assert (line.value_before, line.value_after) == ("0", "0")
    assert line.change_reason == REASON + STEP


@pytest.mark.parametrize("existing", ["keeps", "follows"])
def test_an_installation_without_organisations_is_new(db, existing) -> None:
    _run(db, existing=existing)
    assert _rows(db) == []
    assert _lines(db) == []


def test_follows_says_it_in_the_history_and_stores_nothing(db, tenant_row) -> None:
    _run(db, existing="follows")
    assert _rows(db) == []
    (line,) = _lines(db)
    assert (line.tenant_id, line.value_before, line.value_after) == (None, "0", "7")


def test_follows_run_again_writes_no_second_line(db, tenant_row) -> None:
    _run(db, existing="follows")
    (first,) = _lines(db)
    said = (first.id, first.changed_at)
    _run(db, existing="follows")
    (line,) = _lines(db)
    assert (line.id, line.changed_at) == said


def test_a_row_the_start_wrote_gets_the_steps_line_and_stays(db, tenant_row) -> None:
    row = _platform_row(db, "0")
    db.add(
        DomainSettingHistory(
            domain="sales",
            key="days",
            setting_id=row.id,
            action="create",
            value_after="0",
            secret_changed=False,
        )
    )
    db.flush()
    _run(db, existing="keeps")
    assert [r.value_text for r in _rows(db)] == ["0"]
    assert sorted(line.change_reason or "" for line in _lines(db)) == [
        "",
        REASON + STEP,
    ]


def test_a_persons_row_is_not_touched(db, tenant_row) -> None:
    row = _platform_row(db, "3")
    db.add(
        DomainSettingHistory(
            domain="sales",
            key="days",
            setting_id=row.id,
            action="create",
            value_after="3",
            secret_changed=False,
            changed_by_party_id=uuid4(),
        )
    )
    db.flush()
    _run(db, existing="keeps")
    assert [r.value_text for r in _rows(db)] == ["3"]
    assert len(_lines(db)) == 1


@pytest.mark.parametrize(
    ("old", "new", "existing"), [(1, 1, "keeps"), (1, True, "keeps"), (1, 2, "other")]
)
def test_a_call_that_says_nothing_is_refused(db, old, new, existing) -> None:
    with pytest.raises(ValueError):
        _run(db, existing=existing, old=old, new=new)


def _register(default: object, **more: object) -> dict:
    return {
        "settings": {"sales/days": {"default": default, **more}},
        "flags": {},
        "kinds": {},
    }


def _now(default: object, **more: object) -> dict:
    return _register(default, **more)


def _call(old: object, new: object, step: str = STEP, existing="follows"):
    return check.Call(step, "sales/days", old, new, existing)


def test_a_changed_default_without_a_line_is_red() -> None:
    (found,) = check.refusals(_register(0), _now(7), [])
    assert "sales/days" in found
    assert check.refusals(_register(0), _now(7), [_call(0, 7)]) == []


def test_two_changes_between_releases_are_read_as_one() -> None:
    said = [_call(0, 3, "0099_a"), _call(3, 7, "0100_b")]
    assert check.refusals(_register(0), _now(7), said) == []


@pytest.mark.parametrize("said", [_call(1, 7), _call(0, 9)])
def test_a_line_that_says_another_value_is_red(said) -> None:
    assert check.refusals(_register(0), _now(7), [said])


def test_a_line_without_a_changed_default_is_red() -> None:
    assert check.refusals(_register(0), _now(0), [_call(0, 7)])


def test_a_released_line_is_not_read_again() -> None:
    register = {**_register(7), "released_calls": [STEP]}
    assert check.refusals(register, _now(7), [_call(0, 7)]) == []


def test_a_step_of_its_own_is_named_in_the_register() -> None:
    register = _register(True, own_step={"step": "0078", "new": False})
    assert check.refusals(register, _now(False), []) == []
    assert check.refusals(register, _now(True), [])


def test_keeps_on_a_setting_that_does_not_inherit_is_red() -> None:
    said = [_call(0, 7, existing="keeps")]
    assert check.refusals(_register(0), _now(7, inherits=False), said)


def test_write_adds_and_takes_out_but_holds_what_was_released() -> None:
    register = _register(0)
    register["settings"]["sales/gone"] = {"default": 1}
    now = _now(7)
    now["settings"]["sales/new"] = {"default": 2}
    assert check.written(register, now)["settings"] == {
        "sales/days": {"default": 0},
        "sales/new": {"default": 2},
    }


def test_a_call_is_read_from_a_step() -> None:
    source = (
        'revision = "0099_example"\n'
        "def upgrade():\n"
        '    default_changed("sales", "days", 0, 7, existing="keeps", step=revision)\n'
    )
    assert check.calls_in(source, "x.py") == [_call(0, 7, existing="keeps")]
