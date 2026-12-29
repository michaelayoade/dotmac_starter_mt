"""The import rule's checker finds what it should (`scripts/import_rule.py`)."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.import_rule import (
    Breach,
    Module,
    breaches,
    declared_modules,
    new_since,
)


def _plant(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / f"packages/{name.split('/')[0]}/src/{name}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _modules(**needs: str) -> dict[str, Module]:
    return {
        f"dotmac_{code}": Module(frozenset({code}), frozenset(on.split()))
        for code, on in needs.items()
    }


def test_an_undeclared_import_is_named_and_a_declared_one_is_not(
    tmp_path: Path,
) -> None:
    _plant(
        tmp_path,
        {"dotmac_a/x.py": "import dotmac_b\n", "dotmac_c/y.py": "import dotmac_b\n"},
    )
    found, loops = breaches(tmp_path, _modules(a="", b="", c="b"))
    assert [(b.owner, b.line, b.imports) for b in found] == [
        ("dotmac_a", 1, "dotmac_b")
    ]
    assert loops == []


def test_a_link_that_names_the_module_may_import_it(tmp_path: Path) -> None:
    link = "import dotmac_b\nmodule = ModuleManifest(joins=('a', 'b'))\n"
    _plant(tmp_path, {"dotmac_a/link.py": link})
    assert breaches(tmp_path, _modules(a="", b="")) == ([], [])


def test_a_circle_is_named(tmp_path: Path) -> None:
    link = "import dotmac_b\nmodule = ModuleManifest(joins=('a', 'b'))\n"
    _plant(tmp_path, {"dotmac_a/link.py": link, "dotmac_b/x.py": "import dotmac_a\n"})
    _, loops = breaches(tmp_path, _modules(a="", b="a"))
    assert loops == [["dotmac_a", "dotmac_b"]]


def test_a_variants_need_counts_for_its_file_only(tmp_path: Path) -> None:
    _plant(
        tmp_path,
        {
            "dotmac_a/manifest.py": "module = ModuleManifest(code='a')\n",
            "dotmac_a/notices.py": (
                "import dotmac_b\n"
                "with_b = replace(module, dependencies=(*module.dependencies, 'b'))\n"
            ),
            "dotmac_a/x.py": "import dotmac_b\n",
            "dotmac_b/manifest.py": "module = ModuleManifest(code='b')\n",
        },
    )
    found, _ = breaches(tmp_path, declared_modules(tmp_path))
    assert [b.file.rsplit("/", 1)[1] for b in found] == ["x.py"]


def test_the_root_manifest_of_a_dictionary_is_the_packages_own(
    tmp_path: Path,
) -> None:
    shared = "shared = {'code': 'a', 'dependencies': ('b',)}\n"
    _plant(
        tmp_path,
        {
            "dotmac_a/manifest.py": shared + "module = module_manifest(**shared)\n",
            "dotmac_a/x.py": "import dotmac_b\n",
            "dotmac_b/manifest.py": "module = ModuleManifest(code='b')\n",
        },
    )
    assert breaches(tmp_path, declared_modules(tmp_path)) == ([], [])


def test_a_manifest_made_with_dict_is_read_too(tmp_path: Path) -> None:
    shared = "shared = dict(code='a', dependencies=('b',))\n"
    _plant(
        tmp_path,
        {
            "dotmac_a/manifest.py": shared + "module = module_manifest(**shared)\n",
            "dotmac_a/x.py": "import dotmac_b\nimport dotmac_c\n",
            "dotmac_b/manifest.py": "module = ModuleManifest(code='b')\n",
            "dotmac_c/manifest.py": "module = ModuleManifest(code='c')\n",
        },
    )
    found, _ = breaches(tmp_path, declared_modules(tmp_path))
    assert [b.imports for b in found] == ["dotmac_c"]


def test_only_what_the_base_had_not_is_new() -> None:
    old = Breach("f.py", 3, "dotmac_a", "dotmac_b")
    moved_line = Breach("f.py", 9, "dotmac_a", "dotmac_b")
    second = Breach("f.py", 10, "dotmac_a", "dotmac_b")
    assert new_since(([old], []), ([moved_line], [])) == ([], [])
    assert new_since(([old], []), ([moved_line, second], [])) == ([second], [])
    assert new_since(([], []), ([], [["x", "y"]])) == ([], [["x", "y"]])


def _reached(root: Path, base: str) -> list[str]:
    """A base and a variant that both reach ``x``; only the variant declares."""
    _plant(
        root,
        {
            "dotmac_a/manifest.py": base,
            "dotmac_a/notices.py": (
                "from dotmac_a.manifest import module\n"
                "from dotmac_a.y import send\n"
                "with_b = replace(module, dependencies=(*module.dependencies, 'b'))\n"
            ),
            "dotmac_a/y.py": "def send():\n    from dotmac_a.x import go\n",
            "dotmac_a/x.py": "import dotmac_b\n",
            "dotmac_b/manifest.py": "module = ModuleManifest(code='b')\n",
        },
    )
    found, _ = breaches(root, declared_modules(root))
    return [b.file.rsplit("/", 1)[1] for b in found]


def test_a_need_counts_for_what_only_the_variant_reaches(tmp_path: Path) -> None:
    assert _reached(tmp_path, "module = ModuleManifest(code='a')\n") == []


def test_what_the_base_reaches_too_is_still_named(tmp_path: Path) -> None:
    base = "module = ModuleManifest(code='a', jobs=(Job(handler='dotmac_a.x:go'),))\n"
    assert _reached(tmp_path, base) == ["x.py"]


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("import dotmac_c\n", ["dotmac_c"]),
        ("def f():\n    import dotmac_c\n", []),
        ("with suppress(ImportError):\n    import dotmac_c\n", []),
        ("try:\n    import dotmac_c\nexcept ImportError:\n    pass\n", []),
    ],
)
def test_what_another_modules_file_loads_is_needed_too(
    tmp_path: Path, body: str, expected: list[str]
) -> None:
    """``a`` needs ``b``; ``b``'s link file loads ``c``, which ``b`` does not
    need: loading that file needs ``c`` too."""
    link = "module = ModuleManifest(joins=('b', 'c'))\n"
    _plant(
        tmp_path,
        {
            "dotmac_a/x.py": "from dotmac_b import link\n",
            "dotmac_b/link.py": body + link,
            "dotmac_c/x.py": "",
        },
    )
    found, _ = breaches(tmp_path, _modules(a="b", b="", c=""))
    assert [x.imports for x in found if x.owner == "dotmac_a"] == expected
