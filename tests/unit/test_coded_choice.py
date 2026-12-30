"""A coded link's choice: only declared, only after a code."""

from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel import access_links
from dotmac_kernel.web_surfaces import LocalizedText

_WORDS = LocalizedText("x.y", "Y")


def _purpose(act: access_links.LinkAct, **more: Any) -> access_links.LinkPurpose:
    given: dict[str, Any] = {
        "code": "made_up.choose",
        "title": _WORDS,
        "right": "made_up.send",
        "kind": "made_up.lead",
        "fields": ("name",),
        "show": lambda db, t, r: {},
        "address_of": lambda db, t, r: None,
        "act": act,
    }
    given["always_open"] = True
    return access_links.LinkPurpose(**{**given, **more})


def test_a_choice_needs_its_offer_and_a_code() -> None:
    field = (("plan", _WORDS, "choice"),)
    with pytest.raises(access_links.LinkError):
        _purpose(access_links.LinkAct(_WORDS, lambda *a: None, field))  # type: ignore[arg-type]
    act = access_links.LinkAct(
        _WORDS,
        lambda *a: None,  # type: ignore[arg-type]
        field,
        choices={"plan": lambda db, t, r: [("a", "A")]},
    )
    with pytest.raises(access_links.LinkError):
        _purpose(act, code_asked=False, address_of=None)
    _purpose(act)


def test_the_ground_covers_nothing_outside_a_running_visit() -> None:
    class _Db:
        def scalar(self, query: object) -> None:
            return None

    with pytest.raises(access_links.ForbiddenError):
        access_links.GROUND_PROOF.check(
            _Db(),
            tenant_id=uuid4(),
            run_id=uuid4(),
            command="made_up.lead.choose",
            subject_id="1",
            content_digest="",
            refused="",
            acted_by=None,
            act_key="k",
        )
