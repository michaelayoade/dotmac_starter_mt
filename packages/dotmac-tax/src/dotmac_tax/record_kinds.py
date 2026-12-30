"""The definitions of tax's records that only its own commands write: what
each is. Nothing is made, changed, taken out or listed from these; no change
history, which would show a record to readers without the right to it."""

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

from dotmac_tax.models import (
    StatutoryReport,
    TaxSubjectClassification,
)

audited(record=False)(StatutoryReport)
existing(
    StatutoryReport,
    kind(
        "statutory_report",
        "Statutory report",
        read="tax.return.read",
        change="tax.return.change",
        lifecycle=none("made once"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="snapshot_ref",
        screen_only="Its own commands write it.",
        ends=kept("What was reported."),
        made_by=(
            "tax.filing_period.make_return",
            "tax.return.correct",
            "tax.tax_return.amend",
        ),
    ),
    snapshot_ref=text("Kept copy", 240),
)

audited(record=False)(TaxSubjectClassification)
existing(
    TaxSubjectClassification,
    kind(
        "tax_classification",
        "Tax classification",
        read="tax.rule.read",
        change="tax.rule.change",
        lifecycle=none("replaced by a newer one"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="subject_ref",
        screen_only="Its own commands write it.",
        ends=kept("Tax worked out stands on it."),
        made_by=(
            "tax.code.classify",
            "tax.customer_treatment.create",
            "tax.customer_treatment.change",
        ),
    ),
    subject_ref=text("Subject", 240),
)
