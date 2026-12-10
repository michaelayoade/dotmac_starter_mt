"""Conformance kit for producers of ``accounting.posting.consequence.v1``.

A producer (billing B1) pins ``SCHEMA_DIGEST_V1`` in ITS OWN repository and runs
this kit in its test suite. The kit is non-vacuous: it fails when accounting's
published schema stops hashing to the producer's pinned value, when the
producer's serialiser does not reproduce the golden bytes and digests below,
and when a deliberately broken payload is accepted.

Typical producer test::

    from dotmac_accounting import posting_conformance as kit

    PINNED = "<64-hex copied from accounting's release notes>"

    def test_schema_pin():
        kit.assert_schema_pin(PINNED)

    def test_wire_form():
        # ``to_wire`` builds the producer's own frozen type from the logical
        # content and returns its serialised, digest-bearing payload.
        kit.assert_roundtrip(lambda logical: my_type_from(logical).to_wire())

    def test_real_message_conforms():
        report = kit.check_payload(real_payload, catalogue=my_published_catalogue)
        assert report.ok, report

Producers must emit ``amount`` as an integer literal (``1075``, never ``1075.0``
or ``1.075e3``): JSON Schema treats ``1075.0`` as an integer, but the wire
validator and the canonical digest do not accept a float.

The vectors are data. Their example role names and keys follow the design's
billing catalogue so a producer can run them unchanged, but accounting registers
no producer catalogue: callers pass their own.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from dotmac_accounting.posting_catalogue import RoleCatalogue
from dotmac_accounting.posting_contract import (
    SCHEMA_DIGEST_V1,
    ContractViolation,
    PostingConsequenceV1,
    consequence_schema_v1,
    digest_of_document,
    schema_digest,
    seal_payload,
    validate_payload,
)


def _base() -> dict[str, Any]:
    return {
        "schema": "accounting.posting.consequence.v1",
        "source": {
            "owner": "billing",
            "document_kind": "accounting_fact",
            "document_id": "fact-0001",
            "version": "1",
            "fingerprint": "a" * 64,
        },
        "partition_key": "acct-0001",
        "sequence": ["2026-12-01T10:00:00.000000Z", "acct-0001", "1", "1", "fact-0001"],
        "occurred_at": "2026-12-01T10:00:00.000000Z",
        "committed_at": "2026-12-01T10:00:01.000000Z",
        "currency": "NGN",
        "minor_units": 2,
        "exchange_rate": "1",
        "disposition": "post",
        "reason_code": None,
        "lines": [
            {"role": "receivable", "keys": [], "amount": 107500, "memo_code": None},
            {
                "role": "revenue",
                "keys": [["revenue_class", "internet"]],
                "amount": -100000,
                "memo_code": None,
            },
            {
                "role": "output_tax_unsettled",
                "keys": [
                    ["document_issued_on", "2026-12-01"],
                    ["tax_code_id", "vat-std"],
                ],
                "amount": -7500,
                "memo_code": None,
            },
        ],
        "reverses": None,
        "exact_negation": False,
        "opening": None,
    }


def logical_vectors() -> dict[str, dict[str, Any]]:
    """Logical content of each vector (no ``digest``); a producer feeds these to
    its own type. ``non_canonical_input`` differs from its canonical form
    (unsorted keys, a non-UTC offset, a non-canonical decimal)."""
    base = _base()

    reversal = copy.deepcopy(base)
    reversal["source"].update(document_id="fact-0002", fingerprint="b" * 64)
    reversal["sequence"] = [
        "2026-12-02T10:00:00.000000Z",
        "acct-0001",
        "1",
        "2",
        "fact-0002",
    ]
    reversal["occurred_at"] = "2026-12-02T10:00:00.000000Z"
    reversal["committed_at"] = "2026-12-02T10:00:01.000000Z"
    for line in reversal["lines"]:
        line["amount"] = -line["amount"]
    reversal["reverses"] = copy.deepcopy(base["source"])
    reversal["exact_negation"] = True

    no_posting = copy.deepcopy(base)
    no_posting["source"].update(document_id="fact-0003", fingerprint="c" * 64)
    no_posting["disposition"] = "no_posting"
    no_posting["reason_code"] = "lane_neutral"
    no_posting["lines"] = []

    opening = copy.deepcopy(base)
    opening["source"].update(document_id="fact-0004", fingerprint="d" * 64)
    opening["disposition"] = "opening"
    opening["reason_code"] = None
    opening["lines"] = [
        {"role": "receivable", "keys": [], "amount": 5000, "memo_code": None},
        {
            "role": "opening_clearing",
            "keys": [["lane", "receivable"]],
            "amount": -5000,
            "memo_code": None,
        },
    ]
    opening["opening"] = {"window_ref": "window-0001", "admission": "pre_seal"}

    unprojected = copy.deepcopy(reversal)
    unprojected["source"].update(document_id="fact-0006", fingerprint="f" * 64)
    unprojected["lines"] = []

    held = copy.deepcopy(opening)
    held["source"].update(document_id="fact-0007", fingerprint="1" * 64)
    held["opening"] = {"window_ref": "window-0001", "admission": "held_release"}

    unsorted = copy.deepcopy(base)
    unsorted["source"].update(document_id="fact-0005", fingerprint="e" * 64)
    unsorted["lines"][2]["keys"] = [
        ["tax_code_id", "vat-std"],
        ["document_issued_on", "2026-12-01"],
    ]
    unsorted["occurred_at"] = "2026-12-01T11:00:00+01:00"
    unsorted["exchange_rate"] = "1.0"

    return {
        "post_invoice": base,
        "exact_negation_reversal": reversal,
        "no_posting_lane_neutral": no_posting,
        "opening": opening,
        "non_canonical_input": unsorted,
        "exact_negation_unprojected": unprojected,
        "opening_held_release": held,
    }


#: Pinned digests of the canonical vectors. A change to the canonicalisation
#: rule changes them and fails every producer's run.
GOLDEN_DIGESTS: Final[Mapping[str, str]] = {
    "post_invoice": (
        "57512b0f1f99cd85fcaae0fc7d9f786a686ca7c9c8a989722f8e900b955a16ca"
    ),
    "exact_negation_reversal": (
        "cf9bbefe326056ae31b8fa1fb8f4e7d239f7ccbca396f18c315ee47481e0ad9b"
    ),
    "no_posting_lane_neutral": (
        "b704f5927835caafa38a5d2d9a23f94167d7403e09c83822e1e66e8132e1a19e"
    ),
    "opening": ("838f0cbf0303951875626688c5da786a165fa19540775500b7ffaf340f8ab0a2"),
    "non_canonical_input": (
        "6d23e110aa8f1e0a18b295c9746d9371a03da7543fc197c2e7b127ea67e628a2"
    ),
    "exact_negation_unprojected": (
        "41da011c8d842bb15eaf485f820addf9f398281c65b2647f6943c0d3e5dc1173"
    ),
    "opening_held_release": (
        "befe24b1c29a04e98a65bd53bdb30dc1adfb510998242059d47b8eef07b20589"
    ),
}


def golden_payloads() -> dict[str, dict[str, Any]]:
    """Each vector as the canonical wire payload, digest included."""
    return {name: seal_payload(content) for name, content in logical_vectors().items()}


def broken_vectors() -> dict[str, tuple[dict[str, Any], str]]:
    """Payloads that must be refused: name -> (payload, violation code)."""
    base = golden_payloads()["post_invoice"]

    def mutate(fn: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
        copy_ = copy.deepcopy(base)
        fn(copy_)
        return copy_

    return {
        "unknown_field": (mutate(lambda p: p.update(extra=1)), "unknown_field"),
        "missing_digest": (mutate(lambda p: p.pop("digest")), "missing_field"),
        "wrong_schema": (
            mutate(lambda p: p.update(schema="x.v2")),
            "unsupported_schema",
        ),
        "naive_instant": (
            mutate(lambda p: p.update(occurred_at="2026-12-01T10:00:00")),
            "invalid_instant",
        ),
        "float_amount": (
            mutate(lambda p: p["lines"][0].update(amount=1075.5)),
            "amount_not_integer_minor_units",
        ),
        "bool_amount": (
            mutate(lambda p: p["lines"][0].update(amount=True)),
            "amount_not_integer_minor_units",
        ),
        "duplicate_key_name": (
            mutate(lambda p: p["lines"][1].update(keys=[["a", "1"], ["a", "2"]])),
            "duplicate_key_name",
        ),
        "post_with_reason": (
            mutate(lambda p: p.update(reason_code="x")),
            "reason_forbidden",
        ),
        "negation_without_reverses": (
            mutate(lambda p: p.update(exact_negation=True)),
            "requires_reverses",
        ),
        "short_digest": (mutate(lambda p: p.update(digest="abc")), "invalid_sha256"),
        "zero_amount": (
            mutate(lambda p: p["lines"][0].update(amount=0)),
            "amount_zero",
        ),
        "amount_beyond_2_pow_53": (
            mutate(lambda p: p["lines"][0].update(amount=2**53)),
            "amount_not_integer_minor_units",
        ),
        "no_posting_with_lines": (
            mutate(lambda p: p.update(disposition="no_posting", reason_code="x")),
            "lines_forbidden",
        ),
        "post_with_opening": (
            mutate(
                lambda p: p.update(
                    opening={"window_ref": "window-0001", "admission": "pre_seal"}
                )
            ),
            "opening_forbidden",
        ),
        "opening_without_object": (
            mutate(lambda p: p.update(disposition="opening")),
            "requires_opening",
        ),
        "opening_bad_admission": (
            mutate(
                lambda p: p.update(
                    disposition="opening",
                    reason_code=None,
                    opening={"window_ref": "window-0001", "admission": "sealed"},
                )
            ),
            "invalid_admission",
        ),
        "opening_with_sealed_at": (
            mutate(
                lambda p: p.update(
                    disposition="opening",
                    reason_code=None,
                    opening={
                        "window_ref": "window-0001",
                        "admission": "pre_seal",
                        "sealed_at": "2026-11-30T23:59:59.000000Z",
                    },
                )
            ),
            "unknown_field",
        ),
        "post_empty_without_negation": (
            mutate(lambda p: p.update(lines=[])),
            "lines_required",
        ),
        "lone_surrogate": (
            mutate(lambda p: p.update(partition_key="a\ud800")),
            "invalid_text",
        ),
        "instant_overflow": (
            mutate(lambda p: p.update(occurred_at="0001-01-01T00:00:00+05:00")),
            "invalid_instant",
        ),
    }


#: Three fixed rows ``(sequence, document_id, version, fingerprint)``, listed out
#: of order and with a code-point trap (``"10"`` sorts before ``"9"`` as text).
#: ``sequence_ordered`` turns them into ``CHAIN_ITEMS``.
CHAIN_ROWS: Final = (
    (("2026-12-01T10:00:00.000000Z", "b"), "fact-0002", "1", "b" * 64),
    (("2026-12-01T09:00:00.000000Z", "10"), "fact-0003", "2", "c" * 64),
    (("2026-12-01T09:00:00.000000Z", "9"), "fact-0001", "1", "a" * 64),
)
#: The same three as chain items ``(document_id, version, fingerprint)``, already
#: in ``sequence`` order: what ``summary_chain_digest`` is called with.
CHAIN_ITEMS: Final = (
    ("fact-0003", "2", "c" * 64),
    ("fact-0001", "1", "a" * 64),
    ("fact-0002", "1", "b" * 64),
)
CHAIN_GOLDEN: Final = "1ff759f67eb5aef84512deb5077c28ff23da39c05a07be99a515924617b48573"


def assert_chain(
    chain: Callable[[Iterable[tuple[str, str, str]]], str],
) -> None:
    """A producer's own ``summary_chain_digest`` must reproduce ``CHAIN_GOLDEN``
    over ``CHAIN_ITEMS`` (``(document_id, version, fingerprint)`` in ``sequence``
    order), return the 64-zero seed for an empty set, and be order-sensitive."""
    if chain(()) != "0" * 64:
        raise AssertionError("chain of an empty set must be the 64-zero seed")
    if chain(CHAIN_ITEMS) != CHAIN_GOLDEN:
        raise AssertionError("chain digest differs from CHAIN_GOLDEN")
    if chain(tuple(reversed(CHAIN_ITEMS))) == CHAIN_GOLDEN:
        raise AssertionError("chain digest must depend on item order")


def assert_seal_summary_conforms(value: object) -> None:
    """A producer's seal summary must expose the five ``OpeningSealSummaryLike``
    attributes with the right types, an aware ``sealed_at``, a 64-hex
    ``chained_digest`` and ascending, unique ``held_partition_keys``. Structural
    only: no accounting type is required, and the intake validates again."""
    import re
    from datetime import datetime

    for name in (
        "window_ref",
        "sealed_at",
        "pre_seal_count",
        "chained_digest",
        "held_partition_keys",
    ):
        if not hasattr(value, name):
            raise AssertionError(f"seal summary lacks {name!r}")
    ref = value.window_ref  # type: ignore[attr-defined]
    sealed = value.sealed_at  # type: ignore[attr-defined]
    count = value.pre_seal_count  # type: ignore[attr-defined]
    digest = value.chained_digest  # type: ignore[attr-defined]
    keys = value.held_partition_keys  # type: ignore[attr-defined]
    if not isinstance(ref, str) or not ref:
        raise AssertionError("window_ref must be non-empty text")
    if (
        not isinstance(sealed, datetime)
        or sealed.tzinfo is None
        or sealed.utcoffset() is None
    ):
        raise AssertionError("sealed_at must be an aware datetime")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise AssertionError("pre_seal_count must be a non-negative integer")
    if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise AssertionError("chained_digest must be 64 lowercase hex")
    if not isinstance(keys, tuple) or not all(isinstance(k, str) and k for k in keys):
        raise AssertionError("held_partition_keys must be a tuple of text")
    if list(keys) != sorted(set(keys)):
        raise AssertionError("held_partition_keys must be ascending and unique")


@dataclass(frozen=True, slots=True)
class ConformanceReport:
    violations: tuple[tuple[str, str], ...]
    digest_ok: bool
    unbalanced_by: int | None
    undeclared_roles: tuple[str, ...]
    key_problems: tuple[tuple[str, str], ...]

    @property
    def ok(self) -> bool:
        return (
            not self.violations
            and self.digest_ok
            and not self.unbalanced_by
            and not self.undeclared_roles
            and not self.key_problems
        )


def check_payload(
    payload: Mapping[str, Any], *, catalogue: RoleCatalogue | None = None
) -> ConformanceReport:
    """What the intake checks before it consults any rule: wire shape, digest,
    balance and, with the producer's own catalogue, role and key declarations.
    Never raises."""
    violations = tuple(validate_payload(payload))
    if violations:
        return ConformanceReport(violations, False, None, (), ())
    try:
        message = PostingConsequenceV1.from_payload(payload)
    except ContractViolation as exc:
        return ConformanceReport(tuple(exc.violations), False, None, (), ())
    undeclared: tuple[str, ...] = ()
    problems: tuple[tuple[str, str], ...] = ()
    if catalogue is not None:
        undeclared = tuple(catalogue.undeclared_roles(message.lines))
        problems = tuple(
            (line.role, code)
            for line in message.lines
            if line.role not in undeclared
            for code in catalogue.line_key_problems(line)
        )
    return ConformanceReport((), True, message.unbalanced_by(), undeclared, problems)


def assert_schema_pin(pinned_digest: str) -> None:
    """Fail when accounting's published schema no longer hashes to the
    producer's pinned digest."""
    actual = schema_digest(consequence_schema_v1())
    if actual != SCHEMA_DIGEST_V1:
        raise AssertionError("accounting's schema does not hash to its own pin")
    if pinned_digest != actual:
        raise AssertionError(
            "producer pin does not match accounting's published schema digest"
        )


