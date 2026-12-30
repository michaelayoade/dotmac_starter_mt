"""The seven proofs before ``dotmac-finance`` leaves the active composition
(end of the architect's paper on several valuation books). Written, not run.

Each says what it proves. A test marked ``skip`` can only be read when the
package is gone, or outside this repository."""

from __future__ import annotations

import ast
import importlib
import re
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_assets import actions, models
from dotmac_assets.valuation import impair, revalue
from dotmac_assets.writeoff import Method, charge
from dotmac_kernel.models import Base

ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "packages/dotmac-assets/src/dotmac_assets"
FINANCE = ROOT / "packages/dotmac-finance"
# the folder stays, for the released step; what goes is the package
_GONE = pytest.mark.skipif(
    (FINANCE / "pyproject.toml").exists(),
    reason="read when dotmac-finance is out of the composition",
)


def _take(value, residual, months, taken, periods, method=Method.STRAIGHT_LINE):
    return charge(
        value=Decimal(value),
        residual=Decimal(residual),
        months=months,
        taken=taken,
        periods=periods,
        method=method,
    )


# ── Proof 1: every protection of the finance tests has its assets case ──────


def test_every_assets_table_is_the_tenants_own() -> None:
    """Finance: direct tenant identity on every table."""
    tables = [t for t in Base.metadata.tables.values() if t.schema == models.SCHEMA]
    assert tables
    for table in tables:
        assert table.c.tenant_id.nullable is False, table.name
        keys = {
            tuple(column.name for column in item.columns)
            for item in table.constraints
            if type(item).__name__ == "UniqueConstraint"
        }
        assert ("tenant_id", "id") in keys, table.name


def test_no_file_of_assets_owns_the_transaction() -> None:
    """Finance: services flush only. Here every file, not the service alone."""
    for path in ASSETS.rglob("*.py"):
        if "migrations" in path.parts:
            continue
        source = path.read_text(encoding="utf-8")
        for forbidden in (".commit(", ".rollback(", "SessionLocal(", "sessionmaker("):
            assert forbidden not in source, (path.name, forbidden)


def test_every_assets_table_is_forced_row_secured() -> None:
    """Finance: row security forced on every table."""
    source = "".join(
        path.read_text(encoding="utf-8")
        for path in (ASSETS / "migrations/versions").glob("*.py")
    )
    for table in models.TENANT_TABLES:
        assert table in source, table
    assert "FORCE ROW LEVEL SECURITY" in source


def test_no_method_stands_in_for_an_unknown_one() -> None:
    """Finance: no silent method fallback, and no float."""
    assert {one.value for one in Method} == {
        "straight_line",
        "declining_balance",
        "double_declining",
    }
    with pytest.raises(ValueError):
        Method("units_of_production")
    with pytest.raises(TypeError):
        charge(
            value=1000.0,  # type: ignore[arg-type]
            residual=Decimal(0),
            months=12,
            taken=0,
            periods=1,
            method=Method.STRAIGHT_LINE,
        )


def test_equal_parts_go_on_from_what_is_left() -> None:
    """Finance: straight line is prospective. Its own figures."""
    amount, months = _take("10000", "1000", 60, 15, 3)
    assert (amount, months) == (Decimal("600.00"), 3)


def test_a_falling_share_never_passes_the_rest_value() -> None:
    """Finance: the true-up never crosses the rest value."""
    amount, _ = _take("510", "500", 60, 59, 1, Method.DOUBLE_DECLINING)
    assert amount == Decimal("10")


@pytest.mark.parametrize("method", list(Method))
def test_edge_the_last_month_takes_all_that_is_left(method) -> None:
    amount, months = _take("123.45", "23.45", 100, 99, 1, method)
    assert (amount, months) == (Decimal("100"), 1)


@pytest.mark.parametrize("method", list(Method))
def test_edge_more_months_than_are_left_take_no_more(method) -> None:
    amount, months = _take("100", "0", 4, 3, 20, method)
    assert (amount, months) == (Decimal("100"), 1)


