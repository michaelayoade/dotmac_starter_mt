"""B1: words, value lists and columns (what a tenant may and may not change)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.settings_models import DomainSettingHistory, SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingChangeContext,
    get_spec,
)
from dotmac_kernel.status_vocabulary import (
    StatusState,
    StatusVocabularyError,
    StatusVocabularySpec,
)
from dotmac_kernel.web_surfaces import LocalizedText, WebPage, WebSurfaceContribution
from dotmac_kernel.wording import (
    ColumnCatalogueSpec,
    ColumnSpec,
    WordingError,
    WordingRegistry,
    columns_key,
    register_wording_specs,
    values_key,
    words_key,
)


@pytest.fixture(autouse=True)
def _restore_the_spec_registry():
    """These tests register specs for made-up modules; never leak them."""
    from dotmac_kernel import settings_resolver

    saved = dict(settings_resolver._REGISTRY)
    yield
    settings_resolver._REGISTRY.clear()
    settings_resolver._REGISTRY.update(saved)


def _t(i: str, d: str) -> LocalizedText:
    return LocalizedText(i, d)


def _status(code, label, tone="neutral", meaning=None, optional=False):
    return StatusState(
        code, _t(f"ticket.status.{code}", label), tone, meaning, optional
    )


TICKETS = StatusVocabularySpec(
    code="ticket.status",
    states=(
        _status("open", "Open", "info", "open"),
        _status("waiting", "Waiting on customer", "warning", "waiting", True),
        _status("closed", "Closed", "neutral", "closed"),
    ),
    default="open",
)
SEGMENTS = StatusVocabularySpec(
    code="customer.segment",
    states=(_status("retail", "Retail"), _status("business", "Business")),
    tenant_may_add=True,
)
COLUMNS = ColumnCatalogueSpec(
    code="ticket.list",
    columns=(
        ColumnSpec(
            "number",
            _t("ticket.col.number", "Number"),
            required=True,
            kind="record_link",
            sortable=True,
        ),
        ColumnSpec("priority", _t("ticket.col.priority", "Priority"), kind="status"),
        ColumnSpec(
            "cost",
            _t("ticket.col.cost", "Cost"),
            permission="ticket.cost",
            kind="money",
            exportable=False,
        ),
    ),
    default_sort="number",
)


def _registry() -> WordingRegistry:
    manifest = ModuleManifest(
        code="ticketing",
        version="1",
        status_vocabularies=(TICKETS, SEGMENTS),
        words=(
            _t("ticket.page.title", "Tickets"),
            _t("ticket.action.close", "Close ticket"),
            _t("ticket.tab.mine", "Assigned to me"),
            _t("ticket.figure.open", "Open tickets"),
        ),
        column_catalogues=(COLUMNS,),
    )
    return WordingRegistry.from_manifests([manifest])


def test_declarations_are_collected_with_their_owner() -> None:
    r = _registry()
    assert r.modules() == {"ticketing"}
    assert "ticket.status.open" in r.word_ids("ticketing")
    assert r.lists() == {"ticket.status", "customer.segment"}
    assert r.catalogues() == {"ticket.list"}


def test_a_word_has_one_owner() -> None:
    a = ModuleManifest(code="a", version="1", words=(_t("x.y", "X"),))
    b = ModuleManifest(code="b", version="1", words=(_t("x.y", "Y"),))
    with pytest.raises(WordingError, match="one owner"):
        WordingRegistry.from_manifests([a, b])


def test_rename_any_declared_word_but_unknown_keys_are_refused() -> None:
    r = _registry()
    ok = r.validate_words("ticketing", {"ticket.status.waiting": " On hold "})
    assert ok == {"ticket.status.waiting": "On hold"}
    with pytest.raises(WordingError, match="not a word"):
        r.validate_words("ticketing", {"ticket.status.ghost": "Boo"})
    with pytest.raises(WordingError, match="empty"):
        r.validate_words("ticketing", {"ticket.status.open": "  "})
    with pytest.raises(WordingError, match="acceptable"):
        r.validate_words("ticketing", {"ticket.status.open": "x" * 200})


def test_renaming_or_recolouring_changes_no_meaning() -> None:
    r = _registry()
    choice = r.validate_values(
        "ticket.status", {"tone": {"waiting": "negative"}, "order": ["closed", "open"]}
    )
    words = r.validate_words("ticketing", {"ticket.status.waiting": "On hold"})
    before = {v.code: v for v in r.effective_values("ticket.status")}
    after = r.effective_values("ticket.status", choice, words)
    by = {v.code: v for v in after}
    assert by["waiting"].label == "On hold" and by["waiting"].tone == "negative"
    # codes and meanings are exactly what code declared
    assert {c: v.meaning for c, v in by.items()} == {
        c: v.meaning for c, v in before.items()
    }
    assert [v.code for v in after][:2] == ["closed", "open"]


def test_meaning_and_key_cannot_be_part_of_a_choice() -> None:
    r = _registry()
    with pytest.raises(WordingError, match="unknown keys"):
        r.validate_values("ticket.status", {"meaning": {"open": "closed"}})
    with pytest.raises(WordingError, match="unknown value"):
        r.validate_values("ticket.status", {"tone": {"ghost": "info"}})
    with pytest.raises(WordingError, match="repeats"):
        r.validate_values("ticket.status", {"order": ["open", "open"]})
    with pytest.raises(WordingError, match="not one of"):
        r.validate_values("ticket.status", {"tone": {"open": "purple"}})


def test_two_values_may_not_share_a_word() -> None:
    r = _registry()
    words = {"ticket.status.waiting": "closed"}
    with pytest.raises(WordingError, match="share the word"):
        r.validate_values("ticket.status", {}, words=words)


def test_off_rules_optional_default_and_old_records() -> None:
    r = _registry()
    with pytest.raises(WordingError, match="not optional"):
        r.validate_values("ticket.status", {"off": ["closed"]})
    with pytest.raises(WordingError, match="unknown"):
        r.validate_values("ticket.status", {"off": ["ghost"]})
    choice = r.validate_values("ticket.status", {"off": ["waiting"]})
    values = {v.code: v for v in r.effective_values("ticket.status", choice)}
    # off = not offered, but still present so old records still show it
    assert values["waiting"].offered is False
    assert values["open"].offered is True
    assert "waiting" in values


def test_the_default_for_new_records_cannot_be_optional_or_off() -> None:
    with pytest.raises(StatusVocabularyError, match="cannot be optional"):
        StatusVocabularySpec(
            code="x", states=(_status("a", "A", optional=True),), default="a"
        )
    with pytest.raises(StatusVocabularyError, match="not a declared"):
        StatusVocabularySpec(code="x", states=(_status("a", "A"),), default="z")


def test_values_can_be_added_only_to_a_tenant_may_add_list() -> None:
    r = _registry()
    entry = {"code": "vip", "label": "VIP", "tone": "positive"}
    ok = r.validate_values("customer.segment", {"added": [entry]})
    values = {v.code: v for v in r.effective_values("customer.segment", ok)}
    assert values["vip"].added and values["vip"].label == "VIP"
    with pytest.raises(WordingError, match="cannot be added"):
        r.validate_values("ticket.status", {"added": [entry]})
    with pytest.raises(WordingError, match="already exists"):
        r.validate_values("customer.segment", {"added": [{**entry, "code": "retail"}]})
    with pytest.raises(WordingError, match="share the word"):
        r.validate_values("customer.segment", {"added": [{**entry, "label": "retail"}]})


def test_a_list_code_depending_on_meaning_cannot_be_tenant_extensible() -> None:
    with pytest.raises(StatusVocabularyError, match="depends"):
        StatusVocabularySpec(
            code="x", states=(_status("a", "A", meaning="open"),), tenant_may_add=True
        )


def test_columns_required_unknown_sort_and_page_size() -> None:
    r = _registry()
    ok = r.validate_columns(
        "ticket.list", {"columns": ["priority", "number"], "page_size": 50}
    )
    assert ok["sort"] == "number"
    with pytest.raises(WordingError, match="required columns"):
        r.validate_columns("ticket.list", {"columns": ["priority"]})
    with pytest.raises(WordingError, match="unknown"):
        r.validate_columns("ticket.list", {"columns": ["number", "ghost"]})
    with pytest.raises(WordingError, match="sort"):
        r.validate_columns("ticket.list", {"sort": "ghost"})
    with pytest.raises(WordingError, match="page size"):
        r.validate_columns("ticket.list", {"page_size": 7})
    with pytest.raises(WordingError, match="unknown keys"):
        r.validate_columns("ticket.list", {"colour": "red"})


def test_a_column_the_person_may_not_see_never_appears() -> None:
    r = _registry()
    choice = r.validate_columns("ticket.list", {"columns": ["number", "cost"]})
    seen = r.effective_columns("ticket.list", choice, can_see=lambda p: False)
    assert [c.key for c in seen.columns] == ["number"]
    allowed = r.effective_columns("ticket.list", choice, can_see=lambda p: True)
    assert [c.key for c in allowed.columns] == ["number", "cost"]
    default = r.effective_columns("ticket.list", can_see=lambda p: True)
    assert next(c.key for c in default.columns) == "number"
    assert default.sort == "number" and default.page_size == 25


def test_a_column_label_can_be_renamed() -> None:
    r = _registry()
    cols = r.effective_columns(
        "ticket.list", None, {"ticket.col.number": "Ref"}, can_see=lambda p: True
    )
    assert cols.columns[0].label == "Ref"


def test_catalogue_declaration_refusals() -> None:
    col = ColumnSpec("a", _t("c.a", "A"))
    with pytest.raises(WordingError, match="repeats"):
        ColumnCatalogueSpec("c.list", (col, col))
    with pytest.raises(WordingError, match="undeclared column"):
        ColumnCatalogueSpec("c.list", (col,), default_sort="z")
    with pytest.raises(WordingError, match="required"):
        ColumnSpec("a", _t("c.a", "A"), default=False, required=True)


def test_each_choice_is_one_setting_row_in_the_kernel_domain() -> None:
    r = _registry()
    register_wording_specs(r)
    for key in (
        words_key("ticketing"),
        values_key("ticket.status"),
        columns_key("ticket.list"),
    ):
        spec = get_spec(SettingDomain.wording, key)
        assert spec.default == {}
    spec = get_spec(SettingDomain.wording, values_key("ticket.status"))
    with pytest.raises(WordingError):
        spec.validator({"off": ["closed"]})
    spec.validator({"off": ["waiting"]})


def test_one_shared_time_per_save_reaches_every_history_row() -> None:
    from dotmac_kernel.settings_resolver import _record_history

    moment = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
    context = SettingChangeContext(reason="page save", changed_at=moment)
    db = MagicMock()
    spec = SimpleNamespace(is_secret=False)
    rows = []
    for key in ("a", "b"):
        row = SimpleNamespace(
            tenant_id=uuid4(),
            domain="d",
            key=key,
            id=uuid4(),
            value_text="v",
            value_json=None,
        )
        entry = _record_history(
            db, row=row, spec=spec, action="update", before=None, changed_by=context
        )
        rows.append(entry)
    assert isinstance(rows[0], DomainSettingHistory)
    assert {e.changed_at for e in rows} == {moment}
    alone = _record_history(
        db,
        row=SimpleNamespace(
            tenant_id=uuid4(),
            domain="d",
            key="c",
            id=uuid4(),
            value_text="v",
            value_json=None,
        ),
        spec=spec,
        action="update",
        before=None,
        changed_by=SettingChangeContext(),
    )
    assert alone.changed_at is None or alone.changed_at != moment


# -- the shared-UI additions: column kinds, the person scope, `personal` ----------


def test_columns_declare_kind_sortable_and_exportable() -> None:
    cols = {c.key: c for c in COLUMNS.columns}
    assert cols["number"].kind == "record_link" and cols["number"].sortable
    assert cols["priority"].kind == "status" and not cols["priority"].sortable
    assert cols["cost"].kind == "money" and not cols["cost"].exportable
    assert cols["priority"].exportable  # the default
    with pytest.raises(WordingError, match="kind"):
        ColumnSpec("a", _t("c.a", "A"), kind="html")
    with pytest.raises(WordingError, match="not sortable"):
        ColumnCatalogueSpec(
            "c.list", (ColumnSpec("a", _t("c.a", "A")),), default_sort="a"
        )


def test_a_choice_cannot_sort_by_an_unsortable_column() -> None:
    r = _registry()
    with pytest.raises(WordingError, match="not sortable"):
        r.validate_columns("ticket.list", {"sort": "priority"})
    assert r.validate_columns("ticket.list", {"sort": "number"})["sort"] == "number"


def test_labels_for_actions_tabs_and_figures_are_accepted_as_words() -> None:
    r = _registry()
    ids = (
        "ticket.action.close",
        "ticket.tab.mine",
        "ticket.figure.open",
    )
    assert set(ids) <= r.word_ids("ticketing")
    renamed = r.validate_words("ticketing", {i: "Renamed" for i in ids})
    assert r.word("ticket.tab.mine", renamed) == "Renamed"
    assert r.word("ticket.tab.mine", None) == "Assigned to me"


def test_person_scope_and_personal_area_exist_apart_from_wording() -> None:
    from dotmac_kernel.setting_scopes import PERSON, ScopeError, SettingScope
    from dotmac_kernel.settings_models import PERSONAL_DOMAIN

    tenant, person = uuid4(), uuid4()
    scope = SettingScope.person(tenant, person)
    assert (scope.kind, scope.tenant_id, scope.scope_id) == (PERSON, tenant, person)
    with pytest.raises(ScopeError, match="names the person"):
        SettingScope(kind=PERSON, tenant_id=tenant)
    with pytest.raises(ScopeError, match="needs a tenant_id"):
        SettingScope(kind=PERSON, scope_id=person)
    assert PERSONAL_DOMAIN != SettingDomain.wording
    register_wording_specs(_registry())
    assert get_spec(PERSONAL_DOMAIN, "ticket.list.columns").default == {}


def test_tenant_surfaces_leave_the_personal_area_out() -> None:
    from dotmac_kernel import settings_admin
    from dotmac_kernel.settings_models import PERSONAL_DOMAIN
    from dotmac_kernel.settings_resolver import all_specs

    register_wording_specs(_registry())
    assert any(s.domain == PERSONAL_DOMAIN for s in all_specs())
    assert not any(s.domain == PERSONAL_DOMAIN for s in settings_admin.all_specs())
    with pytest.raises(settings_admin.PersonalSettingError):
        settings_admin.get_spec(PERSONAL_DOMAIN, "ticket.list.columns")
    with pytest.raises(settings_admin.PersonalSettingError):
        settings_admin.upsert_by_key(
            None, PERSONAL_DOMAIN, "ticket.list.columns", {}, tenant_id=uuid4()
        )
    with pytest.raises(settings_admin.PersonalSettingError):
        settings_admin.resolve_with_source(
            None, domain=PERSONAL_DOMAIN, key="ticket.list.columns"
        )


def test_tenant_and_person_column_choices_combine_in_order(db, tenant_row) -> None:
    from dotmac_kernel.settings_resolver import upsert_by_key
    from dotmac_kernel.wording import (
        load_effective_columns,
        load_personal_columns_choice,
        save_personal_columns,
    )

    r = _registry()
    register_wording_specs(r)
    me, you = uuid4(), uuid4()

    def keys(person, can_see=lambda p: False):
        cols = load_effective_columns(
            db,
            r,
            "ticket.list",
            tenant_id=tenant_row.id,
            person_id=person,
            can_see=can_see,
        )
        return [c.key for c in cols.columns], cols

    assert keys(me)[0] == ["number", "priority"]  # the catalogue's defaults

    upsert_by_key(
        db,
        SettingDomain.wording,
        columns_key("ticket.list"),
        {"columns": ["number", "cost"], "page_size": 50},
        tenant_id=tenant_row.id,
    )
    # the tenant's choice; `cost` needs a permission nobody here holds
    assert keys(me)[0] == ["number"]
    assert keys(me, can_see=lambda p: True)[0] == ["number", "cost"]

    save_personal_columns(
        db,
        r,
        "ticket.list",
        tenant_id=tenant_row.id,
        person_id=me,
        choice={"columns": ["number", "priority"]},
    )
    names, cols = keys(me)
    assert names == ["number", "priority"]  # the person's list wins
    assert cols.page_size == 50  # the tenant's page size is kept
    # nobody else sees my choice
    assert keys(you)[0] == ["number"]
    assert load_personal_columns_choice(db, tenant_row.id, you, "ticket.list") == {}
    # and it never landed in the tenant's area
    from dotmac_kernel.wording import load_columns_choice

    assert load_columns_choice(db, tenant_row.id, "ticket.list")["columns"] == [
        "number",
        "cost",
    ]
    # a person cannot hide a required column or pick an unknown one
    with pytest.raises(WordingError):
        save_personal_columns(
            db,
            r,
            "ticket.list",
            tenant_id=tenant_row.id,
            person_id=me,
            choice={"columns": ["priority"]},
        )
    with pytest.raises(WordingError):
        save_personal_columns(
            db,
            r,
            "ticket.list",
            tenant_id=tenant_row.id,
            person_id=me,
            choice={"columns": ["number", "ghost"]},
        )


def test_a_person_choice_that_no_longer_validates_is_dropped() -> None:
    r = _registry()
    merged = r.combine_columns(
        "ticket.list", {"columns": ["number", "cost"]}, {"columns": ["ghost"]}
    )
    assert merged["columns"] == ["number", "cost"]


def test_a_retired_column_or_value_drops_only_itself() -> None:
    r = _registry()
    clean, dropped = r.split_columns(
        "ticket.list",
        {"columns": ["priority", "ghost", "number"], "sort": "ghost", "page_size": 50},
    )
    assert clean["columns"] == ["priority", "number"]
    assert "sort" not in clean and clean["page_size"] == 50
    assert set(dropped) == {"column:ghost", "sort:ghost"}
    merged = r.combine_columns("ticket.list", {"columns": ["priority", "ghost"]}, None)
    assert merged["columns"] == ["number", "priority"]  # the required one is kept
    # a retired status in a stored values row leaves the row readable
    shown = r.effective_values(
        "ticket.status",
        {
            "order": ["ghost", "closed"],
            "tone": {"ghost": "info", "open": "info"},
            "off": ["ghost"],
        },
    )
    assert next(v.code for v in shown) == "closed"
    assert next(v for v in shown if v.code == "open").tone == "info"


def test_valid_chained_renames_survive_reading_and_a_bad_one_drops_alone() -> None:
    r = _registry()
    # open -> "Closed" while closed -> "Done": valid together, a clash alone
    stored = {
        "ticket.status.open": "Closed",
        "ticket.status.closed": "Done",
        "ticket.tab.mine": "Mine",
    }
    kept, dropped = r.split_words("ticketing", stored)
    assert kept == stored and dropped == ()
    # a changed placeholder drops only that word
    m = ModuleManifest(
        code="a", version="1", words=(_t("sel", "{count} selected"), _t("o", "Other"))
    )
    reg = WordingRegistry.from_manifests([m])
    kept, dropped = reg.split_words("a", {"sel": "{n} chosen", "o": "Else"})
    assert kept == {"o": "Else"} and dropped == ("sel",)
    # two renames that really clash: only the clash is dropped
    kept, dropped = r.split_words(
        "ticketing",
        {"ticket.status.open": "Closed", "ticket.tab.mine": "Mine"},
    )
    assert kept == {"ticket.tab.mine": "Mine"} and dropped == ("ticket.status.open",)


def test_stray_braces_are_refused_at_writing_and_reading_never_crashes() -> None:
    m = ModuleManifest(code="a", version="1", words=(_t("sel", "{count} selected"),))
    r = WordingRegistry.from_manifests([m])
    for bad in ("{count} chosen {", "} {count}", "{count} {{x}}", "{count"):
        with pytest.raises(WordingError):
            r.validate_words("a", {"sel": bad})
        kept, dropped = r.split_words("a", {"sel": bad})
        assert kept == {} and dropped == ("sel",)


def test_api_and_import_writes_use_the_same_shared_word_check(db, tenant_row) -> None:
    from dotmac_kernel.exceptions import BadRequestError
    from dotmac_kernel.settings_resolver import upsert_by_key as write

    r = _registry()
    register_wording_specs(r)
    write(
        db,
        SettingDomain.wording,
        values_key("customer.segment"),
        {"added": [{"code": "vip", "label": "VIP", "tone": "info"}]},
        tenant_id=tenant_row.id,
    )
    # a rename onto a tenant-added word, through the generic writer
    with pytest.raises(BadRequestError, match="share the word"):
        write(
            db,
            SettingDomain.wording,
            words_key("ticketing"),
            {"ticket.status.retail": "vip"},
            tenant_id=tenant_row.id,
        )
    # the other way round: a stored rename, then a value added onto its word
    write(
        db,
        SettingDomain.wording,
        words_key("ticketing"),
        {"ticket.status.retail": "Fresh"},
        tenant_id=tenant_row.id,
    )
    with pytest.raises(BadRequestError, match="share the word"):
        write(
            db,
            SettingDomain.wording,
            values_key("customer.segment"),
            {"added": [{"code": "x", "label": "fresh", "tone": "info"}]},
            tenant_id=tenant_row.id,
        )


# -- review fixes (2026-12-19) -----------------------------------------------
def test_a_rename_cannot_give_two_values_the_same_word() -> None:
    r = _registry()
    with pytest.raises(WordingError, match="share the word"):
        r.validate_words(
            "ticketing",
            {"ticket.status.open": "Closed"},  # `closed` already says "Closed"
        )
    # a value the tenant added is the other half of the check
    with pytest.raises(WordingError, match="share the word"):
        r.validate_words(
            "ticketing",
            {"ticket.status.open": "Escalated"},
            added_labels={"ticket.status": ["escalated"]},
        )
    assert r.validate_words("ticketing", {"ticket.status.open": "New"})


def test_a_retired_word_drops_only_itself_and_is_reported(db, tenant_row) -> None:
    from dotmac_kernel.wording import load_words, load_words_report

    r = _registry()
    register_wording_specs(r)
    from dotmac_kernel.settings_models import DomainSetting

    # a row that was valid when written and has gone stale since
    db.add(
        DomainSetting(
            tenant_id=tenant_row.id,
            domain="wording",
            key=words_key("ticketing"),
            value_type="json",
            value_json={
                "ticket.tab.mine": "Mine",
                "ticket.gone": "Retired",
                "ticket.page.title": "Cases",
            },
        )
    )
    db.flush()
    words, dropped = load_words_report(db, r, tenant_row.id, "ticketing")
    assert words == {"ticket.tab.mine": "Mine", "ticket.page.title": "Cases"}
    assert dropped == ("ticket.gone",)
    assert load_words(db, r, tenant_row.id, "ticketing") == words


def test_save_words_is_strict_and_checks_the_added_values(db, tenant_row) -> None:
    from dotmac_kernel.wording import save_values, save_words

    r = _registry()
    register_wording_specs(r)
    save_values(
        db,
        r,
        "customer.segment",
        tenant_id=tenant_row.id,
        choice={"added": [{"code": "vip", "label": "VIP", "tone": "info"}]},
    )
    with pytest.raises(WordingError, match="not a word"):
        save_words(db, r, "ticketing", tenant_id=tenant_row.id, choice={"nope": "x"})
    assert save_words(
        db, r, "ticketing", tenant_id=tenant_row.id, choice={"ticket.tab.mine": "Mine"}
    )


def test_every_word_is_collected_wherever_it_is_declared() -> None:
    from dotmac_kernel.lists import (
        ActionSpec,
        FigureSpec,
        FilterSpec,
        ListSpec,
        TabSpec,
    )
    from dotmac_kernel.settings_pages import SettingsField, SettingsPageSpec
    from dotmac_kernel.web_surfaces import WebNavItem
    from fastapi import APIRouter

    class _Reader:
        def page(self, q): ...
        def count(self, q): ...
        def records(self, ids): ...
        def ids(self, q, *, limit): ...
        def rows(self, q, *, limit): ...

    surface = WebSurfaceContribution(
        code="console",
        facet="staff_admin",
        routers=(APIRouter(),),
        supported_ui_contract_versions=frozenset({1}),
        pages=(WebPage("tickets", _t("page.tickets", "Tickets")),),
        navigation=(
            WebNavItem("nav", "primary", _t("nav.tickets", "Support"), "tickets"),
        ),
    )
    lst = ListSpec(
        code="ticket.list",
        title=_t("list.title", "All tickets"),
        route="tickets",
        read="p",
        columns="ticket.list",
        reader=_Reader(),
        filters=(FilterSpec("state", _t("flt.state", "State")),),
        tabs=(TabSpec("open", _t("tab.open2", "Open")),),
        actions=(
            ActionSpec(
                "a",
                _t("act.a", "Act"),
                "p",
                lambda *a: None,
                confirm=_t("act.a.c", "Sure?"),
                bulk=True,
            ),
        ),
    )
    fig = FigureSpec("f", _t("fig.f", "Open now"), "ticket.list", "p", "work")
    page = SettingsPageSpec(
        code="s",
        title="Support settings",
        group="g",
        fields=(SettingsField("ticketing", "x"),),
    )
    m = ModuleManifest(
        code="ticketing",
        version="1",
        web_surfaces=(surface,),
        settings_pages=(page,),
        lists=(lst,),
        figures=(fig,),
        column_catalogues=(COLUMNS,),
    )
    r = WordingRegistry.from_manifests([m], assembly_words=[_t("group.g", "Group")])
    ids = r.word_ids("ticketing")
    for expected in (
        "page.tickets",
        "nav.tickets",
        "settings.page.s.title",
        "list.title",
        "flt.state",
        "tab.open2",
        "act.a",
        "act.a.c",
        "fig.f",
    ):
        assert expected in ids
    assert "group.g" in r.word_ids("app")
    # a lookup of an undeclared id fails loudly; a declared one reads the tenant's word
    t = r.translator({"page.tickets": "Cases"})
    assert t("page.tickets") == "Cases" and t("list.title") == "All tickets"
    with pytest.raises(KeyError):
        t("page.typo")


def test_one_id_with_two_defaults_is_refused() -> None:
    a = ModuleManifest(
        code="a", version="1", words=(_t("x.y", "X"), _t("x.y", "Other"))
    )
    with pytest.raises(WordingError, match="different defaults"):
        WordingRegistry.from_manifests([a])


def test_a_renamed_word_must_keep_its_placeholders() -> None:
    m = ModuleManifest(code="a", version="1", words=(_t("sel", "{count} selected"),))
    r = WordingRegistry.from_manifests([m])
    assert r.validate_words("a", {"sel": "{count} chosen"})
    for bad in ("chosen", "{n} chosen", "{count} and {other}"):
        with pytest.raises(WordingError, match="placeholders"):
            r.validate_words("a", {"sel": bad})


def test_a_sort_the_viewer_may_not_see_falls_back_to_a_permitted_one() -> None:
    from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec

    cat = ColumnCatalogueSpec(
        code="pay.list",
        columns=(
            ColumnSpec(
                "amount", _t("p.a", "Amount"), permission="pay.money", sortable=True
            ),
            ColumnSpec("ref", _t("p.r", "Ref"), sortable=True, required=True),
            ColumnSpec("note", _t("p.n", "Note")),
        ),
        default_sort="amount",
    )
    r = WordingRegistry.from_manifests(
        [ModuleManifest(code="pay", version="1", column_catalogues=(cat,))]
    )
    hidden = r.effective_columns("pay.list", can_see=lambda p: False)
    assert "amount" not in [c.key for c in hidden.columns]
    assert hidden.sort == "ref"  # the default sort is not leaked
    chosen = r.effective_columns(
        "pay.list", {"sort": "amount"}, can_see=lambda p: False
    )
    assert chosen.sort == "ref"
    assert r.effective_columns("pay.list", can_see=lambda p: True).sort == "amount"


def test_the_person_scope_and_the_personal_area_go_together(db, tenant_row) -> None:
    from dotmac_kernel.exceptions import BadRequestError
    from dotmac_kernel.setting_scopes import SettingScope
    from dotmac_kernel.settings_models import PERSONAL_DOMAIN, DomainSettingHistory
    from dotmac_kernel.settings_resolver import (
        clear_by_key,
        ensure_by_key,
        upsert_by_key,
    )
    from dotmac_kernel.wording import personal_columns_key, save_personal_columns
    from sqlalchemy import select

    r = _registry()
    register_wording_specs(r)
    me = uuid4()
    person = SettingScope.person(tenant_row.id, me)
    key = personal_columns_key("ticket.list")
    for writer in (upsert_by_key, ensure_by_key):
        with pytest.raises(BadRequestError):  # tenant scope into personal
            writer(db, PERSONAL_DOMAIN, key, {}, tenant_id=tenant_row.id)
        with pytest.raises(BadRequestError):  # person scope into a tenant domain
            writer(
                db, SettingDomain.wording, columns_key("ticket.list"), {}, scope=person
            )
    with pytest.raises(BadRequestError):
        clear_by_key(
            db, SettingDomain.wording, columns_key("ticket.list"), scope=person
        )
    # the legitimate write leaves no history row for anyone to list
    save_personal_columns(
        db,
        r,
        "ticket.list",
        tenant_id=tenant_row.id,
        person_id=me,
        choice={"page_size": 50},
    )
    assert (
        db.scalars(
            select(DomainSettingHistory).where(
                DomainSettingHistory.domain == "personal"
            )
        ).all()
        == []
    )


def test_a_column_priority_is_one_two_or_three_and_required_is_one() -> None:
    from dotmac_kernel.wording import COLUMN_PRIORITIES

    assert COLUMN_PRIORITIES == (1, 2, 3)
    assert ColumnSpec("a", _t("a", "A")).priority == 2
    for bad in (0, 4, -1):
        with pytest.raises(WordingError, match="priority"):
            ColumnSpec("a", _t("a", "A"), priority=bad)
    assert ColumnSpec("a", _t("a", "A"), required=True, priority=3).priority == 1
    cat = ColumnCatalogueSpec(
        code="x.list",
        columns=(
            ColumnSpec("n", _t("x.n", "N"), required=True),
            ColumnSpec("p", _t("x.p", "P"), priority=3),
        ),
    )
    r = WordingRegistry.from_manifests(
        [ModuleManifest(code="x", version="1", column_catalogues=(cat,))]
    )
    assert [
        (c.key, c.priority)
        for c in r.effective_columns("x.list", can_see=lambda p: True).columns
    ] == [
        ("n", 1),
        ("p", 3),
    ]


def test_every_write_path_is_strict_and_a_bad_stored_row_still_reads(
    db, tenant_row
) -> None:
    from dotmac_kernel.exceptions import BadRequestError
    from dotmac_kernel.settings_resolver import (
        ensure_by_key,
        resolve_value,
        upsert_by_key,
    )
    from dotmac_kernel.wording import load_words_report

    r = _registry()
    register_wording_specs(r)
    key = words_key("ticketing")
    for write in (upsert_by_key, ensure_by_key):
        with pytest.raises(BadRequestError):
            write(
                db, SettingDomain.wording, key, {"nope": "x"}, tenant_id=tenant_row.id
            )
        with pytest.raises(BadRequestError):
            write(
                db,
                SettingDomain.wording,
                key,
                {"ticket.status.open": "Closed"},
                tenant_id=tenant_row.id,
            )
    # a row that went bad since (a retired id) is read safely, only that id dropped
    from dotmac_kernel.settings_models import DomainSetting

    db.add(
        DomainSetting(
            tenant_id=tenant_row.id,
            domain="wording",
            key=key,
            value_type="json",
            value_json={"retired.id": "x", "ticket.tab.mine": "Mine"},
        )
    )
    db.flush()
    assert resolve_value(db, SettingDomain.wording, key, tenant_id=tenant_row.id)
    assert load_words_report(db, r, tenant_row.id, "ticketing") == (
        {"ticket.tab.mine": "Mine"},
        ("retired.id",),
    )


def test_navigation_region_labels_are_words_of_the_app() -> None:
    from dotmac_kernel.web_surfaces import NavigationRegion

    region = NavigationRegion("primary", _t("nav.region.primary", "Main"))
    r = WordingRegistry.from_manifests([], assembly_words=[region.label])
    assert "nav.region.primary" in r.word_ids("app")


def test_one_changed_placeholder_never_drops_the_tenants_other_renames(
    db, tenant_row
) -> None:
    from dotmac_kernel.settings_models import DomainSetting
    from dotmac_kernel.wording import load_words

    m = ModuleManifest(
        code="a", version="1", words=(_t("sel", "{count} selected"), _t("o", "Other"))
    )
    r = WordingRegistry.from_manifests([m])
    register_wording_specs(r)
    # a row written when "sel" had another placeholder, bypassing the writer
    db.add(
        DomainSetting(
            tenant_id=tenant_row.id,
            domain="wording",
            key=words_key("a"),
            value_type="json",
            value_json={"sel": "{n} chosen", "o": "Else"},
        )
    )
    db.flush()
    assert load_words(db, r, tenant_row.id, "a") == {"o": "Else"}


def test_a_status_word_cannot_be_renamed_into_one_another_status_still_shows() -> None:
    """Renaming 'Open' to the shipped word of 'Closed' (case and spacing ignored)
    is refused on the Words road, so a list and its export never show two
    statuses under one word."""
    r = _registry()
    with pytest.raises(WordingError, match="share the word"):
        r.validate_words("ticketing", {"ticket.status.open": "  CLOSED "})
