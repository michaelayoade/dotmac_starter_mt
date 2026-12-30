"""Pin the search_path of every approvals withdrawal function, with pg_temp last.

PostgreSQL searches the session's temporary schema FIRST for relation and type
names unless ``pg_temp`` is listed explicitly in the path. ``ap_0003`` pinned
the two ``record_*_withdrawal`` functions to ``pg_catalog`` alone (so the
temporary schema was still searched first) and left the eleven trigger
functions with no setting at all. This revision gives all thirteen functions
the same explicit setting::

    SET search_path = pg_catalog, pg_temp

Only the function-level setting changes. No function body is rewritten, no
owner changes, no grant is added or removed, and no table is locked or read.
``ALTER FUNCTION ... SET`` rewrites the catalog row in place, so the owner and
the access list stay exactly as ``ap_0003`` left them.

The setting is written unquoted, so PostgreSQL stores two path elements
(``search_path=pg_catalog, pg_temp``). A quoted literal would be stored as one
element and would not pin anything; the post-assertion compares the stored
value exactly.

Selected planes only: each plane's functions exist only when that plane is
selected, so the set below follows ``selected_module_planes``. The shared
``refuse_withdrawal_mutation`` trigger function is installed by ``ap_0003``
for every selection and is always included.

Fail closed. Before any change, every expected function must exist exactly
once with the expected language, signature and definer flag, and the schema
must contain no function this revision does not know. After the change the
same functions must carry exactly the pinned setting and the same owner and
access list as before. Any difference raises and the transaction rolls back.
There is no conditional-existence escape hatch.

This revision must run as a role that owns the functions (the role that ran
``ap_0003``); any other role fails with a PostgreSQL ownership error.

Imports nothing from the kernel beyond plane selection, which ``ap_0003``
already uses, so it binds to no kernel revision.

Revision ID: ap_0004_definer_pg_temp
Revises: ap_0003_withdrawals
Create Date: 2026-12-19
"""

from __future__ import annotations

from collections.abc import Collection
from types import SimpleNamespace
from typing import NamedTuple

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "ap_0004_definer_pg_temp"
down_revision = "ap_0003_withdrawals"
branch_labels = None
depends_on = None

MODULE_CODE = "approvals"
COMMON_REQUIRES: tuple[str, ...] = ()
TENANT_REQUIRES: tuple[str, ...] = ()
PLATFORM_REQUIRES: tuple[str, ...] = ()
REQUIRES = COMMON_REQUIRES + TENANT_REQUIRES + PLATFORM_REQUIRES

_SCHEMA = "mod_approvals"
# Unquoted on purpose: stored as two elements, `pg_catalog` then `pg_temp`.
_PINNED = ["search_path=pg_catalog, pg_temp"]
# The setting `ap_0003` gave the two definer functions; restored on downgrade.
_PREVIOUS_DEFINER = ["search_path=pg_catalog"]


class _Function(NamedTuple):
    # NamedTuple, not a dataclass: Alembic loads this file without registering
    # the module in sys.modules, which dataclass processing requires.
    name: str
    arguments: str  # pg_catalog.oidvectortypes() form; empty for triggers
    definer: bool


_TENANT_SIGNATURE = "uuid, uuid, uuid, uuid, text, text, text"
_PLATFORM_SIGNATURE = "uuid, uuid, uuid, text, text, text"

_SHARED: tuple[_Function, ...] = (_Function("refuse_withdrawal_mutation", "", False),)
_TENANT: tuple[_Function, ...] = (
    _Function("check_tenant_withdrawal_insert", "", False),
    _Function("check_tenant_withdrawal_commit", "", False),
    _Function("check_tenant_withdrawn_transition", "", False),
    _Function("check_tenant_withdrawn_insert", "", False),
    _Function("emit_tenant_withdrawal", "", False),
    _Function("record_tenant_withdrawal", _TENANT_SIGNATURE, True),
)
_PLATFORM: tuple[_Function, ...] = (
    _Function("check_platform_withdrawal_insert", "", False),
    _Function("check_platform_withdrawal_commit", "", False),
    _Function("check_platform_withdrawn_transition", "", False),
    _Function("check_platform_withdrawn_insert", "", False),
    _Function("emit_platform_withdrawal", "", False),
    _Function("record_platform_withdrawal", _PLATFORM_SIGNATURE, True),
)

