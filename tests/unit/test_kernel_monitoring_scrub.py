"""Redaction for an app that keeps its own log set-up. All values are made up."""

from __future__ import annotations

import io
import json
import logging
import sys
import threading
import time

import pytest
from dotmac_kernel.monitoring import redaction
from dotmac_kernel.monitoring import scrub as module
from dotmac_kernel.monitoring.scrub import (
    FAILED,
    install_redaction,
    scrub,
    scrub_event,
    uninstall_redaction,
)

EMAIL = "made.o'person+x@example.com"
ACCOUNT = "0123456789"
TOKEN = "madeUpToken123456"


@pytest.fixture
def installed():
    root = logging.getLogger()
    level = root.level
    install_redaction()
    yield
    uninstall_redaction()
    root.setLevel(level)


class _Extras(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        standard = logging.makeLogRecord({}).__dict__
        extra = {k: v for k, v in record.__dict__.items() if k not in standard}
        return super().format(record) + " " + json.dumps(extra, default=str)


@pytest.fixture
def lines(installed):
    """A handler added after the set-up, as a script's `basicConfig` does."""
    out = io.StringIO()
    handler = logging.StreamHandler(out)
    handler.setFormatter(_Extras("%(levelname)s %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    yield out
    root.removeHandler(handler)


log = logging.getLogger("made.up.service")


@pytest.mark.parametrize(
    "text",
    [
        EMAIL,
        f"'{EMAIL}'",
        f"<{EMAIL}>",
        f"[{EMAIL}]",
        f"({EMAIL}),",
        '"made person"@example.com',
        "made%40example.com",
        "d'made@example.co.uk",
    ],
)
def test_no_part_of_an_email_address_is_left(text) -> None:
    clean = scrub(f"mail to {text} failed")

    assert "[email]" in clean
    assert "made" not in clean and "person" not in clean
    assert clean.endswith("failed")


@pytest.mark.parametrize(
    ("address", "kept"),
    [
        ("https://api.example.com/bank/resolve?account_number=0123456789", ""),
        ("https://user:pa'ss@api.example.com/hook/abc", ""),
        ("https://user:p@ss@api.example.com", ""),
        ("https://user:pa/ss@api.example.com/x", ""),
        ("postgresql+psycopg://made:pw@api.example.com:5432/erp", ":5432"),
        ("https://api.example.com/bot123:madeUpToken123456/send", ""),
        ("https://api.example.com/p?name=O'Brien", ""),
    ],
)
def test_an_address_keeps_only_scheme_and_host(address, kept) -> None:
    clean = scrub(f"post to '{address}' got 502")

    scheme = address.split(":", 1)[0]
    assert clean == f"post to '{scheme}://api.example.com{kept}' got 502"


@pytest.mark.parametrize(
    "text",
    [
        f"password={TOKEN}",
        f"client_secret: '{TOKEN}'",
        f'{{"api_key": "{TOKEN}", "status": 401}}',
        f"Authorization: Bearer {TOKEN}",
        f"sent with Bearer {TOKEN}",
        f"X-Paystack-Signature={TOKEN}",
        "key sk_live_madeUpToken123456 refused",
        f"/reset?token={TOKEN}&next=1",
        "Max retries exceeded with url: /hook/madeUpToken123456 (status 500)",
    ],
)
def test_no_key_or_token_is_left(text) -> None:
    assert "madeUp" not in scrub(text)


@pytest.mark.parametrize(
    "text",
    [
        f"account {ACCOUNT}",
        f"account number: {ACCOUNT}",
        f"Statement import for bank account {ACCOUNT}",
        f"account_number={ACCOUNT}",
        "BVN 01234567890",
        "paid to IBAN GB33BUKB20201555555555",
    ],
)
def test_no_account_number_is_left(text) -> None:
    clean = scrub(text)

    assert "0123456789" not in clean and "20201555555555" not in clean


@pytest.mark.parametrize(
    "text",
    [
        "paystack answered status 502 service=payments",
        "TimeoutError after 30.5 seconds, attempt 2 of 5",
        "record 8d2b3f0a-1111-4222-8333-123456789012 amount 1234567890.00",
        "warning: invoice INV-2026-000123 dated 2026-12-25 08:49:04",
        "GET https://api.example.com 200",
        "KeyError: 'status_code'",
        "order PO20261225000123 for beneficiary PO20261225000123 failed",
        "job 1735115344000 took 1234567890 ns",
        "request_id=0123456789abcdef0123456789abcdef status 500",
        "GET /orders/PO20261225000123/lines/8d2b3f0a-1111-4222-8333-123456789012",
        "POST /webhooks/paystack 200",
        "statement_id: 4471 task_name=imports.run",
        'GET "/a?token= HTTP/1.1" 200',
        "InvalidTokenError: expired, status 401",
    ],
)
def test_ordinary_words_stay(text) -> None:
    assert scrub(text) == text


def test_hostile_text_does_not_hold_the_process() -> None:
    started = time.monotonic()
    for text in (
        "a@" * 20_000,
        "https://" + "@:" * 20_000,
        "a." * 20_000,
        "password=" * 5_000,
        "account " * 5_000,
        '"' * 30_000,
    ):
        scrub(text)

    assert time.monotonic() - started < 5


def test_message_arguments_and_extra_fields(lines) -> None:
    log.warning(
        "no mail to %s on %s (%d)",
        EMAIL,
        "https://api.example.com/v1/" + TOKEN,
        502,
        extra={
            "account_number": ACCOUNT,
            "recipient": EMAIL,
            "service": "mail",
            "status_code": 502,
            "detail": {"token": TOKEN, "tries": 2},
        },
    )

    line = lines.getvalue()
    assert "no mail to [email] on https://api.example.com (502)" in line
    assert '"service": "mail"' in line and '"status_code": 502' in line
    for value in (ACCOUNT, EMAIL, TOKEN, "made.o"):
        assert value not in line


def test_an_exception_chain_keeps_its_classes_and_loses_its_values(lines) -> None:
    try:
        try:
            raise ConnectionError(f"https://api.example.com/u/{TOKEN} unreachable")
        except ConnectionError as inner:
            raise ValueError(f"cannot mail {EMAIL}") from inner
    except ValueError as error:
        error.add_note(f"account {ACCOUNT}")
        log.exception("send failed for %s", error)
        original = str(error)

    text = lines.getvalue()
    assert "ValueError: cannot mail [email]" in text
    assert "ConnectionError: https://api.example.com unreachable" in text
    assert "test_an_exception_chain" in text
    for value in (ACCOUNT, EMAIL, TOKEN):
        assert value not in text
    # The exception itself is not changed.
    assert EMAIL in original


def test_an_exception_group_is_named(lines) -> None:
    group = ExceptionGroup("two", [OSError(EMAIL), KeyError(f"account {ACCOUNT}")])

    log.error("batch failed", exc_info=group)

    text = lines.getvalue()
    assert "OSError" in text and "KeyError" in text
    assert EMAIL not in text and ACCOUNT not in text


class _Unprintable:
    def __str__(self) -> str:
        raise RuntimeError(EMAIL)


def test_a_line_that_cannot_be_read_is_still_written(lines) -> None:
    log.error("value %s", _Unprintable(), extra={"thing": _Unprintable()})

    line = lines.getvalue()
    assert line.startswith("ERROR value [redacted]") and FAILED in line
    assert EMAIL not in line


def test_a_line_whose_arguments_do_not_fit_is_still_written(lines) -> None:
    log.error("count %d", EMAIL)

    assert lines.getvalue().startswith(f"ERROR {FAILED}")


def test_arguments_keep_their_shape_for_formatters_that_read_them(lines) -> None:
    args = ("made", "GET", f"/reset?token={TOKEN}", "1.1", 200)
    record = log.makeRecord(
        "uvicorn.access", logging.INFO, "f", 1, '%s - "%s %s HTTP/%s" %d', args, None
    )

    assert len(record.args) == 5
    assert TOKEN not in record.getMessage()


def test_the_http_libraries_are_quiet(installed) -> None:
    for name in ("httpx", "httpcore", "requests", "urllib3"):
        assert logging.getLogger(name).level == logging.WARNING


def test_a_urllib3_warning_loses_its_path(lines) -> None:
    logging.getLogger("urllib3.connectionpool").warning(
        "Retrying after broken connection: %s", "/bot/abc/send"
    )

    assert "bot/abc" not in lines.getvalue()


def test_an_uncaught_error_of_a_script_is_scrubbed(installed, capsys) -> None:
    try:
        raise RuntimeError(f"no mail to {EMAIL}")
    except RuntimeError:
        sys.excepthook(*sys.exc_info())

    def fail() -> None:
        raise OSError(f"account {ACCOUNT}")

    thread = threading.Thread(target=fail)
    thread.start()
    thread.join()

    printed = capsys.readouterr().err
    assert "RuntimeError: no mail to [email]" in printed
    assert "OSError: account [number]" in printed
    assert "Traceback" in printed


def test_installing_twice_and_undoing() -> None:
    before = (logging.Logger.makeRecord, sys.excepthook, threading.excepthook)

    install_redaction()
    install_redaction()
    uninstall_redaction()

    assert before == (
        logging.Logger.makeRecord,
        sys.excepthook,
        threading.excepthook,
    )


def test_an_error_report_is_scrubbed_and_keeps_what_identifies_it() -> None:
    event = {
        "event_id": "0123456789abcdef0123456789abcdef",
        "level": "error",
        "exception": {
            "values": [
                {
                    "type": "ConnectError",
                    "value": f"mail {EMAIL} at https://api.example.com/k/{TOKEN}",
                    "stacktrace": {"frames": [{"vars": {"card": "x"}, "lineno": 3}]},
                }
            ]
        },
        "request": {
            "url": f"https://api.example.com/reset/{TOKEN}",
            "query_string": f"account_number={ACCOUNT}",
            "headers": [["Authorization", f"Bearer {TOKEN}"], ["Accept", "*/*"]],
            "cookies": {"session": TOKEN},
            "data": {"password": TOKEN, "bank": {"accountNumber": ACCOUNT}},
        },
        "breadcrumbs": {
            "values": [
                {"data": {"url": f"https://api.example.com/{TOKEN}", "status": 500}}
            ]
        },
        "tags": {"service": "erp"},
        "extra": {"recipient": EMAIL, "account": int("1234567890")},
    }

    clean = scrub_event(event, {})

    text = json.dumps(clean)
    for value in (ACCOUNT, EMAIL, TOKEN, "1234567890", "card"):
        assert value not in text.replace(event["event_id"], "")
    assert clean["event_id"] == event["event_id"]
    assert clean["exception"]["values"][0]["type"] == "ConnectError"
    assert clean["request"]["url"] == "https://api.example.com"
    assert clean["request"]["headers"][1] == ["Accept", "*/*"]
    assert clean["breadcrumbs"]["values"][0]["data"]["status"] == 500
    assert clean["tags"] == {"service": "erp"}


def test_a_report_that_cannot_be_read_is_still_sent() -> None:
    class Bad(dict):
        def items(self):
            raise RuntimeError(EMAIL)

    clean = scrub_event({"event_id": "a", "extra": Bad(x=1)})

    assert clean == {"event_id": "a", "message": FAILED}


def test_a_query_or_fragment_is_dropped_whole_from_events_and_spans() -> None:
    query = "key=abc123&street=12+Made+Road"
    data = {"http.query": query, "http.fragment": "made", "http.method": "GET"}
    event = {
        "breadcrumbs": {"values": [{"data": dict(data)}]},
        "spans": [{"data": dict(data), "description": "GET"}],
        "request": {"query_string": query},
    }

    clean = scrub_event(event)

    assert clean["spans"][0]["data"] == {"http.method": "GET"}
    assert clean["breadcrumbs"]["values"][0]["data"] == {"http.method": "GET"}
    assert clean["request"] == {}


@pytest.mark.parametrize("path", ["/a?token=", f"/a?token={TOKEN}", f"/reset/{TOKEN}"])
def test_an_access_line_keeps_its_arguments(installed, path) -> None:
    args = ("192.0.2.1:5", "GET", path, "1.1", 200)

    record = log.makeRecord(
        "uvicorn.access", logging.INFO, "f", 1, '%s - "%s %s HTTP/%s" %d', args, None
    )

    assert [type(a) for a in record.args] == [str, str, str, str, int]
    assert TOKEN not in record.getMessage()


def test_words_around_an_argument_hide_it_and_keep_its_kind(lines) -> None:
    record = log.makeRecord(
        "x", logging.INFO, "f", 1, "account %d password %s=%s", (1234567, "a", 1), None
    )
    other = log.makeRecord(
        "x", logging.INFO, "f", 1, "password=%s user=%s", ("ab,cd", "made"), None
    )

    assert record.args[0] == 0
    assert other.args == ("[redacted]", "made")
    assert other.getMessage() == "password=[redacted] user=made"


def _raise(error: BaseException) -> None:
    raise error


def _caught(error: BaseException) -> BaseException:
    try:
        _raise(error)
    except BaseException as caught:
        return caught
    raise AssertionError


def test_an_exception_group_keeps_its_inner_tracebacks(lines) -> None:
    group = ExceptionGroup("two", [_caught(OSError(EMAIL)), _caught(KeyError("x"))])

    log.error("batch failed", exc_info=group)

    text = lines.getvalue()
    assert text.count("in _raise") == 2
    assert EMAIL not in text


def test_the_traceback_given_with_the_error_is_used(lines) -> None:
    trace = _caught(OSError("made")).__traceback__

    log.error("failed", exc_info=(ValueError, ValueError("no traceback"), trace))

    assert "in _raise" in lines.getvalue()


def test_a_long_chain_keeps_both_ends_and_says_what_is_left_out(lines) -> None:
    error: BaseException = OSError("the root cause")
    for number in range(40):
        outer = ValueError(f"step {number}")
        outer.__cause__ = error
        error = outer

    log.error("failed", exc_info=error)

    text = lines.getvalue()
    assert "the root cause" in text and "step 39" in text
    assert "21 exceptions left out" in text


@pytest.mark.parametrize(
    "text",
    [
        "password=ab,cd",
        "password: my secret pass",
        "=password=my secret pass",
        '/user add name=x password="my secret pass" group=full',
        "/ppp secret add password=my secret pass service=pppoe",
        "X-Dotmac-Tr069-Auth: madesecret",
        "{'x-dotmac-tr069-auth': 'madesecret'}",
        "next=%2Fa%3Ftoken%3Dmadesecret%26page%3D2",
        "GET /reset/a8Kd93 404",
        "GET /invite/q7w2e9r1 200",
        "call /bot12345:madesecret/send",
        "GET /d/Zx9Qp2Lm7 200",
    ],
)
def test_no_part_of_these_secrets_is_left(text) -> None:
    clean = scrub(text)

    for part in ("cd", "secret pass", "madesecret", "a8Kd93", "q7w2e9r1", "Zx9Qp2"):
        if part in text and not (part == "cd" and "ab,cd" not in text):
            assert part not in clean, clean


def test_what_follows_a_secret_stays_readable() -> None:
    assert scrub("password=my secret pass group=full") == (
        "password=[redacted] group=full"
    )
    assert scrub("token=abc, status: 401") == "token=[redacted], status: 401"


@pytest.mark.parametrize(
    "name",
    # A frame's `vars` is emptied instead, which the report test covers.
    sorted(redaction._SENSITIVE_WORDS - module._SCRUBBED_NOT_HIDDEN - {"vars"}),
)
def test_a_sensitive_field_is_hidden_by_the_one_list(name) -> None:
    assert redaction.is_sensitive_name(name)
    assert scrub_event({"extra": {name: "madevalue"}}) == {
        "extra": {name: "[redacted]"}
    }


def test_only_what_an_app_calls_is_exported() -> None:
    assert module.__all__ == ["install_redaction", "scrub", "scrub_event"]


@pytest.mark.parametrize(
    "name",
    [
        "auth_type",
        "auth_port",
        "auth_result",
        "account_not_found",
        "account_notifications",
        "account_numbering",
        "auth_url",
    ],
)
def test_a_name_that_only_starts_like_a_secret_one_stays(name) -> None:
    assert not redaction.is_sensitive_name(name) or name == "auth_url"
    assert scrub_event({"extra": {name: "madevalue"}}) == {"extra": {name: "madevalue"}}
    assert scrub(f"{name}: madevalue") == f"{name}: madevalue"


@pytest.mark.parametrize(
    "name",
    [
        "auth",
        "x-dotmac-tr069-auth",
        "account_no",
        "accountNo",
        "acctno",
        "bank_account_number",
        "account_numbers",
        "destinationaccountno",
    ],
)
def test_a_whole_word_secret_name_is_hidden(name) -> None:
    assert redaction.is_sensitive_name(name)


@pytest.mark.parametrize(
    "text",
    [
        "SMS sent to +2348012345678",
        "SMS credential send failed to +2348012345678",
        "SMS failed to 08012345678: provider refused",
        "call +447911123456 back",
        "phone 08012345678 is not valid",
        "phone_number=08012345678",
        "no reply for recipient 2348012345678",
    ],
)
def test_no_phone_number_is_left(text) -> None:
    clean = scrub(text)

    assert "12345678" not in clean and "911123456" not in clean, clean


def test_a_phone_number_given_as_an_argument_or_field(lines) -> None:
    log.error("SMS credential send failed to %s", "+2348012345678")
    log.info("sent", extra={"recipient": "08012345678"})

    assert "12345678" not in lines.getvalue()


def test_numbers_that_are_not_phones_stay() -> None:
    for text in (
        "SMS for order PO20261225000123 failed",
        "sms request 8d2b3f0a-1111-4222-8333-123456789012 status 500",
        "sms_id=12345678901 sent 2026-12-25 08:49:04 +0100",
    ):
        assert scrub(text) == text


@pytest.mark.parametrize(
    "number",
    [
        "08031234567",
        "0803 123 4567",
        "0803-123-4567",
        "2348031234567",
        "+234 803 123 4567",
    ],
)
def test_a_number_on_whatsapp_is_hidden_however_it_is_stored(lines, number) -> None:
    log.info("Queued notification for event %s on %s to %s", "paid", "whatsapp", number)
    log.info("sent", extra={"whatsapp": number})

    text = lines.getvalue()
    assert "4567" not in text, text
    assert "Queued notification for event paid on whatsapp to [redacted]" in text


def test_a_batch_number_and_a_date_after_such_a_word_stay() -> None:
    for text in ("SMS batch 1234567", "whatsapp sent 2026-12-25 08:49:04"):
        assert scrub(text) == text


STATEMENT = "INSERT INTO ar.customer (legal_name) VALUES (%(legal_name)s)"


def _database_error_text(statement: str) -> str:
    return (
        '(psycopg.errors.UndefinedColumn) column "x" of relation "ar.customer"\n'
        f"[SQL: {statement}]\n"
        "[parameters: {'legal_name': 'Made Name'}]\n"
        "(Background on this error at: https://sqlalche.me/e/20/f405)"
    )


def test_a_statement_stays_readable(lines) -> None:
    text = _database_error_text(STATEMENT)

    clean = scrub(text)

    assert f"[SQL: {STATEMENT}]" in clean and "Made Name" not in clean
    assert scrub(clean) == clean
    log.error("save failed: %s", RuntimeError(text))
    assert f"[SQL: {STATEMENT}]" in lines.getvalue()


@pytest.mark.parametrize(
    "literal",
    [
        "'made secret'",
        "'it''s made secret'",
        "E'made\\' secret'",
        "$$made secret$$",
        "$body$made secret$body$",
        "1234567",
        "made.person@example.com",
        "'made secret never closed",
    ],
)
def test_a_value_written_into_a_statement_is_replaced(literal) -> None:
    statement = f"UPDATE ar.customer SET note = {literal} WHERE id = 42"  # noqa: S608

    clean = scrub(_database_error_text(statement))

    assert "UPDATE ar.customer SET note = " in clean
    for part in ("secret", "1234567", "made.person"):
        assert part not in clean, clean


def test_what_follows_a_statement_is_scrubbed_as_usual() -> None:
    text = "[SQL: SELECT 1]\npassword=madesecret"

    assert "madesecret" not in scrub(text)


HEX = "0123456789abcdef" * 4


@pytest.mark.parametrize(
    "text",
    [
        f"sha256:{HEX}",
        f"image registry.example/app@sha256:{HEX}",
        f"sha512={HEX}{HEX}",
        f"digest: {HEX}",
        f"checksum {HEX}",
        f"projection fingerprint is {HEX}",
        f"file_hash={HEX}",
        f"commit {HEX[:40]}",
        f"'image_digest': '{HEX}'",
    ],
)
def test_a_named_fingerprint_stays_readable(text) -> None:
    assert scrub(text) == text


@pytest.mark.parametrize(
    "text",
    [
        HEX,
        f"got {HEX}",
        f"value={HEX}",
        f"hash {HEX}",
        f"password_hash={HEX}",
        f"token_hash: {HEX}",
        f"session_hash {HEX}",
        f"token sha256 {HEX}",
        f"password digest: {HEX}",
        f"secret_checksum={HEX}",
    ],
)
def test_a_long_hex_value_nothing_calls_a_fingerprint_is_hidden(text) -> None:
    assert HEX not in scrub(text)


def test_a_fingerprint_field_is_readable_and_a_secret_hash_is_not(lines) -> None:
    pair = {"existing": HEX, "incoming": HEX}

    record = log.makeRecord(
        "x",
        logging.INFO,
        "f",
        1,
        "changed",
        (),
        None,
        extra={
            "differences": {"projection_fingerprint": pair},
            "file_sha256": HEX,
            "password_hash": HEX,
            "session_hash": HEX,
            "token_digest": HEX,
            "key": HEX,
            "other": HEX,
        },
    )

    assert record.differences == {"projection_fingerprint": pair}
    assert record.file_sha256 == HEX
    for name in ("password_hash", "session_hash", "token_digest", "key", "other"):
        assert getattr(record, name) == "[redacted]", name
    assert scrub_event({"extra": {"checksum": HEX, "other": HEX}})["extra"] == {
        "checksum": HEX,
        "other": "[redacted]",
    }
