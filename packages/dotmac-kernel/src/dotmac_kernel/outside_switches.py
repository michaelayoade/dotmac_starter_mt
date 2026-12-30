"""What a signed-in customer may do, and which links somebody without a sign-in
may use: each behind a switch of its own, made from the declarations.

* A thing a kind lets a customer do (``shown_to(CUSTOMER, ...)``) has a switch,
  **off at the start** unless the declaration says ``starts_on``. Switched off,
  the customer's sign-in does not give the right, so the button is not there and
  the command refuses.
* One act has one switch. Where the declaration says it ``follows`` a setting
  its command already asks, none is made here; a way back (``always``: resume,
  withdraw) is never switched off.
* A link purpose (`access_links`) has a switch, off at the start, unless it
  ``follows`` a setting that already decides it, or is ``always_open``.

The settings page is made from the same declarations.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any, Final
from uuid import UUID

from sqlalchemy.orm import Session

from dotmac_kernel.lists import LISTS_DOMAIN
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    register_specs,
    resolve,
    resolve_many,
)
from dotmac_kernel.web_surfaces import CUSTOMER, LocalizedText

PAGE: Final = "outside_switches"
_TITLE: Final = LocalizedText("outside.title", "What people outside can do")
_LINKS: Final = LocalizedText("outside.links", "Links, without a sign-in")
_CUSTOMERS: Final = LocalizedText("outside.customers", "Signed-in customers")
_SENDING: Final = LocalizedText(
    "outside.sending", "Signed-in customers: what they may send"
)
_ALWAYS: Final = LocalizedText(
    "outside.always",
    "Always open, with no switch: stop links, 'tell me when served', published"
    " legal pages, style and logo. A pay link follows the setting for customers"
    " paying in their portal, the payslip link the one for e-mailing payslips."
    " Resuming and withdrawing stay open. Switched by their own setting, not"
    " here: {followed}.",
)
WORDS: Final = (_TITLE, _LINKS, _CUSTOMERS, _SENDING, _ALWAYS)


def _spec(key: str, label: str, default: bool) -> SettingSpec[bool]:
    spec: SettingSpec[bool] = SettingSpec(
        domain=LISTS_DOMAIN,
        key=key,
        value_type=SettingValueType("boolean"),
        default=default,
        label=label,
        description="Off: it is refused, and not offered.",
    )
    register_specs([spec])
    return spec


def _on(db: Session, tenant_id: UUID, spec: SettingSpec[Any]) -> bool:
    return resolve(db, spec, tenant_id=tenant_id) is True


def link_switch(purpose: Any) -> SettingSpec[Any] | None:
    """The setting that holds a link purpose; None where it is always open."""
    if purpose.always_open:
        return None
    if purpose.follows is not None:
        return purpose.follows
    return _spec(
        f"outside_link.{purpose.code}", f"Link: {purpose.title.default}", False
    )


def link_open(db: Session, tenant_id: UUID, purpose: Any) -> bool:
    spec = link_switch(purpose)
    return spec is None or _on(db, tenant_id, spec)


def _words(said: Any) -> tuple[str, ...]:
    """What a customer may do with a kind, as its rights name it."""
    return (
        *(("change",) if said.changes or said.secrets or said.attaches else ()),
        *(("create",) if said.creates else ()),
        *said.actions,
        *said.does,
    )


def customer_switches(
    kinds: Sequence[Any],
) -> tuple[tuple[SettingSpec[bool], frozenset[str]], ...]:
    """Each switch and the customer rights it holds. A switch starts on only
    where every declaration of its right says so."""
    said_of = [
        (kind, said)
        for kind in kinds
        for said in kind.shown
        if said.audience == CUSTOMER
    ]
    # one act, one switch: said once by any declaration, it holds for the right
    held: set[str] = {
        kind.audience_right(CUSTOMER, word)
        for kind, said in said_of
        for word in (*dict(said.follows), *said.always)
    }
    made: list[tuple[SettingSpec[bool], frozenset[str]]] = []

    def add(kind: Any, label: str, words: Sequence[str], default: bool) -> None:
        rights = frozenset(kind.audience_right(CUSTOMER, word) for word in words)
        if not (rights := rights - held):
            return
        held.update(rights)
        key = f"outside_{kind.audience_right(CUSTOMER, words[0])}"
        made.append((_spec(key, label, default), rights))

    unsaid = {
        kind.audience_right(CUSTOMER, word)
        for kind, said in said_of
        for word in _words(said)
        if word not in said.starts_on
    }
    for kind, said in said_of:
        for label, words in said.switches:
            add(kind, label, words, False)
    for kind, said in said_of:
        for word in _words(said):
            add(
                kind,
                f"{kind.plural}: customers may {word.replace('_', ' ')}",
                (word,),
                kind.audience_right(CUSTOMER, word) not in unsaid,
            )
    return tuple(made)


_made: (
    tuple[tuple[Any, ...], tuple[tuple[SettingSpec[bool], frozenset[str]], ...]] | None
) = None


def closed_rights(db: Session, tenant_id: UUID) -> frozenset[str]:
    """The rights a customer's sign-in does not give now."""
    from dotmac_kernel.doctype_resource import loaded_kinds

    global _made
    kinds = tuple(loaded_kinds())
    if _made is None or _made[0] != kinds:  # made once, not at every request
        _made = (kinds, customer_switches(kinds))
    switches = _made[1]
    said = resolve_many(
        db, LISTS_DOMAIN, [spec.key for spec, _ in switches], tenant_id=tenant_id
    )
    return frozenset(
        right
        for spec, rights in switches
        if said.get(spec.key) is not True
        for right in rights
    )


