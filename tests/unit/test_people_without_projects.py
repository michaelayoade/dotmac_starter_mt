"""People composes and runs where projects is not installed. Not yet run."""

from __future__ import annotations

import subprocess
import sys

_LOOK = """
import sys
from dotmac_people.manifest import module
assert not [name for name in sys.modules if name.startswith("dotmac_projects")]
offered = {f.key for page in module.settings_pages for f in page.fields}
assert not offered & {"joining_list_template", "leaving_list_template"}
"""


def test_people_loads_no_projects_and_offers_no_list_setting() -> None:
    subprocess.run([sys.executable, "-c", _LOOK], check=True)  # noqa: S603


def test_the_lists_module_brings_its_own_settings() -> None:
    from dotmac_projects.checklists import module

    offered = {f.key for page in module.settings_pages for f in page.fields}
    assert offered == {"joining_list_template", "leaving_list_template"}
