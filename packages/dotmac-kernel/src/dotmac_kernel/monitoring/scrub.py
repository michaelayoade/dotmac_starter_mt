"""Take secrets out of the log lines and error reports of an app that keeps its
own log set-up.

`logs.install_logging` is closed by default and writes its own lines. An app
that writes its own cannot use it, so here the text is kept and what must not be
in it is removed: an outside address keeps only its scheme and host; keys,
tokens, passwords, e-mail addresses, account and phone numbers go. The error's class,
the status and the service stay.

`install_redaction()` once, first thing, in web, worker, beat and every script.
It works on the record itself, so it holds for any handler or formatter added
before or after. `scrub_event` is the same rules for an error reporter's events
and breadcrumbs. Neither raises, and neither drops a line or a report.

An account number is known by the name of its field or the words before it, not
by its length, so that document numbers and request ids stay readable.

Not covered: `print`, an account number written with spaces or dashes or with
nothing to say what it is, and a secret that nothing names and that looks like
an ordinary word.
"""

from __future__ import annotations

import logging
import re
import sys
import threading
import traceback
from collections.abc import Mapping
from types import TracebackType
from typing import Any

from dotmac_kernel.database_errors import install_database_error_cleaning
from dotmac_kernel.locked_reads import install_fresh_locked_reads
from dotmac_kernel.monitoring import logs
from dotmac_kernel.monitoring.redaction import (
    _DETAIL,
    _JWT,
    _PARAMETERS,
    _PRIVATE_KEY,
    _SENSITIVE_WORDS,
    REDACTED,
    _opaque,
    is_sensitive_name,
)

#: Longer text is cut, so one huge value cannot hold the process.
MAX_SCRUBBED = 20_000
FAILED = "[redaction failed]"

QUIET_LOGGERS = ("httpx", "httpcore", "requests", "urllib3")

#: Sensitive by the one list, but what they hold is read and scrubbed, not
#: hidden: an address keeps its host, an error its kind.
_SCRUBBED_NOT_HIDDEN = frozenset(
    "url uri href link links headers name email statement".split()
)
#: A span's or an error report's query and fragment: dropped whole.
_DROPPED = frozenset(
    "http.query http.fragment url.query url.fragment query_string".split()
)
#: A path segment after one of these is what lets its holder in.
_TOKEN_ROUTES = frozenset(
    """reset reset-password password-reset invite invitation token verify confirm
    activate magic magic-link hook hooks webhook webhooks share unsubscribe""".split()
)
#: Kept at each end of a chain or a group too long to write in full.
_KEPT = 10

