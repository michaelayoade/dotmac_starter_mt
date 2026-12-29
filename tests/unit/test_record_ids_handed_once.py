"""A record button takes the UUID the kernel hands it (D-1907).

Each repaired function is pressed through the kernel's own action road
(``record_kind._Action.run``), which makes the address text a UUID. The module's
``UUID`` is watched: the id must reach it as text. Made from a UUID it raises,
and the watcher then holds the UUID and not the text. Nothing is stored: the
record isn't there, so what follows the lookup may refuse.
"""

from __future__ import annotations

import contextlib
import importlib
import uuid
from collections import defaultdict
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from dotmac_kernel import record_kind

_SEEN: list[Any] = []


class _Watched(type):
    def __call__(cls, *args: Any, **kwargs: Any) -> uuid.UUID:
        _SEEN.extend(args)
        return uuid.UUID(*args, **kwargs)

    def __instancecheck__(cls, other: object) -> bool:
        return isinstance(other, uuid.UUID)


class _Uuid(metaclass=_Watched):
    pass


def _ctx() -> MagicMock:
    ctx = MagicMock()
    ctx.tenant_id = uuid.uuid4()
    ctx.actor_id = str(uuid.uuid4())
    ctx.key = "pressed"
    ctx.db.info = {}
    ctx.db.get.return_value = None
    ctx.db.scalar.return_value = None
    ctx.db.scalars.return_value = []
    return ctx


def _values() -> dict[str, str]:
    values: dict[str, str] = defaultdict(str)
    for name in ("into", "invitee", "rule"):
        values[name] = str(uuid.uuid4())
    for name in ("first", "last", "last_held", "back_on"):
        values[name] = "2026-01-05"
    return values


def _press(run: Any, ctx: Any, record: uuid.UUID) -> None:
    """The kernel's road: the address is text, the command gets the UUID."""
    road = record_kind._Action.__new__(record_kind._Action)
    road.key_type = uuid.UUID
    road.said = SimpleNamespace(ask=(), now=None, run=run)
    road.run(ctx, str(record), {}, "")


_BUTTONS = """
accounting.repeats repeat resume stop
banking.account_changes change_ledger_action change_number_action
banking.customer_accounts offer_action stop_action
banking.forms book_transfer_button withdraw_observation_button
banking.manifest _match_button _turn_down _offer_again _not_double _double_of
banking.manifest _book_by_rule _book_to_account
billing.invoice_draft _copy
collections.arrangement_screens _agree _cancel
kernel.places_web set_region join_region
learning.announcement_records _take_down _add_department
payroll.payment_actions _take_back
payroll.run_form correct
people.events _invite_person _invite_department
people.job_roles set_up take_back
people.manifest _invite _final_pay _make_letter _make_case_letter
people.manifest _open_payslip_link _work_email _close_sign_in
people.notices _take_back
people.planning cancel_change
people.recruitment write_note hire on_staff_already
people.recruitment_public send_their_link unpublish publish
people.staff_forms _lift _end_holding _rehire _change_ending _leave_days
people.staff_forms _take_back_return _plan_shifts _leaving
people.work_places _set
performance.appraisals _ask_feedback
performance.goals from_template _approve
"""
#: Read by several buttons each; pressed as the buttons call them.
_HELPERS = """
payments.references _locked
people.mailbox _theirs
performance.goals _locked_goal
subscriptions.pages _change_row
workforce.skill_offers _proposed
"""


def _named(table: str) -> list[tuple[str, str]]:
    return [
        (line.split()[0], name)
        for line in table.split("\n")
        if line
        for name in line.split()[1:]
    ]


def _module(monkeypatch: pytest.MonkeyPatch, short: str) -> Any:
    package, _, rest = short.partition(".")
    module = importlib.import_module(f"dotmac_{package}.{rest}")
    monkeypatch.setattr(module, "UUID", _Uuid)
    # what stands before the lookup, where nothing is composed
    if short == "collections.arrangement_screens":
        monkeypatch.setattr(module.chasing, "partner", lambda point: None)
    if short == "people.manifest":
        monkeypatch.setattr(module, "active_contributions", lambda p: [MagicMock()])
    if short == "people.job_roles":
        monkeypatch.setattr(module, "_road", MagicMock)
    if short == "people.recruitment":
        monkeypatch.setattr(module, "switched_on", lambda ctx: None)
    if short == "people.recruitment_public":
        monkeypatch.setattr(module.recruitment, "switched_on", lambda ctx: None)
    _SEEN.clear()
    return module


@pytest.mark.parametrize(("short", "name"), _named(_BUTTONS))
def test_the_button_takes_the_uuid(
    monkeypatch: pytest.MonkeyPatch, short: str, name: str
) -> None:
    command = getattr(_module(monkeypatch, short), name)
    record, values = uuid.uuid4(), _values()
    with contextlib.suppress(Exception):  # the record isn't there
        _press(lambda ctx, rid, _: command(ctx, rid, values), _ctx(), record)
    assert str(record) in _SEEN


@pytest.mark.parametrize(("short", "name"), _named(_HELPERS))
def test_the_lookup_takes_the_uuid(
    monkeypatch: pytest.MonkeyPatch, short: str, name: str
) -> None:
    lookup = getattr(_module(monkeypatch, short), name)
    record = uuid.uuid4()
    with contextlib.suppress(Exception):
        _press(lambda ctx, rid, _: lookup(ctx, rid) and None, _ctx(), record)
    assert str(record) in _SEEN


def test_an_own_payroll_command_gets_the_uuid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    actions = _module(monkeypatch, "payroll.actions")
    given: list[Any] = []
    command = actions._own(lambda ctx, found, values: given.append(found))
    record = uuid.uuid4()
    _press(lambda ctx, rid, _: command(ctx, rid, {}), _ctx(), record)
    assert given == [record]


@pytest.mark.parametrize("which", [0, 1])
def test_ending_and_using_again_take_the_uuid(
    monkeypatch: pytest.MonkeyPatch, which: int
) -> None:
    manifest = _module(monkeypatch, "people.manifest")
    button = manifest._ending(MagicMock(), "dependant")[which]
    record = uuid.uuid4()
    with contextlib.suppress(Exception):
        _press(lambda ctx, rid, _: button.run(ctx, rid, _values()), _ctx(), record)
    assert str(record) in _SEEN


def test_the_sale_invoice_form_opens_on_the_uuid() -> None:
    from dotmac_assets import sale

    ctx, record = _ctx(), uuid.uuid4()
    said = sale.MAKE_INVOICE
    opened = record_kind._opening(said.now, said.ask, ctx, str(record), uuid.UUID)
    assert opened == {"buyer_account": "", "words": "", "tax_category": ""}
    ctx.db.get.assert_called_once_with(sale.AssetDisposal, record)


def test_cancelling_an_arrangement_audits_the_id_as_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    screens = _module(monkeypatch, "collections.arrangement_screens")
    port = MagicMock()
    port.end.return_value = None
    monkeypatch.setattr(screens.chasing, "partner", lambda point: port)
    written: list[str] = []
    monkeypatch.setattr(
        screens,
        "write_audit_event",
        lambda db, **said: written.append(said["entity_id"]),
    )
    ctx, record = _ctx(), uuid.uuid4()
    ctx.db.scalar.return_value = SimpleNamespace(
        id=record, lifecycle="accepted", subject_ref="case"
    )
    _press(lambda c, rid, _: screens._cancel(c, rid, {}), ctx, record)
    assert written == [str(record)]
