"""The definitions of publishing's records. Its commands write them; this says
what each is. An empty part is not said yet, for its owner."""

from __future__ import annotations

from typing import Any

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    action,
    choice,
    existing,
    kept,
    kind,
    moment,
    steps,
    text,
)
from dotmac_kernel.permissions import PermissionSpec

from dotmac_publishing.lifecycle import PublicationState
from dotmac_publishing.models import PublicationRelease

#: Rights these definitions need that the module had not declared.
RIGHTS = (
    PermissionSpec("publishing.release.read", "See publication records.", ("admin",)),
    # sensitive: no connection key is ever given it, so only a person says that a
    # post is out, or is not and goes again (D-1066)
    PermissionSpec(
        "publishing.release.change",
        "Change publication records.",
        ("admin",),
        sensitive=True,
    ),
)


#: What the program learns of a release that was handed over: the step, its name,
#: the status it reaches and why that step can't be undone.
_HEARD = (
    (
        "went_out",
        "It went out",
        "published",
        "a published post is taken away at " "the channel",
    ),
    ("partly", "Only part went out", "partial", "what failed is tried again"),
    ("not_out", "It did not go out", "failed", "what failed is tried again"),
    (
        "cancelled_there",
        "Cancelled at the channel",
        "cancelled",
        "a cancelled " "publication is final",
    ),
)


def _step(code: str, label: str, start: tuple[str, ...], to: str, **more: Any) -> Any:
    return action(
        code,
        label,
        right="publishing.release.change",
        from_states=start,
        to=to,
        **more,
    )


# Recorded, so that the status guard holds it and the history says who moved it
# (D-1053). Its history asks the record's own right (D-493); the words of the
# post stay out of it, as who reads the publications is not shown them.
audited(private=("snapshot_payload",))(PublicationRelease)
existing(
    PublicationRelease,
    kind(
        "publication_release",
        "Publication",
        read="publishing.release.read",
        change="publishing.release.change",
        lifecycle=steps(
            "state",
            start="scheduled",
            actions=(
                _step(
                    "cancel",
                    "Cancel before it goes out",
                    ("scheduled", "dispatching"),
                    "cancelled",
                    # also the job, where the text was taken back before its time
                    follows=("source_taken_back",),
                    undone_by="can't be undone, because a cancelled publication "
                    "is final",
                ),
                _step(
                    "retry",
                    "Try what failed again",
                    ("failed", "partial"),
                    "dispatching",
                    undone_by="can't be undone, because it was handed over again",
                ),
                # nobody presses these: they follow what happened
                _step(
                    "hand_over",
                    "Handed over",
                    ("scheduled",),
                    "dispatching",
                    follows=("time_come",),
                    job_only=True,
                    undone_by="cancel",
                ),
                *(
                    _step(
                        code,
                        label,
                        ("dispatching",),
                        to,
                        # who looks says published or failed, never cancelled
                        follows=("channel_answered",)
                        if code == "cancelled_there"
                        else ("channel_answered", "person_checked"),
                        job_only=True,
                        undone_by=f"can't be undone, because {why}",
                    )
                    for code, label, to, why in _HEARD
                ),
                _step(
                    "was_published",
                    "It was published",
                    ("dispatching",),
                    "",
                    ask={
                        "post_address": text(
                            "Address or number of the post at the channel", 500
                        )
                    },
                    undone_by="can't be undone, because it records what the outlet did",
                ),
                _step(
                    "was_not",
                    "It was not published",
                    ("dispatching",),
                    "",
                    undone_by="can't be undone, because it records what the outlet did",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="title",
        ends=kept("What was published."),
    ),
    title=text("Title", 300, uses=Use.LIST | Use.PAGE | Use.SEARCH),
    request_key=text("Request key", 200),
    state=choice("Status", PublicationState, uses=Use.LIST | Use.PAGE | Use.FILTER),
    requested_for=moment("Publish at", uses=Use.LIST | Use.PAGE | Use.SORT),
)
