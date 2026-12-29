"""The only redactor, for logs now and for error reports and traces later.

Closed by default. A value is emitted only when its TYPE or FORMAT shows that it
cannot be a name, a password or a link: a small number, a UUID, a date, a code
from a declared list. Pattern matching (`scrub_text`) is a second net over text
that is ours anyway. It is never what protects a value.
"""

from __future__ import annotations

import datetime
import decimal
import enum
import hashlib
import ipaddress
import re
import uuid
from collections.abc import Collection, Iterable
from typing import Any

REDACTED = "[redacted]"
HIDDEN = "[hidden]"
#: A text argument that was not filled in.
TEXT = "[text]"
#: Nothing longer than this is ever matched against a pattern.
MAX_TEXT = 4000
#: A larger number may be an account or a phone number.
MAX_SHOWN_NUMBER = 1_000_000

#: Outcome words any app may log. An app adds its own in `MONITORING_LOG_CODES`.
DECLARED_CODES: frozenset[str] = frozenset(
    """ok success succeeded failed failure error denied refused invalid expired
    locked retry retrying skipped timeout unavailable accepted rejected sent
    queued deferred dead duplicate not_found""".split()
)

#: A field whose name holds one of these words is never emitted. The one list:
#: `monitoring.scrub` reads it too.
_SENSITIVE_WORDS = frozenset(
    """address authorization body cookie cookies credential credentials csrf
    dob dsn email firstname fullname headers href iban key lastname link links
    locals birth birthday birthdate msisdn name nin nuban bvn otp params pass
    passphrase password passwd phone pin psk pwd query secret secrets session
    signature sql statement surname token tokens url uri vars""".split()
)
#: And these anywhere in a name, however it is spelt.
_SENSITIVE_PARTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "apikey",
    "privatekey",
    "accesskey",
)
#: An account number's spellings, as whole words only: `account_not_found` is
#: not one.
_ACCOUNT_SPELLINGS = tuple(
    f"{account}{number}{plural}"
    for account in ("account", "acct")
    for number in ("no", "num", "number")
    for plural in ("", "s")
)
#: A template with one of these words gets no number, date or code filled in.
_SECRET_TEMPLATE = re.compile(
    r"pass|pwd|psk|wifi|token|secret|key|otp|\bpin\b|link|credential|cookie|"
    r"authori[sz]|signature|account|acct|\bnin\b|\bbvn\b|birth|\bdob\b|card|"
    r"phone|msisdn|(?<!status )(?<!error )(?<!exit )\bcode\b",
    re.I,
)

_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_CODE = re.compile(r"[a-z][a-z0-9_.:-]{0,63}")
_HEX_ID = re.compile(r"[0-9a-f]{32}")
#: Too short for an account or a phone number.
_TYPED_NUMBER = re.compile(r"\d{1,9}")
_ACTOR_CODE = re.compile(r"[a-z_]{1,32}(?:\.[a-z_]{1,32}){1,6}")
_DOTTED = re.compile(r"[a-z_][a-z0-9_]{0,63}(?:\.[a-z_][a-z0-9_]{0,63}){1,9}")
_SCOPE = re.compile(r"[a-z0-9_.:*-]{1,64}")
#: A version, revision or environment name.
RELEASE_VALUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+_-]{0,63}")
_METHOD = re.compile(r"[A-Z]{3,10}")
_WARNING = re.compile(r"[A-Za-z]{0,60}Warning")
_ORIGIN = re.compile(r"[\w.<>-]{1,80}(?:/[\w.<>-]{1,80}){0,3}:\d{1,7}")

