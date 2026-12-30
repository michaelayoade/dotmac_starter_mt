"""The datasets the installed modules contribute.

A module lists its datasets in ``ModuleManifest.datasets``
(``dotmac_kernel.datasets``) and needs to know nothing of reporting.
"""

from __future__ import annotations

from datetime import UTC, tzinfo
from uuid import UUID

from dotmac_kernel.contributions import installed_datasets
from dotmac_kernel.datasets import (
    Dataset,
    DatasetPage,
    DatasetQuery,
    DatasetReader,
    RelatedColumns,
    Viewer,
)
from dotmac_kernel.display import load_display
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import get_spec
from sqlalchemy.orm import Session


def app_zone(db: Session, tenant_id: UUID) -> tzinfo:
    """The zone whose days a period counts. UTC in an app with no zone setting."""
    try:
        get_spec(SettingDomain.display, "timezone")
    except KeyError:
        return UTC
    return load_display(db, tenant_id).timezone


def datasets() -> tuple[Dataset, ...]:
    """The datasets the installed modules declare, by code; never one whose
    records never go outward."""
    return tuple(data for data in installed_datasets() if not data.never_out)


def _shaped(data: Dataset, viewer: Viewer | None) -> Dataset:
    """With the fields the person's organisation made itself."""
    shape = None if viewer is None else viewer.shape
    return data if shape is None else shape(data)


def find_dataset(code: str, viewer: Viewer | None = None) -> Dataset | None:
    found = next((item for item in datasets() if item.code == code), None)
    return None if found is None else _shaped(found, viewer)


def datasets_for(viewer: Viewer) -> tuple[Dataset, ...]:
    """The datasets this person may export and report on."""
    return tuple(
        _shaped(item, viewer) for item in datasets() if viewer.holds(item.permission)
    )


__all__ = [
    "Dataset",
    "DatasetPage",
    "DatasetQuery",
    "DatasetReader",
    "RelatedColumns",
    "Viewer",
    "datasets",
    "datasets_for",
    "find_dataset",
]
