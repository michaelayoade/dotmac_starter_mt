"""Connections between modules come from the modules that are on."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import contributions
from dotmac_kernel.connections import switching_off, switching_on
from dotmac_kernel.contributions import (
    Absence,
    Check,
    Contribution,
    ContributionError,
    ContributionRegistry,
    EventHandlerSpec,
    ExtensionPoint,
    Follower,
    NothingInstalled,
    Partner,
    followers,
    install_contributions,
    link_on,
    partner,
)
from dotmac_kernel.jobs import (
    JobOutcome,
    JobSpec,
    TaskSpec,
    resolve_job_handler,
    resolve_task_handler,
)
from dotmac_kernel.messaging import handlers
from dotmac_kernel.messaging.handlers import (
    EventHandler,
    EventHandlerRegistry,
    HandlerTransport,
)
from dotmac_kernel.module_choice import ModuleSwitchedOff
from dotmac_kernel.modules import (
    LinkRef,
    ModuleManifest,
    ModuleRegistry,
    ModuleRegistryError,
)
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec
from dotmac_kernel.testing.stand_ins import stand_in
from pydantic import BaseModel

_HELD = (
    "_active",
    "_loaded",
    "_points",
    "_datasets",
    "_feeds",
    "_choices",
    "_grounds",
    "_followers",
    "_links",
    "_held_handlers",
)


@pytest.fixture(autouse=True)
def _restored() -> Iterator[None]:
    held = {name: getattr(contributions, name) for name in _HELD}
    held["_held_handlers"] = dict(held["_held_handlers"])
    yield
    for name, value in held.items():
        setattr(contributions, name, value)


def _module(code: str, **kwargs: object) -> ModuleManifest:
    return ModuleManifest(code=code, version="1.0.0", **kwargs)  # type: ignore[arg-type]


def _asker(absent: Absence = Absence.LEFT_OUT, **kwargs: object) -> ModuleManifest:
    point = ExtensionPoint("asker.fact", Partner, single=True, absent=absent, **kwargs)  # type: ignore[arg-type]
    return _module("asker", extension_points=(point,))


def _giver(code: str = "giver", target: object = "given") -> ModuleManifest:
    return _module(
        code,
        works_with=("asker",),
        contributions=(Contribution("asker.fact", Partner(code, target)),),
    )


def _install(*manifests: ModuleManifest, off: frozenset[str] = frozenset()) -> None:
    install_contributions(ContributionRegistry(manifests), off)


def test_a_switched_off_giver_gives_nothing_and_on_again_gives_it_back() -> None:
    asker, giver = _asker(), _giver()
    _install(asker, giver)
    assert partner("asker.fact") == "given"
    _install(asker, giver, off=frozenset({"giver"}))
    assert partner("asker.fact") is None
    _install(asker, giver)
    assert partner("asker.fact") == "given"


@pytest.mark.parametrize("there", [(), ("off",)])
def test_an_absence_that_decides_money_or_access_refuses(there: tuple) -> None:
    asker = _asker(Absence.REFUSED)
    if there:
        _install(asker, _giver(), off=frozenset({"giver"}))
    else:
        _install(asker)
    with pytest.raises(ModuleSwitchedOff):
        partner("asker.fact")


def test_two_givers_refuse_the_start() -> None:
    with pytest.raises(ContributionError, match="one giver"):
        ContributionRegistry((_asker(), _giver(), _giver("other")))


def test_nothing_installed_is_an_error_no_caller_reads_as_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(contributions, "_active", None)
    with pytest.raises(NothingInstalled):
        partner("asker.fact")
    assert not issubclass(NothingInstalled, ContributionError)


def test_a_single_point_says_what_absent_means() -> None:
    with pytest.raises(ContributionError, match="absent"):
        ExtensionPoint("asker.fact", Partner, single=True)


def _link(**kwargs: object) -> ModuleManifest:
    kwargs.setdefault("effects", ("none",))
    return _module("asker_giver", joins=("asker", "giver"), **kwargs)


def _linked() -> ContributionRegistry:
    link = _link(contributions=(Contribution("asker.fact", Partner("x", "linked")),))
    return ContributionRegistry((_asker(), _module("giver"), link))


@pytest.mark.parametrize("off", [{"asker"}, {"giver"}, {"asker", "giver"}])
def test_a_link_runs_only_with_all_its_modules(off: set[str]) -> None:
    registry = _linked()
    assert "asker_giver" in registry.loaded().codes
    assert registry.entries("asker.fact")
    assert "asker_giver" not in registry.loaded(off).codes
    assert registry.entries("asker.fact", off) == ()


def test_a_link_owned_but_not_all_listed_is_never_imported() -> None:
    ref = LinkRef("dotmac_asker.not_there:module", ("asker", "giver"))
    registry = ModuleRegistry((_module("asker", links=(ref,)),))
    assert registry.codes() == {"asker"}


@pytest.mark.parametrize(
    "said",
    [
        {"effects": ()},
        {"effects": ("moves_money",)},
        {"dependencies": ("asker",)},
        {"tables": ("t",)},
    ],
)
def test_a_link_with_an_effect_and_no_switch_or_its_own_choice_is_refused(
    said: dict,
) -> None:
    with pytest.raises(ModuleRegistryError):
        _link(**said)


def test_switching_on_lists_the_links_that_start() -> None:
    manifests = (_module("asker"), _module("giver"), _link())
    assert [code for code, _ in switching_on(manifests, {"giver"}, set())] == ["giver"]
    assert switching_on(manifests, {"giver"}, {"asker"}) == []


def test_a_switched_off_follower_is_not_called_and_on_again_is() -> None:
    heard: list[str] = []
    follows = (
        Follower("action", lambda *_: None),
        Follower("after_flush", lambda session, context: heard.append("flush")),
    )
    modules = (_module("asker"), _module("follower", followers=follows))
    _install(*modules)
    assert len(followers("action")) == 1 and len(followers("after_flush")) == 1
    _install(*modules, off=frozenset({"follower"}))
    assert followers("action") == () and followers("after_flush") == ()
    _install(*modules)
    contributions._after_flush(None, None)
    assert heard == ["flush"]


def test_a_signal_of_a_module_not_reached_is_refused() -> None:
    with pytest.raises(ModuleRegistryError):
        _module("follower", followers=(Follower("other.made", lambda: None),))


def test_a_required_point_with_no_running_giver_stops_the_start() -> None:
    asker, giver = _asker(required=True), _giver()
    _install(asker, giver)
    with pytest.raises(ContributionError, match="asker needs asker.fact"):
        _install(asker, giver, off=frozenset({"giver"}))
    _install(asker, giver, off=frozenset({"asker", "giver"}))
    assert ContributionRegistry((asker, giver)).unmet({"giver"}) == [
        ("asker", "asker.fact")
    ]


def test_switching_off_says_what_each_point_then_means() -> None:
    manifests = (_asker(Absence.STILL_ASKED), _giver())
    registry = ContributionRegistry(manifests)
    said = switching_off(registry, manifests, {"giver"}, {"giver"})
    assert "still asks giver" in said["giver"][0]


_SELLER = ModuleManifest(
    code="seller",
    version="1.0.0",
    job_package="tests",
    links=(LinkRef("tests.unit.core_link_probe:module", ("seller", "biller")),),
    signals=("seller.sold",),
)


def _sell(*modules: ModuleManifest, off: frozenset[str] = frozenset()) -> list[str]:
    """What one sale reaches, with these modules listed and ``off`` switched
    off."""
    from tests.unit.core_link_probe import BILLED

    install_contributions(ModuleRegistry(modules).contributions, off)
    BILLED.clear()
    for follow in followers("seller.sold"):
        follow("sale")
    return list(BILLED)


def test_a_loaded_links_follower_runs_only_while_both_modules_run() -> None:
    biller = _module("biller")
    assert _sell(_SELLER, biller) == ["sale"]
    for code in ("seller", "biller"):
        assert _sell(_SELLER, biller, off=frozenset({code})) == []
    assert _sell(_SELLER, biller) == ["sale"]


def test_with_one_module_missing_the_link_is_not_loaded() -> None:
    assert ModuleRegistry((_SELLER,)).codes() == {"seller"}
    assert _sell(_SELLER) == []


# ── a link's switch holds back what the link does ───────────────────────────

_SWITCH = SettingSpec(
    domain=SettingDomain("asker"),
    key="link_switch",
    value_type=SettingValueType("boolean"),
    default=False,
)


def _switched(monkeypatch: pytest.MonkeyPatch, answer: dict[str, object]) -> None:
    """The switch reads ``answer["on"]``; an exception there is unreadable."""

    def read(db: object, tenant_id: object, switch: object) -> bool:
        if isinstance(answer["on"], Exception):
            raise answer["on"]
        return bool(answer["on"])

    monkeypatch.setattr(contributions, "switch_on", read)


def _effect_link(**kwargs: object) -> ModuleManifest:
    return _link(effects=("sends_outside",), switch=_SWITCH, **kwargs)


@pytest.mark.parametrize("state", [False, RuntimeError("unreadable")])
def test_an_off_or_unreadable_switch_holds_a_follower_but_not_what_ends(
    monkeypatch: pytest.MonkeyPatch, state: object
) -> None:
    heard: list[str] = []
    link = _effect_link(
        followers=(
            Follower(
                "action",
                lambda ctx: heard.append("sends"),
                held_because="a made-up send",
            ),
            Follower("action", lambda ctx: heard.append("takes back"), even_off=True),
        )
    )
    answer: dict[str, object] = {"on": state}
    _switched(monkeypatch, answer)
    _install(_module("asker"), _module("giver"), link)
    ctx = SimpleNamespace(db=object(), tenant_id=uuid4())
    for follow in followers("action"):
        follow(ctx)
    assert heard == ["takes back"]
    assert link_on(ctx.db, ctx.tenant_id, "asker_giver") is False
    answer["on"] = True
    for follow in followers("action"):
        follow(ctx)
    assert heard == ["takes back", "sends", "takes back"]
    assert link_on(ctx.db, ctx.tenant_id, "asker_giver") is True


def test_link_on_is_no_without_all_its_modules() -> None:
    _install(_module("asker"), _module("giver"), _link(), off=frozenset({"giver"}))
    assert link_on(object(), uuid4(), "asker_giver") is False


def _run_job(given: object, scope: object, context: object) -> JobOutcome:
    return JobOutcome(detail="ran")


def test_a_links_job_is_held_back_while_off(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = JobSpec(
        code="send",
        handler=f"{__name__}:_run_job",
        plane="tenant",
        interval_seconds=3600,
        held_because="a made-up send",
    )
    link = _effect_link(jobs=(spec,))
    answer: dict[str, object] = {"on": False}
    _switched(monkeypatch, answer)
    handler = resolve_job_handler(link.jobs[0])
    context = SimpleNamespace(tenant_id=uuid4())
    assert handler(object(), None, context).detail.startswith("held back")
    answer["on"] = True
    assert handler(object(), None, context).detail == "ran"
    answer["on"] = RuntimeError("unreadable")
    with pytest.raises(RuntimeError):
        handler(object(), None, context)


def test_a_links_handler_is_marked_and_one_that_ends_is_not() -> None:
    _effect_link(
        event_handlers=(
            EventHandlerSpec(
                "asker.x.v1",
                "asker_giver.send",
                handler="a.b:c",
                held_because="a made-up send",
            ),
            EventHandlerSpec(
                "asker.y.v1", "asker_giver.stop", handler="a.b:d", even_off=True
            ),
        )
    )
    assert contributions.handler_switch("asker_giver.send") is _SWITCH
    assert contributions.handler_switch("asker_giver.stop") is None


def test_unreadable_places_are_refused_and_even_off_needs_no_switch() -> None:
    ends = Follower("action", print, even_off=True)
    _module("asker", followers=(ends,))
    _link(followers=(ends,))
    with pytest.raises(ModuleRegistryError, match="after_rollback"):
        _effect_link(followers=(Follower("after_rollback", print),))


@pytest.mark.parametrize("on", [False, True])
def test_the_relay_counts_a_held_back_event_as_done(
    monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    done: list[str] = []
    heard: list[str] = []
    contributions.hold_handler("asker_giver.send", _SWITCH)
    monkeypatch.setattr(handlers, "switch_on", lambda *_: on)
    monkeypatch.setattr(
        handlers, "_try_lock", stand_in(handlers._try_lock, lambda *_: True)
    )
    monkeypatch.setattr(
        HandlerTransport,
        "_record",
        lambda self, handler, event, db, operation: (
            operation(event, db),
            done.append(handler.name),
        ),
    )
    handler = EventHandler(
        name="asker_giver.send", handle=lambda event, db: heard.append("sends")
    )
    event = SimpleNamespace(tenant_id=uuid4())
    HandlerTransport(EventHandlerRegistry())._run(handler, event, object())  # type: ignore[arg-type]
    assert done == ["asker_giver.send"]
    assert heard == (["sends"] if on else [])


def test_a_links_task_checks_the_switch_when_it_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = TaskSpec(
        code="send",
        handler=f"{__name__}:_run_task",
        args_model=BaseModel,
        safe_to_repeat=True,
        held_because="a made-up send",
    )
    link = _effect_link(tasks=(task,))
    answer: dict[str, object] = {"on": False}
    _switched(monkeypatch, answer)
    handler = resolve_task_handler(link.tasks[0])
    context = SimpleNamespace(tenant_id=uuid4())
    assert handler(object(), None, context) is None
    answer["on"] = True
    assert handler(object(), None, context) == "ran"


def test_a_setting_that_is_no_link_switch_has_no_held_back_line() -> None:
    _install(_module("asker"), _module("giver"), _link())
    assert handlers.held_back(object(), uuid4(), "asker", "link_switch") is None  # type: ignore[arg-type]


def _run_task(given: object, args: object, context: object) -> str:
    return "ran"


def test_a_switched_links_work_says_why_it_may_be_held() -> None:
    with pytest.raises(ModuleRegistryError, match="held_because"):
        _effect_link(followers=(Follower("action", print),))


def test_a_follower_with_no_session_is_a_fault_not_a_silence() -> None:
    link = _effect_link(
        followers=(Follower("action", print, held_because="a made-up send"),)
    )
    _install(_module("asker"), _module("giver"), link)
    with pytest.raises(ContributionError, match="session or a context"):
        followers("action")[0]("no context")


def _guarded(answer: object) -> ContributionRegistry:
    def ask() -> str:
        if isinstance(answer, Exception):
            raise answer
        return str(answer)

    point = ExtensionPoint("asker.guard", Check, absent=Absence.STILL_ASKED)
    asker = _module("asker", extension_points=(point,))
    giver = _module(
        "giver", contributions=(Contribution("asker.guard", Check("giver", ask)),)
    )
    return ContributionRegistry((asker, giver))


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        ("Still used", "Still used. Giver holds this and is switched off"),
        ("", ""),
        (ValueError(), "It cannot be asked. Giver holds this"),
    ],
)
def test_a_guard_is_asked_while_its_module_is_off(answer: object, said: str) -> None:
    (check,) = _guarded(answer).entries("asker.guard", {"giver"})
    assert isinstance(check, Check)
    assert check.ask().startswith(said) and bool(check.ask()) == bool(said)


def test_a_guard_does_not_count_as_a_giver_that_runs() -> None:
    registry = _guarded("")
    assert registry.running_entries("asker.guard", {"giver"}) == ()