@pytest.mark.parametrize("method", list(Method))
def test_edge_no_month_left_takes_nothing(method) -> None:
    assert _take("100", "0", 4, 4, 1, method) == (0, 0)


@pytest.mark.parametrize("method", list(Method))
def test_edge_a_rest_value_above_the_value_takes_nothing(method) -> None:
    assert _take("100", "101", 12, 0, 1, method) == (0, 0)


def test_edge_a_signed_zero_is_nothing() -> None:
    assert _take("-0", "0", 12, 0, 1) == (0, 0)


@pytest.mark.parametrize("method", list(Method))
def test_edge_a_huge_life_stops_at_the_rest_value(method) -> None:
    huge = 2**80
    assert _take("12.34", "12.34", huge, 0, huge, method) == (0, 0)


def test_a_loss_takes_the_reserve_first_and_a_recovery_is_capped() -> None:
    """Finance: one running reserve; reversal capped. Its own figures."""
    loss = impair(
        value=Decimal(1000),
        ceiling=Decimal(1000),
        recoverable=Decimal(700),
        reserve=Decimal(100),
        prior_loss=Decimal(0),
        impaired=Decimal(0),
        reserve_used=Decimal(0),
    )
    assert (loss.to_reserve, loss.to_result, loss.value) == (-100, -200, 700)
    back = impair(
        value=loss.value,
        ceiling=Decimal(900),
        recoverable=Decimal(980),
        reserve=loss.reserve,
        prior_loss=loss.prior_loss,
        impaired=loss.impaired,
        reserve_used=loss.reserve_used,
    )
    assert (back.to_result, back.to_reserve, back.value) == (200, 0, 900)


def test_a_revaluation_uses_up_and_rebuilds_the_reserve() -> None:
    down = revalue(
        value=Decimal(1000),
        fair=Decimal(850),
        reserve=Decimal(100),
        prior_loss=Decimal(0),
    )
    assert (down.to_reserve, down.to_result, down.prior_loss) == (-100, -50, 50)
    up = revalue(
        value=down.value,
        fair=Decimal(1000),
        reserve=down.reserve,
        prior_loss=down.prior_loss,
    )
    assert (up.to_result, up.to_reserve) == (50, 100)


def test_who_asked_and_who_approved_stay_on_the_record() -> None:
    """Finance: one's own approval is done and recorded. Here the two ids are
    compared; no extra word is kept."""
    assert {"requested_by_id", "approved_by_id"} <= set(
        models.AssetDisposal.__table__.c.keys()
    )
    for model in (models.AssetValuation, models.WriteOffRun):
        assert {"created_by_id", "booked_by_id"} <= set(model.__table__.c.keys())


def test_the_same_purchase_line_is_one_asset() -> None:
    """Finance: capitalisation keeps source identity."""
    unique = {
        tuple(column.name for column in index.columns)
        for index in models.Asset.__table__.indexes
        if index.unique
    }
    assert ("tenant_id", "bought_ref") in unique


@pytest.mark.parametrize(
    ("sale", "in_use", "counts"),
    [("700", "800", "800"), ("800", "700", "800"), ("700", None, "700")],
)
def test_the_recoverable_amount_is_the_higher_of_two(sale, in_use, counts) -> None:
    row = SimpleNamespace(
        assessed=Decimal(sale),
        value_in_use=None if in_use is None else Decimal(in_use),
    )
    assert actions._recoverable(row) == Decimal(counts)


# Balanced consequences: the ledger refuses an entry that does not balance; the
# live cases (isolation, cross-tenant child, rewrite, row-security canary) are
# tests/test_assets_isolation.py.


def test_edge_a_huge_life_with_something_to_write_off() -> None:
    """One month of 2**80 takes less than a kobo, so nothing; all of them take
    all. 12.34 less 2.34 is 10.00."""
    huge = 2**80
    assert _take("12.34", "2.34", huge, 0, 1) == (Decimal("0"), 1)
    assert _take("12.34", "2.34", huge, 0, huge) == (Decimal("10"), huge)
    for method in (Method.DECLINING_BALANCE, Method.DOUBLE_DECLINING):
        assert _take("12.34", "2.34", huge, 0, 3, method) == (Decimal("0"), 3)


