"""Records of accounting that only its own commands and jobs write: what each is.
Nothing is made, changed, taken out or listed from these; no change history,
which would show a record to readers without the right to it."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Use,
    amount,
    currency,
    day,
    existing,
    kept,
    kind,
    moment,
    none,
    removed_only,
    text,
    whole,
)

from dotmac_accounting.models import (
    MoneyException,
    OpeningWord,
    RefusedBooking,
)

audited(record=False)(MoneyException)
existing(
    MoneyException,
    kind(
        "money_exception",
        "Money finding",
        # a right of its own: the findings speak of more than journals
        read="accounting.money_finding.read",
        change="accounting.money_finding.read",
        lifecycle=none("found until solved"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="record_id",
        screen_only="Its own commands write it.",
        ends=removed_only("when the check runs again"),
        made_by=("accounting.money_checks",),
    ),
    record_id=text("Record", 255),
)

# its history is as its model already says
existing(
    RefusedBooking,
    kind(
        # the code says whose right it reads under, so that its list has a name
        # of its own beside the journal's
        "journal_refused",
        "Refused booking",
        plural="Not booked yet",
        read="accounting.journal.read",
        change="accounting.journal.change",
        lifecycle=none("refused until settled"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="document_id",
        screen_only="Its own commands write it.",
        ends=kept("Money history."),
    ),
    document_id=text("Document", 255, uses=Use.LIST | Use.PAGE | Use.SEARCH),
    owner=text("From", 120, uses=Use.LIST | Use.PAGE),
    day=day("Day", uses=Use.LIST | Use.PAGE | Use.SORT),
    amount=amount("Amount", currency="currency_code", uses=Use.LIST | Use.PAGE),
    currency_code=currency("Currency", uses=Use.LIST | Use.PAGE),
    reason=text("Why not", uses=Use.LIST | Use.PAGE),
    settled_at=moment("Booked or taken back", uses=Use.LIST | Use.PAGE),
)

audited(record=False)(OpeningWord)
existing(
    OpeningWord,
    kind(
        "journal_opening_word",
        "Opening balance word",
        plural="Said to be in the opening balance",
        read="accounting.journal.read",
        change="accounting.journal.change",
        lifecycle=none("said or taken back"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="document_id",
        screen_only="Its own buttons write it.",
        ends=kept("Money history."),
    ),
    document_id=text("Document", 255, uses=Use.LIST | Use.PAGE | Use.SEARCH),
    document_kind=text("Kind", 80, uses=Use.PAGE),
    owner=text("From", 120, uses=Use.LIST | Use.PAGE),
    number=whole("Turn", uses=Use.LIST | Use.PAGE),
    word=text("Word", 12, uses=Use.LIST | Use.PAGE),
    invoice_day=day("Invoice date", uses=Use.LIST | Use.PAGE | Use.SORT),
    currency_code=currency("Currency", uses=Use.LIST | Use.PAGE),
    reason=text("Why", uses=Use.LIST | Use.PAGE),
    actor_ref=text("By", 255, uses=Use.PAGE),
    said_at=moment("Said at", uses=Use.LIST | Use.PAGE),
)
