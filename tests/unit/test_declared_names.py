"""A name of a record kind, right, signal, event or table that does not exist
stops the start and is said; a name of a module that is not there is normal
where the module that writes it says it works with that one."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import (
    contributions,
    declared_names,
    doctype,
    doctype_resource,
    person_now,
)
from dotmac_kernel.contributions import (
    Contribution,
    ContributionError,
    ContributionRegistry,
    EventHandlerSpec,
    ExtensionPoint,
    Follower,
    install_contributions,
)
from dotmac_kernel.modules import (
    ModuleManifest,
    ModuleRegistryError,
    PermissionSpec,
)

_HELD = (
    "_active",
    "_loaded",
    "_points",
    "_datasets",
    "_feeds",
    "_followers",
    "_links",
    "_asleep",
    "_missing",
    "_off_keys",
    "_choices",
    "_grounds",
)


@pytest.fixture(autouse=True)
def _restored() -> Iterator[None]:
    held = {name: getattr(contributions, name) for name in _HELD}
    names = list(declared_names._INSTALLED)
    yield
    for name, value in held.items():
        setattr(contributions, name, value)
    declared_names._INSTALLED[:] = names


@dataclass(frozen=True)
class _Guard:
    code: str
    right: str = ""
    record_type: str = ""


def _module(code: str, **kwargs: object) -> ModuleManifest:
    return ModuleManifest(code=code, version="1.0.0", **kwargs)  # type: ignore[arg-type]


def _owner() -> ModuleManifest:
    point = ExtensionPoint(
        "owner.guards", _Guard, names={"right": "right", "record_type": "record"}
    )
    return _module(
        "owner",
        extension_points=(point,),
        permissions=(PermissionSpec("owner.thing.read"),),
        signals=("owner.made",),
    )


def _giver(*guards: _Guard, **kwargs: object) -> ModuleManifest:
    return _module(
        "giver",
        dependencies=("owner",),
        contributions=tuple(Contribution("owner.guards", g) for g in guards),
        **kwargs,
    )


def _install(*manifests: ModuleManifest, off: frozenset[str] = frozenset()) -> None:
    install_contributions(ContributionRegistry(manifests), off)


def test_every_wrong_name_is_said_at_once() -> None:
    giver = _giver(
        _Guard("a", right="owner.thing.raed"),
        _Guard("b", record_type="owner.thnig"),
        followers=(Follower("owner.maed", print),),
    )
    with pytest.raises(ContributionError) as refused:
        _install(_owner(), giver)
    said = str(refused.value)
    for name in ("owner.thing.raed", "owner.thnig", "owner.maed"):
        assert name in said
    assert "module 'giver'" in said


def test_right_names_pass_and_nothing_said_is_not_asked() -> None:
    giver = _giver(
        _Guard("a", right="owner.thing.read"),
        followers=(Follower("owner.made", print), Follower("action", print)),
    )
    _install(_owner(), giver)


def test_a_switched_off_module_is_judged_too() -> None:
    giver = _giver(_Guard("a", right="owner.thing.raed"))
    with pytest.raises(ContributionError):
        _install(_owner(), giver, off=frozenset({"giver"}))


def test_a_name_of_a_module_not_there_needs_the_relation_said() -> None:
    guard = _Guard("a", right="other.thing.read")
    _install(_owner(), _giver(guard, works_with=("other",)))
    with pytest.raises(ContributionError, match="does not say it works with it"):
        _install(_owner(), _giver(guard))


def test_an_unknown_event_of_an_installed_module_is_refused() -> None:
    handler = EventHandlerSpec("owner.never.v1", "giver.heard", handler="x:y")
    giver = _module("giver", works_with=("owner",), event_handlers=(handler,))
    with pytest.raises(ContributionError, match=r"owner\.never\.v1"):
        _install(_owner(), giver)
    _install(giver)


def test_a_signal_is_under_its_own_code() -> None:
    with pytest.raises(ModuleRegistryError):
        _module("owner", signals=("other.made",))


def test_a_point_says_names_of_a_known_sort() -> None:
    with pytest.raises(ContributionError):
        ExtensionPoint("owner.guards", _Guard, names={"right": "permission"})


def test_a_record_looked_up_by_a_wrong_name_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(doctype_resource, "loaded_resources", lambda: ())
    with pytest.raises(LookupError, match=r"owner\.thnig"):
        doctype_resource.resource_named("owner.thnig")


def _page(code: str, *, files: tuple[str, ...] | None) -> SimpleNamespace:
    """A record page over ``mod_owner``, read under its kind's shorter name."""
    model = SimpleNamespace(
        __kind__=SimpleNamespace(code="expense_line", files=files, shown=()),
        __table__=SimpleNamespace(schema="mod_owner"),
    )
    return SimpleNamespace(code=code, model=model)


@pytest.mark.parametrize("takes", [(), None])
def test_a_file_guard_takes_the_name_the_files_hang_under(
    monkeypatch: pytest.MonkeyPatch, takes: tuple[str, ...] | None
) -> None:
    """Planted: a guard under the kind's second name is never asked."""
    page = _page("owner.line", files=takes)
    monkeypatch.setattr(doctype_resource, "all_resources", lambda: (page,))
    mapped = {"owner.lines": (page.model.__kind__, page.model)}
    monkeypatch.setattr(doctype, "kinds_by_table", lambda: mapped)
    owner = SimpleNamespace(
        code="owner",
        db_schema="mod_owner",
        permissions=(),
        signals=(),
        outbox_event_types=(),
    )
    names = declared_names.Names((owner,))  # type: ignore[arg-type]
    assert not names.why(declared_names.FILES, "owner.line")
    # a kind whose page takes no files keeps them where its module says
    refused = bool(names.why(declared_names.FILES, "owner.expense_line"))
    assert refused is (takes is not None)
    # a record's own reference may still use either
    assert not names.why(declared_names.RECORD, "owner.expense_line")


def test_asking_who_holds_a_right_that_does_not_exist_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Planted: "nobody else can" would let a person decide about themselves."""
    _install(_owner())
    nothing = SimpleNamespace(is_declared=lambda code: False)
    monkeypatch.setattr(person_now, "active_permissions", lambda: nothing)
    with pytest.raises(LookupError, match=r"owner\.thing\.raed"):
        person_now.holders(None, uuid4(), "owner.thing.raed")  # type: ignore[arg-type]
    # a module that is not installed: nobody holds it, and that is no fault
    assert person_now.holders(None, uuid4(), "other.thing.read") == ()  # type: ignore[arg-type]
