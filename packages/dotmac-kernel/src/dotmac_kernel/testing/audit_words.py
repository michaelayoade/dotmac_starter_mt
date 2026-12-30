"""Which audit codes the change history would show as they are.

For a module's or an app's own test::

    assert not unnamed_audit_actions(PLATFORM_PAGES.modules)
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from dotmac_kernel.wording import AUDIT_WORD

if TYPE_CHECKING:
    from dotmac_kernel.modules import AnyManifest

__all__ = ["unnamed_audit_actions"]


def unnamed_audit_actions(manifests: Iterable[AnyManifest]) -> list[str]:
    """``<module>: <action>`` for each declared action its module has no word for."""
    unnamed = []
    for manifest in manifests:
        named = {word.message_id for word in getattr(manifest, "words", ())}
        unnamed += [
            f"{manifest.name}: {action}"
            for action in manifest.audit_actions
            if f"{AUDIT_WORD}{action.lower()}" not in named
        ]
    return unnamed
