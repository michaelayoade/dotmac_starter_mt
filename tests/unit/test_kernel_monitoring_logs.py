"""Kernel monitoring M1: settings, context, redaction, logs.

The secrets below are invented canaries.
"""

from __future__ import annotations

import asyncio
import enum
import gc
import json
import logging
import logging.config
import logging.handlers
import sys
import threading
import time
import uuid
import warnings
from collections.abc import Iterator
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
from dotmac_kernel.config import SettingsError, settings
from dotmac_kernel.logging import setup_logging
from dotmac_kernel.middleware.observability import ObservabilityMiddleware
from dotmac_kernel.middleware.tenant import TenantResolverMiddleware
from dotmac_kernel.monitoring import MonitoringSettings, setup_monitoring
from dotmac_kernel.monitoring.context import bind_context, current_context
from dotmac_kernel.monitoring.logs import (
    LogHandlerRefused,
    closed_handler,
    dropped_fields_total,
    failed_writes_total,
    network_code,
    uninstall_logging,
)
from dotmac_kernel.monitoring.redaction import (
    check_field,
    is_sensitive_name,
    scrub_text,
)
from dotmac_kernel.request_evidence import valid_request_id
from fastapi import FastAPI

from tests.unit.log_wait import written

# Built in pieces so no scanner takes them for real credentials.
TOKEN = "Zq7" + "canaryTokenValue0123456789AbC"
PASSWORD = "hunter2-" + "canary"
LINK = "https://app.example.test/reset-password/" + TOKEN
LOCAL = "local-variable-" + "canary"
SECRETS = (TOKEN, PASSWORD, "app.example.test", LOCAL)
PHONE = "+2348031234567"
PERSON = "Adaeze Canary-Okafor"
PLAIN = "Sunny-Lagos-88"
LOWER = "k3yq8xw2mz7rt5vb9nc4"
STREET = "12 Canary Close, Ikeja"
ACCOUNT = "0123456789"
TENANT = "0b9c6f2e-7a4d-4a53-9a52-3f1f9a1b2c3d"
CORRELATION = "f" * 32
LEAKED = (PHONE, PERSON, PLAIN, LOWER, STREET, ACCOUNT, "123456789", "4821")


class _Colour(enum.Enum):
    RED = "red"


class _Sneaky(str):
    def __str__(self) -> str:
        return PLAIN


class _Holder:
    def __repr__(self) -> str:
        return PLAIN


@pytest.fixture(autouse=True)
def _own_loggers() -> Iterator[None]:
    """The loggers these tests set up by hand. The set-up itself is undone by
    `uninstall_logging` (here first, and by the suite after every test)."""
    uninstall_logging()
    names = ("own", "later")
    saved = {
        n: (logging.getLogger(n).handlers[:], logging.getLogger(n).propagate)
        for n in names
    }
    yield
    uninstall_logging()
    for name, (handlers, propagate) in saved.items():
        logger = logging.getLogger(name)
        logger.handlers, logger.propagate = handlers, propagate


def _settings(**values: object) -> MonitoringSettings:
    return MonitoringSettings(service_name="svc", **values)  # type: ignore[arg-type]


def _lines(capsys: pytest.CaptureFixture[str]) -> list[dict[str, object]]:
    written()
    out = capsys.readouterr()
    for secret in SECRETS:
        assert secret not in out.out, secret
        assert secret not in out.err, secret
    assert out.err == "", out.err
    lines = [json.loads(line) for line in out.out.splitlines()]
    return [line for line in lines if line.get("message") != "monitoring started"]


def _clean(lines: list[dict[str, object]]) -> None:
    text = json.dumps(
        [{k: v for k, v in line.items() if k != "timestamp"} for line in lines]
    )
    for value in (*LEAKED, "private-value"):
        assert value not in text, value


def _fail() -> None:
    local_secret = LOCAL
    raise ValueError(f"rejected {PASSWORD} {len(local_secret)}")


def test_fields_outside_the_allow_list_are_dropped_and_counted(capsys):
    setup_monitoring(None, _settings(), "worker")
    before = dropped_fields_total()
    logging.getLogger("t").info(
        "hello",
        extra={"password": PASSWORD, "reset_link": LINK, "blob": TOKEN, "count": 3},
    )
    (line,) = _lines(capsys)
    assert line["count"] == 3 and line["app"] == "svc"
    assert line["component"] == "worker"
    assert not {"password", "reset_link", "blob", "exception", "request_id"} & set(line)
    assert dropped_fields_total() - before == 3


