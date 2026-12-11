"""Commercial modules declare exactly the outbox vocabulary they emit."""

from __future__ import annotations

import ast
from collections.abc import Mapping
from pathlib import Path

import pytest
from dotmac_billing.contracts import (
    DOCUMENT_FACT_CONTRACT,
    DOCUMENT_FACT_V2_CONTRACT,
    DOCUMENT_FACT_V3_CONTRACT,
)
from dotmac_billing.manifest import module as billing_module
from dotmac_collections.manifest import module as collections_module

REPO_ROOT = Path(__file__).resolve().parents[2]


def _emitted_event_types(
    source: str, *, constants: Mapping[str, str] | None = None
) -> frozenset[str]:
    """Extract every statically named ``_emit(..., event_type=...)`` code."""

    resolved = constants or {}
    emitted: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        direct = isinstance(node.func, ast.Name) and node.func.id == "_emit"
        delegated = (
            isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "service"
            and node.func.attr == "_emit"
        )
        if not (direct or delegated):
            continue
        event_type = next(
            (keyword.value for keyword in node.keywords if keyword.arg == "event_type"),
            None,
        )
        if isinstance(event_type, ast.Constant) and isinstance(event_type.value, str):
            emitted.add(event_type.value)
        elif isinstance(event_type, ast.Name) and event_type.id in resolved:
            emitted.add(resolved[event_type.id])
        else:
            raise AssertionError("every _emit call must use a statically declared type")
    return frozenset(emitted)


def _source(package: str) -> str:
    # Emission belongs to the module, including delegated owners such as earmarks.
    root = REPO_ROOT / f"packages/{package}/src/{package.replace('-', '_')}"
    return "\n".join(
        path.read_text(encoding="utf-8") for path in sorted(root.rglob("*.py"))
    )


@pytest.mark.parametrize("emitter", ["_emit", "service._emit"])
def test_detector_rejects_an_undeclared_event_type(emitter: str) -> None:
    emitted = _emitted_event_types(
        f"def probe():\n    {emitter}(db, event_type='commercial.undeclared.v1')\n"
    )
    assert emitted - {"commercial.declared.v1"} == {"commercial.undeclared.v1"}


def test_billing_declares_exactly_the_events_its_module_emits() -> None:
    emitted = _emitted_event_types(
        _source("dotmac-billing"),
        constants={
            "DOCUMENT_FACT_CONTRACT": DOCUMENT_FACT_CONTRACT,
            "DOCUMENT_FACT_V2_CONTRACT": DOCUMENT_FACT_V2_CONTRACT,
            "DOCUMENT_FACT_V3_CONTRACT": DOCUMENT_FACT_V3_CONTRACT,
        },
    )
    assert (
        frozenset(billing_module.outbox_event_types)
        == emitted
        == {
            "billing.accounting.fact.v1",
            "billing.accounting.fact.v2",
            "billing.accounting.fact.v3",
            "billing.accounting.fact.v4",
            "billing.accounting.fact.v5",
            "billing.accounting.fact.v6",
            "billing.accounting.fact.v7",
            "billing.receivable.exposure.v2",
            "billing.document.artifact.recorded.v1",
            "billing.document.artifact.repaired.v1",
            "billing.invoice.document.fact.v1",
            "billing.invoice.document.fact.v2",
            "billing.invoice.document.fact.v3",
            "billing.obligation.accepted.v1",
            "billing.posting.consequence.v1",
            "billing.receivable.exposure.v1",
            "billing.receivable.position.v1",
            "billing.receivable.position.v2",
            "billing.settlement.accepted.v1",
            "billing.settlement.earmarked.v1",
            "billing.settlement.earmark.changed.v1",
            "billing.withholding.released.v1",
        }
    )


def test_collections_declares_exactly_the_events_its_service_emits() -> None:
    emitted = _emitted_event_types(_source("dotmac-collections"))
    assert emitted == {
        "collections.action.requested.v1",
        "collections.notice.requested.v1",
        "collections.subject.access_hold.v1",
    }
    # The wake-up types are produced by the caller-owned timer, not emitted here.
    assert frozenset(collections_module.outbox_event_types) == emitted | {
        "collections.case.step_due.v1",
        "collections.exposure.due.v1",
        "collections.case.access_hold_due.v1",
    }
