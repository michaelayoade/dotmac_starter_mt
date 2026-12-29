"""A record's hidden passwords, keys and community strings.

A column of the type `Secret` is stored encrypted, bound to its organisation,
table, column and row, so a copied value does not open elsewhere. Read, it is a
closed value that prints "Set": only `open_secret_of` gives the text, and no
list, form, export, search or API can name the column.

Its column name ends in ``_secret_sealed``. The app key commands find the
values by that ending, whether or not the module is loaded.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterator, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.engine import Connection
from sqlalchemy.types import TypeDecorator

from dotmac_kernel import settings_crypto

SUFFIX: Final = "_secret_sealed"
_SCOPE: Final = "record"


@dataclass(frozen=True, slots=True)
class SecretValue:
    """A stored secret, closed. It prints as "Set" wherever it gets to."""

    stored: str

    def __repr__(self) -> str:
        return "Set"

    __str__ = __repr__


class Secret(TypeDecorator[SecretValue]):
    """An encrypted text column. Plain text is refused on the way in."""

    impl = sa.Text
    cache_ok = True
    audit_private = True

    def process_bind_param(self, value: Any, dialect: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, SecretValue):
            raise ValueError("a secret is written through put_secret")
        return value.stored

    def process_result_value(self, value: Any, dialect: Any) -> SecretValue | None:
        return None if value is None else SecretValue(value)


def _place(
    tenant_id: UUID, table: str, row_id: UUID, column: str
) -> settings_crypto.SettingPlace:
    return settings_crypto.SettingPlace(
        tenant_id, _SCOPE, row_id, table.removeprefix("public."), column
    )


@dataclass(frozen=True)
class HiddenAnswer:
    """An action's question whose answer is kept hidden in ``into``."""

    label: str
    into: Any


def hidden_answer(label: str, *, into: Any) -> HiddenAnswer:
    """Ask for a new hidden value: typed twice, sealed into the record's ``into``
    column in the action's own save, and shown nowhere."""
    return HiddenAnswer(label, into)


def put_secret(row: Any, column: str, value: str) -> None:
    """Seal ``value`` into ``row``. The row has its ``id`` and ``tenant_id``."""
    place = _place(row.tenant_id, row.__table__.fullname, row.id, column)
    sealed = settings_crypto.encrypt_value(value, place=place)
    setattr(row, column, SecretValue(sealed))


def open_secret_of(row: Any, column: str) -> str | None:
    """The text; ``None`` when nothing is set. What can't be opened is an error,
    never plain text and never a default."""
    held = getattr(row, column)
    if held is None:
        return None
    place = _place(row.tenant_id, row.__table__.fullname, row.id, column)
    opened = None
    if settings_crypto.is_encrypted(held.stored):
        opened = settings_crypto.decrypt_value(held.stored, place=place)
    if opened is None:
        raise settings_crypto.SealedValueError("the stored secret does not open")
    return opened


# ── the upgrade step for a column that exists ────────────────────────────────


def _companies(connection: Connection) -> Iterator[UUID]:
    """Each company in turn, its rows the visible ones: a table's row security
    would otherwise hide them all from the upgrade, silently."""
    tenants = connection.execute(sa.text("SELECT id FROM public.tenants")).all()
    setting = sa.text("SELECT set_config('app.current_tenant', :t, true)")
    for (tenant,) in tenants:
        connection.execute(setting, {"t": str(tenant)})
        yield UUID(str(tenant))
    connection.execute(setting, {"t": ""})


def _every_value(connection: Connection, table: str, column: str, holds: str) -> None:
    """Refuse the step unless every value matches: a constraint is checked over
    all rows whatever row security says."""
    where, name = _sql(connection, table, column)
    connection.execute(
        sa.text(
            f"ALTER TABLE {where} ADD CONSTRAINT secret_step_check "
            f"CHECK ({name} IS NULL OR {name} {holds} 'enc:%')"
        )
    )
    connection.execute(
        sa.text(f"ALTER TABLE {where} DROP CONSTRAINT secret_step_check")
    )


