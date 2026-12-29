"""The duty and its period as described records: their lists and record pages.
Nothing is made or changed by a definition's own form; the calendar's commands
do that."""

from __future__ import annotations

from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Use,
    action,
    choice,
    day,
    existing,
    flag,
    kept,
    kind,
    link,
    moment,
    none,
    running,
    steps,
    whole,
)
from dotmac_kernel.doctype import (
    text as words,
)

from dotmac_compliance_reporting.models import (
    DutyPeriod,
    ReportingObligation,
    SentFile,
    SentStatus,
)

_ARRIVED_STAYS = "can't be undone, because a file that arrived can't be taken back"

#: A list is named by its right to read, so each kind has its own.
DUTIES_READ = "compliance_reporting.duties.read"
PERIODS_READ = "compliance_reporting.periods.read"
SENT_READ = "compliance_reporting.sent.read"
_DO = "compliance_reporting.calendar.do"
#: Held by no role: a step only followed still has to name a right.
SYSTEM = "compliance_reporting.calendar.system"
#: Forms may not write these records; the right is only named.
MANAGE = "compliance_reporting.calendar.manage"
_SHOWN = Use.LIST | Use.PAGE

existing(
    ReportingObligation,
    kind(
        "duty",
        "Duty",
        read=DUTIES_READ,
        change=MANAGE,
        title="title",
        plural="Duty list",
        lifecycle=none("switched on and off by its command"),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends="active",
    ),
    code=words("Code", 120, uses=_SHOWN | Use.SEARCH),
    title=words("Duty", 240, uses=_SHOWN | Use.SEARCH),
    jurisdiction=words("Where", 120, uses=_SHOWN | Use.FILTER | Use.FILE),
    rhythm=words("Rhythm", 10, uses=_SHOWN | Use.FILTER),
    starts_on=day("From", uses=_SHOWN),
    active=flag("On", True, uses=_SHOWN | Use.FILTER),
    file_layout=words("File layout", 120, uses=Use.PAGE),
    file_data=words("File data", 120, uses=Use.PAGE),
    file_since=day("Files from", uses=Use.PAGE),
    file_days=whole("Made days after the period", uses=Use.PAGE),
    send_to=words("Sent to", 320, uses=Use.PAGE),
    send_by_itself=flag("Send by itself", False, uses=Use.PAGE),
    proof_needed=flag("Proof of filing needed", False, uses=_SHOWN),
    file_not_made=words("File not made because", 300, uses=Use.PAGE),
    private=("file_by", "send_since", "file_job_since"),
)

existing(
    DutyPeriod,
    kind(
        "duty_period",
        "Duty period",
        read=PERIODS_READ,
        change=MANAGE,
        title="due_on",
        plural="Duty periods",
        lifecycle=running("status", "open"),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends=kept("What was sent for the period, or not."),
    ),
    obligation_id=link("duty", "Duty", uses=_SHOWN | Use.FILTER),
    period_start=day("From", uses=_SHOWN),
    period_end=day("To", uses=_SHOWN),
    due_on=day("Due", uses=_SHOWN | Use.FILTER),
    status=words("Status", 24, uses=_SHOWN | Use.FILTER | Use.FILE),
)

existing(
    SentFile,
    kind(
        "sent_file",
        "Sent file",
        read=SENT_READ,
        change=_DO,
        title="number",
        plural="Sent files",
        lifecycle=steps(
            "status",
            start="preparing",
            running=("preparing", "looked_at", "on_its_way"),
            actions=(
                action(
                    "look",
                    "I have looked at it",
                    right=_DO,
                    from_states=("preparing",),
                    to="looked_at",
                    undone_by="back",
                ),
                action(
                    "back",
                    "Change the file",
                    right=_DO,
                    from_states=("looked_at",),
                    to="preparing",
                    undone_by="look",
                ),
                action(
                    "send",
                    "Record it as sent",
                    right=_DO,
                    from_states=("looked_at",),
                    to="sent",
                    ask={
                        "on_date": day("Sent on"),
                        "by_means": words("How, and to whom", 500),
                    },
                    undone_by=(
                        "can't be undone, because it was sent: a replacement is made"
                    ),
                ),
                # the duty sending it itself: nobody presses these
                action(
                    "queue",
                    "Hand to the mail",
                    right=SYSTEM,
                    from_states=("preparing",),
                    to="on_its_way",
                    follows=("duty",),
                    undone_by="confirm_not_sent",
                ),
                action(
                    "arrived",
                    "The mail has gone",
                    right=SYSTEM,
                    from_states=("on_its_way",),
                    to="sent",
                    follows=("duty",),
                    undone_by=_ARRIVED_STAYS,
                ),
                action(
                    "not_arrived",
                    "The mail did not go",
                    right=SYSTEM,
                    from_states=("on_its_way",),
                    to="preparing",
                    follows=("duty",),
                    undone_by="queue",
                ),
                # only where the mail can't say what became of it
                action(
                    "confirm_sent",
                    "It went",
                    right=MANAGE,
                    from_states=("on_its_way",),
                    to="sent",
                    ask={"on_date": day("Sent on")},
                    undone_by=("can't be undone, because a replacement is made"),
                ),
                action(
                    "confirm_not_sent",
                    "It did not go",
                    right=MANAGE,
                    from_states=("on_its_way",),
                    to="preparing",
                    undone_by="queue",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        # looked at, nothing changes; once sent, only more is added (the
        # proof of filing) and nothing is taken off
        files=("preparing", "sent"),
        ends=kept("What was looked at and sent to an authority."),
    ),
    private=("made_by", "looked_by", "sent_by", "data_rights", "looked_files"),
    by_duty=flag("Sent by the duty", False, uses=_SHOWN | Use.FILTER),
    period_id=link("duty_period", "Period", uses=_SHOWN | Use.FILTER),
    number=whole("Number", uses=_SHOWN),
    replaces_id=link("sent_file", "Replaces", uses=_SHOWN),
    status=choice("Status", SentStatus, uses=_SHOWN | Use.FILTER),
    looked_by_name=words("Looked at by", 200, uses=_SHOWN),
    looked_at=moment("Looked at", uses=_SHOWN),
    sent_on=day("Sent on", uses=_SHOWN | Use.FILTER),
    sent_by_name=words("Sent by", 200, uses=_SHOWN),
    sent_how=words("How, and to whom", 500, uses=_SHOWN),
    held_why=words("Not sent by itself because", 300, uses=_SHOWN),
)
