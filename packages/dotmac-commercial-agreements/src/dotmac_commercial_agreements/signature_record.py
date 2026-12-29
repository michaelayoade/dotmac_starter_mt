"""The signed agreement as a record, with its one step.

It stands below the service and the screens: ``signature.withdraw`` writes the
status by the step declared here, also where no screens are composed.
"""

from __future__ import annotations

from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Use,
    action,
    choice,
    existing,
    kept,
    kind,
    lets_go,
    moment,
    steps,
    text,
)

from dotmac_commercial_agreements.signature_models import (
    SEE,
    WITHDRAW,
    SignatureStatus,
    SignedAgreement,
)

existing(
    SignedAgreement,
    kind(
        "signed_agreement",
        "Signed agreement",
        read=SEE,
        change=WITHDRAW,
        sees=EVERYONE_WITH_THE_RIGHT,
        title="signer_name",
        no_export="evidence, read one at a time",
        no_import="only signing makes one",
        lifecycle=steps(
            "status",
            start="signed",
            actions=(
                lets_go(
                    action(
                        "withdraw",
                        "Withdraw",
                        right=WITHDRAW,
                        from_states=("signed",),
                        to="withdrawn",
                        reason=True,
                        undone_by="can't be undone, because a withdrawn agreement is "
                        "signed again as a new one",
                    )
                ),
            ),
        ),
        ends=kept("A signed agreement is withdrawn; it stays as proof."),
    ),
    customer_ref=text("Customer", 200, uses=Use.LIST | Use.FILTER),
    order_ref=text("Order", 200, uses=Use.LIST | Use.SEARCH),
    terms_ref=text("Terms", 200, uses=Use.PAGE),
    text_shown=text("Text shown", uses=Use.PAGE),
    text_sha256=text("Fingerprint", 64, uses=Use.PAGE),
    signer_name=text("Name given", 200, uses=Use.LIST | Use.SEARCH),
    signer_email=text("E-mail given", 320, uses=Use.PAGE),
    signed_at=moment("Signed on", uses=Use.LIST | Use.SORT),
    status=choice("Status", SignatureStatus, uses=Use.LIST | Use.FILTER),
    withdrawn_at=moment("Withdrawn on", uses=Use.PAGE),
    withdraw_reason=text("Why withdrawn", uses=Use.PAGE),
)