def test_an_app_may_add_a_field_but_never_a_sensitive_one(capsys):
    setup_monitoring(None, _settings(log_fields="invoice_id"))
    identifier = str(uuid.uuid4())
    logging.getLogger("t").info("x", extra={"invoice_id": identifier})
    assert _lines(capsys)[0]["invoice_id"] == identifier
    for name in ("password", "apiKey", "customer_email", "next_url", "nin"):
        with pytest.raises(ValueError, match="always redacted"):
            _settings(log_fields=name)


def test_a_named_field_is_shown_only_in_its_own_shape(capsys):
    setup_monitoring(None, _settings(log_fields="invoice_id"))
    log = logging.getLogger("t")
    before = dropped_fields_total()
    log.info(
        "x",
        extra={
            "count": PLAIN,
            "outcome": f"{PERSON} {PHONE}",
            "client_address": STREET,
            "path": "/reset/" + TOKEN,
            "invoice_id": PLAIN,
            "status_code": PLAIN,
        },
    )
    with bind_context(tenant_id=PERSON, actor_id="someone@example.test"):
        log.info("y")
    lines = _lines(capsys)
    _clean(lines)
    assert lines[0]["count"] == lines[0]["outcome"] == "[hidden]"
    assert "path" not in lines[0]
    assert lines[1]["tenant_id"] == lines[1]["actor_id"] == "[hidden]"
    assert dropped_fields_total() > before


@pytest.mark.parametrize(
    "text",
    [
        "Authorization: Bearer " + TOKEN,
        "Authorization: Token " + PASSWORD,
        "Authorization: Digest " + PASSWORD,
        "Cookie: a=1; sid=" + PASSWORD,
        "password=Sunny Lagos " + PASSWORD,
        "password=aa," + PASSWORD,
        '{\\"password\\": \\"' + PASSWORD + '\\"}',
        "GET /reset/" + TOKEN,
        "open " + LINK,
        "postgresql+psycopg://user:" + PASSWORD + "@db.example.test/x",
        "go to /reset?token=" + TOKEN,
        '{"client_secret": "' + PASSWORD + '"}',
        "jwt eyJhbGciOi.eyJzdWIiOi.c2lnbmF0dXJl",
        "issued " + TOKEN,
        "-----BEGIN PRIVATE KEY-----\nMIIcanary\n-----END PRIVATE KEY-----",
        "failed [SQL: SELECT 1] [parameters: ('" + PASSWORD + "',)]",
        "DETAIL:  Key (phone)=(+2348031234567) already exists.",
        "mail someone@example.test",
    ],
)
def test_the_second_net(text):
    scrubbed = scrub_text(text)
    for secret in (*SECRETS, "MIIcanary", "c2lnbmF0dXJl", "someone@", "2348031234567"):
        assert secret not in scrubbed, scrubbed


def test_the_sql_mark_covers_the_statement_only():
    one = scrub_text("x [SQL: SELECT 1] [parameters: ('a',)]")
    two = scrub_text("x [SQL: SELECT 1] [parameters: ('b',)]")
    assert one == two and one.startswith("x [sql ")


def test_ids_stay():
    text = "tenant 0b9c6f2e-7a4d-4a53-9a52-3f1f9a1b2c3d party_id=42"
    assert scrub_text(text) == text
    assert not is_sensitive_name("tenant_id") and not is_sensitive_name("actor_id")


def test_long_hostile_text_costs_little():
    for text in (
        "token" * 40_000,
        "a" * 200_000,
        "/" * 200_000,
        "a/" * 100_000,
        "a:" * 100_000,
        "a@" * 100_000,
        "a." * 100_000,
        "eyJ-" * 50_000,
        "a b " * 50_000,
        "password " * 20_000,
        "x" + " " * 200_000,
        "-----BEGIN " * 20_000,
        "bearer " * 30_000,
        "Aa1" * 70_000,
        "\\" * 200_000,
    ):
        started = time.perf_counter()
        scrub_text(text)
        assert time.perf_counter() - started < 0.25, text[:20]


