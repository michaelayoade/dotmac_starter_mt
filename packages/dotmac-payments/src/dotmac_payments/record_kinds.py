"""Records of payments that only its own commands and jobs write: what each is.
Nothing is made, changed, taken out or listed from these; no change history,
which would show a record to readers without the right to it."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    existing,
    kept,
    kind,
    none,
    text,
)

from dotmac_payments.models import (
    MerchantContext,
    PaymentIntent,
    ProviderAccountAnswer,
    ProviderPaymentId,
    ProviderReportAnswer,
    ProviderReturn,
    RefundInstruction,
)

audited(record=False)(MerchantContext)
audited(record=False)(PaymentIntent)
existing(
    PaymentIntent,
    kind(
        "payment_intent",
        "Payment intent",
        read="payments.reference.read",
        change="payments.reference.change",
        lifecycle=none("asked, paid or ended"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="reference",
        screen_only="Its own commands write it.",
        ends=kept("Money history."),
        made_by=("payments.ask.create", "dotmac_payments.service:open_payment_intent"),
    ),
    reference=text("Reference", 120),
)

audited(record=False)(RefundInstruction)
existing(
    RefundInstruction,
    kind(
        "refund_instruction",
        "Refund instruction",
        read="payments.reference.read",
        change="payments.reference.change",
        lifecycle=none("instructed once"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="provider_reference",
        screen_only="Its own commands write it.",
        ends=kept("Money history."),
        made_note=(
            "Not decided whether money is sent back through the provider; a "
            "person does it on the provider's page."
        ),
    ),
    provider_reference=text("Provider reference", 64),
)

for _model in (ProviderReturn, ProviderReportAnswer):
    audited(record=False)(_model)
existing(
    ProviderReturn,
    kind(
        "provider_return",
        "Money returned by a provider",
        read="payments.provider_report.read",
        change="payments.provider_report.close",
        lifecycle=none("recorded once; ended as wrong or failed"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="how",
        screen_only="The press on a provider report writes it.",
        ends=kept("Money history."),
        # no `made_by` yet: the press that records it comes with P-3, and
        # says so then
    ),
    how=text("How", 20),
)
existing(
    ProviderReportAnswer,
    kind(
        "provider_report_answer",
        "Answer to a provider report",
        read="payments.provider_report.read",
        change="payments.provider_report.close",
        lifecycle=none("only added"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="answer",
        screen_only="The press on a provider report writes it.",
        ends=kept("What a person answered; history."),
        # no `made_by` yet: the press that answers a report comes with P-3,
        # and says so then
    ),
    answer=text("Answer", 30),
)

audited(record=False)(ProviderAccountAnswer)
existing(
    ProviderAccountAnswer,
    kind(
        "provider_report_account_answer",
        "Answer about a merchant account",
        read="payments.provider_report.read",
        change="payments.provider_report.close",
        lifecycle=none("only added"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="answer",
        screen_only="Its question's actions write it.",
        ends=kept("What a person answered; history."),
        made_by=("dotmac_payments.accounts:_say",),
    ),
    answer=text("Answer", 10),
)

audited(record=False)(ProviderPaymentId)
existing(
    ProviderPaymentId,
    kind(
        "provider_report_payment_id",
        "Provider's payment id",
        read="payments.provider_report.read",
        change="payments.provider_report.close",
        lifecycle=none("added with its confirmation"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="provider_payment_id",
        screen_only="Written with the confirmation of a payment.",
        ends=kept("Money history."),
        made_by=("dotmac_payments.service:record_confirmation",),
    ),
    provider_payment_id=text("Provider's payment id", 160),
)
