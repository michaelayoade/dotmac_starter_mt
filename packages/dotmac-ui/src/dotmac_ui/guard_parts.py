# ruff: noqa: E501
"""Leaving a page with unsaved changes: a small opt-in for forms.

No template and no words: the browser shows its own wording. A form opts in by
carrying ``data-unsaved-guard``; ``unsaved-guard.js`` then asks the browser to
confirm before the page is left while a field differs from what the page loaded.
Submitting the form (its own save) never asks. Password and hidden fields, and
anything marked ``data-unsaved-ignore``, are not compared, so a rotated token
never makes a form look edited. Nothing is stored: not in the browser, not
anywhere (typed work is protected only while the page is open).

It also raises ``dotmac:unsaved`` on the document ({detail: {form, dirty}}) so a
later expiry notice can say whether typed work is waiting.
"""

from __future__ import annotations

from typing import Final

GUARD_ATTRIBUTE: Final[str] = "data-unsaved-guard"
IGNORE_ATTRIBUTE: Final[str] = "data-unsaved-ignore"
EVENT_NAME: Final[str] = "dotmac:unsaved"

__all__ = ["GUARD_ATTRIBUTE", "IGNORE_ATTRIBUTE", "EVENT_NAME", "REGISTRATION"]

REGISTRATION: Final[str] = """\
manifest : DONE, the build lists static/dotmac-ui/js/unsaved-guard.js
host     : <script src=".../dotmac-ui/js/unsaved-guard.js" defer> on pages with forms
form     : add data-unsaved-guard to the <form> (a form macro may expose it as an argument);
           data-unsaved-ignore on any field that must not count
"""
