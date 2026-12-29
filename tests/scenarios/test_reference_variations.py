"""The reference transaction again with each of the eight things that go
otherwise (`test_reference_case` is the story itself). One company per
installation: "a second company" is a second pair of applications.
Written new, not run.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from dotmac_deployment_foundation.restore_mark import write_restore_mark
from dotmac_kernel import app_keys, settings_crypto
from dotmac_kernel.testing.template_database import TemplateDatabases
from sqlalchemy import create_engine, make_url, text

from tests.scenarios import test_staff_application as staff
from tests.scenarios.reference_run import (
    DAILY,
    FIGURES,
    Application,
    connect,
    database_of,
    moved_in,
    pair,
    proves,
    small_erp,
    small_sub,
    templates_of_a_run,
)
from tests.test_durable_timers_isolation import _superuser_url, _url_for

_HERE = Path(__file__).parent


@pytest.fixture
def templates() -> Iterator[TemplateDatabases]:
    with templates_of_a_run() as made:
        yield made


@pytest.mark.journey("E11", also=True)
def test_the_reversal_reaches_the_books_first(
    templates: TemplateDatabases, tmp_path: Path
) -> None:
    with (
        pair(templates, tmp_path) as (_, erp),
        proves(DAILY, "reversal_first", "G9"),
    ):
        erp.run("reversal_first")


@pytest.mark.parametrize(
    "variation",
    [
        "unauthorised",
        "missing_field",
        "interrupted_receipt",
        "interrupted_issue_and_reversal",
    ],
)
def test_a_variation_in_the_sub(
    templates: TemplateDatabases, tmp_path: Path, variation: str
) -> None:
    with small_sub(templates, tmp_path / "sub") as sub:
        sub.run(variation)


def test_somebody_unauthorised_in_the_books(
    templates: TemplateDatabases, tmp_path: Path
) -> None:
    """Variation 1 at steps 8 to 10."""
    with pair(templates, tmp_path, vat_account="none") as (_, erp):
        erp.run("unauthorised")


def test_the_month_stays_open_with_vat_on_a_wrong_account(
    templates: TemplateDatabases, tmp_path: Path
) -> None:
    with (
        pair(templates, tmp_path, vat_account="wrong") as (_, erp),
        proves(FIGURES, "vat_on_a_wrong_account", "G9"),
    ):
        erp.run("wrong_vat_account")


def test_the_month_stays_open_with_a_difference_in_what_is_owed(
    templates: TemplateDatabases, tmp_path: Path
) -> None:
    with (
        pair(templates, tmp_path) as (_, erp),
        proves(FIGURES, "owed_differs", "G9"),
    ):
        erp.run("owed_differs")


def test_what_comes_after_the_close(
    templates: TemplateDatabases, tmp_path: Path
) -> None:
    """Into the closed month nothing is posted: a journal by hand is refused, and
    totals told late go where the company's rule says."""
    with pair(templates, tmp_path) as (sub, erp):
        erp.run("transfer")
        erp.run("close")
        erp.run("after_close")
        sub.run("late_sale_and_receipt")
        with proves(DAILY, "late_totals", "G9"):
            erp.run("late_totals")


@pytest.mark.parametrize(
    "variation", ["lost_answer", "interrupted_transfer", "interrupted_close"]
)
def test_an_interrupted_transfer_or_close(
    templates: TemplateDatabases, tmp_path: Path, variation: str
) -> None:
    with pair(templates, tmp_path) as (_, erp), proves(DAILY, variation, "G9"):
        if variation == "interrupted_close":
            erp.run("transfer")
        erp.run(variation)


def test_the_second_company(templates: TemplateDatabases, tmp_path: Path) -> None:
    """One company per installation: a second pair, carried to its own closed
    month. A further ERP, given the second's key, gets nothing from the first's
    Sub, and the first's books are as they were."""
    with (
        pair(templates, tmp_path / "first") as (first_sub, first_erp),
        small_sub(templates, tmp_path / "second" / "sub") as second_sub,
        small_erp(templates, tmp_path / "second" / "erp") as second_erp,
        small_erp(templates, tmp_path / "stranger") as stranger,
    ):
        first_erp.run("transfer")
        second_sub.run("story")
        moved_in(stranger, second_sub, first_erp.said()["port"])
        with proves(DAILY, "second_company", "G1"):
            stranger.run("refused_sender")
        with second_sub.serving() as port:
            connect(second_erp, second_sub, port)
            second_erp.run("transfer")
            second_erp.run("close")
        first_erp.run("again")
        first_erp.run("close")
        assert first_sub.said()["read_key"] != second_sub.said()["read_key"]


