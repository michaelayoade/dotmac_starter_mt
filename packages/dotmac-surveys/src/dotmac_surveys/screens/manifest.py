"""``surveys`` with a list and record page. Compose this ``module``.

Surveys keeps its own service: the status actions here are its
``transition_survey_status``. Questions stay where surveys keeps them; no
second questionnaire is built here, and no form makes a survey.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any
from uuid import UUID

from dotmac_kernel.commands import ALREADY_DONE, DONE, Answer, Key
from dotmac_kernel.contributions import (
    Absence,
    Ask,
    EventHandlerSpec,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Action,
    action,
    choice,
    existing,
    flag,
    kept,
    kind,
    lets_go,
    moment,
    steps,
)
from dotmac_kernel.doctype import text as text_field
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.modules import LinkRef
from dotmac_kernel.open_pages import OpenPage
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.record_actions import carried_by
from dotmac_kernel.record_kind import action as offered
from dotmac_kernel.records import EntriesSection
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText as T

from dotmac_surveys.contracts import SendWhen, SurveyStatus
from dotmac_surveys.lifecycle import InvalidSurveyTransition
from dotmac_surveys.limits import (
    ANONYMOUS_MINIMUM,
    LINK_DAYS,
    RATING_AFTER_CONVERSATION,
    RATING_AFTER_VISIT,
    RATING_COMMENT,
    RATING_ENABLED,
    RATING_EXPIRES_DAYS,
    RATING_MAIL,
    RATING_POSITIVE_FROM,
    RATING_SCALE,
    SEND_GAP_DAYS,
)
from dotmac_surveys.manifest import module as core
from dotmac_surveys.models import Survey
from dotmac_surveys.ratings import RATING_REQUESTED
from dotmac_surveys.screens import groups, open_link, writing
from dotmac_surveys.screens.group_source import GROUPS
from dotmac_surveys.screens.invitations import (
    INVITATIONS,
    TICKET_RATING,
    VISIT_RATING,
    new_link,
)
from dotmac_surveys.screens.public import rating_router
from dotmac_surveys.screens.public import router as public_router
from dotmac_surveys.sending import ADDRESSES, CLOSED_TICKET, DONE_VISIT
from dotmac_surveys.service import transition_survey_status

_WORK = "surveys.work"
_MOVES = {
    "activate": (SurveyStatus.ACTIVE, "Activate", ("draft", "paused")),
    "pause": (SurveyStatus.PAUSED, "Pause", ("active",)),
    "close": (SurveyStatus.CLOSED, "Close survey", ("draft", "active", "paused")),
}
_REFUSED = T(
    "surveys.refused.status", "Not possible: check the status and the questions."
)
_LISTED = Use.LIST | Use.FILE
_ASKED = Use.CREATE | Use.CHANGE
_TITLE = T("surveys.settings.title", "Surveys")


def _starts(step: Action) -> Action:
    return step


existing(
    Survey,
    kind(
        "survey",
        "Survey",
        read="surveys.read",
        change=_WORK,
        ends=kept("Closed, never removed: its answers stand."),
        lifecycle=steps(
            "status",
            start=SurveyStatus.DRAFT.value,
            # the rating survey is made on the first ask, already active
            may_start=(SurveyStatus.ACTIVE.value,),
            actions=tuple(
                # pausing and closing stop asking for answers
                (lets_go if code in ("pause", "close") else _starts)(
                    action(
                        code,
                        label,
                        right=_WORK,
                        from_states=from_states,
                        to=target.value,
                        undone_by=(
                            "can't be undone, because a new survey is made instead"
                            if code == "close"
                            else {"activate": "pause", "pause": "activate"}[code]
                        ),
                    )
                )
                for code, (target, label, from_states) in _MOVES.items()
            ),
            running=("draft", "active", "paused"),
            # Published: the questions are fixed (they are not named here).
            open=dict.fromkeys(
                ("name", "send_when", "description", "thank_you_message", "expires_at"),
                ("active", "paused"),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
    ),
    name=text_field("Name", 160, uses=_LISTED | Use.SEARCH | Use.SORT | _ASKED),
    description=text_field("Description", uses=Use.FILE | _ASKED),
    thank_you_message=text_field("Thank-you text", uses=Use.FILE | _ASKED),
    status=choice("Status", SurveyStatus, uses=_LISTED | Use.FILTER),
    anonymous=flag("Anonymous", False, uses=Use.FILE | _ASKED),
    send_when=choice("Send when", SendWhen, uses=Use.FILE | _ASKED),
    public_slug=text_field("Public link", 120, uses=Use.FILE),
    expires_at=moment("Ends", uses=_LISTED | _ASKED),
    # every write is surveys' own command (`screens.writing`)
    forms=True,
)

_WRITE_WORDS = (_REFUSED, *writing.REFUSED.values())
_QUESTION_TYPES = (
    ("rating", T("surveys.question.rating", "Rating, 1 to 5")),
    ("nps", T("surveys.question.nps", "Recommend, 0 to 10")),
    ("multiple_choice", T("surveys.question.choice", "Choice")),
    ("free_text", T("surveys.question.text", "Written answer")),
)

SURVEYS = resource(
    Survey,
    create=writing.create,
    change=writing.change,
    refusals=(*_WRITE_WORDS, *groups.REFUSED.values(), *open_link.REFUSED.values()),
    actions=(
        offered(
            "add_question",
            T("surveys.survey.add_question", "Add a question"),
            _WORK,
            writing.add_question,
            ask=(
                ActionField(
                    "label",
                    T("surveys.survey.question", "Question"),
                    "text",
                    True,
                    max_length=500,
                ),
                ActionField(
                    "type",
                    T("surveys.survey.question_type", "Answered by"),
                    "select",
                    True,
                    _QUESTION_TYPES,
                ),
                ActionField(
                    "required",
                    T("surveys.survey.required", "Must be answered"),
                    "checkbox",
                ),
                ActionField(
                    "options",
                    T("surveys.survey.options", "Choices, one per line"),
                    "textarea",
                    max_length=4000,
                ),
            ),
            applies_to=writing.is_draft,
            refusals=_WRITE_WORDS,
        ),
        offered(
            "remove_question",
            T("surveys.survey.remove_question", "Remove a question"),
            _WORK,
            writing.remove_question,
            ask=(
                ActionField(
                    "number",
                    T("surveys.survey.question_number", "Question number"),
                    "number",
                    True,
                    min_value=1,
                ),
            ),
            applies_to=writing.is_draft,
            more=True,
            refusals=_WRITE_WORDS,
        ),
        offered(
            "invite",
            T("surveys.survey.invite", "Ask a person"),
            _WORK,
            writing.invite,
            ask=(
                ActionField(
                    "person",
                    T("surveys.survey.person", "Person"),
                    "record",
                    True,
                    record="party.party",
                ),
            ),
            applies_to=writing.is_active,
            refusals=_WRITE_WORDS,
        ),
        offered(
            "invite_group",
            T("surveys.survey.invite_group", "Ask a group"),
            _WORK,
            writing.invite_group,
            ask=(
                ActionField(
                    "group",
                    T("surveys.survey.group", "Group"),
                    "select",
                    True,
                    groups.groups,
                ),
            ),
            applies_to=writing.is_active,
            when=groups.any_group,
            refusals=(*_WRITE_WORDS, *groups.REFUSED.values()),
        ),
        offered(
            "open_link",
            T("surveys.survey.open_link", "Make an open link"),
            _WORK,
            open_link.make,
            applies_to=writing.is_active,
            confirm=T(
                "surveys.survey.open_link.effect",
                "Anyone who has the link can answer, and somebody can answer more "
                "than once: use personal links if each may answer once.",
            ),
            more=True,
            refusals=tuple(open_link.REFUSED.values()),
            shows_once=True,
        ),
        offered(
            "end_open_links",
            T("surveys.survey.end_open_links", "End the open links"),
            _WORK,
            open_link.end,
            confirm=T(
                "surveys.survey.end_open_links.effect",
                "The links made so far stop working.",
            ),
            more=True,
            refusals=tuple(open_link.REFUSED.values()),
        ),
    ),
    sections=(
        EntriesSection(
            "questions",
            T("surveys.survey.questions", "Questions"),
            writing.question_entries,
            read="surveys.read",
            add=("add_question",),
            position=10,
        ),
        EntriesSection(
            "results",
            T("surveys.survey.results", "Results"),
            writing.result_entries,
            read="surveys.read",
            position=20,
        ),
    ),
)


def _move(target: SurveyStatus):
    def run(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Key,
        reason: str,
        day: date | None,
        values: Mapping[str, Any],
    ) -> Answer:
        row = ctx.db.get(Survey, record_id, with_for_update=True)
        if row is None or row.tenant_id != ctx.tenant_id:
            raise ActionRefused(_REFUSED)
        repeated = row.status == target.value
        if not repeated:
            try:
                transition_survey_status(
                    ctx.db,
                    tenant_id=ctx.tenant_id,
                    survey_id=record_id,
                    expected=SurveyStatus(row.status),
                    requested=target,
                )
            except (InvalidSurveyTransition, ValueError) as exc:
                raise ActionRefused(_REFUSED) from exc
        return Answer(
            ALREADY_DONE if repeated else DONE,
            record_id,
            str(ctx.actor.id),
            ctx.now,
            target.value,
        )

    return run


module = module_manifest(
    SURVEYS,
    INVITATIONS,
    relations=(TICKET_RATING, VISIT_RATING),
    code=core.code,
    version=core.version,
    core=core.core,
    short_code=core.short_code,
    migration_prefix=core.migration_prefix,
    migration_branch=core.migration_branch,
    tables=core.tables,
    requires=core.requires,
    dependencies=("forms",),
    works_with=(
        "inbox",
        "ticketing",
        "customers",
        "party",
        "template_studio",
        "work_orders",
    ),
    links=(
        *core.links,
        LinkRef("dotmac_surveys.party_link:module", ("surveys", "party")),
        LinkRef(
            "dotmac_surveys.tickets_link:module", ("surveys", "ticketing", "customers")
        ),
        LinkRef("dotmac_surveys.visits_link:module", ("surveys", "work_orders")),
        LinkRef(
            "dotmac_surveys.template_studio_link:module",
            ("surveys", "template_studio"),
        ),
    ),
    extension_points=(
        ExtensionPoint(
            ADDRESSES,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            # where a link is sent; no page of surveys shows it
            asks=(Ask("target", when="save", shown="nothing"),),
        ),
        ExtensionPoint(
            CLOSED_TICKET,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            # who was asked becomes the invitation's own
            asks=(Ask("target", when="save", shown="asker:surveys.survey_invitation"),),
        ),
        ExtensionPoint(
            DONE_VISIT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            # who sees: unsaid. The visit's number is kept on the rating and
            # read under the rating's right.
            asks=(Ask("target", when="save"),),
        ),
        ExtensionPoint(
            GROUPS,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            # who sees the choices: unsaid, another module's names under
            # surveys' right
            asks=(
                Ask("choices", when="save"),
                Ask("members", when="save", shown="nothing"),
            ),
        ),
    ),
    link_purposes=(open_link.OPEN,),
    open_pages=(
        OpenPage(
            "GET",
            "/survey",
            "Answer a survey by its link",
            per_address=(300, 900),
        ),
        OpenPage(
            "GET",
            "/survey/page.js",
            "Answer a survey by its link",
            per_address=(300, 900),
        ),
        OpenPage(
            "POST",
            "/survey/open",
            "Answer a survey by its link",
            per_address=(120, 900),
            per_visitor=(60, 900),
            max_bytes=65536,
            form="csrf",
        ),
        OpenPage(
            "POST",
            "/survey/send",
            "Answer a survey by its link",
            per_address=(120, 900),
            per_visitor=(60, 900),
            max_bytes=65536,
            form="csrf",
        ),
        OpenPage(
            "POST",
            "/survey/stop",
            "Answer a survey by its link",
            per_address=(120, 900),
            per_visitor=(60, 900),
            max_bytes=65536,
            form="csrf",
        ),
        OpenPage("GET", "/rating", "Rate work by its link", per_address=(300, 900)),
        OpenPage(
            "GET",
            "/rating/page.js",
            "Rate work by its link",
            per_address=(300, 900),
        ),
        OpenPage(
            "POST",
            "/rating/open",
            "Rate work by its link",
            per_address=(120, 900),
            per_visitor=(60, 900),
            max_bytes=65536,
            form="csrf",
        ),
        OpenPage(
            "POST",
            "/rating/send",
            "Rate work by its link",
            per_address=(120, 900),
            per_visitor=(60, 900),
            max_bytes=65536,
            form="csrf",
        ),
        OpenPage(
            "POST",
            "/rating/stop",
            "Rate work by its link",
            per_address=(120, 900),
            per_visitor=(60, 900),
            max_bytes=65536,
            form="csrf",
        ),
    ),
    api_routers=(public_router, rating_router),
    jobs=(
        JobSpec(
            code="expire",
            handler="dotmac_surveys.screens.due:run_job",
            plane=ModulePlane.TENANT,
            mode="own_session",
            interval_seconds=3600,
            min_interval_seconds=60,
            max_interval_seconds=86400,
            hard_limit_seconds=300,
            description="Mark the survey links that ran out.",
        ),
    ),
    outbox_event_types=(RATING_REQUESTED,),
    event_handlers=(
        EventHandlerSpec(
            event_type=RATING_REQUESTED,
            name="surveys.rating_mail",
            handler="dotmac_surveys.sending:rating_requested",
            after_absence="nothing",
        ),
        EventHandlerSpec(
            event_type="inbox.conversation.resolved",
            name="surveys.conversation_resolved",
            handler="dotmac_surveys.sending:conversation_resolved",
            after_absence="nothing",
        ),
        EventHandlerSpec(
            event_type="inbox.conversation.ticketed",
            name="surveys.conversation_ticketed",
            handler="dotmac_surveys.sending:conversation_ticketed",
            after_absence="nothing",
        ),
        EventHandlerSpec(
            event_type="work_orders.visit.done.v1",
            name="surveys.visit_done",
            handler="dotmac_surveys.sending:visit_done",
            after_absence="nothing",
        ),
        EventHandlerSpec(
            event_type="ticketing.ticket.status_changed",
            name="surveys.ticket_closed",
            handler="dotmac_surveys.sending:ticket_moved",
            after_absence="nothing",
        ),
    ),
    setting_domains=("surveys",),
    settings_groups=(SettingsGroup("surveys", _TITLE, order=59),),
    settings_pages=(
        SettingsPageSpec(
            code="surveys.asking",
            title=_TITLE,
            group="surveys",
            fields=(
                SettingsField("surveys", LINK_DAYS.key, "number", section="links"),
                SettingsField(
                    "surveys", ANONYMOUS_MINIMUM.key, "number", section="links"
                ),
                SettingsField("surveys", SEND_GAP_DAYS.key, "number", section="links"),
                # the kernel's setting of the open link's life
                SettingsField(
                    "auth",
                    "access_link_surveys_open_days",
                    "number",
                    section="links",
                ),
                SettingsField(
                    "surveys", RATING_ENABLED.key, "switch", section="ratings"
                ),
                SettingsField("surveys", RATING_SCALE.key, "number", section="ratings"),
                SettingsField(
                    "surveys", RATING_EXPIRES_DAYS.key, "number", section="ratings"
                ),
                SettingsField("surveys", RATING_MAIL.key, "switch", section="ratings"),
                SettingsField(
                    "surveys",
                    RATING_AFTER_CONVERSATION.key,
                    "switch",
                    section="ratings",
                ),
                SettingsField(
                    "surveys", RATING_AFTER_VISIT.key, "switch", section="ratings"
                ),
                SettingsField(
                    "surveys", RATING_POSITIVE_FROM.key, "number", section="ratings"
                ),
                SettingsField(
                    "surveys", RATING_COMMENT.key, "switch", section="ratings"
                ),
            ),
            sections=(
                SettingsSection(
                    "links", T("surveys.settings.links", "Links and results")
                ),
                SettingsSection("ratings", T("surveys.settings.ratings", "Ratings")),
            ),
            read=_WORK,
            manage=_WORK,
        ),
    ),
)

carried_by(INVITATIONS.model, "new_link", new_link)
for _code, (_target, _label, _from) in _MOVES.items():
    carried_by(Survey, _code, _move(_target), inside=True)

__all__ = ["SURVEYS", "module"]