# Second-net patterns. Each starts at a boundary and cannot go back over a run it
# has taken, so the time grows with the length and no faster.
_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY-----")
_PARAMETERS = re.compile(r"\[parameters:")
_SQL = re.compile(r"\[SQL:")
#: What a database says about a row goes to the end of the text: a value in it
#: may hold new lines. Other mentions go to the end of their line.
_DETAIL = re.compile(
    r"(?:DETAIL:|Failing row contains|Key \([^\n]{0,200}\)=\()[\s\S]*"
    r"|(?:DETAIL|Failing row|Key \()[^\n]*"
)
_AUTH = re.compile(r"(?<![\w-])(bearer|basic|apikey|token|digest)\s++\S++", re.I)
_URL = re.compile(r"(?<![a-zA-Z0-9+.-])[a-zA-Z][a-zA-Z0-9+.-]{1,30}+://[^\s\"'<>]*+")
_PATH = re.compile(r"(?<![^\s\"'(=])/[^\s\"'<>]++")
_PAIR_KEY = re.compile(
    r"(?<![\w.-])([\w.-]{1,64}+)\\{0,3}+[\"']?+\s{0,8}+[:=]", re.ASCII
)
_JWT = re.compile(r"(?<![\w-])eyJ[\w-]*+\.[\w-]++\.[\w-]*+")
_EMAIL = re.compile(
    r"(?<![^\s<>\"'=:(,])[^\s<>\"'=:(,@]{1,64}+@[^\s<>\"'@]{1,255}\.[A-Za-z]{2,24}"
)
_OPAQUE = re.compile(r"(?<![\w+=-])[A-Za-z0-9_+=-]{20,}+")
_LONG_HEX = re.compile(r"[0-9a-fA-F]{32,}")


_declared: set[str] = set()


def declare_constants(values: Iterable[str]) -> None:
    """Values the code itself defines, such as migration revision ids or names
    of states. Exactly these strings may be written. Never declare anything read
    from data or from a request."""
    for value in values:
        if type(value) is not str or not 0 < len(value) <= 128:
            raise ValueError("a declared constant is a short string")
        _declared.add(value)


def is_sensitive_name(name: str) -> bool:
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name[:100]).lower()
    parts = [part for part in re.split(r"[^a-z0-9]+", words) if part]
    joined = "".join(parts)
    # `auth` alone or as the last word holds the credential; `auth_type` does not.
    return (
        parts[-1:] == ["auth"]
        or any(part in _SENSITIVE_WORDS for part in parts)
        or any(piece in joined for piece in _SENSITIVE_PARTS)
        or any(
            "".join(parts[:end]).endswith(_ACCOUNT_SPELLINGS)
            for end in range(1, len(parts) + 1)
        )
    )


def fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


def _sql(text: str) -> str:
    """Replace a driver's statement block. The mark covers the statement only:
    one over the values could be used to guess them."""
    found = _SQL.search(text)
    if found is None:
        cut = _PARAMETERS.search(text)
        return text if cut is None else text[: cut.start()]
    rest = text[found.start() :]
    cut = _PARAMETERS.search(rest)
    statement = rest if cut is None else rest[: cut.start()]
    return f"{text[: found.start()]}[sql {fingerprint(statement.strip())}]"


def _pairs(line: str) -> str:
    """From the first `secret-name: value` on a line, hide the rest of it."""
    for found in _PAIR_KEY.finditer(line):
        if is_sensitive_name(found.group(1)):
            return f"{line[: found.end()]} {REDACTED}"
    return line


def _opaque(match: re.Match[str]) -> str:
    value = match.group(0)
    if _LONG_HEX.fullmatch(value) or (
        any(c.isdigit() for c in value)
        and any(c.islower() for c in value)
        and any(c.isupper() for c in value)
    ):
        return REDACTED
    return value


def scrub_text(text: str) -> str:
    """The second net: remove what patterns can find. Text past `MAX_TEXT` is cut
    before anything is matched."""
    text = text[:MAX_TEXT]
    found = _PRIVATE_KEY.search(text)
    if found is not None:
        text = text[: found.start()] + "[private-key]"
    text = _sql(text)
    text = _DETAIL.sub("[detail]", text)
    text = _AUTH.sub(lambda m: f"{m.group(1)} {REDACTED}", text)
    text = _URL.sub("[link]", text)
    text = _PATH.sub("[link]", text)
    text = _JWT.sub(REDACTED, text)
    text = "\n".join(_pairs(line) for line in text.split("\n"))
    text = _EMAIL.sub("[email]", text)
    return _OPAQUE.sub(_opaque, text)


def mentions_secret(template: str) -> bool:
    return _SECRET_TEMPLATE.search(template[:MAX_TEXT]) is not None


