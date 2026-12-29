"""Sales' ready-made set for the Automations page: from advert to customer.

Off until somebody switches a step on. Only what a rule may do today is here;
steps that need an action not yet offered are added with that action. Nothing
here sets a price, a discount or an approval.
"""

from __future__ import annotations

from typing import Final

from dotmac_kernel.automation_port import READY_SETS_POINT, ReadySet, ReadyStep
from dotmac_kernel.contributions import Contribution

from dotmac_sales import rule_effects  # noqa: F401  (offers "give_lead")

ADVERT_TO_CUSTOMER: Final = ReadySet(
    "sales.advert_to_customer",
    "From advert to customer",
    (
        ReadyStep(
            "answer_enquiry",
            "New enquiry: make a task to answer it",
            record_kind="lead",
            event="made",
            effect="task",
            while_=(("status", "is", "new"),),
            values=(("title", "Answer the enquiry"),),
            needs=("projects",),
        ),
        # there only where Projects is composed (follow_ups offers the effect)
        ReadyStep(
            "plan_next_follow_up",
            "Spoke with them: plan the next follow-up",
            record_kind="lead",
            event="status",
            event_value="contacted",
            effect="plan_follow_up",
            while_=(("status", "is", "contacted"),),
            values=(("what", "Call back"), ("days", "3")),
            needs=("projects",),
        ),
        ReadyStep(
            "quote_turned_down",
            "Quote turned down: make a task to ask why",
            record_kind="quote",
            event="status",
            event_value="rejected",
            effect="task",
            while_=(("status", "is", "rejected"),),
            values=(("title", "Ask why the quote was turned down"),),
            needs=("projects",),
        ),
    ),
)

READY_SET_CONTRIBUTIONS: Final = (Contribution(READY_SETS_POINT, ADVERT_TO_CUSTOMER),)

__all__ = ["ADVERT_TO_CUSTOMER", "READY_SET_CONTRIBUTIONS"]
