"""The organisation of a data object, and the roads its fields are marked for
(no database)."""

# ruff: noqa: E501
from __future__ import annotations

import uuid

import pytest
from dotmac_kernel import dataset_query
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.config import settings
from dotmac_kernel.contributions import ContributionError, ContributionRegistry
from dotmac_kernel.dataset_query import (
    THIS_ORGANISATION,
    QueryRefused,
    asc,
    counted,
    equals,
    field,
    install_this_organisation,
    query_dataset,
    related,
    search,
    through,
)
from dotmac_kernel.datasets import (
    API,
    CHANGE,
    CREATE,
    FILE,
    FILTER,
    LIST,
    LOAD,
    NOWHERE,
    PAGE,
    PICK,
    SEARCH,
    SORT,
    STAFF,
    TABS,
    DatasetQuery,
    Viewer,
    refuse_reach_past_person_limits,
)
from dotmac_kernel.list_of import list_of
from dotmac_kernel.lists import FilterSpec, ListSpecError
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import ForeignKey, create_engine, literal
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column


class _Base(DeclarativeBase):
    pass


class Bare(_Base):
    """A table with no organisation column, as an app for one organisation has."""

    __tablename__ = "o_bare"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    name: Mapped[str]


def _bare(organisation, **more):
    return query_dataset(
        code="o.bare",
        label="Bare",
        permission="o.read",
        model=Bare,
        organisation=organisation,
        key="id",
        every_reader_sees_all=True,
        fields=(field("id", Bare.id), field("name", Bare.name)),
        **more,
    )


@pytest.mark.parametrize(
    "stand_in", [literal(True), literal(uuid.uuid4()), Bare.id == Bare.id, None]
)
def test_nothing_but_a_column_or_this_organisation_says_the_organisation(
    stand_in,
) -> None:
    with pytest.raises(ValueError, match="organisation"):
        _bare(stand_in)


ONE = uuid.UUID(int=1)


@pytest.fixture
def served(monkeypatch):
    monkeypatch.setattr(dataset_query, "_served", None)
    monkeypatch.setattr(settings, "session_hash_secret", "test-secret-of-this-file")
    install_this_organisation(ONE)


def _engine():
    engine = create_engine("sqlite://")
    _Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([Bare(id=uuid.uuid4(), name="a"), Bare(id=uuid.uuid4(), name="b")])
        db.commit()
    return engine


def _ask(data, organisation, *columns, road=None, filters=None):
    query = DatasetQuery(
        Viewer(uuid.uuid4(), lambda _right: True, "staff"),
        columns or ("id",),
        filters or {},
        None,
        100,
        road=road,
    )
    with Session(_engine()) as db:
        return data.reader.page(db, TenantScope(organisation), query).rows


def test_this_organisation_answers_the_installed_one_and_no_other(served) -> None:
    data = _bare(THIS_ORGANISATION)
    assert len(_ask(data, ONE)) == 2
    for asking in (uuid.UUID(int=2), None):
        with pytest.raises(QueryRefused, match="organisation"):
            _ask(data, asking)


def test_this_organisation_answers_nothing_until_it_is_installed(
    served, monkeypatch
) -> None:
    monkeypatch.setattr(dataset_query, "_served", None)
    with pytest.raises(QueryRefused, match="organisation"):
        _ask(_bare(THIS_ORGANISATION), ONE)


def test_an_app_serves_one_organisation(served) -> None:
    with pytest.raises(ValueError, match="one organisation"):
        install_this_organisation(uuid.UUID(int=2))


class Owned(_Base):
    __tablename__ = "o_owned"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    organization_id: Mapped[uuid.UUID]


class Line(_Base):
    __tablename__ = "o_line"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    bare_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("o_bare.id"))


def _data(
    code, model, organisation=THIS_ORGANISATION, fields=(), limited=False, **more
):
    who = (
        {"sees_all": "o.all", "own": lambda viewer: model.id == viewer.person_id}
        if limited
        else {"every_reader_sees_all": True}
    )
    return query_dataset(
        code=code,
        label=code,
        permission="o.read",
        model=model,
        organisation=organisation,
        key="id",
        fields=fields or (field("id", model.id),),
        **who,
        **more,
    )


