"""Fail-closed live verification of a lineage's logical prerequisites.

`dotmac_kernel.prerequisites` lets a module say *what* it needs and an assembly
say *who* supplies it. This module is the reason that indirection is safe: it
checks the claim against the database before the requiring migration does any
DDL.

## Why a declaration is never enough

A binding is a string in a Python file. On its own it can be wrong in exactly
the ways that matter most:

- it can name a revision that was **stamped** rather than run, so
  `alembic_version` says the effect exists and the catalogue says otherwise;
- it can name a revision that **aliases** another lineage without supplying the
  effect at all;
- it can name a provider that supplies a table of the same name and a
  *different shape* — the collision class that
  `docs/inventories/migration-collisions.md` found sixteen real instances of,
  and the one that fails quietly in the dangerous direction.

So the real catalog is inspected for the observable effects the
`PrerequisiteSpec.summary` promises, before any DDL runs. A stamped or aliased
provider fails here, because stamping writes no columns.

This raises; it never warns. A prerequisite that cannot be proven is not
satisfied.

Ordering is NOT checked here — see `require_prerequisites` for why the obvious
version-table check is both wrong and redundant.

Import only from migrations — this module talks to a database, which is exactly
what `dotmac_kernel.prerequisites` refuses to do.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from hashlib import sha256
from typing import Any, Final, NoReturn

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Connection

from dotmac_kernel.migrations.catalog import DEFAULT_APP_ROLE
from dotmac_kernel.namespaces import HOST_SCHEMA
from dotmac_kernel.prerequisites import (
    APP_KEY_GUARD_V1,
    APP_RESTORES_V1,
    COMPANY_CALENDAR_V1,
    IDEMPOTENCY_LEDGER_V1,
    IDENTITY_ADMIN_V1,
    MODULE_DATABASE_ROLES_V1,
    OUTBOX_KEPT_FAMILIES_V1,
    OUTBOX_RELAY_V1,
    OUTBOX_TYPED_CLAIM_V1,
    PARTY_PERSON_CATALOG_V1,
    PLACES_V1,
    PLATFORM_AUDIT_LOG_V1,
    PLATFORM_OUTBOX_TYPED_CLAIM_V1,
    RECORD_FILE_IDS_FUNCTION,
    RECORD_REMOVAL_V1,
    REGIONS_V1,
    ROAD_ONLY_V1,
    ROLE_GRANT_HISTORY_V1,
    ROLE_RIGHTS_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_FEATURE_FLAGS_V1,
    TENANT_RECORD_FILES_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_SECRET_ROWS_V1,
    TENANT_SETTINGS_V1,
    TREE_GUARD_V1,
    binding_for,
    prerequisite,
    validate_prerequisites,
)


class PrerequisiteNotSatisfiedError(RuntimeError):
    """A declared prerequisite is not actually present in this database."""


# ── tenant_scope_catalog.v1 ─────────────────────────────────────────────────

# The exact kernel Tenant/TenantDomain contract a provider must supply, in the
# form the inspector reports it. Ported from ERP's `20260813_tenant_projection`,
# which proved these checks against a real production-shaped catalogue before
# adopting it (hard rule 22: extract the qualifying product implementation).
#
# Tuple is (type, nullable, length, timezone, needs_server_default).
_ColumnContract = tuple[
    type[sa.types.TypeEngine[Any]], bool, int | None, bool | None, bool
]

_TENANT_COLUMNS: Final[dict[str, _ColumnContract]] = {
    "id": (sa.Uuid, False, None, None, False),
    "slug": (sa.String, False, 63, None, False),
    "name": (sa.String, False, 120, None, False),
    "is_active": (sa.Boolean, False, None, None, True),
    "suspended_at": (sa.DateTime, True, None, True, False),
    "deleted_at": (sa.DateTime, True, None, True, False),
    "created_at": (sa.DateTime, False, None, True, True),
    "updated_at": (sa.DateTime, False, None, True, True),
}

_TENANT_DOMAIN_COLUMNS: Final[dict[str, _ColumnContract]] = {
    "id": (sa.Uuid, False, None, None, False),
    "tenant_id": (sa.Uuid, False, None, None, False),
    "domain": (sa.String, False, 253, None, False),
    "verified_at": (sa.DateTime, True, None, True, False),
    "created_at": (sa.DateTime, False, None, True, True),
    "updated_at": (sa.DateTime, False, None, True, True),
}

# The semantic markers `app_current_tenant_id()` must carry. Checked against the
# real function definition rather than its mere existence, because a function of
# the right name that reads a different GUC — or is VOLATILE, or raises on a
# malformed value instead of returning NULL — silently changes what every RLS
# policy in every composed module evaluates to.
_TENANT_FUNCTION_MARKERS: Final[tuple[str, ...]] = (
    "returns uuid",
    "stable",
    "current_setting('app.current_tenant', true)",
    "invalid_text_representation",
)


def _fail(prerequisite_name: str, detail: str) -> NoReturn:
    """Refuse, naming the binding at fault. Never returns — annotated `NoReturn`
    so a caller may read a row it has just proven present without a redundant
    narrowing branch that no test could ever reach."""
    binding = binding_for(prerequisite_name)
    raise PrerequisiteNotSatisfiedError(
        f"{prerequisite_name} is bound to {binding.provider_revision!r} "
        f"(owner {binding.provider_owner!r}) but that provider did not supply "
        f"it: {detail}. A binding is a claim about the database, so it is "
        "checked against the database — fix the provider revision, or bind a "
        "provider that truthfully supplies the effect."
    )


def _fills_itself(column: Mapping[str, Any]) -> bool:
    """A row written without this column gets a value of the database's own."""
    return (
        column.get("default") is not None
        or column.get("identity") is not None
        or column.get("computed") is not None
    )


def _assert_columns(
    bind: Connection,
    name: str,
    table: str,
    contracts: dict[str, _ColumnContract],
) -> None:
    """Prove one table has the columns of `contracts` as they say, or fail `name`.

    A column more is no fault (D-2580): the owner's later step may add one, and
    the requiring step runs before or after it. It must leave the promise whole:
    who writes by the promise doesn't know it, so it may be empty or fills
    itself. The columns of the promise are held to their type, length, emptiness
    and default as before.

    `name` is a parameter rather than a constant because three prerequisites now
    describe table shapes, and a shared helper that hard-codes one of them
    reports the wrong binding — which sends a reviewer to a provider that is
    not the one at fault.

    The per-column loop variable is `column_name`, not `name`. It was `name`
    until `outbox_relay.v1` needed a column-shape refusal proof: the loop
    shadowed the prerequisite argument, so every per-column `_fail` passed a
    COLUMN name where a prerequisite name belongs and `binding_for` rejected it
    as malformed. The refusal a reader got was
    `InvalidPrerequisiteNameError: prerequisite 'leased_at' must match ...`
    instead of the shape mismatch — right that something is wrong, useless about
    what. Only the whole-set branch above was ever exercised, so nothing caught
    it; `platform-retry-clock-undefaulted` in
    `tests/test_outbox_relay_prerequisite.py` now drives this loop."""
    inspector = sa.inspect(bind)
    columns = {
        column["name"]: column
        for column in inspector.get_columns(table, schema=HOST_SCHEMA)
    }
    missing = sorted(set(contracts) - set(columns))
    extra = sorted(
        added
        for added in set(columns) - set(contracts)
        if not columns[added]["nullable"] and not _fills_itself(columns[added])
    )
    if missing or extra:
        _fail(
            name,
            f"{HOST_SCHEMA}.{table} columns differ (missing={missing}, "
            f"unexpected={extra})",
        )
    for column_name, (
        expected,
        nullable,
        length,
        timezone,
        needs_default,
    ) in contracts.items():
        column = columns[column_name]
        actual = column["type"]
        if not isinstance(actual, expected):
            _fail(
                name,
                f"{HOST_SCHEMA}.{table}.{column_name} is {actual!s}, expected "
                f"{expected.__name__}",
            )
        if bool(column["nullable"]) is not nullable:
            _fail(
                name,
                f"{HOST_SCHEMA}.{table}.{column_name} "
                f"nullable={column['nullable']!r}, expected {nullable!r}",
            )
        if length is not None and getattr(actual, "length", None) != length:
            _fail(
                name,
                f"{HOST_SCHEMA}.{table}.{column_name} length="
                f"{getattr(actual, 'length', None)!r}, expected {length}",
            )
        if (
            timezone is not None
            and bool(getattr(actual, "timezone", False)) is not timezone
        ):
            _fail(
                name,
                f"{HOST_SCHEMA}.{table}.{column_name} timezone="
                f"{getattr(actual, 'timezone', None)!r}, expected {timezone!r}",
            )
        if needs_default and column.get("default") is None:
            _fail(
                name,
                f"{HOST_SCHEMA}.{table}.{column_name} has no server default",
            )


def verify_tenant_scope_catalog(bind: Connection) -> None:
    """Prove `public.tenants` + `app_current_tenant_id()` really exist here."""
    name = TENANT_SCOPE_CATALOG_V1.name
    inspector = sa.inspect(bind)

    for table in ("tenants", "tenant_domains"):
        if not inspector.has_table(table, schema=HOST_SCHEMA):
            _fail(name, f"{HOST_SCHEMA}.{table} does not exist")

    _assert_columns(bind, name, "tenants", _TENANT_COLUMNS)
    _assert_columns(bind, name, "tenant_domains", _TENANT_DOMAIN_COLUMNS)

    for table in ("tenants", "tenant_domains"):
        pk = tuple(
            inspector.get_pk_constraint(table, schema=HOST_SCHEMA).get(
                "constrained_columns"
            )
            or ()
        )
        if pk != ("id",):
            _fail(
                name, f"{HOST_SCHEMA}.{table} primary key is {pk!r}, expected ('id',)"
            )

    uniques = {
        tuple(c.get("column_names") or ())
        for c in inspector.get_unique_constraints("tenants", schema=HOST_SCHEMA)
    }
    if ("slug",) not in uniques:
        _fail(name, f"{HOST_SCHEMA}.tenants.slug is not unique")

    indexes = {
        tuple(i.get("column_names") or ())
        for i in inspector.get_indexes("tenant_domains", schema=HOST_SCHEMA)
    }
    if ("tenant_id",) not in indexes:
        _fail(name, f"{HOST_SCHEMA}.tenant_domains.tenant_id is not indexed")

    cascading = [
        fk
        for fk in inspector.get_foreign_keys("tenant_domains", schema=HOST_SCHEMA)
        if fk.get("constrained_columns") == ["tenant_id"]
        and fk.get("referred_table") == "tenants"
        and fk.get("referred_columns") == ["id"]
        and str((fk.get("options") or {}).get("ondelete", "")).upper() == "CASCADE"
    ]
    if len(cascading) != 1:
        _fail(
            name,
            f"{HOST_SCHEMA}.tenant_domains.tenant_id must reference tenants.id "
            "ON DELETE CASCADE exactly once",
        )

    if bind.dialect.name != "postgresql":
        return

    definition = bind.scalar(
        sa.text("SELECT pg_get_functiondef(to_regprocedure(:signature))"),
        {"signature": f"{HOST_SCHEMA}.app_current_tenant_id()"},
    )
    if definition is None:
        _fail(name, f"{HOST_SCHEMA}.app_current_tenant_id() does not exist")
    # Kernel 0037 schema-qualifies the body (`pg_catalog.current_setting(...)`,
    # `::pg_catalog.uuid`); the semantic markers are the same either way.
    normalized = " ".join(str(definition).lower().split()).replace("pg_catalog.", "")
    absent = [marker for marker in _TENANT_FUNCTION_MARKERS if marker not in normalized]
    if absent:
        _fail(
            name,
            f"{HOST_SCHEMA}.app_current_tenant_id() has incompatible semantics "
            f"(missing {absent!r})",
        )

    # The catalogue is platform-level. RLS on it would filter the very rows a
    # module's tenant FK must resolve against, so a provider that "helpfully"
    # protects it has not supplied this prerequisite.
    rls = bind.execute(
        sa.text(
            "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class "
            "WHERE oid IN (CAST(:tenants AS regclass), CAST(:domains AS regclass))"
        ),
        {
            "tenants": f"{HOST_SCHEMA}.tenants",
            "domains": f"{HOST_SCHEMA}.tenant_domains",
        },
    ).all()
    if len(rls) != 2 or any(row[1] or row[2] for row in rls):
        _fail(name, "the tenant catalogue must not carry RLS")


# ── party_person_catalog.v1 ─────────────────────────────────────────────────

_PARTY_PERSON_REQUIRED_COLUMNS: Final[dict[str, dict[str, _ColumnContract]]] = {
    "parties": {
        "id": (sa.Uuid, False, None, None, False),
        "tenant_id": (sa.Uuid, False, None, None, False),
        "party_type": (sa.String, False, 20, None, False),
        "display_name": (sa.String, False, 200, None, False),
        "is_active": (sa.Boolean, False, None, None, True),
    },
    "party_persons": {
        "party_id": (sa.Uuid, False, None, None, False),
        "first_name": (sa.String, False, 100, None, False),
        "last_name": (sa.String, False, 100, None, False),
    },
}


def _assert_required_columns(
    bind: Connection,
    prerequisite_name: str,
    table: str,
    contracts: dict[str, _ColumnContract],
) -> None:
    """Prove a minimal reusable surface without forbidding provider additions."""
    inspector = sa.inspect(bind)
    columns = {
        column["name"]: column
        for column in inspector.get_columns(table, schema=HOST_SCHEMA)
    }
    missing = sorted(set(contracts) - set(columns))
    if missing:
        _fail(
            prerequisite_name,
            f"{HOST_SCHEMA}.{table} is missing required columns {missing!r}",
        )
    for column_name, (
        expected,
        nullable,
        length,
        timezone,
        needs_default,
    ) in contracts.items():
        column = columns[column_name]
        actual = column["type"]
        if not isinstance(actual, expected):
            _fail(
                prerequisite_name,
                f"{HOST_SCHEMA}.{table}.{column_name} is {actual!s}, expected "
                f"{expected.__name__}",
            )
        if bool(column["nullable"]) is not nullable:
            _fail(
                prerequisite_name,
                f"{HOST_SCHEMA}.{table}.{column_name} nullable="
                f"{column['nullable']!r}, expected {nullable!r}",
            )
        if length is not None and getattr(actual, "length", None) != length:
            _fail(
                prerequisite_name,
                f"{HOST_SCHEMA}.{table}.{column_name} length="
                f"{getattr(actual, 'length', None)!r}, expected {length}",
            )
        if (
            timezone is not None
            and bool(getattr(actual, "timezone", False)) is not timezone
        ):
            _fail(
                prerequisite_name,
                f"{HOST_SCHEMA}.{table}.{column_name} timezone="
                f"{getattr(actual, 'timezone', None)!r}, expected {timezone!r}",
            )
        if needs_default and column.get("default") is None:
            _fail(
                prerequisite_name,
                f"{HOST_SCHEMA}.{table}.{column_name} has no server default",
            )


