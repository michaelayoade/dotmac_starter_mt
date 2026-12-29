"""Shared checks for the U7 parts: the same rules U3 holds itself to.

No inline style, no inline script, no visible word typed in a template or a
script, every class published and styled, tokens only, touch and phone rules,
no removed focus ring.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import dotmac_ui
from dotmac_ui.components import ComponentContract, component_classes
from dotmac_ui.tokens import TOKENS_BY_NAME
from jinja2 import Environment, FileSystemLoader, StrictUndefined


def env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(dotmac_ui.template_dir())),
        autoescape=True,
        undefined=StrictUndefined,
    )


def macro(contract: ComponentContract, name: str | None = None):
    return getattr(env().get_template(contract.template).module, name or contract.macro)


def template_path(contract: ComponentContract) -> Path:
    return Path(dotmac_ui.template_dir()) / contract.template


def script_path(name: str) -> Path:
    return Path(dotmac_ui.static_dir()) / "dotmac-ui" / "js" / name


def check_no_style_or_script(contract: ComponentContract, *html: str) -> None:
    src = template_path(contract).read_text(encoding="utf-8")
    assert "style=" not in src and "<style" not in src and "<script" not in src
    for out in html:
        assert "style=" not in out and "<script" not in out


def check_no_visible_word(contract: ComponentContract) -> None:
    raw = template_path(contract).read_text(encoding="utf-8")
    src = re.sub(r"\{#.*?#\}", "", raw, flags=re.S)
    src = re.sub(r"\{%.*?%\}|\{\{.*?\}\}", "\x00", src, flags=re.S)
    text = re.sub(r"<[^>]*>", "\x00", src)
    words = [t.strip() for t in text.split("\x00") if re.search(r"[A-Za-z]", t)]
    assert words == [], words
    attrs = re.findall(r'(?:aria-label|title|placeholder|alt)="([^"{]+)"', src)
    assert [a for a in attrs if re.search(r"[A-Za-z]", a)] == []
    assert not re.search(r"""(?:label|title)\s*=\s*['"][A-Za-z]""", raw)


def check_script_has_no_word(name: str) -> None:
    src = script_path(name).read_text(encoding="utf-8")
    strings = re.findall(r"'([^'\n]{2,})'", re.sub(r"//[^\n]*", "", src))
    sentences = [s for s in strings if re.search(r"[A-Z][a-z]+ [a-z]+", s)]
    assert sentences == []


def check_classes_published_and_styled(
    contract: ComponentContract, css: str, own_prefixes: tuple[str, ...]
) -> None:
    src = template_path(contract).read_text(encoding="utf-8")
    used = {c for attr in re.findall(r'class="([^"{}]*)"', src) for c in attr.split()}
    used |= set(re.findall(r"dmui-[a-z0-9_-]+", src))
    used = {c for c in used if not c.endswith("--")}
    assert used <= contract.classes, sorted(used - contract.classes)
    styled = set(re.findall(r"\.([a-zA-Z_][\w-]*)", css)) | set(
        re.findall(
            r"\.([a-zA-Z_][\w-]*)",
            dotmac_ui.stylesheet_path().read_text(encoding="utf-8"),
        )
    )
    own = (contract.classes - component_classes()) | {
        c for c in contract.classes if c.startswith(own_prefixes)
    }
    assert own <= styled, sorted(own - styled)


def check_css_rules(css_for: Callable[[str], str], phone: bool = True) -> None:
    css = css_for("--dmui-")
    assert not re.findall(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(", css)
    names = set(re.findall(r"var\(--dmui-([a-z0-9-]+)\)", css))
    assert names and names <= set(TOKENS_BY_NAME), sorted(names - set(TOKENS_BY_NAME))
    assert "$" not in css
    assert "outline: none" not in css and "outline: 0" not in css
    assert "pointer: coarse" in css and "2.75rem" in css
    assert not phone or "max-width: 39.999rem" in css