def test_every_value_the_review_got_out_stays_in(capsys):
    """The review's table, with invented values."""
    setup_monitoring(None, _settings())
    log = logging.getLogger("t")
    log.info("login failed for %s with %s", PERSON, PLAIN)
    log.info("sent %s", LOWER)
    log.info("customer %s updated", PERSON)
    log.info("sms to %s", PHONE)
    log.info("visit at %s", STREET)
    log.info("pay to account %s", ACCOUNT)
    log.info("pay to account %d", 123456789)
    log.info("ref %s", 123456789)
    log.info("wifi key %s", PLAIN)
    log.info("wifi passphrase %s", PLAIN)
    log.info("psk %s", PLAIN)
    log.info("auth user=%s pass=%s", PERSON, PLAIN)
    log.info("otp %s", Decimal("4821"))
    log.info("pin %.0f", 4821.0)
    log.info("pin %(a)s", {"a": 4821})
    log.info("password %(a)s", {"a": [PLAIN]})
    log.info("payload %s", {"name": PERSON, "nested": {"mobile": PHONE}})
    log.info("hdrs %s", [("x-api-key", PLAIN), ("cookie", PLAIN)])
    log.info("failed: %s", str(ValueError(PLAIN)))
    log.info(f"new password is {PLAIN}")
    log.info(f"temporary password {PLAIN} set")
    log.info(f"your PIN {4821}")
    log.info("value %s %r", _Sneaky("private-value"), _Holder())
    log.info(ValueError(PLAIN))
    log.info(_Holder())
    lines = _lines(capsys)
    _clean(lines)
    assert len(lines) == 25
    assert lines[0]["message"] == "login failed for [text] with [text]"
    assert "message" not in lines[19] and lines[19]["logger"] == "t"
    assert "test_kernel_monitoring_logs.py:" in str(lines[19]["at"])


def test_harmless_values_are_filled_in(capsys):
    setup_monitoring(None, _settings(log_codes="paystack"))
    identifier = uuid.UUID("0b9c6f2e-7a4d-4a53-9a52-3f1f9a1b2c3d")
    log = logging.getLogger("t")
    log.info("%d of %s items, %.2f, %s", 3, 7, Decimal("1.5"), True)
    log.info("party %s provider %s %s", identifier, "paystack", _Colour.RED)
    log.info("status code %s after %s", 502, "timeout")
    assert [line["message"] for line in _lines(capsys)] == [
        "3 of 7 items, 1.50, True",
        f"party {identifier} provider paystack red",
        "status code 502 after timeout",
    ]


def test_exceptions_carry_no_message_source_or_local_variables(capsys):
    setup_monitoring(None, _settings())
    try:
        try:
            _fail()
        except ValueError as exc:
            raise RuntimeError(LINK) from exc
    except RuntimeError:
        logging.getLogger("t").exception("job stopped")
    (line,) = _lines(capsys)
    assert line["exception"].startswith("RuntimeError\n")
    assert "caused by ValueError" in line["exception"]
    assert "_fail" in line["exception"]
    assert "rejected" not in line["exception"]


def test_exception_messages_are_redacted_when_switched_on(capsys):
    setup_monitoring(None, _settings(log_exception_messages=True))
    try:
        raise ValueError("no route to " + LINK)
    except ValueError:
        logging.getLogger("t").exception("x")
    assert "no route to [link]" in _lines(capsys)[0]["exception"]


def test_thread_finalizer_warning_and_asyncio_errors(capsys):
    setup_monitoring(None, _settings())
    thread = threading.Thread(target=_fail)
    thread.start()
    thread.join()

    class Finalised:
        def __del__(self) -> None:
            raise ValueError(PLAIN)

    Finalised()
    with warnings.catch_warnings():
        warnings.simplefilter("always")
        warnings.showwarning = sys.modules["dotmac_kernel.monitoring.logs"]._warning
        warnings.warn(f"unexpected value {PERSON}", UserWarning, stacklevel=1)

    async def lost() -> None:
        async def boom() -> None:
            raise ValueError(PLAIN)

        task = asyncio.ensure_future(boom())
        await asyncio.sleep(0.01)
        del task
        gc.collect()

    asyncio.run(lost())
    lines = _lines(capsys)
    _clean(lines)
    assert [line["logger"] for line in lines] == [
        "dotmac.uncaught",
        "dotmac.uncaught",
        "py.warnings",
        "asyncio",
    ]
    assert lines[2]["warning_category"] == "UserWarning"
    assert str(lines[3]["exception"]).startswith("ValueError")


