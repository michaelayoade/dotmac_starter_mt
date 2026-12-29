"""The command's declaration: audited under an action its module declares."""

import pytest
from dotmac_staff_workspace.manifest import module
from dotmac_staff_workspace.signin.first_administrator import ACTION, main


def test_the_making_is_a_declared_audit_action() -> None:
    assert ACTION in module.audit_actions


def test_the_application_is_named(capsys: pytest.CaptureFixture[str]) -> None:
    """D-2355: no other application's rights by default."""
    with pytest.raises(SystemExit):
        main(
            [
                "first",
                "--organisation-name=First",
                "--email=one@example.com",
                "--first-name=One",
                "--last-name=Person",
            ]
        )
    assert "--assembly" in capsys.readouterr().err