_URL = re.compile(r"(?<![A-Za-z0-9+.-])([A-Za-z][A-Za-z0-9+.-]{0,30}+)://([^\s\"<>]++)")
_HOST = re.compile(r"(?:[\w.-]{1,255}|\[[0-9A-Fa-f:.%]{2,64}\])(?::\d{1,5})?")
#: The address a connection error names without its host.
_URL_AFTER = re.compile(r"\b(url:\s{0,3})/[^\s\"<>)]*+", re.I)
_AUTH = re.compile(r"(?<![\w-])(bearer|basic)\s++[A-Za-z0-9._~+/=-]{6,}+", re.I)
_KNOWN_KEY = re.compile(r"(?<![\w-])(?:sk|pk|rk|whsec)_[A-Za-z0-9_-]{8,}+")
_QUOTED = re.compile(r"\"(?:\\.|[^\"\\\n])*+\"|'(?:\\.|[^'\\\n])*+'")
#: A name and what joins it to its value, also when URL encoded.
_NAMED = re.compile(
    r"(?:(?<![\w.%-])|(?<=%3F)|(?<=%26))(?P<key>[\w.-]{1,64}+)"
    r"(?P<sep>\\?[\"']?(?:\s{0,8}+:\s{0,8}+|\s{1,8}+=\s{0,8}+|=|%3D))",
    re.I,
)
#: Where a secret written without quotes ends: the line, or the next field.
_VALUE_END = re.compile(
    r"[\r\n]|&|%26"
    r"|[,;]\s{0,4}+[\"']?[\w.-]{1,40}+[\"']?\s{0,4}+[:=]"
    r"|\s(?=[\w.-]{1,40}+=|(?:status|service)\b)"
    r"|[}\])](?=[,\s}\])\"']|$)"
    r"|[\"'](?=[,)}\]]|$)"
)
_ONE_WORD = re.compile(r"[^\s,;&}\])\"']*+")
# An apostrophe is an ordinary part of an address, so it does not end one.
_EMAIL = re.compile(
    r"(?<![\w.!#$%&'*+/=?^`{|}~-])"
    r"(?:\"[^\"\n]{1,64}\"|(?:[\w.!#$&'*+/=?^`{|}~-]|%(?!40)){1,64}+)"
    r"(?:@|%40)"
    r"(?:\[[0-9A-Fa-f:.]{2,64}\]|[\w-]{1,63}+(?:\.[\w-]{1,63}+){1,8})"
)
#: After words that say an account or identity number follows.
_NAMED_NUMBER = re.compile(
    r"\b((?:bank[ _])?(?:account|acct|a/c|nuban|bvn|nin|beneficiary)"
    r"(?:[ _](?:number|no\.?|num))?\b[^\d\n]{0,40}?)(?<![A-Za-z])\d{6,}+(?![\w-])",
    re.I,
)
#: After words that say a phone number follows, and any number with a "+".
_NAMED_PHONE = re.compile(
    r"\b((?:phone|sms|whatsapp|recipient|msisdn)(?:[ _](?:number|no\.?|num))?\b"
    r"[^\d\n+]{0,40}?)(?<![\w-])(?<!batch )"
    # Spaces and hyphens only from a start a phone number has, not from a date's.
    r"(?:(?:\+|0|234)(?:[ -]?\d){6,14}+|\d{7,15}+)(?![\w-])",
    re.I,
)
_PLUS_PHONE = re.compile(r"(?<![\w+])\+\d{10,15}+(?![\w-])")
_NAMED_IBAN = re.compile(
    r"\b(iban\b[^\w\n]{0,5}+(?:is\s)?)[A-Z]{2}\d{2}[A-Z0-9]{11,30}+", re.I
)
_ACCOUNT_NAMES = ("account", "acct", "beneficiary", "iban", "nuban", "bvn", "nin")
_PATH = re.compile(r"(?<![^\s\"'(=:])/[^\s\"'<>)?#]++")
#: The statement a database error quotes. It is kept: it says where it failed.
_SQL_BLOCK = re.compile(
    r"\[SQL: (?=\s*+(?:\(?SELECT|INSERT|UPDATE|DELETE|WITH|CREATE|ALTER|DROP|SAVEPOINT"
    r"|RELEASE|ROLLBACK|COMMIT|SET|LOCK|TRUNCATE|COPY|CALL|DO|BEGIN|GRANT|REVOKE"
    r"|EXPLAIN|REFRESH|MERGE|VALUES)\b)",
    re.I,
)
_SQL_END = re.compile(r"\]\n(?:\[parameters|\[SQL parameters|\(Background on)")
_SQL_END_OF_LINE = re.compile(r"\](?=\n|$)")
#: What a statement built by hand can carry: quoted words, long numbers.
_SQL_QUOTED = re.compile(r"'(?:\\.|''|[^'\\])*+(?:'|$)", re.S)
_SQL_DOLLAR = re.compile(r"\$([A-Za-z_]\w{0,30}|)\$.*?(?:\$\1\$|$)", re.S)
_SQL_NUMBER = re.compile(r"(?<![\w$])\d{7,}+(?!\w)")
_STATEMENT = re.compile("\0(\\d+)\0")
#: A long hex value may be a secret key. It is read only when its name says it
#: is the fingerprint of something.
_HEX_VALUE = re.compile(r"(?:sha(?:1|256|512):)?[0-9a-fA-F]{32,}+")
_FINGERPRINT_WORDS = frozenset(
    "sha1 sha256 sha512 digest checksum fingerprint commit image".split()
)
_HASHED_THINGS = frozenset("file content document image commit".split())
_WORDS_BEFORE = re.compile(
    r"((?:[\w.-]{1,64}+[ \t]){0,2}[\w.-]{1,64}+)(?:[ \t]is)?[\"']?\s{0,3}+[=:@]?"
    r"\s{0,3}+[\"']?$"
)
#: Not `_OPAQUE`: a value after "=" is a value of its own.
_LONG_WORD = re.compile(r"(?<![\w+-])[A-Za-z0-9_+-]{20,}+={0,2}+")
_ID_BEFORE = re.compile(r"id[\"']?\s{0,3}+[=:]?\s{0,3}+[\"']?$", re.I)


def _words(name: str) -> list[str]:
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name[:100]).lower()
    return [part for part in re.split(r"[^a-z0-9]+", words) if part]