def test_a_failing_line_is_replaced_and_a_failed_write_is_counted(capsys, monkeypatch):
    setup_monitoring(None, _settings())
    with monkeypatch.context() as patch:
        patch.setattr("dotmac_kernel.monitoring.logs.scrub_text", lambda text: 1 / 0)
        logging.getLogger("t").info("plain message")
    assert _lines(capsys)[0]["message"] == "[redaction failed]"

    class Closed:
        def write(self, text: str) -> None:
            raise OSError

        def flush(self) -> None:
            raise OSError

    before = failed_writes_total()
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", Closed())
        logging.getLogger("t").info("plain message")
    written()
    assert failed_writes_total() == before + 1


def test_no_later_handler_can_write_around_the_redactor(capsys):
    own = logging.getLogger("own")
    own.handlers = [logging.StreamHandler(sys.stdout)]
    own.propagate = False
    setup_monitoring(None, _settings())
    setup_monitoring(None, _settings())
    logging.basicConfig(force=True)
    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "handlers": {"h": {"class": "logging.StreamHandler"}},
            "loggers": {"later": {"handlers": ["h"], "propagate": False}},
            "root": {"handlers": ["h"]},
        }
    )
    later = logging.getLogger("later")
    later.addHandler(logging.StreamHandler(sys.stderr))
    for logger in (own, later, logging.getLogger("t")):
        logger.warning("value %s", PLAIN)
    logging.getLogger("uvicorn.access").warning("GET /x?token=%s", TOKEN)
    lines = _lines(capsys)
    _clean(lines)
    assert [line["message"] for line in lines] == ["value [text]"] * 3


def test_setup_logging_leaves_standard_output_alone(capsys):
    setup_logging()
    logging.getLogger("t").warning("hello")
    written()
    out = capsys.readouterr()
    assert out.out == "" and json.loads(out.err)["message"] == "hello"


def test_a_line_inside_a_request_names_the_organisation(capsys, monkeypatch):
    tenant_id = uuid.uuid4()
    app = FastAPI()

    @app.get("/work")
    def work() -> dict[str, str]:
        logging.getLogger("t").info("working")
        return {}

    monkeypatch.setattr(
        TenantResolverMiddleware,
        "_resolve",
        lambda self, host: SimpleNamespace(id=tenant_id, slug="s"),
    )
    app.add_middleware(TenantResolverMiddleware)
    setup_monitoring(app, _settings())
    _get(app, "/work")
    (line,) = (line for line in _lines(capsys) if line["logger"] == "t")
    assert line["tenant_id"] == str(tenant_id)


def _app() -> FastAPI:
    app = FastAPI()

    @app.get("/invite/{code}")
    def invite(code: str) -> dict[str, str]:
        return {"ok": "yes"}

    @app.get("/broken/{code}")
    def broken(code: str) -> None:
        _fail()

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"ok": "yes"}

    app.add_middleware(ObservabilityMiddleware, trust_inbound_request_id=True)
    return app


def _get(app: FastAPI, *paths: str, **kwargs: object) -> list[httpx.Response]:
    async def run() -> list[httpx.Response]:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            return [await c.get(path, **kwargs) for path in paths]  # type: ignore[arg-type]

    return asyncio.run(run())


def test_request_lines_name_the_route_and_never_the_link(capsys):
    app = _app()
    setup_monitoring(app, _settings(request_failed_message="request_failed"))
    logging.getLogger("httpx").setLevel(logging.WARNING)
    _get(app, f"/invite/{TOKEN}?password={PASSWORD}", f"/nowhere/{TOKEN}", "/health")
    _get(app, f"/broken/{TOKEN}")
    lines = [line for line in _lines(capsys) if line["logger"] == "app.requests"]
    assert [(line["path"], line["message"]) for line in lines] == [
        ("/invite/{code}", "request"),
        ("<unmatched>", "request"),
        ("/broken/{code}", "request_failed"),
    ]
    assert lines[0]["method"] == "GET" and lines[0]["request_id"]


def test_a_request_id_is_limited(capsys):
    app = _app()
    setup_monitoring(app, _settings())
    bad = "x" * 65
    first, second = _get(app, "/invite/a", headers={"x-request-id": bad}) + _get(
        app, "/invite/a", headers={"x-request-id": "abc-123"}
    )
    assert first.headers["x-request-id"] != bad
    assert second.headers["x-request-id"] == "abc-123"
    assert valid_request_id("a b") is None and valid_request_id("a\n") is None
    written()
    capsys.readouterr()


