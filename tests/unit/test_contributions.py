"""One module adds to another's list, and listens to its events."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from types import SimpleNamespace

import pytest
from dotmac_kernel import contributions
from dotmac_kernel.contributions import (
    Contribution,
    ContributionError,
    EventHandlerSpec,
    ExtensionPoint,
    active_contributions,
    install_contributions,
)
from dotmac_kernel.messaging import relay_process
from dotmac_kernel.messaging.handlers import (
    EVENT_HANDLERS_PROVIDER_KEY,
    EventHandler,
    EventHandlerRegistry,
)
from dotmac_kernel.modules import ModuleManifest, ModuleRegistry, ModuleRegistryError

HANDLER = "tests.unit.handler_probe:consume"
EVENT = "lower.done.v1"


@dataclass(frozen=True)
class Kind:
    code: str


@pytest.fixture(autouse=True)
def _nothing_installed(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(contributions, "_active", None)
    yield


def _module(code: str, **kwargs: object) -> ModuleManifest:
    return ModuleManifest(code=code, version="1.0.0", **kwargs)  # type: ignore[arg-type]


def _lower(**kwargs: object) -> ModuleManifest:
    kwargs.setdefault("extension_points", (ExtensionPoint("lower.kinds", Kind),))
    return _module("lower", outbox_event_types=(EVENT,), **kwargs)


def _upper(*entries: object, code: str = "upper", **kwargs: object) -> ModuleManifest:
    kwargs.setdefault("dependencies", ("lower",))
    return _module(
        code,
        contributions=tuple(Contribution("lower.kinds", e) for e in entries),
        job_package="tests",
        **kwargs,
    )


def test_the_owner_reads_what_enabled_modules_contributed() -> None:
    seen: list[tuple[object, ...]] = []
    point = ExtensionPoint("lower.kinds", Kind, on_install=seen.append)
    registry = ModuleRegistry(
        [
            _lower(extension_points=(point,)),
            _upper(Kind("b")),
            _upper(Kind("a"), code="other", core=False),
        ]
    ).contributions
    assert registry.entries("lower.kinds") == (Kind("a"), Kind("b"))
    with pytest.raises(ContributionError, match="installed"):
        active_contributions("lower.kinds")
    install_contributions(registry, disabled={"other"})
    assert active_contributions("lower.kinds") == (Kind("b"),)
    assert seen == [(Kind("b"),)]
    with pytest.raises(ContributionError, match="declares"):
        active_contributions("lower.absent")


@pytest.mark.parametrize(
    ("modules", "message"),
    [
        ([_upper(Kind("a"), dependencies=())], "which no installed module declares"),
        ([_lower(), _upper(Kind("a"), dependencies=())], "does not depend"),
        ([_lower(), _upper("a")], "takes Kind, got str"),
        ([_lower(), _upper(Kind(""))], "has no 'code'"),
        ([_lower(), _upper(Kind("a"), Kind("a"))], "contributed by both"),
        (
            [_lower(), _upper(Kind("a")), _upper(Kind("a"), code="other")],
            "contributed by both",
        ),
        (
            [_module("thief", extension_points=(ExtensionPoint("lower.kinds", Kind),))],
            "under its own code",
        ),
        (
            [
                _lower(
                    extension_points=(
                        ExtensionPoint("lower.kinds", Kind),
                        ExtensionPoint("lower.kinds", Kind),
                    )
                )
            ],
            "declared twice",
        ),
    ],
)
def test_composition_refuses(modules: list[ModuleManifest], message: str) -> None:
    with pytest.raises(ModuleRegistryError, match=message):
        ModuleRegistry(modules)


def _listener(**kwargs: object) -> EventHandlerSpec:
    values: dict[str, object] = {
        "event_type": EVENT,
        "name": "upper.notify",
        "handler": HANDLER,
    }
    values.update(kwargs)
    return EventHandlerSpec(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("upper", "message"),
    [
        ({"dependencies": ()}, "does not depend"),
        ({"spec": {"event_type": "nobody.done.v1"}}, "no installed module declares"),
        ({"spec": {"name": "notify"}}, "under the module's code"),
        ({"spec": {"handler": "tests.unit.handler_probe:wrong"}}, "must accept"),
        ({"spec": {"handler": "tests.unit.handler_probe:absent"}}, "does not resolve"),
        ({"spec": {"handler": "json:loads"}}, "lives in"),
    ],
)
def test_a_bad_event_handler_is_refused(upper: dict, message: str) -> None:
    kwargs = dict(upper)
    spec = _listener(**kwargs.pop("spec", {}))
    with pytest.raises(ModuleRegistryError, match=message):
        ModuleRegistry([_lower(), _upper(event_handlers=(spec,), **kwargs)])


def test_the_relay_merges_module_handlers_with_the_applications() -> None:
    registry = ModuleRegistry([_lower(), _upper(event_handlers=(_listener(),))])
    own = EventHandlerRegistry()
    own.register("app.thing.v1", EventHandler("app.h", lambda e, d: None))
    spec = SimpleNamespace(providers={EVENT_HANDLERS_PROVIDER_KEY: own})
    merged = relay_process.handlers_of(spec, registry.event_handlers())
    assert merged.event_types == ("app.thing.v1", EVENT)
    assert [h.name for h in merged.handlers_for(EVENT)] == ["upper.notify"]
    assert own.event_types == ("app.thing.v1",)
    alone = relay_process.handlers_of(
        SimpleNamespace(providers={}), registry.event_handlers()
    )
    assert alone.event_types == (EVENT,)


def test_a_relay_with_no_handler_at_all_refuses() -> None:
    with pytest.raises(relay_process.RelayStartupError, match="no event handler"):
        relay_process.handlers_of(SimpleNamespace(providers={}))


def test_a_disabled_modules_handlers_are_not_run() -> None:
    registry = ModuleRegistry(
        [_lower(), _upper(event_handlers=(_listener(),), core=False)]
    )
    assert registry.event_handlers(disabled={"upper"}) == ()


def test_create_app_installs_what_enabled_modules_contribute() -> None:
    from dotmac_kernel.api_documentation import api_documentation_policy
    from dotmac_kernel.app_factory import create_app
    from dotmac_kernel.assembly import ProductAssemblySpec

    create_app(
        ProductAssemblySpec(
            name="contribution-probe",
            api_documentation=api_documentation_policy("development"),
            modules=[
                _lower(),
                _upper(Kind("a")),
                _upper(Kind("b"), code="off", core=False, enabled_by_default=False),
            ],
        )
    )
    assert active_contributions("lower.kinds") == (Kind("a"),)


def test_a_point_of_a_switched_off_module_is_not_asked() -> None:
    """D-2021: Imports switched off must not be asked for its host."""

    def needs_one(found: tuple[object, ...]) -> None:
        raise ContributionError("needs a host")

    point = ExtensionPoint("lower.kinds", Kind, on_install=needs_one)
    registry = ModuleRegistry([_lower(extension_points=(point,))]).contributions
    install_contributions(registry, disabled={"lower"})  # the start goes on
    with pytest.raises(ContributionError, match="needs a host"):
        install_contributions(registry, disabled=set())  # on again: asked


def test_settings_are_declared_for_a_switched_off_modules_entry_too() -> None:
    """The settings page of a switched-off module still names them."""
    seen: list[tuple[object, ...]] = []
    point = ExtensionPoint(
        "lower.kinds", Kind, on_install=seen.append, installed_too=True
    )
    registry = ModuleRegistry(
        [_lower(extension_points=(point,)), _upper(Kind("a"), core=False)]
    ).contributions
    install_contributions(registry, disabled={"upper"})
    assert seen == [(Kind("a"),)]
    assert active_contributions("lower.kinds") == ()  # it takes no part
