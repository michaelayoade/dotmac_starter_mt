"""A kind may have a create form and no change form. Not yet run."""

from __future__ import annotations

import inspect

import pytest
from dotmac_kernel.doctype_resource import resource


def test_no_change_form_may_be_said() -> None:
    assert inspect.signature(resource).parameters["changes"].default is True


def test_an_own_change_with_no_change_form_is_refused() -> None:
    with pytest.raises(ValueError, match="changes=False"):
        resource(object, change=lambda *_: None, changes=False)  # type: ignore[arg-type]
