"""B1, B3 and B4 of the money reading of 6a8d1445b6. Written new, not run."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace

import pytest
from dotmac_fx_policy import service
from dotmac_kernel import display
from dotmac_kernel.modules import ModuleRegistryError, OpenWork
from dotmac_tax.manifest import module as tax


@pytest.fixture(autouse=True)
def _lagos(monkeypatch: pytest.MonkeyPatch) -> None:
    lagos = SimpleNamespace(timezone=display.zone_named("Africa/Lagos"))
    monkeypatch.setattr(display, "load_display", lambda db, tenant: lagos)


def test_a_condition_of_open_work_takes_no_value() -> None:
    with pytest.raises(ModuleRegistryError, match="takes no value"):
        OpenWork("t", "period_start <= :today", "r")
    OpenWork("t", "period_start <= CURRENT_DATE AND id::text <> ''", "r")
    assert all(":today" not in item.where for item in tax.still_open or ())


def test_a_moment_without_a_zone_is_world_time() -> None:
    moment = datetime(2030, 1, 31, 23, 30)
    tenant = uuid.uuid4()
    said = display.company_day(None, tenant, moment)
    assert said == display.company_day(None, tenant, moment.replace(tzinfo=UTC))
    assert said == date(2030, 2, 1)


@pytest.mark.parametrize(("greatest", "age"), [(7, 7), (0, 0)])
def test_a_rate_as_old_as_allowed_has_its_own_day(greatest: int, age: int) -> None:
    # a rate is kept at world midnight and asked at the end of the day
    kept = datetime(2030, 3, 10, tzinfo=UTC)
    asked = datetime.combine(kept.date() + timedelta(days=age), time.max, tzinfo=UTC)
    assert (service._rate_day(asked) - service._rate_day(kept)).days == greatest
    assert service._rate_day(kept.replace(tzinfo=None)) == date(2030, 3, 10)