def _is_hidden(name: str) -> bool:
    """Whether what a field of this name holds is hidden whole."""
    parts = _words(name)
    # A readable word keeps its place: `auth_url` does not end in `auth`.
    rest = ["x" if part in _SCRUBBED_NOT_HIDDEN else part for part in parts]
    return is_sensitive_name("_".join(rest)) or "".join(parts) in (
        _SENSITIVE_WORDS - _SCRUBBED_NOT_HIDDEN
    )


def _is_account(name: str) -> bool:
    parts = _words(name)
    return any(part in _ACCOUNT_NAMES for part in parts) and parts[-1] != "id"


def _holds_number(name: str, value: str) -> bool:
    """Whether a field's value is an account or a phone number."""
    if _is_account(name):
        return re.fullmatch(r"\d{6,}", value) is not None
    return (
        _words(name)[-1:] in (["sms"], ["whatsapp"], ["recipient"])
        and re.fullmatch(r"\+?\d(?:[ -]?\d){6,14}", value) is not None
    )


def _url(match: re.Match[str]) -> str:
    scheme, rest = match.group(1), match.group(2)
    tail = rest[len(rest.rstrip("'\")]}>,.;:")) :]
    rest = rest[: len(rest) - len(tail)]
    authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
    if "@" in authority:
        authority = authority.rsplit("@", 1)[1]
    elif "@" in rest and ":" in authority and "." not in authority:
        # A password holding "/", "?" or "#": the host follows the last "@".
        authority = re.split(r"[/?#]", rest.rsplit("@", 1)[1], maxsplit=1)[0]
    if not _HOST.fullmatch(authority):
        authority = REDACTED if authority else ""
    return f"{scheme}://{authority}{tail}"


def _assignments(text: str) -> str:
    """Hide what follows the name of a secret, up to the next field."""
    done: list[str] = []
    copied = 0
    for found in _NAMED.finditer(text):
        key, start = found.group("key"), found.end()
        # `TokenError: ...` names a class of error, not a token.
        if start < copied or key.endswith(("Error", "Exception", "Warning")):
            continue
        if not _is_hidden(key) or text.startswith(REDACTED, start):
            continue
        # `token= HTTP/1.1`: nothing was given.
        if start >= len(text) or text[start].isspace():
            continue
        quoted = _QUOTED.match(text, start)
        if quoted is not None:
            start, end = start + 1, quoted.end() - 1
        elif _is_account(key):
            word = _ONE_WORD.match(text, start)
            end = word.end() if word else start
        else:
            stop = _VALUE_END.search(text, start)
            end = stop.start() if stop else len(text)
        if end > start:
            done += [text[copied:start], REDACTED]
            copied = end
    return "".join([*done, text[copied:]])


def _path(match: re.Match[str]) -> str:
    segments = match.group(0).split("/")
    before = ""
    for index, segment in enumerate(segments):
        lower, upper = segment != segment.upper(), segment != segment.lower()
        digit = any(c.isdigit() for c in segment)
        if (
            (before in _TOKEN_ROUTES and (digit or upper or len(segment) >= 12))
            or (lower and upper and digit and len(segment) >= 8)
            or (segment.startswith("bot") and ":" in segment)
        ):
            segments[index] = REDACTED
        before = segment.lower()
    return "/".join(segments)


def _is_fingerprint(name: str) -> bool:
    parts = set(_words(name))
    if _is_hidden(name):
        return False
    return bool(parts & _FINGERPRINT_WORDS) or (
        "hash" in parts and bool(parts & _HASHED_THINGS)
    )


def _long_value(match: re.Match[str]) -> str:
    value = match.group(0)
    start = match.start()
    if len(value) < 32 or _ID_BEFORE.search(match.string, 0, start):
        return value
    if _HEX_VALUE.fullmatch(value):
        before = _WORDS_BEFORE.search(match.string, max(0, start - 100), start)
        words = before.group(1).split() if before else []
        # `token sha256 ...` is still a token.
        if (
            words
            and _is_fingerprint("_".join(words[-2:]))
            and not any(_is_hidden(word) for word in words)
        ):
            return value
    return _opaque(match)


def _statement(sql: str) -> str:
    sql = _SQL_DOLLAR.sub("$$[redacted]$$", sql)
    sql = _SQL_QUOTED.sub("'[redacted]'", sql)
    sql = _EMAIL.sub("[email]", sql)
    return _SQL_NUMBER.sub("[number]", sql)


