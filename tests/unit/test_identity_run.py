"""A local identity run is declared, and never passes for the hosted one."""

from __future__ import annotations

import pytest

from tests.identity_run import LOCAL_VARIABLE, require_identity_run

_HOSTED = {
    "CI": "true",
    "GITHUB_ACTIONS": "true",
    "GITHUB_RUN_ID": "7",
    "GITHUB_RUN_ATTEMPT": "1",
}


def _environment(monkeypatch, **stated: str) -> None:
    for name in (LOCAL_VARIABLE, *_HOSTED):
        monkeypatch.delenv(name, raising=False)
    for name, value in stated.items():
        monkeypatch.setenv(name, value)


def test_the_hosted_run_is_named_by_its_run(monkeypatch) -> None:
    _environment(monkeypatch, **_HOSTED)
    assert require_identity_run() == ("7_1", "starter-identity-7-1")


def test_an_undeclared_run_off_ci_is_refused(monkeypatch) -> None:
    _environment(monkeypatch)
    with pytest.raises(AssertionError, match="declare local mode"):
        require_identity_run()


def test_the_declared_local_run_is_named_local(monkeypatch) -> None:
    _environment(monkeypatch, **{LOCAL_VARIABLE: "1"})
    assert require_identity_run() == ("local", "starter-identity-local")


@pytest.mark.parametrize("name", sorted(_HOSTED))
def test_local_mode_is_refused_beside_any_hosted_variable(monkeypatch, name) -> None:
    _environment(monkeypatch, **{LOCAL_VARIABLE: "1", name: _HOSTED[name]})
    with pytest.raises(AssertionError, match="refused beside hosted"):
        require_identity_run()