def verify_party_person_catalog(bind: Connection) -> None:
    """Prove the narrow person identity surface consumed by dotmac-people."""
    name = PARTY_PERSON_CATALOG_V1.name
    inspector = sa.inspect(bind)
    for table, columns in _PARTY_PERSON_REQUIRED_COLUMNS.items():
        if not inspector.has_table(table, schema=HOST_SCHEMA):
            _fail(name, f"{HOST_SCHEMA}.{table} does not exist")
        _assert_required_columns(bind, name, table, columns)

    parties_pk = tuple(
        inspector.get_pk_constraint("parties", schema=HOST_SCHEMA).get(
            "constrained_columns"
        )
        or ()
    )
    persons_pk = tuple(
        inspector.get_pk_constraint("party_persons", schema=HOST_SCHEMA).get(
            "constrained_columns"
        )
        or ()
    )
    if parties_pk != ("id",):
        _fail(name, f"public.parties primary key is {parties_pk!r}, expected ('id',)")
    if persons_pk != ("party_id",):
        _fail(
            name,
            "public.party_persons primary key is "
            f"{persons_pk!r}, expected ('party_id',)",
        )

    party_uniques = {
        tuple(constraint.get("column_names") or ())
        for constraint in inspector.get_unique_constraints(
            "parties", schema=HOST_SCHEMA
        )
    }
    if ("tenant_id", "id") not in party_uniques:
        _fail(name, "public.parties lacks unique (tenant_id, id)")

    person_fks = inspector.get_foreign_keys("party_persons", schema=HOST_SCHEMA)
    cascading = [
        fk
        for fk in person_fks
        if fk.get("constrained_columns") == ["party_id"]
        and fk.get("referred_schema") in (None, HOST_SCHEMA)
        and fk.get("referred_table") == "parties"
        and fk.get("referred_columns") == ["id"]
        and str((fk.get("options") or {}).get("ondelete", "")).upper() == "CASCADE"
    ]
    if len(cascading) != 1:
        _fail(
            name,
            "public.party_persons.party_id must reference public.parties.id "
            "ON DELETE CASCADE exactly once",
        )

    checks = " ".join(
        str(constraint.get("sqltext", "")).lower()
        for constraint in inspector.get_check_constraints("parties", schema=HOST_SCHEMA)
    )
    if "party_type" not in checks or "person" not in checks:
        _fail(name, "public.parties does not constrain party_type to admit person")

    if bind.dialect.name != "postgresql":
        return

    for table in ("parties", "party_persons"):
        enabled, forced = bind.execute(
            sa.text(
                "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
                "WHERE oid = CAST(:table_name AS regclass)"
            ),
            {"table_name": f"{HOST_SCHEMA}.{table}"},
        ).one()
        if not bool(enabled) or not bool(forced):
            _fail(
                name,
                f"public.{table} must have row-level security ENABLEd and FORCEd",
            )
        policies = bind.execute(
            sa.text(
                "SELECT qual, with_check FROM pg_policies "
                "WHERE schemaname = :schema AND tablename = :table"
            ),
            {"schema": HOST_SCHEMA, "table": table},
        ).all()
        normalized = " ".join(
            " ".join(f"{qual or ''} {check or ''}".lower().split())
            for qual, check in policies
        )
        if "app_current_tenant_id" not in normalized:
            _fail(
                name,
                f"public.{table} has no policy tied to app_current_tenant_id()",
            )
        may_select = bind.scalar(
            sa.text(
                "SELECT has_table_privilege("
                "'app_user', CAST(:table_name AS text), 'SELECT')"
            ),
            {"table_name": f"{HOST_SCHEMA}.{table}"},
        )
        if not bool(may_select):
            _fail(name, f"app_user cannot SELECT public.{table}")


# ── module_database_roles.v1 ────────────────────────────────────────────────

#: The exact attribute pair each role must have: `(rolbypassrls, rolsuper)`.
#:
#: `app_admin` bypasses RLS because offline/migration work has to see every
#: tenant's rows, and one that cannot turns maintenance into silent zero-row
#: success. It is NOT a superuser: kernel `0001` creates it `LOGIN BYPASSRLS`,
#: and accepting a superuser here would certify a cluster-wide identity — DDL on
#: any database, role creation, `COPY PROGRAM` — to satisfy a requirement that
#: is only ever about reading past RLS.
#:
#: The two ONLINE roles must have neither. They carry request traffic, and a
#: request that bypasses RLS defeats every composed module's tenant isolation at
#: once. Superuser is checked as well as the flag because **a superuser bypasses
#: RLS regardless of `rolbypassrls`** — reading only the flag would certify
#: `app_user SUPERUSER NOBYPASSRLS` as isolated.
_ROLE_CONTRACT: Final[dict[str, tuple[bool, bool]]] = {
    "app_admin": (True, False),
    "app_user": (False, False),
    "platform_api": (False, False),
}
_REQUIRED_ROLES: Final[tuple[str, ...]] = tuple(_ROLE_CONTRACT)


def role_violations(observed: Mapping[str, tuple[bool, bool]]) -> list[str]:
    """Decide role posture from observed `(rolbypassrls, rolsuper)` pairs.

    Split out from the query — like `migrations.catalog`'s builder/decision
    split — so every attribute combination is exercisable without a database.
    """
    problems: list[str] = []
    missing = sorted(set(_ROLE_CONTRACT) - set(observed))
    if missing:
        problems.append(
            f"database role(s) {missing} do not exist. A module never creates a "
            "role — creating one needs privileges a module migration must not "
            "assume, and a module that invents roles is a second authority over "
            "cluster access"
        )
    for role, (want_bypass, want_super) in _ROLE_CONTRACT.items():
        if role not in observed:
            continue
        bypasses, superuser = observed[role]
        if superuser is not want_super:
            problems.append(
                f"role {role!r} must have rolsuper={want_super}. A superuser "
                "bypasses row-level security whether or not rolbypassrls is set, "
                "and carries cluster-wide authority no module needs"
                if want_super is False
                else f"role {role!r} must have rolsuper={want_super}"
            )
        if bypasses is not want_bypass:
            problems.append(
                f"role {role!r} must have rolbypassrls={want_bypass}: "
                + (
                    "offline and migration work would otherwise read zero rows"
                    if want_bypass
                    else "an online role that bypasses RLS defeats every "
                    "composed module's tenant isolation"
                )
            )
    return problems


def verify_module_database_roles(bind: Connection) -> None:
    """Prove the three grantable roles exist, with the right RLS posture.

    `rolsuper` is checked as well as `rolbypassrls`, because **a superuser
    bypasses RLS regardless of that flag.** An earlier draft read only
    `rolbypassrls`, so `app_user SUPERUSER NOBYPASSRLS` satisfied the
    prerequisite while silently defeating tenant isolation for every module in
    the deployment. This mirrors the existing live-catalog invariant
    (`tests/test_rls_catalog.py`), which already requires both false.
    """
    name = MODULE_DATABASE_ROLES_V1.name
    if bind.dialect.name != "postgresql":
        return

    rows = bind.execute(
        sa.text(
            "SELECT rolname, rolbypassrls, rolsuper FROM pg_roles "
            "WHERE rolname = ANY(:names)"
        ),
        {"names": list(_REQUIRED_ROLES)},
    ).all()
    observed = {str(row[0]): (bool(row[1]), bool(row[2])) for row in rows}

    problems = role_violations(observed)
    if problems:
        _fail(name, "; ".join(problems))


# ── idempotency_ledger.v1 ───────────────────────────────────────────────────

# The at-most-once ledger's shape, in the form the inspector reports it. This
# is a RUNTIME prerequisite, unlike the two above: nothing in a requiring
# lineage's DDL touches these tables, so a module that omitted the declaration
# migrated cleanly and then died on the first guarded call — `UndefinedTable`
# from `execute_once`, in the adopter's application, not in its deploy.
#
# `fingerprint` is checked as its OWN nullable column because the defect
# ADR-0014 § 3 exists to prevent is a provider that supplies a table of this
# name with one overloaded reference column (Sub's `ref_id`, meaning a
# fingerprint in two services and a result id in five others). Such a table
# satisfies "has the right name" and silently breaks replay.
_LEDGER_COLUMNS: Final[dict[str, _ColumnContract]] = {
    "id": (sa.Uuid, False, None, None, False),
    "scope": (sa.String, False, 120, None, False),
    "key": (sa.String, False, 200, None, False),
    "fingerprint": (sa.String, True, 64, None, False),
    "operation": (sa.String, False, 120, None, False),
    "status": (sa.String, False, 20, None, False),
    "result": (sa.JSON, False, None, None, True),
    "correlation_id": (sa.String, True, 200, None, False),
    "expires_at": (sa.DateTime, True, None, True, False),
    "created_at": (sa.DateTime, False, None, True, True),
    "updated_at": (sa.DateTime, False, None, True, True),
}

_TENANT_LEDGER_COLUMNS: Final[dict[str, _ColumnContract]] = {
    "tenant_id": (sa.Uuid, False, None, None, False),
    **_LEDGER_COLUMNS,
}

#: table -> (required unique key, RLS required?)
_LEDGER_CONTRACT: Final[dict[str, tuple[tuple[str, ...], bool]]] = {
    "idempotency_records": (("tenant_id", "scope", "key"), True),
    "platform_idempotency_records": (("scope", "key"), False),
}


def verify_idempotency_ledger(bind: Connection) -> None:
    """Prove both at-most-once ledgers exist here, with their plane posture.

    The unique key is the load-bearing check: `execute_once` reserves nothing
    ahead of the effect (ADR-0014 § 5), so a second concurrent attempt is
    stopped by the constraint or it is not stopped at all. A table of the right
    name with the key missing — or widened by a sixth column — turns
    at-most-once into at-least-once without any error at any layer.
    """
    name = IDEMPOTENCY_LEDGER_V1.name
    inspector = sa.inspect(bind)

    for table, (unique_key, _) in _LEDGER_CONTRACT.items():
        if not inspector.has_table(table, schema=HOST_SCHEMA):
            _fail(name, f"{HOST_SCHEMA}.{table} does not exist")

        contracts = (
            _TENANT_LEDGER_COLUMNS if "tenant_id" in unique_key else _LEDGER_COLUMNS
        )
        _assert_columns(bind, name, table, contracts)

        uniques = {
            tuple(c.get("column_names") or ())
            for c in inspector.get_unique_constraints(table, schema=HOST_SCHEMA)
        }
        if unique_key not in uniques:
            _fail(
                name,
                f"{HOST_SCHEMA}.{table} has no unique constraint on "
                f"{unique_key!r} (found {sorted(uniques)!r}) — without it a "
                "concurrent second attempt executes the effect twice",
            )

        indexed = {
            tuple(i.get("column_names") or ())
            for i in inspector.get_indexes(table, schema=HOST_SCHEMA)
        }
        if ("expires_at",) not in indexed:
            _fail(
                name,
                f"{HOST_SCHEMA}.{table} has no index on ('expires_at',) — "
                "retention (`purge_expired`) would scan the whole ledger",
            )

    if bind.dialect.name != "postgresql":
        return

    for table, (_, needs_rls) in _LEDGER_CONTRACT.items():
        row = bind.execute(
            sa.text(
                "SELECT relrowsecurity, relforcerowsecurity FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = :schema AND c.relname = :table"
            ),
            {"schema": HOST_SCHEMA, "table": table},
        ).one()
        enabled, forced = bool(row[0]), bool(row[1])
        if needs_rls and not (enabled and forced):
            _fail(
                name,
                f"{HOST_SCHEMA}.{table} must have FORCEd row-level security "
                f"(enabled={enabled}, forced={forced}). Every guarded call in "
                "every composed module writes here, so a ledger without it "
                "leaks one tenant's keys and results to another",
            )
        if not needs_rls and (enabled or forced):
            _fail(
                name,
                f"{HOST_SCHEMA}.{table} is the platform plane and must carry no "
                f"RLS (enabled={enabled}, forced={forced}); its isolation is "
                "the revoked grant, and a policy here evaluates "
                "app_current_tenant_id() where there is no tenant",
            )


# ── platform_audit_log.v1 ──────────────────────────────────────────────────

_PLATFORM_AUDIT_COLUMNS: Final[dict[str, _ColumnContract]] = {
    "id": (sa.Uuid, False, None, None, False),
    "actor_admin_id": (sa.Uuid, True, None, None, False),
    "action": (sa.String, False, 120, None, False),
    "entity_type": (sa.String, False, 120, None, False),
    "entity_id": (sa.String, True, 120, None, False),
    "details": (sa.JSON, False, None, None, True),
    "created_at": (sa.DateTime, False, None, True, True),
}

_TABLE_PRIVILEGE: Final[sa.TextClause] = sa.text(
    "SELECT has_table_privilege(CAST(:role AS name), "
    "CAST(:table AS text), CAST(:privilege AS text))"
)
_COLUMN_PRIVILEGE: Final[sa.TextClause] = sa.text(
    "SELECT has_any_column_privilege(CAST(:role AS name), "
    "CAST(:table AS text), CAST(:privilege AS text))"
)


def _has_table_privilege(
    bind: Connection, role: str, table: str, privilege: str
) -> bool:
    return bool(
        bind.execute(
            _TABLE_PRIVILEGE,
            {"role": role, "table": table, "privilege": privilege},
        ).scalar_one()
    )


def _has_column_privilege(
    bind: Connection, role: str, table: str, privilege: str
) -> bool:
    return bool(
        bind.execute(
            _COLUMN_PRIVILEGE,
            {"role": role, "table": table, "privilege": privilege},
        ).scalar_one()
    )