def test_a_table_with_its_own_organisation_column_declares_that() -> None:
    with pytest.raises(ValueError, match="organisation column"):
        _data("o.owned", Owned)
    assert _data("o.owned", Owned, Owned.organization_id)


def test_a_data_object_is_marked_in_full_or_not_at_all() -> None:
    with pytest.raises(ValueError, match="every field says its uses"):
        _data(
            "o.bare",
            Bare,
            fields=(
                field("id", Bare.id),
                field("name", Bare.name),
                field("other", Bare.name, uses=LIST),
            ),
        )


@pytest.mark.parametrize(
    "road",
    [
        None,
        LIST,
        PICK,
        PAGE,
        FILE,
        LOAD,
        API,
        SEARCH,
        FILTER,
        SORT,
        TABS,
        CREATE,
        CHANGE,
    ],
)
def test_an_unmarked_road_gets_no_field(served, road) -> None:
    data = _data(
        "o.bare",
        Bare,
        fields=(field("id", Bare.id), field("name", Bare.name, uses=NOWHERE)),
    )
    assert not data.allows("name", road or LIST)
    with pytest.raises(QueryRefused, match="not marked"):
        _ask(data, ONE, "id", "name", road=road)


def test_a_field_is_read_on_the_roads_it_names(served) -> None:
    data = _data(
        "o.bare",
        Bare,
        fields=(field("id", Bare.id), field("name", Bare.name, uses=FILE)),
    )
    assert [row["name"] for row in _ask(data, ONE, "name", road=FILE)]
    for road in (LIST, API, None):
        with pytest.raises(QueryRefused, match="not marked"):
            _ask(data, ONE, "name", road=road)


def test_a_search_or_filter_over_an_unmarked_field_does_not_start() -> None:
    with pytest.raises(ValueError, match="not marked for SEARCH"):
        _data(
            "o.bare",
            Bare,
            fields=(field("id", Bare.id), field("name", Bare.name, uses=LIST)),
            filters=(search("name", "name"),),
        )


def test_a_list_names_only_fields_marked_for_what_it_does() -> None:
    data = _data(
        "o.bare",
        Bare,
        fields=(
            field("id", Bare.id, uses=NOWHERE),
            field("name", Bare.name, "Name", label_id="o.name", uses=LIST),
            field("extra", Bare.name, "Extra", label_id="o.extra", uses=PICK),
        ),
        order=(asc("name"),),
    )
    said = {
        "title": LocalizedText("o.bare", "Bare"),
        "route": "/bare",
        "unindexed_rows": 100,
    }
    assert list_of(data, columns=("name", "extra"), optional=("extra",), **said)
    for wrong in (
        {"columns": ("name", "extra")},
        {"columns": ("name", "extra"), "optional": ("extra",), "sortable": ("extra",)},
        {"columns": ("name",), "file_columns": ("name",)},
    ):
        with pytest.raises(ListSpecError, match="not marked"):
            list_of(data, **wrong, **said)


def test_a_list_whose_file_would_hold_no_column_offers_none() -> None:
    """D-1858: no button that always says "this file would hold no column"."""
    said = {
        "title": LocalizedText("o.bare", "Bare"),
        "route": "/bare",
        "unindexed_rows": 100,
        "columns": ("name",),
        "export_permission": "o.export",
    }
    for uses, kept in ((LIST, None), (LIST | FILE, "o.export")):
        data = _data(
            "o.bare",
            Bare,
            fields=(
                field("id", Bare.id, uses=NOWHERE),
                field("name", Bare.name, "Name", label_id="o.name", uses=uses),
            ),
            order=(asc("name"),),
        )
        assert list_of(data, **said).spec.export_permission == kept


@pytest.mark.parametrize("what", ["count", "panel"])
def test_a_count_or_open_panel_over_data_limited_by_person_stops_the_start(
    what,
) -> None:
    if what == "count":
        lines = _data("o.line", Line, limited=True)
        bare = _data(
            "o.bare",
            Bare,
            counts=(
                counted(
                    "lines",
                    "Lines",
                    via=Line.bare_id,
                    organisation=THIS_ORGANISATION,
                    permission="o.read",
                ),
            ),
        )
        declared, open_ = (bare, lines), (bare, _data("o.line", Line))
    else:
        panel = field("bare_id", Line.bare_id, record="o.bare", panel="Lines")
        lines = _data("o.line", Line, fields=(field("id", Line.id), panel))
        declared = (_data("o.bare", Bare, limited=True), lines)
        open_ = (_data("o.bare", Bare), lines)
    manifest = ModuleManifest(code="o", version="1", datasets=declared)
    with pytest.raises(ContributionError, match="limited by person"):
        ContributionRegistry((manifest,))
    refuse_reach_past_person_limits(open_)


