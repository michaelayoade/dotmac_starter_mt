"""What the declared workforce forms refuse."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_workforce import records


def _ctx(row: object) -> SimpleNamespace:
    return SimpleNamespace(
        tenant_id=row.tenant_id,
        db=SimpleNamespace(get=lambda *a, **k: row),
    )


def test_availability_said_by_leave_is_not_withdrawn_here() -> None:
    row = SimpleNamespace(
        tenant_id=uuid4(), source_reference="people.leave:made-up", withdrawn_at=None
    )
    with pytest.raises(ConflictError):
        records._withdraw(_ctx(row), str(uuid4()), {})


@pytest.mark.parametrize("values", [{"weight": 101}, {"weight": -1}])
def test_a_share_of_work_stays_in_range(values: dict[str, int]) -> None:
    row = SimpleNamespace(tenant_id=uuid4(), weight=1, role=None, available=True)
    with pytest.raises(ConflictError):
        records._change_member(_ctx(row), uuid4(), values)


@pytest.mark.parametrize("level", [None, 0, 6])
def test_a_skill_level_is_one_to_five(level: int | None) -> None:
    with pytest.raises(ConflictError):
        records._level({"proficiency": level})


def test_an_end_is_said_once_and_the_record_stays() -> None:
    row = SimpleNamespace(tenant_id=uuid4(), ended_on=None)
    end = records._end(object)
    end(_ctx(row), str(uuid4()), {"end_day": "2030-01-31"})
    assert str(row.ended_on) == "2030-01-31"
    with pytest.raises(ConflictError):
        end(_ctx(row), str(uuid4()), {"end_day": "2030-02-28"})