# ── The one book of the figures: 1,200,000, 48 months, rest 120,000, six ───
# ── months written off (135,000), value 1,065,000 ──────────────────────────


def _the_book(**more) -> SimpleNamespace:
    found = {
        "id": uuid4(),
        "book_kind_id": None,
        "status": "active",
        "yearly": None,
        "currency_code": "NGN",
        "method": "straight_line",
        "months": 48,
        "months_taken": 6,
        "written_through": None,
        "cost": Decimal("1200000"),
        "booked_cost": Decimal("1200000"),
        "told_cost": None,
        "written_off": Decimal("135000"),
        "residual_value": Decimal("120000"),
        "reserve": Decimal(0),
        "prior_loss": Decimal(0),
        "impaired": Decimal(0),
        "reserve_used": Decimal(0),
        "ceiling": None,
        "ceiling_taken": None,
        "asset_account_id": "COST",
        "written_off_account_id": "WO",
        "expense_account_id": "EXP",
        "gain_loss_account_id": "GL",
        "impairment_account_id": None,
    }
    return SimpleNamespace(**(found | more))


def _the_row(way, assessed=None) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        asset_id=uuid4(),
        created_by_id=uuid4(),
        book_kind_id=None,
        way=way,
        day=date(2026, 7, 31),
        currency_code="NGN",
        value_in_use=None,
        assessed=None if assessed is None else Decimal(assessed),
    )


def _locked(book) -> SimpleNamespace:
    asset = SimpleNamespace(state="in_service", category_id=None)
    return SimpleNamespace(
        all=lambda model: [book] if model is models.AssetBook else [],
        one=lambda model: asset,
    )


@pytest.fixture
def at_the_book(monkeypatch):
    """The actions' surroundings, so that their rules run on plain objects."""
    db = SimpleNamespace(scalar=lambda query: None, scalars=lambda query: [])
    for name, answer in {
        "_session": lambda row: db,
        "_who": lambda locked: None,
        "_same_person": lambda *args: False,
        "today": lambda *args: date(2026, 12, 31),
        "written_off_states": lambda *args: frozenset(),
        "_accounts": lambda *args: ("LOSS", "RESERVE", None),
        "has_books": lambda: True,
        "proof_of": lambda *args: None,
        "next_seq": lambda *args: 1,
        "_changed": lambda *args: None,
    }.items():
        monkeypatch.setattr(actions, name, answer)


def _sides(entry) -> dict:
    """Debit above nought, credit below."""
    assert sum(line.debit - line.credit for line in entry.lines) == 0
    return {line.account_id: line.debit - line.credit for line in entry.lines}


def _figures(book) -> tuple:
    return (book.cost, book.written_off, book.cost - book.written_off)


def _d(*values: str) -> tuple:
    return tuple(Decimal(value) for value in values)


def test_an_impaired_book_is_not_revalued(at_the_book) -> None:
    """Finance: "reverse impairment first"."""
    row = _the_row(models.Way.REVALUATION, "1300000")
    impaired = _the_book(impaired=Decimal("165000"), written_off=Decimal("300000"))

    refused = actions._may_book_valuation(_locked(impaired), row)

    assert refused == "Take the impairment back first."
    assert actions._may_book_valuation(_locked(_the_book()), row) is None


def test_lines_of_the_run(at_the_book, monkeypatch) -> None:
    """Row 1a: month 7 is (1,065,000 - 120,000) / 42 = 22,500."""
    assert _take("1065000", "120000", 48, 6, 1) == (Decimal("22500"), 1)
    line = SimpleNamespace(
        expense_account_id="EXP",
        written_off_account_id="WO",
        amount=Decimal("22500"),
        book_id=uuid4(),
    )
    monkeypatch.setattr(actions, "_lines", lambda *args: [line])
    run = SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        book_kind_id=None,
        month=date(2026, 7, 1),
        currency_code="NGN",
    )

    entry = actions.run_entry(None, None, run)

    assert entry.day == date(2026, 7, 31)
    assert _sides(entry) == {"EXP": Decimal("22500"), "WO": Decimal("-22500")}


