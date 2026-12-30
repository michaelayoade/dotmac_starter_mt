"""``with_staff``: composed to receive another application's staff.

A file of its own, which imports no other module: the link to the integrator is
named by a text and the flow stays in ``feed``, so this loads without the
integrator.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from dotmac_kernel.modules import LinkRef


def with_staff(base: Any) -> Any:
    """``base`` is the staff workspace module as the application composes it."""
    return replace(
        base,
        links=(
            *base.links,
            LinkRef(
                "dotmac_staff_workspace.staff_feed.feed:module",
                ("staff_workspace", "integration"),
            ),
        ),
    )


__all__ = ["with_staff"]
