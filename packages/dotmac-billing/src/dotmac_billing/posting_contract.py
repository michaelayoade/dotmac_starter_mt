"""Billing's own frozen type for ``billing.posting.consequence.v1``.

The message is an instance of accounting's intake schema
``accounting.posting.consequence.v1`` with ``owner='billing'``. Billing ships
this type itself and never imports accounting (ADR 0006 section 2); a
conformance test serialises it against accounting's published schema digest
(``tests/test_billing_posting_conformance.py``; the pin is isolated in
``posting_pin.py``).

The message is account-free and policy-free: roles, structural keys and signed
integer minor units (debit positive). Canonical digest, restated from the
schema's rule so billing needs only the standard library:

1. take the document without ``digest``;
2. instants are UTC with six fractional digits and ``Z``; ``exchange_rate`` is
   the canonical decimal text; ``keys`` pairs are sorted by name; ``lines`` and
   ``sequence`` keep their order;
3. JSON with sorted keys, separators ``(",", ":")``, ``ensure_ascii=False``,
   ``allow_nan=False``, UTF-8;
4. SHA-256, lowercase hex.

Dispositions: ``post`` (non-empty lines, no reason, no ``opening``);
``no_posting`` (``lines == []``, a stable ``reason_code``: nothing to post);
``opening`` (non-empty clearing-form lines plus an ``opening`` object; the
producer never chooses carried versus clearing, the intake applies the
``opening_items`` setting).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final

SCHEMA_ID: Final = "accounting.posting.consequence.v1"
OWNER: Final = "billing"
DOCUMENT_KIND: Final = "accounting_fact"
MAX_AMOUNT: Final = 2**53 - 1
MAX_LINES: Final = 500
MAX_KEYS: Final = 8
POST: Final = "post"
ADMISSIONS: Final = frozenset({"pre_seal", "post_seal", "held_release"})
NO_POSTING: Final = "no_posting"
OPENING: Final = "opening"
_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


class PostingContractError(ValueError):
    """The consequence billing was about to emit violates its own contract."""


def canonical_instant(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise PostingContractError("instants must be timezone-aware")
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def canonical_json_bytes(document: object) -> bytes:
    return json.dumps(
        document,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def digest_of(document: Mapping[str, Any]) -> str:
    body = {k: v for k, v in document.items() if k != "digest"}
    return hashlib.sha256(canonical_json_bytes(body)).hexdigest()


@dataclass(frozen=True, slots=True)
class ConsequenceLine:
    role: str
    keys: tuple[tuple[str, str], ...]
    amount: int
    memo_code: str | None = None

    def __post_init__(self) -> None:
        if (
            _CODE.fullmatch(self.role) is None
            or type(self.amount) is not int
            or self.amount == 0
            or abs(self.amount) > MAX_AMOUNT
            or len(self.keys) > MAX_KEYS
            or len({name for name, _ in self.keys}) != len(self.keys)
            or any(
                _CODE.fullmatch(name) is None or not value or value != value.strip()
                for name, value in self.keys
            )
            or (self.memo_code is not None and _CODE.fullmatch(self.memo_code) is None)
        ):
            raise PostingContractError("invalid consequence line")

    def wire(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "keys": [[n, v] for n, v in sorted(self.keys)],
            "amount": self.amount,
            "memo_code": self.memo_code,
        }


@dataclass(frozen=True, slots=True)
class SourceIdentity:
    document_id: str
    version: str
    fingerprint: str

    def wire(self) -> dict[str, str]:
        return {
            "owner": OWNER,
            "document_kind": DOCUMENT_KIND,
            "document_id": self.document_id,
            "version": self.version,
            "fingerprint": self.fingerprint,
        }


@dataclass(frozen=True, slots=True)
class OpeningInfo:
    """``{window_ref, admission}``: the custody unit and how the fact was admitted
    (``pre_seal``: no seal row existed for the window in the emitting transaction;
    ``post_seal``: one did; ``held_release``: the hold-admission path for a
    partition the seal listed as held). No instant is carried."""

    window_ref: str
    admission: str

    def __post_init__(self) -> None:
        if not self.window_ref or self.admission not in ADMISSIONS:
            raise PostingContractError("invalid opening admission")


@dataclass(frozen=True, slots=True)
class PostingConsequence:
    source: SourceIdentity
    partition_key: str
    sequence: tuple[str, ...]
    occurred_at: datetime
    committed_at: datetime
    currency: str
    minor_units: int
    disposition: str
    reason_code: str | None
    lines: tuple[ConsequenceLine, ...]
    reverses: SourceIdentity | None = None
    exact_negation: bool = False
    opening: OpeningInfo | None = None
    exchange_rate: Decimal = Decimal(1)
    digest: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        d = self.disposition
        if (
            d not in (POST, NO_POSTING, OPENING)
            or (d == NO_POSTING) != (self.reason_code is not None)
            or (d == NO_POSTING and self.lines)
            or (
                d != NO_POSTING
                and not self.lines
                and not (d == POST and self.exact_negation)
            )
            or (d == OPENING) != (self.opening is not None)
            or (self.exact_negation and self.reverses is None)
            or len(self.lines) > MAX_LINES
            or self.exchange_rate != 1
            or not 0 <= self.minor_units <= 6
            or re.fullmatch(r"[A-Z]{3}", self.currency) is None
            or not self.sequence
            or (
                self.reason_code is not None
                and _CODE.fullmatch(self.reason_code) is None
            )
        ):
            raise PostingContractError("consequence disposition and lines disagree")
        if _HEX64.fullmatch(self.source.fingerprint) is None:
            raise PostingContractError("source fingerprint must be sha256 hex")

    def unbalanced_by(self) -> int:
        return sum(line.amount for line in self.lines)

    def document(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA_ID,
            "source": self.source.wire(),
            "partition_key": self.partition_key,
            "sequence": list(self.sequence),
            "occurred_at": canonical_instant(self.occurred_at),
            "committed_at": canonical_instant(self.committed_at),
            "currency": self.currency,
            "minor_units": self.minor_units,
            "exchange_rate": "1",
            "disposition": self.disposition,
            "reason_code": self.reason_code,
            "lines": [line.wire() for line in self.lines],
            "reverses": None if self.reverses is None else self.reverses.wire(),
            "exact_negation": self.exact_negation,
            "opening": (
                None
                if self.opening is None
                else {
                    "window_ref": self.opening.window_ref,
                    "admission": self.opening.admission,
                }
            ),
        }

    def to_wire(self) -> dict[str, Any]:
        """The wire payload with its digest. Refuses an unbalanced message."""
        if self.unbalanced_by() != 0:
            raise PostingContractError("consequence lines do not balance")
        document = self.document()
        document["digest"] = digest_of(document)
        return document


CHAIN_SEED: Final = "0" * 64


def summary_chain_digest(items: Iterable[tuple[str, str, str]]) -> str:
    """The chain digest of a seal or window summary (accounting's rule, restated).

    ``items`` are ``(document_id, version, fingerprint)`` in the caller's order,
    which MUST be the consequences' ``sequence`` order (use ``sequence_ordered``).
    ``h`` starts as 64 zeros and, for each item, ``h = sha256(canonical_json([h,
    document_id, version, fingerprint]))``; an empty set is the seed. Order is
    significant. The JSON array keeps it unambiguous even if a value contains a
    separator character. No sorting happens here.
    """
    chained = CHAIN_SEED
    for document_id, version, fingerprint in items:
        chained = hashlib.sha256(
            canonical_json_bytes([chained, document_id, version, fingerprint])
        ).hexdigest()
    return chained


def sequence_ordered(
    rows: Iterable[tuple[Sequence[str], str, str, str]],
) -> list[tuple[str, str, str]]:
    """``(sequence, document_id, version, fingerprint)`` rows as chain items,
    ordered by ``sequence`` element by element by code point (so ``"10" < "9"``)."""
    return [
        (document_id, version, fingerprint)
        for _sequence, document_id, version, fingerprint in sorted(
            rows, key=lambda row: list(row[0])
        )
    ]


def sequence_parts(
    occurred_at: datetime,
    billing_account_id: str,
    source_version: int,
    fact_version: int,
    fact_id: str,
) -> tuple[str, ...]:
    """Fixed-width parts: instant, account, zero-padded ints, lowercase id."""
    return (
        canonical_instant(occurred_at),
        billing_account_id.lower(),
        f"{source_version:020d}",
        f"{fact_version:04d}",
        fact_id.lower(),
    )


__all__ = [
    "DOCUMENT_KIND",
    "MAX_AMOUNT",
    "NO_POSTING",
    "OPENING",
    "OWNER",
    "POST",
    "SCHEMA_ID",
    "ConsequenceLine",
    "OpeningInfo",
    "PostingConsequence",
    "PostingContractError",
    "SourceIdentity",
    "canonical_instant",
    "canonical_json_bytes",
    "sequence_ordered",
    "summary_chain_digest",
    "digest_of",
    "sequence_parts",
]
