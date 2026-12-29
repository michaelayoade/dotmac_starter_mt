"""The words of the Conversation and Message records, said beside their models.

Every write is inbox's own command (`screens.commands`). A customer sees their
own conversations and the messages of them, never an internal note.
"""

from __future__ import annotations

import enum

from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    BIN,
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    action,
    choice,
    existing,
    flag,
    kept,
    kind,
    lets_go,
    link,
    moment,
    none,
    reference,
    removed_only,
    shown_to,
    steps,
)
from dotmac_kernel.doctype import text as text_field
from dotmac_kernel.needs import must
from dotmac_kernel.web_surfaces import CUSTOMER

from dotmac_inbox.lifecycle import Direction, Status
from dotmac_inbox.models import (
    Conversation,
    LaterReply,
    Message,
    Priority,
    ReadyAnswer,
    SavedSteps,
)
from dotmac_inbox.screens import channels

channels.register()

WORK = "inbox.work"
#: A conversation leaves by e-mail, to any address: its own right.
SEND_COPY = "inbox.send_copy"
#: To send the first message, not only to answer one.
WRITE_FIRST = "inbox.write_first"
#: Held by no person: what the delivery job does alone.
DELIVER = "inbox.deliver"
#: Action code to the status it moves to, its label and where it starts.
MOVES = {
    "resolve": (Status.RESOLVED, "Resolve", ("open", "pending", "snoozed")),
    "reopen": (Status.OPEN, "Open again", ("resolved", "snoozed", "pending")),
    "wait": (Status.PENDING, "Wait for the customer", ("open", "snoozed")),
    "snooze": (Status.SNOOZED, "Snooze", ("open", "pending")),
}
RUNNING = (Status.OPEN.value, Status.PENDING.value, Status.SNOOZED.value)
#: The working fields, open until resolved. Who it is with, the channel and the
#: address are not among them: only linking a sender says who it is.
WORKING = ("subject", "priority", "muted", "tags", "snoozed_until")

_LISTED = Use.LIST | Use.FILE

