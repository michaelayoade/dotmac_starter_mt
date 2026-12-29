"""Keep row values out of database error texts.

PostgreSQL puts values into what it says: `DETAIL: Failing row contains (...)`,
`Key (phone)=(...)`, `invalid input syntax for type integer: "..."`. Those texts
reach logs, error reports, stored job outcomes and screens.

`install_database_error_cleaning()` once in every process that opens a database:
one listener on SQLAlchemy's `Engine` class, so it covers engines made earlier
and runs before an engine's own listeners. The class of the error, `sqlstate`,
`diag`, the SQL and the traceback stay. The text is the server's primary message
and, of the context, the PL/pgSQL function and line.

Quoted text in the message is kept for the classes of error whose quoted text is
a name of the schema; for every other it is replaced.

The bound values are hidden on every error, also one the server never answered.

Known limits, not covered:
- a driver used without SQLAlchemy (call `clean_database_error` where such an
  error is caught);
- connection errors name the user and host;
- values written into SQL text;
- a bound value quoted in a class 23 or 42 message (a `regclass` cast, a `RAISE`
  with such an SQLSTATE) stays, as do amounts or other values our own `RAISE`
  messages state;
- `error.params` still holds the bound values and `diag` still holds DETAIL:
  never log either.
"""

from __future__ import annotations

import re
from typing import Any, Protocol, runtime_checkable

from sqlalchemy import event
from sqlalchemy.engine import Engine, ExceptionContext

#: SQLSTATE classes whose quoted text names a constraint, table or column:
#: integrity, schema name, syntax or access rule, object not ready.
_NAMES_QUOTED = ("23", "3F", "42", "55")
#: A syntax error quotes the text near it, which may be a value.
_SYNTAX_ERROR = "42601"
#: From the first quote to the last: a value may hold quotes and new lines.
_QUOTED = re.compile(r"\".*\"|'.*'", re.DOTALL)
_PLPGSQL_LINE = re.compile(
    r"^PL/pgSQL function [\w\"$.]+\([\w \[\],.\"$]*\) line \d+ at [\w ]+$", re.M
)


def _cleaned(state: str, diag: Any) -> str:
    message = str(diag.message_primary)
    if not state.startswith(_NAMES_QUOTED) or state == _SYNTAX_ERROR:
        message = _QUOTED.sub("?", message)
    lines = _PLPGSQL_LINE.findall(diag.context or "")
    if lines:
        message += "\nCONTEXT:  " + "\n".join(lines)
    return message


@runtime_checkable
class _Answered(Protocol):
    """A driver's error the server answered: it says what, part by part."""

    @property
    def diag(self) -> Any: ...


def clean_database_error[E: BaseException](error: E) -> E:
    """Take the values out of the text of a driver's error, and return it.

    Anything that is not an error the database server answered with is left as
    it is. When the text cannot be rebuilt, only the class and SQLSTATE stay.
    """
    state = getattr(error, "sqlstate", None)
    if not state:
        return error
    if not isinstance(error, _Answered):
        error.args = (f"database error {state}",)
        return error
    try:
        diag = error.diag
        if diag.message_primary is None:
            return error
        error.args = (_cleaned(state, diag),)
    except Exception:
        error.args = (f"database error {state}",)
    return error


def _clean(context: ExceptionContext) -> None:
    original = context.original_exception
    wrapped: Any = context.sqlalchemy_exception
    if wrapped is not None:
        # The values bound to the statement are in the same text, whether or
        # not the server answered: a lost connection, a value the driver
        # refuses.
        wrapped.hide_parameters = True
    if not getattr(original, "sqlstate", None):
        return
    clean_database_error(original)
    if wrapped is None:
        return
    kind = type(wrapped.orig)
    wrapped.args = (f"({kind.__module__}.{kind.__name__}) {wrapped.orig}",)


def install_database_error_cleaning() -> None:
    """Clean every database error SQLAlchemy raises here. Safe to repeat."""
    if not event.contains(Engine, "handle_error", _clean):
        event.listen(Engine, "handle_error", _clean)


__all__ = ["clean_database_error", "install_database_error_cleaning"]
