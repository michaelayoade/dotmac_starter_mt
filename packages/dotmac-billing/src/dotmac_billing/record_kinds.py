"""The definitions of billing's records that only its own commands write: what
each is. Nothing is made, changed, taken out or listed from these; no change
history, which would show a record to readers without the right to it."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Use,
    existing,
    kept,
    kind,
    moment,
    none,
    text,
    whole,
)

from dotmac_billing.models import (
    BillingTermsDefaultsVersion,
    FundingHold,
    GoodwillHold,
    NonCashCreditGrant,
    RatedObligation,
    SettlementEarmark,
    WithholdingDischarge,
)

audited(record=False)(BillingTermsDefaultsVersion)
existing(
    BillingTermsDefaultsVersion,
    kind(
        "default_terms",
        "Default terms version",
        plural="Default terms",
        # its own right: under the account's the two lists would have one name
        read="billing.terms.record_default",
        change="billing.terms.record_default",
        lifecycle=none("the newest holds"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="contract_type",
        screen_only="Its own commands write it.",
        ends=kept("Terms stand on it."),
        fixed="Written once; a correction is a new entry.",
    ),
    contract_type=text("Contract", 16, uses=Use.LIST),
    period=text("Period", 16, uses=Use.LIST),
    postpaid_billing_timing=text("Invoiced", 16, uses=Use.LIST),
    payment_days=whole("Days to pay an invoice", uses=Use.LIST),
    effective_from=moment("Holds from", uses=Use.LIST | Use.SORT),
)

audited(record=False)(FundingHold)
existing(
    FundingHold,
    kind(
        "funding_hold",
        "Money held",
        plural="Money held",
        read="billing.payment.read",
        change="billing.funding.hold",
        lifecycle=none("held until used or released"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="source_fact_id",
        screen_only="Its own commands write it.",
        ends=kept("Money history."),
        made_by=("billing.funding.hold",),
    ),
    source_fact_id=text("For", 255),
)

audited(record=False)(GoodwillHold)
existing(
    GoodwillHold,
    kind(
        "goodwill_hold",
        "Goodwill kept",
        plural="Goodwill kept",
        read="billing.payment.read",
        change="billing.goodwill.set_aside",
        lifecycle=none("kept until used or let go"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="source_fact_id",
        screen_only="Its own commands write it.",
        ends=kept("Money history."),
        made_by=("billing.goodwill.set_aside",),
    ),
    source_fact_id=text("For", 255),
)

audited(record=False)(NonCashCreditGrant)
existing(
    NonCashCreditGrant,
    kind(
        "goodwill_credit",
        "Goodwill credit",
        read="billing.payment.read",
        change="billing.goodwill.give",
        lifecycle=none("given, reduced or taken back"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="source_ref",
        screen_only="Its own commands write it.",
        ends=kept("Money history."),
        fixed="Written once; a correction is a new entry.",
        made_by=(
            "billing.goodwill.give",
            "billing.invoice.void",
            "billing.invoice.credit",
            "billing.invoice.write_off",
        ),
    ),
    source_ref=text("Reference", 255),
)

audited(record=False)(RatedObligation)
existing(
    RatedObligation,
    kind(
        "rated_charge",
        "Rated charge",
        read="billing.invoice.read",
        change="billing.invoice.draft",
        lifecycle=none("replaced, never edited"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="subject_ref",
        screen_only="Its own commands write it.",
        ends=kept("Invoices stand on it."),
        fixed="Written once; a correction is a new entry.",
        made_by=("billing.invoice.issue",),
    ),
    subject_ref=text("For", 255),
)

audited(record=False)(SettlementEarmark)
existing(
    SettlementEarmark,
    kind(
        "earmark",
        "Set-aside money",
        plural="Set-aside money",
        read="billing.payment.read",
        change="billing.earmark.hold",
        lifecycle=none("held until used or released"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="source_ref",
        screen_only="Its own commands write it.",
        ends=kept("Money history."),
        fixed="Written once; a correction is a new entry.",
        made_by=("billing.earmark.hold",),
    ),
    source_ref=text("Reference", 255),
)

audited(record=False)(WithholdingDischarge)
existing(
    WithholdingDischarge,
    kind(
        "withholding_discharge",
        "Tax withheld",
        plural="Tax withheld",
        read="billing.payment.read",
        change="billing.tax.record",
        lifecycle=none("recorded or reversed"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="claim_ref",
        screen_only="Its own commands write it.",
        ends=kept("Money history."),
        fixed="Written once; a correction is a new entry.",
        made_by=(
            "billing.tax.record",
            "billing.tax.take_back",
            "billing.invoice.credit",
            "billing.pay_back.ask",
            "billing.payment.bounce",
            "billing.payment.give_back",
        ),
    ),
    claim_ref=text("Claim", 255),
)
