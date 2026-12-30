"""A module switched off takes no new record, and the page says what it leaves."""

from types import SimpleNamespace

import pytest
from dotmac_kernel import booking, module_choice
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.modules import ModuleRegistryError, OpenWork


def _manifest(code: str, **more: object) -> SimpleNamespace:
    return SimpleNamespace(
        code=code, db_schema=None, works_with=(), stays_on="", **more
    )


def test_the_preview_names_who_loses_parts_and_not_who_goes_too() -> None:
    modules = [_manifest("banking"), _manifest("billing"), _manifest("sales")]
    modules[1].works_with = ("banking",)
    modules[2].works_with = ("banking",)
    said = module_choice.preview(modules, {"banking"}, {"banking", "sales"})
    assert said == [
        (
            "banking",
            [
                "billing loses the parts it has with banking",
                *module_choice._MEANWHILE,
            ],
        )
    ]


def test_a_new_row_of_a_switched_off_module_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(module_choice, "_off_schemas", {"mod_x"})

    class Row:
        __table__ = SimpleNamespace(schema="mod_x", name="things")

    with pytest.raises(module_choice.ModuleSwitchedOff):
        module_choice._refuse_new(SimpleNamespace(new=[Row()]), None, None)


def _holding(code: str, kind: str = "money") -> SimpleNamespace:
    item = SimpleNamespace(table="things", kind=kind)
    return _manifest(code, money_tables=(item,), platform_tables=())


def test_a_count_that_cannot_be_taken_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    def unreachable() -> object:
        raise RuntimeError("no database")

    monkeypatch.setattr(
        "dotmac_kernel.session_runtime.resolve_database_runtime", unreachable
    )
    said = module_choice.holds_money([_holding("x")], {"x"})
    assert said == {"x": ["things could not be counted"]}


def test_a_module_without_money_tables_or_not_going_is_not_asked() -> None:
    modules = [_manifest("plain"), _holding("y", kind="log"), _holding("z")]
    assert module_choice.holds_money(modules, {"plain", "y"}) == {}


def test_books_set_aside_keep_orders_and_come_back() -> None:
    class Books:
        pass

    was = booking._ledger
    try:
        books = Books()
        booking.bind_ledger(books)  # type: ignore[arg-type]
        booking.set_books_aside()
        assert isinstance(booking._ledger, booking.OrderKeeper)
        booking.take_books_back()
        assert booking._ledger is books
    finally:
        booking.bind_ledger(was)


def test_a_money_module_that_names_no_table_is_refused() -> None:
    silent = _manifest("payments", keeps_money=True, money_tables=())
    assert module_choice.holds_money([silent], {"payments"}) == {
        "payments": ["it does not yet say which of its tables hold money"]
    }


def _keeping(code: str, *, keeps_on: bool = True) -> SimpleNamespace:
    item = SimpleNamespace(
        table="held", where="state = 'held'", reason="stopped", keeps_on=keeps_on
    )
    return _manifest(code, still_open=(item,), platform_tables=())


def test_what_only_the_module_can_end_is_counted_and_unknown_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unreachable() -> object:
        raise RuntimeError("no database")

    monkeypatch.setattr(
        "dotmac_kernel.session_runtime.resolve_database_runtime", unreachable
    )
    assert module_choice.holds_open([_keeping("x")], {"x"}) == {
        "x": ["held could not be counted"]
    }


def test_other_open_work_does_not_keep_a_module_on() -> None:
    modules = [_keeping("x", keeps_on=False), _manifest("plain"), _keeping("z")]
    assert module_choice.holds_open(modules, {"x", "plain"}) == {}


def test_collections_stays_on_while_an_account_is_stopped() -> None:
    from dotmac_collections.manifest import module

    marked = {item.table for item in module.still_open or () if item.keeps_on}
    assert marked == {
        "collection_subject_access",
        "platform_collection_subject_access",
    }


def test_people_stays_on_while_a_leaver_keeps_access() -> None:
    from dotmac_people.manifest import module

    (work,) = module.still_open or ()
    assert (work.table, work.keeps_on) == ("employment_periods", True)
    assert work.where == "closed_at IS NULL AND taken_back_at IS NULL"


def _ended_by_a_link() -> list[SimpleNamespace]:
    held = OpenWork("held", "state = 'held'", "stopped", True, ended_by="x.ends")
    gives = Contribution("x.ends", object())
    return [
        _manifest("x", still_open=(held,), platform_tables=()),
        _manifest("x_link", contributions=(gives,)),
        _manifest("other_link", contributions=(Contribution("x.other", object()),)),
    ]


def test_the_link_that_ends_open_work_stays_on_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unreachable() -> object:
        raise RuntimeError("no database")

    monkeypatch.setattr(
        "dotmac_kernel.session_runtime.resolve_database_runtime", unreachable
    )
    modules, said = _ended_by_a_link(), ["held could not be counted"]
    assert module_choice.holds_open(modules, {"x_link"}) == {"x_link": said}
    assert module_choice.holds_open(modules, {"x", "x_link", "other_link"}) == {
        "x": said,
        "x_link": said,
    }
    assert module_choice.holds_open(modules, {"other_link"}) == {}


def test_only_open_work_that_keeps_its_module_on_names_what_ends_it() -> None:
    with pytest.raises(ModuleRegistryError, match="keeps its module on"):
        OpenWork("held", "state = 'held'", "stopped", ended_by="x.ends")


def test_a_leaver_keeps_the_link_that_closes_access_on() -> None:
    from dotmac_people.leaving import LEAVER_ROADS
    from dotmac_people.manifest import module
    from dotmac_people.people_leaver import module as link

    (work,) = module.still_open or ()
    assert work.ended_by == LEAVER_ROADS
    assert LEAVER_ROADS in {one.point for one in link.contributions}