def _set_aside(text: str) -> tuple[str, list[str]]:
    """The text with each quoted statement taken out, already cleaned."""
    statements: list[str] = []
    done: list[str] = []
    copied = 0
    for found in _SQL_BLOCK.finditer(text):
        if found.start() < copied:
            continue
        end = _SQL_END.search(text, found.end()) or _SQL_END_OF_LINE.search(
            text, found.end()
        )
        if end is None:
            continue
        done += [text[copied : found.start()], f"\0{len(statements)}\0"]
        statements.append(f"[SQL: {_statement(text[found.end() : end.start()])}]")
        copied = end.start() + 1
    return "".join([*done, text[copied:]]), statements


def scrub(text: str) -> str:
    """The text without addresses' paths, keys, e-mail addresses and account
    numbers."""
    if len(text) > MAX_SCRUBBED:
        # Cut at a space, so that no half of a value is left unrecognised.
        head = text[:MAX_SCRUBBED]
        text = head[: max(head.rfind(" "), head.rfind("\n"), 0)] + " [cut]"
    text = text.replace("\0", "")
    found = _PRIVATE_KEY.search(text)
    if found is not None:
        text = text[: found.start()] + "[private-key]"
    text, statements = _set_aside(text)
    cut = _PARAMETERS.search(text)
    if cut is not None:
        text = text[: cut.start()] + "[parameters]"
    text = _DETAIL.sub("[detail]", text)
    # Addresses a module declared to hold a key (`hide_path_below`), with or
    # without a host in front.
    from dotmac_kernel.middleware.observability import _shown_path

    text = _shown_path(text)
    text = _URL.sub(_url, text)
    text = _URL_AFTER.sub(r"\1[path]", text)
    text = _AUTH.sub(lambda m: f"{m.group(1)} {REDACTED}", text)
    text = _assignments(text)
    text = _PATH.sub(_path, text)
    text = _JWT.sub(REDACTED, text)
    text = _KNOWN_KEY.sub(REDACTED, text)
    text = _EMAIL.sub("[email]", text)
    text = _NAMED_NUMBER.sub(r"\1[number]", text)
    text = _NAMED_IBAN.sub(r"\1[number]", text)
    text = _NAMED_PHONE.sub(r"\1[number]", text)
    text = _PLUS_PHONE.sub("[number]", text)
    text = _LONG_WORD.sub(_long_value, text)
    return _STATEMENT.sub(lambda m: statements[int(m.group(1))], text)


def _safe(value: object) -> str:
    try:
        return scrub(str(value))
    except Exception:
        return FAILED


def _value(value: Any, depth: int = 0, name: str = "", named: bool = False) -> Any:
    """A field's value, scrubbed; unchanged values keep their type. `named` says
    a name above called it a fingerprint."""
    if name and value not in (None, "", True, False):
        if _is_hidden(name):
            return REDACTED
        if _holds_number(name, str(value)):
            return "[number]"
    if value is None or type(value) in (bool, int, float):
        return value
    if depth > 8:
        return "[cut]"
    named = named or bool(name) and _is_fingerprint(name)
    if isinstance(value, str):
        if named and _HEX_VALUE.fullmatch(value):
            return value
        clean = scrub(value)
        return value if clean == value else clean
    if isinstance(value, Mapping):
        return {
            _value(key, depth + 1): _value(
                item, depth + 1, key if isinstance(key, str) else "", named
            )
            for key, item in value.items()
        }
    if isinstance(value, list | tuple | set | frozenset):
        return [_value(item, depth + 1, named=named) for item in value]
    text = str(value)
    clean = scrub(text)
    return value if clean == text else clean


class _Scrubbed(Exception):
    """Stands in for a logged exception: its class name and scrubbed words."""

    def __str__(self) -> str:
        return str(self.args[0]) if self.args else ""


def _ends(items: list[Any]) -> tuple[list[Any], int]:
    """The first and the last of a long list, and how many are left out."""
    left = len(items) - 2 * _KEPT
    return (items[:_KEPT] + items[-_KEPT:], left) if left > 0 else (items, 0)