def test_bound_context_is_cleared(capsys):
    setup_monitoring(None, _settings(), "worker")
    with pytest.raises(RuntimeError):
        with bind_context(
            correlation_id=CORRELATION, tenant_id=TENANT, request_id="bad id"
        ):
            logging.getLogger("t").info("inside")
            raise RuntimeError
    assert current_context() == {}
    (line,) = _lines(capsys)
    assert (line["correlation_id"], line["tenant_id"]) == (CORRELATION, TENANT)
    assert "request_id" not in line


def test_settings_read_the_apps_own_names_and_refuse_bad_ones(monkeypatch):
    for name in ("MONITORING_SERVICE_NAME", "MONITORING_LOG_TAG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OLD_NAME", "old")
    names = {"service_name": "OLD_NAME"}
    assert MonitoringSettings.load(names).tag == "old"
    monkeypatch.setenv("MONITORING_SERVICE_NAME", "new")
    assert MonitoringSettings.load(names).service_name == "new"
    monkeypatch.setenv("MONITORING_LOG_LEVEL", PASSWORD)
    with pytest.raises(SettingsError, match="MONITORING_LOG_LEVEL") as caught:
        MonitoringSettings.load()
    assert PASSWORD not in str(caught.value)
    monkeypatch.delenv("MONITORING_SERVICE_NAME")
    monkeypatch.delenv("MONITORING_LOG_LEVEL")
    with pytest.raises(SettingsError, match="SERVICE_NAME"):
        MonitoringSettings.load()


def test_the_install_call_needs_only_a_default_name(monkeypatch):
    monkeypatch.delenv("MONITORING_SERVICE_NAME", raising=False)
    app = FastAPI()
    setup_monitoring(app, default_service_name="svc")
    assert app.state.monitoring_settings.service_name == "svc"
    with pytest.raises(ValueError, match="component"):
        setup_monitoring(None, _settings(), "cron")


def test_repeats_are_recognised_without_showing_the_address(capsys):
    setup_monitoring(None, _settings(log_record_types="account,person"))
    log = logging.getLogger("t")
    for address in (
        "192.0.2.10",
        "192.0.2.10",
        "192.0.2.11",
        "2001:db8::1",
        "2001:db8::2",
    ):
        log.warning(
            "sign-in failed",
            extra={
                "client_address": address,
                "person_id": "person:42",
                "account_id": "account:7",
            },
        )
    lines = _lines(capsys)
    codes = [line["network_code"] for line in lines]
    assert codes[0] == codes[1] != codes[2] and codes[3] == codes[4]
    assert codes[0] == network_code("192.0.2.10")
    assert lines[0]["person_id"] == "person:42"
    assert lines[0]["account_id"] == "account:7"
    assert not any("client_address" in line for line in lines)
    assert "192.0.2" not in json.dumps(lines) and "2001:db8" not in json.dumps(lines)


def test_the_code_is_keyed(monkeypatch):
    first = network_code("192.0.2.10")
    monkeypatch.setattr(settings, "session_hash_secret", "another-key-for-the-test")
    assert network_code("192.0.2.10") != first
    assert network_code("not an address") is None


def _global_state() -> dict[str, object]:
    loggers = {
        name: logging.getLogger(None if name == "root" else name)
        for name in ("root", "uvicorn", "uvicorn.access", "httpx", "own", "later")
    }
    return {
        "loggers": {
            name: (tuple(x.handlers), x.level, x.propagate, x.disabled)
            for name, x in loggers.items()
        },
        "add": logging.Logger.addHandler,
        "remove": logging.Logger.removeHandler,
        "last_resort": logging.lastResort,
        "factory": logging.getLogRecordFactory(),
        "hooks": (sys.excepthook, threading.excepthook, sys.unraisablehook),
        "warnings": (warnings.showwarning, list(warnings.filters)),
    }


def test_the_undo_is_complete():
    own = logging.getLogger("own")
    own.handlers = [logging.StreamHandler(sys.stdout)]
    own.propagate = False
    before = _global_state()
    setup_monitoring(None, _settings(log_level="DEBUG"))
    setup_logging()
    assert _global_state() != before
    uninstall_logging()
    after = _global_state()
    for name, state in before["loggers"].items():
        assert after["loggers"][name] == state, name
    assert after == before


