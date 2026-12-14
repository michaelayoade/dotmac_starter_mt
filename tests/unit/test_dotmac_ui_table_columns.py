"""Portable column picker contract and reference table adoption."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import dotmac_ui
import pytest
from jinja2 import Environment, FileSystemLoader, StrictUndefined

ROOT = Path(__file__).resolve().parents[2]


def test_picker_is_inert_and_escapes_its_table_key() -> None:
    env = Environment(
        loader=FileSystemLoader(str(dotmac_ui.template_dir())),
        autoescape=True,
        undefined=StrictUndefined,
    )
    template = env.get_template(dotmac_ui.TABLE_COLUMN_PICKER.template)
    macro = template.module.table_column_picker
    rendered = str(macro('customers" onclick="alert(1)'))
    assert 'data-dmui-table-picker="customers&#34; onclick=&#34;alert(1)"' in rendered
    assert 'aria-label="Visible columns"' in rendered
    assert "<script" not in rendered


def test_picker_script_is_a_published_versioned_asset() -> None:
    relpath = dotmac_ui.TABLE_COLUMNS_RELPATH
    assert (dotmac_ui.static_dir() / relpath).is_file()
    assert dotmac_ui.table_columns_url().startswith(f"/static/{relpath}?v=")
    manifest = dotmac_ui.asset_manifest()
    assert relpath in {asset["path"] for asset in manifest["assets"]}


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is unavailable")
def test_selection_defaults_to_five_and_allows_hiding_actions() -> None:
    script = dotmac_ui.static_dir() / dotmac_ui.TABLE_COLUMNS_RELPATH
    program = (
        "const {resolveSelection} = require(process.argv[1]);"
        "const columns = ["
        "{key:'a'},{key:'b'},{key:'c'},{key:'d'},{key:'e'},"
        "{key:'f'},{key:'actions',defaultVisible:true}];"
        "console.log(JSON.stringify(["
        "resolveSelection(columns,null),"
        "resolveSelection(columns,['f','unknown']),"
        "resolveSelection(columns,[]),"
        "resolveSelection(columns,['a','b','c','d','e','f','actions'])]));"
    )
    node = shutil.which("node")
    assert node is not None  # skipif above covers hosts without Node.
    result = subprocess.run(  # noqa: S603 - fixed program and local package asset
        [node, "-e", program, str(script)],
        check=True,
        capture_output=True,
        text=True,
    )
    default, chosen, empty, all_columns = json.loads(result.stdout)
    assert len(default) == 5
    assert set(default) == {"a", "b", "c", "d", "actions"}
    assert chosen == ["f"]
    assert empty == default
    assert len(all_columns) == 7


def test_every_reference_table_has_a_stable_picker_key() -> None:
    roots = (ROOT / "app", ROOT / "packages")
    for root in roots:
        for template in root.rglob("*.html"):
            source = template.read_text(encoding="utf-8")
            for table in re.findall(r"<table\b[^>]*>", source, re.DOTALL):
                assert "data-dmui-table=" in table, template
                assert "<thead" in source or "table_header(" in source, template
                key = re.search(r'data-dmui-table="([a-z0-9-]+)"', table)
                assert key is not None, template
                assert f'table_column_picker("{key.group(1)}")' in source, template
