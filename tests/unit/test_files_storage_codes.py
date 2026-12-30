"""A file row keeps the code of its storage, so one code is one storage."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_files import cleanup


@pytest.fixture(autouse=True)
def nothing_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cleanup, "_bound", None)
    monkeypatch.setattr(cleanup, "_PROVIDERS", {})
    monkeypatch.setattr(cleanup, "_BROUGHT", {})
    monkeypatch.setattr(cleanup, "_purge_limit", cleanup._purge_limit)


def test_two_storages_of_one_code_are_refused_and_nothing_is_installed() -> None:
    first, second = SimpleNamespace(code="s3", at=1), SimpleNamespace(code="s3", at=2)
    with pytest.raises(RuntimeError, match="two storages"):
        cleanup.install_storage(first, second)  # type: ignore[arg-type]
    with pytest.raises(cleanup.StorageNotInstalled):
        cleanup.application_storage()


def test_two_codes_are_both_found_and_the_first_takes_new_files() -> None:
    first, second = SimpleNamespace(code="local_disk"), SimpleNamespace(code="old")
    cleanup.install_storage(first, second)  # type: ignore[arg-type]
    assert cleanup.application_storage() is first
    assert cleanup.installed_provider("old") is second
