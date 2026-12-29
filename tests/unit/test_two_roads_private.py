"""A project another application names by its number is asked of projects, so a
private list is never matched (D-1783). Written new, not run."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from dotmac_procurement import their_orders
from dotmac_projects.manifest import module
from dotmac_work_orders import their_work
from sqlalchemy.orm import Session

from tests.unit.test_leaving_list_private import (
    LEAVER,
    TENANT,
    _made,
    db,  # noqa: F401  (the fixture)
)

DATA = next(one for one in module.datasets if one.code == "projects.project")


def _order(db: Session, number: uuid.UUID) -> Any:  # noqa: F811
    return their_orders._project(db, TENANT, str(number))


def _visit(db: Session, number: uuid.UUID) -> Any:  # noqa: F811
    return their_work.ours(db, TENANT, {str(number)})


@pytest.mark.parametrize("road", [_order, _visit])
def test_only_a_project_others_may_name_is_found(
    db: Session,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    road: Any,
) -> None:
    for owner in (their_orders, their_work):
        monkeypatch.setattr(owner, "installed_record", lambda _: DATA)
    plain = _made(db, "site-1", None)
    leaving = _made(db, "leaving-1", LEAVER)

    found = road(db, plain)
    assert (found.id, found.code, found.name) == (plain, "site-1", "Project site-1")
    # a leaving list answers as a number nothing has
    assert road(db, leaving) is None
    assert road(db, uuid.uuid4()) is None
