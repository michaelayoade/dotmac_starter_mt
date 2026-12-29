"""The sorts of channel. Each is one conversation per contact and account, and
every message is named by a reference of ours or of the integrator's.

The list of channels is the kernel's: a connector brings its own along. What is
written out here is what the inbox takes without any connector saying so."""

from __future__ import annotations

from dotmac_kernel import channels as listed

from dotmac_inbox.channels import (
    AddressForm,
    ChannelSpec,
    MessageIdScope,
    ThreadIdentity,
    Transport,
    TransportMessageIdScope,
    install_channel_fallback,
    register_channels,
)

#: Code, label, form of the address, and how the contact is kept in Party.
SORTS = (
    ("email", "E-mail", AddressForm.EMAIL, "email"),
    ("whatsapp", "WhatsApp", AddressForm.PHONE, "phone"),
    ("webchat", "Web chat", AddressForm.OPAQUE, ""),
    ("website", "Fibre website", AddressForm.EMAIL, "email"),
    ("messenger", "Messenger", AddressForm.OPAQUE, ""),
    ("instagram", "Instagram", AddressForm.OPAQUE, ""),
    ("sms", "SMS", AddressForm.PHONE, "phone"),
    # an item per review: the address is the platform's id of it
    ("review", "Review", AddressForm.OPAQUE, ""),
)


def _spec(code: str, label: str, form: AddressForm) -> ChannelSpec:
    return ChannelSpec(
        code=code,
        owner="inbox",
        address_form=form,
        transport=Transport.EXTERNAL,
        thread_identity=ThreadIdentity.DERIVED,
        message_id_scope=MessageIdScope.SUPPLIED,
        transport_message_id_scope=TransportMessageIdScope.ACCOUNT,
        label=label,
    )


#: What staff write by hand. No sort of channel: nothing connects it and
#: nothing is sent from it.
BY_HAND = "manual"
_BY_HAND = ChannelSpec(
    code=BY_HAND,
    owner="inbox",
    address_form=AddressForm.OPAQUE,
    transport=Transport.INTERNAL,
    thread_identity=ThreadIdentity.SUPPLIED,
    message_id_scope=MessageIdScope.SUPPLIED,
    label="By hand",
)


def _declared(code: str) -> ChannelSpec | None:
    """A channel a connector declares, taken as a sort when first met."""
    found = listed.find(code)
    if found is None:
        return None
    form = {listed.EMAIL: AddressForm.EMAIL, listed.PHONE: AddressForm.PHONE}
    return _spec(found.code, found.name, form.get(found.address, AddressForm.OPAQUE))


def register() -> None:
    register_channels(
        [*(_spec(code, label, form) for code, label, form, _ in SORTS), _BY_HAND]
    )
    install_channel_fallback(_declared)


def known(code: str) -> bool:
    """Whether a message on this channel can be a conversation."""
    return any(code == mine for mine, *_ in SORTS) or listed.find(code) is not None


def sorts() -> list[tuple[str, str]]:
    """``(code, name)`` of every sort there is now."""
    found = {code: label for code, label, _form, _ in SORTS}
    for code, one in listed.declared().items():
        found.setdefault(code, one.name)
    return list(found.items())


def portal_sorts() -> list[str]:
    """The sorts a customer sees on their own pages: all the list says are fit,
    so one that comes later shows too. Never what staff wrote by hand."""
    return [
        code
        for code, _ in sorts()
        if (found := listed.find(code)) is None or found.portal
    ]


def contact_form(channel: str) -> str:
    """How Party keeps this channel's address; empty: it is not a contact way."""
    for code, _, _, form in SORTS:
        if code == channel:
            return form
    found = listed.find(channel)
    if found is None or found.address not in (listed.EMAIL, listed.PHONE):
        return ""
    return str(found.address)
