"""Names the manifest and the commands share."""

IMPORT_STATEMENT = "banking.statement.import"
RECORD_OBSERVATION = "banking.observation.record"
WITHDRAW_OBSERVATION = "banking.observation.withdraw"
ACCEPT_MATCH = "banking.match.accept"
RECORD_TRANSFER = "banking.transfer.record"
BOOK_TRANSFER = "banking.transfer.book"
PREPARE_RECONCILIATION = "banking.reconciliation.prepare"
APPROVE_RECONCILIATION = "banking.reconciliation.approve"
REFUSE_RECONCILIATION = "banking.reconciliation.refuse"
REOPEN_RECONCILIATION = "banking.reconciliation.reopen"
CONFIRM_LINE = "banking.statement_line.confirm"
SAME_LINE = "banking.statement_line.same"
TURN_DOWN = "banking.statement_line.turn_down"
OFFER_AGAIN = "banking.statement_line.offer_again"
DELETE_RECONCILIATION = "banking.reconciliation.delete"
MAKE_BANK_FILE = "banking.bank_file.make"
FINISH_BANK_FILE = "banking.bank_file.finish"
COMPARED_WITH_BANK = "banking.account.compared_with_bank"
TAKE_BANK_FILE = "banking.bank_file.take"
LEAVE_OUT_LINE = "banking.bank_file.leave_out"
LINE_UNKNOWN = "banking.bank_file.line_unknown"
LINE_PAID = "banking.bank_file.line_paid"
PAID_ALL = "banking.bank_file.paid_all"
LINE_NOT_PAID = "banking.bank_file.line_not_paid"
BOOK_AND_MATCH = "banking.match.book"
UNBOOK_MATCH = "banking.match.unbook"

COMMANDS = {
    IMPORT_STATEMENT: "Import a bank statement",
    RECORD_OBSERVATION: "Record money seen elsewhere",
    WITHDRAW_OBSERVATION: "Withdraw money that never came or went",
    ACCEPT_MATCH: "Match a bank line",
    RECORD_TRANSFER: "Record a transfer between accounts",
    BOOK_TRANSFER: "Book a transfer",
    PREPARE_RECONCILIATION: "Prepare a reconciliation",
    APPROVE_RECONCILIATION: "Approve a reconciliation",
    REFUSE_RECONCILIATION: "Refuse a reconciliation",
    REOPEN_RECONCILIATION: "Correct an approved reconciliation",
    CONFIRM_LINE: "Say a doubtful line is not double",
    SAME_LINE: "Say a doubtful line is the same as another",
    TURN_DOWN: "Turn down what a bank line is suggested to be",
    OFFER_AGAIN: "Offer the turned-down suggestions of a bank line again",
    DELETE_RECONCILIATION: "Delete an unapproved reconciliation",
    MAKE_BANK_FILE: "Make a bank payment file",
    FINISH_BANK_FILE: "Finish a bank payment file",
    TAKE_BANK_FILE: "Take a bank payment file",
    LEAVE_OUT_LINE: "Leave a payment out of a bank file",
    LINE_UNKNOWN: "Say the bank has not said what became of a line",
    LINE_PAID: "Say the bank paid a line",
    PAID_ALL: "The bank paid a file",
    LINE_NOT_PAID: "Say the bank did not pay a line",
    BOOK_AND_MATCH: "Book a bank line and match it",
    UNBOOK_MATCH: "Take back a booked bank line",
}

#: The one order rows are locked in. An account comes before all that hangs on it.
LOCK_ORDER = (
    "bank_institutions",
    "booking_rules",
    "bank_accounts",
    "bank_statements",
    "bank_statement_lines",
    "cash_account_observations",
    "bank_transfers",
    "match_decisions",
    "match_allocations",
    "reconciliations",
    "bank_files",
    "bank_file_lines",
    "bank_file_takes",
    "payment_claims",
)
