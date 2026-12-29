# ruff: noqa: S104, S603, S607 -- inside a throwaway test container
import http.server
import json
import os
import subprocess
import sys
import time

STARTED = time.monotonic()
BREAK = os.environ.get("BREAK", "none")
LOGIN_QUERY = open("/dotmac/deploy/login.sql").read()


def healthy() -> bool:
    if BREAK == "ready":
        return False
    if BREAK == "watch" and time.monotonic() - STARTED > 4:
        return False
    return (
        subprocess.run(
            ["psql", os.environ["DATABASE_URL"], "-Atc", "select count(*) from items"],
            capture_output=True,
        ).returncode
        == 0
    )


def signin_page() -> str | None:
    """The form, which needs the column this version reads; health does not."""
    done = subprocess.run(
        ["psql", os.environ["DATABASE_URL"], "-Atc", LOGIN_QUERY],
        capture_output=True,
    )
    if done.returncode or BREAK == "signin":
        return None
    return '<form method="post"><input name="user"><input type="password"></form>'


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/login":
            page = signin_page()
            self.send_response(200 if page else 500)
            self.end_headers()
            self.wfile.write((page or "error").encode())
            return
        self.send_response(200 if healthy() else 500)
        self.end_headers()
        self.wfile.write(json.dumps({"version": os.environ["APP_VERSION"]}).encode())

    def log_message(self, *args: object) -> None:
        pass


if sys.argv[1] == "web":
    http.server.ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
while True:
    time.sleep(1)
