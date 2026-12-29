"""The definitions of banking's records that only its own commands write: what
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

from dotmac_banking.models import (
    MatchPolicy,
)

audited(record=False)(MatchPolicy)
existing(
    MatchPolicy,
    kind(
        "match_policy",
        "Matching rule",
        read="banking.match.read",
        change="banking.statement.match",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        screen_only="Its own commands write it.",
        ends=kept("Matches stand on it."),
    ),
    name=text("Name", 200),
)
