"""Every declared action can be pressed by at least one role of the shipped
pack, with all its rights together. Written new, not run. It fails while an
action is split between roles: each needs a decision, none is excepted here.
"""

from __future__ import annotations

from dotmac_kernel.role_pack import unpressable
from dotmac_staff_workspace.packs import standard_pack

import app.example.main  # noqa: F401  (composes the application)


def test_no_declared_action_is_split_between_roles() -> None:
    assert unpressable(standard_pack()) == ()