def seal_column(connection: Connection, table: str, column: str, sealed: str) -> None:
    """For an upgrade step: ``schema.table``'s ``column`` becomes ``sealed``,
    its values encrypted. All in the step's own transaction: without a key, or
    when anything can't be sealed and opened again, nothing has happened.

    A column that an index, constraint, default or view reads is refused: each
    stands on the plain value, and its owner says what takes its place.
    """
    if not sealed.endswith(SUFFIX):
        raise ValueError(f"a secret's column ends in {SUFFIX}")
    where, old = _sql(connection, table, column)
    _, new = _sql(connection, table, sealed)
    used = connection.execute(
        sa.text(
            "SELECT pg_describe_object(d.classid, d.objid, d.objsubid) "
            "FROM pg_depend d JOIN pg_attribute a ON a.attrelid = d.refobjid "
            "AND a.attnum = d.refobjsubid "
            "WHERE d.refclassid = 'pg_class'::regclass "
            "AND d.refobjid = CAST(:t AS regclass) AND a.attname = :c"
        ),
        {"t": where, "c": column},
    ).all()
    if used:
        raise ValueError(f"{table}.{column} is read by: {[row[0] for row in used]}")
    connection.execute(sa.text(f"ALTER TABLE {where} RENAME COLUMN {old} TO {new}"))
    connection.execute(
        sa.text(f"ALTER TABLE {where} ALTER COLUMN {new} TYPE text USING {new}::text")
    )
    read = f"SELECT id, {new} FROM {where} WHERE tenant_id = :t AND {new} IS NOT NULL"  # noqa: S608  # nosec B608
    write = f"UPDATE {where} SET {new} = :v WHERE id = :id"  # noqa: S608  # nosec B608
    for tenant in _companies(connection):
        for row_id, stored in connection.execute(sa.text(read), {"t": tenant}).all():
            place = _place(tenant, table, UUID(str(row_id)), sealed)
            value = settings_crypto.encrypt_value(stored, place=place)
            opened = settings_crypto.decrypt_value(value, place=place)
            if value != stored and opened != stored:
                raise settings_crypto.SealedValueError("a value would be lost")
            connection.execute(sa.text(write), {"v": value, "id": row_id})
    _every_value(connection, table, sealed, "LIKE")
    connection.execute(
        sa.text(
            f"CREATE TRIGGER app_key_guard_{sealed} BEFORE INSERT OR UPDATE "
            f"ON {where} FOR EACH ROW EXECUTE FUNCTION "
            f"public.app_key_guard('{sealed}')"
        )
    )


def unseal_column(connection: Connection, table: str, sealed: str, column: str) -> None:
    """The way back of :func:`seal_column`; the column stays ``text``. A value
    that does not open stops the step."""
    where, new = _sql(connection, table, sealed)
    _, old = _sql(connection, table, column)
    connection.execute(sa.text(f"DROP TRIGGER app_key_guard_{sealed} ON {where}"))
    read = f"SELECT id, {new} FROM {where} WHERE tenant_id = :t AND {new} IS NOT NULL"  # noqa: S608  # nosec B608
    write = f"UPDATE {where} SET {new} = :v WHERE id = :id"  # noqa: S608  # nosec B608
    for tenant in _companies(connection):
        for row_id, stored in connection.execute(sa.text(read), {"t": tenant}).all():
            place = _place(tenant, table, UUID(str(row_id)), sealed)
            opened = settings_crypto.decrypt_value(stored, place=place)
            if opened is None:
                raise settings_crypto.SealedValueError("a value does not open")
            connection.execute(sa.text(write), {"v": opened, "id": row_id})
    _every_value(connection, table, sealed, "NOT LIKE")
    connection.execute(sa.text(f"ALTER TABLE {where} RENAME COLUMN {new} TO {old}"))


# ── for the app key commands ────────────────────────────────────────────────


def secret_columns(connection: Connection) -> list[tuple[str, str]]:
    """Every (schema.table, column) holding record secrets."""
    inspector = sa.inspect(connection)
    found = []
    for schema in inspector.get_schema_names():
        if schema in ("information_schema", "pg_catalog", "pg_toast"):
            continue
        for table in inspector.get_table_names(schema=schema):
            found += [
                (f"{schema}.{table}", column["name"])
                for column in inspector.get_columns(table, schema=schema)
                if column["name"].endswith(SUFFIX)
            ]
    return found


def _sql(connection: Connection, table: str, column: str) -> tuple[str, str]:
    quote = connection.dialect.identifier_preparer.quote
    return ".".join(map(quote, table.split("."))), quote(column)


