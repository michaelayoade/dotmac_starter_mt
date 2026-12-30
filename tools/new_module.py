"""Make a new module from a definition.

    python tools/new_module.py definition.toml            # says what it would write
    python tools/new_module.py definition.toml --write

The definition::

    code = "example_things"          # lasting name of the module
    name = "Example things"
    prefix = "xt"                    # migration prefix

    [[record]]
    code = "thing"                   # lasting name of the record kind
    name = "Thing"
    table = "things"
    title = "name"                   # the field a record is called by
      [[record.field]]
      name = "name"
      label = "Name"
      type = "text"                  # see TYPES
      length = 160
      required = true

It writes a package with the definition, the manifest (pages, API, lists and
rights come from it), the first migration step and a test, and adds the module's
row to the kernel's namespace list. It never writes over anything. Which app
composes the module is the app's choice and is left to it.
"""

from __future__ import annotations

import argparse
import importlib
import keyword
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
NAMESPACES = ROOT / "packages/dotmac-kernel/src/dotmac_kernel/namespaces.py"
#: type -> the Python type it holds
TYPES = {
    "text": "str",
    "long_text": "str",
    "choice": "str",
    "flag": "bool",
    "day": "date",
    "moment": "datetime",
    "whole": "int",
    "percentage": "Decimal",
    "link": "UUID",
}
_CODE = re.compile(r"[a-z][a-z0-9_]{1,39}")
_RESERVED = ("id", "tenant_id", "created_at", "updated_at", "metadata")
#: Words SQL keeps for itself; a check written with one would not read.
_SQL_WORDS = frozenset(
    "all and any array as asc between both case check collate column constraint "
    "create current_user default desc distinct do else end except false fetch "
    "for foreign from grant group having in initially intersect into leading "
    "limit not null offset on only or order placing primary references returning "
    "select session_user some table then to trailing true union unique user "
    "using when where window with".split()
)


class Refused(SystemExit):
    pass


def _name(value: object, what: str) -> str:
    text = str(value or "")
    if not _CODE.fullmatch(text) or keyword.iskeyword(text):
        raise Refused(f"{what}: small letters, digits and _ ({text!r})")
    return text


def _said(value: object, what: str) -> str:
    text = str(value or "").strip()
    if not text or len(text) > 120 or not text.isprintable():
        raise Refused(f"{what}: a short plain text")
    return text


def read(path: Path) -> dict[str, Any]:
    """The definition, checked; anything it cannot make is refused."""
    said = tomllib.loads(path.read_text("utf-8"))
    code = _name(said.get("code"), "code")
    records = said.get("record") or []
    if not records:
        raise Refused("a module has at least one record")
    kinds = [_name(r.get("code"), "record code") for r in records]
    tables = [_name(r.get("table"), "record table") for r in records]
    if len(set(kinds)) != len(kinds) or len(set(tables)) != len(tables):
        raise Refused("record codes and tables are each used once")
    for record in records:
        record["name"] = _said(record.get("name"), "record name")
        fields = record.get("field") or []
        names = [_name(f.get("name"), "field name") for f in fields]
        if len(set(names)) != len(names) or set(names) & {*_RESERVED, *_SQL_WORDS}:
            raise Refused(f"{record['code']}: field names are each new")
        record["title"] = record.get("title", "name")
        if record["title"] not in names:
            raise Refused(f"{record['code']}: title names one of its fields")
        for field in fields:
            field["label"] = _said(field.get("label"), "field label")
            if field.get("type") not in TYPES:
                raise Refused(f"{field['name']}: type is one of {', '.join(TYPES)}")
            if field["type"] == "link" and field.get("to") not in kinds:
                raise Refused(f"{field['name']}: `to` names a record of this module")
            if field["type"] == "choice":
                values = field.get("values") or []
                if not values or len(set(values)) != len(values):
                    raise Refused(f"{field['name']}: `values` lists each choice once")
                for value in values:
                    _name(value, "choice value")
    return {
        "code": code,
        "name": _said(said.get("name"), "name"),
        "prefix": _name(said.get("prefix"), "prefix"),
        "record": records,
    }


