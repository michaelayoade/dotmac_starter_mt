"""One question for the files list, the messages list and the removal preview:
may this viewer know this record? (`private_records`). Each case takes the road
of somebody who must not learn that a private record exists. Not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from dotmac_kernel import dataset_query, private_records
from dotmac_kernel.datasets import STAFF, Viewer
from sqlalchemy.orm import Session

TENANT = uuid4()
_META = sa.MetaData()
_CASES = sa.Table(
    "cases",
    _META,
    sa.Column("id", sa.Uuid(), primary_key=True),
    sa.Column("tenant_id", sa.Uuid(), nullable=False),
)
_FILES = sa.Table("files", _META, sa.Column("id", sa.Uuid(), primary_key=True))
_LINKS = sa.Table(
    "links",
    _META,
    sa.Column("id", sa.Integer(), primary_key=True),
    sa.Column("file_id", sa.Uuid(), nullable=False),
    sa.Column("record_type", sa.String(), nullable=False),
    sa.Column("record_id", sa.Uuid(), nullable=False),
)
_NOTES = sa.Table("notes", _META, sa.Column("key", sa.String(), primary_key=True))


def _links(tenant_id: UUID) -> sa.Select[tuple[UUID, str, UUID]]:
    return sa.select(_LINKS.c.file_id, _LINKS.c.record_type, _LINKS.c.record_id)


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Session:
    kind = SimpleNamespace(code="case", never_out="private")
    monkeypatch.setattr(private_records, "private_kinds", lambda: [(kind, _CASES)])
    monkeypatch.setattr(
        private_records, "names", lambda k, t: {"case", "made.case", "cases"}
    )
    monkeypatch.setattr(private_records, "_KEEPERS", {})
    engine = sa.create_engine("sqlite://")
    _META.create_all(engine)
    return Session(engine)


def _may_know(monkeypatch: pytest.MonkeyPatch, *known: UUID) -> Viewer:
    monkeypatch.setattr(
        dataset_query,
        "_ids_seen",
        lambda code, scope, viewer: [
            sa.select(_CASES.c.id).where(_CASES.c.id.in_(known)).correlate(None)
        ],
    )
    return Viewer(uuid4(), lambda right: True, STAFF)


def _case(db: Session) -> UUID:
    one = uuid4()
    db.execute(_CASES.insert().values(id=one, tenant_id=TENANT))
    return one


def _file(db: Session, *links: tuple[str, UUID]) -> UUID:
    one = uuid4()
    db.execute(_FILES.insert().values(id=one))
    for record_type, record_id in links:
        db.execute(
            _LINKS.insert().values(
                file_id=one, record_type=record_type, record_id=record_id
            )
        )
    return one


def _listed(db: Session, viewer: Viewer) -> set[UUID]:
    said = private_records.file_known(TENANT, viewer, _FILES.c.id, _links)
    return set(db.scalars(sa.select(_FILES.c.id).where(said)))


def test_a_file_of_a_hidden_record_is_not_listed_by_any_of_its_words(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    theirs, hidden = _case(db), _case(db)
    plain = _file(db, ("made.thing", uuid4()))
    loose = _file(db)
    known = _file(db, ("made.case", theirs))
    for word in ("made.case", "case", "cases"):
        _file(db, (word, hidden))
    # attached to an ordinary record as well: still of the hidden one
    _file(db, ("made.thing", uuid4()), ("made.case", hidden))
    # a record that is gone is not known either
    _file(db, ("made.case", uuid4()))
    viewer = _may_know(monkeypatch, theirs)
    assert _listed(db, viewer) == {plain, loose, known}


def test_a_file_kept_without_a_link_is_asked_about_too(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    hidden = _case(db)
    paper = _file(db)
    private_records.keeps_files(
        "made",
        lambda tenant_id: sa.select(
            sa.literal(paper, sa.Uuid()).label("file_id"),
            sa.literal("made.case").label("record_type"),
            sa.literal(hidden, sa.Uuid()).label("record_id"),
        ),
    )
    assert _listed(db, _may_know(monkeypatch)) == set()


def test_nothing_that_can_answer_means_no(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _file(db, ("made.case", _case(db)))
    viewer = _may_know(monkeypatch)
    monkeypatch.setattr(dataset_query, "_ids_seen", lambda *a: None)
    assert _listed(db, viewer) == set()


def test_a_message_is_shown_only_where_its_key_names_a_known_record(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    theirs, hidden = _case(db), _case(db)
    for key in (f"told:{theirs}", f"told:{hidden}", "told:", f"told:{uuid4()}"):
        db.execute(_NOTES.insert().values(key=key))
    viewer = _may_know(monkeypatch, theirs)
    said = private_records.named_in(_NOTES.c.key, "case", TENANT, viewer)
    assert list(db.scalars(sa.select(_NOTES.c.key).where(said))) == [f"told:{theirs}"]


def test_the_data_code_is_one_of_the_words() -> None:
    """A file link and a message say ``people.discipline_case``; the kind is
    ``discipline_case``. Asking by the kind's code alone would hide nothing."""
    from dotmac_kernel.doctype import kind_named
    from dotmac_people import records  # noqa: F401  (declares the kind)

    found = kind_named("discipline_case")
    assert found is not None
    assert "people.discipline_case" in private_records.names(*found)


@pytest.mark.parametrize("named", [(), (("Files", 2),)])
def test_a_private_record_changes_nothing_in_the_refusal(
    monkeypatch: pytest.MonkeyPatch, named: tuple[tuple[str, int], ...]
) -> None:
    """D-940: with and without a case, who may not know it reads the same."""
    from dotmac_kernel.recycle_bin import HIDDEN_REASON, DeletePreview, PreviewLine
    from dotmac_records import bin as records_bin

    lines = tuple(PreviewLine(*each) for each in named)
    monkeypatch.setattr(records_bin, "person_now", lambda *a: None)

    def said(found: tuple[PreviewLine, ...]) -> DeletePreview:
        monkeypatch.setattr(records_bin, "pointing_at", lambda *a: found)
        return records_bin._asked(
            None,  # type: ignore[arg-type]
            TENANT,
            None,  # type: ignore[arg-type]
            uuid4(),
            DeletePreview(),
            uuid4(),
        )

    with_case = said((*lines, HIDDEN_REASON))
    assert with_case.refused is not None
    assert with_case.refused.startswith("Other records still use this one")
    assert "super" not in with_case.refused
    if lines:
        assert with_case == said(lines)
