"""The list of versions a deploy screen offers."""

from __future__ import annotations

import pytest
from dotmac_release_catalog import ReleaseArtifact, Versions
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

DIGEST = "sha256:" + "a" * 64
IMAGE = f"registry.example/app@{DIGEST}"
COMMIT = "b" * 40


@pytest.fixture
def db():  # type: ignore[no-untyped-def]
    table = ReleaseArtifact.__table__
    engine = create_engine("sqlite://").execution_options(
        schema_translate_map={table.schema: None}
    )
    table.create(engine)
    with Session(engine) as session:
        yield session


def test_what_is_added_is_listed(db: Session) -> None:
    Versions().add(db, "erp", "1.0", IMAGE, COMMIT)
    (found,) = Versions().listed(db, "erp")
    assert (found.version, found.image, found.commit) == ("1.0", IMAGE, COMMIT)
    assert Versions().listed(db, "sub") == ()


def test_a_tag_and_a_repeat_are_refused(db: Session) -> None:
    with pytest.raises(ValueError):
        Versions().add(db, "erp", "1.0", "registry.example/app:latest", COMMIT)
    Versions().add(db, "erp", "1.0", IMAGE, COMMIT)
    with pytest.raises(ValueError, match="already listed"):
        Versions().add(db, "erp", "1.0", IMAGE, COMMIT)
