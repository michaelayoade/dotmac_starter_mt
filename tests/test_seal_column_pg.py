"""The upgrade step that seals a column which already holds plain values, on
PostgreSQL with row security forced."""

from __future__ import annotations

import uuid

import pytest
from cryptography.fernet import Fernet
from dotmac_kernel import settings_crypto
from dotmac_kernel.record_secrets import seal_column, unseal_column
from sqlalchemy import create_engine
from sqlalchemy import text as sql_text

from tests.test_attach_modules_pg import (  # noqa: F401
    _restore_process_catalogues,
    database,
)


@pytest.fixture
def table(database, monkeypatch):  # noqa: F811
    monkeypatch.setenv(settings_crypto.KEY_ENV_VAR, Fernet.generate_key().decode())
    engine = create_engine(database["super"])
    tenant = uuid.uuid4()
    with engine.begin() as connection:
        for statement in (
            "CREATE TABLE public.zz_numbers (id uuid PRIMARY KEY "
            "DEFAULT gen_random_uuid(), tenant_id uuid NOT NULL, number varchar(20))",
            "ALTER TABLE public.zz_numbers ENABLE ROW LEVEL SECURITY",
            "ALTER TABLE public.zz_numbers FORCE ROW LEVEL SECURITY",
        ):
            connection.execute(sql_text(statement))
        connection.execute(
            sql_text(
                "INSERT INTO tenants (id, name, slug, is_active) "
                "VALUES (:t, 'seal', 'seal', true)"
            ),
            {"t": tenant},
        )
        connection.execute(
            sql_text(
                "INSERT INTO public.zz_numbers (tenant_id, number) "
                "VALUES (:t, '000111222')"
            ),
            {"t": tenant},
        )
    yield engine
    with engine.begin() as connection:
        connection.execute(sql_text("DROP TABLE public.zz_numbers"))
    engine.dispose()


def _one(engine, column: str) -> str:
    with engine.connect() as connection:
        return connection.execute(
            sql_text(f"SELECT {column} FROM public.zz_numbers")  # noqa: S608
        ).scalar_one()


def test_a_value_is_sealed_and_comes_back(table) -> None:
    with table.begin() as connection:
        seal_column(connection, "public.zz_numbers", "number", "number_secret_sealed")
    sealed = _one(table, "number_secret_sealed")
    assert sealed.startswith("enc:") and "000111222" not in sealed
    with table.begin() as connection:
        unseal_column(connection, "public.zz_numbers", "number_secret_sealed", "number")
    assert _one(table, "number") == "000111222"


def test_without_a_key_nothing_happens(table, monkeypatch) -> None:
    monkeypatch.delenv(settings_crypto.KEY_ENV_VAR)
    with (
        pytest.raises(settings_crypto.SettingsEncryptionError),
        table.begin() as connection,
    ):
        seal_column(connection, "public.zz_numbers", "number", "number_secret_sealed")
    assert _one(table, "number") == "000111222"


def test_an_indexed_column_is_refused(table) -> None:
    with table.begin() as connection:
        connection.execute(sql_text("CREATE INDEX ON public.zz_numbers (number)"))
    with pytest.raises(ValueError, match="is read by"), table.begin() as connection:
        seal_column(connection, "public.zz_numbers", "number", "number_secret_sealed")
    assert _one(table, "number") == "000111222"