def with_switch_page(manifests: Sequence[Any], enabled: Sequence[Any]) -> list[Any]:
    """The manifests with the page of these switches on the customers' portal
    settings, or on the links' settings where no such portal is composed."""
    from dotmac_kernel.doctype_resource import loaded_kinds

    hosts = {m.code: m for m in enabled if m.settings_pages}
    host = hosts.get("portal_signin_customer") or hosts.get("access_link")
    if host is None:
        return list(manifests)
    links = [
        spec
        for module in enabled
        for purpose in module.link_purposes
        if purpose.follows is None and (spec := link_switch(purpose)) is not None
    ]
    # by meaning, as a page's section holds no more than 20: a new record they
    # send, apart from what they do with one they have
    customers: list[SettingSpec[bool]] = []
    sending: list[SettingSpec[bool]] = []
    for spec, rights in customer_switches(loaded_kinds()):
        new = any(right.endswith(".create") for right in rights)
        (sending if new else customers).append(spec)
    sections = [
        ("links", _LINKS, links),
        ("customers", _CUSTOMERS, customers),
        ("sending", _SENDING, sending),
    ]
    fields = tuple(
        SettingsField(LISTS_DOMAIN, spec.key, "switch", section=code)
        for code, _, specs in sections
        for spec in specs
    )
    if not fields:
        return list(manifests)

    def followed() -> str:
        """What is switched elsewhere, so nobody looks for it here."""
        said = sorted(
            f"{kind.plural}, {word.replace('_', ' ')}: '{label}'"
            for kind in loaded_kinds()
            for shown in kind.shown
            if shown.audience == CUSTOMER
            for word, label in shown.follows
        )
        return "; ".join(said) or "nothing"

    beside = host.settings_pages[0]
    page = SettingsPageSpec(
        code=PAGE,
        title=_TITLE,
        group=beside.group,
        fields=fields,
        sections=tuple(
            SettingsSection(code, title) for code, title, specs in sections if specs
        ),
        read=beside.manage,
        manage=beside.manage,
        standing=lambda db, tenant_id: (_ALWAYS, {"followed": followed()}),
    )
    changed = replace(
        host,
        settings_pages=(*host.settings_pages, page),
        words=(*host.words, *WORDS),
    )
    return [changed if m.code == host.code else m for m in manifests]
