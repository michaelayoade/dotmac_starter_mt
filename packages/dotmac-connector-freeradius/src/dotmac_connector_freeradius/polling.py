"""POLL: radpostauth and radacct rows as access observations. Read only.

radpostauth rows are only added, so they are read once, by id. A radacct row
is one session, updated in place by interim and stop reports, so it is read by
change: (changed_at, radacctid). Beside the new changes each poll reads again a
page of the window behind the cursor and a page of the sessions still open. The
cursor never passes the present, so a server whose clock is ahead can't move it
past the others. A repeat of an unchanged row has the same event and is dropped.

The cursor advances over every row READ, including rows skipped as unusable (no
username or session number), because the engine persists only the cursor this
handler returns. Accounting-On/Off are no rows: the server closes the open ones
with the cause NAS-Reboot, said here as a stop because the server restarted.

`subject_ref` carries the RADIUS login: it is the only subject identity the
wire has. Translating login -> service-instance subject is the receiving
composition's job (the credential owner knows the binding); inventing a
service ref here would be exactly the scope conflation this fleet forbids.

No secret is in any fingerprint material.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from dotmac_integration.spi import (
    READ_AS_CONFIG_KEY,
    InboundEvent,
    canonical_digest,
)

from dotmac_connector_freeradius.config import target_config
from dotmac_connector_freeradius.ports import (
    AccountingRow,
    PostAuthRow,
    RadiusDbPort,
)
from dotmac_connector_freeradius.provisioning import DbFactory

_CURSOR_KEYS = frozenset(
    {
        "acct_id",
        "back_at",
        "back_id",
        "behind",
        "changed_at",
        "high_id",
        "open_id",
        "postauth_id",
        "read_at",
    }
)
_MOMENTS = ("changed_at", "back_at", "read_at")
CLOCK_OFF = "server_clock_off"


class FreeRadiusPollError(RuntimeError):
    """The poll could not be served honestly (bad cursor, bad row shape)."""


def _decode_cursor(cursor: str | None) -> dict[str, Any]:
    if cursor is None:
        return {key: None if key in _MOMENTS else 0 for key in _CURSOR_KEYS}
    try:
        decoded = json.loads(cursor)
    except (TypeError, ValueError) as exc:
        raise FreeRadiusPollError("poll cursor is not canonical JSON") from exc
    if not isinstance(decoded, dict) or set(decoded) != _CURSOR_KEYS:
        raise FreeRadiusPollError(
            "poll cursor must carry exactly " + ", ".join(sorted(_CURSOR_KEYS))
        )
    for key, value in decoded.items():
        if key in _MOMENTS:
            if value is None:
                continue
            try:
                decoded[key] = datetime.fromisoformat(value)
            except (TypeError, ValueError) as exc:
                raise FreeRadiusPollError("poll cursor has a bad moment") from exc
        elif not isinstance(value, int) or value < 0:
            raise FreeRadiusPollError("poll cursor has a bad number")
    return decoded


def _encode_cursor(held: Mapping[str, Any]) -> str:
    return json.dumps(
        {
            key: value.isoformat() if isinstance(value, datetime) else value
            for key, value in held.items()
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def _changed(row: AccountingRow) -> datetime:
    said = [
        at for at in (row.started_at, row.updated_at, row.stopped_at) if at is not None
    ]
    assert said  # the reads leave out rows with no time
    return max(said)


def _kind(row: AccountingRow) -> str:
    if row.stopped_at is not None:
        return "stop"
    started, updated = row.started_at, row.updated_at
    if started is not None and updated is not None and updated > started:
        return "interim"
    return "start"


class FreeRadiusPollHandler:
    #: The engine says what this run's events are recorded as read with.
    takes_read_as = True

    def __init__(
        self,
        *,
        db_factory: DbFactory,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._db_factory = db_factory
        self._now = now

    def poll(
        self,
        cursor: str | None,
        *,
        config: dict[str, object],
        secrets: dict[str, str],
    ) -> tuple[tuple[InboundEvent, ...], str | None]:
        events, following, _, _ = self._read(cursor, config, secrets)
        return events, following

    def poll_job(
        self,
        job_key: str,
        cursor: str | None,
        *,
        config: dict[str, object],
        secrets: dict[str, str],
    ) -> Any:
        """The same read for an engine that can note on the connection what was
        wrong with it."""
        # here: an engine that calls this has it, and the package needs no more
        from dotmac_integration.spi import JobPollResult

        events, following, more, unread = self._read(cursor, config, secrets)
        said: dict[str, Any] = {"unread": unread} if unread else {}
        return JobPollResult(
            events=events, next_cursor=following, has_more=more, **said
        )

    def _read(
        self,
        cursor: str | None,
        config: dict[str, object],
        secrets: dict[str, str],
    ) -> tuple[tuple[InboundEvent, ...], str, bool, tuple[str, ...]]:
        settings = target_config(config)
        held = _decode_cursor(cursor)
        db: RadiusDbPort = self._db_factory(config, secrets)
        now = self._now()
        limit = settings.poll_limit

        events: list[InboundEvent] = []
        for row in db.poll_postauth(after_id=held["postauth_id"], limit=limit):
            held["postauth_id"] = max(held["postauth_id"], row.row_id)
            if row.username:
                events.append(_authentication(row))

        was = held["changed_at"]
        forward = db.changed_accounting(
            after=None if was is None else (was, held["acct_id"]),
            upto=None,
            limit=limit,
        )
        advanced = False
        for row in forward:
            # never past the present
            if _changed(row) <= now:
                held["changed_at"], held["acct_id"] = _changed(row), row.row_id
                advanced = True

        again: tuple[AccountingRow, ...] = ()
        if was is not None:
            after = (
                (was - timedelta(seconds=settings.reread_window_seconds), 0)
                if held["back_at"] is None
                else (held["back_at"], held["back_id"])
            )
            again = db.changed_accounting(after=after, upto=was, limit=limit)
            if len(again) == limit:
                held["back_at"] = _changed(again[-1])
                held["back_id"] = again[-1].row_id
            else:
                held["back_at"], held["back_id"] = None, 0

        running = db.open_accounting(after_id=held["open_id"], limit=limit)
        held["open_id"] = running[-1].row_id if len(running) == limit else 0

        rows = {row.row_id: row for row in (*again, *running, *forward)}
        # a server slow by more than the window writes rows before the place
        newest = (
            ()
            if held["read_at"] is None
            else db.accounting_after(after_id=held["high_id"], limit=limit)
        )
        off = _clock_off(rows.values(), newest, held, now, settings.clock_off_seconds)
        unread = (CLOCK_OFF,) if off else ()
        held["high_id"] = max([held["high_id"], *rows, *(r.row_id for r in newest)])
        more = advanced and len(forward) == limit
        held["behind"], held["read_at"] = int(more), now
        for row in sorted(rows.values(), key=lambda r: (_changed(r), r.row_id)):
            if not (row.username and row.session_id):
                continue
            # Dated ahead of now: read when its time has come (the cursor has
            # not passed it). Taken now, a later report would stand before it
            # and its counter would look restarted: the use counted twice.
            if _changed(row) > now:
                continue
            # one such row would have the whole page refused, every time
            if min(row.input_octets, row.output_octets, row.session_seconds) < 0:
                unread += (f"row_{row.row_id}_negative_counter",)
                continue
            events.append(_accounting(row, config, clock_off=off))
        return tuple(events), _encode_cursor(held), more, unread


def _clock_off(
    rows: Iterable[AccountingRow],
    newest: Sequence[AccountingRow],
    held: Mapping[str, Any],
    now: datetime,
    seconds: int,
) -> bool:
    """A time ahead of ours; or a session new since the last read that says it
    started well before it (a late delivery looks the same)."""
    off = timedelta(seconds=seconds)
    if any(_changed(row) > now + off for row in rows):
        return True
    read = held["read_at"]
    if read is None or held["behind"]:
        return False
    return any(
        row.row_id > held["high_id"]
        and _kind(row) == "start"
        and row.started_at is not None
        and row.started_at < read - off
        for row in newest
    )


def _authentication(row: PostAuthRow) -> InboundEvent:
    outcome = "accepted" if "accept" in row.reply.lower() else "rejected"
    payload: dict[str, object] = {
        "kind": "authentication",
        "subject_ref": row.username,
        "nas_ref": row.nas_address or "unknown",
        "session_ref": None,
        "outcome": outcome,
        "event_kind": None,
        "reason_code": None if outcome == "accepted" else "access_reject",
        "input_octets": None,
        "output_octets": None,
        "session_seconds": None,
        "source_ref": f"radpostauth:{row.row_id}",
        "observed_at": row.authdate.isoformat(),
        "fingerprint": canonical_digest(
            {
                "source": "radpostauth",
                "row_id": row.row_id,
                "username": row.username,
                "reply": row.reply,
                "authdate": row.authdate.isoformat(),
            }
        ),
    }
    return InboundEvent(
        provider_event_id=f"radpostauth:{row.row_id}",
        event_type="authentication",
        payload=payload,
    )


def _accounting(
    row: AccountingRow, config: Mapping[str, object], *, clock_off: bool = False
) -> InboundEvent:
    from dotmac_connector_freeradius import __version__

    kind = _kind(row)
    payload: dict[str, object] = {
        "kind": "accounting",
        "subject_ref": row.username,
        "nas_ref": row.nas_address or "unknown",
        "session_ref": row.session_id,
        "outcome": None,
        "event_kind": kind,
        "reason_code": (
            "server-restarted"
            if kind == "stop" and row.terminate_cause == "NAS-Reboot"
            else None
        ),
        "input_octets": row.input_octets,
        "output_octets": row.output_octets,
        "session_seconds": row.session_seconds,
        "source_ref": f"radacct:{row.row_id}",
        "observed_at": _changed(row).isoformat(),
    }
    if row.unique_id:
        payload["unique_ref"] = row.unique_id
    # the three times as they stand: the receiver judges a stop by them
    for name, at in (
        ("started_at", row.started_at),
        ("updated_at", row.updated_at),
        ("stopped_at", row.stopped_at),
    ):
        if at is not None:
            payload[name] = at.isoformat()
    # said only where flagged, and part of the fingerprint: the same row read
    # later without the flag is another report, and counts
    if clock_off:
        payload["clock_off"] = True
    fingerprint = canonical_digest(dict(payload))
    payload["fingerprint"] = fingerprint
    # The engine refuses one event id with two contents, or read again in
    # another context (settings, secret names, manifest): the contents and the
    # engine's digest of that context are in the id. The receiver drops a repeat
    # by the fingerprint.
    context = config.get(READ_AS_CONFIG_KEY) or {
        "config": dict(config),
        "version": __version__,
    }
    read_as = canonical_digest({"fingerprint": fingerprint, "read_as": context})
    return InboundEvent(
        provider_event_id=f"radacct:{row.row_id}:{read_as[:32]}",
        event_type="accounting",
        payload=payload,
    )


__all__ = ["CLOCK_OFF", "FreeRadiusPollError", "FreeRadiusPollHandler"]
