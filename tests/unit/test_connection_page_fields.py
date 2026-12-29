"""What the connection page can ask for, and which connectors can be found.
Not run."""

from __future__ import annotations

from dotmac_integration.connections import _listed, _words

_RULE = {
    "type": "array",
    "minItems": 1,
    "maxItems": 3,
    "uniqueItems": True,
    "items": {"type": "string", "pattern": "^[a-z]+$"},
}


def test_a_list_of_words_is_a_field_one_per_line() -> None:
    assert _words(_RULE)
    assert not _words({"type": "object"})
    assert _listed("one\ntwo, three\n", _RULE) == ["one", "two", "three"]


def test_a_list_the_connector_refuses_is_not_saved() -> None:
    assert _listed("", _RULE) is None
    assert _listed("one\none", _RULE) is None
    assert _listed("1", _RULE) is None
