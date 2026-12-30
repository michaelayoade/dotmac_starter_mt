"""An app composing only the document module needs no call of its own."""

from __future__ import annotations

import os
import subprocess
import sys

# A new process: the settings registry is process-wide, and another test must not
# be what registered these.
_APP = """
from dotmac_document_rendering.manifest import module
from dotmac_kernel.api_documentation import api_documentation_policy
from dotmac_kernel.app_factory import create_app
from dotmac_kernel.assembly import ProductAssemblySpec
from dotmac_kernel.settings_resolver import all_specs

app = create_app(
    ProductAssemblySpec(
        api_documentation=api_documentation_policy("development"),
        name="documents-only",
        modules=[module],
        web_enabled=False,
    )
)
page = {p.code: p for p in app.state.settings_page_registry.pages()}[
    "document_rendering.pdf"
]
registered = {
    spec.key for spec in all_specs() if str(spec.domain) == "document_rendering"
}
assert registered == {field.key for field in page.fields}
print("STARTED", len(registered))
"""


def test_an_app_composing_only_the_module_starts_with_its_settings_page() -> None:
    done = subprocess.run(  # noqa: S603 - this interpreter, fixed source
        [sys.executable, "-c", _APP],
        capture_output=True,
        text=True,
        env=os.environ | {"ENVIRONMENT": "test"},
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    assert done.stdout.split()[-2:] == ["STARTED", "11"]
