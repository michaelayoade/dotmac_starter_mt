"""A record switched on for history must not be removed by the database unseen."""

from __future__ import annotations

import dotmac_fx_policy.manifest  # noqa: F401
import dotmac_positioning.manifest  # noqa: F401
from dotmac_kernel.audit_record import unrecorded_cascades
from sqlalchemy.orm import configure_mappers

PARTS = ("mod_fx_policy.fx_selection_policies", "mod_pos.collection_grants")


def test_parts_removed_with_their_parent_are_removed_by_the_orm() -> None:
    configure_mappers()
    assert [one for one in unrecorded_cascades() if one.startswith(PARTS)] == []