def verify_platform_audit_log(bind: Connection) -> None:
    """Prove the platform audit writer reaches append-only isolated storage."""
    name = PLATFORM_AUDIT_LOG_V1.name
    table = "platform_audit_events"
    qualified = f"{HOST_SCHEMA}.{table}"
    inspector = sa.inspect(bind)

    if not inspector.has_table(table, schema=HOST_SCHEMA):
        _fail(name, f"{qualified} does not exist")
    _assert_columns(bind, name, table, _PLATFORM_AUDIT_COLUMNS)

    columns = {
        column["name"]: column
        for column in inspector.get_columns(table, schema=HOST_SCHEMA)
    }
    details_default = "".join(str(columns["details"].get("default", "")).split())
    if details_default.lower() not in {"'{}'::json", "'{}'::jsonb"}:
        _fail(
            name,
            f"{qualified}.details must default to an empty JSON object "
            f"(found {columns['details'].get('default')!r})",
        )
    created_at_default = "".join(
        str(columns["created_at"].get("default", "")).split()
    ).lower()
    if created_at_default not in {
        "now()",
        "current_timestamp",
        "transaction_timestamp()",
    }:
        _fail(
            name,
            f"{qualified}.created_at must default to the current transaction "
            f"timestamp (found {columns['created_at'].get('default')!r})",
        )

    primary_key = tuple(
        inspector.get_pk_constraint(table, schema=HOST_SCHEMA).get(
            "constrained_columns"
        )
        or ()
    )
    if primary_key != ("id",):
        _fail(
            name,
            f"{qualified} needs a primary key on ('id',) (found {primary_key!r})",
        )

    foreign_keys = inspector.get_foreign_keys(table, schema=HOST_SCHEMA)
    actor_fk = next(
        (
            fk
            for fk in foreign_keys
            if tuple(fk.get("constrained_columns") or ()) == ("actor_admin_id",)
        ),
        None,
    )
    actor_fk_ok = bool(
        actor_fk
        and actor_fk.get("referred_schema") == HOST_SCHEMA
        and actor_fk.get("referred_table") == "platform_admins"
        and tuple(actor_fk.get("referred_columns") or ()) == ("id",)
        and str((actor_fk.get("options") or {}).get("ondelete", "")).upper()
        == "SET NULL"
    )
    if not actor_fk_ok:
        _fail(
            name,
            f"{qualified} needs a foreign key from ('actor_admin_id',) to "
            "public.platform_admins ('id',) ON DELETE SET NULL",
        )

    actor_indexes = [
        index
        for index in inspector.get_indexes(table, schema=HOST_SCHEMA)
        if tuple(index.get("column_names") or ()) == ("actor_admin_id",)
    ]
    usable_actor_index = next(
        (
            index
            for index in actor_indexes
            if not bool(index.get("unique"))
            and not bool((index.get("dialect_options") or {}).get("postgresql_where"))
        ),
        None,
    )
    if usable_actor_index is None:
        _fail(
            name,
            f"{qualified} needs a non-unique, non-partial index on "
            "('actor_admin_id',)",
        )

    if bind.dialect.name != "postgresql":
        return

    rls = bind.execute(
        sa.text(
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :schema AND c.relname = :table"
        ),
        {"schema": HOST_SCHEMA, "table": table},
    ).one()
    if bool(rls[0]) or bool(rls[1]):
        _fail(
            name,
            f"{qualified} is the platform plane and must carry no row-level "
            f"security (enabled={bool(rls[0])}, forced={bool(rls[1])})",
        )

    if bool(
        bind.execute(
            _ANY_TABLE_PRIVILEGE,
            {"role": DEFAULT_APP_ROLE, "table": qualified},
        ).scalar_one()
    ):
        _fail(
            name,
            f"{DEFAULT_APP_ROLE} holds a table or column privilege on "
            f"{qualified}; the tenant role must not reach the platform log",
        )

    for privilege in ("SELECT", "INSERT"):
        if not _has_table_privilege(bind, "platform_api", qualified, privilege):
            _fail(
                name,
                f"platform_api needs table-level {privilege} on {qualified}; "
                "a partial column grant is not a usable audit writer contract",
            )

    for privilege in ("UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"):
        if _has_table_privilege(bind, "platform_api", qualified, privilege):
            _fail(
                name,
                f"platform_api must not hold {privilege} on {qualified}; "
                "online audit history is append-only",
            )
        if privilege in {"UPDATE", "REFERENCES"} and _has_column_privilege(
            bind, "platform_api", qualified, privilege
        ):
            _fail(
                name,
                f"platform_api must not hold column-level {privilege} on "
                f"{qualified}; a column grant is still an audit-history "
                "mutation path",
            )


def _tenant_helper_oid(bind: Connection, name: str) -> int:
    """Prove `public.app_current_tenant_id()` is the kernel's and return it."""
    # Catalogue-only proof: executing this helper or setting its GUC here would
    # mutate caller state or borrow an outcome from a hostile function body.
    helper = bind.execute(
        sa.text(
            "SELECT p.prosrc, l.lanname, p.prorettype = 'pg_catalog.uuid'::pg_catalog.regtype, "
            "p.proretset, p.prokind, p.provolatile, p.prosecdef, p.proconfig, p.oid "
            "FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_language l ON l.oid = p.prolang "
            "WHERE p.oid = pg_catalog.to_regprocedure(:signature)"
        ),
        {"signature": f"{HOST_SCHEMA}.app_current_tenant_id()"},
    ).one_or_none()
    if (
        helper is None
        or not _tenant_audit_function_body_matches(helper[0])
        or helper[1] != "plpgsql"
        or not helper[2]
        or helper[3]
        or helper[4] != "f"
        or helper[5] != "s"
        or helper[6]
        or not _tenant_function_settings_match(helper[0], helper[7])
    ):
        _fail(
            name,
            "public.app_current_tenant_id() must use the accepted Kernel body "
            "as a scalar UUID, plpgsql, STABLE, SECURITY INVOKER function "
            "with no function-local settings (0001 or 0037 body); equivalent "
            "alternative providers require a separately reviewed proof",
        )
    return helper[8]


def _assert_policy_dependencies(
    bind: Connection, name: str, qualified: str, helper_oid: int
) -> None:
    # pg_policies deparses according to the caller's search_path. An alternate
    # visible schema's same-name helper can print identically to the public one;
    # prove the policy's actual function dependency, not its displayed spelling.
    function_dependencies = set(
        bind.execute(
            sa.text(
                "SELECT d.refobjid FROM pg_catalog.pg_depend d "
                "JOIN pg_catalog.pg_policy p ON p.oid = d.objid "
                "WHERE d.classid = 'pg_catalog.pg_policy'::pg_catalog.regclass "
                "AND d.refclassid = 'pg_catalog.pg_proc'::pg_catalog.regclass "
                "AND p.polrelid = CAST(:table AS regclass)"
            ),
            {"table": qualified},
        ).scalars()
    )
    if function_dependencies != {helper_oid}:
        _fail(
            name,
            f"{qualified} policy must depend on the validated public tenant helper "
            "and no other function",
        )
    # Builtin objects can be pinned and therefore omitted from pg_depend.
    # Empty operator dependencies are canonical; any recorded dependency must
    # identify the real pg_catalog UUID equality operator, never a visible
    # same-spelling user operator that could implement an always-true predicate.
    uuid_equality_oid = bind.execute(
        sa.text(
            "SELECT o.oid FROM pg_catalog.pg_operator o "
            "JOIN pg_catalog.pg_namespace n ON n.oid = o.oprnamespace "
            "WHERE n.nspname = 'pg_catalog' AND o.oprname = '=' "
            "AND o.oprleft = 'pg_catalog.uuid'::pg_catalog.regtype "
            "AND o.oprright = 'pg_catalog.uuid'::pg_catalog.regtype"
        )
    ).scalar_one()
    operator_dependencies = set(
        bind.execute(
            sa.text(
                "SELECT d.refobjid FROM pg_catalog.pg_depend d "
                "JOIN pg_catalog.pg_policy p ON p.oid = d.objid "
                "WHERE d.classid = 'pg_catalog.pg_policy'::pg_catalog.regclass "
                "AND d.refclassid = 'pg_catalog.pg_operator'::pg_catalog.regclass "
                "AND p.polrelid = CAST(:table AS regclass)"
            ),
            {"table": qualified},
        ).scalars()
    )
    if not operator_dependencies <= {uuid_equality_oid}:
        _fail(
            name,
            f"{qualified} policy must use the pg_catalog UUID equality operator",
        )


def _assert_online_role(bind: Connection, name: str, role: str) -> None:
    posture = bind.execute(
        sa.text(
            "SELECT rolsuper, rolbypassrls FROM pg_catalog.pg_roles WHERE rolname = :role"
        ),
        {"role": role},
    ).one_or_none()
    if posture is None or any(posture):
        _fail(name, f"{role} must be NOSUPERUSER NOBYPASSRLS")
    usage, execute = bind.execute(
        sa.text(
            "SELECT has_schema_privilege(CAST(:role AS name), 'public', 'USAGE'), "
            "has_function_privilege(CAST(:role AS name), "
            "'public.app_current_tenant_id()', 'EXECUTE')"
        ),
        {"role": role},
    ).one()
    if not usage or not execute:
        _fail(name, f"{role} needs schema USAGE and tenant-function EXECUTE")


# ── tenant_audit_log.v1 ─────────────────────────────────────────────────────

_TENANT_AUDIT_COLUMNS: Final[dict[str, _ColumnContract]] = {
    "id": (sa.Uuid, False, None, None, False),
    "tenant_id": (sa.Uuid, False, None, None, False),
    "actor_type": (sa.String, True, 32, None, False),
    "actor_id": (sa.String, True, 120, None, False),
    "actor_label": (sa.String, True, 160, None, False),
    "actor_party_id": (sa.Uuid, True, None, None, False),
    "source_application": (sa.String, True, 64, None, False),
    "action": (sa.String, False, 120, None, False),
    "entity_type": (sa.String, False, 160, None, False),
    "entity_id": (sa.String, True, 120, None, False),
    "request_id": (sa.String, True, 120, None, False),
    "status_code": (sa.Integer, True, None, None, False),
    "is_success": (sa.Boolean, True, None, None, False),
    "ip_address": (sa.String, True, 64, None, False),
    "user_agent": (sa.String, True, 255, None, False),
    "details": (JSONB, False, None, None, True),
    "occurred_at": (sa.DateTime, True, None, True, True),
    "created_at": (sa.DateTime, True, None, True, True),
}
_TENANT_AUDIT_INDEXED: Final[tuple[str, ...]] = (
    "tenant_id",
    "actor_type",
    "actor_id",
    "actor_label",
    "actor_party_id",
    "source_application",
    "request_id",
    "occurred_at",
)


# Identity of the sole Kernel provider's body, not a semantic-marker test. Two
# bodies are accepted and nothing else: the 0001 body (a database at 0001..0036)
# and the schema-qualified 0037 body (temp-schema hardening, kernel a112).
# Strip indentation at line boundaries only: quoted literal contents and SQL
# comments must never be collapsed or erased into an apparently safe body.
# Equivalent alternative providers require their own separately reviewed proof.
_TENANT_AUDIT_FUNCTION_BODIES: Final[tuple[tuple[str, ...], ...]] = (
    (
        "BEGIN",
        "RETURN NULLIF(current_setting('app.current_tenant', true), '')::uuid;",
        "EXCEPTION",
        "WHEN invalid_text_representation THEN",
        "RETURN NULL;",
        "END;",
    ),
    (
        "BEGIN",
        "RETURN NULLIF(pg_catalog.current_setting('app.current_tenant', true), '')",
        "::pg_catalog.uuid;",
        "EXCEPTION",
        "WHEN invalid_text_representation THEN",
        "RETURN NULL;",
        "END;",
    ),
)

#: The 0001 body (kept under its old name for the contract tests).
_TENANT_AUDIT_FUNCTION_BODY: Final[tuple[str, ...]] = _TENANT_AUDIT_FUNCTION_BODIES[0]


def _tenant_audit_function_body_matches(body: str) -> bool:
    return (
        tuple(line.strip() for line in body.strip().splitlines())
        in _TENANT_AUDIT_FUNCTION_BODIES
    )


def _tenant_function_settings_match(body: str, proconfig: Sequence[str] | None) -> bool:
    """The tenant helper carries NO function-local settings, for either body.

    A `SET search_path` costs +63% on RLS sequential scans, and is not needed:
    the function has no DECLAREd type and the 0037 body is fully qualified, so
    a temp type planted and warmed by the caller cannot reach it (E-3 probe in
    `tests/test_kernel_definer_pg_temp.py`).
    """
    return proconfig is None


def verify_tenant_audit_log(bind: Connection) -> None:
    """Prove the existing tenant writer's storage and effective append rights.

    Effective privilege observations include PUBLIC and inherited privileges.
    Full role reachability/SET ROLE closure remains the deployment owner's
    responsibility; these observations do not certify that separate boundary.
    """
    name = TENANT_AUDIT_LOG_V1.name
    table = "audit_events"
    qualified = f"{HOST_SCHEMA}.{table}"
    if bind.dialect.name != "postgresql":
        _fail(name, "tenant audit isolation requires PostgreSQL catalogue evidence")
    inspector = sa.inspect(bind)
    if not inspector.has_table(table, schema=HOST_SCHEMA):
        _fail(name, f"{qualified} does not exist")
    _assert_columns(bind, name, table, _TENANT_AUDIT_COLUMNS)
    columns = {
        column["name"]: column
        for column in inspector.get_columns(table, schema=HOST_SCHEMA)
    }
    for column_name, column in columns.items():
        default = "".join(str(column.get("default") or "").split()).lower()
        if column_name == "details":
            if default != "'{}'::jsonb":
                _fail(name, f"{qualified}.details must default to an empty JSON object")
        elif column_name in {"occurred_at", "created_at"}:
            if default not in {"now()", "current_timestamp", "transaction_timestamp()"}:
                _fail(
                    name,
                    f"{qualified}.{column_name} must default to the current transaction timestamp",
                )
        elif column.get("default") is not None:
            _fail(name, f"{qualified}.{column_name} must have no server default")
    if tuple(
        inspector.get_pk_constraint(table, schema=HOST_SCHEMA).get(
            "constrained_columns"
        )
        or ()
    ) != ("id",):
        _fail(name, f"{qualified} needs a primary key on ('id',)")
    foreign_keys = inspector.get_foreign_keys(table, schema=HOST_SCHEMA)
    tenant_fks = [
        fk
        for fk in foreign_keys
        if fk.get("constrained_columns") == ["tenant_id"]
        and fk.get("referred_schema") == HOST_SCHEMA
        and fk.get("referred_table") == "tenants"
        and fk.get("referred_columns") == ["id"]
        and str((fk.get("options") or {}).get("ondelete", "")).upper() == "CASCADE"
    ]
    if len(tenant_fks) != 1:
        _fail(
            name,
            f"{qualified} needs tenant_id foreign key to public.tenants.id ON DELETE CASCADE exactly once",
        )
    if any(
        set(fk.get("constrained_columns") or ())
        & {"actor_type", "actor_id", "actor_party_id", "actor_label"}
        for fk in foreign_keys
    ):
        _fail(name, f"{qualified} must have no actor foreign key")
    # The accepted provider has no checks: accepting one would permit closing
    # the action/entity vocabulary or refusing historical unknown attribution.
    if inspector.get_check_constraints(table, schema=HOST_SCHEMA):
        _fail(
            name,
            f"{qualified} must not constrain the open audit vocabulary or historical rows",
        )
    indexes = inspector.get_indexes(table, schema=HOST_SCHEMA)
    for column_name in _TENANT_AUDIT_INDEXED:
        if not any(
            tuple(index.get("column_names") or ()) == (column_name,)
            and not bool(index.get("unique"))
            and (index.get("dialect_options") or {}).get("postgresql_where") is None
            for index in indexes
        ):
            _fail(
                name,
                f"{qualified} needs a non-unique, non-partial index on {(column_name,)!r}",
            )
    enabled, forced = bind.execute(
        sa.text(
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_catalog.pg_class "
            "WHERE oid = CAST(:table AS regclass)"
        ),
        {"table": qualified},
    ).one()
    if not enabled or not forced:
        _fail(name, f"{qualified} must have row-level security ENABLEd and FORCEd")
    helper_oid = _tenant_helper_oid(bind, name)
    policies = bind.execute(
        sa.text(
            "SELECT permissive, roles, cmd, qual, with_check FROM pg_catalog.pg_policies "
            "WHERE schemaname = :schema AND tablename = :table"
        ),
        {"schema": HOST_SCHEMA, "table": table},
    ).all()
    if len(policies) != 1:
        _fail(name, f"{qualified} needs exactly one tenant-equality policy")
    permissive, roles, command, using, check = policies[0]
    expressions = {
        "tenant_id=app_current_tenant_id",
        "tenant_id=public.app_current_tenant_id",
    }
    normalized = [
        "".join(str(expression or "").lower().split()).replace("(", "").replace(")", "")
        for expression in (using, check)
    ]
    if (
        permissive != "PERMISSIVE"
        or set(roles) != {"public"}
        or command != "ALL"
        or any(expression not in expressions for expression in normalized)
    ):
        _fail(
            name,
            f"{qualified} needs the tenant-equality policy FOR ALL TO PUBLIC with matching USING and WITH CHECK",
        )
    _assert_policy_dependencies(bind, name, qualified, helper_oid)
    for role in (DEFAULT_APP_ROLE, "platform_api"):
        _assert_online_role(bind, name, role)
        for privilege in ("SELECT", "INSERT"):
            if not _has_table_privilege(bind, role, qualified, privilege):
                _fail(name, f"{role} needs table-level {privilege} on {qualified}")
        for privilege in ("UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"):
            if _has_table_privilege(bind, role, qualified, privilege):
                _fail(name, f"{role} must not hold {privilege} on {qualified}")
            if privilege in {"UPDATE", "REFERENCES"} and _has_column_privilege(
                bind, role, qualified, privilege
            ):
                _fail(
                    name,
                    f"{role} must not hold column-level {privilege} on {qualified}",
                )