@pytest.mark.parametrize(
    ("way", "assessed", "after", "lines", "reserve", "prior_loss", "month"),
    [
        # row 4a: the loss is 1,065,000 - 900,000 = 165,000
        (
            models.Way.IMPAIRMENT,
            "900000",
            ("1200000", "300000", "900000"),
            {"LOSS": "165000", "WO": "-165000"},
            "0",
            "0",
            "18571.43",
        ),
        # row 9a, up: 1,300,000 - 1,065,000 = 235,000, all to the reserve
        (
            models.Way.REVALUATION,
            "1300000",
            ("1300000", "0", "1300000"),
            {"COST": "100000", "WO": "135000", "RESERVE": "-235000"},
            "235000",
            "0",
            "28095.24",
        ),
        # row 9c, down: 900,000 - 1,065,000 = -165,000, no reserve to use
        (
            models.Way.REVALUATION,
            "900000",
            ("900000", "0", "900000"),
            {"COST": "-300000", "WO": "135000", "LOSS": "165000"},
            "0",
            "165000",
            "18571.43",
        ),
    ],
)
def test_an_assessment_its_lines_and_its_undo(
    at_the_book, way, assessed, after, lines, reserve, prior_loss, month
) -> None:
    book, row = _the_book(), _the_row(way, assessed)
    locked = _locked(book)

    actions._book_valuation(locked, row, SimpleNamespace(values={}), None)

    assert _figures(book) == _d(*after)
    assert (book.reserve, book.prior_loss) == _d(reserve, prior_loss)
    assert book.residual_value == Decimal("120000")
    entry = actions.valuation_entry(locked, None, row)
    assert entry.day == date(2026, 7, 31)
    assert _sides(entry) == {key: Decimal(value) for key, value in lines.items()}
    # the month after: what is left over the rest value, over 42 months
    left = str(book.cost - book.written_off)
    assert _take(left, "120000", 48, 6, 1) == (Decimal(month), 1)

    actions._undo_valuation(locked, row, SimpleNamespace(values={}), None)

    assert _figures(book) == _d("1200000", "135000", "1065000")
    assert (book.reserve, book.prior_loss, book.impaired) == _d("0", "0", "0")


@pytest.mark.parametrize(
    ("book", "lines"),
    [
        # row 6a: scrapped, nothing received
        ({}, {"WO": "135000", "GL": "1065000", "COST": "-1200000"}),
        # row 8a: after 4a, with an account of its own for the impairment
        (
            {
                "written_off": Decimal("300000"),
                "impaired": Decimal("165000"),
                "impairment_account_id": "IMP",
            },
            {"WO": "135000", "IMP": "165000", "GL": "900000", "COST": "-1200000"},
        ),
    ],
)
def test_lines_of_the_disposal(at_the_book, book, lines) -> None:
    row = SimpleNamespace(
        proceeds=Decimal(0),
        selling_costs=Decimal(0),
        money_account_id="MONEY",
        method="scrap",
        disposed_on=date(2026, 7, 12),
        caught_up=None,
    )

    entry = actions.disposal_entry(_locked(_the_book(**book)), None, row)

    assert _sides(entry) == {key: Decimal(value) for key, value in lines.items()}


# ── Proof 2: only history names the finance package ─────────────────────────

_HISTORY = re.compile(
    r"(^docs/|CHANGELOG\.md$|/migrations/|test_released_migrations|"
    r"namespaces\.py$|test_finance_leaves|"
    # a database that ran the released step still loads it from here
    r"^app/example/alembic\.ini$|"
    # what is left of the package, and the record that it is retired
    r"^packages/dotmac-finance/|^tests/architecture/test_retired_modules\.py$)"
)
#: The two statements of the release writer that name retired packages.
_RETIRED_LIST = re.compile(
    r"^RETIRED_(?:MODULE_DISTRIBUTIONS|VERIFIED_RELEASES)\b"
    r"[^\n]*?(?:frozenset\(\s*)?\{[^}]*\}\s*\)?",
    re.M,
)