def test_only_staff_is_answered_whatever_rights_they_hold(served) -> None:
    """A customer who holds the read right, on data everyone sees all of."""
    data = _bare(THIS_ORGANISATION)
    query = DatasetQuery(
        Viewer(uuid.uuid4(), lambda _right: True, "customer"), ("id",), {}, None, 10
    )
    with Session(_engine()) as db:
        for read in (data.reader.page, data.reader.count):
            with pytest.raises(QueryRefused, match="staff only"):
                read(db, TenantScope(ONE), query)


def test_a_viewer_says_its_audience() -> None:
    with pytest.raises(TypeError, match="audience"):
        Viewer(uuid.uuid4(), lambda _right: True)


def test_a_record_is_named_by_several_fields() -> None:
    data = _bare(THIS_ORGANISATION, title=("name", "id"))
    assert data.name_of({"name": "Cash", "id": 7}) == "Cash - 7"
    assert data.name_of({"name": "", "id": 7}) == "7"
    assert _bare(THIS_ORGANISATION, order=(asc("name"),)).named_by == ("name",)
    with pytest.raises(ValueError, match="title"):
        _bare(THIS_ORGANISATION, title=("name", "nothing"))


def test_only_offered_records_are_newly_chosen_and_an_earlier_choice_stays(
    served,
) -> None:
    data = _bare(THIS_ORGANISATION, offered=Bare.name == "a")
    with Session(_engine()) as db:
        ids = {row.name: row.id for row in db.query(Bare)}

        def names(**more) -> list[str]:
            query = DatasetQuery(
                Viewer(uuid.uuid4(), lambda _right: True, STAFF),
                ("name",),
                {},
                None,
                10,
                **more,
            )
            rows = data.reader.page(db, TenantScope(ONE), query).rows
            return sorted(row["name"] for row in rows)

        assert names() == ["a", "b"]
        assert names(offered=True) == ["a"]
        assert names(offered=True, kept=(str(ids["b"]),)) == ["a", "b"]


class Profile(_Base):
    __tablename__ = "o_profile"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    name: Mapped[str]


class OfferProfile(_Base):
    __tablename__ = "o_offer_profile"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    offer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("o_bare.id"), index=True)
    profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("o_profile.id"))


def test_a_list_without_an_organisation_column_filters_by_relationship() -> None:
    """Plans by speed profile, in an app for one organisation."""
    data = _data(
        "o.offers",
        Bare,
        fields=(field("id", Bare.id), field("name", Bare.name, "Name", label_id="o.n")),
        order=(asc("name"),),
        filters=(
            related(
                "profile",
                through(
                    Bare.id,
                    OfferProfile.offer_id,
                    organisation=THIS_ORGANISATION,
                    permission="o.read",
                ),
                end=OfferProfile.profile_id,
                record="o.profiles",
            ),
        ),
    )
    declared = list_of(
        data,
        title=LocalizedText("o.t", "Offers"),
        route="/offers",
        columns=("name",),
        filters=(FilterSpec("profile", LocalizedText("o.p", "Speed profile")),),
        unindexed_rows=100,
    )
    assert [f.key for f in declared.spec.filters] == ["profile"]


@pytest.mark.parametrize(
    ("title", "words"),
    [
        (field("name", Profile.name, private=True), "private"),
        (field("name", Profile.name, uses=FILE), "not marked"),
    ],
)
def test_a_choice_is_never_named_by_a_private_or_unmarked_field(title, words) -> None:
    uses = {"uses": NOWHERE} if title.column.uses is not None else {}
    profiles = _data(
        "o.profiles",
        Profile,
        fields=(field("id", Profile.id, **uses), title),
        order=(asc("name"),),
    )
    panel = field("profile_id", OfferProfile.profile_id, record="o.profiles")
    offers = _data(
        "o.offers", OfferProfile, fields=(field("id", OfferProfile.id), panel)
    )
    with pytest.raises(ValueError, match=words):
        refuse_reach_past_person_limits((profiles, offers))


