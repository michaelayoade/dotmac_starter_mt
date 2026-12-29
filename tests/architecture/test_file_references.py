"""Every column that stores a file declares it.

`dotmac-files` keeps a file that a declared column still holds when one record's
removal would delete it. A column nobody declared would lose its file silently.
"""

from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path

from dotmac_files.references import FILE_REFERENCE
from dotmac_kernel.models import Base

PACKAGES = Path(__file__).resolve().parents[2] / "packages"


def _model_modules() -> list[str]:
    return sorted(
        f"{path.parent.name}.models"
        for path in PACKAGES.glob("*/src/*/models.py")
        # The files tables are what the references point at.
        if path.parent.name != "dotmac_files"
    )


def _holds_a_file(name: str) -> bool:
    words = name.split("_")
    return "file" in words and words[-1] in {"id", "ids", "ref", "refs"}


def test_every_column_that_holds_a_file_declares_it() -> None:
    for module in _model_modules():
        importlib.import_module(module)
    columns = [
        column
        for table in Base.metadata.tables.values()
        if not (table.schema or "").startswith("mod_files")
        for column in table.columns
        if _holds_a_file(column.name)
    ]
    assert columns
    assert [str(c) for c in columns if not c.info.get(FILE_REFERENCE)] == []


def test_importing_a_module_loads_the_columns_it_declares() -> None:
    """The files module asks the loaded models, so composing a module must load
    them, even where nothing else in the process touched them."""
    declaring = sorted(
        path.parent.name
        for path in PACKAGES.glob("*/src/*/models.py")
        if FILE_REFERENCE in path.read_text(encoding="utf-8")
        and path.parent.name != "dotmac_files"
    )
    program = (
        "import importlib, sys\n"
        f"for name in {declaring!r}:\n"
        "    importlib.import_module(name)\n"
        "    assert name + '.models' in sys.modules, name\n"
    )
    done = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-c", program], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr[-2000:]