_INVENTORY = sa.text(
    "SELECT p.proname AS name, "
    "pg_catalog.oidvectortypes(p.proargtypes) AS arguments, "
    "p.prosecdef AS definer, "
    "l.lanname AS language, "
    "p.proowner::pg_catalog.oid AS owner, "
    "p.proacl::pg_catalog.text AS acl, "
    "p.proconfig AS config "
    "FROM pg_catalog.pg_proc p "
    "JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
    "JOIN pg_catalog.pg_language l ON l.oid = p.prolang "
    "WHERE n.nspname = 'mod_approvals' "
    "ORDER BY p.proname, p.oid"
)
_OWNERSHIP = sa.text(
    "SELECT pg_catalog.pg_has_role(CURRENT_USER, CAST(:owner AS pg_catalog.oid), "
    "'MEMBER')"
)


#: For `scripts/step_text.py`, which runs this step without a database: what the
#: database would answer. No part of the step reads it.
OFFLINE_ANSWERS = {
    "FROM pg_catalog.pg_proc": [
        SimpleNamespace(
            name=f.name,
            arguments=f.arguments,
            definer=f.definer,
            language="plpgsql",
            owner=1,
            acl=None,
            config=_PINNED,
        )
        for f in (*_SHARED, *_TENANT, *_PLATFORM)
    ],
    "pg_has_role": [True],
}


def _expected(planes: Collection[ModulePlane]) -> tuple[_Function, ...]:
    functions = list(_SHARED)
    if ModulePlane.TENANT in planes:
        functions.extend(_TENANT)
    if ModulePlane.PLATFORM in planes:
        functions.extend(_PLATFORM)
    return tuple(functions)


def _inventory() -> dict[str, list[sa.Row[tuple[object, ...]]]]:
    rows: dict[str, list[sa.Row[tuple[object, ...]]]] = {}
    for row in op.get_bind().execute(_INVENTORY):
        rows.setdefault(row.name, []).append(row)
    return rows


def _assert_expected_set(
    inventory: dict[str, list[sa.Row[tuple[object, ...]]]],
    functions: tuple[_Function, ...],
    stage: str,
) -> None:
    expected = {function.name for function in functions}
    unknown = sorted(set(inventory) - expected)
    if unknown:
        raise RuntimeError(
            f"ap_0004 {stage}: unexpected functions in {_SCHEMA}: {unknown}"
        )
    for function in functions:
        found = inventory.get(function.name, [])
        if len(found) != 1:
            raise RuntimeError(
                f"ap_0004 {stage}: expected exactly one {_SCHEMA}."
                f"{function.name}, found {len(found)}"
            )
        row = found[0]
        if (
            row.language != "plpgsql"
            or row.arguments != function.arguments
            or bool(row.definer) is not function.definer
        ):
            raise RuntimeError(
                f"ap_0004 {stage}: {_SCHEMA}.{function.name} differs from the "
                "ap_0003 definition (language, signature or definer flag)"
            )


def _alter(function: _Function, action: str) -> None:
    op.execute(
        f"ALTER FUNCTION {_SCHEMA}.{function.name}({function.arguments}) {action};"
    )


def upgrade() -> None:
    planes = selected_module_planes(MODULE_CODE)
    functions = _expected(planes)
    before = _inventory()
    _assert_expected_set(before, functions, "pre-check")
    bind = op.get_bind()
    for function in functions:
        owner = before[function.name][0].owner
        if not bind.execute(_OWNERSHIP, {"owner": owner}).scalar_one():
            raise RuntimeError(
                f"ap_0004 pre-check: the migration role does not own "
                f"{_SCHEMA}.{function.name}"
            )

    for function in functions:
        _alter(function, "SET search_path = pg_catalog, pg_temp")

    after = _inventory()
    _assert_expected_set(after, functions, "post-check")
    for function in functions:
        was = before[function.name][0]
        now = after[function.name][0]
        if list(now.config or []) != _PINNED:
            raise RuntimeError(
                f"ap_0004 post-check: {_SCHEMA}.{function.name} is not pinned "
                f"to exactly {_PINNED}: {now.config!r}"
            )
        if now.owner != was.owner or now.acl != was.acl:
            raise RuntimeError(
                f"ap_0004 post-check: owner or access list of "
                f"{_SCHEMA}.{function.name} changed"
            )


def downgrade() -> None:
    """Restore the ``ap_0003`` settings.

    Build-forward: do not run this against a live database. It removes the
    ``pg_temp`` pin and so reopens the capture this revision closed. It exists
    only so the lineage stays reversible for rehearsal and test databases.
    """
    for function in _expected(selected_module_planes(MODULE_CODE)):
        if function.definer:
            _alter(function, "SET search_path = pg_catalog")
        else:
            _alter(function, "RESET search_path")
