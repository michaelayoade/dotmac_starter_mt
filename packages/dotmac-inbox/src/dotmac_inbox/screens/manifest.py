"""The whole inbox module: the core and its screens, one module, ``inbox``.

Compose this ``module``; ``dotmac_inbox.manifest.module`` is the same module
without screens. It needs ``party`` and ``integration``. Customers, tickets and
assignment are optional and hang on it through `screens.ports`.
"""

from __future__ import annotations

from types import SimpleNamespace

from dotmac_files import FILE_USES_POINT, RECORD_FILES_POINT
from dotmac_kernel.contributions import (
    Ask,
    Contribution,
    ExtensionPoint,
    LetsSee,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.lists import LISTS_DOMAIN, PORTAL_OPEN
from dotmac_kernel.measures import MEASURES_POINT
from dotmac_kernel.modules import LinkRef
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.records import RecordButton, RelationSpec
from dotmac_kernel.report_declarations import REPORTS_POINT
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_records import RECORD_TYPE_POINT

from dotmac_inbox.manifest import module as core
from dotmac_inbox.risk import LOW_RATING
from dotmac_inbox.screens import commands as _commands
from dotmac_inbox.screens import effects as _effects
from dotmac_inbox.screens import rating
from dotmac_inbox.screens.conversations import (
    CHANNELS,
    CHAT_RATINGS,
    CONVERSATIONS,
    LATER_ON_CONVERSATION,
    LATER_REPLIES,
    MESSAGES,
    READY_ANSWERS,
    SAVED_STEPS,
)
from dotmac_inbox.screens.measures import FACTS, MEASURES
from dotmac_inbox.screens.points import MADE_POINT
from dotmac_inbox.screens.ready_reports import VOLUME
from dotmac_inbox.screens.receive import STOP_WORD_POINT, advert_of
from dotmac_inbox.screens.record_files import (
    CHAT_FILES,
    RECEIVED_FILES,
    RECORD_FILES,
    REPLY_FILES,
)
from dotmac_inbox.screens.sales_answers import chat_contact, conversation_answers
from dotmac_inbox.screens.staff_figures import BY_PERSON, STAFF_FIGURES
from dotmac_inbox.screens.standing import OPEN
from dotmac_inbox.screens.visit_writing import can, write, written
from dotmac_inbox.screens.visit_writing import read as read_for_visit
from dotmac_inbox.silence import CALENDAR, CLOSE_AFTER, HOURS
from dotmac_inbox.webchat import settings as chat_settings
from dotmac_inbox.webchat.bin import web_chat_record_type
from dotmac_inbox.webchat.health import HEALTH, open_chats
from dotmac_inbox.webchat.ratings import REPORT as CHAT_REPORT

_STAFF = ("agent", "supervisor", "admin")
_TITLE = LocalizedText("inbox.settings.title", "Inbox")
_FILES = LocalizedText("inbox.settings.files", "Customers' files")
_SENT_FILES = LocalizedText("inbox.settings.sent_files", "Files we send")
_CLOSING = LocalizedText("inbox.settings.closing", "Closing a customer")
_CHAT = LocalizedText("inbox.settings.web_chat", "Web chat")
_CHAT_LIMITS = LocalizedText("inbox.settings.web_chat_limits", "Web chat limits")

#: A customer's and a ticket's page list their conversations and start one.
_STARTED_FROM = (("customer", "Customer"), ("ticket", "Ticket"))
_ON_RECORDS = tuple(
    RelationSpec(
        key=f"conversations_of_{of}",
        label=LocalizedText("inbox.relation.conversations", "Conversations"),
        of=of,
        list_code=CONVERSATIONS.kind.declared.spec.code,  # type: ignore[attr-defined]
        filter=of,
    )
    for of, _ in _STARTED_FROM
)
_BUTTONS = tuple(
    RecordButton(
        f"note_on_{of}",
        LocalizedText("inbox.conversation.start", "New message"),
        of=of,
        list_code=CONVERSATIONS.kind.declared.spec.code,  # type: ignore[attr-defined]
        action="create",
        filter=of,
    )
    for of, _ in _STARTED_FROM
)


#: A visit's page lists what was written to the customer from it.
_OF_VISIT = RelationSpec(
    key="conversations_of_visit",
    label=LocalizedText("inbox.relation.conversations", "Conversations"),
    of="visit",
    list_code=CONVERSATIONS.kind.declared.spec.code,  # type: ignore[attr-defined]
    filter="visit",
)


module = module_manifest(
    CONVERSATIONS,
    MESSAGES,
    CHANNELS,
    CHAT_RATINGS,
    READY_ANSWERS,
    SAVED_STEPS,
    LATER_REPLIES,
    relations=(LATER_ON_CONVERSATION, *_ON_RECORDS, _OF_VISIT),
    record_buttons=_BUTTONS,
    #: what joins the inbox to another module: left out, and said, without it
    links=(
        *core.links,
        LinkRef("dotmac_inbox.timeline_link:module", ("inbox", "customers")),
        *(
            LinkRef(f"dotmac_inbox.{file}:module", ("inbox", *partners))
            for file, *partners in (
                ("customer_link", "customers", "party"),
                ("escalation_link", "operational_escalations"),
                ("portal_link", "portal", "files"),
                ("ticket_link", "ticketing", "files"),
            )
        ),
    ),
    code=core.code,
    version=core.version,
    core=core.core,
    datasets=(STAFF_FIGURES, FACTS),
    short_code=core.short_code,
    migration_prefix=core.migration_prefix,
    migration_branch=core.migration_branch,
    tables=core.tables,
    requires=core.requires,
    # outside channels are added by the app: `dotmac_inbox.integrator`
    # the recycle bin takes chats nobody was linked to
    dependencies=("party", "files", "records"),
    works_with=(
        "customers",
        "operational_escalations",
        "reporting",
        # told which advert a chat started from
        "sales",
        "ticketing",
        # a technician writes from the visit
        "work_orders",
    ),
    health_sections=(HEALTH,),
    extension_points=(
        *core.extension_points,
        ExtensionPoint(
            MADE_POINT, Partner, asks=(Ask("made", when="save", shown="nothing"),)
        ),
        ExtensionPoint(
            STOP_WORD_POINT,
            Partner,
            asks=(Ask("target", when="save", writes=True, shown="nothing"),),
        ),
    ),
    setting_domains=("inbox",),
    outbox_event_types=(
        *core.outbox_event_types,
        rating.RESOLVED_EVENT,
        rating.TICKETED_EVENT,
    ),
    settings_groups=(SettingsGroup("inbox", _TITLE, order=58),),
    settings_pages=(
        SettingsPageSpec(
            code="inbox.closing",
            title=_CLOSING,
            group="inbox",
            fields=(
                SettingsField(
                    "inbox",
                    "close_open_conversations",
                    "choice",
                    section="closing",
                    checks=(("customers.manage",),),
                    guards=True,
                ),
            ),
            sections=(SettingsSection("closing", _CLOSING),),
            read="inbox.administer",
            manage="inbox.administer",
        ),
        SettingsPageSpec(
            code="inbox.sent_files",
            title=_SENT_FILES,
            group="inbox",
            fields=(
                SettingsField(
                    "inbox", "mail_file_megabytes", "number", section="sent_files"
                ),
                SettingsField("inbox", "file_link_text", "text", section="sent_files"),
                SettingsField(
                    "inbox", "ratings_fewest", "number", section="sent_files"
                ),
                SettingsField(
                    "inbox",
                    "ticket_links_in_channel",
                    "switch",
                    section="sent_files",
                ),
            ),
            sections=(SettingsSection("sent_files", _SENT_FILES),),
            read="inbox.administer",
            manage="inbox.administer",
        ),
        SettingsPageSpec(
            code="inbox.files",
            title=_FILES,
            group="inbox",
            fields=tuple(
                SettingsField(
                    "files", f"{use.use.code}.{name}", widget, section="files"
                )
                for use in (REPLY_FILES, RECEIVED_FILES, CHAT_FILES)
                for name, widget in (
                    ("extensions", "list_of_values"),
                    ("max_bytes", "number"),
                    ("per_record", "number"),
                    ("per_hour", "number"),
                    ("purge", "switch"),
                )
            ),
            sections=(SettingsSection("files", _FILES),),
            read="inbox.administer",
            manage="inbox.administer",
        ),
        SettingsPageSpec(
            code="inbox.web_chat",
            title=_CHAT,
            standing=open_chats,
            group="inbox",
            fields=(
                # the kernel's switch for website visitors: off at the start
                SettingsField(
                    LISTS_DOMAIN,
                    PORTAL_OPEN["visitor"].key,
                    "switch",
                    section="web_chat",
                ),
                *(
                    SettingsField(
                        "inbox",
                        spec.key,
                        "switch"
                        if spec.value_type == "boolean"
                        else "number"
                        if spec.value_type == "integer"
                        else "text",
                        section="web_chat_limits"
                        if spec in chat_settings.LIMITS
                        else "web_chat",
                    )
                    for spec in chat_settings.ALL
                ),
            ),
            sections=(
                SettingsSection("web_chat", _CHAT),
                SettingsSection("web_chat_limits", _CHAT_LIMITS),
            ),
            read="inbox.administer",
            manage="inbox.administer",
        ),
        SettingsPageSpec(
            code="inbox.answering",
            title=_TITLE,
            group="inbox",
            fields=(
                SettingsField("inbox", HOURS.key, "number", section="silence"),
                SettingsField("inbox", CALENDAR.key, "text", section="silence"),
                SettingsField("inbox", CLOSE_AFTER.key, "number", section="silence"),
            ),
            sections=(
                SettingsSection(
                    "silence", LocalizedText("inbox.settings.silence", "Answering")
                ),
            ),
            read="inbox.administer",
            manage="inbox.administer",
        ),
    ),
    jobs=(
        JobSpec(
            code="due",
            handler="dotmac_inbox.screens.due:run_job",
            plane=ModulePlane.TENANT,
            mode="own_session",
            interval_seconds=60,
            min_interval_seconds=30,
            max_interval_seconds=3600,
            hard_limit_seconds=600,
            description="Wake snoozed, send replies, fetch files, count sent answers.",
            # waking and closing are the conversation's own actions, sent and
            # not sent the waiting reply's
            permissions=("inbox.work", "inbox.deliver"),
        ),
        JobSpec(
            code="silence",
            handler="dotmac_inbox.silence:warn_silent",
            plane=ModulePlane.TENANT,
            mode="own_session",
            interval_seconds=900,
            min_interval_seconds=60,
            max_interval_seconds=86_400,
            hard_limit_seconds=300,
            description="Warn about conversations nobody has answered.",
        ),
        JobSpec(
            code="web_chat",
            handler="dotmac_inbox.screens.chat_job:run_job",
            plane=ModulePlane.TENANT,
            mode="own_session",
            interval_seconds=60,
            min_interval_seconds=30,
            max_interval_seconds=3600,
            hard_limit_seconds=300,
            description="Mail answers a visitor missed; remove old unlinked chats.",
        ),
    ),
    contributions=(
        Contribution("sales.chat_advert", Partner("inbox", advert_of)),
        Contribution("sales.chat_contact", Partner("inbox", chat_contact)),
        Contribution(
            "sales.conversation_answers",
            Partner("inbox", conversation_answers),
            lets_see=LetsSee(
                (
                    "inbox.message.author_id",
                    "inbox.message.occurred_at",
                ),
                "Sales keeps who answered a lead first, and when.",
                kept=True,
            ),
        ),
        Contribution(
            "work_orders.write_customer",
            Partner(
                "inbox",
                SimpleNamespace(
                    can=can, write=write, written=written, read=read_for_visit
                ),
            ),
        ),
        Contribution(REPORTS_POINT, CHAT_REPORT),
        Contribution(REPORTS_POINT, VOLUME),
        Contribution(REPORTS_POINT, BY_PERSON),
        *(Contribution(MEASURES_POINT, measure) for measure in MEASURES),
        Contribution("customers.still_stands", Partner("inbox.conversations", OPEN)),
        Contribution("customers.risk_facts", Partner("inbox.low_rating", LOW_RATING)),
        Contribution(RECORD_TYPE_POINT, web_chat_record_type()),
        Contribution(FILE_USES_POINT, CHAT_FILES.use),
        Contribution(FILE_USES_POINT, REPLY_FILES.use),
        Contribution(FILE_USES_POINT, RECEIVED_FILES.use),
        Contribution(RECORD_FILES_POINT, RECORD_FILES),
    ),
    permissions=(
        PermissionSpec(
            "inbox.read", "See conversations and channels.", default_roles=_STAFF
        ),
        PermissionSpec(
            "inbox.deliver",
            "Held by no person: replies sent in time.",
            held_by_nobody=True,
        ),
        # held by no role until an administrator gives it
        PermissionSpec(
            "inbox.staff_figures",
            "See other people's answering figures.",
            default_roles=("inbox.staff_figures",),
            sensitive=True,
        ),
        PermissionSpec(
            "inbox.write_first",
            "Send a customer a new message, not only an answer.",
            default_roles=_STAFF,
            opens=("inbox.read",),
        ),
        PermissionSpec(
            "inbox.send_copy",
            "Send a whole conversation by e-mail to any address.",
            default_roles=("admin",),
            sensitive=True,
            opens=(),
        ),
        PermissionSpec(
            "inbox.work",
            "Reply, note, assign, resolve and link conversations.",
            default_roles=_STAFF,
            opens=("inbox.read",),
        ),
        PermissionSpec(
            "inbox.administer",
            "Set up channels, ready answers and the inbox settings.",
            default_roles=("admin",),
            opens=("inbox.read",),
        ),
    ),
    words=(LocalizedText("inbox.module_name", "Inbox"), _FILES, _CLOSING),
)

_commands.wire()
_effects.offer()
rating.install()

__all__ = ["module"]
