"""Reporting's exports are kept where the application keeps its files, unless
it gave its own ports. Nowhere said: no start."""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from dotmac_files import StorageNotInstalled, application_storage, cleanup
from dotmac_reporting import exports, files_link, health, platform


def test_nowhere_said_is_refused_with_words(monkeypatch: Any) -> None:
    monkeypatch.setattr(cleanup, "_PROVIDERS", {})

    with pytest.raises(StorageNotInstalled, match="say where files are kept"):
        application_storage()


def test_an_added_storage_is_never_the_default(monkeypatch: Any) -> None:
    class Storage:
        def __init__(self, code: str) -> None:
            self.code = code

    own = Storage("own")
    monkeypatch.setattr(cleanup, "_PROVIDERS", {"own": own})

    cleanup.add_storage(Storage("brought"))  # type: ignore[arg-type]

    assert application_storage() is own


def test_the_link_joins_reporting_and_files() -> None:
    assert files_link.module.joins == ("reporting", "files")


def _load_the_link(monkeypatch: Any, *, installed: bool) -> list[object]:
    called: list[object] = []
    monkeypatch.setattr(exports, "export_ports_installed", lambda: installed)
    monkeypatch.setattr(platform, "install_platform_exports", called.append)
    importlib.reload(files_link)
    return called


def test_ports_already_installed_are_kept(monkeypatch: Any) -> None:
    monkeypatch.setattr(cleanup, "_PROVIDERS", {"own": object()})

    assert _load_the_link(monkeypatch, installed=True) == []


def test_loading_the_link_with_no_storage_said_installs_nothing(
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(cleanup, "_PROVIDERS", {})

    assert _load_the_link(monkeypatch, installed=False) == []


def test_the_health_page_says_where_exports_are_kept(monkeypatch: Any) -> None:
    ports = type("Ports", (), {"storage": type("Own", (), {"code": "own"})()})
    monkeypatch.setattr(health, "export_ports_installed", lambda: True)
    monkeypatch.setattr(health, "_ports", lambda: ports)

    assert [(line.name, line.value) for line in health._lines(None)] == [  # type: ignore[arg-type]
        ("Exports", "own")
    ]


def test_a_storage_brought_first_is_not_the_default(monkeypatch: Any) -> None:
    class Storage:
        def __init__(self, code: str) -> None:
            self.code = code

    monkeypatch.setattr(cleanup, "_bound", None)
    monkeypatch.setattr(cleanup, "_PROVIDERS", {})
    monkeypatch.setattr(cleanup, "_BROUGHT", {})
    own, brought = Storage("own"), Storage("brought")

    cleanup.add_storage(brought)  # type: ignore[arg-type]
    with pytest.raises(StorageNotInstalled):
        application_storage()
    assert cleanup.installed_provider("brought") is brought
    cleanup.install_storage(own)  # type: ignore[arg-type]

    assert application_storage() is own
    assert cleanup.installed_provider("brought") is brought
