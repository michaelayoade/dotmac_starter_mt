"""The start removes the defaults an earlier start stored, and nothing else."""

from __future__ import annotations

import logging
from uuid import uuid4

import pytest
from dotmac_kernel import settings_resolver as sr
from dotmac_kernel.module_choice import DOMAIN as INSTALLATION
from dotmac_kernel.module_choice import MODULES_OFF
from dotmac_kernel.settings_models import (
    DomainSetting,
    DomainSettingHistory,
    SettingDomain,
    SettingValueType,
)
from dotmac_settings_admin import seed
from sqlalchemy import select

AUDIT = SettingDomain("audit")


def _spec(key: str, **more: object) -> sr.SettingSpec:
    spec = sr.SettingSpec(
        domain=AUDIT,
        key=key,
        value_type=SettingValueType("integer"),
        default=7,
        label="Days",
        **more,
    )
    sr.register_specs([spec])
    return spec


@pytest.fixture
def start(db, monkeypatch):
    """The start, on the test's session."""

    class _Session:
        def __enter__(self):
            return db

        def __exit__(self, *exc: object) -> None:
            db.flush()

    class _Runtime:
        def platform_session(self):
            return _Session()

    monkeypatch.setattr(seed, "resolve_database_runtime", _Runtime)

    def run(*specs: sr.SettingSpec) -> None:
        monkeypatch.setattr(seed, "all_specs", lambda: list(specs))
        seed.clear_stored_defaults()

    return run


def _as_the_old_start(db, spec: sr.SettingSpec, value: object) -> None:
    sr.ensure_by_key(db, spec.domain, spec.key, value, tenant_id=None)


def _value(db, spec: sr.SettingSpec) -> str | None:
    return db.scalar(
        select(DomainSetting.value_text).where(
            DomainSetting.tenant_id.is_(None), DomainSetting.key == spec.key
        )
    )


@pytest.mark.parametrize("stored", [7, 3])
def test_a_stored_default_goes_and_the_declared_one_holds(db, start, stored) -> None:
    """Also an OLD default: nobody chose it."""
    spec = _spec(f"clear_stored_{stored}")
    _as_the_old_start(db, spec, stored)
    start(spec)
    assert _value(db, spec) is None
    assert sr.resolve(db, spec, tenant_id=None) == 7
    start(spec)  # a second start finds nothing


@pytest.mark.parametrize(
    "who",
    [
        None,
        sr.SettingChangeContext(actor_party_id=uuid4()),
        sr.SettingChangeContext(reason="chosen"),
    ],
)
def test_a_save_stays_also_when_it_equals_the_default(db, start, who) -> None:
    spec = _spec("clear_saved")
    sr.upsert_by_key(db, AUDIT, spec.key, 7, tenant_id=None, changed_by=who)
    start(spec)
    assert _value(db, spec) == "7"


def test_a_stored_default_somebody_changed_stays(db, start) -> None:
    spec = _spec("clear_changed")
    _as_the_old_start(db, spec, 7)
    sr.upsert_by_key(db, AUDIT, spec.key, 7, tenant_id=None)
    start(spec)
    assert _value(db, spec) == "7"


def test_a_value_changed_without_a_line_stays(db, start) -> None:
    spec = _spec("clear_rewritten")
    _as_the_old_start(db, spec, 7)
    db.scalars(
        select(DomainSetting).where(DomainSetting.key == spec.key)
    ).one().value_text = "9"
    db.flush()
    start(spec)
    assert _value(db, spec) == "9"


def test_a_row_without_history_stays(db, start) -> None:
    spec = _spec("clear_no_history")
    db.add(
        DomainSetting(domain=AUDIT, key=spec.key, value_type="integer", value_text="7")
    )
    db.flush()
    start(spec)
    assert _value(db, spec) == "7"


def test_a_command_owned_setting_and_an_organisations_row_stay(
    db, start, tenant_row
) -> None:
    owned = _spec("clear_owned", owned_by="audit.switch", change_in="Audit")
    mine = _spec("clear_organisation")
    _as_the_old_start(db, owned, 7)
    sr.ensure_by_key(db, AUDIT, mine.key, 7, tenant_id=tenant_row.id)
    start(owned, mine)
    assert _value(db, owned) == "7"
    assert (
        db.scalar(select(DomainSetting.value_text).where(DomainSetting.key == mine.key))
        == "7"
    )


def test_a_switched_off_module_stays_off(db, start) -> None:
    """Its rows are saved by no person and look like the start's."""
    assert MODULES_OFF.domain == INSTALLATION
    _as_the_old_start(db, MODULES_OFF, "sales")
    start(MODULES_OFF)
    assert _value(db, MODULES_OFF) == "sales"


def test_the_removal_is_in_the_history(db, start) -> None:
    spec = _spec("clear_said")
    _as_the_old_start(db, spec, 7)
    start(spec)
    reasons = db.scalars(
        select(DomainSettingHistory.change_reason).where(
            DomainSettingHistory.key == spec.key
        )
    ).all()
    assert seed.NOT_STORED in reasons


def test_a_removal_that_changes_what_runs_is_said_with_both_values(
    db, start, caplog
) -> None:
    old, same = _spec("clear_told_old"), _spec("clear_told_same")
    _as_the_old_start(db, old, 3)
    _as_the_old_start(db, same, 7)
    with caplog.at_level(logging.WARNING, logger=seed.logger.name):
        start(old, same)
    (told,) = (r for r in caplog.records if r.name == seed.logger.name)
    assert told.args == ("audit", old.key, 3, 7)
