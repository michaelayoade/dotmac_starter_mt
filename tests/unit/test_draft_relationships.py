"""A relationship's migration step asks for the other module's step."""

from dotmac_kernel.migrations.draft import _Requires

from alembic.autogenerate import render_python_code
from alembic.operations import ops


def test_the_line_is_drafted_with_its_import() -> None:
    upgrade = ops.UpgradeOps([_Requires(("a.v1",))])
    code = render_python_code(upgrade)
    assert "require_prerequisites(op.get_bind(), ('a.v1',))" in code
