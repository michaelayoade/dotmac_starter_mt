"""The definitions of billing's records that have no page. Its commands write
them; this says what each is and how it ends. None is in any list, form, import
or API, and none keeps a change history: the system writes them."""

from __future__ import annotations

import enum

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    action,
    choice,
    existing,
    kept,
    kind,
    steps,
    text,
)
from dotmac_kernel.permissions import PermissionSpec

from dotmac_billing.models import (
    AllocationEffect,
    BouncedMoney,
    CreditWait,
    DailyTotalMade,
    DocumentEvent,
    NonCashCreditEffect,
    OpeningAuthoritySwitchReceipt,
    OpeningControlGapEvent,
    OpeningHoldAdmission,
    OpeningVarianceEvent,
    OpeningWindow,
    OpeningWindowSeal,
    PayBackPosting,
    PaymentBankNaming,
    PayoutBooking,
    PostingConsequence,
    PostingEffect,
    PostingGroup,
    ProviderLoss,
    WithholdingRelease,
)

_READ = "billing.books.read"
_CHANGE = "billing.books.change"
_KEPT = "a money fact is never removed"


class PayoutBookingState(str, enum.Enum):
    BOOKED = "booked"
    UNBOOKED = "unbooked"


class ProviderLossState(str, enum.Enum):
    BOOKED = "booked"
    UNBOOKED = "unbooked"


#: Rights these definitions need. Nobody changes such a record by hand.
RIGHTS = (
    PermissionSpec(_READ, "See billing's own books.", ("admin",)),
    PermissionSpec(_CHANGE, "Change billing's own books.", held_by_nobody=True),
)


audited(record=False)(AllocationEffect)
existing(
    AllocationEffect,
    kind(
        "billing_allocation_effect",
        "Allocation entry",
        read=_READ,
        change=_CHANGE,
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="effect_kind",
        ends=kept(_KEPT),
        fixed="Written once; a correction is a new entry.",
        made_by=(
            "billing.earmark.use",
            "billing.invoice.credit",
            "billing.invoice.issue",
            "billing.invoice.void",
            "billing.pay_back.ask",
            "billing.pay_back.cancel",
            "billing.payment.bounce",
            "billing.payment.give_back",
            "billing.payment.give_part_back",
            "billing.payment.pass_on",
            "billing.payment.spread",
            "billing.payment.take_back",
            "billing.payment.take_part_back",
            "billing.refund.reverse",
        ),
    ),
    effect_kind=text("Effect kind", 32),
)

audited(record=False)(BouncedMoney)
existing(
    BouncedMoney,
    kind(
        "billing_bounced_money",
        "Bounced payment",
        read=_READ,
        change=_CHANGE,
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="currency",
        ends=kept(_KEPT),
        fixed="Written once; a correction is a new entry.",
        made_by=(
            "billing.pay_back.ask",
            "billing.payment.bounce",
            "billing.payment.give_back",
        ),
    ),
    currency=text("Currency", 3),
)

audited(record=False)(CreditWait)
existing(
    CreditWait,
    kind(
        "billing_credit_wait",
        "Credit note waiting",
        read=_READ,
        change=_CHANGE,
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="reason",
        ends=kept(_KEPT),
        made_by=(
            "billing.pay_back.ask",
            "billing.payment.bounce",
            "billing.payment.give_back",
        ),
    ),
    reason=text("Reason", 500),
)