def _copy(error: BaseException, seen: set[int], depth: int) -> BaseException:
    """One exception as its class name and scrubbed words, with its traceback."""
    kind = type(error)
    names = {"__module__": kind.__module__, "__qualname__": kind.__qualname__}
    copy: BaseException
    notes = [_safe(note) for note in getattr(error, "__notes__", None) or ()]
    if isinstance(error, BaseExceptionGroup) and depth < _KEPT:
        members, left = _ends(list(error.exceptions))
        if left:
            notes.append(f"[{left} exceptions of the group left out]")
        group: Any = type(kind.__name__, (BaseExceptionGroup,), names)
        copy = group.__new__(
            group,
            _safe(error.message),
            [_stand_in(member, None, set(seen), depth + 1) for member in members],
        )
    else:
        words = _safe(error)
        copy = type(kind.__name__, (_Scrubbed,), names)(words)
    copy.__traceback__ = error.__traceback__
    if notes:
        copy.__notes__ = notes
    return copy


def _stand_in(
    error: BaseException,
    trace: TracebackType | None = None,
    seen: set[int] | None = None,
    depth: int = 0,
) -> BaseException:
    """A copy of an exception chain that any formatter can print safely. The
    original is never changed: the code that raised it may still use it."""
    seen = set() if seen is None else seen
    chain: list[BaseException] = [error]
    causes: list[bool] = []
    seen.add(id(error))
    node = error
    while True:
        cause = node.__cause__ is not None
        following = node.__cause__ if cause else node.__context__
        if following is None or (not cause and node.__suppress_context__):
            break
        if id(following) in seen:
            break
        seen.add(id(following))
        chain.append(following)
        causes.append(cause)
        node = following
    chain, left = _ends(chain)
    if left:
        causes = causes[:_KEPT] + causes[1 - _KEPT :]
    copies = [_copy(item, seen, depth) for item in chain]
    for index, cause in enumerate(causes):
        if cause:
            copies[index].__cause__ = copies[index + 1]
        else:
            copies[index].__context__ = copies[index + 1]
    if left:
        kept = copies[_KEPT - 1]
        kept.__notes__ = [
            *getattr(kept, "__notes__", ()),
            f"[{left} exceptions left out]",
        ]
    if trace is not None:
        copies[0].__traceback__ = trace
    return copies[0]


_STANDARD = frozenset(logging.makeLogRecord({}).__dict__) | {
    "message",
    "asctime",
    "taskName",
}


def _blank(value: object) -> object:
    """Nothing of the value, in a kind its place in the template still takes."""
    if value is None or type(value) is bool:
        return value
    if type(value) is int:
        return 0
    if type(value) is float:
        return 0.0
    return REDACTED


def _shown(record: logging.LogRecord) -> bool:
    """Whether the line, as it now reads, has nothing left to remove."""
    try:
        line = record.getMessage()
    except Exception:
        return False
    return scrub(line) == line


def _with_arguments(record: logging.LogRecord) -> bool:
    """Clean the arguments and keep them, as many and of the same kinds: some
    formatters read them, and a line they cannot read is lost."""
    args = record.args
    if type(record.msg) is not str or not args:
        return False
    named = isinstance(args, Mapping)
    given: dict[Any, Any] = dict(args if named else enumerate(args))  # type: ignore[arg-type]

    def put(values: dict[Any, Any]) -> None:
        record.args = values if named else tuple(values.values())

    whole = scrub(record.getMessage())
    cleaned = {
        k: v
        if isinstance(v, str) and _HEX_VALUE.fullmatch(v) and v in whole
        else _value(v, name=k if named else "")
        for k, v in given.items()
    }
    if record.name.startswith("urllib3"):
        cleaned = {
            k: _PATH.sub("[path]", v) if isinstance(v, str) else v
            for k, v in cleaned.items()
        }
    put(cleaned)
    if _shown(record):
        return True
    # The words around an argument show what it is.
    try:
        line = scrub(record.getMessage())
    except Exception:
        line = ""
    put({k: v if str(v) in line else _blank(v) for k, v in cleaned.items()})
    if _shown(record):
        return True
    put({k: _blank(v) for k, v in cleaned.items()})
    return _shown(record)


def _clean_message(record: logging.LogRecord) -> None:
    whole = record.getMessage()
    clean = scrub(whole)
    if record.name.startswith("urllib3"):
        clean = _PATH.sub("[path]", clean)
    if clean == whole:
        return
    if _with_arguments(record):
        return
    record.msg, record.args = clean, None


def _clean_unreadable(record: logging.LogRecord) -> None:
    """A line that cannot be read is still written, without its values."""
    failed = f"{FAILED} at line {record.lineno}"
    try:
        if type(record.msg) is str and type(record.args) is tuple and record.args:
            record.msg = scrub(record.msg)
            record.args = tuple(_blank(item) for item in record.args)
            if _shown(record):
                return
    except Exception:
        record.args = None
    record.msg, record.args = failed, None


