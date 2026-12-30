"""A file on a project's page is refused to whoever hasn't the right; a person's
own picture is shown and taken away; a CV sent on the public page is opened by
HR and by nobody else. Written new, not run.

A stored file that is gone is in test_files_kept.py.

The picture is given by the function the route calls; the application by the
function the public page calls.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from io import BytesIO
from uuid import UUID

import pytest
from dotmac_files import pictures, web
from dotmac_files.models import TenantFileLink
from dotmac_kernel.doctype_resource import staff_files_open
from dotmac_kernel.list_action import ActionNotFound
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_people import recruitment_public
from dotmac_people import settings as people_settings
from dotmac_people.records import JobApplication
from PIL import Image
from sqlalchemy import select

from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast

_BOSS = ("first administrator", "staff")
_LEAD = ("lead", "team_lead")
_OFFICER = ("officer", "hr_officer")
_MANAGER = ("hr manager", "hr_manager")
_PDF = b"%PDF-1.4\n% made up\nstartxref\n0\n%%EOF\n"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _download(
    cast: Cast, who: tuple[str, str], record_type: str, record: UUID, file_id: UUID
) -> int:
    """What the download address answers this person."""
    person = cast.hired(*who)
    with cast.acting(*who) as ctx:
        return web.files_download(
            record_type,
            record,
            file_id,
            db=ctx.db,
            tenant=ctx.db.get(Tenant, ctx.tenant_id),
            party=ctx.db.get(Party, person),
        ).status_code


@pytest.mark.journey("E76")
def test_a_projects_file_is_for_who_may_see_it(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    lead = cast.hired(*_LEAD)
    with cast.acting(*_LEAD) as ctx:
        make(
            ctx,
            held,
            f"{key}:project",
            "project",
            "project",
            given={
                "code": f"F{held.run[:6]}",
                "name": "Made-up move",
                "owner_id": str(lead),
                "template_id": "",
                "project_type_id": "",
                "customer_id": "",
                "about_id": "",
            },
        )
    road, item = record_files_road(), kind("project")
    assert road is not None and road.add is not None
    record = UUID(held.ids["project"])
    with cast.acting(*_LEAD) as ctx:

        def open_(lock: bool) -> None:
            staff_files_open(ctx, item, record, lock=lock)

        open_(False)
        file_id = road.add(ctx, item.code, record, [_PDF], open_)
    with (
        pytest.raises(ActionNotFound),
        cast.acting("passer-by", "staff") as ctx,
    ):
        staff_files_open(ctx, item, record, lock=False)
    assert _download(cast, ("passer-by", "staff"), item.code, record, file_id) == 404
    assert _download(cast, _LEAD, item.code, record, file_id) == 200


@pytest.mark.journey("E76")
def test_a_persons_picture_is_shown_and_taken_away(cast: Cast) -> None:
    worker = cast.hired("worker", "staff")
    with cast.acting(*_BOSS) as ctx:
        upsert_by_key(
            ctx.db,
            pictures.STAFF_PHOTOS.domain,
            pictures.STAFF_PHOTOS.key,
            "true",
            tenant_id=ctx.tenant_id,
        )
    drawn = BytesIO()
    Image.new("RGB", (64, 64), (30, 90, 160)).save(drawn, "PNG")
    with cast.acting("worker", "staff") as ctx:
        pictures.give(ctx.db, ctx.tenant_id, worker, drawn.getvalue())
    with cast.acting("passer-by", "staff") as ctx:
        assert worker in pictures.versions(ctx.db, ctx.tenant_id, [worker])
        assert pictures.read(ctx.db, ctx.tenant_id, worker) is not None
        assert not ctx.can(pictures.REMOVE_RIGHT), "anybody takes pictures away"
    with cast.acting("administrator", "admin") as ctx:
        assert ctx.can(pictures.REMOVE_RIGHT)
        pictures.remove(ctx.db, ctx.tenant_id, worker, UUID(ctx.actor_id))
    with cast.acting("passer-by", "staff") as ctx:
        assert pictures.versions(ctx.db, ctx.tenant_id, [worker]) == {}


@pytest.mark.journey("E76")
def test_a_cv_is_opened_by_hr_only(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.acting(*_MANAGER) as ctx:
        upsert_by_key(
            ctx.db,
            people_settings.DOMAIN,
            people_settings.RECRUITING.key,
            "true",
            tenant_id=ctx.tenant_id,
        )
    with cast.acting(*_OFFICER) as ctx:
        make(
            ctx,
            held,
            f"{key}:opening",
            "opening",
            "job_opening",
            given={
                "title": "Made-up buyer",
                "places": "1",
                "closes_on": (ctx.now.date() + timedelta(days=30)).isoformat(),
            },
        )
    with cast.acting(*_OFFICER) as ctx:
        act(ctx, held, f"{key}:open", "opening", "job_opening", "open")
    email = f"sends-{held.run[:8]}@example.com"
    with tenant_session(cast.engine, cast.organisation) as db:
        assert recruitment_public.take(
            db,
            cast.organisation,
            UUID(held.ids["opening"]),
            {"name": "Made-up Sender", "email": email, "agree": "on"},
            _PDF,
        )
    with cast.acting(*_OFFICER) as ctx:
        application = ctx.db.scalars(
            select(JobApplication.id).where(
                JobApplication.tenant_id == ctx.tenant_id,
                JobApplication.email == email,
            )
        ).one()
        record_type = kind("job_application").code
        file_id = ctx.db.scalars(
            select(TenantFileLink.file_id).where(
                TenantFileLink.tenant_id == ctx.tenant_id,
                TenantFileLink.record_type == record_type,
                TenantFileLink.record_id == application,
            )
        ).one()
    assert _download(cast, _OFFICER, record_type, application, file_id) == 200
    assert (
        _download(cast, ("passer-by", "staff"), record_type, application, file_id)
        == 404
    )
