"""Every record of accounting, banking, tax and billing says how it ends, and
every step what undoes it; a draft invoice's lines are on the draft."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from dotmac_billing.account_pages import DRAFT, DRAFT_LINE
from dotmac_kernel.modules import ModuleManifest
from lifecycle_register import NOT_SAID, lifecycle_rows

from app.example.assembly import assembly

_MINE = ("accounting", "banking", "tax", "billing", "payments")
for _name in _MINE:
    importlib.import_module(f"dotmac_{_name}.manifest")
importlib.import_module("dotmac_billing.account_pages")


def _rows() -> Any:
    """The register needs what the application declares, to judge ``made_by``."""
    from scripts.relationship_contract import Declared

    modules = [
        m if isinstance(m, ModuleManifest) else ModuleManifest.from_feature(m)
        for m in assembly.modules
    ]
    return lifecycle_rows(Declared(modules))


def test_every_record_says_how_it_ends_and_comes_back() -> None:
    rows, _, _ = _rows()
    silent = [
        (row["kind"], column)
        for row in rows
        if row["owner"] in _MINE
        for column in ("remove", "restore", "refused")
        if row[column] == NOT_SAID
    ]
    assert silent == []


def test_every_step_says_what_undoes_it() -> None:
    _, actions, _ = _rows()
    silent = [
        row["action"]
        for row in actions
        if row["owner"] in _MINE and row["undone"] == NOT_SAID
    ]
    assert silent == []


def test_a_draft_invoice_has_its_lines() -> None:
    assert DRAFT.lines == (DRAFT_LINE,)
