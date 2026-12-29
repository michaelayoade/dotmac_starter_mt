"""The product-branch check finds only the names its caller gives it."""

from __future__ import annotations

from pathlib import Path

from dotmac_deployment_foundation.conformance import check_no_product_branch


def _module(tmp_path: Path) -> Path:
    path = tmp_path / "shared.py"
    path.write_text('def f(product):\n    return product == "orders"\n')
    return path


def test_a_branch_on_a_named_product_is_reported(tmp_path: Path) -> None:
    (problem,) = check_no_product_branch([_module(tmp_path)], {"orders"})
    assert "compares against product identity 'orders'" in problem


def test_another_name_is_not_a_product(tmp_path: Path) -> None:
    assert check_no_product_branch([_module(tmp_path)], {"billing"}) == []


def test_without_names_the_check_does_not_pass(tmp_path: Path) -> None:
    assert check_no_product_branch([_module(tmp_path)], ()) != []
