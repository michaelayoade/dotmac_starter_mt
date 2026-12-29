"""Structural rules for the rating code: no transactions, no product words,
every new table under forced row security, nothing imported but the kernel."""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import dotmac_surveys
from dotmac_surveys import models, rating_reads, ratings
from dotmac_surveys.manifest import module

ROOT = Path(inspect.getfile(ratings)).parent
RATING_FILES = ("ratings.py", "rating_reads.py", "rating_settings_read.py")
MIGRATION = ROOT / "migrations" / "versions" / "sv_0002_ratings.py"


def _tree(name: str) -> ast.Module:
    return ast.parse((ROOT / name).read_text(encoding="utf-8"))


def test_public_names_all_resolve() -> None:
    for name in dotmac_surveys.__all__:
        assert hasattr(dotmac_surveys, name), name
    for name in ratings.__all__ + rating_reads.__all__:
        assert name in dotmac_surveys.__all__ or name == "token_digest", name


def test_no_commit_rollback_or_connection() -> None:
    for name in (*RATING_FILES, "service.py"):
        source = (ROOT / name).read_text(encoding="utf-8")
        for forbidden in (
            ".commit(",
            ".rollback(",
            ".begin(",
            "create_engine",
            "sessionmaker",
            "SessionLocal",
            ".connection(",
            "httpx",
            "requests.",
        ):
            assert forbidden not in source, (name, forbidden)


def test_every_command_takes_a_scope_and_no_session_factory() -> None:
    for fn in (
        ratings.ask_rating,
        ratings.answer_rating,
        ratings.withdraw_rating,
        ratings.expire_due,
        ratings.import_rating,
        ratings.ensure_rating_survey,
        ratings.issue_rating_link,
        ratings.rating_settings,
        ratings.save_rating_settings,
        rating_reads.rating_for,
        rating_reads.rating_rows,
        rating_reads.rating_summary,
        rating_reads.rating_by,
        rating_reads.rating_trend,
    ):
        params = inspect.signature(fn).parameters
        assert next(iter(params)) == "db", fn.__name__
        assert params["scope"].kind is inspect.Parameter.KEYWORD_ONLY, fn.__name__


def test_no_product_words_in_code_strings() -> None:
    """Docstrings may give examples; no code string may name a product subject,
    team or channel: those are the tenant's settings and the caller's data."""
    banned = ("ticket", "work_order", "conversation", "technician", "csat", "inbox")
    for name in (*RATING_FILES, "contracts.py"):
        tree = _tree(name)
        docstrings = {
            id(node.body[0].value)  # type: ignore[attr-defined]
            for node in ast.walk(tree)
            if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef)
            and node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
        }
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstrings
            ):
                assert not any(word in node.value.lower() for word in banned), (
                    name,
                    node.value,
                )


def test_only_the_kernel_sqlalchemy_and_the_standard_library_are_imported() -> None:
    allowed = {"dotmac_kernel", "sqlalchemy", "dotmac_surveys", "__future__"}
    for name in (*RATING_FILES, "contracts.py", "models.py"):
        for node in ast.walk(_tree(name)):
            if isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".")[0]
                assert root in allowed or root in _STDLIB, (name, node.module)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    assert root in allowed or root in _STDLIB, (name, alias.name)


_STDLIB = {
    "collections",
    "dataclasses",
    "datetime",
    "decimal",
    "enum",
    "hashlib",
    "re",
    "secrets",
    "typing",
    "uuid",
    "zoneinfo",
}


def test_no_event_or_ports_surface_is_declared() -> None:
    """Sub consumes no rating event yet, so none is declared (Starter's rule)."""
    assert not module.outbox_event_types
    assert not hasattr(dotmac_surveys, "RatingPorts")


def test_the_manifest_lists_every_table() -> None:
    assert module.tables == models.TENANT_TABLES
    assert "rating_settings" in module.tables


def test_every_model_is_tenant_scoped_with_tenant_composite_links() -> None:
    for model in models.TENANT_MODELS:
        table = model.__table__
        assert table.c["tenant_id"].nullable is False, model.__name__
        names = {c.name for c in table.constraints if c.name}
        assert f"uq_{table.name}_tenant_id_id" in names or any(
            n.startswith("uq_") and "tenant_id_id" in n for n in names
        ), model.__name__
        for fk in table.foreign_key_constraints:
            if any(
                e.target_fullname.startswith(f"{models.SCHEMA}.") for e in fk.elements
            ):
                assert "tenant_id" in fk.column_keys


def test_the_new_table_has_forced_row_security_and_no_delete_right() -> None:
    source = MIGRATION.read_text(encoding="utf-8")
    assert (
        "ALTER TABLE mod_surveys.rating_settings ENABLE ROW LEVEL SECURITY;" in source
    )
    assert "ALTER TABLE mod_surveys.rating_settings FORCE ROW LEVEL SECURITY;" in source
    assert "tenant_id = public.app_current_tenant_id()" in source
    assert (
        "GRANT SELECT, INSERT, UPDATE ON mod_surveys.rating_settings TO app_user"
        in source
    )
    assert "DELETE ON mod_surveys.rating_settings" not in source


def test_changes_to_released_tables_are_empty_able_or_defaulted() -> None:
    """Every column added by sv_0002 to a released table is nullable or carries a
    server default, so a direct writer of the released shape keeps working."""
    tree = ast.parse(MIGRATION.read_text(encoding="utf-8"))
    up = next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "upgrade"
    )
    checked = 0
    for node in ast.walk(up):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "Column"
            and node.args
            and isinstance(node.args[0], ast.Constant)
        ):
            keywords = {k.arg: k.value for k in node.keywords}
            name = node.args[0].value
            if name in {"id", "tenant_id", "created_at", "updated_at"}:
                continue
            nullable = keywords.get("nullable")
            if isinstance(nullable, ast.Constant) and nullable.value is True:
                checked += 1
                continue
            assert "server_default" in keywords, name
            checked += 1
    assert checked >= 20
