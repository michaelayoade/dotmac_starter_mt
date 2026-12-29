"""D-2509: books without the Tax module name the account the VAT in daily totals is
owed in, from the tax codes those totals carry. SQLite, the real ledger rules and the
real function of "Use for". Written new, not run.

By hand: a sale of 1,000.00 with VAT of 7.5%, 75.00: 1,075.00 owed by customers.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from decimal import Decimal

import pytest
from dotmac_accounting import uses
from dotmac_accounting.models import ReceivedTotal
from dotmac_accounting.posting_settings import rules_spec
from dotmac_accounting.roles import with_accounts
from dotmac_accounting.totals_flow import entry_of_total
from dotmac_kernel import contributions
from dotmac_kernel.booking import LedgerRefusal
from dotmac_kernel.contributions import LoadedModules
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy.orm import Session

from tests.unit.test_accounting_posting_config import (  # noqa: F401
    NOW,
    TENANT,
    Chart,
    _registry,
    _save,
    chart,
    db,
)

_BY_CODE = "role|billing|{}|tax_code_id"
_ROLES = ("output_tax_settled", "output_tax_unsettled", "withholding_receivable")


def _runs(monkeypatch: pytest.MonkeyPatch, *codes: str, absent: str = "") -> None:
    loaded = LoadedModules(
        frozenset({"accounting", "integration", *codes}),
        frozenset({absent} - {""}),
        frozenset({"mod_accounting"}),
    )
    monkeypatch.setattr(contributions, "_loaded", loaded)


@pytest.fixture(params=["never installed", "switched off"])
def without_tax(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    _runs(monkeypatch, absent="tax" if request.param == "switched off" else "")


@pytest.fixture
def ctx(db: Session, monkeypatch: pytest.MonkeyPatch) -> ListContext:  # noqa: F811
    monkeypatch.setattr(uses, "_catalogues", stand_in(uses._catalogues, _registry))
    return ListContext(db, TENANT, None, str(uuid.uuid4()), NOW, audience=STAFF)


def _content(code: str) -> dict[str, object]:
    keys = [["tax_code_id", code], ["document_issued_on", "2026-12-08"]]
    return {
        "number": 1,
        "owner": "billing",
        "day": "2026-12-08",
        "currency": "NGN",
        "lines": [
            ["role:receivable", "1075.00", "0", [], []],
            ["role:revenue", "0", "1000.00", [], [["revenue_class", "services"]]],
            ["role:output_tax_unsettled", "0", "75.00", [], keys],
        ],
        "members": [["billing", "posting", "1", "book"]],
    }


def _received(
    ctx: ListContext,
    code: str,
    *,
    tenant: uuid.UUID = TENANT,
    tax_words: dict[str, str] | None = None,
    message: dict[str, object] | None = None,
) -> None:
    ctx.db.add(
        ReceivedTotal(
            tenant_id=tenant,
            sender=str(uuid.uuid4()),
            currency="NGN",
            number=1,
            documents=1,
            module="billing",
            tax_words=tax_words,
            message=_content(code) if message is None else message,
        )
    )
    ctx.db.flush()


def _offered(ctx: ListContext) -> list[str]:
    return [code for code, _ in uses.use_options(ctx) if "|tax_code_id" in code]


def _rules(ctx: ListContext) -> dict[str, object]:
    scope = SettingScope.tenant(TENANT)
    return dict(resolve(ctx.db, rules_spec("billing"), scope=scope) or {})


def _use(ctx: ListContext, account: str, use: str, value: str = "") -> None:
    uses.use_account(ctx, account, {"use": use, "value": value, "why": ""})


def _accounts(ctx: ListContext, content: dict[str, object]) -> dict[str, Decimal]:
    lines = entry_of_total(content).lines
    found = with_accounts(ctx.db, TENANT, "billing", _registry(), lines)
    return {str(line.account_id): line.debit - line.credit for line in found}


def _base(chart: Chart) -> dict[str, object]:  # noqa: F811
    return {
        "receivable": chart.ids["ar"],
        "revenue": {"revenue_class": {"*": chart.ids["rev"]}},
    }


@pytest.mark.usefixtures("without_tax")
def test_the_code_of_a_received_total_is_offered_and_its_vat_is_booked(
    ctx: ListContext,
    chart: Chart,  # noqa: F811
) -> None:
    _save(ctx.db, chart, _base(chart))
    _received(ctx, "VAT")
    with pytest.raises(LedgerRefusal, match="for VAT"):
        _accounts(ctx, _content("VAT"))

    assert _offered(ctx) == [f"{_BY_CODE.format(role)}|VAT" for role in _ROLES]
    labels = [str(label) for _, label in uses.use_options(ctx)]
    assert "billing: output tax settled by tax code id: VAT" in labels
    _use(ctx, chart.ids["ts"], f"{_BY_CODE.format('output_tax_settled')}|VAT")

    assert _rules(ctx) == {
        **_base(chart),
        "output_tax_settled": {"tax_code_id": {"VAT": chart.ids["ts"]}},
    }
    assert _accounts(ctx, _content("VAT")) == {
        chart.ids["ar"]: Decimal("1075.00"),
        chart.ids["rev"]: Decimal("-1000.00"),
        chart.ids["ts"]: Decimal("-75.00"),
    }


@pytest.mark.usefixtures("without_tax")
def test_a_code_no_total_carries_is_refused_on_every_road(
    ctx: ListContext,
    chart: Chart,  # noqa: F811
) -> None:
    by_code = _BY_CODE.format("output_tax_settled")
    assert _offered(ctx) == []
    _received(ctx, "THEIRS", tenant=uuid.uuid4())  # another company's
    assert _offered(ctx) == []
    _received(ctx, "VAT")
    for use, value, why in (
        (f"{by_code}|THEIRS", "", "says the tax code THEIRS"),
        (by_code, "vat", "says the tax code vat"),
        (by_code, "", "Say which tax code"),
        (f"{by_code}|VAT", "OTHER", "chosen already"),
        ("role|billing|revenue|revenue_class|VAT", "", "Choose what"),
    ):
        with pytest.raises(ConflictError, match=why):
            _use(ctx, chart.ids["ts"], use, value)
        assert _rules(ctx) == {}, use


@pytest.mark.usefixtures("without_tax")
def test_a_code_is_offered_in_the_words_it_is_booked_under(ctx: ListContext) -> None:
    _received(ctx, "VAT", tax_words={"VAT": "VAT-NG"})
    _received(ctx, "STAMP", tax_words={})
    assert {code.rpartition("|")[2] for code in _offered(ctx)} == {"VAT-NG", "STAMP"}


@pytest.mark.usefixtures("without_tax")
def test_a_total_shaped_otherwise_does_not_stop_the_page(ctx: ListContext) -> None:
    """One with an unknown word is kept whole even where its rest can't be read."""
    settled = "role:output_tax_settled"
    for lines in (None, "x", [["role:receivable"]], [[settled, "0", "1", [], ["x"]]]):
        _received(ctx, "", message={"a_new_word": 1, "lines": lines})
    _received(ctx, "", message={"a_new_word": 1})
    named = [["0f0f", "0", "1", [], [["tax_code_id", "ACCOUNT"]]]]
    _received(ctx, "", message={"lines": named})  # names an account, not a role
    assert _offered(ctx) == []


