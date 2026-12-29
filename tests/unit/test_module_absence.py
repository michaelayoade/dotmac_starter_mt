"""New: what is held, what may be closed, and what only a person decides."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from dotmac_kernel import module_absence as absence
from dotmac_kernel.delivery import DeliveryTerminal
from dotmac_kernel.messaging import handlers
from dotmac_kernel.modules import ModuleManifest, ModuleRegistryError, OpenWork

FIRST = datetime(2026, 1, 1, tzinfo=UTC)
LATER = datetime(2026, 2, 1, tzinfo=UTC)


def _module(code: str, *handlers: tuple[str, str], joins: tuple[str, ...] = ()):
    made = tuple(
        SimpleNamespace(event_type=t, after_absence=word) for t, word in handlers
    )
    return SimpleNamespace(code=code, event_handlers=made, joins=joins)


def _records(*codes: str) -> absence.Records:
    records = absence.changed({}, set(codes), (), FIRST)
    return absence.changed(records, (), set(codes), LATER)


def test_off_again_keeps_the_start_and_an_answer_ends_it() -> None:
    records = _records("a")
    assert absence.asked(records, ()) == ("a",)
    records = absence.changed(records, {"a"}, (), LATER)
    assert records["a"]["off_since"] == FIRST.isoformat()
    records = absence.changed(records, (), {"a"}, LATER)
    records["a"]["done"] = LATER.isoformat()
    assert absence.asked(records, ()) == ()


def test_held_until_settled_and_a_running_link_counts_with_its_module() -> None:
    modules = [
        _module("a", ("x.done", ""), ("y.done", "")),
        _module("l", ("z.done", ""), joins=("a", "b")),
        _module("b"),
    ]
    records = _records("a")
    assert absence.held_types(modules, records, ()) == {"x.done", "y.done", "z.done"}
    assert absence.held_types(modules, records, {"b"}) == {"x.done", "y.done"}
    records["a"]["settled"] = ["x.done"]
    assert absence.held_types(modules, records, {"b"}) == {"y.done"}


def test_who_else_listens_decides_and_not_said_is_never_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(absence, "count", lambda *a, **k: 3)
    modules = [
        _module(
            "a",
            ("both.done", "nothing: rebuilt"),
            ("off.done", "nothing: rebuilt"),
            ("plain.done", "nothing"),
            ("unsaid.done", ""),
            ("said.done", "nothing: rebuilt"),
            ("job.done", "sweep"),
        ),
        _module("on", ("both.done", "")),
        _module("asleep", ("off.done", "")),
    ]
    found = absence.waiting(modules, "a", _records("a"), {"asleep"}, ())
    assert {t.event_type: t.how for t in found} == {
        "both.done": "shared",
        "off.done": "off",
        "plain.done": "unsaid",
        "unsaid.done": "unsaid",
        "said.done": "nothing",
        "job.done": "job",
    }


def test_a_count_that_fails_answers_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*a: object, **k: object) -> int:
        raise ConnectionError

    monkeypatch.setattr(absence, "count", broken)
    with pytest.raises(ConnectionError):
        absence.waiting([_module("a", ("x.done", ""))], "a", _records("a"), (), ())


def test_only_what_nothing_that_runs_listens_to_is_shown_as_waiting() -> None:
    modules = [
        _module("a", ("x.done", ""), ("y.done", "")),
        _module("b", ("y.done", "")),
    ]
    assert absence.only_theirs(modules, {"a"}, ()) == {"x.done"}
    assert absence.only_theirs(modules, {"a"}, {"x.done"}) == frozenset()


def test_a_job_that_cannot_be_checked_is_not_finished() -> None:
    def refused(*a: object) -> str:
        raise LookupError

    absence.install_catch_up(refused, refused)
    with pytest.raises(LookupError):
        absence.start_job(None, "a", "sweep")
    assert absence.job_state(None, "a", "sweep", {}) == "unknown"


def test_a_type_a_running_module_handles_still_starts_the_returned_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(absence, "count", lambda *a, **k: 2)
    modules = [_module("a", ("x.done", "sweep")), _module("on", ("x.done", ""))]
    (found,) = absence.waiting(modules, "a", _records("a"), (), ())
    assert (found.how, found.jobs, found.handled) == ("shared", (("a", "sweep"),), 2)


def test_only_the_listed_payload_values_name_a_record() -> None:
    said = absence._named({"number": "A1", "serial_number": "S", "kind": "order"})
    assert said == "kind order, number A1"


def test_an_even_off_handler_waits_for_nothing_and_loses_nothing() -> None:
    owed = SimpleNamespace(event_type="x.done", after_absence="", even_off=True)
    ends = SimpleNamespace(code="a", event_handlers=(owed,), joins=())
    assert absence.types_of([ends]) == frozenset()
    both = [ends, _module("b", ("x.done", ""))]
    assert absence.held_types(both, {}, {"a", "b"}) == {"x.done"}
    assert absence.held_types(both, {}, {"a"}) == frozenset()


def test_a_held_type_names_who_waits_and_lets_the_others_run() -> None:
    def handler(name: str, **extra: object) -> SimpleNamespace:
        return SimpleNamespace(
            name=name, event_type="x.done", after_absence="", **extra
        )

    back = SimpleNamespace(code="a", event_handlers=(handler("a.h"),), joins=())
    ends = SimpleNamespace(
        code="c", event_handlers=(handler("c.h", even_off=True),), joins=()
    )
    asleep = SimpleNamespace(code="b", event_handlers=(handler("b.h"),), joins=())
    assert absence.held_handlers([back, ends, asleep], _records("a"), {"b"}) == {
        "x.done": frozenset({"a.h"})
    }
    assert absence.held_handlers([ends, asleep], {}, {"b", "c"}) == {
        "x.done": frozenset()
    }


def test_a_mistyped_still_open_table_stops_the_start() -> None:
    with pytest.raises(ModuleRegistryError, match="paymnets"):
        ModuleManifest(
            code="things",
            version="0.1.0",
            tables=("payments",),
            still_open=(OpenWork("paymnets", "state = 'open'", "open"),),
        )


def test_one_handler_saying_never_leaves_a_held_event_to_the_others(
    monkeypatch,
) -> None:
    registry = handlers.EventHandlerRegistry()
    for name in ("a.never", "b.done", "c.waits"):
        registry.register("x.done", handlers.EventHandler(name, lambda e, d: None))
    ran: list[str] = []
    ended: list[str] = []

    def run(self, handler, event, db) -> None:
        if handler.name == "a.never":
            raise DeliveryTerminal("no such record")
        ran.append(handler.name)

    monkeypatch.setattr(handlers, "_set_tenant", lambda db, event: None)
    monkeypatch.setattr(handlers.HandlerTransport, "_run", run)
    monkeypatch.setattr(
        handlers.HandlerTransport,
        "_end",
        lambda self, handler, event, db, reason: ended.append(handler.name),
    )
    db = SimpleNamespace(commit=lambda: None, rollback=lambda: None)
    event = SimpleNamespace(id="e", event_type="x.done", tenant_id="t")
    transport = handlers.HandlerTransport(registry)
    transport.deliver(event, db, waiting=frozenset({"c.waits"}))  # type: ignore[arg-type]
    assert ran == ["b.done"] and ended == ["a.never"]
    with pytest.raises(DeliveryTerminal):
        transport.deliver(event, db)  # type: ignore[arg-type]
