"""A private list is never offered in another record's box (D-1771). Written
new, not run."""

from __future__ import annotations

import uuid

import pytest
from dotmac_accounting import dimensions
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import installed_datasets, installed_manifests
from dotmac_kernel.datasets import DatasetQuery, Use, Viewer
from dotmac_kernel.doctype_resource import loaded_resources
from dotmac_kernel.list_of import _RecordChoices
from dotmac_projects.manifest import module
from dotmac_projects.records import END_RIGHT, member_projects
from sqlalchemy.orm import Session

from tests.unit.test_leaving_list_private import (
    HOLDER,
    LEAD,
    LEAVER,
    MEMBER,
    PLANNER,
    TENANT,
    _made,
    db,  # noqa: F401  (the fixture)
)

DATA = next(one for one in module.datasets if one.code == "projects.project")
READ = "projects.project.read"


def _chosen(
    db: Session,  # noqa: F811
    person: uuid.UUID,
    record: uuid.UUID,
    *,
    box_of: str | None,
    rights: tuple[str, ...] = (READ, END_RIGHT),
    held: bool = False,
    offered: bool = True,
) -> bool:
    """Whether that box takes the record, asked by its number, as a form, a
    file and the API ask."""
    asked = DatasetQuery(
        Viewer(person, rights.__contains__, "staff", db=db),
        tuple(dict.fromkeys((DATA.key, *DATA.named_by))),
        {},
        None,
        50,
        ids=(str(record),),
        road=Use.LIST,
        offered=offered,
        kept=(str(record),) if held else (),
        chooses_for=box_of,
    )
    page = DATA.reader.page(db, TenantScope(TENANT), asked)
    return bool(page.rows)


@pytest.mark.parametrize("person", [LEAD, MEMBER, HOLDER, PLANNER])
@pytest.mark.parametrize("box_of", ["work_orders", "payables", "inventory", "", None])
def test_no_box_of_another_module_takes_a_leaving_list(
    db: Session,  # noqa: F811
    person: uuid.UUID,
    box_of: str | None,
) -> None:
    leaving = _made(db, "leaving-1", LEAVER)
    plain = _made(db, "site-1", None)
    # as for a record that doesn't exist, whatever is held
    assert not _chosen(db, person, leaving, box_of=box_of)
    assert not _chosen(db, person, uuid.uuid4(), box_of=box_of)
    assert _chosen(db, person, plain, box_of=box_of)


def test_its_own_boxes_and_reading_are_as_before(db: Session) -> None:  # noqa: F811
    leaving = _made(db, "leaving-1", LEAVER)
    # its own module's box, and reading: no choice at all
    for box_of, offered in (("projects", True), (None, False)):
        asked = {"box_of": box_of, "offered": offered}
        for person in (LEAD, MEMBER, HOLDER):
            assert _chosen(db, person, leaving, rights=(READ,), **asked)
        assert _chosen(db, PLANNER, leaving, **asked)
        assert not _chosen(db, PLANNER, leaving, rights=(READ,), **asked)


def test_what_a_record_already_holds_is_shown_as_before(
    db: Session,  # noqa: F811
) -> None:
    leaving = _made(db, "leaving-1", LEAVER)
    assert _chosen(db, MEMBER, leaving, box_of="work_orders", held=True)
    assert not _chosen(db, PLANNER, leaving, box_of="work_orders", held=True)


def test_a_member_is_not_offered_it_on_their_own_record(
    db: Session,  # noqa: F811
) -> None:
    leaving = _made(db, "leaving-1", LEAVER)
    plain = _made(db, "site-1", None)
    said = {one for one, _ in member_projects(db, TENANT, MEMBER)}
    assert str(plain) in said and str(leaving) not in said
    assert member_projects(db, TENANT, MEMBER, (str(leaving),)) == []


def test_every_box_of_another_modules_record_says_its_home() -> None:
    """A box whose home were the data's own module would take a private list."""
    import app.example.main  # noqa: F401  composes every module

    data = {one.code: one for one in installed_datasets()}
    lists = [(m.code, spec) for m in installed_manifests() for spec in m.lists]
    lists += [
        (item.code.partition(".")[0], item.kind.declared.spec)
        for item in loaded_resources()
    ]
    judged, wrong = 0, []
    for module_code, spec in lists:
        for action in spec.actions:
            for box in getattr(action, "fields", ()):
                options = box.options
                if not isinstance(options, _RecordChoices):
                    continue
                read = data.get(options.code)
                of = options.code.partition(".")[0]
                if read is None or of == module_code:
                    continue
                if getattr(read.reader, "elsewhere", None) is None:
                    continue
                judged += 1
                if options.home == of:
                    wrong.append(f"{spec.code}: {action.code}.{box.name}")
    assert judged and not wrong


def test_a_following_dimension_takes_no_leaving_list(
    db: Session,  # noqa: F811
) -> None:
    """D-1782."""
    leaving = _made(db, "leaving-1", LEAVER)
    plain = _made(db, "site-1", None)
    found = dimensions._records(db, TENANT, DATA)
    assert plain in found and leaving not in found
    assert dimensions._records(db, TENANT, DATA, (str(leaving),)) == {}
