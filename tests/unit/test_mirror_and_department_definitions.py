"""The two tables the people head added are defined (not run)."""

from __future__ import annotations

from dotmac_kernel.doctype import kind_of
from dotmac_learning import announcement_records  # noqa: F401  (declares it)
from dotmac_learning.delivery_models import AnnouncementDepartment
from dotmac_people import records  # noqa: F401  (declares it)
from dotmac_people.models import StaffShare


def test_the_list_for_another_application_is_defined_and_has_no_steps() -> None:
    kind = kind_of(StaffShare.__table__)
    assert kind is not None and not kind.lifecycle.actions
    assert kind.read == "people.staff_share.read"


def test_who_an_announcement_is_for_is_read_by_who_changes_them() -> None:
    kind = kind_of(AnnouncementDepartment.__table__)
    assert kind is not None and kind.parent == "announcement_id"
    assert kind.read == "learning.announcement.change"
