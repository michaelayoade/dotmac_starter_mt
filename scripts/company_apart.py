"""What the steps leave standing between two companies, read without a database.

The rules are those the migrated database is held to, asked of what every step
says instead of a catalogue: a module's schema by
``dotmac_kernel.migrations.catalog.audit_snapshot`` itself; ``public``, with the
lists of ``tests/test_rls_catalog.py`` for the tables that belong to no company,
by the same function. So a table without row security, a key to another
company's row or a unique that one company can use up is found before a run.

``scripts/state_checks.py`` turns the steps into SQL, both planes of every
module, and calls this. What can't be read (a statement built while it runs) is
counted there, never taken as right.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from typing import Final

from dotmac_kernel.migrations.catalog import (
    DEFAULT_APP_ROLE,
    DEFAULT_PLATFORM_ROLE,
    TABLE_PRIVILEGES,
    TENANT_COLUMN,
    ForeignKeyFacts,
    PolicyFacts,
    SchemaSnapshot,
    TableFacts,
    audit_snapshot,
)

HOST: Final = "public"
#: Tables this reading sees otherwise than a database does, judged by hand. A new
#: one is a finding: teach ``state_checks`` to read its step, or judge it here.
NOT_JUDGED: Final = {
    "mod_usage.usage_aggregates": "us_0003 takes it away; that step needs rows",
    "mod_usage.usage_corrections": "us_0003 takes it away; that step needs rows",
    "mod_usage.usage_observations": "us_0003 takes it away; that step needs rows",
}
_KEY: Final = re.compile(
    r'(?:CONSTRAINT\s+("?\w+"?)\s+)?(UNIQUE|FOREIGN\s+KEY)'
    r'(?:\s+NULLS\s+(?:NOT\s+)?DISTINCT)?\s*\(([^)]*)\)'
    r'(?:\s*REFERENCES\s+([\w".]+))?',
    re.I,
)
_TABLE: Final = r'((?:"?\w+"?\.)?"?\w+"?)'
_ALTER: Final = re.compile(
    rf"ALTER TABLE\s+(?:IF EXISTS\s+)?(?:ONLY\s+)?{_TABLE}\s+(.*)", re.I | re.S
)
_CREATE: Final = re.compile(
    rf"CREATE\s+(?:UNLOGGED\s+)?TABLE\s+(?:IF NOT EXISTS\s+)?{_TABLE}\s*\(", re.I
)
_POLICY: Final = re.compile(
    rf'CREATE POLICY\s+("?\w+"?)\s+ON\s+{_TABLE}(.*)', re.I | re.S
)
_NO_POLICY: Final = re.compile(
    rf'DROP POLICY\s+(?:IF EXISTS\s+)?("?\w+"?)\s+ON\s+{_TABLE}', re.I
)
_RIGHT: Final = re.compile(
    r"(GRANT|REVOKE)\s+(.+?)\s+ON\s+(?:TABLE\s+)?(.+?)\s+(?:TO|FROM)\s+(.+)",
    re.I | re.S,
)
_ELSEWHERE: Final = re.compile(
    r"^(SCHEMA|FUNCTION|ROUTINE|SEQUENCE|TYPE|DATABASE|ALL\s+(?:FUNCTIONS|SEQUENCES))\b",
    re.I,
)
#: What the words of a DO block or of a built statement would have changed.
_MATTERS: Final = re.compile(
    r"CREATE POLICY|ROW LEVEL SECURITY|ADD CONSTRAINT|\bGRANT\b|CREATE TABLE", re.I
)


@dataclass
class Key:
    columns: tuple[str, ...]
    to: str = ""  # schema.table of a foreign key; "" is a unique


@dataclass
class Made:
    """One table as the steps leave it."""

    columns: dict[str, bool] = field(default_factory=dict)  # name -> may be empty
    keys: dict[str, Key] = field(default_factory=dict)
    policies: dict[str, str] = field(default_factory=dict)
    enabled: bool = False
    forced: bool = False
    rights: dict[str, set[str]] = field(default_factory=dict)  # login -> privileges


def _word(text: str) -> str:
    return text.strip().strip('"').lower()


def _full(name: str) -> str:
    plain = name.replace('"', "").strip().lower()
    return plain if "." in plain else f"{HOST}.{plain}"


def _names(text: str) -> tuple[str, ...]:
    return tuple(_word(part) for part in text.split(",") if part.strip())


class Company:
    """The tables, their keys, row security and rights, statement by statement."""

    def __init__(self) -> None:
        self.tables: dict[str, Made] = {}
        self.unread: list[str] = []
        #: Made for a plane the application didn't choose: said, not judged.
        self.unplaced: list[str] = []
        #: A table this reading lost, or found with no owner: a finding.
        self.lost: list[str] = []

    def read(self, sql: str, where: str) -> None:
        from scripts.state_checks import statements

        for statement in statements(sql):
            text = re.sub(r"--[^\n]*", "", statement).strip()
            if re.match(r"DO\b", text, re.I):
                self._block(text, where)
            else:
                self._statement(text, where)

    def _block(self, text: str, where: str) -> None:
        if not _MATTERS.search(text):
            return
        if re.search(r"\bEXECUTE\b", text, re.I):
            self.unread.append(f"{where}: a DO block builds its statement")
            return
        for said in re.findall(
            r"(?:ALTER TABLE|CREATE POLICY|GRANT|REVOKE)\b[^;]+", text, re.I
        ):
            self._statement(said.strip(), where)

    def _statement(self, text: str, where: str) -> None:
        if found := _CREATE.match(text):
            self._create(_full(found[1]), text, found.end() - 1)
        elif found := _ALTER.match(text):
            self._alter(_full(found[1]), found[2])
        elif found := _POLICY.match(text):
            self._table(found[2]).policies[_word(found[1])] = found[3]
        elif found := _NO_POLICY.match(text):
            self._table(found[2]).policies.pop(_word(found[1]), None)
        elif re.match(r"DROP TABLE\b", text, re.I):
            named = re.sub(r"DROP TABLE\s+(?:IF EXISTS\s+)?", "", text, flags=re.I)
            for name in re.sub(r"\b(CASCADE|RESTRICT)\b", "", named, flags=re.I).split(
                ","
            ):
                self.tables.pop(_full(name), None)
        elif found := _RIGHT.match(text):
            self._right(found, where)

    def _table(self, name: str) -> Made:
        return self.tables.setdefault(_full(name), Made())

    def _create(self, name: str, text: str, at: int) -> None:
        from scripts.state_checks import _inside, _split

        table = self.tables.setdefault(name, Made())
        body, _ = _inside(text, at)
        for part in _split(body):
            if re.match(
                r"(CONSTRAINT|CHECK|PRIMARY|FOREIGN|UNIQUE|EXCLUDE|LIKE)\b", part, re.I
            ):
                self._key(name, table, part)
            else:
                self._column(name, table, part)

    def _key(self, name: str, table: Made, part: str) -> None:
        if re.search(r"\bUNIQUE\s+USING\s+INDEX\b", part, re.I):
            self.unread.append(f"{name}: a unique made of an index")
            return
        if not (found := _KEY.search(part)) or re.search(
            r"\b(CHECK|EXCLUDE)\b", part[: found.start(2)], re.I
        ):
            return
        columns, foreign = _names(found[3]), found[2].upper() != "UNIQUE"
        # as PostgreSQL names it, so a later step can drop it
        stem = "_".join((name.split(".")[1], *columns, "fkey" if foreign else "key"))
        to = _full(found[4]) if foreign and found[4] else ""
        table.keys[_word(found[1]) if found[1] else stem] = Key(columns, to)

    def _column(self, name: str, table: Made, part: str) -> None:
        if not (found := re.match(r'("?\w+"?)\s+(.*)', part, re.S)):
            return
        column, rest = _word(found[1]), found[2]
        table.columns[column] = not re.search(r"\b(NOT NULL|PRIMARY KEY)\b", rest, re.I)
        short = name.split(".")[1]
        if to := re.search(rf"\bREFERENCES\s+{_TABLE}", rest, re.I):
            table.keys[f"{short}_{column}_fkey"] = Key((column,), _full(to[1]))
        if re.search(r"\bUNIQUE\b", rest, re.I):
            table.keys[f"{short}_{column}_key"] = Key((column,))

    def _alter(self, name: str, said: str) -> None:
        from scripts.state_checks import _split

        for action in _split(said):
            table = self.tables.setdefault(name, Made())
            if found := re.match(r"RENAME TO\s+(\S+)", action, re.I):
                new = f"{name.split('.')[0]}.{_word(found[1])}"
                self.tables[new] = self.tables.pop(name)
                for other in self.tables.values():
                    for key in other.keys.values():
                        key.to = new if key.to == name else key.to
                name = new
            elif found := re.match(
                r"RENAME CONSTRAINT\s+(\S+)\s+TO\s+(\S+)", action, re.I
            ):
                if (old := _word(found[1])) in table.keys:
                    table.keys[_word(found[2])] = table.keys.pop(old)
            elif found := re.match(
                r"RENAME(?: COLUMN)?\s+(\S+)\s+TO\s+(\S+)", action, re.I
            ):
                old, new = _word(found[1]), _word(found[2])
                if old in table.columns:
                    table.columns[new] = table.columns.pop(old)
                for key in table.keys.values():
                    key.columns = tuple(new if c == old else c for c in key.columns)
            elif found := re.match(
                r"DROP CONSTRAINT\s+(?:IF EXISTS\s+)?(\S+)", action, re.I
            ):
                table.keys.pop(_word(found[1]), None)
            elif found := re.match(
                r"DROP(?: COLUMN)?\s+(?:IF EXISTS\s+)?(\S+)", action, re.I
            ):
                column = _word(found[1])
                table.columns.pop(column, None)
                table.keys = {
                    n: k for n, k in table.keys.items() if column not in k.columns
                }
            elif found := re.match(
                r"ALTER(?: COLUMN)?\s+(\S+)\s+(SET|DROP) NOT NULL", action, re.I
            ):
                table.columns[_word(found[1])] = found[2].upper() == "DROP"
            elif found := re.match(
                r"(NO FORCE|FORCE|ENABLE|DISABLE) ROW LEVEL SECURITY", action, re.I
            ):
                word = found[1].upper()
                if word in ("ENABLE", "DISABLE"):
                    table.enabled = word == "ENABLE"
                else:
                    table.forced = word == "FORCE"
            elif re.match(r"ADD\s+(CONSTRAINT|UNIQUE|FOREIGN)\b", action, re.I):
                self._key(name, table, action[3:].strip())
            elif found := re.match(
                r"ADD(?: COLUMN)?\s+(?:IF NOT EXISTS\s+)?(.*)", action, re.I | re.S
            ):
                if not re.match(r"(PRIMARY|CHECK|EXCLUDE)\b", found[1], re.I):
                    self._column(name, table, found[1])

    def _right(self, found: re.Match[str], where: str) -> None:
        given, on = found[1].upper() == "GRANT", found[3].strip()
        if _ELSEWHERE.match(on):
            return
        if re.search(r"ALL TABLES|[%{$]", on, re.I):
            self.unread.append(f"{where}: rights on {on[:60]}")
            return
        said = re.sub(r"\([^)]*\)", "", found[2]).upper()
        words = {word.strip() for word in said.split(",")}
        privileges = (
            set(TABLE_PRIVILEGES)
            if words & {"ALL", "ALL PRIVILEGES"}
            else words & set(TABLE_PRIVILEGES)
        )
        logins = re.sub(r"\b(WITH GRANT OPTION|CASCADE|RESTRICT)\b", "", found[4])
        for name in on.split(","):
            table = self._table(name)
            for login in _names(logins):
                held = table.rights.setdefault(login, set())
                if given:
                    held |= privileges
                elif "(" not in found[2]:  # a column taken back leaves the others
                    held -= privileges

    def _held(self, table: Made, login: str) -> tuple[str, ...]:
        held = table.rights.get(login, set()) | table.rights.get("public", set())
        return tuple(p for p in TABLE_PRIVILEGES if p in held)

    def snapshot(
        self,
        schema: str,
        *,
        without: AbstractSet[str] = frozenset(),
        declared: frozenset[str] = frozenset(),
        platform: frozenset[str] = frozenset(),
    ) -> SchemaSnapshot:
        """One schema as the live check's own question wants it."""
        mine = {
            full.split(".", 1)[1]: table
            for full, table in sorted(self.tables.items())
            if full.split(".", 1)[0] == schema
            and full.split(".", 1)[1] not in without
            and table.columns  # only changed, never made: another system's
        }
        if schema != HOST:
            # the steps are read with every plane, the application chose some;
            # and a step that stopped leaves its tables unmade
            for name in sorted(set(mine) ^ declared):
                other_plane = name in platform and name not in declared
                (self.unplaced if other_plane else self.lost).append(f"{schema}.{name}")
            mine = {n: table for n, table in mine.items() if n in declared}
            declared, platform = declared & set(mine), platform & set(mine)
        return SchemaSnapshot(
            schema=schema,
            tables=tuple(
                TableFacts(
                    name=name,
                    rls_enabled=table.enabled,
                    rls_forced=table.forced,
                    has_tenant_column=TENANT_COLUMN in table.columns,
                    tenant_column_nullable=table.columns.get(TENANT_COLUMN, False),
                    policies=tuple(
                        PolicyFacts(n, q) for n, q in table.policies.items()
                    ),
                    unique_constraints=tuple(
                        (n, k.columns) for n, k in table.keys.items() if not k.to
                    ),
                    app_role_privileges=self._held(table, DEFAULT_APP_ROLE),
                    platform_role_privileges=self._held(table, DEFAULT_PLATFORM_ROLE),
                )
                for name, table in mine.items()
            ),
            foreign_keys=tuple(
                ForeignKeyFacts(
                    table=name,
                    name=key_name,
                    columns=key.columns,
                    referenced_table=key.to.split(".")[1],
                    referenced_schema=(
                        "" if key.to.split(".")[0] == schema else key.to.split(".")[0]
                    ),
                    referenced_scoped=TENANT_COLUMN
                    in self.tables.get(key.to, Made()).columns,
                )
                for name, table in mine.items()
                for key_name, key in table.keys.items()
                if key.to
            ),
            declared_tables=declared,
            platform_tables=platform,
        )

    def host(
        self,
        *,
        readable: AbstractSet[str],
        private: AbstractSet[str],
        both_scopes: AbstractSet[str],
    ) -> list[str]:
        """``public``: every table is a company's, but for the named ones, which
        the application may not write, and the private ones not read either."""
        apart = readable | private | both_scopes
        said = list(audit_snapshot(self.snapshot(HOST, without=apart)))
        for names, forbidden in (
            (readable, ("INSERT", "UPDATE", "DELETE")),
            (private, ("SELECT", "INSERT", "UPDATE", "DELETE")),
        ):
            for name in sorted(names):
                table = self.tables.get(f"{HOST}.{name}")
                held = self._held(table, DEFAULT_APP_ROLE) if table else ()
                said += [
                    f"{HOST}.{name}: app_user holds {privilege} on a table of no "
                    "company"
                    for privilege in forbidden
                    if privilege in held
                ]
        return said


