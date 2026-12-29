"""The login of a service, said beside its table.

Setting a login or its password asks the password right on every road; showing
it asks its own right; switching it off and on asks another."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    action,
    choice,
    day,
    existing,
    kept,
    kind,
    moment,
    named_by,
    none,
    reference,
    secret,
    shown_to,
    steps,
    takes_access,
    text,
    whole,
)
from dotmac_kernel.web_surfaces import CUSTOMER

from dotmac_network_access.contracts import (
    LoginKind,
    LoginState,
    OffCause,
    SessionState,
)
from dotmac_network_access.models import (
    AccessCounting,
    AccessLogin,
    AccessSession,
    AccountingObservation,
    AuthenticationObservation,
    NasAttachment,
)

READ = "network_access.login.read"
#: Setting the login or its password.
PASSWORD = "network_access.login.password"  # noqa: S105
#: Switching a login off and on.
CONTROL = "network_access.login.control"
REVEAL = "network_access.login.reveal"

_SHOWN = Use.LIST | Use.PAGE | Use.FILE
_FOUND = _SHOWN | Use.SEARCH | Use.SORT

existing(
    AccessLogin,
    kind(
        "access_login",
        "Login",
        read=READ,
        change=PASSWORD,
        lifecycle=steps(
            "state",
            start="active",
            actions=(
                takes_access(
                    action(
                        "off",
                        "Switch off",
                        right=CONTROL,
                        from_states=("active",),
                        to="off",
                        reason=True,
                        follows=("service_ended",),
                        undone_by="on",
                    )
                ),
                action(
                    "on",
                    "Switch on",
                    right=CONTROL,
                    from_states=("off",),
                    to="active",
                    follows=("service_returned",),
                    undone_by="off",
                ),
            ),
            running=("active",),
        ),
        ends="retired_at",
        sees=EVERYONE_WITH_THE_RIGHT,
        title="username",
        shown=(
            shown_to(
                CUSTOMER,
                fields=("username", "state", "login_changed_at", "pending_note"),
                secrets=("password_secret_sealed",),
                # theirs while the service it signs in to is theirs and has
                # started; no copy of the account is kept here
                through=named_by(
                    "services.service",
                    account="customer_id",
                    column="service_ref",
                    as_text=True,
                    while_={"status": ("ACTIVE", "PAUSED", "SUSPENDED")},
                ),
                starts_on=("change",),
                own_only="it changes the password the service signs in with",
                area="service",
            ),
        ),
        never_from_file="A login gives network access.",
    ),
    forms=True,
    private=("old_form_secret_sealed", "old_form_changed_at", "fetched_ref"),
    username=text("Login", 160, uses=_FOUND | Use.CREATE, fixed=True),
    service_ref=text("Service", 160, uses=_FOUND | Use.FILTER | Use.CREATE, fixed=True),
    password_secret_sealed=secret("Password", changed="login_changed_at", show=REVEAL),
    login_changed_at=moment("Password changed", uses=_SHOWN),
    pending_note=text("Change", 255, uses=_SHOWN),
    kind=choice(
        "Kind of connection",
        LoginKind,
        default=LoginKind.login,
        uses=_SHOWN | Use.FILTER | Use.CREATE,
    ),
    hardware_address=text("Hardware address", 64, uses=_FOUND | Use.CREATE),
    retired_at=moment("Retired", uses=_SHOWN),
    off_cause=choice("Switched off by", OffCause, uses=_SHOWN | Use.FILTER),
    off_why=text("Why it is off", 255, uses=_SHOWN),
    off_by=reference("Who switched it off", why="the staff member who did"),
    state=choice("Status", LoginState, uses=_SHOWN | Use.FILTER),
)

# Written from the sign-in server's own reports; nobody changes one here.
audited(record=False)(AccessSession)
existing(
    AccessSession,
    kind(
        "access_session",
        "Session",
        read="network_access.access_session.read",
        change="network_access.access_session.change",
        ends=kept("What the sign-in server reported of a session."),
        lifecycle=none("followed from the sign-in server's reports"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="subject_ref",
    ),
    subject_ref=text("Login", 200, uses=_FOUND | Use.FILTER),
    nas_ref=text("Where", 200, uses=_SHOWN | Use.FILTER),
    state=choice("Status", SessionState, uses=_SHOWN | Use.FILTER),
    started_at=moment("Since", uses=_SHOWN | Use.SORT),
    last_seen_at=moment("Last report", uses=_SHOWN),
    closed_at=moment("Ended", uses=_SHOWN),
    silent_since=moment("Silent since", uses=_SHOWN | Use.FILTER),
    ended_why=text("Why a person ended it", 255, uses=_SHOWN),
)

# Which connection counts each access server. Chosen by the first report; a
# person moves it, with the right to change access servers.
audited(record=False, private=("counts_from",))(AccessCounting)
existing(
    AccessCounting,
    kind(
        "access_nas_counting",
        "Counting connection",
        read="network_access.access_nas.read",
        change="network_access.access_nas.change",
        ends=kept("Which connection was counted, and from when to when."),
        lifecycle=none("followed from the first report and a person's moves"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="nas_ref",
        plural="Counting connections",
        no_import="The first report chooses it; a person moves it.",
        made_by=(
            "dotmac_network_access.counting:chosen",
            "dotmac_network_access.counting:move_counting",
        ),
    ),
    private=("counts_from",),
    nas_ref=text("Access server", 200, uses=_FOUND | Use.FILTER),
    connection_ref=text("Sign-in connection", 64, uses=_SHOWN | Use.FILTER),
    from_at=moment("From", uses=_SHOWN | Use.SORT),
    until_at=moment("Until", uses=_SHOWN),
    chosen_by=text("Chosen by", 160, uses=_SHOWN),
)

# The sign-in server's reports too. Only the refused ones have a list, and its
# Login column is the module's answer (pages.py): the stored name is on no road,
# since rows from before D-1529 may hold what somebody typed by mistake.
_NOT_LISTED = (
    "subject_ref",
    "session_ref",
    "outcome",
    "reason_code",
    "source_ref",
    "fingerprint",
)
audited(record=False, private=_NOT_LISTED)(AuthenticationObservation)
existing(
    AuthenticationObservation,
    kind(
        "access_session_refused",
        "Refused sign-in",
        read="network_access.access_session.read",
        change="network_access.access_session.change",
        ends=kept("What the sign-in server reported of an attempt."),
        lifecycle=none("followed from the sign-in server's reports"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="observed_at",
        plural="Refused sign-ins",
        no_import="The sign-in server reports it.",
        made_by=("dotmac_network_access.service:record_authentication",),
    ),
    private=_NOT_LISTED,
    observed_at=moment("When", uses=_SHOWN | Use.FILTER | Use.SORT),
    nas_ref=text("Where", 200, uses=_FOUND | Use.FILTER),
)

# And the accounting reports. Only those of no session have a list (pages.py): it
# shows what was reported and counted nowhere, never whose it says it is.
_UNMATCHED_NOT_LISTED = (
    "subject_ref",
    "session_ref",
    "event_kind",
    "session_id",
    "session_seconds",
    "source_ref",
    "fingerprint",
)
audited(record=False, private=_UNMATCHED_NOT_LISTED)(AccountingObservation)
existing(
    AccountingObservation,
    kind(
        "access_session_unmatched",
        "Report of no session",
        read="network_access.access_session.read",
        change="network_access.access_session.change",
        ends=kept("What the sign-in server reported."),
        lifecycle=none("followed from the sign-in server's reports"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="observed_at",
        plural="Reports of no session",
        no_import="The sign-in server reports it.",
        made_by=("dotmac_network_access.service:record_accounting",),
    ),
    private=_UNMATCHED_NOT_LISTED,
    observed_at=moment("When", uses=_SHOWN | Use.FILTER | Use.SORT),
    nas_ref=text("Access server", 200, uses=_FOUND | Use.FILTER),
    connection_ref=text("Sign-in connection", 64, uses=_SHOWN | Use.FILTER),
    input_octets=whole("Octets received", uses=_SHOWN),
    output_octets=whole("Octets sent", uses=_SHOWN),
)

# A NAS and the server it signs in through. Its shared secret is not kept here.
audited(record=False)(NasAttachment)
# No recycle bin: retiring by a day is its removal. A retired one stays readable
# and is not offered for a new choice (``ends=True`` on the day).
existing(
    NasAttachment,
    kind(
        "access_nas",
        "Access server link",
        read="network_access.access_nas.read",
        change="network_access.access_nas.change",
        ends="retired_on",
        lifecycle=none("declared once"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="nas_ref",
        plural="Access server links",
        never_from_file="It lets a server sign customers in to the network.",
    ),
    forms=True,
    nas_ref=text("NAS", 200, uses=_FOUND | Use.CREATE, fixed=True),
    access_server_ref=text(
        "Sign-in server", 200, uses=_FOUND | Use.FILTER | Use.CREATE, fixed=True
    ),
    capability_code=text("Used for", 160, uses=_SHOWN | Use.FILTER | Use.CREATE),
    retired_on=day("Retired on", uses=Use.PAGE | Use.FILTER, ends=True),
)

__all__ = ["CONTROL", "PASSWORD", "READ", "REVEAL"]
