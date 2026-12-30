"""Subscriptions where nothing is charged here: plans, agreements, terms, steps
and figures, without money flows or billing. An application lists this module
instead of `manifest.module`; only the new name leaves the charging out, so
charging is never dropped by forgetting something."""

from __future__ import annotations

from dataclasses import replace

from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.public_probes import ReadinessCheck

from dotmac_subscriptions.declared import base
from dotmac_subscriptions.definitions import ACTIVATE, CANCEL
from dotmac_subscriptions.handed_over_ready import all_handed_over

module_charged_elsewhere = replace(
    base,
    # nothing that was charged here may be left without somebody who charges it
    readiness_checks=(
        *base.readiness_checks,
        ReadinessCheck("subscriptions.handed_over", all_handed_over),
    ),
    jobs=(
        *base.jobs,
        JobSpec(
            code="terms_run",
            handler="dotmac_subscriptions.jobs:terms_run",
            plane=ModulePlane.TENANT,
            interval_seconds=3600,
            mode="own_session",
            # to make a waiting service active and to end one whose sold line
            # was cancelled
            permissions=(ACTIVATE, CANCEL),
            description="Take sold lines, let cancelled ones go, apply new prices.",
        ),
    ),
)
__all__ = ["module_charged_elsewhere"]
