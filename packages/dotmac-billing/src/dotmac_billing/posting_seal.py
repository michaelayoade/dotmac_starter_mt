"""Billing's opening seal summary (GAP-7 B1; architect REVIEW-R1b sections 12-13).

Only billing knows the seal row, the held partitions and which of its stored
consequences were ``pre_seal`` for a window, so billing states the summary as its
own frozen type. It structurally satisfies accounting's ``OpeningSealSummaryLike``
(no shared type, no import in either direction); binding it as accounting's source
port is the composition's. Read-only: no write, nothing on the money path.

Item set: every stored consequence of the window with ``admission = "pre_seal"``
(``post_seal`` and ``held_release`` are excluded: the intake checks the summary
against its own ``pre_seal`` rows). Order: ``sequence_ordered`` (element by element
by code point; sequences are unique within a summary, else the read refuses).
Chain: ``summary_chain_digest`` over ``(document_id, version, fingerprint)`` in
that order.
``held_partition_keys``: the seal's held accounts as text, ascending and unique.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from dotmac_kernel.cache import TenantScope
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_billing import models
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.posting_contract import sequence_ordered, summary_chain_digest


@dataclass(frozen=True, slots=True)
class OpeningSealSummaryV1:
    """Billing's own seal summary; structurally what accounting's
    ``OpeningSealSummaryLike`` Protocol asks for (no shared type, no mapping)."""

    window_ref: str
    sealed_at: datetime
    pre_seal_count: int
    chained_digest: str
    held_partition_keys: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (
            not self.window_ref
            or self.sealed_at.tzinfo is None
            or self.sealed_at.utcoffset() is None
            or type(self.pre_seal_count) is not int
            or self.pre_seal_count < 0
            or re.fullmatch(r"[0-9a-f]{64}", self.chained_digest) is None
            or list(self.held_partition_keys) != sorted(set(self.held_partition_keys))
        ):
            raise ValueError("invalid opening seal summary")


def pre_seal_items(
    payloads: Iterable[Mapping[str, Any]], window_ref: str
) -> list[tuple[tuple[str, ...], str, str, str]]:
    """The rows ``(sequence, document_id, version, fingerprint)`` of a window: its
    ``pre_seal`` consequences, unordered (``sequence_ordered`` orders them)."""
    chosen = [
        p
        for p in payloads
        if p["opening"] is not None
        and p["opening"]["window_ref"] == window_ref
        and p["opening"]["admission"] == "pre_seal"
    ]
    return [
        (
            tuple(p["sequence"]),
            p["source"]["document_id"],
            p["source"]["version"],
            p["source"]["fingerprint"],
        )
        for p in chosen
    ]


def summarize_opening_seal(
    db: Session, scope: TenantScope, *, window_ref: str
) -> OpeningSealSummaryV1 | None:
    """The summary of ``window_ref``, or ``None`` while the window is unsealed or
    when ``window_ref`` is not billing's window for this scope."""
    from dotmac_billing.opening_window_queries import (
        get_opening_window,
        get_opening_window_seal,
    )

    window = get_opening_window(db, scope=scope)
    if window is None or str(window.window_id) != window_ref:
        return None
    seal = get_opening_window_seal(db, scope=scope)
    if seal is None:
        return None
    C = models.PostingConsequence
    payloads = db.execute(
        select(C.payload).where(
            C.tenant_id == scope.tenant_id, C.disposition == "opening"
        )
    ).scalars()
    rows = pre_seal_items(payloads, window_ref)
    if len({row[0] for row in rows}) != len(rows):
        # The sequence carries the fact id, so a repeat is a data fault: the intake
        # would read it as a mismatch. Fail closed with a named code instead.
        raise BillingRuleViolation(
            "opening_seal_sequence_duplicate",
            "pre_seal consequences of the window share a sequence",
        )
    items = sequence_ordered(rows)
    return OpeningSealSummaryV1(
        window_ref=window_ref,
        sealed_at=seal.recorded_at,
        pre_seal_count=len(items),
        chained_digest=summary_chain_digest(items),
        held_partition_keys=tuple(
            sorted({str(account) for account in seal.command.held_account_ids})
        ),
    )


__all__ = ["OpeningSealSummaryV1", "pre_seal_items", "summarize_opening_seal"]
