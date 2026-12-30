"""Every non-vendor module, composed on an EMPTY PostgreSQL database.

The reference app lives in ``tests/reference_app``. Everything that imports the
modules runs in a subprocess, so their tables never reach this test session's
metadata.

Whether its tables keep companies apart is asked in `test_self_composed_isolation`,
a file of its own: no journey waits for it.

KNOWN_GATE_VIOLATIONS holds open blockers, not permissions. It is compared for
equality: a new finding fails, and so does a fixed one until its line is removed.
Released migrations are never edited, so each fix is a new revision or a change
to a check, and the latter needs the owner's decision.

Requires real Postgres (``TEST_MIGRATION_DATABASE_URL``, a superuser, on a
cluster whose runtime roles already exist, as after ``make test-db-up``).
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from collections import Counter
from urllib.error import URLError
from urllib.request import urlopen

from dotmac_kernel import app_keys

from tests.reference_app.database import (
    ROOT,
    composed,  # noqa: F401
    reported,
    run_command,
    url_of,
)
from tests.start_limit import APPLICATION_START_SECONDS

#: Static composition gate (`run_gate`) over the full set, counted per revision.
#: `make migration-gate` only ever composes the four-module reference assembly.
KNOWN_GATE_VIOLATIONS = {
    # `depends_on` names a kernel revision instead of declaring `requires`.
    "ig_0001_connector_cp": 1,
}


def test_every_lineage_resolves_to_one_applied_head(composed) -> None:  # noqa: F811
    _, _, report = composed
    assert report["stateful_modules"] > 70, "the composition is vacuous"
    # One head per module lineage, plus the kernel's and the assembly's.
    assert len(report["script_heads"]) == report["stateful_modules"] + 2
    # A head another lineage depends on has no `alembic_version` row of its own.
    assert set(report["applied_heads"]) <= set(report["script_heads"])
    assert report["unreached_revisions"] == []


def test_composition_gate_reports_only_known_blockers(composed) -> None:  # noqa: F811
    _, _, report = composed
    found = Counter(v.split(" ", 1)[0] for v in report["gate_violations"])
    assert found == KNOWN_GATE_VIOLATIONS, "\n".join(report["gate_violations"])


def test_a_second_upgrade_changes_nothing(composed) -> None:  # noqa: F811
    superuser, name, first = composed
    admin_url = url_of(superuser, name, "app_admin")
    run_command("migrate", admin_url)
    second = reported(admin_url)
    assert second["applied_heads"] == first["applied_heads"]
    assert second["catalog"] == first["catalog"]


def test_the_composed_app_starts_and_is_healthy(
    composed,  # noqa: F811
    tmp_path,
    monkeypatch,
    capsys,
) -> None:
    superuser, name, _ = composed
    # A started app has its main key, with a copy taken.
    monkeypatch.setenv(app_keys.DATABASE_ENV_VAR, url_of(superuser, name, "app_admin"))
    monkeypatch.setenv(app_keys.DIR_ENV_VAR, str(tmp_path / "keys"))
    monkeypatch.setenv(app_keys.NAME_ENV_VAR, "reference")
    app_keys.create()
    app_keys.export_copy(tmp_path / "key-copy", "a test passphrase " + name)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = os.environ | {
        "DATABASE_URL": url_of(superuser, name, "app_user"),
        "PLATFORM_DATABASE_URL": url_of(superuser, name, "platform_api"),
        # Without this the app is production, which wants hosts and proxies.
        "ENVIRONMENT": "test",
        # Staff sign-in is limited, as an app is told to declare.
        "ANONYMOUS_RATE_LIMIT_ROUTES": "POST /admin/login,POST /auth/login,"
        "POST /auth/register",
        "ANONYMOUS_RATE_LIMIT_KEY_SECRET": "test-only-sign-in-limit-key-0123456789",
    }
    log = tmp_path / "serve.log"
    began = time.monotonic()
    with log.open("w") as output:
        server = subprocess.Popen(  # noqa: S603 - fixed module, own port
            [sys.executable, "-m", "tests.reference_app", "serve", str(port)],
            cwd=ROOT,
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
        try:
            body = None
            while body is None:
                assert server.poll() is None, log.read_text()[-6000:]
                assert time.monotonic() - began < APPLICATION_START_SECONDS, (
                    f"no answer after {APPLICATION_START_SECONDS} s, so it hangs:\n"
                    + log.read_text()[-6000:]
                )
                try:
                    with urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                        body = json.load(r)
                except (URLError, ConnectionError, TimeoutError):
                    time.sleep(0.5)
            with capsys.disabled():  # said when it is green too
                took = time.monotonic() - began
                print(f"\nThe whole application answered after {took:.0f} s.")
        finally:
            server.terminate()
            server.wait(timeout=30)
    assert body == {"status": "ok"}
    # Startup seeds are non-fatal, so a failed one only shows in the log.
    lines = log.read_text()
    assert '"level": "WARNING"' not in lines and '"level": "ERROR"' not in lines, lines
