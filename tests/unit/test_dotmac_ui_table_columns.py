"""Portable column picker contract and reference table adoption."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from html import unescape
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
    rendered = str(
        macro(
            'customers" onclick="alert(1)', columns=[{"key": "name", "label": "Name"}]
        )
    )
    assert 'data-dmui-table-picker="customers&#34; onclick=&#34;alert(1)"' in rendered
    assert 'aria-label="Visible columns"' in rendered
    assert "<script" not in rendered
    catalog = re.search(r'data-dmui-columns="([^"]+)"', rendered)
    assert catalog is not None
    assert json.loads(unescape(catalog.group(1))) == [{"key": "name", "label": "Name"}]


def test_picker_script_is_a_published_versioned_asset() -> None:
    relpath = dotmac_ui.TABLE_COLUMNS_RELPATH
    assert (dotmac_ui.static_dir() / relpath).is_file()
    assert dotmac_ui.table_columns_url().startswith(f"/static/{relpath}?v=")
    manifest = dotmac_ui.asset_manifest()
    assert relpath in {asset["path"] for asset in manifest["assets"]}


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is unavailable")
def test_catalog_reveal_order_restore_and_fixed_cells() -> None:
    script = dotmac_ui.static_dir() / dotmac_ui.TABLE_COLUMNS_RELPATH
    program = r"""
const {resolveSelection, displayKeys, apply} = require(process.argv[1]);
const columns = [
  {key:'select',kind:'selection'}, {key:'a',defaultVisible:true},
  {key:'b',defaultVisible:true}, {key:'c',defaultVisible:true},
  {key:'d',defaultVisible:true}, {key:'e',defaultVisible:true},
  {key:'f'}, {key:'actions',kind:'actions'}
];
function row(empty) {
  const cells = empty ? [{colSpan:columns.length, hidden:false,
    hasAttribute(name){return name === 'data-dmui-full-span' && !!this.full;},
    setAttribute(){this.full=true;}}] : columns.map(c => ({key:c.key,hidden:false}));
  return {cells,appendChild(cell){
    this.cells.splice(this.cells.indexOf(cell),1);this.cells.push(cell);
  }};
}
function table() {
  return {rows:[row(false),row(false),row(true)],
    classList:{toggle(){},add(){}}};
}
function visible(r) { return r.cells.filter(c => !c.hidden).map(c => c.key); }
const initial = resolveSelection(columns,null);
const first = table(); apply(first,columns,initial);
const chosen = resolveSelection(columns,['f','b','a','unknown','actions']);
apply(first,columns,chosen);
first.rows.splice(2, 0, row(false)); // htmx replaced a body row in the same table
apply(first,columns,chosen);
const afterSwap = table(); apply(afterSwap,columns,resolveSelection(columns,chosen));
console.log(JSON.stringify({initial,chosen,keys:displayKeys(columns,chosen),
  headers:visible(first.rows[0]),data:visible(first.rows[1]),
  swappedBody:visible(first.rows[2]),empty:first.rows[3].cells[0].colSpan,
  restored:visible(afterSwap.rows[0]),restoredEmpty:afterSwap.rows[2].cells[0].colSpan}));
"""
    node = shutil.which("node")
    assert node is not None
    result = subprocess.run(  # noqa: S603 - fixed program and local package asset
        [node, "-e", program, str(script)], check=True, capture_output=True, text=True
    )
    value = json.loads(result.stdout)
    assert value["initial"] == ["a", "b", "c", "d", "e"]
    assert value["chosen"] == ["f", "b", "a"]
    assert value["keys"] == ["select", "f", "b", "a", "actions"]
    assert value["headers"] == value["data"] == value["keys"]
    assert value["swappedBody"] == value["restored"] == value["keys"]
    assert value["empty"] == value["restoredEmpty"] == 5


def test_reference_main_lists_supply_explicit_catalogs() -> None:
    sources = [
        ROOT
        / "packages/dotmac-kernel/src/dotmac_kernel/templates"
        / "admin/parties/_table.html",
        ROOT
        / "packages/dotmac-kernel/src/dotmac_kernel/templates"
        / "admin/rbac/_audit_table.html",
        ROOT
        / "packages/dotmac-kernel/src/dotmac_kernel/templates"
        / "admin/comms/suppressions.html",
        ROOT
        / "packages/dotmac-access-admin/src/dotmac_access_admin/templates"
        / "admin/access_admin/index.html",
        ROOT
        / "packages/dotmac-template-studio/src/dotmac_template_studio/templates"
        / "admin/template_studio/_templates_table.html",
    ]
    for path in sources:
        text = path.read_text(encoding="utf-8")
        match = re.search(
            r'table_column_picker\("([a-z0-9-]+)", columns=(\[.*?\])\)', text
        )
        assert match is not None, path
        columns = json.loads(match.group(2))
        assert f'data-dmui-table="{match.group(1)}"' in text
        assert len({field["key"] for field in columns}) == len(columns)
        assert sum(bool(field.get("defaultVisible")) for field in columns) == 5
        assert any(
            not field.get("defaultVisible") and not field.get("kind")
            for field in columns
        )
        for field in columns:
            assert (
                f'data-dmui-column="{field["key"]}"' in text or "table_header(" in text
            )
    all_templates = (ROOT / "packages").rglob("*.html")
    picker_calls = sum(
        path.read_text(encoding="utf-8").count("{{ table_column_picker(")
        for path in all_templates
    )
    assert picker_calls == len(sources)