# ── outbox_relay.v1 ─────────────────────────────────────────────────────────

# The relay's row shape, in the form the inspector reports it. Like the ledger
# above this is a RUNTIME prerequisite: a consuming lineage's DDL touches none
# of it, so an undeclared consumer migrates cleanly and fails on its first
# claim.
#
# Every column here is load-bearing to the relay loop, which is why the whole
# set is pinned rather than the two lease columns alone:
#   leased_by/leased_at — the lease, and the stale-lease reclaim predicate;
#   attempts/available_at/last_error — the retry state the Python policy
#     recomputes on every failure (`messaging.relay.record_failure`);
#   status — where the DEAD-LETTER outcome is recorded. There is deliberately
#     no `dead_lettered` column: `status = 'dead'` IS the dead letter, and the
#     row is retained rather than deleted, so a provider that drops `status` to
#     a boolean has silently discarded the terminal state.
_RELAY_COLUMNS: Final[dict[str, _ColumnContract]] = {
    "id": (sa.Uuid, False, None, None, False),
    "event_type": (sa.String, False, 120, None, False),
    "payload": (sa.JSON, False, None, None, True),
    "status": (sa.String, False, 20, None, False),
    "attempts": (sa.Integer, False, None, None, True),
    "available_at": (sa.DateTime, False, None, True, True),
    "correlation_id": (sa.String, True, 200, None, False),
    "sent_at": (sa.DateTime, True, None, True, False),
    "last_error": (sa.String, True, 500, None, False),
    "leased_by": (sa.String, True, 200, None, False),
    "leased_at": (sa.DateTime, True, None, True, False),
    "created_at": (sa.DateTime, False, None, True, True),
    "updated_at": (sa.DateTime, False, None, True, True),
}

_TENANT_RELAY_COLUMNS: Final[dict[str, _ColumnContract]] = {
    "tenant_id": (sa.Uuid, False, None, None, False),
    **_RELAY_COLUMNS,
}

#: Both claim-path indexes. `(status, available_at)` serves the pending-and-due
#: half of the claim predicate and `(status, leased_at)` the stale-lease reclaim
#: half — the two arms of the single `WHERE` in `claim_outbox_batch`. Missing
#: either turns every poll of a large outbox into a sequential scan under
#: `FOR UPDATE SKIP LOCKED`, which is a production incident rather than a
#: slowdown: the scan holds locks for its whole duration.
_RELAY_INDEXES: Final[tuple[tuple[str, ...], ...]] = (
    ("status", "available_at"),
    ("status", "leased_at"),
)

#: The owner every relay `SECURITY DEFINER` function must have. Named rather
#: than merely "not a superuser": the definer identity IS the privilege the
#: dispatcher borrows, and `module_database_roles.v1` already fixes `app_admin`
#: as the BYPASSRLS migrator fleet-wide. A function reowned to the cluster
#: superuser turns any future defect in its body into cluster compromise.
_DEFINER_OWNER: Final[str] = "app_admin"

#: Every table privilege, plus the column-level forms of the four that have
#: them. `has_table_privilege` cannot see a column grant, so checking it alone
#: would certify `GRANT SELECT (payload) ON outbox_events TO outbox_dispatcher`
#: as EXECUTE-only. Same pairing the live-catalog gate uses on the platform
#: plane, for the same reason.
#
# Both role and table are CAST explicitly. `has_table_privilege` is overloaded
# on (name, text), (name, oid), (oid, text) and (oid, oid); two untyped bind
# parameters make the call ambiguous and PostgreSQL refuses to resolve it, which
# would fail the verifier for a reason that has nothing to do with the database
# under test.
_ANY_TABLE_PRIVILEGE: Final[sa.TextClause] = sa.text(
    """
    SELECT (
        SELECT bool_or(has_table_privilege(
                   CAST(:role AS name), CAST(:table AS text), p))
          FROM unnest(ARRAY['SELECT', 'INSERT', 'UPDATE', 'DELETE',
                            'TRUNCATE', 'REFERENCES', 'TRIGGER']) AS p
    ) OR (
        SELECT bool_or(has_any_column_privilege(
                   CAST(:role AS name), CAST(:table AS text), p))
          FROM unnest(ARRAY['SELECT', 'INSERT', 'UPDATE', 'REFERENCES']) AS p
    )
    """
)

#: `grantee = 0` is PUBLIC in an exploded ACL. `acldefault` matters: a NULL
#: `proacl` is not "nobody has it", it is the built-in default — and the default
#: for a function is `EXECUTE` to PUBLIC. Reading `proacl IS NULL` as safe would
#: certify the single most dangerous state this check exists to refuse.
_FUNCTION_FACTS: Final[sa.TextClause] = sa.text(
    """
    SELECT p.prosecdef,
           p.proconfig,
           pg_get_userbyid(p.proowner) AS owner,
           has_function_privilege(
               CAST(:dispatcher AS name), p.oid, 'EXECUTE') AS dispatcher_may,
           EXISTS (
               SELECT 1
                 FROM aclexplode(COALESCE(
                          p.proacl,
                          acldefault(CAST('f' AS "char"), p.proowner))) a
                WHERE a.grantee = 0 AND a.privilege_type = 'EXECUTE'
           ) AS public_may
      FROM pg_proc p
     WHERE p.oid = to_regprocedure(CAST(:signature AS text))
    """
)


@dataclass(frozen=True, slots=True)
class _RelayPlane:
    """One plane of the relay: its table, its function pair, its dispatcher."""

    table: str
    columns: dict[str, _ColumnContract]
    dispatcher: str
    claim: str
    settle: str
    #: True on the tenant plane, where isolation is a FORCEd policy. False on
    #: the platform plane, where isolation is the revoked `app_user` grant and a
    #: policy would evaluate `app_current_tenant_id()` with no tenant to find.
    policied: bool


_RELAY_PLANES: Final[tuple[_RelayPlane, ...]] = (
    _RelayPlane(
        table="outbox_events",
        columns=_TENANT_RELAY_COLUMNS,
        dispatcher="outbox_dispatcher",
        claim="claim_outbox_batch(text, integer, integer)",
        settle=("settle_outbox_event(uuid, text, text, timestamptz, integer, text)"),
        policied=True,
    ),
    _RelayPlane(
        table="platform_outbox_events",
        columns=_RELAY_COLUMNS,
        dispatcher="platform_outbox_dispatcher",
        claim="claim_platform_outbox_batch(text, integer, integer)",
        settle=(
            "settle_platform_outbox_event"
            "(uuid, text, text, timestamptz, integer, text)"
        ),
        policied=False,
    ),
)

#: The marker a tenant relay policy must carry. Existence of a policy is not
#: enough — `USING (true)` is a policy, and it makes a FORCEd table read as
#: protected while every dispatcher-adjacent session sees every tenant's events.
_RELAY_POLICY_MARKER: Final[str] = "app_current_tenant_id()"


def _search_path_is_pinned(proconfig: Sequence[str] | None) -> bool:
    """Is this function's `search_path` exactly `pg_catalog, pg_temp`?

    Absence is False, deliberately. A `SECURITY DEFINER` function with no
    `search_path` of its own resolves unqualified names through the CALLER's
    path, so any role that can create a schema on that path can shadow a
    function or operator the body uses and have it run as the definer. That is
    a privilege-escalation vector, not a lint, so an unpinned path is refused
    exactly as hard as a missing function.

    The EMPTY path is refused too. PostgreSQL searches the temp schema first
    for relation and type names unless `pg_temp` is listed, even under `''`, so
    `''` leaves a capturable `uuid`/`text` type name capturable. `pg_temp` must
    be present and LAST so `pg_catalog` always wins; any other order or extra
    entry is refused.
    """
    for entry in proconfig or ():
        key, _, value = str(entry).partition("=")
        if key.strip().lower() != "search_path":
            continue
        # Canonical stored form only. PostgreSQL stores `pg_catalog, pg_temp` for
        # unquoted, quoted-identifier and `TO a, b` input alike. A quoted literal
        # (`SET search_path = 'pg_catalog, pg_temp'`) stores ONE bogus schema named
        # 'pg_catalog, pg_temp', so pg_temp is effectively first: hijackable. Do not
        # split, unquote or case-fold.
        return value.strip() == "pg_catalog, pg_temp"
    return False


def _verify_tenant_function_qualified(bind: Connection, name: str) -> None:
    """After 0037 the relay's RLS helper must be the schema-qualified body.

    `tenant_audit_log.v1` accepts the 0001 body forever (it binds at 0029); the
    relay binds at 0037, so it can and must insist on the qualified one.
    """
    row = bind.execute(
        sa.text(
            "SELECT prosrc, proconfig FROM pg_catalog.pg_proc "
            "WHERE oid = pg_catalog.to_regprocedure(:signature)"
        ),
        {"signature": f"{HOST_SCHEMA}.app_current_tenant_id()"},
    ).one_or_none()
    if row is None:
        _fail(name, f"{HOST_SCHEMA}.app_current_tenant_id() does not exist")
    lines = tuple(line.strip() for line in str(row[0]).strip().splitlines())
    if lines != _TENANT_AUDIT_FUNCTION_BODIES[1] or row[1] is not None:
        _fail(
            name,
            f"{HOST_SCHEMA}.app_current_tenant_id() is not the schema-qualified "
            "0037 body with no function-local settings; an unqualified `::uuid` "
            "there is captured by a temp type when a SECURITY DEFINER path "
            "evaluates an RLS policy",
        )


def verify_outbox_relay(bind: Connection) -> None:
    """Prove both relay planes exist here, with their claim path and privileges.

    Checks the whole summary, not the table names. The relay's correctness is
    only half schema: the other half is that a NOBYPASSRLS dispatcher reaches
    cross-tenant rows through two hardened functions and by no other route. A
    provider that supplies the tables and grants the dispatcher `SELECT` has
    satisfied every name in the contract and handed away the entire outbox.
    """
    name = OUTBOX_RELAY_V1.name
    inspector = sa.inspect(bind)

    for plane in _RELAY_PLANES:
        if not inspector.has_table(plane.table, schema=HOST_SCHEMA):
            _fail(name, f"{HOST_SCHEMA}.{plane.table} does not exist")

        _assert_columns(bind, name, plane.table, plane.columns)

        indexed = {
            tuple(index.get("column_names") or ())
            for index in inspector.get_indexes(plane.table, schema=HOST_SCHEMA)
        }
        for required in _RELAY_INDEXES:
            if required not in indexed:
                _fail(
                    name,
                    f"{HOST_SCHEMA}.{plane.table} has no index on {required!r} "
                    f"(found {sorted(indexed)!r}) — the claim predicate scans "
                    "the whole outbox while holding FOR UPDATE locks",
                )

    if bind.dialect.name != "postgresql":
        return

    _verify_tenant_function_qualified(bind, name)
    for plane in _RELAY_PLANES:
        _verify_relay_plane_posture(bind, name, plane)
        _verify_relay_dispatcher(bind, name, plane)
        for signature in (plane.claim, plane.settle):
            _verify_relay_function(bind, name, plane, signature)


def _verify_relay_plane_posture(
    bind: Connection, name: str, plane: _RelayPlane
) -> None:
    """RLS on the tenant plane; a revoked grant, and nothing else, on the peer."""
    row = bind.execute(
        sa.text(
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :schema AND c.relname = :table"
        ),
        {"schema": HOST_SCHEMA, "table": plane.table},
    ).one()
    enabled, forced = bool(row[0]), bool(row[1])

    if not plane.policied:
        if enabled or forced:
            _fail(
                name,
                f"{HOST_SCHEMA}.{plane.table} is the platform plane and must "
                f"carry no row-level security (enabled={enabled}, "
                f"forced={forced}); its isolation is the revoked grant, and a "
                "policy here evaluates app_current_tenant_id() where there is "
                "no tenant",
            )
        held = bind.scalar(
            _ANY_TABLE_PRIVILEGE,
            {"role": DEFAULT_APP_ROLE, "table": f"{HOST_SCHEMA}.{plane.table}"},
        )
        if bool(held):
            _fail(
                name,
                f"{HOST_SCHEMA}.{plane.table} is reachable by "
                f"{DEFAULT_APP_ROLE!r} — on this plane the revoked grant IS the "
                "isolation, so a privilege held there is the whole control "
                "plane exposed to tenant request traffic",
            )
        return

    if not (enabled and forced):
        _fail(
            name,
            f"{HOST_SCHEMA}.{plane.table} must have FORCEd row-level security "
            f"(enabled={enabled}, forced={forced}). The relay claim is "
            "cross-tenant by design, so the table's own policy is the only "
            "thing keeping ordinary request traffic inside one tenant",
        )

    policies = bind.execute(
        sa.text(
            "SELECT policyname, COALESCE(qual, ''), COALESCE(with_check, '') "
            "FROM pg_policies WHERE schemaname = :schema AND tablename = :table"
        ),
        {"schema": HOST_SCHEMA, "table": plane.table},
    ).all()
    if not policies:
        _fail(
            name,
            f"{HOST_SCHEMA}.{plane.table} has FORCEd row-level security and no "
            "policy at all, which denies every row while reading as protected "
            "— the relay's own writes fail and the cause looks like a bug in "
            "the module",
        )
    # Every non-empty expression must carry the marker, checked SEPARATELY per
    # expression. Concatenating `qual` and `with_check` and searching once was
    # the first spelling and it was wrong in the direction that matters:
    # `ALTER POLICY ... USING (true)` leaves `with_check` intact, so the joined
    # string still contained `app_current_tenant_id()` while every SELECT read
    # every tenant's events. A policy is only as tight as its loosest half.
    unkeyed = sorted(
        str(policy[0])
        for policy in policies
        if any(
            str(expression).strip() and _RELAY_POLICY_MARKER not in str(expression)
            for expression in (policy[1], policy[2])
        )
        or not (str(policy[1]).strip() or str(policy[2]).strip())
    )
    if unkeyed:
        _fail(
            name,
            f"{HOST_SCHEMA}.{plane.table} policy/policies {unkeyed!r} do not "
            f"restrict rows by {_RELAY_POLICY_MARKER} — a policy that always "
            "passes is FORCEd row-level security in name only",
        )


