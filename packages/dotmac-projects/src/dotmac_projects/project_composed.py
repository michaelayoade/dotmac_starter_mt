"""``with_projects``: composed to receive another application's projects.

A file of its own, which imports no other module: the link to the integrator is
named by a text and the flow stays in ``project_feed``, so this loads without the
integrator.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from dotmac_kernel.modules import LinkRef


def with_projects(base: Any) -> Any:
    """``base`` is the projects module as the application composes it."""
    return replace(
        base,
        links=(
            *base.links,
            LinkRef("dotmac_projects.project_feed:module", ("projects", "integration")),
        ),
    )


__all__ = ["with_projects"]
