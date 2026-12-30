"""The definitions of claims, their lines and advances: their lists, record
pages and buttons. Nothing is made or changed by a definition's own form; the
module's commands do that."""

from __future__ import annotations

from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    STAFF,
    THROUGH_PARENT,
    Use,
    action,
    choice,
    currency,
    day,
    existing,
    flag,
    kept,
    kind,
    lets_go,
    link,
    must,
    none,
    quantity,
    reference,
    removed_only,
    role,
    shown_to,
    steps,
    text,
    whole,
)
from dotmac_kernel.doctype import (
    text as words,
)
from dotmac_kernel.other_work import OtherWorkState
from dotmac_kernel.suggestions import suggested

from dotmac_expenses.choices import (
    advance_money_left,
    bank_accounts,
    bank_money_back,
    bank_spending,
    cash_accounts,
    categories,
    claim_money_left,
    live_uses,
    open_advances,
    people,
    private_debts,
    purchases,
    refund_parts,
    repayment_reached,
    twins,
    unchecked_receipts,
)
from dotmac_expenses.contracts import (
    Beyond,
    ClaimStatus,
    LimitAction,
    LimitPeriod,
    PolicyStatus,
    PolicyTarget,
    ReceiptOutcome,
)
from dotmac_expenses.models import (
    AdvanceKind,
    AdvanceStatus,
    CardKind,
    CardLine,
    CardLineDirection,
    CardLineState,
    CardStatus,
    CashAdvance,
    CompanyCard,
    ExpenseCategory,
    ExpenseClaim,
    ExpenseClaimLine,
    ExpensePolicy,
    ExpensePolicyRule,
    PaidBy,
)

_WHICH_ACCOUNT = suggested(
    "Bank account (only where several share the ledger account)", of=bank_accounts
)
_LEFT = "Did the money leave the bank?"
_CLAIM_LEFT = suggested(_LEFT, of=claim_money_left)
_ADVANCE_LEFT = suggested(_LEFT, of=advance_money_left)

_SHOWN = Use.LIST | Use.PAGE

SUBMIT_RIGHT = "expenses.claims.submit"
BOOK_RIGHT = "expenses.payments.record"
#: Categories and policies are the organisation's settings.
SETTINGS_RIGHT = "expenses.settings.manage"
CANCEL_RIGHT = "expenses.claims.cancel"
CHECK_RIGHT = "expenses.receipts.check"
CARDS_RIGHT = "expenses.cards.manage"
STATEMENT_RIGHT = "expenses.cards.statement"
#: Where a claim or an advance is paid to: given, and only "set" or not after.
PAY_TO = ("payee_bank", "payee_account_name", "payee_number")

