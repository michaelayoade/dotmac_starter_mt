"""D-579: each line of a bank file is settled by itself. A source that refuses
one line holds up none of the others. Written new, not run.

Stand-ins: the payment source, and the commands' own road (`lock_together`,
`run_together`), so only what `_record_file` groups and leaves out is asked.
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

from dotmac_banking import bankfile
from dotmac_banking.paying import Paid
from dotmac_kernel.commands import Key
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.stand_ins import stand_in

_REFUSED = uuid4()


def _run(monkeypatch, *, late: bool) -> tuple[dict, list]:
    """``late``: the refusal comes from the source's command, not from ``paid``."""
    lines = [
        SimpleNamespace(id=uuid4(), source_id=uuid4(), status="waiting"),
        SimpleNamespace(id=_REFUSED, source_id=uuid4(), status="waiting"),
        SimpleNamespace(id=uuid4(), source_id=uuid4(), status="waiting"),
    ]
    bad = lines[1].source_id

    def paid(ctx, done):
        if done.source_id == bad and not late:
            raise ConflictError("not taken")
        return [Paid("theirs", done.source_id)]

    ran: list = []

    def run(ctx, calls):
        for call in calls:
            if call.command == "theirs" and call.value == bad:
                raise ConflictError("not taken")
            ran.append(call)

    class _Point:
        def __enter__(self):
            return None

        def __exit__(self, *exc):
            return False

    source = SimpleNamespace(paid=paid, paid_together=None)
    monkeypatch.setattr(bankfile, "_source", lambda kind: source)
    monkeypatch.setattr(bankfile, "conflict_savepoint", lambda db: _Point())
    monkeypatch.setattr(bankfile, "lock_together", lambda ctx, calls: None)
    monkeypatch.setattr(bankfile, "run_together", run)
    # the note of each line (D-580) has its own cases
    monkeypatch.setattr(
        bankfile,
        "_note_paid_lines",
        stand_in(bankfile._note_paid_lines, lambda *a: None),
    )
    refused: dict = {}
    account = SimpleNamespace(id=uuid4(), cash_account_ref=None)
    while True:
        ran.clear()
        try:
            bankfile._record_file(
                SimpleNamespace(db=None),
                SimpleNamespace(id=uuid4()),
                account,
                {"made_up.payment": lines},
                date(2026, 1, 5),
                "walk",
                Key("form", "k"),
                refused,
            )
        except bankfile._Refused as exc:
            refused.update((line_id, exc.why) for line_id in exc.line_ids)
        else:
            return refused, ran


def test_a_line_its_source_refuses_holds_up_none(monkeypatch) -> None:
    for late in (False, True):
        refused, ran = _run(monkeypatch, late=late)
        assert list(refused) == [_REFUSED], late
        paid = [c for c in ran if c.command is bankfile.LINE_PAID]
        assert len(paid) == 2 and all(c.value.record_id != _REFUSED for c in paid)
        unsure = [c for c in ran if c.command is bankfile.LINE_UNKNOWN]
        assert [c.value.record_id for c in unsure] == [_REFUSED]
        assert unsure[0].value.reason == "Not recorded: not taken"