def _class(code: str) -> str:
    return "".join(part.capitalize() for part in code.split("_"))


def _uses(record: dict[str, Any], field: dict[str, Any]) -> str:
    """Where a field shows: asked on making and changing, in the list unless
    long, on the page and in a file."""
    asked = "Use.CREATE | Use.CHANGE | Use.FILE"
    if field["name"] == record["title"]:
        return f"Use.LIST | Use.SEARCH | {asked}"
    if field["type"] == "text":
        return f"Use.LIST | {asked}"
    if field["type"] == "long_text":
        return f"Use.PAGE | {asked}"
    return f"Use.LIST | Use.FILTER | {asked}"


def _field_line(record: dict[str, Any], field: dict[str, Any]) -> str:
    kind, name, label = field["type"], field["name"], repr(field["label"])
    holds, uses = TYPES[kind], _uses(record, field)
    required = bool(field.get("required")) or kind == "flag"
    if not required:
        holds += " | None"
    if kind == "text":
        call = f"text({label}, {int(field.get('length', 160))}, uses={uses})"
    elif kind == "long_text":
        call = f"text({label}, uses={uses})"
    elif kind == "choice":
        chosen = f"{_class(record['code'])}{_class(name)}"
        call = f"choice({label}, {chosen}, uses={uses})"
    elif kind == "flag":
        default = bool(field.get("default", False))
        call = f"flag({label}, {default}, uses={uses})"
    elif kind == "link":
        call = f"link({field['to']!r}, {label}, uses={uses})"
    else:
        call = f"{kind}({label}, uses={uses})"
    return f"    {name}: Mapped[{holds}] = {call}"


def models_text(definition: dict[str, Any]) -> str:
    code = definition["code"]
    records = definition["record"]
    used = {"EVERYONE_WITH_THE_RIGHT", "Record", "Use", "kind", "none"}
    classes: list[str] = []
    for record in records:
        for field in record["field"]:
            kind = field["type"]
            used.add("text" if kind == "long_text" else kind)
            if kind == "choice":
                body = "\n".join(f'    {v.upper()} = "{v}"' for v in field["values"])
                classes.append(
                    f"class {_class(record['code'])}{_class(field['name'])}"
                    f"(enum.StrEnum):\n{body}"
                )
    held = {TYPES[f["type"]] for r in records for f in r["field"]}
    imports = ["from __future__ import annotations", ""]
    if classes:
        imports.append("import enum")
    stamps = [n for n in ("date", "datetime") if n in held]
    if stamps:
        imports.append(f"from datetime import {', '.join(stamps)}")
    if "Decimal" in held:
        imports.append("from decimal import Decimal")
    if "UUID" in held:
        imports.append("from uuid import UUID")
    names = sorted(used, key=lambda n: (not n.isupper(), not n[0].isupper(), n))
    imports += [
        "",
        "from dotmac_kernel.doctype import (",
        *(f"    {n}," for n in names),
        ")",
        "from dotmac_kernel.namespaces import module_schema, schema_table_args",
        "from sqlalchemy.orm import Mapped",
        "",
        f'SCHEMA = module_schema("{code}")',
    ]
    for record in records:
        lines = [
            f"class {_class(record['code'])}(Record):",
            f'    __tablename__ = "{record["table"]}"',
            "    __table_args__ = (schema_table_args(SCHEMA),)",
            "    __kind__ = kind(",
            f'        "{record["code"]}",',
            f"        {record['name']!r},",
            f'        read="{code}.{record["code"]}.read",',
            f'        change="{code}.{record["code"]}.change",',
            '        lifecycle=none("made and changed"),',
            "        sees=EVERYONE_WITH_THE_RIGHT,",
            f'        title="{record["title"]}",',
            "    )",
            *(_field_line(record, f) for f in record["field"]),
        ]
        classes.append("\n".join(lines))
    tables = ", ".join(f'"{r["table"]}"' for r in records)
    classes.append(f"TENANT_TABLES = ({tables},)")
    head = f'"""The records of {definition["name"]}, said once."""\n\n'
    return head + "\n".join(imports) + "\n\n\n" + "\n\n\n".join(classes) + "\n"


