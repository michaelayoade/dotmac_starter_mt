"""The reference transaction again: a restore of the ERP, and what the Sub says of
its own.
The story itself is `test_reference_case`. Written new, not run.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from dotmac_kernel.testing.template_database import TemplateDatabases
from sqlalchemy import create_engine, text

from tests.scenarios.reference_backup import copy_database, with_its_own_key
from tests.scenarios.reference_run import (
    DAILY,
    connect,
    database_of,
    proves,
    small_erp,
    small_sub,
)
from tests.test_durable_timers_isolation import _superuser_url


def test_a_restored_erp_is_told_again(
    templates: TemplateDatabases, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Variation 7: the ERP put back to before the transfer. It reads nothing
    until confirmed; then the same balances, each total once."""
    with (
        small_sub(templates, tmp_path / "sub") as sub,
        small_erp(templates, tmp_path / "erp") as erp,
    ):
        sub.run("story")
        # before anything is stored under a key
        command = with_its_own_key(erp, tmp_path / "keys", monkeypatch)
        live = database_of(erp.database["DATABASE_URL"])
        backup = f"{live}_ff_backup"
        with sub.serving() as port:
            connect(erp, sub, port)
            copy_database(live, backup)
            taken_at = datetime.now(UTC).isoformat()
            try:
                erp.run("transfer")
                erp.run("remember")
                copy_database(backup, live)
                erp.tell(backup_at=taken_at)
                with proves(DAILY, "restored", "G9"):
                    erp.run("restored_waits")
                    erp.run("confirm_restore", **command)
                    erp.run("transfer")
                    erp.run("as_before")
                erp.run("close")
            finally:
                server = create_engine(_superuser_url(), isolation_level="AUTOCOMMIT")
                with server.connect() as connection:
                    connection.execute(text(f'DROP DATABASE IF EXISTS "{backup}"'))
                server.dispose()


def test_the_sub_says_its_restore(
    templates: TemplateDatabases, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Variation 7 of the Sub: it takes no integration module and still says the
    mark (D-2406)."""
    with small_sub(templates, tmp_path / "sub") as sub:
        keys = tmp_path / "keys"
        with_its_own_key(sub, keys, monkeypatch)
        sub.run("says_its_restore")
