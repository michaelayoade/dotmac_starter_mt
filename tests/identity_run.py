"""Which run the identity database tests belong to: the hosted job, or the
declared local mode (`make test-identity-local`). A local run proves the same
assertions on this machine; it is never hosted evidence."""

from __future__ import annotations

import os
import re

LOCAL_VARIABLE = "DOTMAC_IDENTITY_LOCAL_RUN"
LOCAL_NOTICE = "identity tests in LOCAL mode: not hosted evidence"
_HOSTED_VARIABLES = ("CI", "GITHUB_ACTIONS", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT")


def local_mode() -> bool:
    return LOCAL_VARIABLE in os.environ


def require_identity_run() -> tuple[str, str]:
    """(database name suffix, container project name) of this run, or refuse."""
    if local_mode():
        assert os.environ[LOCAL_VARIABLE] == "1", f"{LOCAL_VARIABLE} must be 1"
        claimed = [name for name in _HOSTED_VARIABLES if os.environ.get(name)]
        assert not claimed, f"local mode is refused beside hosted variables: {claimed}"
        return "local", "starter-identity-local"
    assert (
        os.environ.get("CI") == os.environ.get("GITHUB_ACTIONS") == "true"
    ), "hosted only, or declare local mode with make test-identity-local"
    run, attempt = (
        os.environ.get("GITHUB_RUN_ID", ""),
        os.environ.get("GITHUB_RUN_ATTEMPT", ""),
    )
    assert re.fullmatch(r"[0-9]+", run) and re.fullmatch(r"[0-9]+", attempt)
    return f"{run}_{attempt}", f"starter-identity-{run}-{attempt}"
