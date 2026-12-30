"""The causes of the steps of an identity paper asked on a visit."""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from dotmac_kernel.testing import samples
from dotmac_kernel.testing.kind_conformance import World, arranged, rights_of_kind
from dotmac_party.identity_captures import CaptureProgress, IdentityCapture
from dotmac_work_orders import identity_paper_link
from dotmac_work_orders.models import WorkOrder

from tests.causes_kit import Recipe, a_person


def _visit_over(progress: CaptureProgress) -> Callable[[World], str]:
    """The visit ends: what was only asked is closed, what was sent is kept."""

    def make(world: World) -> str:
        item = samples.resource_of_kind("visit")
        assert item is not None
        with world.context(world.organisation, rights_of_kind(item)) as ctx:
            visit = ctx.db.get(WorkOrder, UUID(samples.make_record(ctx, item)))
            assert visit is not None
            installer = a_person(ctx)
            row = IdentityCapture(
                tenant_id=ctx.tenant_id,
                party_id=a_person(ctx),
                reference=visit.public_id,
                progress=progress,
                holder_party_id=installer,
                visit_id=visit.id,
            )
            with arranged(IdentityCapture):
                ctx.db.add(row)
                ctx.db.flush()
            with arranged(WorkOrder):
                visit.installer_id, visit.status = installer, "completed"
                ctx.db.flush()
            identity_paper_link.close_requests(ctx, WorkOrder, "", visit.id, None)
            return str(row.id)

    return make


RECIPES: tuple[Recipe, ...] = (
    ("identity_capture", "close", "visit_over", _visit_over(CaptureProgress.ASKED)),
    ("identity_capture", "file", "visit_over", _visit_over(CaptureProgress.SENT)),
)