@pytest.mark.parametrize("side", ["erp", "sub"])
def test_an_optional_module_switched_off(
    templates: TemplateDatabases, tmp_path: Path, side: str
) -> None:
    """Variation 5: the ERP with Tax switched off once its accounts are set up,
    then the Sub without Template Studio: the same balances, to the closed month."""
    before = ("switch_off",) if side == "sub" else ()
    with pair(templates, tmp_path, before=before) as (_, erp):
        if side == "erp":
            erp.env["DISABLED_FEATURES"] = "tax"
            erp.tell(tax_off=True)
        erp.run("transfer")
        erp.run("close")


def test_accounting_added_later(templates: TemplateDatabases, tmp_path: Path) -> None:
    ini = _HERE / "reference_sub_books.ini"
    with small_sub(templates, tmp_path / "sub") as sub:
        sub.run("more_figures")
        name = database_of(sub.database["DATABASE_URL"])
        staff._upgrade(ini, make_url(_superuser_url()).set(database=name), "heads")
        sub.env["REFERENCE_SUB_BOOKS"] = "1"
        sub.run("accounting_added")


def test_imported_and_exported_records(
    templates: TemplateDatabases, tmp_path: Path
) -> None:
    """Variation 8: the receipt from a file, the files that go out, and on to the
    closed month with the same figures as when typed."""
    with pair(templates, tmp_path, story="files") as (_, erp):
        with proves(DAILY, "imported", "G9"):
            erp.run("transfer")
        erp.run("close")


def _copy_database(source: str, target: str) -> None:
    """``target`` made again as ``source`` stands: a backup put back."""
    server = create_engine(_superuser_url(), isolation_level="AUTOCOMMIT")
    try:
        with server.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{target}" (FORCE)'))
            connection.execute(
                text(f'CREATE DATABASE "{target}" TEMPLATE "{source}" OWNER app_admin')
            )
            for role in ("app_user", "platform_api", "outbox_dispatcher"):
                connection.execute(
                    text(f'GRANT CONNECT ON DATABASE "{target}" TO {role}')
                )
    finally:
        server.dispose()


def _with_its_own_key(
    application: Application, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, str]:
    """A first key made as a server's operator makes it, in place of the
    fixture's own, and given to the application's processes, which check it at
    their start and read the restore mark beside it: what a confirmation after a
    restore checks itself against. Returns what the operator's commands are run
    with."""
    name = database_of(application.database["DATABASE_URL"])
    command = {
        app_keys.DATABASE_ENV_VAR: _url_for(_superuser_url(), name, user="app_admin"),
        app_keys.DIR_ENV_VAR: str(folder),
        app_keys.NAME_ENV_VAR: "reference-erp",
    }
    for variable in (app_keys.DIR_ENV_VAR, app_keys.NAME_ENV_VAR):
        application.database[variable] = command[variable]
    server = create_engine(_url_for(_superuser_url(), name))
    try:
        with server.begin() as connection:
            connection.execute(text("DELETE FROM app_key_checks"))
    finally:
        server.dispose()
    with monkeypatch.context() as patched:
        for variable in (
            settings_crypto.KEYRING_ENV_VAR,
            settings_crypto.KEY_ENV_VAR,
            settings_crypto.KEY_FILE_ENV_VAR,
            app_keys.WEB_FILE_ENV_VAR,
            app_keys.WORKER_FILE_ENV_VAR,
        ):
            patched.delenv(variable, raising=False)
        for variable, value in command.items():
            patched.setenv(variable, value)
        app_keys.create()
    (web,) = json.loads((folder / "web" / "web.keys").read_text())["keys"]
    (worker,) = json.loads((folder / "worker" / "worker.keys").read_text())["keys"]
    application.database["STAFF_ROAD_KEY"] = json.dumps(
        {
            "key_id": web["key_id"],
            "settings_key": web["settings_key"],
            "outside_public": web["outside_public"],
            "outside_private": worker["outside_private"],
        }
    )
    return command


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
        command = _with_its_own_key(erp, tmp_path / "keys", monkeypatch)
        live = database_of(erp.database["DATABASE_URL"])
        backup = f"{live}_ff_backup"
        with sub.serving() as port:
            connect(erp, sub, port)
            _copy_database(live, backup)
            taken_at = datetime.now(UTC).isoformat()
            try:
                erp.run("transfer")
                erp.run("remember")
                _copy_database(backup, live)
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
        _with_its_own_key(sub, keys, monkeypatch)
        sub.run("says_its_restore")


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
        command = _with_its_own_key(sub, keys, monkeypatch)
        sub.run("before_backup")
        live = database_of(sub.database["DATABASE_URL"])
        backup = f"{live}_ff_backup"
        _copy_database(live, backup)
        taken_at = datetime.now(UTC).isoformat()
        try:
            with sub.serving() as port:
                connect(erp, sub, port)
                sub.run("reverse_and_total")
                erp.run("transfer")
                erp.run("remember")
            _copy_database(backup, live)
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
