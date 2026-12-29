"""The conversation contract the T3 builder asked for: removed comments stay
hidden by default, a reply's mentions and files are part of its fingerprint,
after_reply gets the ports given to reply(), events have emitters and carry no
personal data, and files say who may see them."""

from __future__ import annotations

import inspect
import re
import uuid
from pathlib import Path

import pytest
from dotmac_ticketing import actions, conversation, manifest, ports, service
from dotmac_ticketing.contracts import FileRef, MentionTarget

SRC = Path(inspect.getfile(actions)).parent


def test_every_declared_event_has_an_emitter_and_no_personal_data() -> None:
    declared = set(manifest.module.outbox_event_types)
    source = {p: p.read_text(encoding="utf-8") for p in SRC.glob("*.py")}
    constants = {
        m.group(2): m.group(1)
        for text in source.values()
        for m in re.finditer(r'^(EVENT_\w+) = "([\w.]+)"$', text, re.M)
    }
    for event in sorted(declared):
        name = constants.get(event)
        assert name, f"{event}: no EVENT_ constant names it"
        emitted = any(
            re.search(rf"_event\(\s*ports,\s*db,\s*scope,\s*{name}\b", text)
            or re.search(rf"TicketEvent\(\s*{name}\b", text)
            for text in source.values()
        )
        assert emitted, f"{event}: declared in the manifest but nothing emits it"
    # Ids and codes only: an event payload never takes the address or the text.
    body = source[SRC / "actions.py"]
    for forbidden in ("actor.email", "_who(actor)", "body"):
        lines = body.splitlines()
        for at, line in enumerate(lines):
            if line.strip() == "_event(":
                block = "\n".join(lines[at : at + 22]).split("\n        )\n")[0]
                assert forbidden not in block, f"event payload uses {forbidden}"


def test_the_confirmation_events_are_the_contract_names_and_declared() -> None:
    from dotmac_ticketing import contracts

    declared = set(manifest.module.outbox_event_types)
    assert {
        contracts.EVENT_CONFIRMATION_ASKED,
        contracts.EVENT_CONFIRMATION_SETTLED,
    } <= declared  # the emitter test above holds each to an emitter
    # merging is declared with its emitter (relations.merge)
    assert contracts.EVENT_MERGED in declared


def test_files_must_say_who_may_see_them() -> None:
    params = inspect.signature(ports.FilesPort.attach).parameters
    assert "visibility" in params
    assert ports.FileVisibility.__args__ == ("internal", "requester")  # type: ignore[attr-defined]


def test_after_reply_takes_the_ports_it_was_given() -> None:
    assert "ports" in inspect.signature(conversation.after_reply).parameters
    assert "ports=ports" in (SRC / "actions.py").read_text(encoding="utf-8")


def test_the_edit_contract_says_it_raises_the_version() -> None:
    assert "raises the ticket's version" in (conversation.__doc__ or "")


def test_reply_extras_are_ordered_and_only_present_when_given() -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    assert service._reply_extras((), ()) == {}
    one = service._reply_extras(
        (MentionTarget(person_id=a), MentionTarget(team_id=b)), (FileRef(a),)
    )
    two = service._reply_extras(
        (MentionTarget(team_id=b), MentionTarget(person_id=a)), (FileRef(a),)
    )
    assert one == two
    assert service._reply_extras((MentionTarget(person_id=a),), ()) != one
    with pytest.raises(ValueError):
        MentionTarget()


def test_a_requester_scope_follows_the_party_id_and_only_then_a_verified_address() -> (
    None
):
    from dotmac_ticketing.contracts import RequesterScope, TicketActor

    me, other = uuid.uuid4(), uuid.uuid4()
    actor = TicketActor("customer", me)
    scope = RequesterScope(actor, me, ("Me@Example.test",))
    assert scope.owns(me, None)
    assert not scope.owns(other, "me@example.test")  # a party id decides
    assert scope.owns(None, "me@example.test")  # no party reference: verified address
    assert not scope.owns(None, "else@example.test")
    assert not scope.owns(None, None)
    assert not RequesterScope(actor, me).owns(None, "me@example.test")  # none verified
    assert not RequesterScope(actor).owns(me, None)
