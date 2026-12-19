"""Append-only tax history on real PostgreSQL; executed only by hosted CI.

Every rule is proven by direct SQL as the real roles, so a service check cannot
hide a missing database rule. Rows are inserted as the migration/import role
(`app_admin`); the tenant application role (`app_user`) is read-only.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from decimal import Decimal
from time import monotonic, sleep
from uuid import UUID, uuid4

import pytest
from dotmac_tax import (
    ListHistoricalTaxFilingsV1,
    ListHistoricalTaxTransactionsV1,
    SummarizeHistoricalTaxV1,
    list_historical_tax_filings,
    list_historical_tax_transactions,
    read_historical_counterparty_tax_number,
    summarize_historical_tax,
)
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from alembic import command as alembic_command
from tests import test_tax_released_migration_upgrade as migration_helpers
from tests.unit import test_tax_service as helpers

database = migration_helpers.database

HISTORY_TABLES = ("historical_tax_transactions", "historical_tax_filings")
FULL_NUMBER = "TIN-123456789"
RECORDED = datetime(2026, 1, 5, 9, tzinfo=UTC)
JSON_NULL = object()  # a JSON `null` value, not an SQL NULL


@pytest.fixture
def history(database, monkeypatch):
    """A migrated database with two tenants, each with a jurisdiction and a code."""

    _, admin_url, app_url = database
    monkeypatch.setenv("MIGRATION_DATABASE_URL", admin_url)
    config = migration_helpers._config(migration_helpers.CURRENT_TAX)
    alembic_command.upgrade(config, "heads")
    admin = create_engine(admin_url)
    app = create_engine(app_url)
    scopes = []
    with Session(admin) as session:
        for _ in range(2):
            tenant = helpers._tenant(session)
            _, jurisdiction, code = helpers._masters(session, tenant.id)
            scopes.append((tenant.id, jurisdiction.id, code.id))
        session.commit()
    try:
        yield admin, app, scopes, config
    finally:
        admin.dispose()
        app.dispose()


def _transaction_values(scope, **overrides):
    """Every NOT NULL column filled against the real table definition."""

    tenant_id, jurisdiction_id, code_id = scope
    values = {
        "id": uuid4(),
        "tenant_id": tenant_id,
        "source_system": "earlier-system",
        "source_record_id": f"row-{uuid4().hex[:10]}",
        "jurisdiction_id": jurisdiction_id,
        "tax_code_id": code_id,
        "occurred_on": date(2026, 1, 10),
        "direction": "output",
        "recognition_basis_code": "accrual",
        "source_type_label": "INVOICE",
        "document_kind": "invoice",
        "document_ref": "doc-1",
        "document_line_ref": None,
        "document_number": None,
        "journal_ref": None,
        "counterparty_kind": None,
        "counterparty_ref": None,
        "counterparty_name": None,
        "counterparty_tax_number": None,
        "currency_code": "NGN",
        "base_amount": Decimal("100"),
        "tax_rate": Decimal("0.075"),
        "tax_amount": Decimal("7.5"),
        "recoverable_amount": Decimal("0"),
        "non_recoverable_amount": Decimal("7.5"),
        "exchange_rate": None,
        "reporting_currency_code": "NGN",
        "reporting_base_amount": Decimal("100"),
        "reporting_tax_amount": Decimal("7.5"),
        "source_period_ref": None,
        "source_return_ref": None,
        "source_return_box": None,
        "source_marked_reported": None,
        "source_recorded_at": RECORDED,
    }
    values.update(overrides)
    return values


def _filing_values(scope, **overrides):
    tenant_id, jurisdiction_id, _ = scope
    values = {
        "id": uuid4(),
        "tenant_id": tenant_id,
        "source_system": "earlier-system",
        "source_record_id": f"period-{uuid4().hex[:10]}",
        "source_period_ref": None,
        "source_return_ref": None,
        "jurisdiction_id": jurisdiction_id,
        "period_label": "January",
        "frequency_code": "monthly",
        "period_start": date(2026, 1, 1),
        "period_end": date(2026, 1, 31),
        "due_on": None,
        "extended_due_on": None,
        "return_kind_code": "",
        "state": "open",
        "source_state_label": "OPEN",
        "currency_code": None,
        "output_tax": None,
        "input_tax": None,
        "net_tax": None,
        "adjustment": None,
        "final_amount": None,
        "box_values": None,
        "filed_on": None,
        "filed_by_ref": None,
        "filing_reference": None,
        "paid_on": None,
        "payment_reference": None,
        "payment_journal_ref": None,
        "amends_filing_id": None,
        "amendment_reason": None,
        "source_recorded_at": RECORDED,
    }
    values.update(overrides)
    return values


def _insert(connection, table, values):
    columns = ", ".join(values)
    binds = ", ".join(
        "CAST(:box_values AS json)" if key == "box_values" else f":{key}"
        for key in values
    )
    params = {
        key: (
            "null"
            if value is JSON_NULL
            else json.dumps(value)
            if key == "box_values" and value is not None
            else value
        )
        for key, value in values.items()
    }
    connection.execute(
        text(f"INSERT INTO mod_tax.{table} ({columns}) VALUES ({binds})"),  # noqa: S608 # nosec B608 - fixed test tables
        params,
    )
    return values["id"]


def _refused_by(admin, table, values, constraint):
    """The insert fails, and the named constraint is the rule that refused it."""

    with pytest.raises(DBAPIError) as refused:
        _as_importer(admin, table, values)
    assert f'"{constraint}"' in str(refused.value.orig), constraint


def _as_importer(admin, table, values):
    with admin.begin() as connection:
        return _insert(connection, table, values)


def _tenant_session(engine, tenant_id: UUID | None) -> Session:
    session = Session(engine, autoflush=False, expire_on_commit=False)
    if tenant_id is not None:
        session.execute(
            text("SELECT set_config('app.current_tenant', :tenant, true)"),
            {"tenant": str(tenant_id)},
        )
    return session


def test_application_role_can_only_read_both_tables(history) -> None:
    admin, _, _, _ = history
    with admin.connect() as connection:
        for table in HISTORY_TABLES:
            held = {
                privilege: connection.execute(
                    text(
                        "SELECT has_table_privilege('app_user', "
                        "format('mod_tax.%I', CAST(:table AS text)), "
                        "CAST(:privilege AS text))"
                    ),
                    {"table": table, "privilege": privilege},
                ).scalar_one()
                for privilege in (
                    "SELECT",
                    "INSERT",
                    "UPDATE",
                    "DELETE",
                    "TRUNCATE",
                    "REFERENCES",
                    "TRIGGER",
                )
            }
            assert held == {
                "SELECT": True,
                "INSERT": False,
                "UPDATE": False,
                "DELETE": False,
                "TRUNCATE": False,
                "REFERENCES": False,
                "TRIGGER": False,
            }, table
            for privilege in ("INSERT", "UPDATE"):
                assert not connection.execute(
                    text(
                        "SELECT has_any_column_privilege('app_user', "
                        "format('mod_tax.%I', CAST(:table AS text)), "
                        "CAST(:privilege AS text))"
                    ),
                    {"table": table, "privilege": privilege},
                ).scalar_one(), (table, privilege)
            public = connection.execute(
                text(
                    "SELECT count(*) FROM information_schema.role_table_grants "
                    "WHERE table_schema = 'mod_tax' AND table_name = :table "
                    "AND grantee = 'PUBLIC'"
                ),
                {"table": table},
            ).scalar_one()
            assert public == 0, table


def test_application_role_insert_update_and_delete_are_refused(history) -> None:
    admin, app, scopes, _ = history
    scope = scopes[0]
    row_id = _as_importer(
        admin, "historical_tax_transactions", _transaction_values(scope)
    )
    filing_id = _as_importer(admin, "historical_tax_filings", _filing_values(scope))

    with pytest.raises(DBAPIError, match="permission denied"):
        with _tenant_session(app, scope[0]) as session:
            _insert(session, "historical_tax_transactions", _transaction_values(scope))
    with pytest.raises(DBAPIError, match="permission denied"):
        with _tenant_session(app, scope[0]) as session:
            _insert(session, "historical_tax_filings", _filing_values(scope))
    for statement, params in (
        (
            "UPDATE mod_tax.historical_tax_transactions SET base_amount = 1 "
            "WHERE id = :id",
            {"id": row_id},
        ),
        (
            "DELETE FROM mod_tax.historical_tax_transactions WHERE id = :id",
            {"id": row_id},
        ),
        (
            "UPDATE mod_tax.historical_tax_filings SET state = 'closed' WHERE id = :id",
            {"id": filing_id},
        ),
        (
            "DELETE FROM mod_tax.historical_tax_filings WHERE id = :id",
            {"id": filing_id},
        ),
        ("TRUNCATE mod_tax.historical_tax_transactions", {}),
        ("TRUNCATE mod_tax.historical_tax_filings", {}),
    ):
        with pytest.raises(DBAPIError, match="permission denied"):
            with _tenant_session(app, scope[0]) as session:
                session.execute(text(statement), params)


def test_the_importing_owner_role_cannot_update_or_delete_either(history) -> None:
    """The trigger, not only the privileges, refuses: the owner holds the rights."""

    admin, _, scopes, _ = history
    scope = scopes[0]
    row_id = _as_importer(
        admin, "historical_tax_transactions", _transaction_values(scope)
    )
    filing_id = _as_importer(admin, "historical_tax_filings", _filing_values(scope))
    for statement, params in (
        (
            "UPDATE mod_tax.historical_tax_transactions SET base_amount = 1 "
            "WHERE id = :id",
            {"id": row_id},
        ),
        (
            "DELETE FROM mod_tax.historical_tax_transactions WHERE id = :id",
            {"id": row_id},
        ),
        (
            "UPDATE mod_tax.historical_tax_filings SET state = 'closed' WHERE id = :id",
            {"id": filing_id},
        ),
        (
            "DELETE FROM mod_tax.historical_tax_filings WHERE id = :id",
            {"id": filing_id},
        ),
        ("TRUNCATE mod_tax.historical_tax_transactions", {}),
        ("TRUNCATE mod_tax.historical_tax_filings", {}),
    ):
        with pytest.raises(DBAPIError, match="append-only"):
            with admin.begin() as connection:
                connection.execute(text(statement), params)
    with admin.connect() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT base_amount FROM mod_tax.historical_tax_transactions "
                    "WHERE id = :id"
                ),
                {"id": row_id},
            ).scalar_one()
            == 100
        )


def test_rls_is_forced_and_each_tenant_reads_only_its_own_rows(history) -> None:
    admin, app, scopes, _ = history
    with admin.connect() as connection:
        for table in HISTORY_TABLES:
            enabled, forced = connection.execute(
                text(
                    "SELECT relrowsecurity, relforcerowsecurity FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'mod_tax' AND c.relname = :table"
                ),
                {"table": table},
            ).one()
            assert enabled and forced, table
    first, second = scopes
    _as_importer(
        admin,
        "historical_tax_transactions",
        _transaction_values(first, source_record_id="first"),
    )
    _as_importer(
        admin,
        "historical_tax_transactions",
        _transaction_values(second, source_record_id="second"),
    )
    _as_importer(admin, "historical_tax_filings", _filing_values(first))
    _as_importer(admin, "historical_tax_filings", _filing_values(second))

    for scope, expected in ((first, "first"), (second, "second")):
        with _tenant_session(app, scope[0]) as session:
            page = list_historical_tax_transactions(
                session,
                tenant_id=scope[0],
                request=ListHistoricalTaxTransactionsV1(),
            )
            assert [item.source_record_id for item in page.items] == [expected]
            # The database refuses even when the caller names the other tenant.
            other = second if scope is first else first
            leaked = list_historical_tax_transactions(
                session,
                tenant_id=other[0],
                request=ListHistoricalTaxTransactionsV1(),
            )
            assert leaked.items == ()
            filings = list_historical_tax_filings(
                session, tenant_id=scope[0], request=ListHistoricalTaxFilingsV1()
            )
            assert len(filings.items) == 1
    with _tenant_session(app, None) as session:
        for table in HISTORY_TABLES:
            assert (
                session.execute(
                    text(f"SELECT count(*) FROM mod_tax.{table}")  # noqa: S608 # nosec B608
                ).scalar_one()
                == 0
            )


def test_reads_through_the_application_role_mask_and_summarize(history) -> None:
    admin, app, scopes, _ = history
    scope = scopes[0]
    row_id = _as_importer(
        admin,
        "historical_tax_transactions",
        _transaction_values(
            scope,
            counterparty_name="Sole Trader",
            counterparty_tax_number=FULL_NUMBER,
        ),
    )
    with _tenant_session(app, scope[0]) as session:
        page = list_historical_tax_transactions(
            session, tenant_id=scope[0], request=ListHistoricalTaxTransactionsV1()
        )
        assert page.items[0].counterparty_tax_number_masked == "****6789"
        assert FULL_NUMBER not in repr(page)
        assert "Sole Trader" not in repr(page)  # printing must not show the party
        assert "Sole Trader" not in repr(page.items[0])
        assert page.items[0].counterparty_name == "Sole Trader"
        rows = summarize_historical_tax(
            session, tenant_id=scope[0], request=SummarizeHistoricalTaxV1()
        )
        assert [(row.year, row.month, row.row_count) for row in rows] == [(2026, 1, 1)]
        assert "Sole Trader" not in repr(rows) and FULL_NUMBER not in repr(rows)
        assert (
            read_historical_counterparty_tax_number(
                session, tenant_id=scope[0], transaction_id=row_id
            )
            == FULL_NUMBER
        )


def test_transaction_checks_and_keys_are_enforced_by_the_database(history) -> None:
    admin, _, scopes, _ = history
    first, second = scopes

    # Negative amounts, either withholding direction and any basis word are kept.
    for overrides in (
        {
            "base_amount": Decimal("-50"),
            "tax_amount": Decimal("-3.75"),
            "direction": "input",
        },
        {"direction": "withholding_payable", "tax_amount": Decimal("5")},
        {"direction": "withholding_receivable", "tax_amount": Decimal("-5")},
        {"direction": "other_evidence"},
        {"recognition_basis_code": "Cash-Received"},
        {"exchange_rate": Decimal("1.25")},
    ):
        _as_importer(
            admin,
            "historical_tax_transactions",
            _transaction_values(first, **overrides),
        )
    with admin.connect() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT count(*) FROM mod_tax.historical_tax_transactions "
                    "WHERE recognition_basis_code = 'Cash-Received'"
                )
            ).scalar_one()
            == 1
        )

    refused = (
        ({"direction": "refund"}, "ck_historical_tax_transactions_direction"),
        ({"recognition_basis_code": "  "}, "ck_historical_tax_transactions_text"),
        ({"document_ref": ""}, "ck_historical_tax_transactions_text"),
        ({"currency_code": "ngn"}, "ck_historical_tax_transactions_currency"),
        ({"reporting_currency_code": "NG"}, "ck_historical_tax_transactions_currency"),
        (
            {"exchange_rate": Decimal("0")},
            "ck_historical_tax_transactions_exchange_rate",
        ),
        # A tax code or jurisdiction of another tenant.
        ({"tax_code_id": second[2]}, "fk_historical_tax_transactions_code"),
        ({"jurisdiction_id": second[1]}, "fk_historical_tax_transactions_jurisdiction"),
    )
    for overrides, constraint in refused:
        _refused_by(
            admin,
            "historical_tax_transactions",
            _transaction_values(first, **overrides),
            constraint,
        )
    duplicate = _transaction_values(first, source_record_id="dup")
    _as_importer(admin, "historical_tax_transactions", duplicate)
    _refused_by(
        admin,
        "historical_tax_transactions",
        _transaction_values(first, source_record_id="dup"),
        "uq_historical_tax_transactions_source",
    )
    # The same source identity under another tenant is a different row.
    _as_importer(
        admin,
        "historical_tax_transactions",
        _transaction_values(second, source_record_id="dup"),
    )


def test_filing_checks_keys_and_amendment_order_are_enforced(history) -> None:
    admin, _, scopes, _ = history
    first, second = scopes
    totals = {
        "return_kind_code": "sales_tax",
        "currency_code": "NGN",
        "output_tax": Decimal("10"),
        "input_tax": Decimal("4"),
        "net_tax": Decimal("6"),
        "adjustment": Decimal("0"),
        "final_amount": Decimal("6"),
        "box_values": {"a": "1"},
    }
    original = _as_importer(
        admin,
        "historical_tax_filings",
        _filing_values(first, state="filed", source_record_id="r1", **totals),
    )
    # A period with no return, and an amendment inserted after its original.
    _as_importer(admin, "historical_tax_filings", _filing_values(first))
    _as_importer(
        admin,
        "historical_tax_filings",
        _filing_values(
            first,
            state="filed",
            source_record_id="r1-amended",
            amends_filing_id=original,
            amendment_reason="corrected",
            **totals,
        ),
    )
    # A kind spelled in the lower-snake form, and the empty kind, are accepted.
    _as_importer(
        admin,
        "historical_tax_filings",
        _filing_values(
            first,
            return_kind_code="withholding_tax",
            **{
                key: value for key, value in totals.items() if key != "return_kind_code"
            },
        ),
    )

    same_id = uuid4()
    no_kind = {**totals, "return_kind_code": ""}
    refused = (
        (_filing_values(first, state="paid"), "ck_historical_tax_filings_state"),
        (
            _filing_values(first, period_end=date(2025, 12, 31)),
            "ck_historical_tax_filings_period",
        ),
        # An amendment must already exist (the original goes in first).
        (
            _filing_values(first, amends_filing_id=uuid4()),
            "fk_historical_tax_filings_amends",
        ),
        # A filing cannot amend itself.
        (
            _filing_values(first, id=same_id, amends_filing_id=same_id),
            "ck_historical_tax_filings_not_self_amending",
        ),
        # An amendment cannot point at another tenant's filing.
        (
            _filing_values(second, amends_filing_id=original),
            "fk_historical_tax_filings_amends",
        ),
        # A spelling difference in the kind would defeat the later block.
        (
            _filing_values(first, **{**totals, "return_kind_code": "VAT"}),
            "ck_historical_tax_filings_return_kind",
        ),
        (
            _filing_values(first, **{**totals, "return_kind_code": "sales tax"}),
            "ck_historical_tax_filings_return_kind",
        ),
        (
            _filing_values(first, **{**totals, "return_kind_code": "sales__tax"}),
            "ck_historical_tax_filings_return_kind",
        ),
        # Totals need a return kind, and are all or none.
        (_filing_values(first, **no_kind), "ck_historical_tax_filings_totals"),
        (
            _filing_values(first, **{**totals, "final_amount": None}),
            "ck_historical_tax_filings_totals",
        ),
        (
            _filing_values(first, **{**totals, "currency_code": "ngn"}),
            "ck_historical_tax_filings_totals",
        ),
        # No totals means no box values.
        (
            _filing_values(first, box_values={"a": "1"}),
            "ck_historical_tax_filings_totals",
        ),
        # Box values are an object: JSON null and arrays are not.
        (
            _filing_values(first, **{**totals, "box_values": JSON_NULL}),
            "ck_historical_tax_filings_box_values",
        ),
        (
            _filing_values(first, **{**totals, "box_values": [1]}),
            "ck_historical_tax_filings_box_values",
        ),
        (_filing_values(first, period_label=" "), "ck_historical_tax_filings_text"),
        (
            _filing_values(first, source_record_id="r1"),
            "uq_historical_tax_filings_source",
        ),
    )
    for values, constraint in refused:
        _refused_by(admin, "historical_tax_filings", values, constraint)


def test_a_filing_with_totals_needs_no_box_values(history) -> None:
    """The source may have totals and no boxes; the importer must not invent any."""

    admin, _, scopes, _ = history
    _as_importer(
        admin,
        "historical_tax_filings",
        _filing_values(
            scopes[0],
            return_kind_code="sales_tax",
            currency_code="NGN",
            output_tax=Decimal("10"),
            input_tax=Decimal("4"),
            net_tax=Decimal("6"),
            adjustment=Decimal("0"),
            final_amount=Decimal("6"),
            box_values=None,
        ),
    )
    _as_importer(
        admin,
        "historical_tax_filings",
        _filing_values(
            scopes[0],
            return_kind_code="sales_tax",
            currency_code="NGN",
            output_tax=Decimal("1"),
            input_tax=Decimal("1"),
            net_tax=Decimal("0"),
            adjustment=Decimal("0"),
            final_amount=Decimal("0"),
            box_values={},
        ),
    )


@pytest.mark.parametrize(
    ("table", "values"),
    (
        ("historical_tax_transactions", _transaction_values),
        ("historical_tax_filings", _filing_values),
    ),
)
def test_an_unknown_tenant_is_refused_by_the_tenant_key_itself(
    history, table, values
) -> None:
    """With the jurisdiction and code keys removed, only the tenant key is left.

    The rollback restores the keys; PostgreSQL DDL is transactional.
    """

    admin, _, scopes, _ = history
    with admin.connect() as connection:
        transaction = connection.begin()
        try:
            if table == "historical_tax_transactions":
                connection.execute(
                    text(
                        "ALTER TABLE mod_tax.historical_tax_transactions "
                        "DROP CONSTRAINT fk_historical_tax_transactions_jurisdiction, "
                        "DROP CONSTRAINT fk_historical_tax_transactions_code"
                    )
                )
            else:
                connection.execute(
                    text(
                        "ALTER TABLE mod_tax.historical_tax_filings "
                        "DROP CONSTRAINT fk_historical_tax_filings_jurisdiction"
                    )
                )
            with pytest.raises(DBAPIError) as refused:
                _insert(connection, table, values(scopes[0], tenant_id=uuid4()))
            assert f'"fk_{table}_tenant"' in str(refused.value.orig)
        finally:
            transaction.rollback()
    # Without the rollback trick the same row is refused by some foreign key.
    with pytest.raises(DBAPIError, match="foreign key"):
        _as_importer(admin, table, values(scopes[0], tenant_id=uuid4()))


def test_history_has_no_foreign_key_to_a_ledger_or_journal_table(history) -> None:
    admin, _, _, _ = history
    with admin.connect() as connection:
        referenced = {
            row[0]
            for row in connection.execute(
                text(
                    "SELECT DISTINCT confrelid::regclass::text FROM pg_constraint "
                    "WHERE contype = 'f' AND conrelid IN ("
                    "'mod_tax.historical_tax_transactions'::regclass, "
                    "'mod_tax.historical_tax_filings'::regclass)"
                )
            )
        }
    assert referenced == {
        "tenants",
        "mod_tax.tax_jurisdictions",
        "mod_tax.tax_codes",
        "mod_tax.historical_tax_filings",
    }


def test_downgrade_refuses_while_any_history_row_exists(history) -> None:
    admin, _, scopes, config = history
    _as_importer(admin, "historical_tax_filings", _filing_values(scopes[0]))
    with pytest.raises(DBAPIError, match="cannot downgrade tax history"):
        alembic_command.downgrade(config, "tx_0005_tax_dependencies")
    with admin.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM mod_tax.historical_tax_filings")
            ).scalar_one()
            == 1
        )


def test_downgrade_with_transaction_rows_refuses_too(history) -> None:
    admin, _, scopes, config = history
    _as_importer(admin, "historical_tax_transactions", _transaction_values(scopes[0]))
    with pytest.raises(DBAPIError, match="cannot downgrade tax history"):
        alembic_command.downgrade(config, "tx_0005_tax_dependencies")


def test_downgrade_of_an_empty_history_drops_both_tables_and_reupgrades(
    history,
) -> None:
    admin, _, _, config = history
    alembic_command.downgrade(config, "tx_0005_tax_dependencies")
    with admin.connect() as connection:
        gone = connection.execute(
            text(
                "SELECT count(*) FROM pg_tables WHERE schemaname = 'mod_tax' "
                "AND tablename IN ('historical_tax_transactions', "
                "'historical_tax_filings')"
            )
        ).scalar_one()
        assert gone == 0
        # The shared append-only function belongs to tx_0001 and must survive.
        assert (
            connection.execute(
                text("SELECT to_regprocedure('mod_tax.protect_tax_evidence()')")
            ).scalar_one()
            is not None
        )
    alembic_command.upgrade(config, "heads")


@pytest.mark.parametrize("table", HISTORY_TABLES)
def test_downgrade_waits_for_an_open_import_then_refuses_and_keeps_it(
    history, table
) -> None:
    """Lock first, look second: an uncommitted import is seen, not destroyed."""

    admin, _, scopes, config = history
    values = (
        _transaction_values(scopes[0])
        if table == "historical_tax_transactions"
        else _filing_values(scopes[0])
    )

    def downgrade() -> None:
        with pytest.raises(DBAPIError, match="cannot downgrade tax history"):
            alembic_command.downgrade(config, "tx_0005_tax_dependencies")

    importer = admin.connect()
    observer = admin.connect()
    try:
        opened = importer.begin()
        _insert(importer, table, values)  # not committed yet
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(downgrade)
            try:
                deadline = monotonic() + 4
                waiting = False
                while monotonic() < deadline:
                    waiting = bool(
                        observer.execute(
                            text(
                                "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_locks "
                                "WHERE relation = CAST(format('mod_tax.%I', "
                                "CAST(:table AS text)) AS regclass) "
                                "AND mode = 'AccessExclusiveLock' AND NOT granted)"
                            ),
                            {"table": table},
                        ).scalar_one()
                    )
                    if waiting:
                        break
                    sleep(0.025)
                assert waiting, "downgrade did not wait on the open import"
            finally:
                opened.commit()
            future.result(timeout=15)
        assert (
            observer.execute(
                text(f"SELECT count(*) FROM mod_tax.{table}")  # noqa: S608 # nosec B608
            ).scalar_one()
            == 1
        )
    finally:
        importer.close()
        observer.close()
