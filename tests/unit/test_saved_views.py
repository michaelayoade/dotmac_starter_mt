"""A saved view is a name, a query and a role; only who manages lists shares."""

from uuid import uuid4

import pytest
from dotmac_kernel.wording import WordingError, save_views
from dotmac_staff_workspace import saved_views


def test_sharing_needs_the_right_to_manage_lists() -> None:
    with pytest.raises(ValueError, match="manage lists"):
        saved_views.change(
            None,  # type: ignore[arg-type] - refused before it is read
            uuid4(),
            uuid4(),
            "x.list",
            name="Mine",
            query="",
            role="agent",
            remove=False,
            manages=False,
        )


def test_a_view_is_short_texts_and_nothing_else() -> None:
    with pytest.raises(WordingError):
        save_views(
            None,  # type: ignore[arg-type]
            "x.list",
            [{"name": "a", "query": "", "role": "", "other": "b"}],
            tenant_id=uuid4(),
            person_id=None,
        )
