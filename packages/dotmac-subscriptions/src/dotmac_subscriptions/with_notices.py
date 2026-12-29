"""Subscriptions with its announcements: a prepaid service about to stop, a
discount about to end, a service set to end.

For an application that also composes the notices module; only this file and the
job it names import it. The application binds
``stop_warnings.bind_customer_people``."""

from dataclasses import replace

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.planes import ModulePlane

from dotmac_subscriptions.manifest import CHARGE_BLOCKERS, module
from dotmac_subscriptions.notices_declared import NOTICE_CONTRIBUTIONS, TELL_JOBS
from dotmac_subscriptions.stop_warnings import STOP_MESSAGE_CAN_GO

module_with_notices = replace(
    module,
    contributions=(
        *module.contributions,
        Contribution(CHARGE_BLOCKERS, Partner("subscriptions", STOP_MESSAGE_CAN_GO)),
        *NOTICE_CONTRIBUTIONS,
    ),
    jobs=(
        *module.jobs,
        JobSpec(
            code="warn_prepaid",
            handler="dotmac_subscriptions.stop_warnings:warn_prepaid",
            plane=ModulePlane.TENANT,
            interval_seconds=3600,
            mode="own_session",
            description="Warn before a prepaid service's paid time ends.",
        ),
        *TELL_JOBS,
    ),
)

__all__ = ["module_with_notices"]
