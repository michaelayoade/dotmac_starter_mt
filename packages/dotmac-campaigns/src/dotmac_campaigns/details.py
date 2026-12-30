"""Details and evidence of campaigns: each is seen through its parent with the
parent's rights, so that its links say who reads, writes and sees. No list,
page or export comes with it."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited, declaration_of
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Kept,
    Lifecycle,
    existing,
    kept,
    kind,
    link,
)

from dotmac_campaigns.contracts import CHOOSES_QUIET
from dotmac_campaigns.models import (
    CampaignAudience,
    CampaignConsentReceipt,
    CampaignCounter,
    CampaignDeliveryIntent,
    CampaignObservation,
    CampaignRecipient,
    CampaignRecipientStep,
    CampaignResponse,
    CampaignRevision,
    CampaignStep,
    CampaignUnsubscribeRequest,
)


def _part(
    model: type,
    code: str,
    name: str,
    read: str,
    change: str,
    title: str,
    column: str = "",
    parent: str = "",
    said: str = "",
    ends: str | Kept = "",
    made_by: tuple[str, ...] = (),
    made_note: str = "",
) -> None:
    """``column``: the key to the parent; without one, a record of its own."""
    # no change history: nothing was recorded before, and none is added here
    if declaration_of(model.__table__) is None:  # type: ignore[attr-defined]
        audited(record=False)(model)
    existing(
        model,
        kind(
            code,
            name,
            read=read,
            change=change,
            lifecycle=Lifecycle(),
            sees=THROUGH_PARENT if column else EVERYONE_WITH_THE_RIGHT,
            parent=column,
            title=title,
            ends=ends,
            made_note=made_note,
            made_by=made_by,
        ),
        **({column: link(parent, said)} if column else {}),
    )


#: Every road that adds people; the last is another module's list, through
#: the audience point.
_PEOPLE_ADDED = (
    "campaigns.campaign.choose",
    # an action only while somebody can be chosen for what they didn't do
    *(("campaigns.campaign.choose_unanswered",) if CHOOSES_QUIET else ()),
    "campaigns.send_due",
    "campaigns.audience_sources",
)
#: On its form, or as a repeating campaign goes again.
_WITH_THE_CAMPAIGN = ("campaigns.campaign.create", "campaigns.send_due")
#: A version and its messages are also made by adding a later one.
_A_VERSION = (*_WITH_THE_CAMPAIGN, "campaigns.campaign.add_later_message")


_part(
    CampaignAudience,
    "campaign_audience",
    "Audience",
    "campaigns.campaign.read",
    "campaigns.campaign.change",
    "source_owner",
    "campaign_id",
    "campaign",
    "Mailing",
    ends=kept("Who a campaign was made for."),
    made_by=_PEOPLE_ADDED,
)
_part(
    CampaignRevision,
    "campaign_revision",
    "Version of a mailing",
    "campaigns.campaign.read",
    "campaigns.campaign.change",
    "kind",
    "campaign_id",
    "campaign",
    "Mailing",
    ends=kept("A wording of a campaign as it stood."),
    made_by=_A_VERSION,
)
_part(
    CampaignStep,
    "campaign_step",
    "Step",
    "campaigns.campaign.read",
    "campaigns.campaign.change",
    "template_slug",
    "revision_id",
    "campaign_revision",
    "Version",
    ends=kept("A step of a wording of a campaign."),
    made_by=_A_VERSION,
)
_part(
    CampaignRecipient,
    "campaign_recipient",
    "Recipient",
    "campaigns.campaign.read",
    "campaigns.campaign.change",
    "source_owner",
    "campaign_id",
    "campaign",
    "Mailing",
    ends=kept("Who a campaign was for."),
    made_by=_PEOPLE_ADDED,
)
_part(
    CampaignRecipientStep,
    "campaign_recipient_step",
    "Recipient's step",
    "campaigns.campaign.read",
    "campaigns.campaign.change",
    "status",
    "recipient_id",
    "campaign_recipient",
    "Recipient",
    ends=kept("What became of one step for one recipient."),
    made_by=(
        "campaigns.campaign.plan",
        "campaigns.campaign.send_now",
        "campaigns.campaign.leave_unknown",
        "campaigns.send_due",
    ),
)
_part(
    CampaignConsentReceipt,
    "campaign_consent_receipt",
    "Consent evidence",
    "campaigns.campaign.read",
    "campaigns.campaign.change",
    "phase",
    "campaign_id",
    "campaign",
    "Mailing",
    ends=kept("The proof of consent at the time."),
    made_by=_PEOPLE_ADDED,
)
_part(
    CampaignCounter,
    "campaign_counter",
    "Totals",
    "campaigns.campaign.read",
    "campaigns.campaign.change",
    "campaign_id",
    "campaign_id",
    "campaign",
    "Mailing",
    ends=kept("What a campaign counted."),
    made_by=_WITH_THE_CAMPAIGN,
)
_part(
    CampaignDeliveryIntent,
    "campaign_delivery_intent",
    "Message to send",
    "campaigns.campaign.read",
    "campaigns.campaign.change",
    "channel",
    "campaign_id",
    "campaign",
    "Mailing",
    ends=kept("What was about to be sent, and to whom."),
    made_by=("campaigns.send_due",),
)
_part(
    CampaignObservation,
    "campaign_observation",
    "Delivery report",
    "campaigns.campaign.read",
    "campaigns.campaign.change",
    "kind",
    "campaign_id",
    "campaign",
    "Mailing",
    ends=kept("What was reported of a campaign."),
    made_by=("campaigns.send_due",),
)
_part(
    CampaignResponse,
    "campaign_response",
    "Response",
    "campaigns.campaign.read",
    "campaigns.campaign.change",
    "kind",
    "recipient_id",
    "campaign_recipient",
    "Recipient",
    ends=kept("What a recipient answered."),
    made_note="No reply to a mailing is taken in yet (J5, P2 later).",
)
_part(
    CampaignUnsubscribeRequest,
    "campaign_unsubscribe_request",
    "Unsubscribe request",
    "campaigns.campaign.read",
    "campaigns.campaign.change",
    "channel",
    ends=kept("The proof that somebody asked to stop."),
    made_by=("campaigns:POST /campaign-mail/stop", "inbox.stop_word"),
)
