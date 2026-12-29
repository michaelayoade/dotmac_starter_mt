"""Starter's own database against its list: a new difference fails, and so does
a listed one that is gone. The classes are checked in
``tests/unit/test_recorded_differences_list.py``."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from tests.owner_scratch import owner_scratch_database

LIST = Path("app/recorded_differences.tsv")

_COMPARE = """
import os, sys
from pathlib import Path
from alembic import command
from alembic.config import Config
command.upgrade(Config("alembic.ini"), "heads")
import app.assembly
import app.features.custom_fields.models
from dotmac_kernel import audit, entitlements, idempotency_models, models_platform
from dotmac_kernel import places, settings_models
from dotmac_kernel.messaging import models
from dotmac_kernel.models import Base
from dotmac_kernel.migrations.difference import compare_with_list, differences
from sqlalchemy import create_engine
tables = [t for t in Base.metadata.tables.values() if t.schema is None]
with create_engine(os.environ["MIGRATION_DATABASE_URL"]).connect() as conn:
    lines = differences(conn, tables, whole_schema="public")
new, gone = compare_with_list(lines, Path(sys.argv[1]).read_text().splitlines())
print("RESULT", len(new), len(gone), *map(str, new), *gone, sep="\\n")
"""


def test_the_host_schema_differs_only_as_listed() -> None:
    with owner_scratch_database("listed") as url:
        done = subprocess.run(  # noqa: S603 -- this interpreter, a fixed script
            [sys.executable, "-c", _COMPARE, str(LIST)],
            env={**os.environ, "MIGRATION_DATABASE_URL": url},
            capture_output=True,
            text=True,
            check=True,
            timeout=120,
        )
    result = done.stdout.split("RESULT\n", 1)[1]
    assert result.split("\n")[:2] == ["0", "0"], result