def _verify_relay_dispatcher(bind: Connection, name: str, plane: _RelayPlane) -> None:
    """The dispatcher exists, cannot bypass RLS, and touches no table.

    Schema `USAGE` is deliberately NOT checked, and this is an unmonitored
    region rather than an exemption (ADR-0018). Both migrations grant it, so it
    looks like an obvious fifth assertion — but `PUBLIC` holds `USAGE` on
    `public` by default in every supported PostgreSQL, so
    `has_schema_privilege` answers true for the dispatcher whether or not the
    grant was ever made, and revoking it from the role does not change the
    answer. A check no break can falsify proves nothing and reads as though it
    does, which is worse than its absence.
    """
    row = bind.execute(
        sa.text("SELECT rolbypassrls, rolsuper FROM pg_roles WHERE rolname = :role"),
        {"role": plane.dispatcher},
    ).one_or_none()
    if row is None:
        _fail(
            name,
            f"database role {plane.dispatcher!r} does not exist — the relay's "
            "whole privilege boundary is that one least-privilege role, so "
            "without it a deployment drains the outbox as something else",
        )
    bypasses, superuser = bool(row[0]), bool(row[1])
    if bypasses or superuser:
        _fail(
            name,
            f"role {plane.dispatcher!r} has rolbypassrls={bypasses} "
            f"rolsuper={superuser}; both must be false. The dispatcher connects "
            "to drain events and nothing more — a superuser bypasses row-level "
            "security whether or not rolbypassrls is set",
        )
    held = bind.scalar(
        _ANY_TABLE_PRIVILEGE,
        {"role": plane.dispatcher, "table": f"{HOST_SCHEMA}.{plane.table}"},
    )
    if bool(held):
        _fail(
            name,
            f"role {plane.dispatcher!r} holds table or column privilege on "
            f"{HOST_SCHEMA}.{plane.table} — it must reach rows ONLY through the "
            "SECURITY DEFINER claim/settle pair, or the hardening is decorative",
        )


def _verify_relay_function(
    bind: Connection, name: str, plane: _RelayPlane, signature: str
) -> None:
    """One claim/settle function: it exists, and it is safe to run as its owner."""
    qualified = f"{HOST_SCHEMA}.{signature}"
    facts = bind.execute(
        _FUNCTION_FACTS,
        {"dispatcher": plane.dispatcher, "signature": qualified},
    ).one_or_none()
    if facts is None:
        _fail(
            name,
            f"{qualified} does not exist — the relay claims and settles through "
            "this exact signature, and a provider supplying the table alone "
            "leaves every drain raising UndefinedFunction at request time",
        )
    secdef, proconfig, owner, dispatcher_may, public_may = facts

    if not bool(secdef):
        _fail(
            name,
            f"{qualified} is not SECURITY DEFINER — the dispatcher holds no "
            "privilege on the table, so an INVOKER function makes every claim "
            "permission denied while the catalogue still reads correct",
        )
    if not _search_path_is_pinned(proconfig):
        _fail(
            name,
            f"{qualified} is SECURITY DEFINER without "
            f"SET search_path = pg_catalog, pg_temp (proconfig={list(proconfig or ())!r}). "
            "Unpinned, or pinned to '', names then resolve through the CALLER's "
            "path or the temp schema, so anything the caller can "
            "shadow runs with the definer's privilege — this is a "
            "privilege-escalation vector, refused rather than warned about",
        )
    if str(owner) != _DEFINER_OWNER:
        _fail(
            name,
            f"{qualified} is SECURITY DEFINER owned by {str(owner)!r}, expected "
            f"{_DEFINER_OWNER!r} — the owner is the privilege the dispatcher "
            "borrows on every call, so it is part of the contract, not a "
            "deployment detail",
        )
    if not bool(dispatcher_may):
        _fail(
            name,
            f"role {plane.dispatcher!r} cannot EXECUTE {qualified} — it has no "
            "table privilege either, so this plane's relay cannot drain at all",
        )
    if bool(public_may):
        _fail(
            name,
            f"EXECUTE on {qualified} is granted to PUBLIC — every login role in "
            "the cluster can then claim and settle other tenants' events "
            "through a SECURITY DEFINER path that bypasses row-level security",
        )


# ── identity_admin.v1 ───────────────────────────────────────────────────────

_IDENTITY_ADMIN_TABLES: Final[tuple[str, ...]] = (
    "parties",
    "party_persons",
    "party_role_grants",
    "roles",
    "auth_sessions",
)

#: `(table, privilege)` the commands use through the tenant application role.
#: `UPDATE` on `parties` and `party_role_grants` is the row-lock privilege
#: (`SELECT ... FOR UPDATE` needs it), checked as any-column because the locks
#: do not write a column.
_IDENTITY_ADMIN_TABLE_PRIVILEGES: Final[tuple[tuple[str, str], ...]] = (
    ("parties", "SELECT"),
    ("parties", "INSERT"),
    ("party_persons", "SELECT"),
    ("party_persons", "INSERT"),
    ("party_role_grants", "SELECT"),
    ("party_role_grants", "INSERT"),
    ("party_role_grants", "DELETE"),
    ("roles", "SELECT"),
    ("roles", "INSERT"),
    ("auth_sessions", "SELECT"),
)
#: Column-level UPDATE the commands perform: session revocation, the governed
#: `set_party_active`, and `rename_tenant_role`.
_IDENTITY_ADMIN_COLUMN_UPDATES: Final[tuple[tuple[str, str], ...]] = (
    ("auth_sessions", "revoked_at"),
    ("parties", "is_active"),
    ("roles", "name"),
)
_IDENTITY_ADMIN_LOCK_TABLES: Final[tuple[str, ...]] = ("parties", "party_role_grants")


def verify_identity_admin(bind: Connection) -> None:
    """Prove the storage the `identity_admin` commands write, and who may write it.

    Checks the unique indexes the commands rely on for collision and idempotency
    (`uq_parties_tenant_lower_email`, `uq_party_role_grants_member`), FORCEd
    row-level security on every table, and the exact tenant-role privileges. A
    provider that supplies the tables with the right columns but no email
    uniqueness lets two writers create the same login; one that lacks a FORCEd
    policy lets the owner role skip tenant isolation.
    """
    name = IDENTITY_ADMIN_V1.name
    inspector = sa.inspect(bind)
    for table in _IDENTITY_ADMIN_TABLES:
        if not inspector.has_table(table, schema=HOST_SCHEMA):
            _fail(name, f"{HOST_SCHEMA}.{table} does not exist")

    if bind.dialect.name != "postgresql":
        return

    # Read from the PostgreSQL catalogue: an expression index is not reliably
    # reflected by the generic inspector, and the name is the contract.
    email_index = bind.scalar(
        sa.text(
            "SELECT indexdef FROM pg_indexes WHERE schemaname = :schema "
            "AND tablename = 'parties' AND indexname = "
            "'uq_parties_tenant_lower_email'"
        ),
        {"schema": HOST_SCHEMA},
    )
    if (
        email_index is None
        or "UNIQUE" not in str(email_index)
        or "lower(" not in str(email_index)
    ):
        _fail(
            name,
            f"{HOST_SCHEMA}.parties has no unique lower(email) index named "
            "uq_parties_tenant_lower_email — email collisions would not be "
            "refused at the database",
        )

    member_columns = bind.scalar(
        sa.text(
            "SELECT array_agg(a.attname::text ORDER BY a.attname::text) "
            "FROM pg_constraint k "
            "JOIN pg_class c ON c.oid = k.conrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_attribute a ON a.attrelid = k.conrelid "
            "AND a.attnum = ANY (k.conkey) "
            "WHERE n.nspname = :schema AND c.relname = 'party_role_grants' "
            "AND k.contype = 'u' AND k.conname = 'uq_party_role_grants_member'"
        ),
        {"schema": HOST_SCHEMA},
    )
    if list(member_columns or ()) != ["party_id", "role_id", "tenant_id"]:
        _fail(
            name,
            f"{HOST_SCHEMA}.party_role_grants lacks unique constraint "
            "uq_party_role_grants_member over (tenant_id, party_id, role_id)",
        )

    for table in _IDENTITY_ADMIN_TABLES:
        enabled, forced = bind.execute(
            sa.text(
                "SELECT relrowsecurity, relforcerowsecurity FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = :schema AND c.relname = :table"
            ),
            {"schema": HOST_SCHEMA, "table": table},
        ).one()
        if not (bool(enabled) and bool(forced)):
            _fail(
                name,
                f"{HOST_SCHEMA}.{table} must have FORCEd row-level security "
                f"(enabled={bool(enabled)}, forced={bool(forced)})",
            )

    role = bind.execute(
        sa.text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = :r"),
        {"r": DEFAULT_APP_ROLE},
    ).one_or_none()
    if role is None or bool(role[0]) or bool(role[1]):
        _fail(
            name,
            f"role {DEFAULT_APP_ROLE!r} must exist and be NOSUPERUSER and "
            "NOBYPASSRLS — the commands rely on its row-level security",
        )

    for table, privilege in _IDENTITY_ADMIN_TABLE_PRIVILEGES:
        if not bind.scalar(
            sa.text(
                "SELECT has_table_privilege("
                "CAST(:role AS name), CAST(:table AS text), CAST(:priv AS text))"
            ),
            {
                "role": DEFAULT_APP_ROLE,
                "table": f"{HOST_SCHEMA}.{table}",
                "priv": privilege,
            },
        ):
            _fail(
                name,
                f"role {DEFAULT_APP_ROLE!r} lacks {privilege} on "
                f"{HOST_SCHEMA}.{table}",
            )
    for table in _IDENTITY_ADMIN_LOCK_TABLES:
        if not bind.scalar(
            sa.text(
                "SELECT has_any_column_privilege("
                "CAST(:role AS name), CAST(:table AS text), 'UPDATE')"
            ),
            {"role": DEFAULT_APP_ROLE, "table": f"{HOST_SCHEMA}.{table}"},
        ):
            _fail(
                name,
                f"role {DEFAULT_APP_ROLE!r} cannot row-lock "
                f"{HOST_SCHEMA}.{table} (no UPDATE privilege on any column)",
            )
    for table, column in _IDENTITY_ADMIN_COLUMN_UPDATES:
        if not bind.scalar(
            sa.text(
                "SELECT has_column_privilege("
                "CAST(:role AS name), CAST(:table AS text), "
                "CAST(:column AS text), 'UPDATE')"
            ),
            {
                "role": DEFAULT_APP_ROLE,
                "table": f"{HOST_SCHEMA}.{table}",
                "column": column,
            },
        ):
            _fail(
                name,
                f"role {DEFAULT_APP_ROLE!r} cannot UPDATE "
                f"{HOST_SCHEMA}.{table}.{column}",
            )


# ── outbox_typed_claim.v1 ───────────────────────────────────────────────────

_TYPED_CLAIM_SIGNATURE: Final[str] = (
    "claim_outbox_batch_by_type(text, integer, integer, text[])"
)


def _verify_typed_claim(bind: Connection, name: str, signature: str, role: str) -> None:
    if bind.dialect.name != "postgresql":
        return
    qualified = f"{HOST_SCHEMA}.{signature}"
    facts = bind.execute(
        sa.text(
            """
            SELECT p.prosecdef, p.proconfig, pg_get_userbyid(p.proowner),
                   has_function_privilege(
                       CAST(:dispatcher AS name), p.oid, 'EXECUTE'),
                   EXISTS (
                       SELECT 1 FROM aclexplode(COALESCE(
                              p.proacl, acldefault(CAST('f' AS "char"), p.proowner))) a
                        WHERE a.grantee = 0 AND a.privilege_type = 'EXECUTE'),
                   COALESCE((
                       SELECT string_agg(g.rolname::text, ', ' ORDER BY g.rolname)
                         FROM aclexplode(COALESCE(
                                  p.proacl,
                                  acldefault(CAST('f' AS "char"), p.proowner))) a
                         JOIN pg_roles g ON g.oid = a.grantee
                        WHERE a.privilege_type = 'EXECUTE'
                          AND a.grantee <> p.proowner
                          AND g.rolname <> CAST(:dispatcher AS name)
                   ), '')
              FROM pg_proc p
             WHERE p.oid = to_regprocedure(CAST(:signature AS text))
            """
        ),
        {"dispatcher": role, "signature": qualified},
    ).one_or_none()
    if facts is None:
        _fail(name, f"{qualified} does not exist")
    secdef, proconfig, owner, dispatcher, public, others = facts
    if not bool(secdef):
        _fail(name, f"{qualified} is not SECURITY DEFINER")
    if not _search_path_is_pinned(proconfig):
        _fail(name, f"{qualified} lacks SET search_path = pg_catalog, pg_temp")
    if str(owner) != _DEFINER_OWNER:
        _fail(name, f"{qualified} is owned by {str(owner)!r}, expected app_admin")
    if not bool(dispatcher):
        _fail(name, f"{role} cannot EXECUTE {qualified}")
    if bool(public):
        _fail(name, f"EXECUTE on {qualified} is granted to PUBLIC")
    if others:
        _fail(
            name,
            f"EXECUTE on {qualified} is DIRECTLY granted to role(s) other than {role} "
            f"and its owner: {others}",
        )


def verify_outbox_typed_claim(bind: Connection) -> None:
    """Prove the typed claim exists, is hardened, and is reachable by the
    dispatcher and by nobody else. `outbox_relay.v1` must hold too."""
    verify_outbox_relay(bind)
    _verify_typed_claim(
        bind,
        OUTBOX_TYPED_CLAIM_V1.name,
        _TYPED_CLAIM_SIGNATURE,
        "outbox_dispatcher",
    )


def verify_platform_outbox_typed_claim(bind: Connection) -> None:
    """The same proof for the platform outbox and its dispatcher."""
    _verify_typed_claim(
        bind,
        PLATFORM_OUTBOX_TYPED_CLAIM_V1.name,
        "claim_platform_outbox_batch_by_type(text, integer, integer, text[])",
        "platform_outbox_dispatcher",
    )


def verify_outbox_kept_families(bind: Connection) -> None:
    """Prove both claims of everything leave the kept families alone."""
    if bind.dialect.name != "postgresql":
        return
    name = OUTBOX_KEPT_FAMILIES_V1.name
    table = f"{HOST_SCHEMA}.claimed_event_prefixes"
    if bind.execute(sa.select(sa.func.to_regclass(table))).scalar() is None:
        _fail(name, f"{table} does not exist")
    for claim in ("claim_outbox_batch", "claim_platform_outbox_batch"):
        signature = f"{HOST_SCHEMA}.{claim}(text, integer, integer)"
        keeps = bind.execute(
            sa.text(
                "SELECT position('claimed_event_prefixes' IN p.prosrc) > 0 "
                "FROM pg_proc p WHERE p.oid = to_regprocedure("
                "CAST(:signature AS text))"
            ),
            {"signature": signature},
        ).scalar()
        if not keeps:
            _fail(name, f"{signature} also takes the kept event families")


