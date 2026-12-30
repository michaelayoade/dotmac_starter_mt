"""The starting text of a message a module sends, declared as data.

A module contributes one to ``template_studio.texts`` for each of its notice
types and names ``template_studio`` in ``works_with``; it imports nothing of
that module. The text is used while an organisation has published no template
of its own for the message. Changing, switching off and putting back are done
there, never here."""

from __future__ import annotations

import re
from dataclasses import dataclass

from dotmac_kernel.audit_columns import looks_private

#: The extension point the notices module owns.
MESSAGE_TEXTS_POINT = "template_studio.texts"
_FIELD = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


@dataclass(frozen=True, slots=True)
class MessageText:
    #: The notice type's code, ``module.name``.
    code: str
    subject: str
    body: str
    channel: str = "email"

    def __post_init__(self) -> None:
        if not self.code or not self.body.strip() or not self.channel:
            raise ValueError(f"{self.code!r}: a text names its message and says it")
        if "{{" in self.subject or "{{" in self.body:
            raise ValueError(f"{self.code}: a field stands in single braces")
        if private := sorted(f for f in self.fields if looks_private(f)):
            raise ValueError(f"{self.code}: {private} may not be put in a message")

    @property
    def key(self) -> str:
        """One shipped text for each message and channel."""
        return f"{self.code}:{self.channel}"

    @property
    def fields(self) -> frozenset[str]:
        """The fields the text puts in; each is one of the message's."""
        return frozenset(_FIELD.findall(f"{self.subject}\n{self.body}"))


__all__ = ["MESSAGE_TEXTS_POINT", "MessageText"]