def manifest_text(definition: dict[str, Any]) -> str:
    code = definition["code"]
    models = ", ".join(_class(r["code"]) for r in definition["record"])
    return f'''"""{definition["name"]}: everything comes from its records."""

from __future__ import annotations

from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)

from dotmac_{code}.models import TENANT_TABLES, {models}

module = module_manifest(
    *(resource(model) for model in ({models},)),
    code="{code}",
    version="0.1.0a1",
    core=False,
    short_code="{code}",
    migration_prefix="{definition["prefix"]}",
    migration_branch="{code}",
    tables=TENANT_TABLES,
    requires=(TENANT_SCOPE_CATALOG_V1.name, MODULE_DATABASE_ROLES_V1.name),
)

__all__ = ["module"]
'''


def migration_text(definition: dict[str, Any], models: Any) -> str:
    """Rendered by Alembic from the classes themselves; no database is asked."""
    from dotmac_kernel.doctype import protection_sql

    from alembic.autogenerate import render_python_code
    from alembic.migration import MigrationContext
    from alembic.operations import ops

    schema = f"mod_{definition['code']}"
    made: list[Any] = []
    tables = [t for t in models.Record.metadata.sorted_tables if t.schema == schema]
    for table in tables:
        create = ops.CreateTableOp.from_table(table)
        # What the class keeps about itself is no part of the table.
        create.kw.pop("info", None)
        create.info = {}
        made.append(create)
        made += [
            ops.CreateIndexOp.from_index(index)
            for index in sorted(table.indexes, key=lambda i: str(i.name))
        ]
        made += [ops.ExecuteSQLOp(statement) for statement in protection_sql(table)]
    body = render_python_code(
        ops.UpgradeOps(ops=made),
        migration_context=MigrationContext.configure(dialect_name="postgresql"),
    )
    drops = "\n".join(
        f'    op.drop_table("{t.name}", schema="{schema}")' for t in reversed(tables)
    )
    revision = f"{definition['prefix']}_0001_{definition['code']}"[:32]
    return f'''"""{definition["name"]}: the first tables.

Revision ID: {revision}
Revises: (lineage root)
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "{revision}"
down_revision = None
branch_labels = ("{definition["code"]}",)
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.execute("CREATE SCHEMA IF NOT EXISTS {schema}")
    op.execute("REVOKE ALL ON SCHEMA {schema} FROM PUBLIC")
    op.execute("GRANT USAGE ON SCHEMA {schema} TO app_user, app_admin")
    {body.strip()}


def downgrade() -> None:
{drops}
    op.execute("DROP SCHEMA IF EXISTS {schema}")
'''


def ledger_text(definition: dict[str, Any], current: str) -> str:
    code, prefix = definition["code"], definition["prefix"]
    for given in (f'owner="{code}"', f'prefix="{prefix}"', f'branch_label="{code}"'):
        if given in current:
            raise Refused(f"the namespace list already has {given}")
    constant = f"{code.upper()}_MIGRATION_OWNER"
    start = current.index("\nMIGRATION_OWNER_LEDGER")
    end = current.index("\n)\n", start)
    return (
        current[:start]
        + f"""
{constant}: Final[MigrationOwner] = MigrationOwner(
    owner="{code}",
    prefix="{prefix}",
    branch_label="{code}",
    db_schema=module_schema("{code}"),
)
"""
        + current[start:end]
        + f"\n    {constant},"
        + current[end:]
    )


