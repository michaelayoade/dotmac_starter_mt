"""Catalogue reading and the evidence it becomes.

Foundation defines the fact types and every comparison and deliberately opens no
socket, so the SQL that fills them lives here. The same two SQL files serve
capture, the restored-target observation and `verify-restored`: two readers
that quietly disagree would make a restore look different from its source for a
reason that is not the restore.

## Shared clusters

The serving database sits on a cluster shared with other products. The bundle
carries only the role CLOSURE this database needs, so the raw catalogue is
shaped before it becomes evidence:

1. superusers are removed and REPORTED (a bundle never carries one);
2. the closure is derived by Foundation's `derive_role_closure` from the facts
   alone (no role declaration), so a role nobody references is not dragged in;
3. memberships and effective privileges are restricted to the closure.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from importlib import resources
from typing import Any, Final

from dotmac_deployment_foundation.recovery import (
    BundleComponent,
    CatalogEvidence,
    DefaultPrivilegeFact,
    EffectivePrivilegeFact,
    ExtensionFact,
    FunctionSecurityFact,
    MembershipFact,
    OwnershipFact,
    PolicyFact,
    PrivilegeFact,
    RlsFact,
    RoleFact,
    TablespaceDecision,
    derive_role_closure,
)

from . import errors
from .config import validate_identifier

__all__ = [
    "COMPONENT_FILES",
    "RawCatalog",
    "canonical_json",
    "components_to_evidence",
    "evidence_to_components",
    "facts_sql",
    "effective_sql",
    "read_catalog",
    "shape_evidence",
]

SUMMARY_NOTE: Final = (
    "Database-level ACLs and per-role/per-database settings outside the "
    "closure are not part of a custom-format dump and are not carried."
)

#: Plaintext file stem for each component inside a bundle (`<stem>.age`).
COMPONENT_FILES: Final[dict[BundleComponent, str]] = {
    BundleComponent.DATABASE_DUMP: "database_dump.pgdump",
    BundleComponent.ROLE_CLOSURE: "role_closure.globals.sql",
    BundleComponent.ROLE_ATTRIBUTES: "role_attributes.json",
    BundleComponent.MEMBERSHIPS: "memberships.json",
    BundleComponent.OBJECT_OWNERSHIP: "object_ownership.json",
    BundleComponent.DEFAULT_PRIVILEGES: "default_privileges.json",
    BundleComponent.SCHEMA_PRIVILEGES: "schema_privileges.json",
    BundleComponent.OBJECT_PRIVILEGES: "object_privileges.json",
    BundleComponent.FINE_GRAINED_ACLS: "fine_grained_acls.json",
    BundleComponent.ROW_SECURITY: "row_security.json",
    BundleComponent.EXTENSIONS: "extensions.json",
    BundleComponent.TABLESPACES: "tablespaces.json",
    BundleComponent.MIGRATION_HEADS: "migration_heads.json",
}


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def _read(name: str) -> str:
    return resources.files(__package__).joinpath(name).read_text(encoding="utf-8")


def facts_sql(*, server_version_num: int, version_tables: Sequence[str]) -> str:
    """The facts query with its two parameters substituted.

    The version tables are validated identifiers (never free text), and the
    membership options depend on the server major: PostgreSQL 16 keeps INHERIT
    and SET per membership.
    """
    if server_version_num >= 160000:
        options = "'inherit_option', a.inherit_option,\n    'set_option', a.set_option"
    else:
        options = "'inherit_option', m.rolinherit,\n    'set_option', true"
    selects = " UNION ALL ".join(
        "SELECT version_num FROM "  # noqa: S608  # nosec B608 -- validated identifiers
        + ".".join(
            f'"{part}"'
            for part in validate_identifier(t, what="version table").split(".")
        )
        for t in version_tables
    )
    return (
        _read("catalog_facts.sql")
        .replace("@@MEMBERSHIP_OPTIONS@@", options)
        .replace("@@VERSION_HEADS@@", selects)
    )


def effective_sql(roles: Iterable[str]) -> str:
    """The effective-privilege query for exactly these roles."""
    literals = ",".join("'" + name.replace("'", "''") + "'" for name in sorted(roles))
    array = f"ARRAY[{literals}]::text[]" if literals else "ARRAY[]::text[]"
    return _read("catalog_effective.sql").replace("@@ROLE_ARRAY@@", array)


@dataclasses.dataclass(frozen=True, slots=True)
class RawCatalog:
    """The two raw documents, before shaping."""

    facts: dict[str, Any]
    effective: dict[str, Any]


def read_catalog(
    query: Callable[[str], str],
    *,
    version_tables: Sequence[str],
    roles_for_effective: Callable[[dict[str, Any]], Iterable[str]],
) -> RawCatalog:
    """Read both documents through `query` (one SQL string -> one answer).

    `roles_for_effective` sees the facts and names the roles whose effective
    privileges to read, so a capture derives them from the facts and a restored
    target uses the bundle's closure, with ONE reader for both.
    """
    version = int(query("SHOW server_version_num;").strip())
    facts = json.loads(
        query(facts_sql(server_version_num=version, version_tables=version_tables))
    )
    effective = json.loads(query(effective_sql(roles_for_effective(facts))))
    return RawCatalog(facts=facts, effective=effective)


def _as_tuple(row: Mapping[str, Any], key: str) -> tuple[Any, ...]:
    return tuple(row.get(key) or ())


def _facts_to_evidence(
    facts: Mapping[str, Any],
    effective: Mapping[str, Any],
    *,
    roles: Iterable[Mapping[str, Any]],
    memberships: Iterable[Mapping[str, Any]],
) -> CatalogEvidence:
    eff: list[EffectivePrivilegeFact] = []
    for key in ("effective_tables", "effective_schemas"):
        for row in effective.get(key, ()):
            eff.append(
                EffectivePrivilegeFact(
                    role=row["role"],
                    identity=row["identity"],
                    privilege=row["privilege"],
                    holds=bool(row["holds"]),
                    scope=row["scope"],
                )
            )
    return CatalogEvidence(
        roles=tuple(
            RoleFact(
                name=r["name"],
                can_login=bool(r["can_login"]),
                inherit=bool(r["inherit"]),
                superuser=bool(r["superuser"]),
                createrole=bool(r["createrole"]),
                createdb=bool(r["createdb"]),
                replication=bool(r["replication"]),
                bypassrls=bool(r["bypassrls"]),
                connection_limit=int(r["connection_limit"]),
            )
            for r in roles
        ),
        memberships=tuple(
            MembershipFact(
                member=m["member"],
                role=m["role"],
                admin_option=bool(m["admin_option"]),
                inherit_option=bool(m["inherit_option"]),
                set_option=bool(m["set_option"]),
            )
            for m in memberships
        ),
        ownership=tuple(
            OwnershipFact(kind=o["kind"], identity=o["identity"], owner=o["owner"])
            for o in facts.get("ownership", ())
        ),
        privileges=tuple(
            PrivilegeFact(
                scope=p["scope"],
                identity=p["identity"],
                grantee=p["grantee"],
                privilege=p["privilege"],
                grantor=p.get("grantor") or "",
                grantable=bool(p.get("grantable", False)),
            )
            for p in facts.get("privileges", ())
        ),
        effective_privileges=tuple(eff),
        functions=tuple(
            FunctionSecurityFact(
                signature=f["signature"],
                owner=f["owner"],
                security_definer=bool(f["security_definer"]),
                public_may_execute=bool(f["public_may_execute"]),
                executors=tuple(sorted(f.get("executors") or ())),
            )
            for f in facts.get("functions", ())
        ),
        default_privileges=tuple(
            DefaultPrivilegeFact(
                owner=d["owner"],
                schema=d["schema"],
                object_kind=d["object_kind"],
                grantee=d["grantee"],
                privilege=d["privilege"],
            )
            for d in facts.get("default_privileges", ())
        ),
        policies=tuple(
            PolicyFact(
                table=p["table"],
                name=p["name"],
                command=p["command"],
                roles=tuple(p.get("roles") or ()),
                permissive=bool(p.get("permissive", True)),
            )
            for p in facts.get("policies", ())
        ),
        row_security=tuple(
            RlsFact(
                table=r["table"], enabled=bool(r["enabled"]), forced=bool(r["forced"])
            )
            for r in facts.get("row_security", ())
        ),
        extensions=tuple(
            ExtensionFact(name=e["name"], version=e["version"], schema=e["schema"])
            for e in facts.get("extensions", ())
        ),
        schemas=tuple(facts.get("schemas", ())),
        migration_heads=tuple(facts.get("migration_heads", ())),
        tablespaces=TablespaceDecision(kind="none"),
    )


@dataclasses.dataclass(frozen=True, slots=True)
class Shaped:
    evidence: CatalogEvidence
    excluded_superusers: tuple[str, ...]
    closure: frozenset[str]


def _is_builtin(name: str) -> bool:
    return name == "PUBLIC" or name.startswith("pg_")


def derive_closure_names(
    facts: Mapping[str, Any],
) -> tuple[frozenset[str], tuple[str, ...]]:
    """Roles the database REFERENCES, closed over membership; and the superusers.

    Two Foundation calls on a role-less evidence: the first pass seeds from every
    reference site (owner, grantee, policy role, default-ACL holder, routine
    owner/executor). Memberships are then restricted to members already in the
    set, to a fixed point, so another product's role that merely belongs to one
    of our groups is not pulled in as a "member".
    """
    rows = {r["name"]: r for r in facts.get("roles", ())}
    superusers = tuple(sorted(n for n, r in rows.items() if r["superuser"]))
    stub = _facts_to_evidence(
        facts, {}, roles=(), memberships=()
    )  # no roles, no memberships: references only
    seeds = set(derive_role_closure(stub).required)
    groups: dict[str, list[str]] = {}
    for m in facts.get("memberships", ()):
        groups.setdefault(m["member"], []).append(m["role"])
    closure = set(seeds)
    frontier = list(closure)
    while frontier:
        member = frontier.pop()
        for group in groups.get(member, ()):
            if _is_builtin(group) or group in closure:
                continue
            closure.add(group)
            frontier.append(group)
    # A role that is only a superuser is never carried.
    for name in closure & set(superusers):
        raise errors.refuse(
            errors.SUPERUSER_REFERENCED,
            f"superuser role {name!r} owns or is granted something in this "
            "database, and a recovery bundle refuses to carry a superuser. Fix "
            "the role at the source",
        )
    return frozenset(closure), superusers


def shape_evidence(
    facts: Mapping[str, Any],
    effective: Mapping[str, Any],
    *,
    closure: frozenset[str] | None,
) -> Shaped:
    """Raw documents -> `CatalogEvidence` restricted to `closure`.

    `closure=None` means "no restriction": the isolated restore target, which
    holds nothing but what the restore created.
    """
    superusers = tuple(
        sorted(r["name"] for r in facts.get("roles", ()) if r["superuser"])
    )
    keep = closure
    if keep is None:
        keep = frozenset(
            r["name"] for r in facts.get("roles", ()) if not r["superuser"]
        )
    roles = [
        r for r in facts.get("roles", ()) if r["name"] in keep and not r["superuser"]
    ]
    memberships = [
        m
        for m in facts.get("memberships", ())
        if m["member"] in keep and (m["role"] in keep or _is_builtin(m["role"]))
    ]
    effective_kept = {
        key: [row for row in effective.get(key, ()) if row["role"] in keep]
        for key in ("effective_tables", "effective_schemas")
    }
    evidence = _facts_to_evidence(
        facts, effective_kept, roles=roles, memberships=memberships
    )
    if int(facts.get("tablespace_objects", 0)):
        raise errors.refuse(
            errors.TABLESPACE_UNSUPPORTED,
            "the database uses a non-default tablespace; this bundle version "
            "records only the explicit 'none' decision",
        )
    return Shaped(evidence=evidence, excluded_superusers=superusers, closure=keep)


# ── evidence <-> the thirteen components ─────────────────────────────────────


def _rows(items: Iterable[Any]) -> list[dict[str, Any]]:
    return [dataclasses.asdict(item) for item in items]


def evidence_to_components(evidence: CatalogEvidence) -> dict[BundleComponent, bytes]:
    """The JSON components. Dump and role-closure SQL are produced elsewhere."""
    schema_priv = [p for p in evidence.privileges if p.scope == "schema"]
    object_priv = [
        p for p in evidence.privileges if p.scope in ("table", "sequence", "function")
    ]
    column_priv = [p for p in evidence.privileges if p.scope == "column"]
    eff_schema = [e for e in evidence.effective_privileges if e.scope == "schema"]
    eff_object = [e for e in evidence.effective_privileges if e.scope != "schema"]
    docs: dict[BundleComponent, Any] = {
        BundleComponent.ROLE_ATTRIBUTES: {"roles": _rows(evidence.roles)},
        BundleComponent.MEMBERSHIPS: {"memberships": _rows(evidence.memberships)},
        BundleComponent.OBJECT_OWNERSHIP: {
            "ownership": _rows(evidence.ownership),
            "schemas": list(evidence.schemas),
        },
        BundleComponent.DEFAULT_PRIVILEGES: {
            "default_privileges": _rows(evidence.default_privileges)
        },
        BundleComponent.SCHEMA_PRIVILEGES: {
            "privileges": _rows(schema_priv),
            "effective_privileges": _rows(eff_schema),
        },
        BundleComponent.OBJECT_PRIVILEGES: {
            "privileges": _rows(object_priv),
            "effective_privileges": _rows(eff_object),
            "functions": _rows(evidence.functions),
        },
        BundleComponent.FINE_GRAINED_ACLS: {
            "privileges": _rows(column_priv),
            "policies": _rows(evidence.policies),
        },
        BundleComponent.ROW_SECURITY: {"row_security": _rows(evidence.row_security)},
        BundleComponent.EXTENSIONS: {"extensions": _rows(evidence.extensions)},
        BundleComponent.TABLESPACES: {
            "kind": evidence.tablespaces.kind,
            "mapping": [list(pair) for pair in evidence.tablespaces.mapping],
        },
        BundleComponent.MIGRATION_HEADS: {
            "migration_heads": list(evidence.migration_heads)
        },
    }
    return {component: canonical_json(doc) for component, doc in docs.items()}


def components_to_evidence(
    documents: Mapping[BundleComponent, bytes],
) -> CatalogEvidence:
    """Rebuild the SOURCE evidence from the bundle's own components."""
    parsed = {
        c: json.loads(documents[c])
        for c in documents
        if c in COMPONENT_FILES
        and c not in (BundleComponent.DATABASE_DUMP, BundleComponent.ROLE_CLOSURE)
    }

    def priv(rows: Iterable[Mapping[str, Any]]) -> list[PrivilegeFact]:
        return [PrivilegeFact(**row) for row in rows]

    def eff(rows: Iterable[Mapping[str, Any]]) -> list[EffectivePrivilegeFact]:
        return [EffectivePrivilegeFact(**row) for row in rows]

    own = parsed[BundleComponent.OBJECT_OWNERSHIP]
    objects = parsed[BundleComponent.OBJECT_PRIVILEGES]
    schema_priv = parsed[BundleComponent.SCHEMA_PRIVILEGES]
    fine = parsed[BundleComponent.FINE_GRAINED_ACLS]
    tablespace = parsed[BundleComponent.TABLESPACES]
    return CatalogEvidence(
        roles=tuple(
            RoleFact(**row) for row in parsed[BundleComponent.ROLE_ATTRIBUTES]["roles"]
        ),
        memberships=tuple(
            MembershipFact(**row)
            for row in parsed[BundleComponent.MEMBERSHIPS]["memberships"]
        ),
        ownership=tuple(OwnershipFact(**row) for row in own["ownership"]),
        privileges=tuple(
            priv(schema_priv["privileges"])
            + priv(objects["privileges"])
            + priv(fine["privileges"])
        ),
        effective_privileges=tuple(
            eff(schema_priv["effective_privileges"])
            + eff(objects["effective_privileges"])
        ),
        functions=tuple(
            FunctionSecurityFact(**{**row, "executors": tuple(row["executors"])})
            for row in objects["functions"]
        ),
        default_privileges=tuple(
            DefaultPrivilegeFact(**row)
            for row in parsed[BundleComponent.DEFAULT_PRIVILEGES]["default_privileges"]
        ),
        policies=tuple(
            PolicyFact(**{**row, "roles": tuple(row["roles"])})
            for row in fine["policies"]
        ),
        row_security=tuple(
            RlsFact(**row)
            for row in parsed[BundleComponent.ROW_SECURITY]["row_security"]
        ),
        extensions=tuple(
            ExtensionFact(**row)
            for row in parsed[BundleComponent.EXTENSIONS]["extensions"]
        ),
        schemas=tuple(own["schemas"]),
        migration_heads=tuple(
            parsed[BundleComponent.MIGRATION_HEADS]["migration_heads"]
        ),
        tablespaces=TablespaceDecision(
            kind=tablespace["kind"],
            mapping=tuple((a, b) for a, b in tablespace["mapping"]),
        ),
    )