@_GONE
def test_only_history_names_finance() -> None:
    named = re.compile(r"dotmac_finance|dotmac-finance|mod_finance")
    found = []
    for base in ("app", "packages", "scripts", "tests", "tools", ".github"):
        for path in (ROOT / base).rglob("*"):
            where = path.relative_to(ROOT).as_posix()
            if not path.is_file() or path.suffix not in (
                ".py",
                ".toml",
                ".yml",
                ".yaml",
                ".json",
                ".ini",
            ):
                continue
            if _HISTORY.search(where):
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            if where == "scripts/write_release_record.py":
                text = _RETIRED_LIST.sub("", text)
            if named.search(text):
                found.append(where)
    found += [
        name
        for name in ("pyproject.toml", "poetry.lock", "app-check-baseline.json")
        if named.search((ROOT / name).read_text(encoding="utf-8"))
    ]
    assert found == []


# ── Proof 3: no open branch still changes the package ───────────────────────


@pytest.mark.skip(reason="read in git before the removal: branches are no file")
def test_no_open_branch_changes_finance() -> None:
    raise AssertionError("git log HEAD..<branch> -- packages/dotmac-finance")


# ── Proof 4: the released record stays ──────────────────────────────────────


def test_the_released_finance_step_stays_recorded() -> None:
    """And the released-migration guard itself fails for any other package that
    disappears (its own sensitivity cases)."""
    record = (ROOT / "tests/architecture/test_released_migrations.py").read_text()
    assert "fn_0001_asset_accounting.py" in record
    names = {
        node.name
        for node in ast.walk(ast.parse(record))
        if isinstance(node, ast.FunctionDef)
    }
    assert "test_the_guard_catches_a_deleted_released_migration" in names


def test_a_retired_package_may_leave_the_tree(monkeypatch, tmp_path) -> None:
    """Only a named one, and only when its files are absent."""
    guard = importlib.import_module("tests.architecture.test_released_migrations")
    name = "dotmac-finance"
    monkeypatch.setitem(guard.DISTRIBUTIONS, name, tmp_path / "gone")
    assert not guard._gone(name)
    monkeypatch.setitem(guard.RETIRED, name, "removed")
    assert guard._gone(name)
    monkeypatch.setitem(guard.DISTRIBUTIONS, name, tmp_path)
    assert not guard._gone(name)


# ── Proof 5: the decimal core stays ─────────────────────────────────────────


@pytest.mark.parametrize("package", ["dotmac-inventory", "dotmac-surveys"])
def test_the_decimal_core_stays_for_those_that_use_it(package) -> None:
    assert (ROOT / "native/decimal-core").is_dir()
    assert "decimal-core" in (ROOT / f"packages/{package}/pyproject.toml").read_text()


# ── Proof 6: a company with one book sees the same figures ──────────────────


def test_one_book_by_hand() -> None:
    """Cost 1,200,000, 48 months, rest 120,000: the figures of the upgrade case
    in the assets paper (run, loss, month after, disposal)."""
    six, months = _take("1200000", "120000", 48, 0, 6)
    assert (six, months) == (Decimal("135000.00"), 6)
    loss = impair(
        value=Decimal(1065000),
        ceiling=Decimal(1065000),
        recoverable=Decimal(900000),
        reserve=Decimal(0),
        prior_loss=Decimal(0),
        impaired=Decimal(0),
        reserve_used=Decimal(0),
    )
    assert loss.to_result == -165000
    seventh, _ = _take("900000", "120000", 48, 6, 1)
    assert seventh == Decimal("18571.43")


# ── Proof 7: ERP's candidate is not touched ─────────────────────────────────


@pytest.mark.skip(
    reason="outside this repository: ERP pins finance 0.2.0a1, and its empty "
    "tables are read once more at phase 12"
)
def test_erp_keeps_its_released_finance() -> None:
    raise AssertionError("read ERP's lock and tables")
