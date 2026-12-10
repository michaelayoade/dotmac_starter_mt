"""GAP-7 B1: billing's consequence conforms to accounting's intake schema.

Accounting owns ``accounting.posting.consequence.v1`` (Starter PR #1225, GAP-7
A1). Billing never imports accounting in ``src``; this TEST binds billing to the
published schema through accounting's producer conformance kit, pinned to the FINAL
``SCHEMA_DIGEST_V1`` in ``dotmac_billing.posting_pin``.

The kit-backed tests (schema pin, goldens, catalogue, real messages, chain,
seal summary) all run and pass against a scratch checkout of #1225 at ef04e706.
They skip while ``dotmac_accounting.posting_conformance`` is not
importable, that is until #1225 is on main. TODO(#1225): once it merges, replace the
skip with a hard import so a later rename cannot make these skip forever (R B1 M3).
The self-contained tests at the top need no accounting code and cover billing's own
serialiser, including the real ``sequence_parts``, every opening admission and the
empty-line exact negation.
"""

from __future__ import annotations

import copy
import importlib.util
import re
from datetime import datetime
from typing import Any
from uuid import uuid4

import pytest
from dotmac_billing import posting_catalogue as cat
from dotmac_billing.posting_contract import (
    ConsequenceLine,
    OpeningInfo,
    PostingConsequence,
    SourceIdentity,
    digest_of,
)
from dotmac_billing.posting_pin import A1_PIN_PENDING_REASON, A1_SCHEMA_DIGEST_V1

_KIT = "dotmac_accounting.posting_conformance"
try:
    _KIT_PRESENT = importlib.util.find_spec(_KIT) is not None
except ImportError:
    _KIT_PRESENT = False
pending = pytest.mark.skipif(
    A1_SCHEMA_DIGEST_V1 is None or not _KIT_PRESENT, reason=A1_PIN_PENDING_REASON
)


def from_logical(content: dict[str, Any]) -> dict[str, Any]:
    """Build billing's own type from a kit vector's logical content; return its wire."""

    def instant(value: str) -> datetime:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))

    def source(value: dict[str, Any] | None) -> SourceIdentity | None:
        return (
            None
            if value is None
            else SourceIdentity(
                value["document_id"], value["version"], value["fingerprint"]
            )
        )

    opening = content["opening"]
    return PostingConsequence(
        source=source(content["source"]),  # type: ignore[arg-type]
        partition_key=content["partition_key"],
        sequence=tuple(content["sequence"]),
        occurred_at=instant(content["occurred_at"]),
        committed_at=instant(content["committed_at"]),
        currency=content["currency"],
        minor_units=content["minor_units"],
        disposition=content["disposition"],
        reason_code=content["reason_code"],
        lines=tuple(
            ConsequenceLine(
                ln["role"],
                tuple((k, v) for k, v in ln["keys"]),
                ln["amount"],
                ln["memo_code"],
            )
            for ln in content["lines"]
        ),
        reverses=source(content["reverses"]),
        exact_negation=content["exact_negation"],
        opening=(
            None
            if opening is None
            else OpeningInfo(opening["window_ref"], opening["admission"])
        ),
    ).to_wire()


# ---------------------------------------------------------- self-contained


def test_wire_form_is_canonical_and_self_consistent():
    content = {
        "source": {"document_id": "f1", "version": "1", "fingerprint": "a" * 64},
        "partition_key": "acct",
        "sequence": ["2026-12-01T10:00:00.000000Z", "acct", "1", "1", "f1"],
        "occurred_at": "2026-12-01T11:00:00+01:00",
        "committed_at": "2026-12-01T10:00:01.000000Z",
        "currency": "NGN",
        "minor_units": 2,
        "disposition": "post",
        "reason_code": None,
        "lines": [
            {"role": "receivable", "keys": [], "amount": 5, "memo_code": None},
            {
                "role": "revenue",
                "keys": [["b", "2"], ["a", "1"]],
                "amount": -5,
                "memo_code": None,
            },
        ],
        "reverses": None,
        "exact_negation": False,
        "opening": None,
    }
    wire = from_logical(copy.deepcopy(content))
    assert wire["occurred_at"] == "2026-12-01T10:00:00.000000Z"  # UTC, six digits, Z
    assert wire["lines"][1]["keys"] == [["a", "1"], ["b", "2"]]  # sorted by name
    assert re.fullmatch(r"[0-9a-f]{64}", wire["digest"])
    assert wire["digest"] == digest_of(wire)
    assert from_logical(copy.deepcopy(content)) == wire


