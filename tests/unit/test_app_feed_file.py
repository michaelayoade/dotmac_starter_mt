"""A file named by another application's list: taken once, checked, and said
when it doesn't come. Written new from the rules, not run.

Stood in: the connection's answer, the queue and the receiving module."""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_integration import app_feed_file
from dotmac_integration.app_feed_file import (
    WORDS,
    FileRefused,
    feed_file,
    feed_file_gave_up,
    fetch_file,
    queue_files,
)
from dotmac_integration.flows import FileNotAccepted, FileNotHere, FileTaker
from dotmac_integration.spi import QueryStatus
from dotmac_integration.task_args import FileArgs
from dotmac_payables import invoice_files

_TENANT = uuid4()
_BYTES = b"a made-up page"
_SUM = hashlib.sha256(_BYTES).hexdigest()


class _Module:
    def __init__(self, *, has: bool = False, unsafe: str = "") -> None:
        self.has, self.unsafe = has, unsafe
        self.kept: list[bytes] = []
        self.said: list[str] = []

    def taker(self) -> FileTaker:
        return FileTaker(
            code="papers",
            settled=lambda db, tenant_id, file: self.has,
            keep=self._keep,
            refused=lambda db, tenant_id, file, words: self.said.append(words),
        )

    def _keep(self, sessions: Any, tenant_id: Any, file: Any, content: bytes) -> None:
        if self.unsafe:
            raise FileNotAccepted(self.unsafe)
        self.kept.append(content)


def _args(**over: Any) -> FileArgs:
    said = {
        "taker": "papers",
        "connection_id": uuid4(),
        "resource": "papers",
        "record_id": "r1",
        "file_id": "f1",
        "name": "page.pdf",
        "size": len(_BYTES),
        "sha256": _SUM,
    }
    return FileArgs(**{**said, **over})


def _sessions() -> SimpleNamespace:
    @contextmanager
    def transaction() -> Iterator[None]:
        yield None

    return SimpleNamespace(transaction=transaction)


def _taking(monkeypatch: pytest.MonkeyPatch, module: _Module) -> None:
    given = module.taker()  # a point's entry is what was given to it
    monkeypatch.setattr(app_feed_file, "active_contributions", lambda point: [given])


def _answer(monkeypatch: pytest.MonkeyPatch, answer: Any) -> list[dict]:
    asked: list[dict] = []

    def ask(sessions: Any, **said: Any) -> Any:
        asked.append(said)
        return answer

    monkeypatch.setattr(app_feed_file, "ask", ask)
    return asked


def _sent(content: bytes = _BYTES) -> SimpleNamespace:
    return SimpleNamespace(
        status=QueryStatus.SUCCEEDED,
        observation={"content_base64": base64.b64encode(content).decode()},
    )


def _run(args: FileArgs) -> dict[str, object]:
    return feed_file(_sessions(), args, SimpleNamespace(tenant_id=_TENANT))


def test_a_file_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _Module()
    _taking(monkeypatch, module)
    _answer(monkeypatch, _sent())

    assert _run(_args()) == {"outcome": "kept"}
    assert module.kept == [_BYTES]


def test_a_file_already_here_is_not_asked_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _Module(has=True)
    _taking(monkeypatch, module)
    asked = _answer(monkeypatch, _sent())

    assert _run(_args()) == {"outcome": "already"}
    assert asked == [] and module.kept == []


def test_other_bytes_than_the_list_named_are_not_taken(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answer(monkeypatch, _sent(b"A made-up page"))
    with pytest.raises(FileRefused) as caught:
        fetch_file(
            _sessions(),
            tenant_id=_TENANT,
            file=app_feed_file._offered(_args()),
        )
    assert caught.value.code == "unavailable"


@pytest.mark.parametrize(
    "answer",
    [None, SimpleNamespace(status=QueryStatus.TIMEOUT, observation=None)],
)
def test_no_answer_is_tried_again_and_nothing_is_said(
    monkeypatch: pytest.MonkeyPatch, answer: Any
) -> None:
    module = _Module()
    _taking(monkeypatch, module)
    _answer(monkeypatch, answer)

    with pytest.raises(FileNotHere):
        _run(_args())
    assert module.said == [] and module.kept == []


@pytest.mark.parametrize("why", ["gone", "too_large"])
def test_a_final_refusal_is_written_on_the_record(
    monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    module = _Module()
    _taking(monkeypatch, module)
    _answer(
        monkeypatch,
        SimpleNamespace(status=QueryStatus.SUCCEEDED, observation={"refused": why}),
    )

    _run(_args())

    assert module.said == [WORDS[why]]


def test_a_file_the_module_will_not_keep_is_said(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _Module(unsafe="this kind of file is not accepted")
    _taking(monkeypatch, module)
    _answer(monkeypatch, _sent())

    assert _run(_args()) == {"outcome": "refused"}
    assert module.said == ["this kind of file is not accepted"]


def test_a_file_that_never_arrives_is_said(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _Module()
    _taking(monkeypatch, module)
    failed = SimpleNamespace(
        args=_args().model_dump(mode="json"), error_type="FileNotHere"
    )

    feed_file_gave_up(_sessions(), failed, SimpleNamespace(tenant_id=_TENANT))

    assert module.said == [WORDS["gave_up"]]


def test_one_task_for_each_file_not_yet_here(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _Module()
    _taking(monkeypatch, module)
    queued: list[dict] = []
    monkeypatch.setattr(
        app_feed_file, "enqueue_task", lambda db, **said: queued.append(said)
    )
    named = {"id": "f1", "name": "a.pdf", "size": 3, "sha256": _SUM}
    said: dict[str, Any] = {
        "tenant_id": _TENANT,
        "taker": "papers",
        "connection_id": uuid4(),
        "resource": "papers",
        "record_id": "r1",
        "record": {"files": [named, {**named, "id": "f2"}]},
    }

    assert queue_files(None, **said) == 2
    assert [q["args"].file_id for q in queued] == ["f1", "f2"]
    module.has = True
    _taking(monkeypatch, module)
    assert queue_files(None, **said) == 0


def test_two_versions_of_a_file_are_queued_each_under_its_own_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _taking(monkeypatch, _Module())
    queued: list[dict] = []
    monkeypatch.setattr(
        app_feed_file, "enqueue_task", lambda db, **said: queued.append(said)
    )
    named = {"id": "f" * 100, "name": "a.pdf", "size": 3, "sha256": _SUM}
    connection = uuid4()
    for one in (named, {**named, "name": "b.pdf"}, {**named, "sha256": "0" * 64}):
        queue_files(
            None,
            tenant_id=_TENANT,
            taker="papers",
            connection_id=connection,
            resource="p" * 100,
            record_id="r" * 100,
            record={"files": [one]},
        )

    keys = [q["dedupe_key"] for q in queued]
    assert len(set(keys)) == 3
    assert all(len(key) <= 200 for key in keys)


def test_a_list_of_files_that_cannot_be_read_refuses_the_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _taking(monkeypatch, _Module())
    with pytest.raises(ValueError, match="list of files"):
        queue_files(
            None,
            tenant_id=_TENANT,
            taker="papers",
            connection_id=uuid4(),
            resource="papers",
            record_id="r1",
            record={"files": [{"id": "f1"}]},
        )


def test_a_modules_own_taker_is_found_by_its_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    given = (invoice_files.FILE_TAKER,)
    monkeypatch.setattr(app_feed_file, "active_contributions", lambda point: given)

    assert app_feed_file._taker(invoice_files.TAKER) is invoice_files.FILE_TAKER
    with pytest.raises(LookupError):
        app_feed_file._taker("nobody.takes_these")
