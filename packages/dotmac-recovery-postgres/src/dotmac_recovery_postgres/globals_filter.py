"""Filter `pg_dumpall --globals-only --no-role-passwords` to the role closure.

A shared cluster holds other products' roles, and `pg_dumpall` dumps all of
them. The bundle carries only the closure this database needs, so the dump is
filtered statement by statement:

* kept: `SET`, comments, `CREATE ROLE` / `ALTER ROLE` for a closure role,
  memberships among closure roles (a built-in `pg_*` group is kept as a group);
* dropped and counted: any other role's statements, a role's per-database
  settings for ANOTHER database, and the `GRANTED BY <grantor>` clause (the
  grantor is usually a superuser the target does not have; the target's own
  bootstrap superuser becomes the grantor, and `MembershipFact` carries none);
* REFUSED: any statement kind this filter does not know, because a silent drop
  is how a bundle loses something nobody asked it to lose.

The result is verified, not trusted: the set of roles it creates must equal the
closure exactly, and it must contain no password clause.
"""

from __future__ import annotations

import dataclasses
import re
from typing import Final

from . import errors

__all__ = ["FilteredGlobals", "filter_globals"]

_IDENT: Final = r'(?:"(?:[^"]|"")+"|[A-Za-z_][A-Za-z0-9_$]*)'
_CREATE: Final = re.compile(rf"^CREATE ROLE ({_IDENT});$")
_ALTER: Final = re.compile(rf"^ALTER ROLE ({_IDENT})\s+(.*);$")
_GRANT: Final = re.compile(
    rf"^GRANT ({_IDENT}) TO ({_IDENT})(.*?)(?: GRANTED BY {_IDENT})?;$"
)
_RESTRICT: Final = re.compile(r"^\\(?:un)?restrict [A-Za-z0-9]+$")
_IN_DB: Final = re.compile(rf"^IN DATABASE ({_IDENT})\s")


def _name(token: str) -> str:
    if token.startswith('"'):
        return token[1:-1].replace('""', '"')
    return token


@dataclasses.dataclass(frozen=True, slots=True)
class FilteredGlobals:
    sql: bytes
    created: frozenset[str]
    dropped_statements: int


def filter_globals(
    dump: str, *, closure: frozenset[str], database: str
) -> FilteredGlobals:
    kept: list[str] = []
    created: set[str] = set()
    dropped = 0
    for raw in dump.splitlines():
        line = raw.strip()
        if not line or line.startswith("--"):
            kept.append(raw)
            continue
        if line.startswith("SET "):
            kept.append(raw)
            continue
        # PostgreSQL minors issued after CVE-2025-8714 frame a dump with
        # `\restrict <key>` ... `\unrestrict <key>` psql meta-commands. They are
        # the dump's own safe-mode guard and are fed back to the same psql, so
        # they are kept verbatim (and the key is random per dump).
        if _RESTRICT.match(line):
            kept.append(raw)
            continue
        match = _CREATE.match(line)
        if match:
            role = _name(match.group(1))
            if role in closure:
                kept.append(raw)
                created.add(role)
            else:
                dropped += 1
            continue
        match = _ALTER.match(line)
        if match:
            role = _name(match.group(1))
            rest = match.group(2)
            if role not in closure:
                dropped += 1
                continue
            scoped = _IN_DB.match(rest)
            if scoped and _name(scoped.group(1)) != database:
                dropped += 1
                continue
            kept.append(raw)
            continue
        match = _GRANT.match(line)
        if match:
            group, member = _name(match.group(1)), _name(match.group(2))
            builtin_group = group.startswith("pg_")
            if member in closure and (group in closure or builtin_group):
                options = match.group(3)
                kept.append(f"GRANT {match.group(1)} TO {match.group(2)}{options};")
            else:
                dropped += 1
            continue
        keyword = " ".join(line.split()[:2])
        raise errors.refuse(
            errors.GLOBALS_UNSUPPORTED,
            f"the globals dump contains a {keyword!r} statement this filter does "
            "not know; refusing rather than dropping it silently",
        )
    text = "\n".join(kept) + "\n"
    if re.search(r"\bPASSWORD\b", text, re.IGNORECASE):
        raise errors.refuse(
            errors.GLOBALS_UNSUPPORTED, "a password clause reached the filtered globals"
        )
    if created != set(closure):
        raise errors.refuse(
            errors.GLOBALS_MISMATCH,
            f"the globals dump defines {len(created)} of the {len(closure)} closure "
            "roles; the role set changed during capture or a role is undefined",
        )
    return FilteredGlobals(
        sql=text.encode("utf-8"), created=frozenset(created), dropped_statements=dropped
    )
