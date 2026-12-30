"""Why a change ended as it did, as the sentence a person reads."""

from __future__ import annotations

from typing import Final

_SENTENCES: Final = {
    "wish_changed": "The wish changed before this was sent",
    "answer_lost": "No answer came back: it may or may not have been written",
    "with_its_pair": "The other half of the pair was not carried out",
    "group_stopped": "The group change was stopped",
    "device_released": "The device was taken back",
    "server_gone": "A person said the sign-in server is gone",
    "server_new": "A person said the sign-in server is new",
    "replaced_after_handover": (
        "It was handed over; the sign-in server was replaced before an answer "
        "came: it may have been carried out"
    ),
}


def said(code: str) -> str:
    """The sentence for a code of ours; a connector's own word is left as said."""
    return _SENTENCES.get(code, code)[:120]


#: A change that may have been written; the bare word is what older ones hold.
LOST: Final = (said("answer_lost"), "answer_lost")
