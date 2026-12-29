"""The approvals screens' declarations and their one version. Unrun until the
test phase."""

from __future__ import annotations

import pytest
from dotmac_approvals import ApprovalError, module
from dotmac_approvals.authority import said_amount, typed_amount
from dotmac_approvals.lists import ITEM_LIST, VOTES, _can_decide, _version
from dotmac_approvals.manifest import module_without_screens
from dotmac_kernel.contributions import ContributionRegistry
from dotmac_kernel.lists import ACTION_WORDS, ActionKind, validate_lists
from dotmac_kernel.modules import ModuleRegistry
from dotmac_kernel.permissions import PermissionCatalogue
from dotmac_kernel.records import validate_records
from dotmac_kernel.wording import WordingRegistry


def test_the_declarations_are_coherent() -> None:
    ModuleRegistry([module])
    ContributionRegistry([module])
    rights = PermissionCatalogue.from_manifests([module])
    words = WordingRegistry.from_manifests(
        [module], assembly_words=list(ACTION_WORDS.values())
    )
    lists = validate_lists(
        [module], permissions=rights, catalogues=words.catalogue_map()
    )
    validate_records(
        [module],
        lists=lists,
        permissions=rights,
        catalogues=words.catalogue_map(),
    )


@pytest.mark.parametrize("code", ["approve", "send_back", "reject"])
def test_a_vote_is_a_versioned_confirmed_change_only_while_it_waits(code) -> None:
    action = ITEM_LIST.action(code)
    assert action.how is ActionKind.CHANGE
    assert action.confirm is not None
    assert not action.bulk
    assert not action.applies({"waiting_kind": ""})
    assert not action.applies({"waiting_kind": "task"})
    assert _can_decide({"waiting_kind": "approval"})
    assert action in VOTES


def test_refusing_and_sending_back_need_words_and_approving_need_not() -> None:
    needed = {
        action.code: {f.name: f.required for f in action.fields}["note"]
        for action in VOTES
    }
    assert needed == {"approve": False, "send_back": True, "reject": True}


def test_the_version_changes_with_the_step_the_content_and_the_state() -> None:
    seen = _version(1, "sha256:a", "open")
    assert seen.split("|") == ["1", "sha256:a", "open"]
    for other in (
        _version(2, "sha256:a", "open"),
        _version(1, "sha256:b", "open"),
        _version(1, "sha256:a", "rejected"),
    ):
        assert other != seen


def test_the_platform_only_form_has_no_pages() -> None:
    assert not module_without_screens.web_surfaces
    assert not module_without_screens.lists
    assert module_without_screens.tables == module.tables


@pytest.mark.parametrize("code", ["complete", "cancel"])
def test_an_owner_step_is_offered_only_where_the_row_allows_it(code) -> None:
    action = ITEM_LIST.action(code)
    key = "can_complete" if code == "complete" else "can_cancel"
    assert not action.applies({key: False})
    assert action.applies({key: True})


def test_a_typed_limit_is_refused_rather_than_rounded() -> None:
    assert said_amount(typed_amount("1000", "NGN")) == "1000.00 NGN"
    for text, code in (
        ("1.005", "NGN"),
        ("1.5", "JPY"),
        ("ten", "NGN"),
        ("10", "N1"),
        ("10", "QQQ"),
        ("-1", "NGN"),
    ):
        with pytest.raises(ApprovalError):
            typed_amount(text, code)