def findings(
    company: Company,
    modules: Mapping[str, tuple[frozenset[str], frozenset[str]]],
    *,
    readable: AbstractSet[str],
    private: AbstractSet[str],
    both_scopes: AbstractSet[str],
    known: Iterable[str] = (),
    models: AbstractSet[str] = frozenset(),
) -> list[str]:
    """Every breach. ``modules``: schema -> (its tables, the platform ones);
    ``known``: the objects the live check names as open already; ``models``: the
    tables ``public`` must have. A table that can't be judged is one too, unless
    NOT_JUDGED says why."""
    said: Sequence[str] = company.host(
        readable=readable, private=private, both_scopes=both_scopes
    )
    for schema, (declared, platform) in sorted(modules.items()):
        snapshot = company.snapshot(schema, declared=declared, platform=platform)
        said = [*said, *audit_snapshot(snapshot)]
    made = {name for name, table in company.tables.items() if table.columns}
    company.lost += [f"{HOST}.{n}" for n in models if f"{HOST}.{n}" not in made]
    said = [
        *said,
        *(
            f"{name}: not judged, no step read here leaves it as it is declared"
            for name in company.lost
            if name not in NOT_JUDGED
        ),
    ]
    skipped = set(known)
    return sorted(s for s in said if s.split(" ", 1)[0].rstrip(":") not in skipped)
