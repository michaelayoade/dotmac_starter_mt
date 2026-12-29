"""A form opened to the public: who acts, what is refused, what nobody learns."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_forms.manifest import module
from dotmac_forms.openings import OPEN_RIGHT, actor_of
from dotmac_forms.service import agreed_to


def test_only_an_administrator_opens_a_form() -> None:
    right = next(p for p in module.permissions if p.code == OPEN_RIGHT)
    assert tuple(right.default_roles) == ("admin",)


def test_each_form_has_its_own_system_actor() -> None:
    one, two = uuid4(), uuid4()
    assert actor_of(one) == actor_of(one)
    assert actor_of(one) != actor_of(two)


def test_the_page_offers_no_upload() -> None:
    from dotmac_forms.public import _environment

    page = _environment().get_template("forms/public/form.html")
    text = page.render(
        csrf_token="t",
        state="asking",
        title="Made up",
        opening_id=uuid4(),
        key="k",
        sections=(),
        values={},
        consent="",
    )
    assert 'type="file"' not in text
    assert "_agree" not in text


def test_a_box_asks_each_channel_and_nothing_is_ticked() -> None:
    from dotmac_forms.public import _environment

    page = _environment().get_template("forms/public/form.html")
    text = page.render(
        csrf_token="t",
        state="asking",
        title="Made up",
        opening_id=uuid4(),
        key="k",
        sections=(),
        values={},
        consent="",
        boxes=[("sms", "By SMS: yes", False), ("whatsapp", "By WhatsApp: yes", False)],
    )
    assert 'name="_agree_sms"' in text and 'name="_agree_whatsapp"' in text
    assert "checked" not in text


@pytest.mark.parametrize(
    ("by", "kept", "expected"),
    [
        ("public:agreed", "", ("one_tick",)),
        ("public", "email,sms", ("email", "sms")),
        ("public", "", ()),
    ],
)
def test_what_was_agreed_is_read_in_one_place(
    by: str, kept: str, expected: tuple[str, ...]
) -> None:
    row = SimpleNamespace(submitted_by_ref=by, agreed_channels=kept)
    assert agreed_to(row) == expected  # type: ignore[arg-type]


def test_a_questions_words_never_take_a_name_the_page_sends() -> None:
    from dotmac_forms.making import _key

    for words in ("Submission key", "Campaign code", "Advert ref", "Page ref"):
        name = words.lower().replace(" ", "_")
        assert _key(words, set()) == f"{name}_2"
    assert _key("Your town", set()) == "your_town"
