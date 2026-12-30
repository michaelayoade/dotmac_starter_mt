"""The reference transaction again: the Sub put back.
The story itself is `test_reference_case`. Written new, not run.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from dotmac_deployment_foundation.restore_mark import write_restore_mark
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


def test_a_restored_sub_goes_on(
    templates: TemplateDatabases, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Variation 7 of the Sub: put back to before the reversal. The reversal is
    typed again; the ERP holds the lost total and the new one, and today's
    presses leave each thing once."""
    with (
        small_sub(templates, tmp_path / "sub") as sub,
        small_erp(templates, tmp_path / "erp") as erp,
    ):
        keys = tmp_path / "keys"
        command = with_its_own_key(sub, keys, monkeypatch)
        sub.run("before_backup")
        live = database_of(sub.database["DATABASE_URL"])
        backup = f"{live}_ff_backup"
        copy_database(live, backup)
        taken_at = datetime.now(UTC).isoformat()
        try:
            with sub.serving() as port:
                connect(erp, sub, port)
                sub.run("reverse_and_total")
                erp.run("transfer")
                erp.run("remember")
            copy_database(backup, live)
            assert write_restore_mark(keys), "no restore mark was written"
            sub.tell(backup_at=taken_at)
            sub.env["REFERENCE_PORT"] = str(port)
            with sub.serving(), proves(DAILY, "sender_restored", "G9"):
                erp.run("sender_unconfirmed")
                sub.run("confirm_restore", **command)
                erp.run("sender_confirmed")
                sub.run("reverse_and_total")
                erp.run("sender_restored")
                erp.run("compared")
        finally:
            server = create_engine(_superuser_url(), isolation_level="AUTOCOMMIT")
            with server.connect() as connection:
                connection.execute(text(f'DROP DATABASE IF EXISTS "{backup}"'))
            server.dispose()
