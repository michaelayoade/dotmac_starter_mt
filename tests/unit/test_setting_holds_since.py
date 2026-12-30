"""Since when a setting's value has held (D-1667, `holds_since`)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from dotmac_kernel import settings_resolver as sr
from dotmac_kernel.settings_models import (
    DomainSetting,
    DomainSettingHistory,
    SettingChangeAction,
    SettingDomain,
    SettingValueType,
)

DAYS = sr.SettingSpec(
    domain=SettingDomain("audit"),
    key="holds_since_days",
    value_type=SettingValueType("integer"),
    default=7,
    label="Days",
)
sr.register_specs([DAYS])

LONG_AGO = datetime(2026, 1, 1, tzinfo=UTC)


def _line(db, *, action, before, after, at, tenant_id=None) -> None:
    db.add(
        DomainSettingHistory(
            tenant_id=tenant_id,
            domain=DAYS.domain,
            key=DAYS.key,
            action=action,
            value_before=before,
            value_after=after,
            secret_changed=False,
            changed_at=at,
        )
    )
    db.flush()


def test_nobody_changed_it(db) -> None:
    assert sr.holds_since(db, DAYS, tenant_id=None) is None


def test_the_line_of_a_changed_default_counts_without_a_row(db) -> None:
    """An order from last month does not lapse the day the default goes 0 to 7."""
    _line(
        db,
        action=SettingChangeAction.update,
        before="0",
        after="7",
        at=LONG_AGO,
    )
    assert sr.holds_since(db, DAYS, tenant_id=uuid4()) == LONG_AGO


def test_a_line_that_changed_nothing_does_not_move_the_date(db) -> None:
    later = LONG_AGO + timedelta(days=30)
    _line(db, action=SettingChangeAction.create, before=None, after="7", at=LONG_AGO)
    # saved again, then the start removing a row that equals the default
    _line(db, action=SettingChangeAction.update, before="7", after="7", at=later)
    _line(db, action=SettingChangeAction.delete, before="7", after="7", at=later)
    assert sr.holds_since(db, DAYS, tenant_id=None) == LONG_AGO


def test_removing_a_row_with_another_value_is_a_change(db) -> None:
    later = LONG_AGO + timedelta(days=30)
    _line(db, action=SettingChangeAction.create, before=None, after="3", at=LONG_AGO)
    _line(db, action=SettingChangeAction.delete, before="3", after="3", at=later)
    assert sr.holds_since(db, DAYS, tenant_id=None) == later


def test_only_lines_that_changed_nothing_say_nobody_knows(db) -> None:
    _line(db, action=SettingChangeAction.create, before="7", after="7", at=LONG_AGO)
    db.add(
        DomainSetting(
            domain=DAYS.domain, key=DAYS.key, value_type="integer", value_text="7"
        )
    )
    db.flush()
    assert sr.holds_since(db, DAYS, tenant_id=None) is None


def test_a_row_older_than_the_history_answers_with_its_day(db) -> None:
    db.add(
        DomainSetting(
            domain=DAYS.domain,
            key=DAYS.key,
            value_type="integer",
            value_text="3",
            updated_at=LONG_AGO,
        )
    )
    db.flush()
    assert sr.holds_since(db, DAYS, tenant_id=None) == LONG_AGO


def test_an_organisations_own_value_is_not_moved_by_the_platforms_lines(db) -> None:
    tenant_id = uuid4()
    sr.upsert_by_key(db, DAYS.domain, DAYS.key, 3, tenant_id=tenant_id)
    own = sr.holds_since(db, DAYS, tenant_id=tenant_id)
    assert own is not None
    _line(
        db,
        action=SettingChangeAction.update,
        before="7",
        after="9",
        at=own + timedelta(days=1),
    )
    assert sr.holds_since(db, DAYS, tenant_id=tenant_id) == own