@pytest.mark.parametrize(
    "value",
    [
        4821,
        "4821",
        "482913",
        19900101,
        "1990-01-01",
        "08031234567",
        "+2348031234567",
        ACCOUNT,
        "Sunny-Lagos-88",
        "INV-1",
        "person:08031234567",
        "otp:4821",
        "person:ada",
    ],
)
def test_an_id_field_holds_only_the_forms_of_our_ids(value):
    for name in ("actor_id", "person_id", "tenant_id", "request_id", "customer_id"):
        assert check_field(name, value, (), {"person"}) == "[hidden]", name


def test_the_forms_that_are_ids():
    assert check_field("person_id", "ada.okonkwo", ()) == "[hidden]"
    for value in (TENANT, uuid.UUID(TENANT), CORRELATION, "person:42"):
        assert check_field("person_id", value, (), {"person"}) == str(value)
    assert check_field("count", 8031234567, ()) == "[hidden]"


def test_a_dotted_actor_is_a_service_or_nobody(capsys):
    setup_monitoring(None, _settings())
    log = logging.getLogger("t")
    for kind in ("service", "user"):
        log.info("x", extra={"actor_kind": kind, "actor_id": "billing.relay"})
    assert [line["actor_id"] for line in _lines(capsys)] == [
        "billing.relay",
        "[hidden]",
    ]


def test_a_text_status_does_not_reach_the_caller_as_an_error(capsys):
    setup_monitoring(None, _settings(request_failed_message="request_failed"))
    logging.getLogger("app.requests").info(
        "x", extra={"status_code": PLAIN, "path": "/health"}
    )
    assert _lines(capsys)[0]["status_code"] == "[hidden]"


def test_messages_need_no_source_file(capsys, tmp_path):
    """Compiled code whose source is gone, as in a hardened image."""
    setup_monitoring(None, _settings())
    code = compile(
        "def run(log, value):\n"
        "    log.info('fixed message %s', value)\n"
        "    log.info(f'built {value}')\n"
        "    other = 'held in a variable'\n"
        "    log.info(value)\n",
        str(tmp_path / "gone.py"),
        "exec",
    )
    namespace: dict[str, object] = {}
    exec(code, namespace)  # noqa: S102
    namespace["run"](logging.getLogger("t"), PLAIN)  # type: ignore[operator]
    lines = _lines(capsys)
    _clean(lines)
    assert [line.get("message") for line in lines] == [
        "fixed message [text]",
        None,
        None,
    ]


class _Shipper(logging.Handler):
    """Stands for a log shipper: it reads the whole record."""

    def __init__(self) -> None:
        super().__init__()
        self.seen: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.seen.append(repr(record.__dict__) + self.format(record))


def test_an_unknown_handler_is_refused_at_the_start():
    logger = logging.getLogger("own")
    shipper = _Shipper()
    logger.handlers = [shipper]
    before = sys.excepthook
    with pytest.raises(LogHandlerRefused, match="_Shipper on logger 'own'"):
        setup_monitoring(None, _settings())
    assert logger.handlers == [shipper] and sys.excepthook is before


def test_an_unknown_handler_cannot_be_attached_later():
    setup_monitoring(None, _settings())
    for handler in (_Shipper(), logging.handlers.SocketHandler("localhost", 9)):
        with pytest.raises(LogHandlerRefused, match="closed_handler"):
            logging.getLogger("later").addHandler(handler)


@pytest.mark.parametrize("attach_first", [True, False], ids=["before", "after"])
def test_a_wrapped_handler_gets_the_finished_line_only(capsys, attach_first):
    shipper = _Shipper()
    logger = logging.getLogger("own")
    logger.handlers, logger.propagate = [], True
    if attach_first:
        logger.addHandler(closed_handler(shipper))
    setup_monitoring(None, _settings())
    if not attach_first:
        logger.addHandler(closed_handler(shipper))
    try:
        _fail()
    except ValueError:
        logger.exception("sent %s", PASSWORD, extra={"reset_link": LINK})
    (line,) = _lines(capsys)
    (seen,) = shipper.seen
    for secret in SECRETS:
        assert secret not in seen
    assert "sent [text]" in seen and line["message"] == "sent [text]"
