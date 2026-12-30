"""The two records of ``arrangement_portal``, said beside their tables: what a
customer asks, and what they see of an agreed arrangement."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    action,
    choice,
    day,
    existing,
    kept,
    kind,
    link_outside,
    moment,
    none,
    reference,
    shown_to,
    steps,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.web_surfaces import CUSTOMER

from dotmac_money_flows.arrangement_portal import (
    REFUSALS,
    ask,
    own_billing_accounts,
)
from dotmac_money_flows.arrangement_records import (
    DECIDE,
    ArrangementAsk,
    AskState,
    CustomerArrangement,
    portal_open,
)

READ = "money_flows.arrangement_ask.read"
SEEN_READ = "money_flows.customer_arrangement.read"
_SHOWN = Use.LIST | Use.PAGE | Use.FILE
_GIVEN = _SHOWN | Use.CREATE


def _customer() -> object:
    return link_outside(
        "customers",
        "customer",
        "Customer",
        prerequisite="customer_catalog.v1",
        uses=_SHOWN | Use.FILTER | Use.CREATE,
    )


# The keys mf_0012 adds; said here, where the customers module is composed.
for _model in (ArrangementAsk, CustomerArrangement):
    _table: Any = _model.__table__
    _table.append_constraint(
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            [
                "mod_customers.customer_accounts.tenant_id",
                "mod_customers.customer_accounts.id",
            ],
            name=f"fk_{_table.name}_customer",
        )
    )


existing(
    ArrangementAsk,
    kind(
        "arrangement_ask",
        "Arrangement request",
        plural="Arrangement requests",
        no_own_fields="what is owed",
        read=READ,
        change=DECIDE,
        lifecycle=steps(
            "status",
            start=AskState.asked.value,
            actions=(
                action(
                    "agree",
                    "Agree",
                    right=DECIDE,
                    from_states=("asked",),
                    to="agreed",
                    undone_by="can't be undone, because the agreed arrangement is"
                    " cancelled on the arrangement itself, in Collections",
                ),
                action(
                    "refuse",
                    "Refuse",
                    right=DECIDE,
                    from_states=("asked",),
                    to="refused",
                    reason=True,
                    undone_by="can't be undone, because the customer asks again",
                ),
                action(
                    "withdraw",
                    "Withdraw my request",
                    right=DECIDE,
                    from_states=("asked",),
                    to="withdrawn",
                    undone_by="can't be undone, because the customer asks again",
                ),
            ),
            running=("asked",),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="asked_said",
        ends=kept("What a customer asked for, and the answer."),
        no_import="A customer asks for an arrangement.",
        shown=(
            shown_to(
                CUSTOMER,
                fields=(
                    "billing_account_id",
                    "number_of_parts",
                    "first_day",
                    "asked_said",
                    "status",
                    "reason",
                    "asked_at",
                ),
                account="customer_id",
                actions=("withdraw",),
                follows={
                    "create": "Customers ask for and see payment arrangements"
                    " in their portal"
                },
                always=("withdraw",),
                creates=("billing_account_id", "number_of_parts", "first_day"),
                needs="money",
                acting={"create": "money", "withdraw": "money"},
                named="My arrangement requests",
                area="money",
            ),
        ),
    ),
    forms=True,
    customer_id=_customer(),
    billing_account_id=reference(
        "Account",
        why="Billing's account; money-flows holds no key into billing.",
        uses=_GIVEN,
        of="billing.billing_account",
    ),
    number_of_parts=whole("Number of parts", minimum=1, uses=_GIVEN),
    first_day=day("First part due on", uses=_GIVEN),
    asked_said=text("Parts", 1000, uses=_SHOWN),
    status=choice("Status", AskState, uses=_SHOWN | Use.FILTER),
    reason=text("Why it was refused", 200, uses=_SHOWN),
    asked_at=moment("Asked", uses=_SHOWN | Use.SORT),
)

existing(
    CustomerArrangement,
    kind(
        "customer_arrangement",
        "Payment arrangement as the customer sees it",
        plural="Arrangements as customers see them",
        no_own_fields="what is owed",
        read=SEEN_READ,
        change=DECIDE,
        lifecycle=none("Collections keeps the arrangement."),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="parts_said",
        ends=kept("What the customer was shown as agreed."),
        no_import="Collections keeps the arrangement.",
        shown=(
            shown_to(
                CUSTOMER,
                fields=("parts_said", "standing", "agreed_at"),
                account="customer_id",
                needs="money",
                named="My payment arrangements",
                area="money",
            ),
        ),
    ),
    customer_id=_customer(),
    parts_said=text("Parts", 1000, uses=_SHOWN),
    standing=text("How it stands", 120, uses=_SHOWN),
    agreed_at=moment("Agreed", uses=_SHOWN | Use.SORT),
)

ASKS = resource(
    ArrangementAsk,
    # staff pressing it are refused by ask() in words
    create=ask,
    sent_by=ask,
    sends_when=lambda ctx: portal_open(ctx.db, ctx.tenant_id),
    own_picks={"billing_account_id": own_billing_accounts},
    changes=False,
    refusals=REFUSALS,
)
SEEN = resource(CustomerArrangement, changes=False)

__all__ = ["ASKS", "READ", "SEEN", "SEEN_READ"]
