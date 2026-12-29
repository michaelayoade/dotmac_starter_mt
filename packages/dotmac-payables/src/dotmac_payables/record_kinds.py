"""The definitions of payables' records that only its own commands write: what
each is, how it ends and what refuses removal. Nothing is made, changed, taken
out or listed from these; no change history, which would show a record to
readers without the right to it."""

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
)

from dotmac_payables.models import TaxDeferralPolicy

audited(record=False)(TaxDeferralPolicy)
existing(
    TaxDeferralPolicy,
    kind(
        "tax_deferral_policy",
        "Hold this tax until the bill is paid",
        plural="Supplier tax held until paid",
        read="payables.settings.manage",
        change="payables.settings.manage",
        lifecycle=none("set or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="evidence_reference",
        no_import="A person says it on its page: it can't be changed.",
        ends=kept("Tax already released was booked from it."),
    ),
    forms=True,
    evidence_reference=text("Reason or paper", 255, uses=Use.LIST),
    declared_at=moment("Set on", uses=Use.LIST),
)
