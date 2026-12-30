"""One press that moves stock: the credit between the document and the stock
is done or the press is refused (D-1445), and one document's ground moves no
other's goods. Written new, not run."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_inventory import intake
from dotmac_kernel.commands import ALREADY_DONE, DONE, REPEAT, Call, Key
from dotmac_kernel.exceptions import ConflictError, ForbiddenError
from dotmac_kernel.record_actions import Act
from dotmac_payables import grounds as payables
from dotmac_procurement import grounds as procurement


def _command(name: str, end: str | None = None) -> SimpleNamespace:
    move = None if end is None else SimpleNamespace(end=end)
    return SimpleNamespace(name=name, move=move)


def _press(monkeypatch: pytest.MonkeyPatch, outcome: str, state: str) -> list[str]:
    ran: list[str] = []

    def run(ctx, command, value, key, **_more):
        ran.append(command.name)
        if command.name == "credit.cancel":
            return SimpleNamespace(outcome=outcome, state=state)
        return SimpleNamespace(outcome=DONE, state="x")

    monkeypatch.setattr(intake, "run_command", run)
    monkeypatch.setattr(intake, "lock_together", lambda *a: None)
    monkeypatch.setattr(intake, "conflict_savepoint", lambda db: nullcontext())
    intake.with_record(
        SimpleNamespace(db=None),
        Call(_command("return.reverse"), Act(uuid4()), Key("form", "k")),
        lambda: (_command("stock.reverse"), Act(uuid4())),
        key=Key("form", "k:stock"),
        proof=lambda names: nullcontext(),
        between=[
            Call(
                _command("credit.cancel", "cancelled"),
                Act(uuid4()),
                Key("form", "k:credit:0"),
            )
        ],
    )
    return ran


@pytest.mark.parametrize("outcome", [DONE, ALREADY_DONE, REPEAT])
def test_a_cancelled_credit_lets_the_stock_move(
    monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    ran = _press(monkeypatch, outcome, "cancelled")

    assert ran == ["return.reverse", "credit.cancel", "stock.reverse"]


@pytest.mark.parametrize("outcome", [ALREADY_DONE, REPEAT])
def test_a_credit_left_as_it_was_refuses_the_press(
    monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    with pytest.raises(ConflictError) as refused:
        _press(monkeypatch, outcome, "draft")

    assert refused.value.code == "record_changed"


@pytest.mark.parametrize(
    ("module", "press"),
    [
        (procurement, lambda a, names: procurement.pressed(a, "return", names)),
        (payables, lambda a, names: payables.pressed(a, a, names)),
    ],
)
def test_one_documents_ground_moves_no_other_documents_goods(module, press) -> None:
    one, other = uuid4(), uuid4()
    cause = "return" if module is procurement else "bill_price"

    def check(document, caused_by) -> None:
        module.DOCUMENT_GROUND.check(
            None,
            tenant_id=uuid4(),
            run_id=document,
            command="stock.book",
            subject_id=str(uuid4()),
            content_digest=f"{cause}:{caused_by}",
            refused="",
            acted_by=None,
            act_key="a",
        )

    with press(one, frozenset({"stock.book"})):
        check(one, one)  # its own goods
        for document, caused_by in ((one, other), (other, other), (other, one)):
            with pytest.raises(ForbiddenError):
                check(document, caused_by)
