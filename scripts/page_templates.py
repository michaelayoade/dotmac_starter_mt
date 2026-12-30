#!/usr/bin/env python3
"""A page's template is where its module says its templates are.

A surface names a namespace and a folder; ``render("banking/lines.html")`` finds
``lines.html`` in the folder of ``banking``. A folder one level too high loads,
composes and starts, and answers 500 when the page is opened. Here every
template name a package or the application writes under a declared namespace is
looked up as ``render`` does, with every template those extend, include or
import; each is compiled.

    python scripts/page_templates.py

Not seen: a name put together from a value that is no constant of its module (a
wrapper that adds the namespace: ``_NS + name``), and a page that has a template
environment of its own. Exit 1 with findings.
"""

from __future__ import annotations

import ast
import importlib
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Final

import dotmac_ui
import jinja2
import jinja2.meta

ROOT: Final = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from scripts.page_titles import every_surface, module_of, object_named  # noqa: E402

KERNEL: Final = "packages/dotmac-kernel/src/dotmac_kernel/templates"


def folders() -> dict[str, Path]:
    """Each declared namespace and its folder."""
    return {
        surface.templates.namespace: surface.templates.root
        for _, surface in every_surface()
        if surface.templates is not None
    }


def _said(module: str, node: ast.AST) -> str | None:
    """The text of a constant, of a name of the module, or of two put together."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _said(module, node.left), _said(module, node.right)
        return None if left is None or right is None else left + right
    if isinstance(node, ast.JoinedStr):
        parts = [_said(module, part) for part in node.values]
        return None if None in parts else "".join(part or "" for part in parts)
    if isinstance(node, ast.FormattedValue):
        return _said(module, node.value)
    found = object_named(module, node)
    return found if isinstance(found, str) else None


def written(namespaces: Mapping[str, Path]) -> Iterator[tuple[str, str]]:
    """``(template, where)`` for every name under a declared namespace."""
    for folder in ("packages/*/src/**/*.py", "app/**/*.py"):
        for file in sorted(ROOT.glob(folder)):
            text = file.read_text(encoding="utf-8")
            if ".html" not in text or "migrations" in file.parts:
                continue
            module = module_of(file)
            if module.startswith("dotmac_kernel.testing"):
                continue
            importlib.import_module(module)
            for node in ast.walk(ast.parse(text)):
                if isinstance(node, ast.Constant | ast.BinOp | ast.JoinedStr):
                    name = _said(module, node) or ""
                    if name.endswith(".html") and name.split("/")[0] in namespaces:
                        yield name, f"{module}:{node.lineno}"


def environment(namespaces: Mapping[str, Path]) -> jinja2.Environment:
    """The composed loader: a namespace first, then the ui's and the kernel's."""
    return jinja2.Environment(
        autoescape=True,
        loader=jinja2.ChoiceLoader(
            [
                jinja2.PrefixLoader(
                    {
                        name: jinja2.FileSystemLoader(str(root))
                        for name, root in namespaces.items()
                    }
                ),
                jinja2.FileSystemLoader(str(dotmac_ui.template_dir())),
                jinja2.FileSystemLoader(str(ROOT / KERNEL)),
            ]
        ),
    )


def findings(
    names: Iterator[tuple[str, str]], env: jinja2.Environment
) -> tuple[int, list[str]]:
    """How many templates were read, and what isn't there or doesn't compile."""
    waiting, seen, said = list(names), set[str](), []
    assert env.loader is not None
    while waiting:
        name, where = waiting.pop()
        if name in seen:
            continue
        seen.add(name)
        try:
            source, _, _ = env.loader.get_source(env, name)
            tree = env.parse(source, name)
        except jinja2.TemplateNotFound:
            said.append(f"{name} is not there: {where}")
            continue
        except jinja2.TemplateSyntaxError as why:
            said.append(f"{name}:{why.lineno} {why.message}")
            continue
        waiting += [
            (one, f"in {name}")
            for one in jinja2.meta.find_referenced_templates(tree)
            if one is not None
        ]
    return len(seen), sorted(said)


def main() -> int:
    declared = folders()
    read, said = findings(written(declared), environment(declared))
    print(f"{read} templates of {len(declared)} namespaces, {len(said)} findings")
    for one in said:
        print(one)
    return 1 if said else 0


if __name__ == "__main__":
    raise SystemExit(main())
