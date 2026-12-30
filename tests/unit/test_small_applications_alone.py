"""A walk of a small application has nothing beside it, whoever would load it:
a conftest, a helper or the file itself. Written new, not run."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.books_set import PACKAGES
from tests.small_applications.alone import collected, strangers

_ROOT = Path(__file__).resolve().parents[2]
_FOLDER = "tests/small_applications"
#: Each file of the folder, its application and what that is made of.
WALKS = {
    f"{_FOLDER}/test_books_begun.py": ("app.books", PACKAGES),
    f"{_FOLDER}/test_books_starts.py": ("app.books", PACKAGES),
}


def test_every_walk_of_the_folder_is_asked() -> None:
    there = {
        path.relative_to(_ROOT).as_posix() for path in (_ROOT / _FOLDER).rglob("test_*")
    }
    assert there == set(WALKS)


@pytest.mark.parametrize("file", sorted(WALKS))
def test_pytest_loads_nothing_beside_the_application(file: str) -> None:
    package, packages = WALKS[file]
    loaded = collected(file)
    assert {package, "tests.small_applications.conftest"} <= set(loaded)
    assert strangers(loaded, package, packages) == []


@pytest.mark.parametrize(
    ("loaded", "found"),
    [
        (["app", "app.books", "app.books.main", "app.frame.web", "json"], []),
        (["dotmac_accounting.ledger", "dotmac_kernel"], []),
        (["dotmac_party.models", "dotmac_party"], ["dotmac_party"]),
        (["app.example.assembly", "app.booksellers"], None),
        (["app.assembly"], ["app.assembly"]),
    ],
)
def test_whatever_is_not_its_own_is_found(
    loaded: list[str], found: list[str] | None
) -> None:
    expected = sorted(loaded) if found is None else found
    assert strangers(loaded, "app.books", PACKAGES) == expected


def test_what_a_conftest_loads_is_found(tmp_path: Path) -> None:
    """The fault this stands for: the scenarios' conftest loaded the whole
    reference application beside the walk of Books."""
    (tmp_path / "conftest.py").write_text("import dotmac_party.contracts\n")
    planted = tmp_path / "test_planted.py"
    planted.write_text("def test_nothing() -> None:\n    pass\n")
    found = strangers(collected(str(planted)), "app.books", PACKAGES)
    assert found == ["dotmac_party"]
