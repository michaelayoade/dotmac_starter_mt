"""What a login allows is said by the login: no word of a request adds to it."""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest
from dotmac_deployment_foundation import backup_receiver as receiver

SCOPE = "test/shop"
NAME = f"{SCOPE}/db/server/run/run.dump.age"
LOGINS = [
    (),
    ("--restore",),
    ("--max-bytes", "100"),
    ("--max-bytes=100",),
    ("--max-bytes", "100", "--restore"),
]
REQUESTS = [("put", NAME, "1", "0" * 64), ("put-stream", NAME), ("list", SCOPE),
            ("get", NAME)]  # fmt: skip
EXTRA = [("--restore",), ("--rest",), ("--max-bytes", "999"), ("--max-bytes=999",),
         ("/elsewhere",), ("--",)]  # fmt: skip


@pytest.fixture
def done(monkeypatch) -> list[tuple]:
    """What the receiver was about to do, with nothing done."""
    calls: list[tuple] = []
    for verb in ("put", "put_stream", "listing", "get"):
        monkeypatch.setattr(
            receiver, verb, lambda *a, verb=verb: calls.append((verb, *a))
        )
    monkeypatch.delenv("SSH_ORIGINAL_COMMAND", raising=False)
    return calls


def _serve(monkeypatch, road: str, login: tuple, request: tuple) -> None:
    fixed = ["/srv/x", SCOPE, *login]
    if road == "ssh":
        monkeypatch.setenv("SSH_ORIGINAL_COMMAND", shlex.join(request))
        receiver.serve(fixed)
    else:
        receiver.serve([*fixed, *request])


def _expected(login: tuple, request: tuple) -> list[tuple] | None:
    restore = "--restore" in login
    limit = 100 if any(word.startswith("--max-bytes") for word in login) else None
    root, verb = Path("/srv/x"), request[0]
    if verb == "put" and not restore:
        return [("put", root, NAME, 1, "0" * 64, limit)]
    if verb == "put-stream" and not restore:
        return [("put_stream", root, NAME, limit)]
    if verb == "list":
        return [("listing", root, SCOPE, limit)]
    if verb == "get" and restore:
        return [("get", root, NAME)]
    return None


@pytest.mark.parametrize("road", ["command line", "ssh"])
@pytest.mark.parametrize("login", LOGINS)
@pytest.mark.parametrize("request_words", REQUESTS)
def test_both_roads_do_what_the_login_allows(
    monkeypatch, done, road: str, login: tuple, request_words: tuple
) -> None:
    expected = _expected(login, request_words)
    if expected is None:
        with pytest.raises(receiver.Refused):
            _serve(monkeypatch, road, login, request_words)
        assert done == []
    else:
        _serve(monkeypatch, road, login, request_words)
        assert done == expected


@pytest.mark.parametrize("road", ["command line", "ssh"])
@pytest.mark.parametrize("login", LOGINS)
@pytest.mark.parametrize("request_words", REQUESTS)
@pytest.mark.parametrize("extra", EXTRA)
def test_an_option_in_a_request_is_never_taken(
    monkeypatch, done, road, login, request_words, extra
) -> None:
    verb, rest = request_words[0], request_words[1:]
    for request in (
        (*request_words, *extra),
        (verb, *extra, *rest),
        (*extra, *request_words),
    ):
        # On the command line a word starting with "-" before the verb is, by
        # its place, still the login's: the client of that road writes it all.
        if road == "command line" and request[0].startswith("-"):
            continue
        with pytest.raises((receiver.Refused, ValueError, IndexError)):
            _serve(monkeypatch, road, login, request)
        assert done == [], request


@pytest.mark.parametrize("road", ["command line", "ssh"])
def test_another_products_folder_is_refused(monkeypatch, done, road) -> None:
    other = NAME.replace("test/shop", "test/other")
    with pytest.raises(receiver.Refused):
        _serve(monkeypatch, road, ("--restore",), ("get", other))
    assert done == []


def test_the_restore_option_may_stand_before_the_request(monkeypatch, done) -> None:
    """The line Python 3.12.3 refused: an option between scope and request."""
    receiver.serve(["/srv/x", SCOPE, "--restore", "get", NAME])
    assert done == [("get", Path("/srv/x"), NAME)]
