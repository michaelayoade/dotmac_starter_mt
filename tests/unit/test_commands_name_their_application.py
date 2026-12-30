"""A server command says which application it is by the web start's own rule,
before its first statement (D-2540)."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace

import pytest
from dotmac_durable_timers import installed
from dotmac_kernel import session_runtime
from dotmac_kernel.api_documentation import api_documentation_policy
from dotmac_kernel.app_factory import create_app
from dotmac_kernel.assembly import ProductAssemblySpec
from dotmac_kernel.audit import UnattributedAuditEventError, resolve_event_attribution
from dotmac_kernel.audit_actions import (
    AuditActionRegistry,
    UndeclaredAuditActionError,
    active_audit_actions,
    install_audit_actions,
)
from dotmac_kernel.config import settings
from dotmac_kernel.one_time_links import RESET_MINUTES
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    active_permissions,
    install_permissions,
)
from dotmac_kernel.session_runtime import DatabaseRuntime
from dotmac_kernel.settings_resolver import active_setting_defaults
from dotmac_kernel.source_applications import (
    HostApplicationNotInstalledError,
    active_source_applications,
    clear_host_application,
    declare_command_application,
    host_application_or_none,
)
from dotmac_staff_workspace.manifest import module
from dotmac_staff_workspace.signin import first_administrator, server_commands

from app.staff.assembly import assembly as staff

_ASSEMBLY = "app.staff.assembly:assembly"
_MAKE = [
    "made-up",
    "--organisation-name=Made-up Company",
    "--email=ada@example.com",
    "--first-name=Ada",
    "--last-name=Admin",
    f"--assembly={_ASSEMBLY}",
]
_LINK = ["made-up", "password-link", "--email=ada@example.com"]

_MINUTES = f"{RESET_MINUTES.domain.value}/{RESET_MINUTES.key}"
#: An application with a database and a default of its own; nothing connects.
OWN = replace(
    staff,
    name="made_up_own",
    database_runtime=DatabaseRuntime.from_urls(
        database_url="postgresql+psycopg://nobody@127.0.0.1:1/none"
    ),
    setting_defaults={_MINUTES: 25},
)
#: One without the staff sign-in.
BARE = ProductAssemblySpec(name="made_up_bare", modules=())
#: One whose modules do not hold together.
LOOSE = ProductAssemblySpec(name="made_up_loose", modules=(module, module))


class _Asked(Exception):
    """The command came as far as asking for its database."""


@pytest.fixture(autouse=True)
def _a_new_process(
    kept_catalogues: None, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """Nothing said yet, and a database that only tells it was asked for."""

    def asked() -> None:
        raise _Asked

    monkeypatch.setattr(settings, "source_application", "")
    monkeypatch.setattr(settings, "accepted_source_applications", "")
    for command in (first_administrator, server_commands):
        monkeypatch.setattr(command, "resolve_database_runtime", asked)
    clear_host_application()
    with pytest.raises(UnattributedAuditEventError):
        resolve_event_attribution(None)
    yield


@pytest.mark.parametrize(
    ("main", "arguments"),
    [
        (first_administrator.main, _MAKE),
        (server_commands.main, [*_LINK, f"--assembly={_ASSEMBLY}"]),
    ],
)
@pytest.mark.parametrize(
    ("configured", "said"), [("", "dotmac_staff"), ("made_up_erp", "made_up_erp")]
)
def test_the_name_is_said_before_the_database_is_asked(
    main: Callable[[Sequence[str]], int],
    arguments: list[str],
    configured: str,
    said: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "source_application", configured)
    with pytest.raises(_Asked):
        main(arguments)
    assert resolve_event_attribution(None) == said


def test_the_configured_name_needs_no_composition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "source_application", "made_up_erp")
    with pytest.raises(_Asked):
        server_commands.main([*_LINK, "--assembly=no_such_app.assembly:assembly"])
    assert host_application_or_none() == "made_up_erp"


@pytest.mark.parametrize("named", [[], ["--assembly=no_such_app.assembly:assembly"]])
def test_without_a_name_the_command_is_refused(
    named: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert server_commands.main([*_LINK, *named]) == 2
    assert "SOURCE_APPLICATION" in capsys.readouterr().err
    assert host_application_or_none() is None


def test_what_is_no_composition_is_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert first_administrator.main([*_MAKE[:-1], "--assembly=json:dumps"]) == 2
    assert "composition" in capsys.readouterr().err


def test_a_bad_configured_name_is_refused_and_not_repeated(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(settings, "source_application", "Not A Name")
    assert first_administrator.main(_MAKE) == 2
    said = capsys.readouterr().err
    assert "SOURCE_APPLICATION" in said
    assert "Not A Name" not in said


@pytest.mark.parametrize(
    ("configured", "said"),
    [("", "made_up_company"), ("made_up_erp", "made_up_erp")],
)
def test_the_web_start_and_a_command_say_the_same(
    configured: str, said: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "source_application", configured)
    monkeypatch.setattr(settings, "accepted_source_applications", "dotmac_sub")
    create_app(
        ProductAssemblySpec(
            api_documentation=api_documentation_policy("development"),
            name="Made-up Company",
            modules=(),
        )
    )
    of_the_web = (host_application_or_none(), active_source_applications().codes())
    clear_host_application()
    assert declare_command_application("Made-up Company") == said
    assert of_the_web == (said, frozenset({said, "dotmac_sub"}))
    assert active_source_applications().codes() == of_the_web[1]


def test_a_name_that_makes_no_code_is_not_replaced() -> None:
    with pytest.raises(HostApplicationNotInstalledError, match="--assembly"):
        declare_command_application("7")


@pytest.mark.parametrize(
    ("main", "arguments"),
    [(first_administrator.main, _MAKE[:-1]), (server_commands.main, _LINK)],
)
def test_a_command_works_with_what_its_application_says(
    main: Callable[[Sequence[str]], int],
    arguments: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(session_runtime, "_binding", None)
    # building the reference application installed its words: none are here now
    install_audit_actions(AuditActionRegistry.from_manifests(()))
    install_permissions(PermissionCatalogue.from_manifests(()))
    with pytest.raises(UndeclaredAuditActionError):
        active_audit_actions().require(module.audit_actions[0])
    assert not active_permissions().start_codes("admin")
    with pytest.raises(_Asked):
        main([*arguments, f"--assembly={__name__}:OWN"])
    assert resolve_event_attribution(None) == "made_up_own"
    assert session_runtime.resolve_database_runtime() is OWN.database_runtime
    assert active_setting_defaults()[_MINUTES] == 25
    for action in module.audit_actions:
        active_audit_actions().require(action)
    assert active_permissions().start_codes("admin")


def test_an_application_without_staff_gets_no_administrator(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert first_administrator.main([*_MAKE[:-1], f"--assembly={__name__}:BARE"]) == 2
    assert "no staff sign-in" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("configured", "said"), [("", "made_up"), ("made_up_erp", "made_up_erp")]
)
def test_the_job_runner_takes_the_same_name(
    configured: str, said: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[str] = []
    monkeypatch.setattr(settings, "source_application", configured)
    monkeypatch.setattr(installed, "dsn_arguments", lambda environ: [])
    monkeypatch.setattr(installed.run, "main", lambda argv: given.extend(argv) or 0)
    assert installed.main("made_up.assembly:assembly", "made_up", ["--once"]) == 0
    assert given[given.index("--source-application") + 1] == said


@pytest.mark.parametrize("main", [first_administrator.main, server_commands.main])
def test_a_composition_that_does_not_hold_together_is_said(
    main: Callable[[Sequence[str]], int], capsys: pytest.CaptureFixture[str]
) -> None:
    """D-2565: it ended in a traceback."""
    first = main is first_administrator.main
    arguments = _MAKE[:-1] if first else _LINK
    assert main([*arguments, f"--assembly={__name__}:LOOSE"]) == 2
    said = capsys.readouterr().err
    assert "does not hold together: DuplicateModuleError" in said
    assert "staff_workspace" in said
    # the way round is said where there is one
    assert ("SOURCE_APPLICATION set" in said) is not first


@pytest.mark.parametrize("unread", [False, True])
def test_a_database_of_another_application(
    unread: bool,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """D-2564: the first administrator is refused, the way back in goes on and
    warns. What is asked of the database: test_first_administrator_pg."""

    def asked(*given: object) -> None:
        raise _Asked

    def begin() -> object:
        if unread:
            raise OSError("db.internal.example: made-up words of the driver")
        return nullcontext()

    runtime = SimpleNamespace(
        engine=SimpleNamespace(dialect=SimpleNamespace(name="postgresql"), begin=begin),
        platform_session=asked,
        tenant_session_by_slug=asked,
    )
    for command in (first_administrator, server_commands):
        monkeypatch.setattr(command, "resolve_database_runtime", lambda: runtime)
    monkeypatch.setattr(
        server_commands,
        "composition_refusal",
        lambda connection, manifests: "never upgraded with: made_up_module",
    )
    why = "cannot be read (OSError)" if unread else "made_up_module"

    assert first_administrator.main(_MAKE) == 2
    refused = capsys.readouterr().err
    with pytest.raises(_Asked):
        server_commands.main([*_LINK, f"--assembly={_ASSEMBLY}"])
    warned = capsys.readouterr().err

    assert refused.startswith("refused: ")
    assert warned.startswith("warning: ")
    for said in (refused, warned):
        assert "belong together" in said and why in said
        assert "db.internal.example" not in said
