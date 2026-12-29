"""The posting contract: a released role never changes, the words of a total
are one list, and the package drags nothing behind it. Written, not run."""

from __future__ import annotations

import ast
import copy
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import dotmac_posting_contracts as contracts
import pytest
from dotmac_accounting.models import NOT_CONTENT
from dotmac_accounting.posting_catalogue import RoleCatalogue
from dotmac_billing import daily_total_feed
from dotmac_billing.daily_total import DailyTotalRefused, _store
from dotmac_posting_contracts import billing
from dotmac_posting_contracts.catalogue import CatalogueData, RoleData
from dotmac_posting_contracts.released import changed

_WORDS = contracts.DAILY_TOTAL_WORDS


def _changed(data: CatalogueData, since: dict | None = None) -> list[str]:
    return changed(data, since or dict(billing.SINCE), billing.RELEASED)


def _role(data: CatalogueData, name: str) -> RoleData:
    (found,) = (role for role in data["roles"] if role["role"] == name)
    return found


def test_what_is_published_is_what_was_released() -> None:
    assert _changed(billing.catalogue_data()) == []
    for owner, data in contracts.CATALOGUES.items():
        assert RoleCatalogue.from_data(data()).owner == owner


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: _role(d, "cash").update({"mapping_keys": ["destination"]}),
        lambda d: _role(d, "revenue").update({"required_keys": ["revenue_class"]}),
        lambda d: _role(d, "asset_sale").update({"allowed_classes": ["ASSET"]}),
        lambda d: _role(d, "cash").update({"wildcard_allowed": False}),
        lambda d: _role(d, "output_tax_settled").update({"tax_phase": None}),
        lambda d: d["roles"].remove(_role(d, "passed_on")),
        lambda d: d.update(owner="other"),
    ],
)
def test_a_changed_released_role_is_refused(mutate) -> None:
    data = copy.deepcopy(billing.catalogue_data())
    mutate(data)
    assert _changed(data)


def test_the_sentence_may_be_corrected() -> None:
    data = copy.deepcopy(billing.catalogue_data())
    _role(data, "cash")["meaning"] = "said better"
    assert _changed(data) == []


def test_a_new_role_needs_a_new_released_version() -> None:
    data = copy.deepcopy(billing.catalogue_data())
    data["roles"].append({**_role(data, "receivable"), "role": "deposit"})
    assert _changed(data, {**billing.SINCE, "deposit": "2"})  # slipped into 2
    data["version"] = "4"
    since = {**billing.SINCE, "deposit": "4"}
    assert _changed(data, since) == ["version 4 has no released fingerprint"]
    with pytest.raises(KeyError):  # a role without a version is never left out
        _changed(data)


def test_the_feed_offers_the_words_of_the_contract() -> None:
    assert daily_total_feed._FIELDS == frozenset(_WORDS)


def test_the_words_marked_as_no_content_are_the_ones_accounting_leaves_out() -> None:
    assert {word for word, content in _WORDS.items() if not content} == set(NOT_CONTENT)
    # said by name here too, so that the two lists can't be changed as one (D-2295)
    assert NOT_CONTENT == ("checksum", "may_post_later")


def test_a_total_with_a_word_the_contract_lacks_is_not_stored() -> None:
    db = SimpleNamespace(scalar=lambda *_: None)
    with pytest.raises(DailyTotalRefused) as refused:
        _store(
            db, None, "billing", date(2026, 12, 1), "XTS", "", [], [], {"new": 1}, None
        )
    assert refused.value.code == "unknown_word"


def test_the_package_imports_nothing_of_the_kernel_an_app_or_a_module() -> None:
    root = Path(contracts.__file__).parent
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for name in names:
                top = name.split(".")[0]
                assert top != "app", path
                assert not top.startswith("dotmac_") or top == root.name, path
