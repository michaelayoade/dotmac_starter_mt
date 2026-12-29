"""A bad setting refuses by name, never by value; an unreadable tenant list
refuses at start."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from dotmac_kernel.messaging import relay_process

SECRET = "s3cret-VALUE-x9"


def _refusal(capsys) -> str:
    assert relay_process.main(["--assembly", "no_such_module:x"]) == 2
    error = capsys.readouterr().err
    assert "refusing to start" in error
    assert SECRET not in error
    return error


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("OUTBOX_RELAY_MAX_ATTEMPTS", SECRET),
        ("OUTBOX_RELAY_LEASE_SECONDS", "1"),
    ],
)
def test_a_bad_relay_setting_is_named(monkeypatch, capsys, name, value) -> None:
    monkeypatch.setenv(name, value)
    error = _refusal(capsys)
    assert name in error and "Input should be" in error


@pytest.mark.parametrize(
    ("field", "value", "name"),
    [
        ("source_application", f"bad-{SECRET}", "SOURCE_APPLICATION"),
        (
            "accepted_source_applications",
            f"ok_app,{SECRET}",
            "ACCEPTED_SOURCE_APPLICATIONS",
        ),
        ("tenancy", SECRET, "TENANCY"),
        ("content_security_policy", SECRET, "CONTENT_SECURITY_POLICY"),
    ],
)
def test_a_bad_application_setting_is_named(
    monkeypatch, capsys, field, value, name
) -> None:
    monkeypatch.setattr(relay_process.settings, field, value)
    assert name in _refusal(capsys)


def test_a_status_path_without_a_directory_is_named(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    monkeypatch.setenv("OUTBOX_RELAY_STATUS_PATH", str(tmp_path / SECRET / "status"))
    assert "OUTBOX_RELAY_STATUS_PATH" in _refusal(capsys)


def test_a_setting_that_fails_at_import_is_named_without_its_value() -> None:
    result = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-m", "dotmac_kernel.messaging.relay_process", "--probe"],
        env={**os.environ, "RATE_LIMIT_REQUESTS": SECRET},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "invalid setting RATE_LIMIT_REQUESTS" in result.stderr
    assert SECRET not in result.stderr


@pytest.mark.parametrize(
    "url", [f"{SECRET}", f"postgresql+psycopg://u:{SECRET}@127.0.0.1:1/x"]
)
def test_an_unusable_database_url_is_named(monkeypatch, url) -> None:
    monkeypatch.delenv("DATABASE_URL_FILE", raising=False)
    monkeypatch.setenv("DATABASE_URL", url)
    with pytest.raises(relay_process.RelayStartupError) as refused:
        relay_process.open_runtime("DATABASE_URL", 1)
    assert "DATABASE_URL: " in str(refused.value)
    assert SECRET not in str(refused.value)


class _Unreadable:
    def resolver_session(self):
        raise PermissionError(SECRET)


def test_an_unreadable_tenant_table_is_refused_by_type_only() -> None:
    with pytest.raises(
        relay_process.RelayStartupError, match="public.tenants: PermissionError"
    ) as refused:
        relay_process.verify_tenant_list(_Unreadable())
    assert SECRET not in str(refused.value)
