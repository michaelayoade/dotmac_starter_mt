"""A savepoint from `dotmac_kernel.db` works under a STRICT database binding.

31 modules import `conflict_savepoint` from `dotmac_kernel.db` inside a
function. In a strictly bound app that import used to raise on first use. A
fresh interpreter binds a `DatabaseRuntime` strictly against a real, migrated
PostgreSQL database, imports it there and takes its savepoint-guarded
conflict path.

Fails without the kernel a113 change: the import raises RuntimeError.

Needs PostgreSQL (`TEST_DATABASE_URL`), like the inventory isolation canary
whose migrated-database fixture it reuses; skipped otherwise. The DSN reaches
the child through its environment, never its argument list or output.
"""

from __future__ import annotations

import os
import subprocess
import textwrap
from pathlib import Path

from sqlalchemy import create_engine, text

from tests.test_inventory_isolation import (  # noqa: F401
    _seed,
    inventory_database,
)
from tests.tree_paths import isolated_python

ROOT = Path(__file__).resolve().parent.parent
KERNEL_SOURCE = ROOT / "packages" / "dotmac-kernel" / "src"

_PROBE = f"""
import os, sys, uuid
sys.path.insert(0, {str(KERNEL_SOURCE)!r})
from dotmac_kernel.session_runtime import DatabaseRuntime, bind_database_runtime

runtime = DatabaseRuntime.from_urls(database_url=os.environ["STRICT_PROBE_DSN"])
bind_database_runtime(runtime, required=True)

from sqlalchemy.exc import IntegrityError
from dotmac_kernel.db import conflict_savepoint
from dotmac_inventory.models import Warehouse

tenant = uuid.UUID(os.environ["STRICT_PROBE_TENANT"])
with runtime.tenant_session(tenant) as db:
    with conflict_savepoint(db):
        db.add(Warehouse(tenant_id=tenant, code="S", name="Strict"))
    # The conflict path: the SAVEPOINT rolls back the duplicate only, the
    # session stays usable and the first row survives.
    try:
        with conflict_savepoint(db):
            db.add(Warehouse(tenant_id=tenant, code="S", name="Again"))
            db.flush()
    except IntegrityError:
        pass
    else:
        raise AssertionError("a duplicate code was not refused")
    names = [x.name for x in db.query(Warehouse).filter_by(tenant_id=tenant)]
    assert names == ["Strict"], names

# The reference runtime was never built or claimed: the engines are refused.
import dotmac_kernel.db as kdb
try:
    kdb.engine
except RuntimeError:
    pass
else:
    raise AssertionError("dotmac_kernel.db served an engine in a strict process")
runtime.engine.dispose()
runtime.platform_engine.dispose()
print("PASS strict savepoint")
"""


def test_a_savepointed_service_runs_in_a_strictly_bound_process_on_postgres(
    inventory_database: tuple[str, str],  # noqa: F811
) -> None:
    admin_url, app_user_url = inventory_database
    tenant_a, _tenant_b, _item = _seed(admin_url)
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"DATABASE_URL", "PLATFORM_DATABASE_URL", "PYTHONPATH"}
    }
    env["STRICT_PROBE_DSN"] = app_user_url
    env["STRICT_PROBE_TENANT"] = str(tenant_a)
    result = subprocess.run(  # noqa: S603
        isolated_python(textwrap.dedent(_PROBE)),
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )
    assert result.returncode == 0, (
        f"strict probe failed (exit {result.returncode})\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr[-4000:]}"
    )
    assert "PASS strict savepoint" in result.stdout

    engine = create_engine(admin_url)
    try:
        with engine.connect() as connection:
            count = connection.execute(
                text(
                    "SELECT count(*) FROM mod_inventory.warehouses "
                    "WHERE tenant_id = :t AND code = 'S'"
                ),
                {"t": tenant_a},
            ).scalar_one()
        assert count == 1
    finally:
        engine.dispose()
