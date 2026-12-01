"""Config trust, the globals filter, evidence round trip and the CLI surface."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from dotmac_deployment_foundation.recovery import CatalogEvidence
from dotmac_recovery_postgres import errors
from dotmac_recovery_postgres.catalog import (
    components_to_evidence,
    derive_closure_names,
    evidence_to_components,
    shape_evidence,
)
from dotmac_recovery_postgres.cli import build_parser, main
from dotmac_recovery_postgres.config import load_config
from dotmac_recovery_postgres.globals_filter import filter_globals
from rpg_support import catalog_fixture

GOOD = """\
schema = "RecoveryPostgresConfig.v1"
bundle_root = "/var/lib/example/bundles"
serving_container = "serving-db"
database = "appdb"
"""


def write(path: Path, text: str, mode: int = 0o600) -> Path:
    path.write_text(text)
    path.chmod(mode)
    return path


def test_config_loads_when_owned_by_the_trusted_owner_and_not_writable(tmp_path):
    cfg = load_config(write(tmp_path / "c.toml", GOOD), trusted_uid=os.getuid())
    assert cfg.database == "appdb"
    assert "serving-db" in cfg.denied_names


def test_config_owned_by_someone_else_is_refused(tmp_path):
    with pytest.raises(errors.RecoveryRefused) as raised:
        load_config(write(tmp_path / "c.toml", GOOD), trusted_uid=os.getuid() + 1)
    assert raised.value.code == errors.CONFIG_UNTRUSTED


def test_config_writable_by_group_or_world_is_refused(tmp_path):
    path = write(tmp_path / "c.toml", GOOD, mode=0o664)
    with pytest.raises(errors.RecoveryRefused) as raised:
        load_config(path, trusted_uid=os.getuid())
    assert raised.value.code == errors.CONFIG_UNTRUSTED


def test_config_unknown_keys_and_wrong_schema_are_refused(tmp_path):
    for text in (GOOD + 'surprise = "x"\n', GOOD.replace("v1", "v9")):
        with pytest.raises(errors.RecoveryRefused) as raised:
            load_config(write(tmp_path / "c.toml", text), trusted_uid=os.getuid())
        assert raised.value.code == errors.CONFIG_INVALID
        (tmp_path / "c.toml").unlink()


def test_config_refuses_a_version_table_that_is_not_an_identifier(tmp_path):
    text = GOOD + 'migration_version_tables = ["alembic_version; DROP TABLE x"]\n'
    with pytest.raises(errors.RecoveryRefused) as raised:
        load_config(write(tmp_path / "c.toml", text), trusted_uid=os.getuid())
    assert raised.value.code == errors.CONFIG_INVALID


def test_the_default_config_path_has_no_override_in_the_environment(monkeypatch):
    # Nothing in the environment selects a config: the command line carries
    # `--config`, an operator tool's explicit input, and the bindings factory
    # reads the fixed constant only.
    monkeypatch.setenv("RECOVERY_POSTGRES_CONFIG", "/elsewhere/evil.toml")
    from dotmac_recovery_postgres import config, session

    assert (
        str(config.DEFAULT_CONFIG_PATH) == "/etc/dotmac-recovery-postgres/config.toml"
    )
    assert "environ" not in Path(session.__file__).read_text()
    assert "getenv" not in Path(config.__file__).read_text()


CLOSURE = frozenset({"app_admin", "app_group", "app_user"})


def test_globals_filter_refuses_a_statement_it_does_not_know():
    dump = catalog_fixture.GLOBALS + "CREATE TABLESPACE ts LOCATION '/x';\n"
    with pytest.raises(errors.RecoveryRefused) as raised:
        filter_globals(dump, closure=CLOSURE, database="appdb")
    assert raised.value.code == errors.GLOBALS_UNSUPPORTED


def test_globals_filter_refuses_a_password_clause():
    dump = catalog_fixture.GLOBALS.replace(
        "ALTER ROLE app_user WITH NOSUPERUSER",
        "ALTER ROLE app_user WITH PASSWORD 'SCRAM-SHA-256$4096:x' NOSUPERUSER",
    )
    with pytest.raises(errors.RecoveryRefused) as raised:
        filter_globals(dump, closure=CLOSURE, database="appdb")
    assert raised.value.code == errors.GLOBALS_UNSUPPORTED


def test_globals_filter_refuses_when_the_closure_is_not_defined_by_the_dump():
    with pytest.raises(errors.RecoveryRefused) as raised:
        filter_globals(
            catalog_fixture.GLOBALS,
            closure=CLOSURE | {"role_created_after_the_dump"},
            database="appdb",
        )
    assert raised.value.code == errors.GLOBALS_MISMATCH


def test_globals_filter_keeps_a_per_database_setting_only_for_its_own_database():
    dump = (
        catalog_fixture.GLOBALS
        + "ALTER ROLE app_user IN DATABASE appdb SET x.y TO 'z';\n"
    )
    kept = filter_globals(dump, closure=CLOSURE, database="appdb").sql.decode()
    assert "IN DATABASE appdb" in kept
    assert "IN DATABASE otherdb" not in kept


def test_the_closure_ignores_another_products_role_that_joins_our_group():
    names, supers = derive_closure_names(catalog_fixture.facts())
    assert names == CLOSURE
    assert supers == ("postgres",)


def test_evidence_round_trips_through_the_thirteen_components():
    facts, effective = catalog_fixture.facts(), catalog_fixture.effective()
    shaped = shape_evidence(facts, effective, closure=CLOSURE)
    components = evidence_to_components(shaped.evidence)
    # (database dump and role closure come from elsewhere)
    assert len(components) == 11
    from dotmac_deployment_foundation.recovery import BundleComponent

    rebuilt = components_to_evidence(components)
    assert isinstance(rebuilt, CatalogEvidence)
    assert rebuilt == shaped.evidence
    assert BundleComponent.DATABASE_DUMP not in components


def test_a_superuser_is_never_in_the_evidence():
    shaped = shape_evidence(
        catalog_fixture.facts(), catalog_fixture.effective(), closure=CLOSURE
    )
    assert "postgres" not in shaped.evidence.role_names
    assert shaped.excluded_superusers == ("postgres",)


def test_tablespace_objects_refuse():
    doc = catalog_fixture.facts()
    doc["tablespace_objects"] = 2
    with pytest.raises(errors.RecoveryRefused) as raised:
        shape_evidence(doc, catalog_fixture.effective(), closure=CLOSURE)
    assert raised.value.code == errors.TABLESPACE_UNSUPPORTED


def test_cli_help_names_both_commands():
    text = build_parser().format_help()
    assert "capture" in text and "verify-restored" in text
    result = subprocess.run(  # noqa: S603  # nosec B603 -- fixed argv
        [sys.executable, "-m", "dotmac_recovery_postgres.cli", "capture", "--help"],
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0
    assert b"--apply" in result.stdout and b"DRY RUN" in result.stdout.upper()


def test_cli_refuses_in_an_environment_with_a_foreign_bindings_distribution(
    tmp_path, monkeypatch, capsys
):
    from types import SimpleNamespace

    from dotmac_recovery_postgres import environment

    foreign = SimpleNamespace(name="x", dist=SimpleNamespace(name="an-agents-bindings"))
    monkeypatch.setattr(
        environment.importlib.metadata, "entry_points", lambda group: [foreign]
    )
    code = main(
        ["--config", str(tmp_path / "none.toml"), "capture", "--descriptor", "d"]
    )
    assert code == 1
    assert errors.ENVIRONMENT_NOT_DEDICATED in capsys.readouterr().err


def test_verify_restored_requires_a_descriptor_or_an_explicit_opt_out(capsys):
    from dotmac_recovery_postgres.cli import build_parser

    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["verify-restored", "--manifest", "m", "--database", "d"])
    args = parser.parse_args(
        [
            "verify-restored",
            "--manifest",
            "m",
            "--database",
            "d",
            "--no-isolation-checks",
        ]
    )
    assert args.no_isolation_checks and args.descriptor is None
    with pytest.raises(SystemExit):
        parser.parse_args(
            ["verify-restored", "--manifest", "m", "--database", "d",
             "--descriptor", "x", "--no-isolation-checks"]
        )  # fmt: skip


def test_only_native_x25519_recipients_are_accepted(tmp_path):
    from dotmac_recovery_postgres.config import read_single_recipient

    path = tmp_path / "r.txt"
    for bad in (
        "age1yubikey1" + "q" * 50,  # a plugin recipient
        "age1" + "q" * 57,
        "age1" + "b" * 58,  # 'b' is outside the bech32 alphabet
        "ssh-ed25519 AAAA",
    ):
        path.write_text(bad + "\n")
        path.chmod(0o600)
        with pytest.raises(errors.RecoveryRefused):
            read_single_recipient(path, trusted_uid=os.getuid())
    path.write_text("# comment\nage1" + "q" * 58 + "\n")
    assert read_single_recipient(path, trusted_uid=os.getuid()).startswith("age1")
