# ruff: noqa: S603, S607, S310 -- inside a throwaway test container
"""The invented app's real checks. No login: the form is only looked at."""

import os
import subprocess
import sys
import urllib.request


def page(path: str) -> str:
    with urllib.request.urlopen(f"http://127.0.0.1:8000{path}", timeout=20) as got:
        return got.read().decode()


if sys.argv[1] == "page":
    sys.exit(0 if "version" in page("/health/ready") else 1)
if sys.argv[1] == "signin":
    sys.exit(0 if 'type="password"' in page("/login") else 1)
# One harmless job, run here: read a row the app owns.
if os.environ.get("BREAK") == "job":
    sys.exit(1)
sys.exit(
    subprocess.run(
        ["psql", os.environ["DATABASE_URL"], "-Atc", "select count(*) from items"],
        capture_output=True,
    ).returncode
)