def files(definition: dict[str, Any]) -> dict[str, str]:
    code, name = definition["code"], definition["name"]
    package = f"dotmac-{code.replace('_', '-')}"
    source = f"src/dotmac_{code}"
    return {
        "pyproject.toml": f"""[tool.poetry]
name = "{package}"
version = "0.1.0a1"
description = "{name.replace('"', "")}"
authors = ["DotMac"]
readme = "README.md"
packages = [{{ include = "dotmac_{code}", from = "src" }}]
include = [
    {{ path = "{source}/py.typed", format = ["sdist", "wheel"] }},
    {{ path = "{source}/migrations/**/*", format = ["sdist", "wheel"] }},
]

[tool.poetry.dependencies]
python = ">=3.11,<3.14"
dotmac-kernel = ">=0.1.0a115"
sqlalchemy = "^2.0"

[build-system]
requires = ["poetry-core"]
build-backend = "poetry.core.masonry.api"
""",
        "README.md": f"# {package}\n\n{name}.\n",
        "CHANGELOG.md": "# Changelog\n\n## 0.1.0a1 (unreleased, not tested)\n",
        "definition.toml": "",
        f"{source}/__init__.py": (
            f"from dotmac_{code}.manifest import module\n\n" '__all__ = ["module"]\n'
        ),
        f"{source}/py.typed": "",
        f"{source}/models.py": models_text(definition),
        f"{source}/manifest.py": manifest_text(definition),
        f"{source}/migrations/__init__.py": "",
        f"{source}/migrations/versions/__init__.py": "",
        f"tests/test_{code}_module.py": f'''"""The module as declared."""

from __future__ import annotations

from dotmac_{code} import module
from dotmac_{code}.models import TENANT_TABLES


def test_every_table_is_declared_and_every_record_has_two_rights() -> None:
    assert set(module.tables) == set(TENANT_TABLES)
    codes = {{right.code for right in module.permissions}}
    for kind in ({", ".join(repr(r["code"]) for r in definition["record"])},):
        assert {{f"{code}.{{kind}}.read", f"{code}.{{kind}}.change"}} <= codes
''',
    }


def _sign_ledger() -> None:
    """The namespace list carries its own digest; the new row changes it."""
    from dotmac_kernel import namespaces

    text = NAMESPACES.read_text("utf-8")
    old = f'"{namespaces.MIGRATION_OWNER_LEDGER_DIGEST}"'
    new = f'"{namespaces.migration_owner_ledger_digest()}"'
    if text.count(old) != 1:
        raise Refused("the namespace list's digest was not found once")
    NAMESPACES.write_text(text.replace(old, new), "utf-8")


def make(path: Path, *, write: bool) -> list[str]:
    definition = read(path)
    code = definition["code"]
    folder = ROOT / "packages" / f"dotmac-{code.replace('_', '-')}"
    if folder.exists():
        raise Refused(f"{folder.relative_to(ROOT)} already exists")
    ledger = ledger_text(definition, NAMESPACES.read_text("utf-8"))
    made = files(definition)
    made["definition.toml"] = path.read_text("utf-8")
    revision = f"{definition['prefix']}_0001_{code}"[:32]
    step = f"src/dotmac_{code}/migrations/versions/{revision}.py"
    listed = [str((folder / n).relative_to(ROOT)) for n in (*made, step)]
    if not write:
        return listed
    before = NAMESPACES.read_text("utf-8")
    try:
        for name, text in made.items():
            target = folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, "utf-8")
        NAMESPACES.write_text(ledger, "utf-8")
        sys.path[:0] = [str(p) for p in (ROOT / "packages").glob("*/src")]
        _sign_ledger()
        models = importlib.import_module(f"dotmac_{code}.models")
        (folder / step).write_text(migration_text(definition, models), "utf-8")
        if formatter := shutil.which("ruff"):
            subprocess.run([formatter, "format", str(folder)], check=False)  # noqa: S603
    except BaseException:
        # Half a module is worse than none; only what was made here is removed.
        NAMESPACES.write_text(before, "utf-8")
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return listed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="new_module")
    parser.add_argument("definition", type=Path)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    listed = make(args.definition, write=args.write)
    print("wrote:" if args.write else "would write:")
    print("\n".join(f"  {name}" for name in listed))
    return 0


if __name__ == "__main__":  # pragma: no cover - command entry point
    raise SystemExit(main())