def test_catalogue_data_is_json_able_and_stable():
    import json

    assert json.loads(json.dumps(cat.catalogue_data())) == cat.catalogue_data()
    assert re.fullmatch(r"[0-9a-f]{64}", cat.catalogue_digest())


def test_the_pin_is_isolated_in_one_constant():
    from pathlib import Path

    import dotmac_billing

    root = Path(dotmac_billing.__file__).parent
    holders = [
        p.name
        for p in root.glob("*.py")
        if "SCHEMA_DIGEST_V1" in p.read_text() and p.name != "posting_pin.py"
    ]
    assert holders == []
    assert A1_SCHEMA_DIGEST_V1 is None or re.fullmatch(
        r"[0-9a-f]{64}", A1_SCHEMA_DIGEST_V1
    )


# --------------------------------------------- kit-backed (pending PR #1225)


def check_schema_pin(pin: str) -> None:
    from dotmac_accounting import posting_conformance as kit

    kit.assert_schema_pin(pin)


def check_roundtrip() -> None:
    from dotmac_accounting import posting_conformance as kit

    kit.assert_roundtrip(from_logical)


def check_catalogue_is_accepted() -> None:
    from dotmac_accounting.posting_catalogue import RoleCatalogue

    RoleCatalogue.from_data(cat.catalogue_data())


def check_real_messages_conform(messages: list[dict[str, Any]]) -> None:
    from dotmac_accounting import posting_conformance as kit
    from dotmac_accounting.posting_catalogue import RoleCatalogue

    catalogue = RoleCatalogue.from_data(cat.catalogue_data())
    for wire in messages:
        report = kit.check_payload(wire, catalogue=catalogue)
        assert report.ok, report


def test_real_sequence_parts_are_fixed_width_and_sort_numerically():
    from datetime import UTC
    from datetime import datetime as dt

    from dotmac_billing.posting_contract import sequence_parts

    at = dt(2026, 12, 1, 10, tzinfo=UTC)
    nine = sequence_parts(at, "ACCT-A", 9, 1, "FACT-A")
    ten = sequence_parts(at, "ACCT-A", 10, 1, "FACT-A")
    assert nine[0] == "2026-12-01T10:00:00.000000Z"
    assert nine[1] == "acct-a" and nine[4] == "fact-a"  # lowercase ids
    assert len(nine) == len(ten) == 5
    assert nine < ten  # unpadded integers would sort "10" < "9"
    assert all(len(a) == len(b) for a, b in zip(nine, ten, strict=True))