def _rows(
    connection: Connection, table: str, column: str, key_ids: Sequence[str] | None
) -> list[Any]:
    """(id, tenant_id, value) of the values under ``key_ids`` (None: any)."""
    where, name = _sql(connection, table, column)
    prefixes = ["%"] if key_ids is None else [f"enc:{k}:%" for k in key_ids]
    query = f"SELECT id, tenant_id, {name} FROM {where} WHERE {name} LIKE :p"  # noqa: S608  # nosec B608
    return [
        row
        for prefix in prefixes
        for row in connection.execute(sa.text(query), {"p": prefix})
    ]


def count_secrets(connection: Connection, key_id: str) -> int:
    return sum(
        len(_rows(connection, table, column, [key_id]))
        for table, column in secret_columns(connection)
    )


def _by_command(
    connection: Connection, command: str, table: str
) -> AbstractContextManager[set[Any]]:
    # here, not at the top: the audit's module stands on the models
    from dotmac_kernel.audit_record import _sealed_by_command

    schema, _, name = table.rpartition(".")
    return _sealed_by_command(connection, command, schema or None, name)


def empty_secrets(
    connection: Connection,
    key_ids: Sequence[str] | None,
    skip: Collection[tuple[str, str]] = (),
) -> list[str]:
    """Empty the values under ``key_ids``; the names to be typed again.
    ``skip``: (schema.table, column) somebody else erases."""
    names = []
    for table, column in secret_columns(connection):
        if (table, column) in skip:
            continue
        where, name = _sql(connection, table, column)
        update = f"UPDATE {where} SET {name} = NULL WHERE id = :id"  # noqa: S608  # nosec B608
        with _by_command(connection, "empty stored logins", table) as touched:
            for row in _rows(connection, table, column, key_ids):
                connection.execute(sa.text(update), {"id": row[0]})
                touched.add(UUID(str(row[1])))
                names.append(f"{table}.{column} (id {row[0]})")
    return names


#: What an erased value reads as.
ERASED: Final = "erased"


def secret_rows(connection: Connection, table: str, column: str) -> int:
    return len(_rows(connection, table, column, None))


def write_erased(connection: Connection, table: str, column: str) -> int:
    """Every value of the column becomes `ERASED`, sealed under the key now
    installed; nothing else of the row changes. For a column that may not be
    empty, on a test copy only (`app_keys.register_copy_eraser`)."""
    where, name = _sql(connection, table, column)
    update = f"UPDATE {where} SET {name} = :new WHERE id = :id"  # noqa: S608  # nosec B608
    found = _rows(connection, table, column, None)
    with _by_command(connection, "detach-copy", table) as touched:
        for row_id, tenant_id, _stored in found:
            place = _place(UUID(str(tenant_id)), table, UUID(str(row_id)), column)
            sealed = settings_crypto.encrypt_value(ERASED, place=place)
            connection.execute(sa.text(update), {"new": sealed, "id": row_id})
            touched.add(UUID(str(tenant_id)))
    return len(found)


def rewrite_secrets(connection: Connection) -> tuple[int, list[str]]:
    """Move every value onto the active key: (rewritten, unreadable). A row is
    updated only if it is unchanged since it was read."""
    moved, failed = 0, []
    ring = settings_crypto.keyring()
    for table, column in secret_columns(connection):
        where, name = _sql(connection, table, column)
        update = f"UPDATE {where} SET {name} = :new WHERE id = :id AND {name} = :old"  # noqa: S608  # nosec B608
        with _by_command(connection, "rewrite", table) as touched:
            for row_id, tenant_id, stored in _rows(connection, table, column, None):
                tenant = UUID(str(tenant_id))
                target = ring.active(tenant)
                if target is None or (
                    settings_crypto.encrypted_key_id(stored) == target.key_id
                ):
                    continue
                place = _place(tenant, table, UUID(str(row_id)), column)
                try:
                    value = settings_crypto.encrypt_value(stored, place=place)
                except settings_crypto.SettingsEncryptionError:
                    failed.append(json.dumps([table, column, str(row_id)]))
                    continue
                written = connection.execute(
                    sa.text(update), {"new": value, "id": row_id, "old": stored}
                ).rowcount
                moved += written
                if written:
                    touched.add(tenant)
    return moved, failed


__all__ = [
    "SUFFIX",
    "Secret",
    "SecretValue",
    "count_secrets",
    "empty_secrets",
    "open_secret_of",
    "put_secret",
    "rewrite_secrets",
    "seal_column",
    "secret_columns",
    "unseal_column",
]