def _clean_record(record: logging.LogRecord) -> None:
    try:
        _clean_message(record)
    except Exception:
        _clean_unreadable(record)
    for key in [k for k in record.__dict__ if k not in _STANDARD]:
        try:
            setattr(record, key, _value(record.__dict__[key], name=key))
        except Exception:
            setattr(record, key, FAILED)
    if record.exc_info and record.exc_info[1] is not None:
        try:
            copy = _stand_in(record.exc_info[1], record.exc_info[2])
            record.exc_info = (type(copy), copy, copy.__traceback__)
        except Exception:
            name = record.exc_info[0].__name__ if record.exc_info[0] else "Error"
            record.exc_info = None
            record.exc_text = f"{name}: {FAILED}"
    if record.stack_info:
        record.stack_info = _safe(record.stack_info)


_originals: dict[str, Any] = {}


def _print_uncaught(kind: type[BaseException], error: BaseException | None) -> None:
    try:
        copy = _stand_in(error if error is not None else kind())
        text = "".join(traceback.format_exception(copy))
    except Exception:
        text = f"{kind.__name__}: {FAILED}\n"
    sys.stderr.write(text)


def _excepthook(kind, error, trace) -> None:
    _print_uncaught(kind, error.with_traceback(trace) if error else error)


def _thread_hook(args: threading.ExceptHookArgs) -> None:
    if args.exc_type is not SystemExit:
        _print_uncaught(args.exc_type, args.exc_value)


def install_redaction() -> None:
    """Scrub every log record and uncaught error of this process, and keep the
    HTTP client libraries from writing each request. Safe to repeat.

    Where the kernel's closed log set-up is installed, that one decides what a
    line holds and records are left to it. Database errors lose their row values
    too.
    """
    install_database_error_cleaning()
    install_fresh_locked_reads()
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    if _originals:
        return
    hooked = logs._installed is None
    make = logging.Logger.makeRecord
    _originals.update(
        make=make, excepthook=sys.excepthook, thread_hook=threading.excepthook
    )

    def make_record(self: logging.Logger, *args: Any, **kwargs: Any):
        record = make(self, *args, **kwargs)
        if logs._installed is None:
            _clean_record(record)
        return record

    logging.Logger.makeRecord = make_record  # type: ignore[method-assign]
    if hooked:
        sys.excepthook = _excepthook
        threading.excepthook = _thread_hook


def uninstall_redaction() -> None:
    """Put back what installing changed. For tests."""
    if not _originals:
        return
    logging.Logger.makeRecord = _originals["make"]  # type: ignore[method-assign]
    if sys.excepthook is _excepthook:
        sys.excepthook = _originals["excepthook"]
    if threading.excepthook is _thread_hook:
        threading.excepthook = _originals["thread_hook"]
    _originals.clear()


#: Ids and times the error reporter needs as they are.
_REPORT_KEPT = frozenset(
    """event_id trace_id span_id parent_span_id timestamp start_timestamp
    release sdk modules debug_meta""".split()
)


def _report(value: Any, depth: int = 0, name: str = "", named: bool = False) -> Any:
    if name in _REPORT_KEPT:
        return value
    if name == "vars":
        # Local variables of a frame: whatever the program held.
        return {}
    if name and value and _is_hidden(name):
        return REDACTED
    named = named or bool(name) and _is_fingerprint(name)
    if isinstance(value, Mapping) and depth <= 12:
        return {
            _safe(key): _report(item, depth + 1, str(key), named)
            for key, item in value.items()
            if str(key) not in _DROPPED
        }
    if isinstance(value, list | tuple) and depth <= 12:
        # Headers can come as [name, value] pairs.
        if len(value) == 2 and isinstance(value[0], str):
            if value[0] in _DROPPED or _is_hidden(value[0]):
                return [value[0], REDACTED]
        return [_report(item, depth + 1, named=named) for item in value]
    return _value(value, depth, name, named)


def scrub_event(event: dict[str, Any], hint: object = None) -> dict[str, Any]:
    """`before_send`, `before_send_transaction` and `before_breadcrumb` of an
    error reporter."""
    try:
        return _report(event)
    except Exception:
        # Still reported: that something failed, and its kind.
        kept = {k: event[k] for k in ("event_id", "timestamp", "level") if k in event}
        return {**kept, "message": FAILED}


__all__ = [
    "install_redaction",
    "scrub",
    "scrub_event",
]