audited(record=False)(PayoutBooking)
existing(
    PayoutBooking,
    kind(
        "billing_payout_booking",
        "Payout booking",
        read=_READ,
        change=_CHANGE,
        # taken back by the payout's own command; nobody presses the step
        lifecycle=steps(
            "status",
            start=PayoutBookingState.BOOKED.value,
            actions=(
                action(
                    "unbook",
                    "Take back",
                    right=_CHANGE,
                    from_states=(PayoutBookingState.BOOKED.value,),
                    to=PayoutBookingState.UNBOOKED.value,
                    job_only=True,
                    undone_by="can't be undone, because the payout itself is taken "
                    "back with it and is recorded again",
                    inside=("dotmac_billing.payout_bookings:unbook",),
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="reference",
        ends=kept(_KEPT),
        fixed="Written once; taken back only with its payout.",
        made_by=("billing.payout.book",),
    ),
    reference=text("Payout reference", 160),
    status=choice("Status", PayoutBookingState),
)

audited(record=False)(ProviderLoss)
existing(
    ProviderLoss,
    kind(
        "billing_provider_loss",
        "Loss at a payment provider",
        read=_READ,
        change=_CHANGE,
        # taken back by its own command; nobody presses the step
        lifecycle=steps(
            "status",
            start=ProviderLossState.BOOKED.value,
            actions=(
                action(
                    "take_back",
                    "Take back",
                    right=_CHANGE,
                    from_states=(ProviderLossState.BOOKED.value,),
                    to=ProviderLossState.UNBOOKED.value,
                    job_only=True,
                    undone_by="can't be undone, because the answer it came from is "
                    "taken back with it and is pressed again",
                    inside=(
                        "dotmac_billing.provider_losses:take_back",
                        "dotmac_billing.provider_losses:end_with_return",
                    ),
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="reference",
        ends=kept(_KEPT),
        fixed="Written once; taken back only with the answer it came from.",
        # a return of money keeps its loss with its own entry (`with_return`), by
        # billing's own word: those commands declare no write of this table
        made_by=("billing.provider_loss.book",),
    ),
    reference=text("Payment or dispute reference", 160),
    status=choice("Status", ProviderLossState),
)

audited(record=False)(PaymentBankNaming)
existing(
    PaymentBankNaming,
    kind(
        "billing_payment_bank_naming",
        "Payment's bank named",
        read=_READ,
        change=_CHANGE,
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        # never the bank account's code: a private account's is not for every
        # reader of payments
        title="reason",
        ends=kept(_KEPT),
        fixed="Written once; a later naming takes it back.",
        made_by=("billing.payment.name_bank",),
    ),
    reason=text("Why", 400),
)

audited(record=False)(DailyTotalMade)
existing(
    DailyTotalMade,
    kind(
        "billing_daily_total",
        "Daily total",
        read=_READ,
        change=_CHANGE,
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="currency",
        ends=kept(_KEPT),
        fixed="Written once; a correction is a new entry.",
        made_by=("billing.daily_total",),
    ),
    currency=text("Currency", 3),
)

audited(record=False)(DocumentEvent)
existing(
    DocumentEvent,
    kind(
        "billing_document_event",
        "Document history line",
        read=_READ,
        change=_CHANGE,
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="event_kind",
        ends=kept(_KEPT),
        fixed="Written once; a correction is a new entry.",
        made_by=(
            "billing.invoice.issue",
            "billing.invoice.post",
            "billing.invoice.void",
            "billing.invoice.credit",
            "billing.pay_back.ask",
            "billing.payment.bounce",
            "billing.payment.give_back",
        ),
    ),
    event_kind=text("Event kind", 32),
)

audited(record=False)(NonCashCreditEffect)
existing(
    NonCashCreditEffect,
    kind(
        "billing_goodwill_entry",
        "Goodwill entry",
        read=_READ,
        change=_CHANGE,
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="effect_kind",
        ends=kept(_KEPT),
        fixed="Written once; a correction is a new entry.",
        made_by=(
            "billing.goodwill.give",
            "billing.goodwill.use",
            "billing.goodwill.reduce",
            "billing.goodwill.take_back",
            "billing.invoice.issue",
            "billing.invoice.void",
            "billing.invoice.credit",
            "billing.invoice.write_off",
            "billing.write_off.take_back",
        ),
    ),
    effect_kind=text("Effect kind", 40),
)

audited(record=False)(OpeningAuthoritySwitchReceipt)
existing(
    OpeningAuthoritySwitchReceipt,
    kind(
        "billing_opening_switch_receipt",
        "Opening switch receipt",
        read=_READ,
        change=_CHANGE,
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="participant_ref",
        ends=kept(_KEPT),
        fixed="Written once; a correction is a new entry.",
        made_note=(
            "The installation tool makes it when a company moves in, never "
            "a page (D-1411); not built yet."
        ),
    ),
    participant_ref=text("Participant ref", 255),
)

audited(record=False)(OpeningControlGapEvent)
existing(
    OpeningControlGapEvent,
    kind(
        "billing_opening_gap_event",
        "Opening difference entry",
        read=_READ,
        change=_CHANGE,
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="kind",
        ends=kept(_KEPT),
        fixed="Written once; a correction is a new entry.",
        made_note=(
            "The installation tool makes it when a company moves in, never "
            "a page (D-1411); not built yet."
        ),
    ),
    kind=text("Kind", 32),
)

audited(record=False)(OpeningHoldAdmission)
existing(
    OpeningHoldAdmission,
    kind(
        "billing_opening_hold",
        "Opening hold",
        read=_READ,
        change=_CHANGE,
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="evidence_digest",
        ends=kept(_KEPT),
        fixed="Written once; a correction is a new entry.",
        made_note=(
            "The installation tool makes it when a company moves in, never "
            "a page (D-1411); not built yet."
        ),
    ),
    evidence_digest=text("Evidence digest", 64),
)

audited(record=False)(OpeningVarianceEvent)
existing(
    OpeningVarianceEvent,
    kind(
        "billing_opening_variance_event",
        "Opening variance entry",
        read=_READ,
        change=_CHANGE,
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="kind",
        ends=kept(_KEPT),
        fixed="Written once; a correction is a new entry.",
        made_by=(
            "billing.goodwill.give",
            "billing.invoice.void",
            "billing.invoice.credit",
            "billing.invoice.write_off",
            "billing.pay_back.ask",
            "billing.payment.bounce",
            "billing.payment.give_back",
        ),
    ),
    kind=text("Kind", 32),
)

audited(record=False)(OpeningWindowSeal)
existing(
    OpeningWindowSeal,
    kind(
        "billing_opening_seal",
        "Opening window seal",
        read=_READ,
        change=_CHANGE,
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="population_digest",
        ends=kept(_KEPT),
        fixed="Written once; a correction is a new entry.",
        made_note=(
            "The installation tool makes it when a company moves in, never "
            "a page (D-1411); not built yet."
        ),
    ),
    population_digest=text("Population digest", 64),
)

audited(record=False)(OpeningWindow)
existing(
    OpeningWindow,
    kind(
        "billing_opening_window",
        "Opening window",
        read=_READ,
        change=_CHANGE,
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="provision_authority_ref",
        ends=kept(_KEPT),
        made_note=(
            "The installation tool makes it when a company moves in, never "
            "a page (D-1411); not built yet."
        ),
    ),
    provision_authority_ref=text("Provision authority ref", 255),
)

audited(record=False)(PayBackPosting)
existing(
    PayBackPosting,
    kind(
        "billing_pay_back_posting",
        "Pay back entry",
        read=_READ,
        change=_CHANGE,
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="request_ref",
        ends=kept(_KEPT),
        fixed="Written once; a correction is a new entry.",
        made_by=(
            "billing.pay_back.ask",
            "billing.pay_back.paid",
            "billing.payment.bounce",
            "billing.payment.give_back",
        ),
    ),
    request_ref=text("Request ref", 255),
)

audited(record=False)(PostingConsequence)
existing(
    PostingConsequence,
    kind(
        "billing_posting_consequence",
        "Booking consequence",
        read=_READ,
        change=_CHANGE,
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="effect_kind",
        ends=kept(_KEPT),
        fixed="Written once; a correction is a new entry.",
        made_by=(
            "billing.earmark.use",
            "billing.goodwill.give",
            "billing.goodwill.reduce",
            "billing.goodwill.take_back",
            "billing.goodwill.use",
            "billing.invoice.credit",
            "billing.invoice.issue",
            "billing.invoice.post",
            "billing.invoice.void",
            "billing.invoice.write_off",
            "billing.pay_back.ask",
            "billing.pay_back.cancel",
            "billing.pay_back.paid",
            "billing.pay_back.returned",
            "billing.payment.bounce",
            "billing.payment.give_back",
            "billing.payment.give_part_back",
            "billing.payment.pass_on",
            "billing.payment.receive",
            "billing.payment.spread",
            "billing.payment.take_back",
            "billing.payment.take_part_back",
            "billing.refund.reverse",
            "billing.tax.record",
            "billing.tax.take_back",
            "billing.write_off.take_back",
        ),
    ),
    effect_kind=text("Effect kind", 40),
)

audited(record=False)(PostingEffect)
existing(
    PostingEffect,
    kind(
        "billing_posting_effect",
        "Booking line",
        read=_READ,
        change=_CHANGE,
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="lane",
        ends=kept(_KEPT),
        fixed="Written once; a correction is a new entry.",
        made_by=(
            "billing.earmark.use",
            "billing.goodwill.give",
            "billing.goodwill.reduce",
            "billing.goodwill.take_back",
            "billing.goodwill.use",
            "billing.invoice.credit",
            "billing.invoice.issue",
            "billing.invoice.post",
            "billing.invoice.void",
            "billing.invoice.write_off",
            "billing.pay_back.ask",
            "billing.pay_back.cancel",
            "billing.pay_back.paid",
            "billing.pay_back.returned",
            "billing.payment.bounce",
            "billing.payment.give_back",
            "billing.payment.give_part_back",
            "billing.payment.pass_on",
            "billing.payment.receive",
            "billing.payment.spread",
            "billing.payment.take_back",
            "billing.payment.take_part_back",
            "billing.refund.reverse",
            "billing.tax.record",
            "billing.tax.take_back",
            "billing.write_off.take_back",
        ),
    ),
    lane=text("Lane", 32),
)

audited(record=False)(PostingGroup)
existing(
    PostingGroup,
    kind(
        "billing_posting_group",
        "Booking",
        read=_READ,
        change=_CHANGE,
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="group_kind",
        ends=kept(_KEPT),
        fixed="Written once; a correction is a new entry.",
        made_by=(
            "billing.earmark.use",
            "billing.goodwill.give",
            "billing.goodwill.reduce",
            "billing.goodwill.take_back",
            "billing.goodwill.use",
            "billing.invoice.credit",
            "billing.invoice.issue",
            "billing.invoice.post",
            "billing.invoice.void",
            "billing.invoice.write_off",
            "billing.pay_back.ask",
            "billing.pay_back.cancel",
            "billing.pay_back.paid",
            "billing.pay_back.returned",
            "billing.payment.bounce",
            "billing.payment.give_back",
            "billing.payment.give_part_back",
            "billing.payment.pass_on",
            "billing.payment.receive",
            "billing.payment.spread",
            "billing.payment.take_back",
            "billing.payment.take_part_back",
            "billing.refund.reverse",
            "billing.tax.record",
            "billing.tax.take_back",
            "billing.write_off.take_back",
        ),
    ),
    group_kind=text("Group kind", 40),
)

audited(record=False)(WithholdingRelease)
existing(
    WithholdingRelease,
    kind(
        "billing_withholding_release",
        "Withheld tax release",
        read=_READ,
        change=_CHANGE,
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="command_id",
        ends=kept(_KEPT),
        fixed="Written once; a correction is a new entry.",
        made_by=(
            "billing.tax.release",
            "billing.invoice.issue",
            "billing.invoice.credit",
            "billing.pay_back.ask",
            "billing.payment.bounce",
            "billing.payment.give_back",
            "billing.payment.pass_on",
            "billing.payment.spread",
        ),
    ),
    command_id=text("Command id", 255),
)