def test_a_code_set_while_tax_ran_stops_no_other_change(
    ctx: ListContext,
    chart: Chart,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = {"output_tax_settled": {"tax_code_id": {"vat-std": chart.ids["ts"]}}}
    _save(ctx.db, chart, held)
    _runs(monkeypatch, absent="tax")
    _use(ctx, chart.ids["ar"], "role|billing|receivable|")
    assert _rules(ctx) == {**held, "receivable": chart.ids["ar"]}
    assert _offered(ctx) == []  # no total carries it


def test_a_code_chosen_before_tax_came_stops_no_other_change(
    ctx: ListContext,
    chart: Chart,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tax is added later and has no code of that word: the account stays, another
    use is set, and the account of that same code can still be changed."""
    settled = _BY_CODE.format("output_tax_settled")
    _runs(monkeypatch)
    _received(ctx, "VAT")
    _use(ctx, chart.ids["ts"], f"{settled}|VAT")
    held = {"output_tax_settled": {"tax_code_id": {"VAT": chart.ids["ts"]}}}
    assert _rules(ctx) == held

    _runs(monkeypatch, "tax")
    answer: Callable[..., object] = lambda *a, **k: ({"code": "vat-std"},)  # noqa: E731
    monkeypatch.setattr(uses, "read_data", stand_in(uses.read_data, answer))
    _use(ctx, chart.ids["ar"], "role|billing|receivable|")
    assert _rules(ctx) == {**held, "receivable": chart.ids["ar"]}
    _use(ctx, chart.ids["ts"], settled, "VAT")
    assert _rules(ctx) == {**held, "receivable": chart.ids["ar"]}

    # neither set nor in Tax's list, though a total carries it
    _received(ctx, "STAMP")
    with pytest.raises(ConflictError, match="tax_code_id:STAMP"):
        _use(ctx, chart.ids["ts"], settled, "STAMP")
    assert _rules(ctx) == {**held, "receivable": chart.ids["ar"]}


def test_with_tax_nothing_changes(
    ctx: ListContext,
    chart: Chart,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The code is typed and Tax's own list answers, not the totals."""
    _runs(monkeypatch, "tax")
    answer: Callable[..., object] = lambda *a, **k: ({"code": "vat-std"},)  # noqa: E731
    monkeypatch.setattr(uses, "read_data", stand_in(uses.read_data, answer))
    _received(ctx, "VAT")
    assert _offered(ctx) == [_BY_CODE.format(role) for role in _ROLES]
    by_code = _BY_CODE.format("output_tax_settled")
    with pytest.raises(ConflictError, match="Choose what"):
        _use(ctx, chart.ids["ts"], f"{by_code}|VAT")
    with pytest.raises(ConflictError, match="tax_code_id:VAT"):
        _use(ctx, chart.ids["ts"], by_code, "VAT")
    assert _rules(ctx) == {}
    _use(ctx, chart.ids["ts"], by_code, "vat-std")
    assert _rules(ctx) == {
        "output_tax_settled": {"tax_code_id": {"vat-std": chart.ids["ts"]}}
    }
