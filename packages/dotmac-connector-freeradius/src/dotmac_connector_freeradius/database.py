"""SQLAlchemy `RadiusDbPort` over the FreeRADIUS SQL schema.

Table names come from configuration (deployments rename them); they are
validated as plain identifiers before any DDL-free reflection is used as an
f-string-free `Table` construction — a configured name can never become SQL
text because it is only ever a `Table` name argument.

Apply is the incumbent's discipline, per login: transaction-scoped advisory
lock (Postgres), DELETE the login's rows from all three tables, INSERT the
rendered set, one transaction. Withdrawal of a renamed login deletes the old
username in the same transaction (ADR-0076 section 8.6).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime

import sqlalchemy as sa

from dotmac_connector_freeradius.ports import AccountingRow, PostAuthRow
from dotmac_connector_freeradius.render import (
    OWNER,
    Claim,
    Held,
    Mark,
    Refused,
    RenderedProjection,
    Row,
    decide,
    row_mac,
    rows_of,
)

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _table(name: str, *columns: sa.Column) -> sa.Table:
    if not _IDENTIFIER.fullmatch(name):
        raise ValueError(f"configured table name {name!r} is not a plain identifier")
    return sa.Table(name, sa.MetaData(), *columns, extend_existing=True)


def _aware(value: object) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    raise ValueError(f"expected a timestamp, got {type(value).__name__}")


#: The other program that writes these tables takes this one lock for a write.
_OTHER_WRITER_LOCK = 3281601275


def _with_held_password(
    rendered: RenderedProjection, held: Mapping[str, Held], attribute: str
) -> RenderedProjection:
    """The message page is written without asking for the password again."""
    found = next(
        (
            row["value"]
            for rows in held.values()
            for row in rows[0]
            if row["attribute"] == attribute and row["value"]
        ),
        None,
    )
    if found is None:
        raise Refused("no_password_held")
    return replace(
        rendered,
        check_rows=tuple(
            {**row, "value": found} if row["attribute"] == attribute else row
            for row in rendered.check_rows
        ),
    )


class SqlAlchemyRadiusDb:
    def __init__(
        self,
        engine: sa.Engine,
        *,
        radcheck_table: str = "radcheck",
        radreply_table: str = "radreply",
        radusergroup_table: str = "radusergroup",
        radacct_table: str = "radacct",
        radpostauth_table: str = "radpostauth",
        nas_table: str = "nas",
        owner_table: str = "dotmac_login_owner",
        others: Sequence[sa.Engine] = (),
    ) -> None:
        self._engine = engine
        self._others = tuple(others)
        string, integer = sa.String, sa.Integer
        self._owner = _table(
            owner_table,
            sa.Column("username", string),
            sa.Column("owner", string),
            sa.Column("login_id", string),
            sa.Column("row_mac", string),
        )
        self._radcheck = _table(
            radcheck_table,
            sa.Column("username", string),
            sa.Column("attribute", string),
            sa.Column("op", string),
            sa.Column("value", string),
        )
        self._radreply = _table(
            radreply_table,
            sa.Column("username", string),
            sa.Column("attribute", string),
            sa.Column("op", string),
            sa.Column("value", string),
        )
        self._radusergroup = _table(
            radusergroup_table,
            sa.Column("username", string),
            sa.Column("groupname", string),
            sa.Column("priority", integer),
        )
        self._radacct = _table(
            radacct_table,
            sa.Column("radacctid", integer),
            sa.Column("username", string),
            sa.Column("nasipaddress", string),
            sa.Column("acctsessionid", string),
            sa.Column("acctuniqueid", string),
            sa.Column("acctterminatecause", string),
            sa.Column("acctinputoctets", integer),
            sa.Column("acctoutputoctets", integer),
            sa.Column("acctsessiontime", integer),
            sa.Column("acctupdatetime", sa.DateTime(timezone=True)),
            sa.Column("acctstarttime", sa.DateTime(timezone=True)),
            sa.Column("acctstoptime", sa.DateTime(timezone=True)),
        )
        self._radpostauth = _table(
            radpostauth_table,
            sa.Column("id", integer),
            sa.Column("username", string),
            sa.Column("reply", string),
            sa.Column("authdate", sa.DateTime(timezone=True)),
            sa.Column("nasipaddress", string),
        )
        self._nas = _table(
            nas_table,
            sa.Column("nasname", string),
            sa.Column("shortname", string),
            sa.Column("secret", string),
        )

    def ping(self) -> None:
        with self._engine.connect() as connection:
            connection.execute(sa.text("SELECT 1"))
            for table in (self._radcheck, self._radreply, self._radusergroup):
                connection.execute(sa.select(table.c.username).limit(0))

    def apply_projection(
        self,
        *,
        usernames: Sequence[str],
        rendered: RenderedProjection,
        lock_key: str,
        claim: Claim,
    ) -> int:
        names = list(dict.fromkeys(usernames))
        with self._engine.begin() as connection:
            self._lock(connection, lock_key, names)
            marks = {name: self._mark(connection, name) for name in names}
            held = {name: self._held(connection, name) for name in names}
            if claim.keep_password:
                rendered = _with_held_password(rendered, held, claim.password_attribute)
            write = decide(held, marks, rendered, names[0], claim)
            written = 0
            tables = (self._radcheck, self._radreply, self._radusergroup)
            if write:
                for index, table in enumerate(tables):
                    gone = connection.execute(
                        sa.delete(table).where(table.c.username.in_(names))
                    )
                    # somebody wrote between the look and here: undo it all
                    if gone.rowcount != sum(len(r[index]) for r in held.values()):
                        raise Refused("changed_by_others")
                for table, rows in zip(tables, rows_of(rendered), strict=True):
                    if rows:
                        connection.execute(sa.insert(table), list(rows))
                        written += len(rows)
            connection.execute(
                sa.delete(self._owner).where(self._owner.c.username.in_(names))
            )
            connection.execute(
                sa.insert(self._owner).values(
                    username=names[0],
                    owner=OWNER,
                    login_id=claim.login_id,
                    row_mac=row_mac(
                        claim.key,
                        claim.connection,
                        rows_of(rendered) if write else held[names[0]],
                    ),
                )
            )
            # the old name of a rename stays ours, with no rows: the other
            # writer would otherwise put it back, a second working login
            for old in names[1:]:
                connection.execute(
                    sa.insert(self._owner).values(
                        username=old,
                        owner=OWNER,
                        login_id=claim.login_id,
                        row_mac=row_mac(claim.key, claim.connection, ((), (), ())),
                    )
                )
            return written

    def _lock(
        self, connection: sa.Connection, lock_key: str, names: Sequence[str]
    ) -> None:
        dialect = self._engine.dialect.name
        if dialect not in ("postgresql", "sqlite"):
            # no lock the other writer shares: two could write at once
            raise Refused("unsupported_database")
        if dialect == "postgresql":
            # the other writer's one lock first, then ours by name
            connection.execute(
                sa.text("SELECT pg_advisory_xact_lock(:key)"),
                {"key": _OTHER_WRITER_LOCK},
            )
            for name in sorted(names):
                connection.execute(
                    sa.text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                    {"key": f"{lock_key}:{name}"},
                )

    def stands_elsewhere(self, username: str) -> bool | None:
        """Whether another of the named servers holds the login; None where
        no other server is named."""
        if not self._others:
            return None
        for engine in self._others:
            with engine.connect() as connection:
                for table in (self._radcheck, self._radreply, self._radusergroup):
                    if connection.execute(
                        sa.select(table.c.username)
                        .where(table.c.username == username)
                        .limit(1)
                    ).first():
                        return True
        return False

    def give_back(self, *, username: str, login_id: str, lock_key: str) -> int:
        """Take our marks off the login, under both locks. No row is written.
        Answers how many marks went."""
        with self._engine.begin() as connection:
            self._lock(connection, lock_key, (username,))
            mark = self._mark(connection, username)
            if mark is None:
                return 0
            if mark.owner != OWNER:
                raise Refused("not_ours")
            if mark.login_id != login_id:
                raise Refused("another_login")
            # its earlier names with it
            gone = connection.execute(
                sa.delete(self._owner).where(
                    self._owner.c.owner == OWNER,
                    self._owner.c.login_id == login_id,
                )
            )
            return int(gone.rowcount)

    def read_mark(self, username: str) -> Mark | None:
        with self._engine.connect() as connection:
            return self._mark(connection, username)

    def _mark(self, connection: sa.Connection, username: str) -> Mark | None:
        owner = self._owner
        try:
            row = connection.execute(
                sa.select(owner.c.owner, owner.c.login_id, owner.c.row_mac)
                .where(owner.c.username == username)
                .with_for_update()
            ).first()
        except (sa.exc.ProgrammingError, sa.exc.OperationalError):
            raise Refused("no_owner_table") from None
        return None if row is None else Mark(row[0], row[1], row[2])

    def _held(self, connection: sa.Connection, username: str) -> Held:
        def read(table: sa.Table, columns: tuple[str, ...]) -> tuple[Row, ...]:
            rows = connection.execute(
                sa.select(table).where(table.c.username == username)
            ).mappings()
            return tuple({c: row.get(c) for c in columns} for row in rows)

        return (
            read(self._radcheck, ("username", "attribute", "op", "value")),
            read(self._radreply, ("username", "attribute", "op", "value")),
            read(self._radusergroup, ("username", "groupname", "priority")),
        )

    def read_projection(
        self, username: str
    ) -> tuple[tuple[Row, ...], tuple[Row, ...], tuple[Row, ...]]:
        with self._engine.connect() as connection:
            return self._held(connection, username)

    def poll_postauth(self, *, after_id: int, limit: int) -> tuple[PostAuthRow, ...]:
        table = self._radpostauth
        with self._engine.connect() as connection:
            rows = connection.execute(
                sa.select(table)
                .where(table.c.id > after_id)
                .order_by(table.c.id)
                .limit(limit)
            ).mappings()
            return tuple(
                PostAuthRow(
                    row_id=int(row["id"]),
                    username=str(row["username"] or ""),
                    reply=str(row["reply"] or ""),
                    authdate=_aware(row["authdate"]),
                    nas_address=(
                        str(row["nasipaddress"]) if row.get("nasipaddress") else None
                    ),
                )
                for row in rows
            )

    def changed_accounting(
        self,
        *,
        after: tuple[datetime, int] | None,
        upto: datetime | None,
        limit: int,
    ) -> tuple[AccountingRow, ...]:
        """Sessions by when their row last changed, then by row. A session's
        row is updated in place, so a row already read comes again."""
        table = self._radacct
        # the latest of the three, whichever are said: a stop left on a row
        # used again must not hide its later updates
        start, update, stop = (
            table.c.acctstarttime,
            table.c.acctupdatetime,
            table.c.acctstoptime,
        )
        changed = sa.case(
            (
                sa.and_(
                    stop.is_not(None),
                    sa.or_(update.is_(None), stop >= update),
                    sa.or_(start.is_(None), stop >= start),
                ),
                stop,
            ),
            (
                sa.and_(
                    update.is_not(None),
                    sa.or_(start.is_(None), update >= start),
                ),
                update,
            ),
            else_=start,
        )
        query = sa.select(table).where(changed.is_not(None))
        if after is not None:
            at, row_id = after
            query = query.where(
                sa.or_(changed > at, sa.and_(changed == at, table.c.radacctid > row_id))
            )
        if upto is not None:
            query = query.where(changed <= upto)
        return self._accounting(query.order_by(changed, table.c.radacctid).limit(limit))

    def accounting_after(
        self, *, after_id: int, limit: int
    ) -> tuple[AccountingRow, ...]:
        """Rows added after that one, whatever time they say, by row."""
        table = self._radacct
        return self._accounting(
            sa.select(table)
            .where(table.c.radacctid > after_id)
            .order_by(table.c.radacctid)
            .limit(limit)
        )

    def open_accounting(
        self, *, after_id: int, limit: int
    ) -> tuple[AccountingRow, ...]:
        """Sessions with no stop time, by row."""
        table = self._radacct
        return self._accounting(
            sa.select(table)
            .where(table.c.acctstoptime.is_(None), table.c.radacctid > after_id)
            .order_by(table.c.radacctid)
            .limit(limit)
        )

    def _accounting(self, query: sa.Select) -> tuple[AccountingRow, ...]:
        def moment(value: object) -> datetime | None:
            return None if value is None else _aware(value)

        def text(value: object) -> str:
            return "" if value is None else str(value)

        with self._engine.connect() as connection:
            return tuple(
                AccountingRow(
                    row_id=int(row["radacctid"]),
                    username=text(row["username"]),
                    nas_address=text(row["nasipaddress"]) or None,
                    session_id=text(row["acctsessionid"]),
                    unique_id=text(row["acctuniqueid"]),
                    input_octets=int(row["acctinputoctets"] or 0),
                    output_octets=int(row["acctoutputoctets"] or 0),
                    session_seconds=int(row["acctsessiontime"] or 0),
                    started_at=moment(row["acctstarttime"]),
                    updated_at=moment(row["acctupdatetime"]),
                    stopped_at=moment(row["acctstoptime"]),
                    terminate_cause=text(row["acctterminatecause"]),
                )
                for row in connection.execute(query).mappings()
            )

    def list_clients(self) -> tuple[str, ...]:
        with self._engine.connect() as connection:
            rows = connection.execute(sa.select(self._nas.c.nasname))
            return tuple(sorted({str(row[0]) for row in rows if row[0]}))

    def nas_secret(self, *, nas_ref: str, nas_address: str) -> str | None:
        table = self._nas
        with self._engine.connect() as connection:
            row = connection.execute(
                sa.select(table.c.secret).where(
                    sa.or_(
                        table.c.shortname == nas_ref,
                        table.c.nasname == nas_address,
                        table.c.nasname == nas_ref,
                    )
                )
            ).first()
            return str(row[0]) if row and row[0] else None


__all__ = ["SqlAlchemyRadiusDb"]
