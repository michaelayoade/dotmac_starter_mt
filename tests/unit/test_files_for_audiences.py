"""A file is closed to anyone but staff unless marked. Not run: testing is off."""

from types import SimpleNamespace
from uuid import uuid4

from dotmac_files.access import may_see_file_as


def test_staff_are_not_answered_here() -> None:
    ctx = SimpleNamespace(audience="staff")
    assert not may_see_file_as(
        ctx,  # type: ignore[arg-type]
        record_type="subscription",
        record_id=uuid4(),
        file_id=uuid4(),
    )


def test_the_portal_road_is_the_files_one() -> None:
    import dotmac_files.web as web
    from dotmac_kernel.record_files import record_files_road

    road = record_files_road()
    assert road is not None and road.hand_over is web._their_download


def test_a_file_is_shared_only_by_its_own_right() -> None:
    from dotmac_files.lists import FILE_KIND, SHARE

    share = next(a for a in FILE_KIND.declared.spec.actions if a.code == "share")
    assert share.permission == SHARE
