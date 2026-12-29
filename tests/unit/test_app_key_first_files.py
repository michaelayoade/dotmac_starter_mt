"""`app init` makes the key files once. Made-up app name."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from dotmac_deployment_foundation.app import install
from dotmac_kernel import app_keys


def test_init_files_are_made_once_and_never_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(app_keys.NAME_ENV_VAR, "made_up")
    monkeypatch.setenv(app_keys.DIR_ENV_VAR, str(tmp_path / "keys"))
    folder = app_keys.init_files()
    main = (folder / "main.key").read_text()
    assert (folder / "signing/signing.keys").is_file()
    assert (folder / "main.key").stat().st_mode & 0o077 == 0
    app_keys.init_files()
    assert (folder / "main.key").read_text() == main


def test_where_an_image_keeps_its_keys() -> None:
    role = SimpleNamespace(
        environment=(("DOTMAC_APP_NAME", "made_up"),),
        security=SimpleNamespace(user="10001:10001", groups=("10002",)),
    )
    keys = install.app_keys_of(SimpleNamespace(roles=(role,)))
    assert keys is not None
    assert str(keys.folder) == "/etc/dotmac/app-keys/made_up"
    assert (keys.group, keys.signer_group) == ("10001", "10002")
    assert install.missing_key_files(keys)


def test_the_signer_group_is_never_the_workers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(app_keys.NAME_ENV_VAR, "made_up")
    monkeypatch.setenv(app_keys.DIR_ENV_VAR, str(tmp_path / "keys"))
    with pytest.raises(app_keys.AppKeyError):
        app_keys.init_files(worker_gid=10001, signer_gid=10001)
