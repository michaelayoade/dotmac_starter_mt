"""A module made from a definition."""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[2] / "tools" / "new_module.py"
_SPEC = importlib.util.spec_from_file_location("new_module", _PATH)
assert _SPEC and _SPEC.loader
new_module = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(new_module)

DEFINITION = """
code = "made_up"
name = "Made up"
prefix = "mu"
[[record]]
code = "thing"
name = "Thing"
table = "things"
  [[record.field]]
  name = "name"
  label = "Name"
  type = "text"
  required = true
  [[record.field]]
  name = "state"
  label = "State"
  type = "choice"
  values = ["new", "old"]
"""


def _read(tmp_path: Path, text: str) -> dict:
    path = tmp_path / "definition.toml"
    path.write_text(text)
    return new_module.read(path)


def test_the_written_python_reads_and_says_the_definition(tmp_path: Path) -> None:
    definition = _read(tmp_path, DEFINITION)
    made = new_module.files(definition)
    for name, text in made.items():
        if name.endswith(".py"):
            ast.parse(text)
    models = made["src/dotmac_made_up/models.py"]
    assert 'read="made_up.thing.read"' in models
    assert "class ThingState(enum.StrEnum)" in models


@pytest.mark.parametrize(
    "wrong",
    [
        ('name = "state"', 'name = "group"'),
        ('name = "state"', 'name = "tenant_id"'),
        ('type = "choice"', 'type = "money"'),
        ('code = "made_up"', 'code = "Made Up"'),
    ],
)
def test_what_cannot_be_made_is_refused(tmp_path: Path, wrong: tuple[str, str]) -> None:
    with pytest.raises(SystemExit):
        _read(tmp_path, DEFINITION.replace(*wrong))


def test_a_namespace_already_taken_is_refused(tmp_path: Path) -> None:
    definition = _read(tmp_path, DEFINITION.replace('"mu"', '"tx"'))
    ledger = new_module.NAMESPACES.read_text("utf-8")
    with pytest.raises(SystemExit):
        new_module.ledger_text(definition, ledger)