def assert_roundtrip(to_wire: Callable[[dict[str, Any]], Mapping[str, Any]]) -> None:
    """The producer's serialiser must reproduce the golden payloads exactly."""
    golden = golden_payloads()
    for name, content in logical_vectors().items():
        produced = dict(to_wire(copy.deepcopy(content)))
        if produced != golden[name]:
            raise AssertionError(f"vector {name!r}: wire form differs from golden")
        if produced["digest"] != GOLDEN_DIGESTS[name]:
            raise AssertionError(f"vector {name!r}: digest differs from pinned golden")
        if digest_of_document(produced) != produced["digest"]:
            raise AssertionError(f"vector {name!r}: digest is not self-consistent")


def assert_refuses_broken(is_refused: Callable[[Mapping[str, Any]], bool]) -> None:
    """A producer-side validator must refuse every broken vector."""
    for name, (payload, _code) in broken_vectors().items():
        if not is_refused(payload):
            raise AssertionError(f"broken vector {name!r} was accepted")


__all__ = [
    "GOLDEN_DIGESTS",
    "CHAIN_GOLDEN",
    "CHAIN_ITEMS",
    "CHAIN_ROWS",
    "ConformanceReport",
    "assert_chain",
    "assert_refuses_broken",
    "assert_seal_summary_conforms",
    "assert_roundtrip",
    "assert_schema_pin",
    "broken_vectors",
    "check_payload",
    "golden_payloads",
    "logical_vectors",
]