def _sample_messages() -> list[dict[str, Any]]:
    """Messages built the way ``emit_posting_consequence`` builds them: real
    ``sequence_parts``, each opening admission, a ``no_posting`` reason and the
    empty-line exact negation of an unprojected predecessor."""
    from datetime import UTC
    from decimal import Decimal as D

    from dotmac_billing import posting_projection as pp
    from dotmac_billing.posting_contract import sequence_parts

    from tests.test_billing_posting_projection_unit import Fake, _invoice, _issue_state

    fake = Fake()
    doc_id = _invoice(fake)
    _issue_state(fake, doc_id)
    at = datetime(2026, 12, 1, 10, tzinfo=UTC)
    view_open = pp.FactView(
        5, "opening_account_imported", uuid4(), 2, (("receivable", D("3")),)
    )
    out = []
    for view in (
        pp.FactView(
            1,
            "invoice_issued",
            uuid4(),
            2,
            (("receivable", D("107.50")),),
            document_id=doc_id,
        ),
        pp.FactView(
            1,
            "settlement_accepted",
            uuid4(),
            2,
            (("available_credit", D("5")),),
            settlement_id=uuid4(),
        ),
        pp.FactView(
            5, "opening_account_imported", uuid4(), 2, (("receivable", D("3")),)
        ),
        pp.FactView(1, "reallocation", uuid4(), 2, ()),
        pp.FactView(1, "reversal", uuid4(), 2, (), reverses_fact_id=uuid4()),
    ):
        proj = pp.project(view, fake)
        out.append(
            PostingConsequence(
                SourceIdentity(str(view.fact_id), str(view.version), "c" * 64),
                "acct",
                sequence_parts(at, str(uuid4()), 7, view.version, str(view.fact_id)),
                at,
                at,
                "NGN",
                2,
                proj.disposition,
                proj.reason,
                proj.lines,
                reverses=proj.reverses,
                exact_negation=proj.exact_negation,
                opening=(
                    OpeningInfo("window-1", "pre_seal")
                    if proj.disposition == "opening"
                    else None
                ),
            ).to_wire()
        )
    held = pp.project(view_open, fake)
    out.append(
        PostingConsequence(
            SourceIdentity(str(view_open.fact_id), "5", "c" * 64),
            "acct",
            sequence_parts(at, str(uuid4()), 8, 5, str(view_open.fact_id)),
            at,
            at,
            "NGN",
            2,
            held.disposition,
            None,
            held.lines,
            opening=OpeningInfo("window-1", "held_release"),
        ).to_wire()
    )
    assert {m["disposition"] for m in out} == {"post", "opening", "no_posting"}
    assert any(m["exact_negation"] and m["lines"] == [] for m in out)
    assert {m["opening"]["admission"] for m in out if m["opening"]} == {
        "pre_seal",
        "held_release",
    }
    return out


@pending
def test_schema_digest_matches_accountings_published_pin():
    check_schema_pin(A1_SCHEMA_DIGEST_V1)  # type: ignore[arg-type]


@pending
def test_serialiser_reproduces_the_golden_vectors():
    check_roundtrip()


@pending
def test_catalogue_is_accepted_by_accountings_registry_rules():
    check_catalogue_is_accepted()


@pending
def test_real_projected_messages_pass_the_intake_checks():
    check_real_messages_conform(_sample_messages())


def _kit_has(*names: str) -> bool:
    if not _KIT_PRESENT:
        return False
    from dotmac_accounting import posting_conformance as kit

    return all(hasattr(kit, name) for name in names)


_CHAIN_SKIP = (
    "accounting's chain and seal-summary kit (CHAIN_ROWS, CHAIN_ITEMS, CHAIN_GOLDEN, "
    "assert_chain, assert_seal_summary_conforms) is not on main: PR #1225 (GAP-7 A1) "
    "has not merged it"
)
_CHAIN_NAMES = ("CHAIN_ROWS", "CHAIN_ITEMS", "CHAIN_GOLDEN", "assert_chain")


@pytest.mark.skipif(not _kit_has(*_CHAIN_NAMES), reason=_CHAIN_SKIP)
def test_billings_summary_chain_reproduces_accountings_golden():
    from dotmac_accounting import posting_conformance as kit
    from dotmac_billing.posting_contract import summary_chain_digest

    kit.assert_chain(summary_chain_digest)


@pytest.mark.skipif(not _kit_has(*_CHAIN_NAMES), reason=_CHAIN_SKIP)
def test_billings_sequence_ordering_turns_chain_rows_into_chain_items():
    from dotmac_accounting import posting_conformance as kit
    from dotmac_billing.posting_contract import sequence_ordered, summary_chain_digest

    assert sequence_ordered(kit.CHAIN_ROWS) == list(kit.CHAIN_ITEMS)
    assert sequence_ordered(reversed(kit.CHAIN_ROWS)) == list(kit.CHAIN_ITEMS)
    assert summary_chain_digest(sequence_ordered(kit.CHAIN_ROWS)) == kit.CHAIN_GOLDEN


@pytest.mark.skipif(not _kit_has("assert_seal_summary_conforms"), reason=_CHAIN_SKIP)
def test_billings_seal_summary_satisfies_accountings_protocol():
    from datetime import UTC

    from dotmac_accounting import posting_conformance as kit
    from dotmac_billing.posting_seal import OpeningSealSummaryV1

    summary = OpeningSealSummaryV1(
        "window-1", datetime(2026, 12, 1, tzinfo=UTC), 2, "a" * 64, ("acct-1", "acct-2")
    )
    kit.assert_seal_summary_conforms(summary)
