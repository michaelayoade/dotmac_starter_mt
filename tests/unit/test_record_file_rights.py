"""Who may open the files on a plan and on a contract (D-1175, D-1176), and
whose name the list of all files shows. Written new, not run.
"""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_files import access
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_people import manifest as people
from dotmac_people import records
from dotmac_performance import manifest as performance
from dotmac_staff_workspace.packs import standard_pack


def _contract_pages() -> Any:
    (item,) = (
        one for one in people._RESOURCES if one.model is records.EmploymentContract
    )
    return item


@pytest.mark.parametrize(
    ("item", "right"),
    [
        (lambda: performance._PLAN_PAGES, "performance.health.read"),
        (_contract_pages, "people.private.read"),
    ],
)
@pytest.mark.parametrize("has_right", [True, False])
def test_the_files_and_their_names_ask_the_right_as_well(
    monkeypatch: pytest.MonkeyPatch, item: Any, right: str, has_right: bool
) -> None:
    item = item()
    monkeypatch.setattr(access, "loaded_resources", lambda: (item,))
    monkeypatch.setattr(access, "active_contributions", lambda _point: ())
    asked: dict[str, Any] = {
        "scope": TenantScope(uuid4()),
        "record_type": item.code,
        "record_id": uuid4(),
        "person_id": uuid4(),
        "holds": lambda code: has_right or code != right,
    }
    db: Any = SimpleNamespace(begin_nested=nullcontext)

    assert access.may_list_files(db, **asked) is has_right
    if not has_right:
        link = SimpleNamespace(record_type=item.code, record_id=asked["record_id"])
        monkeypatch.setattr(access, "active_links", lambda *a, **k: (link,))
        assert not access.may_see_file(db, file_id=uuid4(), **asked)


@pytest.mark.parametrize(("may", "hidden"), [(False, True), (True, False)])
def test_in_the_list_of_all_files_a_private_name_asks_the_records_rule(
    monkeypatch: pytest.MonkeyPatch, may: bool, hidden: bool
) -> None:
    private, plain = uuid4(), uuid4()
    rows = [
        (private, "performance.improvement_plan", uuid4()),
        (plain, "made.up_kind", uuid4()),
    ]
    db = SimpleNamespace(execute=lambda _query: SimpleNamespace(all=lambda: rows))
    monkeypatch.setattr(
        access,
        "_checks",
        lambda record_type, held: [] if record_type == "made.up_kind" else [None],
    )
    monkeypatch.setattr(access, "loaded_resources", lambda: ())
    monkeypatch.setattr(
        access, "may_list_files", stand_in(access.may_list_files, lambda *a, **k: may)
    )

    found = access.private_names(
        db,  # type: ignore[arg-type]
        TenantScope(uuid4()),
        [private, plain],
        SimpleNamespace(person_id=uuid4(), holds=lambda _code: False),  # type: ignore[arg-type]
    )

    assert found == ({private} if hidden else set())


def test_health_is_given_by_name_to_the_hr_manager_and_administrator_alone() -> None:
    held = {
        role.slug
        for role in standard_pack().roles
        if "performance.health.read" in role.rights
    }

    assert held == {"admin", "hr_manager"}


@pytest.mark.parametrize("sees_record", [True, False])
def test_in_that_list_the_further_rights_are_not_enough_without_the_record(
    monkeypatch: pytest.MonkeyPatch, sees_record: bool
) -> None:
    # D-1210
    item = performance._PLAN_PAGES
    file_id = uuid4()
    rows = [(file_id, item.code, uuid4())]
    db = SimpleNamespace(execute=lambda _query: SimpleNamespace(all=lambda: rows))
    monkeypatch.setattr(access, "loaded_resources", lambda: (item,))
    monkeypatch.setattr(access, "active_contributions", lambda _point: ())
    monkeypatch.setattr(
        access, "may_list_files", stand_in(access.may_list_files, lambda *a, **k: True)
    )
    monkeypatch.setattr(
        access,
        "_may_see_record",
        stand_in(access._may_see_record, lambda *a, **k: sees_record),
    )

    found = access.private_names(
        db,  # type: ignore[arg-type]
        TenantScope(uuid4()),
        [file_id],
        SimpleNamespace(person_id=uuid4(), holds=lambda _code: True),  # type: ignore[arg-type]
    )

    assert found == (set() if sees_record else {file_id})
