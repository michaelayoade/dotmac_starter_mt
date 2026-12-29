"""Every table's sensitive-looking columns are declared private or harmless.

The audit withholds a column by its declaration and, without one, by its name
and type. A name that looks sensitive must be a decision
(`dotmac_kernel.audit_columns.audited`). Every module of every package is
imported in a fresh process and every table it defines is read.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

_PROBE = r"""
import gc, importlib, pathlib, pkgutil
import sqlalchemy as sa
from dotmac_kernel.audit_columns import declaration_of, looks_sensitive
from dotmac_kernel.audit_record import unrecorded_cascades
from sqlalchemy.orm import DeclarativeBase

sources = [*pathlib.Path("packages").glob("*/src/*"), pathlib.Path("app")]
for source in sorted(sources):
    if not (source / "__init__.py").exists():
        continue
    importlib.import_module(source.name)
    for found in pkgutil.walk_packages([str(source)], source.name + "."):
        if ".migrations" not in found.name and not found.name.endswith("__main__"):
            importlib.import_module(found.name)
tables = [o for o in gc.get_objects() if isinstance(o, sa.Table)]
print("COUNT", len(tables))
for table in tables:
    declared = declaration_of(table)
    decided = declared.private | declared.harmless if declared else frozenset()
    for column in table.columns:
        if looks_sensitive(column.name) and column.key not in decided:
            print("MISSING", f"{table.fullname}.{column.name}")
bases = [o for o in gc.get_objects() if isinstance(o, type)
         and issubclass(o, DeclarativeBase) and o is not DeclarativeBase]
for link in unrecorded_cascades(*{b.registry for b in bases}):
    print("CASCADE", link)
"""


def test_every_sensitive_column_is_declared() -> None:
    env = os.environ | {
        # The packages as this process finds them, installed or on the path.
        "PYTHONPATH": os.pathsep.join([str(ROOT), *sys.path]),
        "ENVIRONMENT": "test",
        # Importing the runtime module needs an address; nothing connects.
        "DATABASE_URL": "postgresql+psycopg://probe:probe@127.0.0.1:59999/probe",
    }
    done = subprocess.run(  # noqa: S603 -- this interpreter, fixed script
        [sys.executable, "-c", _PROBE],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-4000:]
    lines = done.stdout.splitlines()
    count = next(int(x.split()[1]) for x in lines if x.startswith("COUNT "))
    assert count > 500, "the probe did not see the modules' tables"
    missing = sorted({x.split()[1] for x in lines if x.startswith("MISSING ")})
    assert missing == []
    # A recorded table below a cascading parent is deleted through the ORM.
    assert [x for x in lines if x.startswith("CASCADE ")] == []
