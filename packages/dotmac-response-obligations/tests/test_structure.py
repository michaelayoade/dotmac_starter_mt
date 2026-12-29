"""Rules about the package itself, read from its source."""

from __future__ import annotations

import ast
import inspect
import re
from pathlib import Path

import dotmac_response_obligations as package
from dotmac_response_obligations import models, service
from dotmac_response_obligations.manifest import module

ROOT = Path(inspect.getfile(package)).parent
PACKAGE = ROOT.parents[1]


def _sources():
    for path in ROOT.rglob("*.py"):
        yield path, path.read_text(encoding="utf-8")


def test_no_commit_rollback_connection_or_clock_read() -> None:
    forbidden_calls = {"commit", "rollback", "connect", "begin", "create_engine", "utcnow", "now", "today", "time"}
    offenders = []
    for path, source in _sources():
        if "migrations" in path.parts or path.name == "reference.py":
            continue
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Call):
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if name in forbidden_calls:
                    offenders.append((path.name, name, node.lineno))
    assert not offenders, offenders


def test_the_service_reads_no_time_from_the_machine() -> None:
    source = inspect.getsource(service)
    for text in ("datetime.now", "datetime.utcnow", "time.time", "func.now", "date.today"):
        assert text not in source, text


def test_nothing_names_an_authority_or_a_status_word() -> None:
    """Stop reasons, hours and lists are data. The package never names a
    reporting authority, and the service never names a ticket status."""
    banned = rf"\b{'n' + 'cc'}\b|{'regul' + 'ator'}"
    for path in PACKAGE.rglob("*"):
        if path.is_file() and path.suffix in {".py", ".md", ".toml", ".json"} and "__pycache__" not in path.parts:
            assert not re.search(banned, path.read_text(encoding="utf-8"), re.I), path
    text = inspect.getsource(service).lower()
    for word in ("waiting_on_customer", "on_hold", "pending", "lastmile", "site_under"):
        assert word not in text, word


def test_no_address_literals_in_the_package() -> None:
    pattern = re.compile(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b")
    for path in PACKAGE.rglob("*"):
        if path.is_file() and path.suffix in {".py", ".md", ".toml", ".json"} and "__pycache__" not in path.parts:
            assert not pattern.search(path.read_text(encoding="utf-8")), path


def test_every_command_takes_a_session_and_a_scope() -> None:
    commands = [
        service.save_policy, service.set_stops, service.set_target, service.start_clock,
        service.apply_stop, service.finish_clock, service.cancel_clock, service.start_round,
        service.change_due, service.retarget, service.run_due, service.import_clock,
    ]
    for command in commands:
        params = list(inspect.signature(command).parameters.values())
        assert params[0].name == "db"
        assert params[1].kind is inspect.Parameter.KEYWORD_ONLY and params[1].name == "scope"


def test_the_public_names_all_resolve() -> None:
    for name in package.__all__:
        assert getattr(package, name) is not None, name


def test_the_manifest_lists_every_table_and_the_migration_forces_row_security() -> None:
    assert tuple(module.tables) == models.TENANT_TABLES
    assert "sla_policy_stops" in module.tables
    assert module.platform_tables == ()
    for name in module.tables:
        table = models.metadata_table(name)
        assert table.c.tenant_id.nullable is False
        uniques = {
            tuple(c.name for c in constraint.columns)
            for constraint in table.constraints
            if constraint.__class__.__name__ == "UniqueConstraint"
        }
        assert ("tenant_id", "id") in uniques
    migration = (ROOT / "migrations/versions/ro_0002_clock_rework.py").read_text()
    assert "FORCE ROW LEVEL SECURITY" in migration and "sla_policy_stops_tenant_isolation" in migration


def test_the_second_revision_sits_after_the_first() -> None:
    first = (ROOT / "migrations/versions/ro_0001_response_obligations.py").read_text()
    second = (ROOT / "migrations/versions/ro_0002_clock_rework.py").read_text()
    assert 'down_revision = "ro_0001_response_obligations"' in second
    assert "ro_0002" not in first


def test_new_columns_on_released_tables_are_empty_able_or_defaulted() -> None:
    """Read from the live catalog by the migration test; here, from the models."""
    added = {
        "sla_policies": {"match_order", "warning_seconds", "measure_without_target", "retarget_on_change", "first_response_enabled", "version"},
        "sla_targets": {"list_code", "match_kind", "match_ref", "no_target"},
        "sla_clocks": {"round", "due_source", "target_seconds", "warning_seconds", "due_revision", "next_check_at", "due_set_by"},
        "sla_clock_pauses": {"resumed_by_settlement"},
        "sla_observations": {"due_revision"},
    }
    for table, names in added.items():
        for name in names:
            column = models.metadata_table(table).c[name]
            assert column.nullable or column.server_default is not None, (table, name)
