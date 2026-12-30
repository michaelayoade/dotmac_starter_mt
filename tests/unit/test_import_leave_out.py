"""Refused journals and orders are left out only with a tick (E81). Not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_imports import records, service
from dotmac_imports.contracts import (
    FieldSet,
    FieldSpec,
    ImportIssue,
    ImportMode,
    RowStatus,
    RunStatus,
)
from dotmac_imports.kinds import ImportKind, ImportRecord
from dotmac_kernel.testing.stand_ins import stand_in


def _run(**said) -> SimpleNamespace:
    return SimpleNamespace(
        **{
            "id": uuid4(),
            "tenant_id": uuid4(),
            "dry_run": True,
            "status": RunStatus.DRY_RUN_READY,
            "mode": ImportMode.ALL_OR_NOTHING,
            "failed_rows": 3,
            "ok_rows": 2,
            **said,
        }
    )


def _keys(*keys, rows=()) -> SimpleNamespace:
    """The document key of each refused row, and every row of the check as
    (document key, status, number): by default each key has its own number."""
    found = SimpleNamespace(all=lambda: list(keys))
    every = [
        (key, status, {"number": number})
        for key, status, number in rows
        or [(key, RowStatus.ERROR, f"PO-{key}") for key in keys]
    ]
    return SimpleNamespace(
        scalars=lambda query: found,
        execute=lambda query: SimpleNamespace(all=lambda: every),
    )


_DOCUMENTS = SimpleNamespace(leaves_out=True)


def test_the_number_offered_is_of_documents_not_of_rows() -> None:
    assert records.refused_documents(_keys("a", "a", "b"), _run(), _DOCUMENTS) == 2


@pytest.mark.parametrize(
    "rows",
    [
        # one order, its supplier misspelt on the second row
        [("a", RowStatus.OK, "PO-7"), ("b", RowStatus.ERROR, "PO-7")],
        # two spellings of one number, both refused
        [("a", RowStatus.ERROR, "PO-7"), ("b", RowStatus.ERROR, " po-7 ")],
        # the other part is already there
        [("a", RowStatus.SKIPPED, "PO-7"), ("b", RowStatus.ERROR, "PO-7")],
        # nothing says that it stands alone
        [("a", RowStatus.OK, "PO-7"), ("b", RowStatus.ERROR, "")],
    ],
)
def test_a_number_in_two_parts_of_the_file_is_not_left_out(rows) -> None:
    refused = [key for key, status, _ in rows if status == RowStatus.ERROR]
    db = _keys(*refused, rows=rows)

    assert records.refused_documents(db, _run(), _DOCUMENTS) == 0


def test_two_different_numbers_are_still_offered() -> None:
    rows = [
        ("a", RowStatus.OK, "PO-7"),
        ("b", RowStatus.ERROR, "PO-8"),
        # two rows of one refused order are one part
        ("b", RowStatus.ERROR, "PO-8"),
    ]

    db = _keys("b", "b", rows=rows)

    assert records.split_numbers(db, _run()) == ()
    assert records.refused_documents(db, _run(), _DOCUMENTS) == 1


@pytest.mark.parametrize(
    ("keys", "run", "kind"),
    [
        # a refused row of no document: the file is broken
        (("a", None), {}, _DOCUMENTS),
        (("a",), {"ok_rows": 0}, _DOCUMENTS),
        (("a",), {"status": RunStatus.FAILED}, _DOCUMENTS),
        (("a",), {"dry_run": False}, _DOCUMENTS),
        (("a",), {}, SimpleNamespace(leaves_out=False)),
    ],
)
def test_where_leaving_out_is_not_offered(keys, run, kind) -> None:
    assert records.refused_documents(_keys(*keys), _run(**run), kind) == 0


@pytest.mark.parametrize(
    ("money", "documents", "whole", "may"),
    [
        (True, object(), False, True),
        (False, object(), False, False),
        (True, None, False, False),
        (True, object(), True, False),
    ],
)
def test_only_money_documents_leave_out(money, documents, whole, may) -> None:
    kind = SimpleNamespace(money=money, documents=documents, needs_whole_file=whole)
    assert ImportKind.leaves_out.fget(kind) is may


def _record(row: int, **given: str) -> ImportRecord:
    return ImportRecord(row_numbers=(row,), rows=(given,))


def test_a_document_is_named_by_its_own_numbers_only() -> None:
    kind = SimpleNamespace(
        record_key=("supplier", "old_number", "secret"),
        fields=FieldSet(
            (
                FieldSpec("supplier", value_type="reference", label="Supplier"),
                FieldSpec("old_number", label="Old number"),
                FieldSpec("secret", private=True, label="Secret"),
            )
        ),
    )
    record = _record(2, supplier="Made-up", old_number="PO-7", secret="x")

    assert records.name_of(kind, record) == "PO-7"


def test_the_load_passes_over_what_the_check_refused(monkeypatch) -> None:
    refused, good = _record(2, n="a"), _record(3, n="b")
    written, outcomes = [], []
    issue = ImportIssue("not_balanced", "Debits and credits don't agree")
    checking = SimpleNamespace(leaves_out=True, needs_whole_file=False, identity=str)
    kind = SimpleNamespace(checking=lambda: checking)
    run = _run(dry_run=False)
    monkeypatch.setattr(service, "trial_refusals", lambda *a: {2: issue})
    monkeypatch.setattr(service, "take_locks", lambda *a: None)
    monkeypatch.setattr(service, "repeated_records", lambda *a: {})
    monkeypatch.setattr(service, "in_write_order", lambda kind, found: found)
    monkeypatch.setattr(
        service, "judge", lambda *a: SimpleNamespace(status=RowStatus.OK)
    )
    monkeypatch.setattr(
        service,
        "write_record",
        lambda kind, context, record: written.append(record) or (a_verdict, {}),
    )
    a_verdict = SimpleNamespace(status=RowStatus.OK)
    monkeypatch.setattr(
        service,
        "record_outcome",
        lambda db, run, kind, record, verdict, *a: outcomes.append(
            (record, verdict.status)
        ),
    )
    monkeypatch.setattr(service, "_count", lambda *a: None)
    monkeypatch.setattr(service, "_starter_holds", lambda *a: True)
    monkeypatch.setattr(service, "starter_of", lambda run: "me")
    monkeypatch.setattr(
        service, "require_run", stand_in(service.require_run, lambda *a: None)
    )

    service._save_file(
        SimpleNamespace(flush=lambda: None),
        SimpleNamespace(person_id="me"),
        run,
        kind,
        None,
        [refused, good],
        None,
        lambda savepoint: None,
    )

    assert written == [good]
    assert outcomes == [(refused, RowStatus.ERROR), (good, RowStatus.OK)]
