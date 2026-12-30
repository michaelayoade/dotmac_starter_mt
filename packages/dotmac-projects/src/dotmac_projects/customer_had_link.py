"""What an account nobody used is asked about here before it is closed. Runs
exactly when projects and customers run."""

from __future__ import annotations

from dotmac_customers.standing import EVER_HAD_POINT, Named
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest

from dotmac_projects.models import Project

module = ModuleManifest(
    code="projects_customers_had",
    version="0.1.0",
    joins=("projects", "customers"),
    effects=("none",),
    contributions=(
        Contribution(
            EVER_HAD_POINT,
            Partner(
                "projects.projects",
                Named(
                    "Projects",
                    Project.customer_id,
                ),
            ),
        ),
    ),
)

__all__ = ["module"]