# ── record_removal.v1 ───────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class DeclaredRemovalFunction:
    """An owner-rights function that deletes from tables named at run time.

    An app that governs deletion may accept it only after its verification here
    has passed, and must check the two lists itself: what it may delete, and the
    functions it calls while doing so."""

    schema: str
    name: str
    argument_types: str
    table_list: str
    guard_list: str
    body_sha256: str


REMOVE_BINNED_RECORD: Final = DeclaredRemovalFunction(
    schema=HOST_SCHEMA,
    name="remove_binned_record",
    argument_types="text, text, uuid, uuid, text",
    table_list="public.record_removal_tables",
    guard_list="public.record_removal_guards",
    body_sha256="5c20016ac2f72259765560deaa0383fbb8b01a65f8f75019ea9f11aa8b82fc77",
)
DECLARED_REMOVAL_FUNCTIONS: Final = (REMOVE_BINNED_RECORD,)


def verify_record_removal(bind: Connection) -> None:
    """Prove the one way a binned record is deleted exists and is narrow."""
    name = RECORD_REMOVAL_V1.name
    if bind.dialect.name != "postgresql":
        return
    declared = REMOVE_BINNED_RECORD
    qualified = f"{declared.schema}.{declared.name}({declared.argument_types})"
    facts = bind.execute(
        sa.text(
            """
            SELECT p.prosecdef, p.proconfig, pg_get_userbyid(p.proowner),
                   has_function_privilege('app_user', p.oid, 'EXECUTE'),
                   has_function_privilege('platform_api', p.oid, 'EXECUTE'),
                   EXISTS (
                       SELECT 1
                         FROM unnest(ARRAY['app_user', 'platform_api']) AS r,
                              unnest(ARRAY['public.record_removal_tables',
                                           'public.record_removal_guards']) AS t
                        WHERE has_table_privilege(r, t,
                                  'SELECT, INSERT, UPDATE, DELETE')),
                   p.prosrc
              FROM pg_proc p
             WHERE p.oid = to_regprocedure(CAST(:signature AS text))
            """
        ),
        {"signature": qualified},
    ).one_or_none()
    if facts is None:
        _fail(name, f"{qualified} does not exist")
    secdef, proconfig, owner, app, platform, table_open, body = facts
    if sha256(str(body).encode()).hexdigest() != declared.body_sha256:
        _fail(name, f"the body of {qualified} is not the published one")
    if not bool(secdef):
        _fail(name, f"{qualified} is not SECURITY DEFINER")
    if not _search_path_is_pinned(proconfig):
        _fail(name, f"{qualified} lacks SET search_path = pg_catalog, pg_temp")
    if str(owner) != _DEFINER_OWNER:
        _fail(name, f"{qualified} is owned by {str(owner)!r}, expected app_admin")
    if not bool(app) or bool(platform):
        _fail(name, f"{qualified} must be executable by app_user, not platform_api")
    if bool(table_open):
        _fail(name, "an application role holds a privilege on a record removal table")


# ── tenant_settings.v1 ──────────────────────────────────────────────────────

_SETTINGS_COLUMNS: Final[dict[str, _ColumnContract]] = {
    "id": (sa.Uuid, False, None, None, False),
    "tenant_id": (sa.Uuid, True, None, None, False),
    "domain": (sa.String, False, 120, None, False),
    "key": (sa.String, False, 120, None, False),
    "value_type": (sa.String, False, 40, None, True),
    "value_text": (sa.Text, True, None, None, False),
    "value_json": (JSONB, True, None, None, False),
    "is_secret": (sa.Boolean, False, None, None, True),
    "is_active": (sa.Boolean, False, None, None, True),
    "created_at": (sa.DateTime, False, None, True, True),
    "updated_at": (sa.DateTime, False, None, True, True),
    "scope_kind": (sa.String, False, 40, None, True),
    "scope_id": (sa.Uuid, True, None, None, False),
}
_SETTING_HISTORY_COLUMNS: Final[dict[str, _ColumnContract]] = {
    "id": (sa.Uuid, False, None, None, False),
    "tenant_id": (sa.Uuid, True, None, None, False),
    "domain": (sa.String, False, 120, None, False),
    "key": (sa.String, False, 120, None, False),
    "setting_id": (sa.Uuid, True, None, None, False),
    "action": (sa.String, False, 20, None, False),
    "value_before": (sa.Text, True, None, None, False),
    "value_after": (sa.Text, True, None, None, False),
    "secret_changed": (sa.Boolean, False, None, None, True),
    "changed_at": (sa.DateTime, False, None, True, True),
    "changed_by_party_id": (sa.Uuid, True, None, None, False),
    "change_reason": (sa.Text, True, None, None, False),
    "ip_address": (sa.String, True, 45, None, False),
    "user_agent": (sa.String, True, 500, None, False),
    "request_id": (sa.String, True, 128, None, False),
}
_NOW_DEFAULTS: Final = ("now()", "current_timestamp", "transaction_timestamp()")
#: Server defaults, whitespace removed. A column not listed must have none
#: (`id` excepted: a generated key changes nothing the kernel writes).
_SETTINGS_DEFAULTS: Final[dict[str, tuple[str, ...]]] = {
    "value_type": ("'string'::charactervarying",),
    "scope_kind": ("'platform'::charactervarying",),
    "is_secret": ("false",),
    "is_active": ("true",),
    "created_at": _NOW_DEFAULTS,
    "updated_at": _NOW_DEFAULTS,
    "secret_changed": ("false",),
    "changed_at": _NOW_DEFAULTS,
}
_SETTINGS_CHECKS: Final = frozenset(
    {
        "CHECK((((value_textISNOTNULL)AND(value_jsonISNULL))OR"
        "((value_textISNULL)AND(value_jsonISNOTNULL))))",
        "CHECK(((((scope_kind)::text='platform'::text)AND(tenant_idISNULL))OR"
        "(((scope_kind)::text<>'platform'::text)AND(tenant_idISNOTNULL))))",
    }
)
_SETTING_HISTORY_CHECKS: Final = frozenset(
    {
        "CHECK(((action)::text=ANY((ARRAY['create'::charactervarying,"
        "'update'::charactervarying,'delete'::charactervarying])::text[])))"
    }
)
# After pg_dump and pg_restore PostgreSQL prints a rule of this kind a second
# way: the cast to text moves from the list onto each value. Each entry is that
# spelling of one rule above, word for word; no other spelling is accepted.
_CHECKS_AS_RESTORED: Final = {
    "CHECK(((action)::text=ANY(ARRAY[('create'::charactervarying)::text,"
    "('update'::charactervarying)::text,('delete'::charactervarying)::text])))": (
        "CHECK(((action)::text=ANY((ARRAY['create'::charactervarying,"
        "'update'::charactervarying,'delete'::charactervarying])::text[])))"
    )
}
_NIL = "'00000000-0000-0000-0000-000000000000'::uuid"
_SETTINGS_SCOPE_KEY: Final = (
    f"COALESCE(tenant_id,{_NIL})",
    "scope_kind",
    f"COALESCE(scope_id,{_NIL})",
    "domain",
    "key",
)
_OWN = "(tenant_id=app_current_tenant_id())"
_OWN_OR_PLATFORM = f"({_OWN}OR(tenant_idISNULL))"
_PLATFORM = "(tenant_idISNULL)"
#: (roles, command, USING, WITH CHECK)
_SETTING_HISTORY_POLICIES: Final = (
    ("public", "SELECT", _OWN_OR_PLATFORM, ""),
    ("public", "INSERT", "", _OWN),
    ("platform_api", "ALL", _PLATFORM, _PLATFORM),
)
_SETTINGS_POLICIES: Final = (
    *_SETTING_HISTORY_POLICIES,
    ("public", "UPDATE", _OWN, _OWN),
    ("public", "DELETE", _OWN, ""),
)
#: Kernel `0048`: who may only read settings sees no secret one. The one row
#: policy `domain_settings` may hold besides the published ones, or not yet: a
#: module migration may run the storage check before `0048`. That it is there is
#: `tenant_settings_secret_rows.v1`. (permissive, roles, command, USING, CHECK)
_SECRET_ROWS_POLICY: Final = (
    "RESTRICTIVE",
    "public",
    "SELECT",
    "((NOTis_secret)ORhas_table_privilege(CURRENT_USER,tableoid,'UPDATE'::text))",
    "",
)


def _row_policies(bind: Connection, table: str) -> list[tuple[str, str, str, str, str]]:
    found = bind.execute(
        sa.text(
            "SELECT permissive, roles, cmd, qual, with_check FROM pg_catalog.pg_policies "
            "WHERE schemaname = :schema AND tablename = :table"
        ),
        {"schema": HOST_SCHEMA, "table": table},
    ).all()
    return [
        (
            permissive,
            ",".join(sorted(roles)),
            command,
            _squash(using).replace("public.", ""),
            _squash(check).replace("public.", ""),
        )
        for permissive, roles, command, using, check in found
    ]


def _squash(value: object) -> str:
    return "".join(str(value or "").split())


def _assert_settings_table(
    bind: Connection,
    name: str,
    table: str,
    *,
    columns: dict[str, _ColumnContract],
    checks: frozenset[str],
    foreign_keys: set[tuple[str, str, str]],
    policies: tuple[tuple[str, str, str, str], ...],
    granted: tuple[str, ...],
    refused: tuple[str, ...],
    helper_oid: int,
    optional_keys: frozenset[tuple[str, str, str]] = frozenset(),
    optional_policy: tuple[str, str, str, str, str] | None = None,
) -> None:
    qualified = f"{HOST_SCHEMA}.{table}"
    inspector = sa.inspect(bind)
    if not inspector.has_table(table, schema=HOST_SCHEMA):
        _fail(name, f"{qualified} does not exist")
    _assert_columns(bind, name, table, columns)
    for column in inspector.get_columns(table, schema=HOST_SCHEMA):
        column_name = column["name"]
        if column_name not in columns:
            continue  # a later column, judged by `_assert_columns`
        if isinstance(column["type"], sa.Enum):
            _fail(name, f"{qualified}.{column_name} must be a string, not an enum")
        default = _squash(column.get("default")).lower()
        accepted = _SETTINGS_DEFAULTS.get(column_name, ("",))
        if column_name != "id" and default not in accepted:
            _fail(
                name,
                f"{qualified}.{column_name} server default is {default or 'absent'!r}, "
                f"expected {accepted[0] or 'none'!r}",
            )
    params = {"table": qualified}
    if tuple(
        inspector.get_pk_constraint(table, schema=HOST_SCHEMA).get(
            "constrained_columns"
        )
        or ()
    ) != ("id",):
        _fail(name, f"{qualified} needs a primary key on ('id',)")
    found_keys = {
        (
            ",".join(fk["constrained_columns"]),
            f"{fk.get('referred_schema')}.{fk['referred_table']}."
            + ",".join(fk["referred_columns"]),
            str((fk.get("options") or {}).get("ondelete", "")).upper(),
        )
        for fk in inspector.get_foreign_keys(table, schema=HOST_SCHEMA)
    }
    if found_keys - optional_keys != foreign_keys:
        _fail(
            name,
            f"{qualified} foreign keys differ: expected {sorted(foreign_keys)}, "
            f"found {sorted(found_keys)}",
        )
    found_checks = bind.execute(
        sa.text(
            "SELECT pg_catalog.pg_get_constraintdef(oid) FROM pg_catalog.pg_constraint "
            "WHERE conrelid = CAST(:table AS regclass) AND contype IN ('c', 'x')"
        ),
        params,
    ).scalars()
    # A NOT VALID check deparses with that suffix, so it does not match either.
    squashed = (_squash(definition) for definition in found_checks)
    if {_CHECKS_AS_RESTORED.get(found, found) for found in squashed} != checks:
        _fail(
            name,
            f"{qualified} check constraints differ from the kernel's "
            f"({len(checks)} expected)",
        )
    unique = bind.execute(
        sa.text(
            "SELECT i.indisvalid, i.indpred IS NULL, ARRAY("
            "SELECT pg_catalog.pg_get_indexdef(i.indexrelid, k, true) "
            "FROM pg_catalog.generate_series(1, i.indnkeyatts) AS k ORDER BY k) "
            "FROM pg_catalog.pg_index i "
            "WHERE i.indrelid = CAST(:table AS regclass) AND i.indisunique "
            "AND NOT i.indisprimary"
        ),
        params,
    ).all()
    expected_keys = [_SETTINGS_SCOPE_KEY] if table == "domain_settings" else []
    # Column order changes nothing about what is unique.
    found_unique = [
        sorted(_squash(part) for part in parts)
        for valid, whole, parts in unique
        if valid and whole
    ]
    if len(unique) != len(expected_keys) or found_unique != [
        sorted(key) for key in expected_keys
    ]:
        _fail(
            name,
            f"{qualified} needs exactly these unique indexes besides its primary "
            f"key, valid and not partial: {expected_keys}",
        )
    enabled, forced = bind.execute(
        sa.text(
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_catalog.pg_class "
            "WHERE oid = CAST(:table AS regclass)"
        ),
        params,
    ).one()
    if not enabled or not forced:
        _fail(name, f"{qualified} must have row-level security ENABLEd and FORCEd")
    found_policies = _row_policies(bind, table)
    if optional_policy in found_policies:
        found_policies.remove(optional_policy)
    if sorted(found_policies) != sorted(("PERMISSIVE", *policy) for policy in policies):
        _fail(
            name,
            f"{qualified} needs exactly the kernel's {len(policies)} row policies",
        )
    _assert_policy_dependencies(bind, name, qualified, helper_oid)
    for role in (DEFAULT_APP_ROLE, "platform_api"):
        for privilege in granted:
            if not _has_table_privilege(bind, role, qualified, privilege):
                _fail(name, f"{role} needs table-level {privilege} on {qualified}")
        for privilege in refused:
            if _has_table_privilege(bind, role, qualified, privilege):
                _fail(name, f"{role} must not hold {privilege} on {qualified}")
            if privilege in {"UPDATE", "REFERENCES"} and _has_column_privilege(
                bind, role, qualified, privilege
            ):
                _fail(
                    name,
                    f"{role} must not hold column-level {privilege} on {qualified}",
                )


