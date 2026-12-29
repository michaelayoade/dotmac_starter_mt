"""The list of versions a deploy screen offers: published container images.

`Versions()` fits the list an app hands to its deploy screens; neither module
imports the other. An image is a digest-pinned reference and carries the commit
it was built from.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_release_catalog.identity import Digest, pinned_reference
from dotmac_release_catalog.models import ReleaseArtifact
from dotmac_release_catalog.service import publish_artifact
from dotmac_release_catalog.vocabulary import ArtifactKind

_MOST = 200


@dataclass(frozen=True, slots=True)
class Version:
    app: str
    version: str
    image: str
    commit: str
    added_at: datetime


class Versions:
    def listed(self, db: Session, app: str | None = None) -> Sequence[Version]:
        """Newest first. An image with no recorded commit cannot be deployed."""
        query = select(ReleaseArtifact).where(
            ReleaseArtifact.artifact_kind == ArtifactKind.CONTAINER_IMAGE.value,
            ReleaseArtifact.source_revision.is_not(None),
        )
        if app is not None:
            query = query.where(ReleaseArtifact.product_code == app)
        rows = db.execute(
            query.order_by(
                ReleaseArtifact.created_at.desc(), ReleaseArtifact.version.desc()
            ).limit(_MOST)
        ).scalars()
        return tuple(
            Version(
                row.product_code,
                row.version,
                row.artifact_ref,
                row.source_revision or "",
                row.created_at,
            )
            for row in rows
        )

    def add(
        self, db: Session, app: str, version: str, image: str, commit: str
    ) -> None:
        """Refuses with a `ValueError`: a tag, or what is already listed."""
        reference = pinned_reference(image)
        digest = Digest.parse(reference.rsplit("@", 1)[1])
        taken = db.execute(
            select(ReleaseArtifact.id).where(
                (ReleaseArtifact.digest == str(digest))
                | (
                    (ReleaseArtifact.product_code == app)
                    & (ReleaseArtifact.version == version)
                    & (
                        ReleaseArtifact.artifact_kind
                        == ArtifactKind.CONTAINER_IMAGE.value
                    )
                )
            )
        ).first()
        if taken is not None:
            raise ValueError("That version or image is already listed.")
        publish_artifact(
            db,
            product_code=app,
            version=version,
            artifact_kind=ArtifactKind.CONTAINER_IMAGE,
            digest=digest,
            artifact_ref=reference,
            source_revision=commit,
        )