existing(
    ExpenseClaim,
    kind(
        "expense_claim",
        "Expense claim",
        read="expenses.claims.read",
        ends=removed_only("A draft never handed in."),
        change="expenses.claims.change",
        title="purpose",
        lifecycle=steps(
            "status",
            start="draft",
            actions=(
                action(
                    "submit",
                    "Submit",
                    right=SUBMIT_RIGHT,
                    from_states=("draft",),
                    to="submitted",
                    undone_by="cancel",
                ),
                lets_go(
                    action(
                        "cancel",
                        "Cancel",
                        right=SUBMIT_RIGHT,
                        from_states=("draft", "submitted"),
                        to="cancelled",
                        reason=True,
                        undone_by="can't be undone: nothing was booked; make a new one",
                    )
                ),
                action(
                    "reopen",
                    "Correct and hand in again",
                    right=SUBMIT_RIGHT,
                    from_states=("rejected",),
                    to="draft",
                    undone_by="can't be undone: cancel the reopened claim",
                ),
                action(
                    "book",
                    "Book",
                    right=BOOK_RIGHT,
                    from_states=("approved",),
                    undone_by="withdraw_approval",
                ),
                action(
                    "rename",
                    "Change what it is for",
                    right=SUBMIT_RIGHT,
                    from_states=("draft",),
                    ask={"new_purpose": words("What for", 500)},
                    undone_by="can't be undone: rename it again",
                ),
                action(
                    "use_advance",
                    "Settle from an advance",
                    right=BOOK_RIGHT,
                    from_states=("approved",),
                    ask={"advance": suggested("Advance", of=open_advances)},
                    undone_by="can't be undone here: taken back on the advance",
                ),
                action(
                    "check_receipt",
                    "Check a receipt",
                    right=CHECK_RIGHT,
                    from_states=("draft", "submitted", "approved"),
                    ask={
                        "receipt": suggested("Receipt", of=unchecked_receipts),
                        "outcome": choice("Outcome", ReceiptOutcome),
                        "checked_by_means": words("How it was checked", 255),
                    },
                    undone_by="can't be undone: check the receipt again",
                ),
                action(
                    "pay",
                    "Record it as paid",
                    right=BOOK_RIGHT,
                    from_states=("approved",),
                    ask={
                        "pay_from": suggested("Bank or cash account", of=cash_accounts),
                        "payment_date": day("Date"),
                        "payment_reference": words("Payment reference", 160),
                        "bank_account": _WHICH_ACCOUNT,
                    },
                    optional=("bank_account",),
                    undone_by="take_back_payment",
                ),
                lets_go(
                    action(
                        "take_back_payment",
                        "Take back the payment",
                        right=BOOK_RIGHT,
                        from_states=("approved",),
                        ask={"money_left": _CLAIM_LEFT},
                        optional=("money_left",),
                        reason=True,
                        undone_by="pay",
                    )
                ),
                lets_go(
                    action(
                        "withdraw_approval",
                        "Take back the approval",
                        right=CANCEL_RIGHT,
                        from_states=("approved",),
                        to="approval_withdrawn",
                        reason=True,
                        undone_by="can't be undone: claim again",
                    )
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        shown=(
            shown_to(
                STAFF,
                account="claimant_party_id",
                fields=(
                    "reference",
                    "purpose",
                    "claim_date",
                    "currency_code",
                    "total_claimed_amount",
                    "total_approved_amount",
                    "status",
                    "paid_by",
                ),
                creates=("purpose", "currency_code"),
                actions=("submit", "cancel", "reopen", "rename", "use_advance"),
                secrets=PAY_TO,
            ),
        ),
        must=(must("lines:expense_claim_line", at="submit", checked_in_code=True),),
    ),
    reference=words("Number", 80, uses=_SHOWN | Use.SEARCH),
    purpose=words("What for", 500, uses=_SHOWN | Use.SEARCH),
    claim_date=day("Date", uses=_SHOWN),
    currency_code=words("Currency", 3, uses=_SHOWN),
    rate=quantity("Exchange rate", uses=Use.PAGE),
    total_claimed_amount=quantity("Claimed", uses=_SHOWN),
    total_approved_amount=quantity("Approved", uses=_SHOWN),
    status=choice("Status", ClaimStatus, uses=_SHOWN | Use.FILTER),
    paid_by=choice("Paid by", PaidBy, uses=_SHOWN | Use.FILTER),
)

existing(
    ExpenseClaimLine,
    kind(
        "expense_claim_line",
        "Claim line",
        read="expenses.claim_line.read",
        ends=removed_only("While its claim is a draft."),
        change="expenses.claim_line.change",
        title="description",
        lifecycle=none("its claim's"),
        sees=THROUGH_PARENT,
        parent="claim_id",
        numbered=True,
        line="sequence",
        shown=(
            shown_to(
                STAFF,
                fields=(
                    "claim_id",
                    "sequence",
                    "category_id",
                    "description",
                    "expense_date",
                    "claimed_amount",
                    "tax_amount",
                    "approved_amount",
                    "lowered_reason",
                    "visit_id",
                    "visit_name",
                    "project_id",
                    "project_name",
                    "vehicle_id",
                    "vehicle_name",
                    "other_work_name",
                    "other_work_state",
                    "notes",
                    "no_proof_reason",
                    "same_amount_note",
                ),
                creates=(
                    "category_id",
                    "description",
                    "expense_date",
                    "claimed_amount",
                    "tax_amount",
                    "visit_id",
                    "project_id",
                    "vehicle_id",
                    "other_work_name",
                    "notes",
                ),
                # their receipts, while the claim takes lines
                attaches=True,
            ),
        ),
    ),
    claim_id=link("expense_claim", "Claim", uses=_SHOWN),
    category_id=link("expense_category", "Category", uses=Use.LIST | Use.PAGE),
    sequence=whole("Line", uses=_SHOWN),
    description=words("What", 500, uses=_SHOWN),
    expense_date=day("Spent on", uses=_SHOWN),
    claimed_amount=quantity("Amount", uses=_SHOWN),
    tax_amount=quantity("VAT inside it", uses=_SHOWN),
    approved_amount=quantity("Approved", uses=_SHOWN),
    notes=text("Why over a limit or without a receipt", uses=_SHOWN),
    lowered_reason=words("Why lowered", 500, uses=_SHOWN),
    no_proof_reason=words("No proof, accepted", 500, uses=_SHOWN),
    same_amount_note=words("Same amount", 500, uses=_SHOWN),
    visit_id=reference(
        "Visit",
        why="a visit, where visits are installed",
        uses=Use.PAGE,
        of="work_orders.visit",
        kept="visit_name",
    ),
    project_id=reference(
        "Project",
        why="a project, where projects are installed",
        uses=Use.PAGE,
        of="projects.project",
        kept="project_name",
    ),
    vehicle_id=reference(
        "Vehicle",
        why="a vehicle, where the fleet is installed",
        uses=Use.PAGE,
        of="assets.vehicle",
        kept="vehicle_name",
    ),
    visit_name=words("Visit", 200, uses=Use.PAGE),
    project_name=words("Project", 200, uses=Use.PAGE),
    vehicle_name=words("Vehicle", 200, uses=Use.PAGE),
    other_work_name=words("Job in the other system", 200, uses=Use.PAGE),
    other_work_state=choice("Job checked", OtherWorkState, uses=Use.PAGE),
)

existing(
    CashAdvance,
    kind(
        "cash_advance",
        "Cash advance",
        read="expenses.advances.read",
        ends=removed_only("A draft never handed in."),
        change="expenses.advances.change",
        title="purpose",
        lifecycle=steps(
            "status",
            start="draft",
            actions=(
                action(
                    "submit",
                    "Submit",
                    right=SUBMIT_RIGHT,
                    to="submitted",
                    from_states=("draft",),
                    undone_by="cancel",
                ),
                action(
                    "change_amount",
                    "Change the amount",
                    right=SUBMIT_RIGHT,
                    from_states=("draft",),
                    ask={"new_amount": quantity("Amount")},
                    undone_by="can't be undone: change the amount again",
                ),
                lets_go(
                    action(
                        "cancel",
                        "Cancel",
                        right=SUBMIT_RIGHT,
                        from_states=("draft", "submitted", "approved"),
                        to="cancelled",
                        reason=True,
                        undone_by=(
                            "can't be undone: nothing was paid out; make a new one"
                        ),
                    )
                ),
                action(
                    "pay_out",
                    "Record it as paid out",
                    right=BOOK_RIGHT,
                    from_states=("approved",),
                    to="paid_out",
                    ask={
                        "pay_from": suggested("Bank or cash account", of=cash_accounts),
                        "payment_date": day("Date"),
                        "payment_reference": words("Payment reference", 160),
                        "bank_account": _WHICH_ACCOUNT,
                    },
                    optional=("bank_account",),
                    undone_by="take_back_payment",
                ),
                action(
                    "repaid",
                    "Money paid back",
                    right=BOOK_RIGHT,
                    from_states=("paid_out",),
                    ask={
                        "repaid_amount": quantity("Amount"),
                        "pay_into": suggested("Bank or cash account", of=cash_accounts),
                        "payment_date": day("Date"),
                        "payment_reference": words("Payment reference", 160),
                        "bank_account": _WHICH_ACCOUNT,
                    },
                    optional=("bank_account",),
                    undone_by="take_back_use",
                ),
                lets_go(
                    action(
                        "take_back_use",
                        "Take back a use or a repayment",
                        right=BOOK_RIGHT,
                        from_states=("paid_out", "settled"),
                        reason=True,
                        ask={
                            "use": suggested("Which use", of=live_uses),
                            "money_reached": suggested(
                                "Did the money reach the bank? (a repayment)",
                                of=repayment_reached,
                            ),
                        },
                        optional=("money_reached",),
                        undone_by="can't be undone: record the use or repayment again",
                    )
                ),
                lets_go(
                    action(
                        "take_back_payment",
                        "Take back the payment",
                        right=BOOK_RIGHT,
                        from_states=("paid_out",),
                        to="approved",
                        ask={"money_left": _ADVANCE_LEFT},
                        optional=("money_left",),
                        reason=True,
                        undone_by="pay_out",
                    )
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        shown=(
            shown_to(
                STAFF,
                account="person_party_id",
                fields=(
                    "reference",
                    "purpose",
                    "requested_on",
                    "currency_code",
                    "amount",
                    "approved_amount",
                    "lowered_reason",
                    "status",
                    "kind",
                ),
                creates=("purpose", "currency_code", "amount"),
                actions=("submit", "change_amount"),
                secrets=PAY_TO,
            ),
        ),
    ),
    reference=words("Number", 80, uses=_SHOWN | Use.SEARCH),
    purpose=words("What for", 500, uses=_SHOWN | Use.SEARCH),
    requested_on=day("Date", uses=_SHOWN),
    currency_code=words("Currency", 3, uses=_SHOWN),
    rate=quantity("Exchange rate", uses=Use.PAGE),
    amount=quantity("Amount", uses=_SHOWN),
    approved_amount=quantity("Approved", uses=_SHOWN),
    lowered_reason=words("Why lowered", 500, uses=_SHOWN),
    status=choice("Status", AdvanceStatus, uses=_SHOWN | Use.FILTER),
    kind=choice("Kind", AdvanceKind, uses=_SHOWN | Use.FILTER),
)

_SET_ONCE = Use.LIST | Use.PAGE | Use.CREATE
_EDITED = _SET_ONCE | Use.CHANGE

existing(
    ExpenseCategory,
    kind(
        "expense_category",
        "Expense category",
        plural="Expense categories",
        read="expenses.categories.read",
        change=SETTINGS_RIGHT,
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        staff_reads=True,
        ends="is_active",
    ),
    forms=True,
    code=words("Code", 40, uses=_SET_ONCE | Use.SEARCH, fixed=True),
    name=words("Name", 160, uses=_EDITED | Use.SEARCH),
    requires_receipt=flag("Receipt needed", False, uses=_EDITED),
    receipt_threshold=quantity("Receipt needed from", uses=_EDITED),
    max_amount_per_line=quantity("Most for one line", uses=_EDITED),
    max_amount_per_claim=quantity("Most for one claim", uses=_EDITED),
    over_limit=choice("Over a limit", Beyond, uses=_EDITED),
    missing_receipt=choice("Without a needed receipt", Beyond, uses=_EDITED),
    is_active=flag("Active", True, uses=Use.LIST | Use.PAGE, switches=True),
    tax_code=reference(
        "Deductible tax",
        why="tax codes are the tax module's; named where its VAT is deducted",
        uses=_EDITED,
        of="tax.tax_code",
        kept="tax_code_name",
    ),
)

existing(
    ExpensePolicy,
    kind(
        "expense_policy",
        "Expense policy",
        plural="Expense policies",
        read="expenses.policies.read",
        ends=removed_only("A draft never published."),
        change=SETTINGS_RIGHT,
        lifecycle=steps(
            "status",
            start="draft",
            actions=(
                action(
                    "publish",
                    "Publish",
                    right=SETTINGS_RIGHT,
                    from_states=("draft",),
                    to="published",
                    undone_by="retire",
                ),
                lets_go(
                    action(
                        "retire",
                        "Retire",
                        right=SETTINGS_RIGHT,
                        from_states=("published",),
                        to="retired",
                        undone_by="can't be undone: publish a new one",
                    )
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
    ),
    forms=True,
    code=words("Code", 60, uses=_SET_ONCE | Use.SEARCH, fixed=True),
    name=words("Name", 200, uses=_EDITED | Use.SEARCH),
    version=whole("Version", minimum=1, uses=_SET_ONCE),
    currency_code=currency("Currency", uses=_SET_ONCE),
    effective_from=day("From", uses=_EDITED),
    effective_to=day("Until", uses=_EDITED),
    status=choice("Status", PolicyStatus, uses=Use.LIST | Use.PAGE | Use.FILTER),
)

existing(
    ExpensePolicyRule,
    kind(
        "expense_policy_rule",
        "Policy rule",
        read="expenses.policy_rule.read",
        change="expenses.policy_rule.change",
        lifecycle=none("its policy's"),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends=kept("Claims were judged by it."),
    ),
    forms=True,
    policy_id=link("expense_policy", "Policy", uses=_SET_ONCE),
    code=words("Code", 80, uses=_SET_ONCE, fixed=True),
    name=words("Name", 200, uses=_EDITED),
    category_id=link("expense_category", "Category", uses=_EDITED),
    target=choice("On", PolicyTarget, uses=_EDITED),
    period=choice("Over", LimitPeriod, uses=_EDITED),
    action=choice("Then", LimitAction, uses=_EDITED),
    limit_amount=quantity("Limit", uses=_EDITED),
    applicability_key=role("Claimants with the role", uses=_EDITED),
    priority=whole("Order", minimum=0, uses=_EDITED),
)

__all__: list[str] = []


# --- company cards ------------------------------------------------------------

_CARD_OPEN = ("active", "blocked")
_CARD_ANY = ("active", "blocked", "ended")

existing(
    CompanyCard,
    kind(
        "company_card",
        "Company card",
        read="expenses.cards.read",
        ends=kept("Lines of its statements point to it; it is ended."),
        change=CARDS_RIGHT,
        lifecycle=steps(
            "status",
            start="active",
            actions=(
                action(
                    "hand_out",
                    "Hand to a holder",
                    right=CARDS_RIGHT,
                    from_states=_CARD_OPEN,
                    ask={
                        "holder": suggested("Holder", of=people),
                        "from_day": day("From"),
                    },
                    undone_by="end_holding",
                ),
                action(
                    "end_holding",
                    "End the holder's time",
                    right=CARDS_RIGHT,
                    from_states=_CARD_ANY,
                    ask={"until_day": day("Last day")},
                    undone_by="hand_out",
                ),
                action(
                    "block",
                    "Block here (tell the issuer too)",
                    right=CARDS_RIGHT,
                    from_states=("active",),
                    to="blocked",
                    undone_by="unblock",
                ),
                action(
                    "unblock",
                    "In use again",
                    right=CARDS_RIGHT,
                    from_states=("blocked",),
                    to="active",
                    undone_by="block",
                ),
                action(
                    "end",
                    "End the card",
                    right=CARDS_RIGHT,
                    from_states=_CARD_OPEN,
                    to="ended",
                    undone_by="can't be undone: add the card again",
                ),
                action(
                    "take_statement",
                    "Take in statement lines",
                    right=STATEMENT_RIGHT,
                    from_states=_CARD_ANY,
                    ask={
                        "statement_lines": words(
                            "One a line: date,amount,out or in,reference,merchant,words"
                        )
                    },
                    undone_by="can't be undone here: mark a line taken in twice",
                ),
                action(
                    "bring_in",
                    "Bring in the bank's spending lines",
                    right=STATEMENT_RIGHT,
                    from_states=_CARD_ANY,
                    undone_by="can't be undone here: statement lines are facts",
                ),
                action(
                    "bring_in_one",
                    "Bring in one spending line",
                    right=STATEMENT_RIGHT,
                    from_states=_CARD_ANY,
                    ask={
                        "bank_line": suggested("Bank line", of=bank_spending),
                        "charged": quantity("Charged in our currency"),
                    },
                    optional=("charged",),
                    undone_by="can't be undone here: statement lines are facts",
                ),
                action(
                    "bring_in_back",
                    "Bring in one money-back line",
                    right=STATEMENT_RIGHT,
                    from_states=_CARD_ANY,
                    ask={
                        "bank_line": suggested("Money back", of=bank_money_back),
                        "charged": quantity("Charged in our currency"),
                    },
                    optional=("charged",),
                    undone_by="can't be undone here: statement lines are facts",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
    ),
    forms=True,
    name=words("Name", 160, uses=_SET_ONCE | Use.SEARCH, fixed=True),
    card_kind=choice("Kind", CardKind, uses=_SET_ONCE | Use.FILTER),
    issuer=words("Issued by", 160, uses=_SET_ONCE, fixed=True),
    last_four=words(
        "Last four digits (on an account of your own money, only lines that name "
        "them are this card's)",
        4,
        uses=_SET_ONCE | Use.SEARCH,
        fixed=True,
    ),
    expiry_month=words("Expires (year-month)", 7, uses=_SET_ONCE, fixed=True),
    currency_code=currency("Currency", uses=_SET_ONCE),
    line_limit=quantity("Limit for one line", uses=_EDITED),
    monthly_limit=quantity("Limit for a month", uses=_EDITED),
    starts_on=day("In use from", uses=_SET_ONCE),
    ends_on=day("Ended on", uses=Use.PAGE),
    status=choice("Status", CardStatus, uses=Use.LIST | Use.PAGE | Use.FILTER),
)

_LINE_OPEN = ("to_explain",)
#: Where a line with no entry can still be booked, or said to be booked.
_UNBOOKED = ("to_explain", "in_claim", "private", "matched", "disputed")

existing(
    CardLine,
    kind(
        "card_line",
        "Card line",
        read="expenses.card_line.read",
        ends=kept("A line of a statement: evidence of money spent."),
        change=CARDS_RIGHT,
        title="words",
        lifecycle=steps(
            "status",
            start="to_explain",
            # its claim may send it back, and a dispute ends
            left_otherwise=("in_claim", "disputed"),
            actions=(
                action(
                    "explain",
                    "Say what it was for",
                    right=CARDS_RIGHT,
                    from_states=_LINE_OPEN,
                    ask={
                        "category": suggested("Category", of=categories),
                        "description": words("What for", 500),
                        "vat": quantity("VAT inside it"),
                        "private_part": quantity("Of it private"),
                    },
                    optional=("vat", "private_part"),
                    undone_by="can't be undone here: remove the line from its claim",
                ),
                action(
                    "private",
                    "It was private",
                    right=CARDS_RIGHT,
                    from_states=("to_explain", "in_claim"),
                    ask={"private_amount": quantity("Amount (empty: all of it)")},
                    optional=("private_amount",),
                    undone_by="not_private",
                ),
                action(
                    "not_private",
                    "Not private after all",
                    right=CARDS_RIGHT,
                    from_states=("private", "to_explain", "in_claim"),
                    reason=True,
                    undone_by="private",
                ),
                action(
                    "no_proof",
                    "No proof, accepted",
                    right=CARDS_RIGHT,
                    from_states=("in_claim", "to_explain"),
                    reason=True,
                    undone_by="can't be undone: remove the line from its claim",
                ),
                action(
                    "refund_of",
                    "Money back for a purchase",
                    right=CARDS_RIGHT,
                    from_states=_LINE_OPEN,
                    ask={
                        "purchase": suggested("Purchase", of=purchases),
                        "part": suggested(
                            "Which part came back (where it has several)",
                            of=refund_parts,
                        ),
                    },
                    optional=("part",),
                    undone_by="not_a_refund",
                ),
                action(
                    "not_a_refund",
                    "Not a refund after all",
                    right=CARDS_RIGHT,
                    from_states=("matched",),
                    undone_by="refund_of",
                ),
                action(
                    "settled_before",
                    "Settled before",
                    right=STATEMENT_RIGHT,
                    from_states=_UNBOOKED,
                    ask={
                        "settled_how": words("How it was settled before the books", 200)
                    },
                    undone_by="can't be undone: correct it by a journal",
                ),
                action(
                    "not_of_card",
                    "Not of this card",
                    right=CARDS_RIGHT,
                    from_states=_LINE_OPEN,
                    reason=True,
                    undone_by="can't be undone: bring the bank line in again",
                ),
                action(
                    "book_line",
                    "Book it",
                    right=STATEMENT_RIGHT,
                    from_states=_UNBOOKED,
                    undone_by="can't be undone: an entry is posted once",
                ),
                action(
                    "in_opening",
                    "Already in the opening balance",
                    right=STATEMENT_RIGHT,
                    from_states=_UNBOOKED,
                    ask={
                        "opening_entry": words(
                            "Which opening entry holds this line on the card "
                            "spending to explain account (nothing is booked)",
                            200,
                        )
                    },
                    undone_by="can't be undone: correct it by a journal",
                ),
                action(
                    "our_payment",
                    "Our payment to the card company",
                    right=CARDS_RIGHT,
                    from_states=_LINE_OPEN,
                    ask={"payment": words("Which payment", 200)},
                    undone_by="can't be undone: the line is counter-booked",
                ),
                action(
                    "repays",
                    "The holder paying private spending",
                    right=CARDS_RIGHT,
                    from_states=_LINE_OPEN,
                    ask={"debt": suggested("Private spending", of=private_debts)},
                    undone_by="can't be undone here: taken back on the advance",
                ),
                action(
                    "dispute",
                    "Dispute it",
                    right=CARDS_RIGHT,
                    from_states=_LINE_OPEN,
                    reason=True,
                    undone_by="dispute_over",
                ),
                action(
                    "dispute_over",
                    "The dispute is over",
                    right=CARDS_RIGHT,
                    from_states=("disputed",),
                    undone_by="dispute",
                ),
                action(
                    "double",
                    "Taken in twice",
                    right=CARDS_RIGHT,
                    from_states=_LINE_OPEN,
                    ask={"first": suggested("The line it doubles", of=twins)},
                    reason=True,
                    undone_by="can't be undone: take the line in again",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        shown=(
            shown_to(
                STAFF,
                account="holder_party_id",
                fields=(
                    "day",
                    "direction",
                    "amount",
                    "currency_code",
                    "booked_amount",
                    "merchant",
                    "words",
                    "reference",
                    "note",
                    "status",
                ),
                actions=("explain", "private", "dispute"),
            ),
        ),
    ),
    card_id=link("company_card", "Card", uses=_SHOWN),
    day=day("Day", uses=_SHOWN),
    direction=choice("Money", CardLineDirection, uses=_SHOWN | Use.FILTER),
    amount=quantity("Amount", uses=_SHOWN),
    currency_code=words("Currency", 3, uses=_SHOWN),
    booked_amount=quantity("In the company's money", uses=_SHOWN),
    booked_day=day("Booked on", uses=Use.PAGE),
    merchant=words("Merchant", 200, uses=_SHOWN | Use.SEARCH),
    words=words("Words", 500, uses=Use.PAGE | Use.SEARCH),
    reference=words("Reference", 200, uses=Use.PAGE | Use.SEARCH),
    note=words("Note", 500, uses=_SHOWN),
    status=choice("Status", CardLineState, uses=_SHOWN | Use.FILTER),
)
