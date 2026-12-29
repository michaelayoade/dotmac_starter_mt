"""A module's word sets keep their own `<code>.words` row."""

from __future__ import annotations

import pytest
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import WordingError, WordingRegistry

NAME = LocalizedText("older.module_name", "Older")
OWN = LocalizedText("newer.module_name", "Newer")


def _module(code: str, **fields: object) -> ModuleManifest:
    return ModuleManifest(code=code, version="1", **fields)


def test_a_word_listed_in_a_set_belongs_to_the_set_only() -> None:
    registry = WordingRegistry.from_manifests(
        [_module("newer", words=(OWN, NAME), word_sets=(("older", (NAME,)),))]
    )
    assert registry.modules() == {"newer", "older"}
    assert registry.word_ids("older") == {"older.module_name"}
    assert registry.word_ids("newer") == {"newer.module_name"}


@pytest.mark.parametrize("code", ["newer", "other", "app"])
def test_a_set_may_not_take_a_module_or_app_code(code: str) -> None:
    with pytest.raises(WordingError, match="two owners"):
        WordingRegistry.from_manifests(
            [_module("newer", word_sets=((code, (NAME,)),)), _module("other")]
        )


def test_another_module_may_not_declare_a_sets_word() -> None:
    with pytest.raises(WordingError, match="declared by both"):
        WordingRegistry.from_manifests(
            [
                _module("newer", word_sets=(("older", (NAME,)),)),
                _module("other", words=(NAME,)),
            ]
        )