def verify_tenant_settings(bind: Connection) -> None:
    """Prove the storage `dotmac_kernel.settings_resolver` reads and writes.

    Storage only: a byte-perfect table says nothing about whether the assembly
    registered the setting specs a module reads.
    """
    name = TENANT_SETTINGS_V1.name
    if bind.dialect.name != "postgresql":
        _fail(name, "tenant settings isolation requires PostgreSQL catalogue evidence")
    helper_oid = _tenant_helper_oid(bind, name)
    for role in (DEFAULT_APP_ROLE, "platform_api"):
        _assert_online_role(bind, name, role)
    _assert_settings_table(
        bind,
        name,
        "domain_settings",
        columns=_SETTINGS_COLUMNS,
        checks=_SETTINGS_CHECKS,
        foreign_keys={("tenant_id", "public.tenants.id", "CASCADE")},
        policies=_SETTINGS_POLICIES,
        optional_policy=_SECRET_ROWS_POLICY,
        granted=("SELECT", "INSERT", "UPDATE", "DELETE"),
        refused=("TRUNCATE", "REFERENCES", "TRIGGER"),
        helper_oid=helper_oid,
    )
    _assert_settings_table(
        bind,
        name,
        "domain_setting_history",
        columns=_SETTING_HISTORY_COLUMNS,
        checks=_SETTING_HISTORY_CHECKS,
        foreign_keys={("setting_id", "public.domain_settings.id", "SET NULL")},
        # Setting history must outlive the person, and a person of an app's own
        # sign-in has no parties row: 0039 drops this key. The published shape
        # has it, so exactly that key or none; any other from the column fails.
        optional_keys=frozenset(
            {("changed_by_party_id", "public.parties.id", "SET NULL")}
        ),
        policies=_SETTING_HISTORY_POLICIES,
        granted=("SELECT", "INSERT"),
        refused=("UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"),
        helper_oid=helper_oid,
    )


def verify_tenant_settings_secret_rows(bind: Connection) -> None:
    """Prove the storage, and that a login without UPDATE sees no secret row."""
    name = TENANT_SETTINGS_SECRET_ROWS_V1.name
    verify_tenant_settings(bind)
    if _SECRET_ROWS_POLICY not in _row_policies(bind, "domain_settings"):
        _fail(
            name,
            "public.domain_settings lacks the restrictive row policy that hides "
            "secret settings from a login that may only read",
        )


# ── tenant_feature_flags.v1 ─────────────────────────────────────────────────

_FLAG_COLUMNS: Final[dict[str, _ColumnContract]] = {
    "id": (sa.Uuid, False, None, None, False),
    "tenant_id": (sa.Uuid, True, None, None, False),
    "flag_code": (sa.String, False, 200, None, False),
    "value": (JSONB, True, None, None, False),
    "rollout_percentage": (sa.Integer, True, None, None, False),
    "kill_switch": (sa.Boolean, False, None, None, True),
    "note": (sa.String, True, 500, None, False),
    "updated_by": (sa.Uuid, True, None, None, False),
    "created_at": (sa.DateTime, False, None, True, True),
    "updated_at": (sa.DateTime, False, None, True, True),
}
#: (key columns, predicate) of the two partial unique indexes.
_FLAG_UNIQUE: Final = (
    (("flag_code",), "(tenant_idISNULL)"),
    (("tenant_id", "flag_code"), "(tenant_idISNOTNULL)"),
)


def verify_tenant_feature_flags(bind: Connection) -> None:
    """Prove the storage `dotmac_kernel.flag_models.resolve_flag` reads."""
    name = TENANT_FEATURE_FLAGS_V1.name
    table = "feature_flag_overrides"
    qualified = f"{HOST_SCHEMA}.{table}"
    if bind.dialect.name != "postgresql":
        _fail(name, "flag isolation requires PostgreSQL catalogue evidence")
    helper_oid = _tenant_helper_oid(bind, name)
    for role in (DEFAULT_APP_ROLE, "platform_api"):
        _assert_online_role(bind, name, role)
    inspector = sa.inspect(bind)
    if not inspector.has_table(table, schema=HOST_SCHEMA):
        _fail(name, f"{qualified} does not exist")
    _assert_columns(bind, name, table, _FLAG_COLUMNS)
    if tuple(
        inspector.get_pk_constraint(table, schema=HOST_SCHEMA).get(
            "constrained_columns"
        )
        or ()
    ) != ("id",):
        _fail(name, f"{qualified} needs a primary key on ('id',)")
    keys = [
        (
            tuple(fk["constrained_columns"]),
            fk.get("referred_schema"),
            fk["referred_table"],
            str((fk.get("options") or {}).get("ondelete", "")).upper(),
        )
        for fk in inspector.get_foreign_keys(table, schema=HOST_SCHEMA)
    ]
    if keys != [(("tenant_id",), HOST_SCHEMA, "tenants", "CASCADE")]:
        _fail(name, f"{qualified} needs only tenant_id to tenants, ON DELETE CASCADE")
    params = {"table": qualified}
    unique = bind.execute(
        sa.text(
            "SELECT i.indisvalid, pg_catalog.pg_get_expr(i.indpred, i.indrelid), "
            "ARRAY(SELECT pg_catalog.pg_get_indexdef(i.indexrelid, k, true) "
            "FROM pg_catalog.generate_series(1, i.indnkeyatts) AS k ORDER BY k) "
            "FROM pg_catalog.pg_index i "
            "WHERE i.indrelid = CAST(:table AS regclass) AND i.indisunique "
            "AND NOT i.indisprimary"
        ),
        params,
    ).all()
    if sorted(
        (bool(valid), tuple(parts), _squash(predicate))
        for valid, predicate, parts in unique
    ) != sorted((True, columns, predicate) for columns, predicate in _FLAG_UNIQUE):
        _fail(name, f"{qualified} needs exactly the kernel's two unique indexes")
    enabled, forced = bind.execute(
        sa.text(
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_catalog.pg_class "
            "WHERE oid = CAST(:table AS regclass)"
        ),
        params,
    ).one()
    if not enabled or not forced:
        _fail(name, f"{qualified} must have row-level security ENABLEd and FORCEd")
    found = bind.execute(
        sa.text(
            "SELECT permissive, roles, cmd, qual, with_check "
            "FROM pg_catalog.pg_policies "
            "WHERE schemaname = :schema AND tablename = :table"
        ),
        {"schema": HOST_SCHEMA, "table": table},
    ).all()
    # The same split as the settings table: read own or deployment, write own.
    if sorted(
        (
            permissive,
            ",".join(sorted(roles)),
            command,
            _squash(using).replace("public.", ""),
            _squash(check).replace("public.", ""),
        )
        for permissive, roles, command, using, check in found
    ) != sorted(("PERMISSIVE", *policy) for policy in _SETTINGS_POLICIES):
        _fail(name, f"{qualified} needs exactly the kernel's row policies")
    _assert_policy_dependencies(bind, name, qualified, helper_oid)
    for role in (DEFAULT_APP_ROLE, "platform_api"):
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            if not _has_table_privilege(bind, role, qualified, privilege):
                _fail(name, f"{role} needs table-level {privilege} on {qualified}")
        for privilege in ("TRUNCATE", "REFERENCES", "TRIGGER"):
            if _has_table_privilege(bind, role, qualified, privilege):
                _fail(name, f"{role} must not hold {privilege} on {qualified}")


# ── The login really in use ─────────────────────────────────────────────────


class AppendOnlyLoginError(RuntimeError):
    """The connected login can do more, or less, than add audit rows."""


#: The conventional name of a kept copy of earlier audit history.
_SET_ASIDE_AUDIT_TABLE: Final = "audit_events_history"

_HISTORY_POWERS: Final = (
    ("owns the table", "r.oid = c.relowner"),
    ("may UPDATE", "pg_catalog.has_table_privilege(r.oid, c.oid, 'UPDATE')"),
    (
        "may UPDATE a column",
        "pg_catalog.has_any_column_privilege(r.oid, c.oid, 'UPDATE')",
    ),
    ("may DELETE", "pg_catalog.has_table_privilege(r.oid, c.oid, 'DELETE')"),
    ("may TRUNCATE", "pg_catalog.has_table_privilege(r.oid, c.oid, 'TRUNCATE')"),
    ("may add a TRIGGER", "pg_catalog.has_table_privilege(r.oid, c.oid, 'TRIGGER')"),
)
#: Deleting a tenant cascades to its audit rows.
_TENANT_POWERS: Final = tuple(
    power
    for power in _HISTORY_POWERS
    if power[0] in {"owns the table", "may DELETE", "may TRUNCATE"}
)


def require_append_only_login(
    bind: Connection, *, history_tables: Sequence[str] = ()
) -> None:
    """Refuse to start unless this login can add audit rows but not lose them.

    `tenant_audit_log.v1` looks only at `app_user` and `platform_api`; an
    application may connect as something else. Call this once per process at
    start, on the tenant application's own connection, never from a migration.
    Workers call :func:`require_append_only_login_or_exit`.

    Refused: altering `public.audit_events`, the set-aside
    `public.audit_events_history` when it exists, or any table named in
    `history_tables` (which must exist); deleting tenants, which cascades to
    their audit rows; and owning the schema, which can drop any table in it.
    Every role the login can reach counts, with or without inheritance,
    because `SET ROLE` reaches it. A login for the platform plane, which may
    delete tenants, is refused.
    """
    audit = f"{HOST_SCHEMA}.audit_events"
    login = bind.execute(sa.text("SELECT current_user")).scalar_one()

    def refuse(problem: str) -> NoReturn:
        raise AppendOnlyLoginError(
            f"login {login!r} can change audit history: {problem}. "
            "Revoke it before starting."
        )

    def exists(table: str) -> bool:
        return bind.execute(
            sa.text("SELECT pg_catalog.to_regclass(:table) IS NOT NULL"),
            {"table": table},
        ).scalar_one()

    if not exists(audit) or not _has_table_privilege(bind, login, audit, "INSERT"):
        raise AppendOnlyLoginError(f"login {login!r} cannot add rows to {audit}")

    reachable = (
        "FROM pg_catalog.pg_roles r {join} "
        "WHERE (pg_catalog.pg_has_role(session_user, r.oid, 'MEMBER') "
        "OR pg_catalog.pg_has_role(current_user, r.oid, 'MEMBER')) "
    )
    superuser = bind.execute(
        sa.text(
            "SELECT r.rolname "
            + reachable.format(join="")
            + "AND r.rolsuper ORDER BY r.rolname LIMIT 1"
        )
    ).scalar_one_or_none()
    if superuser is not None:
        refuse(f"role {superuser!r} is a superuser")
    schema_owner = bind.execute(
        sa.text(
            "SELECT r.rolname "
            + reachable.format(
                join="JOIN pg_catalog.pg_namespace n ON n.nspowner = r.oid "
                "AND n.nspname = :schema"
            )
            + "LIMIT 1"
        ),
        {"schema": HOST_SCHEMA},
    ).scalar_one_or_none()
    if schema_owner is not None:
        refuse(f"role {schema_owner!r} owns the schema {HOST_SCHEMA}")

    named = [f"{HOST_SCHEMA}.{table}" for table in history_tables]
    for table in named:
        if not exists(table):
            raise AppendOnlyLoginError(f"history table {table} does not exist")
    set_aside = f"{HOST_SCHEMA}.{_SET_ASIDE_AUDIT_TABLE}"
    if set_aside not in named and exists(set_aside):
        named.append(set_aside)
    checks: list[tuple[str, tuple[tuple[str, str], ...]]] = [
        (table, _HISTORY_POWERS) for table in (audit, *named)
    ]
    checks.append((f"{HOST_SCHEMA}.tenants", _TENANT_POWERS))
    for table, powers in checks:
        rows = bind.execute(
            sa.text(
                "SELECT r.rolname, "
                + ", ".join(expression for _, expression in powers)
                + " "
                + reachable.format(
                    join="JOIN pg_catalog.pg_class c "
                    "ON c.oid = CAST(:table AS regclass)"
                )
                + "ORDER BY r.rolname"
            ),
            {"table": table},
        ).all()
        for role, *held in rows:
            for (power, _), has in zip(powers, held, strict=True):
                if has:
                    refuse(f"role {role!r} {power} ({table})")


def require_append_only_login_or_exit(
    engine: sa.engine.Engine, *, history_tables: Sequence[str] = ()
) -> None:
    """`require_append_only_login` for a worker or relay start hook.

    Raises `SystemExit` on any failure, including an unreachable database:
    Celery logs and swallows ordinary exceptions from `worker_init`, and the
    worker would carry on.
    """
    try:
        with engine.connect() as bind:
            require_append_only_login(bind, history_tables=history_tables)
    except AppendOnlyLoginError as exc:
        raise SystemExit(f"refusing to start: {exc}") from exc
    except Exception as exc:
        # The class only: a driver message can carry the connection target.
        raise SystemExit(
            "refusing to start: the append-only audit login could not be "
            f"checked ({type(exc).__name__})"
        ) from exc


# ── Dispatch ────────────────────────────────────────────────────────────────

#: A prerequisite's verifier. Takes the migration's bind; raises to refuse.
Verifier = Callable[[Connection], None]


# ── app_restores.v1 ─────────────────────────────────────────────────────────


def verify_app_restores(bind: Connection) -> None:
    """Prove the table of restores, readable and never writable online."""
    name = APP_RESTORES_V1.name
    postgres = bind.dialect.name == "postgresql"
    columns = {
        c["name"]
        for c in sa.inspect(bind).get_columns(
            "app_restores", schema=HOST_SCHEMA if postgres else None
        )
    }
    needed = {
        "mark",
        "restored_from",
        "restored_until",
        "confirmed_at",
        "numbers",
        "times",
    }
    if not needed <= columns:
        _fail(name, f"{HOST_SCHEMA}.app_restores lacks a column")
    if not postgres:
        return
    for role in ("app_user", "platform_api"):
        reads, writes = bind.execute(
            sa.text(
                "SELECT has_table_privilege(:role, 'public.app_restores', 'SELECT'), "
                "has_table_privilege(:role, 'public.app_restores', "
                "'INSERT, UPDATE, DELETE, TRUNCATE')"
            ),
            {"role": role},
        ).one()
        if not reads or writes:
            _fail(name, f"{role} must read {HOST_SCHEMA}.app_restores and not write it")


# ── app_key_guard.v1 ────────────────────────────────────────────────────────


def verify_app_key_guard(bind: Connection) -> None:
    """Prove the key record and the guard function a module attaches."""
    name = APP_KEY_GUARD_V1.name
    columns = {
        c["name"]
        for c in sa.inspect(bind).get_columns(
            "app_key_checks",
            schema=HOST_SCHEMA if bind.dialect.name == "postgresql" else None,
        )
    }
    if not {"key_id", "status"} <= columns:
        _fail(name, f"{HOST_SCHEMA}.app_key_checks lacks key_id or status")
    if bind.dialect.name != "postgresql":
        return
    facts = bind.execute(
        sa.text(
            "SELECT p.prosecdef, p.proconfig, p.prorettype = "
            "CAST('pg_catalog.trigger' AS regtype) FROM pg_proc p "
            "WHERE p.oid = to_regprocedure(CAST(:signature AS text))"
        ),
        {"signature": f"{HOST_SCHEMA}.app_key_guard()"},
    ).one_or_none()
    if facts is None:
        _fail(name, f"{HOST_SCHEMA}.app_key_guard() does not exist")
    secdef, proconfig, returns_trigger = facts
    if bool(secdef) or not returns_trigger:
        _fail(name, "app_key_guard() is not an invoker trigger function")
    if not _search_path_is_pinned(proconfig):
        _fail(name, "app_key_guard() lacks SET search_path = pg_catalog, pg_temp")