def is_safe_value(value: object, codes: Collection[str], *, secret: bool) -> bool:
    """Whether a value may be written as it is. Exact types only: a subclass can
    print anything. An enum member is a list declared in code."""
    kind = type(value)
    if value is None or kind is bool:
        return True
    if isinstance(value, enum.Enum):
        return type(value.value) is str and bool(_CODE.fullmatch(value.value))
    if secret:
        return False
    if kind in (int, float, decimal.Decimal):
        number: Any = value
        return bool(-MAX_SHOWN_NUMBER < number < MAX_SHOWN_NUMBER)
    # A date can be a birth date: it is shown only in a declared field.
    if kind in (uuid.UUID, datetime.timedelta):
        return True
    if kind is str:
        text = str(value)
        return bool(_UUID.fullmatch(text)) or text in codes or text in _declared
    return False


def _text(pattern: re.Pattern[str]):
    def check(value: object) -> bool:
        return type(value) is str and bool(pattern.fullmatch(value))

    return check


def _below(limit: int):
    def check(value: object) -> bool:
        return type(value) in (int, float) and 0 <= value < limit  # type: ignore[operator]

    return check


def _is_id(text: str) -> bool:
    return bool(_UUID.fullmatch(text) or _HEX_ID.fullmatch(text))


def _record_id(value: object, types: Collection[str] = ()) -> bool:
    """The forms our ids have: a UUID, or `<declared record type>:<id>`. A bare
    number or word is not one: it could be a code, a date or a phone number."""
    if type(value) is uuid.UUID:
        return True
    if type(value) is not str:
        return False
    if _is_id(value):
        return True
    kind, colon, rest = value.partition(":")
    return (
        bool(colon)
        and kind in types
        and (_is_id(rest) or bool(_TYPED_NUMBER.fullmatch(rest)))
    )


def is_actor_code(value: object) -> bool:
    return type(value) is str and bool(_ACTOR_CODE.fullmatch(value))


def _address(value: object) -> bool:
    if type(value) is not str:
        return False
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def _scopes(value: object) -> bool:
    return (
        type(value) in (list, tuple)
        and len(value) <= 50  # type: ignore[arg-type]
        and all(_text(_SCOPE)(item) for item in value)  # type: ignore[attr-defined]
    )


#: Fields naming a record. So does every other name ending in `_id`.
_ID_FIELDS = frozenset({"correlation_id", "request_id"})

_SHAPES = {
    "actor_kind": _text(re.compile(r"user|service|system|api_key|anonymous")),
    "actor_scopes": _scopes,
    "client_address": _address,
    "count": _below(MAX_SHOWN_NUMBER),
    "duration_ms": _below(10**9),
    "environment": _text(RELEASE_VALUE),
    "event_type": _text(_DOTTED),
    "method": _text(_METHOD),
    "network_code": _text(re.compile(r"n-[0-9a-f]{12}")),
    "origin": _text(_ORIGIN),
    "revision": _text(RELEASE_VALUE),
    "status_code": lambda v: type(v) is int and 100 <= v <= 599,
    "task_name": _text(_DOTTED),
    "version": _text(RELEASE_VALUE),
    "warning_category": _text(_WARNING),
}


def check_field(
    name: str,
    value: object,
    codes: Collection[str],
    record_types: Collection[str] = (),
) -> object:
    """The value of a named field if it has that field's shape, else `HIDDEN`."""
    shape = _SHAPES.get(name)
    if shape is not None:
        good = shape(value)
    elif name in _ID_FIELDS or name.endswith("_id"):
        good = _record_id(value, record_types) or (
            name == "actor_id" and is_actor_code(value)
        )
    else:
        # outcome, provider and any field an app adds.
        good = is_safe_value(value, codes, secret=False) or type(value) in (
            datetime.date,
            datetime.datetime,
        )
    if not good:
        return HIDDEN
    if isinstance(value, enum.Enum):
        return value.value
    if type(value) in (uuid.UUID, decimal.Decimal, datetime.timedelta):
        return str(value)
    if type(value) in (datetime.date, datetime.datetime):
        return value.isoformat()  # type: ignore[attr-defined]
    return value


__all__ = [
    "DECLARED_CODES",
    "HIDDEN",
    "MAX_TEXT",
    "REDACTED",
    "RELEASE_VALUE",
    "TEXT",
    "check_field",
    "declare_constants",
    "fingerprint",
    "is_actor_code",
    "is_safe_value",
    "is_sensitive_name",
    "mentions_secret",
    "scrub_text",
]
