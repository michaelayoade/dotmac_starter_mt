"""The admission check judges a module as the application composes it: a link
the composed variant says it works with is no fault, and a fault in what is
composed is never hidden (T3). The registries and the application are stood in.
Written new, not run."""

from __future__ import annotations

import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from scripts import admission_check

ROOT = Path(__file__).resolve().parents[2]


def _module(name: str, works_with: tuple[str, ...] = ()) -> Any:
    return SimpleNamespace(name=name, works_with=works_with)


@pytest.fixture
def judged(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """What the registries were given; the app composes a variant of one of the
    two modules."""
    given: list[Any] = []
    bare = {"held": _module("held"), "alone": _module("alone")}

    def registries(manifests: list[Any], stops: list[str]) -> list[Any]:
        given.extend(manifests)
        return []

    monkeypatch.setattr(admission_check, "_packages", lambda root: {})
    monkeypatch.setattr(
        admission_check,
        "_load_manifests",
        lambda root, folders: (dict(bare), {}, []),
    )
    monkeypatch.setattr(admission_check, "_registries", registries)
    return given


def _app(monkeypatch: pytest.MonkeyPatch, *modules: Any) -> None:
    app = ModuleType("app.example.assembly")
    app.assembly = SimpleNamespace(modules=modules)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "app.example.assembly", app)


def test_the_composed_variant_is_what_is_judged(
    monkeypatch: pytest.MonkeyPatch, judged: list[Any]
) -> None:
    _app(monkeypatch, _module("held", works_with=("customers",)))
    assert admission_check._child_registries(ROOT, [])["built"]
    assert {m.name: m.works_with for m in judged} == {
        "alone": (),
        "held": ("customers",),
    }


def test_an_application_that_does_not_load_is_a_fault(
    monkeypatch: pytest.MonkeyPatch, judged: list[Any]
) -> None:
    monkeypatch.setitem(sys.modules, "app.example.assembly", None)
    found = admission_check._child_registries(ROOT, [])
    assert not found["built"]
    assert "assembly does not load" in found["faults"][0][1]
    assert judged == []