class PrerequisiteVerifierMissingError(RuntimeError):
    """A prerequisite is registered and bound, but nothing can prove it."""


def verify_tenant_record_files(bind: Connection) -> None:
    """Prove the function that says which files a record holds."""
    name = TENANT_RECORD_FILES_V1.name
    if bind.dialect.name != "postgresql":
        return
    qualified = f"{RECORD_FILE_IDS_FUNCTION}(uuid, uuid[])"
    facts = bind.execute(
        sa.text(
            """
            SELECT p.prosecdef, p.proconfig, p.prorettype = 'uuid[]'::regtype,
                   has_function_privilege('app_admin', p.oid, 'EXECUTE'),
                   has_function_privilege('app_user', p.oid, 'EXECUTE')
                   OR has_function_privilege('platform_api', p.oid, 'EXECUTE')
              FROM pg_proc p
             WHERE p.oid = to_regprocedure(CAST(:signature AS text))
            """
        ),
        {"signature": qualified},
    ).one_or_none()
    if facts is None:
        _fail(name, f"{qualified} does not exist")
    secdef, proconfig, returns_ids, admin, others = facts
    if bool(secdef):
        _fail(name, f"{qualified} is SECURITY DEFINER")
    if not _search_path_is_pinned(proconfig):
        _fail(name, f"{qualified} lacks SET search_path = pg_catalog, pg_temp")
    if not bool(returns_ids):
        _fail(name, f"{qualified} does not return uuid[]")
    if not bool(admin) or bool(others):
        _fail(name, f"{qualified} must be executable by app_admin only")


def verify_tree_guard(bind: Connection) -> None:
    """Both guard functions exist and return a trigger."""
    if bind.dialect.name != "postgresql":
        return
    for function in ("dotmac_lock_tree", "dotmac_refuse_circle"):
        found = bind.execute(
            sa.text(
                "SELECT 1 FROM pg_proc p WHERE p.oid = to_regprocedure("
                "CAST(:signature AS text)) AND p.prorettype = "
                "CAST('pg_catalog.trigger' AS regtype)"
            ),
            {"signature": f"{HOST_SCHEMA}.{function}()"},
        ).scalar()
        if found is None:
            _fail(TREE_GUARD_V1.name, f"{HOST_SCHEMA}.{function}() is missing")


def verify_road_only(bind: Connection) -> None:
    """The road's trigger function exists and returns a trigger."""
    if bind.dialect.name != "postgresql":
        return
    found = bind.execute(
        sa.text(
            "SELECT 1 FROM pg_proc p WHERE p.oid = to_regprocedure("
            "CAST(:signature AS text)) AND p.prorettype = "
            "CAST('pg_catalog.trigger' AS regtype)"
        ),
        {"signature": f"{HOST_SCHEMA}.dotmac_road_only()"},
    ).scalar()
    if found is None:
        _fail(ROAD_ONLY_V1.name, f"{HOST_SCHEMA}.dotmac_road_only() is missing")


def verify_places(bind: Connection) -> None:
    """``public.places`` can be referenced by (tenant_id, id) and read."""
    if bind.dialect.name != "postgresql":
        return
    inspector = sa.inspect(bind)
    if not inspector.has_table("places", schema=HOST_SCHEMA):
        _fail(PLACES_V1.name, f"{HOST_SCHEMA}.places is missing")
    keys = inspector.get_unique_constraints("places", schema=HOST_SCHEMA)
    if not any(k["column_names"] == ["tenant_id", "id"] for k in keys):
        _fail(PLACES_V1.name, "places has no unique identity on (tenant_id, id)")
    held = bind.execute(
        sa.text(
            "SELECT c.relrowsecurity AND c.relforcerowsecurity "
            "AND has_table_privilege('app_user', c.oid, 'SELECT') "
            "FROM pg_class c WHERE c.oid = to_regclass('public.places')"
        )
    ).scalar()
    if not held:
        _fail(PLACES_V1.name, "places lacks forced row security or app_user SELECT")


def verify_regions(bind: Connection) -> None:
    """``public.regions`` can be referenced by (tenant_id, id) and read."""
    if bind.dialect.name != "postgresql":
        return
    inspector = sa.inspect(bind)
    if not inspector.has_table("regions", schema=HOST_SCHEMA):
        _fail(REGIONS_V1.name, f"{HOST_SCHEMA}.regions is missing")
    keys = inspector.get_unique_constraints("regions", schema=HOST_SCHEMA)
    if not any(k["column_names"] == ["tenant_id", "id"] for k in keys):
        _fail(REGIONS_V1.name, "regions has no unique identity on (tenant_id, id)")
    held = bind.execute(
        sa.text(
            "SELECT c.relrowsecurity AND c.relforcerowsecurity "
            "AND has_table_privilege('app_user', c.oid, 'SELECT') "
            "FROM pg_class c WHERE c.oid = to_regclass('public.regions')"
        )
    ).scalar()
    if not held:
        _fail(REGIONS_V1.name, "regions lacks forced row security or app_user SELECT")


def verify_role_rights(bind: Connection) -> None:
    """``public.role_rights``: one row per role and right, isolated per company."""
    if bind.dialect.name != "postgresql":
        return
    inspector = sa.inspect(bind)
    if not inspector.has_table("role_rights", schema=HOST_SCHEMA):
        _fail(ROLE_RIGHTS_V1.name, f"{HOST_SCHEMA}.role_rights is missing")
    keys = inspector.get_unique_constraints("role_rights", schema=HOST_SCHEMA)
    if not any(k["column_names"] == ["tenant_id", "role_id", "code"] for k in keys):
        _fail(
            ROLE_RIGHTS_V1.name, "role_rights has no unique (tenant_id, role_id, code)"
        )
    held = bind.scalar(
        sa.text(
            "SELECT c.relrowsecurity AND c.relforcerowsecurity "
            "AND has_table_privilege('app_user', c.oid, 'SELECT') "
            "AND has_table_privilege('app_user', c.oid, 'INSERT') "
            "AND has_table_privilege('app_user', c.oid, 'DELETE') "
            "FROM pg_class c WHERE c.oid = to_regclass('public.role_rights')"
        )
    )
    if not held:
        _fail(
            ROLE_RIGHTS_V1.name,
            "role_rights lacks forced row security or app_user's privileges",
        )


def verify_role_grant_history(bind: Connection) -> None:
    """``public.party_role_grant_history``: added to and read, per company."""
    if bind.dialect.name != "postgresql":
        return
    held = bind.scalar(
        sa.text(
            "SELECT c.relrowsecurity AND c.relforcerowsecurity "
            "AND has_table_privilege('app_user', c.oid, 'SELECT') "
            "AND has_table_privilege('app_user', c.oid, 'INSERT') "
            "AND NOT has_table_privilege('app_user', c.oid, 'UPDATE') "
            "AND NOT has_table_privilege('app_user', c.oid, 'DELETE') "
            "FROM pg_class c "
            "WHERE c.oid = to_regclass('public.party_role_grant_history')"
        )
    )
    if not held:
        _fail(
            ROLE_GRANT_HISTORY_V1.name,
            "party_role_grant_history is missing, not isolated per company, or "
            "can be changed",
        )


def verify_company_calendar(bind: Connection) -> None:
    """Both calendar tables, under forced row security."""
    if bind.dialect.name != "postgresql":
        return
    for table in ("company_calendars", "company_days_off"):
        forced = bind.execute(
            sa.text(
                "SELECT relrowsecurity AND relforcerowsecurity FROM pg_class "
                "WHERE oid = to_regclass(:name)"
            ),
            {"name": f"{HOST_SCHEMA}.{table}"},
        ).scalar()
        if not forced:
            _fail(
                COMPANY_CALENDAR_V1.name,
                f"{HOST_SCHEMA}.{table} is missing or lacks forced row security",
            )


_VERIFIERS: dict[str, Verifier] = {
    TENANT_SCOPE_CATALOG_V1.name: verify_tenant_scope_catalog,
    MODULE_DATABASE_ROLES_V1.name: verify_module_database_roles,
    IDEMPOTENCY_LEDGER_V1.name: verify_idempotency_ledger,
    OUTBOX_RELAY_V1.name: verify_outbox_relay,
    PLATFORM_AUDIT_LOG_V1.name: verify_platform_audit_log,
    TENANT_AUDIT_LOG_V1.name: verify_tenant_audit_log,
    TENANT_SETTINGS_V1.name: verify_tenant_settings,
    TENANT_SETTINGS_SECRET_ROWS_V1.name: verify_tenant_settings_secret_rows,
    PARTY_PERSON_CATALOG_V1.name: verify_party_person_catalog,
    IDENTITY_ADMIN_V1.name: verify_identity_admin,
    OUTBOX_TYPED_CLAIM_V1.name: verify_outbox_typed_claim,
    PLATFORM_OUTBOX_TYPED_CLAIM_V1.name: verify_platform_outbox_typed_claim,
    OUTBOX_KEPT_FAMILIES_V1.name: verify_outbox_kept_families,
    RECORD_REMOVAL_V1.name: verify_record_removal,
    APP_KEY_GUARD_V1.name: verify_app_key_guard,
    APP_RESTORES_V1.name: verify_app_restores,
    TENANT_FEATURE_FLAGS_V1.name: verify_tenant_feature_flags,
    TENANT_RECORD_FILES_V1.name: verify_tenant_record_files,
    TREE_GUARD_V1.name: verify_tree_guard,
    ROAD_ONLY_V1.name: verify_road_only,
    PLACES_V1.name: verify_places,
    REGIONS_V1.name: verify_regions,
    ROLE_RIGHTS_V1.name: verify_role_rights,
    ROLE_GRANT_HISTORY_V1.name: verify_role_grant_history,
    COMPANY_CALENDAR_V1.name: verify_company_calendar,
}


def register_verifier(name: str, verifier: Verifier) -> None:
    """Register the live check for a product-owned prerequisite.

    `register_prerequisites` opens the VOCABULARY; this opens ENFORCEMENT, and
    both halves are needed for the registry to be genuinely open. Registering a
    spec without a verifier used to leave a product-owned prerequisite passing
    declaration and binding, then dying on a `KeyError` mid-migration — an
    "extension point" that only worked for the two effects the kernel shipped.

    A prerequisite is a claim about the database, so a product that names one
    must say how to prove it.
    """
    prerequisite(name)
    existing = _VERIFIERS.get(name)
    if existing is not None and existing is not verifier:
        raise PrerequisiteVerifierMissingError(
            f"prerequisite {name!r} already has a different verifier — one "
            "effect has one proof, and a changed contract is a new `.vN`"
        )
    _VERIFIERS[name] = verifier


def registered_verifiers() -> Mapping[str, Verifier]:
    """Every registered verifier, for diagnostics and coverage checks."""
    return dict(_VERIFIERS)


def require_prerequisites(bind: Connection, names: Sequence[str]) -> None:
    """Verify every declared prerequisite against the database, or refuse.

    Call at the top of a requiring migration's `upgrade()`, before any DDL:

    ```python
    def upgrade() -> None:
        require_prerequisites(
            op.get_bind(),
            ("tenant_scope_catalog.v1", "module_database_roles.v1"),
        )
        ...
    ```

    ## Why there is no "has the provider revision run?" check here

    An earlier draft asserted the bound revision was present in
    `alembic_version`. That was wrong on a fact about Alembic: the version table
    records the current HEAD of each branch, not the history of applied
    revisions. Once the kernel lineage advances past `0001_initial_tenant_schema`
    that row is simply gone, so the check failed against every real database —
    which is exactly how CI found it.

    It was also redundant, which is the more useful half of the lesson. Ordering
    is already guaranteed twice over: `resolve_depends_on` emits a real
    `depends_on` edge, and Alembic will not run a revision before the one it
    depends on; and a binding naming a revision that is not composed at all is
    rejected statically by the gate. What the database can uniquely answer is
    whether the EFFECTS are present — which is what the verifiers below do, and
    which a stamped provider fails regardless of what any version table says.
    """
    validate_prerequisites(names)
    for name in names:
        prerequisite(name)
        verifier = _VERIFIERS.get(name)
        if verifier is None:
            raise PrerequisiteVerifierMissingError(
                f"prerequisite {name!r} is registered and bound but has no "
                "verifier, so nothing can prove it against this database. "
                "Register one with "
                "`dotmac_kernel.migrations.verify.register_verifier(...)` — an "
                "effect that cannot be proven must not be silently assumed."
            )
        verifier(bind)


def require_runtime_prerequisites(bind: Connection, manifests: Sequence[Any]) -> None:
    """Prove, against the live database, every effect the ENABLED modules call.

    A stateless module has no migration, so nothing else ever runs the verifier
    for its `runtime_requires` and the effect would be trusted on the binding
    alone. Call this from the assembly's migration environment after the upgrade
    (`alembic/env.py`), over the enabled manifests, so a deploy refuses a
    database that lacks what a stateless module calls. Modules without
    `runtime_requires` (including feature manifests) contribute nothing.
    """
    names = sorted(
        {name for m in manifests for name in getattr(m, "runtime_requires", ())}
    )
    if names:
        require_prerequisites(bind, names)


def require_runtime_prerequisites_at_heads(
    bind: Connection,
    manifests: Sequence[Any],
    *,
    current_heads: Iterable[str],
    script_heads: Iterable[str],
) -> bool:
    """`require_runtime_prerequisites`, but only once the database is COMPLETE.

    A partial upgrade (to a named predecessor revision, a downgrade, a scratch
    database built to an earlier point) legitimately lacks storage a later
    revision creates, so proving a stateless module's effects there would fail
    for the wrong reason. The proof runs only when the database is at every head
    of the composed graph after the migration; returns whether it ran. Call it
    from the migration environment with `MigrationContext.get_current_heads()`
    and `context.get_head_revisions()`.
    """
    current = set(current_heads)
    if not current or current != set(script_heads):
        return False
    require_runtime_prerequisites(bind, manifests)
    return True


__all__ = [
    "AppendOnlyLoginError",
    "DECLARED_REMOVAL_FUNCTIONS",
    "DeclaredRemovalFunction",
    "REMOVE_BINNED_RECORD",
    "PrerequisiteNotSatisfiedError",
    "PrerequisiteVerifierMissingError",
    "Verifier",
    "register_verifier",
    "registered_verifiers",
    "require_append_only_login",
    "require_append_only_login_or_exit",
    "require_prerequisites",
    "require_runtime_prerequisites",
    "require_runtime_prerequisites_at_heads",
    "role_violations",
    "verify_idempotency_ledger",
    "verify_identity_admin",
    "verify_module_database_roles",
    "verify_outbox_relay",
    "verify_outbox_typed_claim",
    "verify_platform_audit_log",
    "verify_party_person_catalog",
    "verify_tenant_scope_catalog",
    "verify_tenant_audit_log",
    "verify_tenant_feature_flags",
    "verify_tenant_settings",
]