def test_no_organisation_asking_is_refused_for_a_table_with_its_column(served) -> None:
    data = _data("o.owned", Owned, Owned.organization_id)
    with pytest.raises(QueryRefused, match="no organisation"):
        _ask(data, None)


class Visit(_Base):
    __tablename__ = "o_visit"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    organization_id: Mapped[uuid.UUID]
    owned_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("o_owned.id"))
    site_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("o_site.id"))


class Site(_Base):
    __tablename__ = "o_site"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)


def _by_site():
    step = through(
        Owned.id,
        Visit.owned_id,
        organisation=Visit.organization_id,
        permission="o.read",
    )
    return related("site", step, end=Visit.site_id)


def test_a_step_reads_only_the_asking_organisations_records(served) -> None:
    """No row rules here: the condition on the step is all there is."""
    mine, other, site = uuid.uuid4(), uuid.UUID(int=2), uuid.uuid4()
    data = _data("o.owned", Owned, Owned.organization_id, filters=(_by_site(),))
    engine = _engine()
    query = DatasetQuery(
        Viewer(uuid.uuid4(), lambda _right: True, STAFF),
        ("id",),
        {"site": str(site)},
        None,
        10,
    )
    with Session(engine) as db:
        db.add(Owned(id=mine, organization_id=ONE))
        db.add(
            Visit(id=uuid.uuid4(), organization_id=other, owned_id=mine, site_id=site)
        )
        db.flush()
        assert data.reader.count(db, TenantScope(ONE), query) == 0


def test_a_relation_filter_over_data_limited_by_person_stops_the_start() -> None:
    visits = _data("o.visit", Visit, Visit.organization_id, limited=True)
    owned = _data("o.owned", Owned, Owned.organization_id, filters=(_by_site(),))
    with pytest.raises(ValueError, match="limited by person"):
        refuse_reach_past_person_limits((visits, owned))


def test_the_reader_orders_by_no_field_not_marked_for_it(served) -> None:
    data = _data(
        "o.bare",
        Bare,
        fields=(field("id", Bare.id), field("name", Bare.name, uses=LIST)),
    )
    query = DatasetQuery(
        Viewer(uuid.uuid4(), lambda _right: True, STAFF),
        ("name",),
        {},
        None,
        10,
        road=LIST,
    )
    with Session(_engine()) as db:
        with pytest.raises(QueryRefused, match="not marked"):
            data.reader.screen(
                db, TenantScope(ONE), query, order=(asc("name"),), offset=0
            )


@pytest.mark.parametrize(
    "asking", [equals("name"), search("name", "name")], ids=["filter", "search"]
)
def test_the_reader_reads_no_unmarked_field_for_a_filter(
    served, monkeypatch, asking
) -> None:
    """The start refuses such data; the reader refuses it on its own too."""
    monkeypatch.setattr(dataset_query, "_check_marks", lambda *_: None)
    data = _data(
        "o.bare",
        Bare,
        fields=(field("id", Bare.id), field("name", Bare.name, uses=LIST)),
        filters=(asking,),
    )
    with pytest.raises(QueryRefused, match="not marked"):
        _ask(data, ONE, "id", filters={"name": "a"}, road=LIST)


class Tag(_Base):
    __tablename__ = "o_tag"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    organization_id: Mapped[uuid.UUID]
    site_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("o_site.id"))


class Tagged(_Base):
    __tablename__ = "o_tagged"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    organization_id: Mapped[uuid.UUID]
    tag_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("o_tag.id"))


def test_a_relation_filter_reads_no_unmarked_field(served, monkeypatch) -> None:
    """It starts at a column of the data's own: that field is marked too."""
    monkeypatch.setattr(dataset_query, "_check_marks", lambda *_: None)
    step = through(
        Tagged.tag_id, Tag.id, organisation=Tag.organization_id, permission="o.read"
    )
    data = _data(
        "o.tagged",
        Tagged,
        Tagged.organization_id,
        fields=(field("id", Tagged.id), field("tag", Tagged.tag_id, uses=LIST)),
        filters=(related("site", step, end=Tag.site_id),),
    )
    with pytest.raises(QueryRefused, match="not marked"):
        _ask(data, ONE, "id", filters={"site": str(ONE)}, road=LIST)