existing(
    Conversation,
    kind(
        "conversation",
        "Conversation",
        read="inbox.read",
        change=WORK,
        # staff add files here and send them with a reply or a note
        files=tuple(s.value for s in Status if s is not Status.RESOLVED),
        ends=BIN,
        lifecycle=steps(
            "status",
            start=Status.OPEN.value,
            actions=tuple(
                action(
                    code,
                    label,
                    right=WORK,
                    from_states=from_states,
                    to=target.value,
                    sets=("snoozed_until",) if code == "snooze" else (),
                    follows=("message_received",) if code == "reopen" else (),
                    undone_by="resolve" if code == "reopen" else "reopen",
                )
                for code, (target, label, from_states) in MOVES.items()
            ),
            running=RUNNING,
            open={name: RUNNING for name in WORKING},
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="subject",
        plural="Conversations",
        shown=(
            shown_to(
                CUSTOMER,
                account="customer_id",
                fields=("subject", "channel", "status", "last_message_at"),
                own_only="whether somebody who helps sees it is not decided",
                # never what staff wrote by hand, whoever it is about
                only={"channel": channels.portal_sorts},
                area="help",
            ),
        ),
        never_from_file="Starting a conversation sends a message.",
    ),
    forms=True,  # started by hand only, by `screens.commands.start`
    subject=text_field("Subject", 255, uses=_LISTED | Use.SEARCH),
    channel=text_field("Channel", 40, uses=_LISTED | Use.FILTER),
    contact=text_field("Address", 320, uses=_LISTED | Use.SEARCH),
    status=choice("Status", Status, uses=_LISTED | Use.FILTER | Use.SORT),
    advert_ref=text_field("Advert", 240, uses=_LISTED | Use.FILTER),
    outcome=text_field("Outcome", 120, uses=_LISTED | Use.FILTER),
    connection_id=reference(
        "Connection",
        why="the integrator's installation; the inbox runs without it",
        uses=Use.PICK,
    ),
    # no key: inbox works without the customers module
    customer_id=reference(
        "Customer",
        why="a customer account, where Customers is installed",
        uses=Use.PICK | Use.FILTER,
    ),
    priority=choice("Priority", Priority, uses=_LISTED | Use.FILTER | Use.SORT),
    muted=flag("Muted", False, uses=Use.FILE),
    continued_from_id=reference(
        "Goes on from",
        why="the same contact's earlier conversation, kept as history",
        uses=Use.FILE,
    ),
    first_message_at=moment("First message", uses=Use.FILE | Use.FILTER),
    last_message_at=moment("Last message", uses=_LISTED | Use.SORT),
    snoozed_until=moment("Snoozed until", uses=Use.FILE),
)

existing(
    Message,
    kind(
        "message",
        "Message",
        read="inbox.read",
        change=WORK,
        ends=removed_only("its website chat, linked to nobody, leaves the bin"),
        lifecycle=none("a message is written once"),
        sees=THROUGH_PARENT,
        parent="conversation_id",
        title="direction",
        plural="Conversation messages",
        shown=(
            shown_to(
                CUSTOMER,
                fields=("conversation_id", "direction", "body", "occurred_at"),
                # an internal note is never theirs
                only={"direction": (Direction.INBOUND.value, Direction.OUTBOUND.value)},
                area="help",
            ),
        ),
    ),
    conversation_id=link("conversation", "Conversation", uses=_LISTED | Use.FILTER),
    direction=text_field("From", 16, uses=_LISTED),
    body=text_field("Text", uses=_LISTED),
    occurred_at=moment("Sent", uses=_LISTED | Use.SORT),
)

ADMINISTER = "inbox.administer"


class LaterStatus(enum.StrEnum):
    WAITING = "waiting"
    SENT = "sent"
    CANCELLED = "cancelled"
    NOT_SENT = "not_sent"


existing(
    ReadyAnswer,
    kind(
        "ready_answer",
        "Ready answer",
        read="inbox.read",
        change=ADMINISTER,
        ends="active",
        lifecycle=none("on or off"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
    ),
    forms=True,
    name=text_field("Name", 120, uses=Use.LIST | Use.CREATE | Use.CHANGE | Use.SEARCH),
    body=text_field("Text", uses=Use.PAGE | Use.CREATE | Use.CHANGE),
    active=flag("In use", True, uses=Use.LIST | Use.CREATE | Use.CHANGE | Use.FILTER),
)


class Closing(enum.StrEnum):
    WAIT = "wait"
    RESOLVE = "resolve"


existing(
    SavedSteps,
    kind(
        "saved_steps",
        "Set of steps",
        read="inbox.read",
        change=ADMINISTER,
        lifecycle=none("on or off"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        plural="Saved steps",
        must=(must("answer_id", "labels", "priority", "team", "closing"),),
        ends="active",
    ),
    forms=True,
    name=text_field("Name", 120, uses=Use.LIST | Use.CREATE | Use.CHANGE | Use.SEARCH),
    answer_id=link(
        "ready_answer",
        "Answer with",
        uses=Use.LIST | Use.CREATE | Use.CHANGE,
        only={"active": True},
    ),
    labels=text_field(
        "Replace labels with", 500, uses=Use.LIST | Use.CREATE | Use.CHANGE
    ),
    priority=choice("Set priority", Priority, uses=Use.LIST | Use.CREATE | Use.CHANGE),
    team=text_field("Give to the team", 160, uses=Use.LIST | Use.CREATE | Use.CHANGE),
    closing=choice("Then", Closing, uses=Use.LIST | Use.CREATE | Use.CHANGE),
    active=flag("In use", True, uses=Use.LIST | Use.CREATE | Use.CHANGE),
)

existing(
    LaterReply,
    kind(
        "reply_later",
        "Reply for later",
        read="inbox.read",
        change=WORK,
        lifecycle=steps(
            "status",
            start=LaterStatus.WAITING.value,
            actions=(
                lets_go(
                    action(
                        "cancel",
                        "Don't send",
                        right=WORK,
                        from_states=(LaterStatus.WAITING.value,),
                        to=LaterStatus.CANCELLED.value,
                        undone_by="can't be undone, because a reply still wanted is "
                        "written again",
                        no_reason="A writer takes back a reply that was not sent.",
                    )
                ),
                *(
                    action(
                        code,
                        label,
                        right=DELIVER,
                        from_states=(LaterStatus.WAITING.value,),
                        to=target.value,
                        follows=("due",),
                        undone_by=final,
                    )
                    for code, label, target, final in (
                        (
                            "sent",
                            "Sent at its time",
                            LaterStatus.SENT,
                            "can't be undone, because a sent message can't be "
                            "taken back",
                        ),
                        (
                            "not_sent",
                            "Could not be sent",
                            LaterStatus.NOT_SENT,
                            "can't be undone, because the reply is written again "
                            "instead",
                        ),
                    )
                ),
            ),
            running=(LaterStatus.WAITING.value,),
        ),
        sees=THROUGH_PARENT,
        parent="conversation_id",
        title="body",
        plural="Replies for later",
        never_from_file="It sends a customer a message later.",
        ends=kept("A waiting reply is cancelled; what was planned stays."),
    ),
    forms=True,  # written by `commands.later`
    body=text_field("Text", uses=Use.LIST | Use.CREATE),
    conversation_id=link("conversation", "Conversation", uses=_LISTED | Use.FILTER),
    send_at=moment("Send at", uses=Use.LIST | Use.CREATE),
    author_id=reference("Written by", why="who wrote it", uses=Use.FILE),
    status=choice("Status", LaterStatus, uses=Use.LIST | Use.FILTER),
    problem=text_field("Why not sent", 120, uses=Use.LIST),
)

__all__ = ["ADMINISTER", "MOVES", "RUNNING", "WORK", "LaterStatus"]
