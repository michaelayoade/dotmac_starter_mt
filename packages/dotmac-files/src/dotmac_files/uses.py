"""Declared file uses: which types and sizes each kind of file may have.

A calling module declares each use once, at import, with ``register_file_uses``.
Every use becomes settings in the ``files`` domain that an administrator may
change; the declaration supplies the defaults and the limits no setting can lift.
``file_policy`` resolves the settings in force and returns the ``FilePolicy`` to
pass to ``prepare_upload``. Resolve it, end the transaction, then upload.

Declare ``unused_after_days`` only when every use of these files is recorded with
``attach_file``: a file with no link for that long is deleted by clean-up.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Final

from dotmac_kernel.cache import PlatformScope, Scope, TenantScope
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.keeping_times import keeping_setting
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from sqlalchemy.orm import Session

from dotmac_files.content import SUPPORTED_CSV_ENCODINGS
from dotmac_files.contracts import (
    CsvRules,
    FilePolicy,
    ForeignScopeFile,
    UnknownFileUse,
)
from dotmac_files.physical import (
    _MEDIA_BY_EXTENSION,
    MAX_VERIFIED_READ_BYTES,
    NEVER_UPLOADED_EXTENSIONS,
    OPT_IN_EXTENSIONS,
    RECOGNISED_EXTENSIONS,
)

SETTINGS_DOMAIN = SettingDomain("files")
_CODE = re.compile(r"[a-z][a-z0-9_]{0,39}\.[a-z][a-z0-9_]{0,39}")


@dataclass(frozen=True)
class FileUse:
    """One module's declaration of one kind of file."""

    code: str
    label: str
    extensions: tuple[str, ...]
    max_bytes: int
    #: The settings screen cannot raise the limit above this.
    max_bytes_ceiling: int = MAX_VERIFIED_READ_BYTES
    #: What an administrator may choose from; None: every recognised type.
    choosable: tuple[str, ...] | None = None
    csv_refuse_formulas: bool = True
    csv_encodings: tuple[str, ...] = ("utf-8",)
    #: The most lines a stored CSV of this use may have.
    csv_max_rows: int = 100_000
    #: Also prove an image or PDF complete, not only that it starts like one.
    check_content: bool = True
    #: Refused in the platform scope.
    tenant_only: bool = False
    #: 0: never cleaned up.
    unused_after_days: int = 0
    #: A file of this kind that no record uses any more may be removed after a
    #: keeping time somebody sets (months; 0, the start: kept always). Only for
    #: a kind whose every use is recorded with ``attach_file``.
    keeping_time: bool = False
    #: A permission somebody must also hold to download such a file, and a
    #: check only the use's owner can make. Both come on top of seeing the
    #: record that holds the file (`dotmac_files.access`).
    download_permission: str | None = None
    #: ``(db, *, scope, person_id, holds, file_id) -> bool``
    download_check: Callable[..., bool] | None = None

    def __post_init__(self) -> None:
        if not _CODE.fullmatch(self.code):
            raise ValueError("a file use code is lowercase 'module.purpose'")
        if not self.extensions or not set(self.extensions) <= self.permitted:
            raise ValueError(f"{self.code}: extensions must be recognised, non-empty")
        if not self.permitted <= RECOGNISED_EXTENSIONS - NEVER_UPLOADED_EXTENSIONS:
            raise ValueError(f"{self.code}: choosable names a type never uploaded")
        if not 1 <= self.max_bytes <= self.max_bytes_ceiling:
            raise ValueError(f"{self.code}: max_bytes must be from 1 to the ceiling")
        if not set(self.csv_encodings) <= set(SUPPORTED_CSV_ENCODINGS):
            raise ValueError(f"{self.code}: unsupported CSV encoding")
        if not 0 <= self.unused_after_days <= 3650:
            raise ValueError(f"{self.code}: unused_after_days is 0 to 3650")

    @property
    def permitted(self) -> frozenset[str]:
        if self.choosable is None:
            # A type a browser could run is taken only by a use that names it.
            return RECOGNISED_EXTENSIONS - NEVER_UPLOADED_EXTENSIONS - OPT_IN_EXTENSIONS
        return frozenset(self.choosable)


#: The extension point a module contributes its ``FileUse`` to (and lists
#: ``files`` in its dependencies).
FILE_USES_POINT: Final = "files.uses"

#: Which installed storage new uploads go to; empty: the first one installed.
STORAGE_PROVIDER: Final[SettingSpec[Any]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="storage_provider",
    value_type=SettingValueType("string"),
    default="",
    label="Storage for new files",
    description="The code of an installed storage. Empty: the first one.",
)
#: Files stored with no declared use have their own switch, off like the rest.
PURGE_WITHOUT_USE: Final[SettingSpec[Any]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="purge_without_use",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Files without a use: delete the bytes",
    description="Delete the stored bytes of files removed from every record.",
)
register_specs([STORAGE_PROVIDER, PURGE_WITHOUT_USE])


def _spec(use: FileUse, name: str, **fields: Any) -> SettingSpec[Any]:
    return SettingSpec(
        domain=SETTINGS_DOMAIN,
        key=f"{use.code}.{name}",
        **fields,
    )


def _list_within(permitted: Iterable[str]) -> Callable[[object], None]:
    allowed = frozenset(permitted)

    def validate(value: object) -> None:
        if (
            not isinstance(value, list | tuple)
            or not value
            or not all(isinstance(item, str) and item in allowed for item in value)
        ):
            raise ValueError(f"choose one or more of {sorted(allowed)}")

    validate.__qualname__ = f"list_within:{','.join(sorted(allowed))}"
    return validate


def _specs(use: FileUse) -> dict[str, SettingSpec[Any]]:
    specs = {
        "extensions": _spec(
            use,
            "extensions",
            value_type=SettingValueType("list"),
            default=list(use.extensions),
            label=f"{use.label}: allowed file types",
            description="Only these types can be stored for this use.",
            validator=_list_within(use.permitted),
        ),
        "max_bytes": _spec(
            use,
            "max_bytes",
            value_type=SettingValueType("integer"),
            default=use.max_bytes,
            label=f"{use.label}: largest file in bytes",
            description="A larger file is refused.",
            min_value=1,
            max_value=use.max_bytes_ceiling,
        ),
        "purge": _spec(
            use,
            "purge",
            value_type=SettingValueType("boolean"),
            default=False,
            label=f"{use.label}: delete the bytes",
            description="Delete the stored bytes of files removed from every record.",
        ),
    }
    if ".csv" in use.permitted:
        specs["csv_refuse_formulas"] = _spec(
            use,
            "csv_refuse_formulas",
            value_type=SettingValueType("boolean"),
            default=use.csv_refuse_formulas,
            label=f"{use.label}: refuse CSV formula cells",
            description="Refuse a CSV file with cells a spreadsheet would run.",
        )
        specs["csv_encodings"] = _spec(
            use,
            "csv_encodings",
            value_type=SettingValueType("list"),
            default=list(use.csv_encodings),
            label=f"{use.label}: accepted CSV encodings",
            description="A CSV file in another encoding is refused.",
            validator=_list_within(SUPPORTED_CSV_ENCODINGS),
        )
    # Only a module that declared clean-up offers it: an administrator may
    # change the age or switch it off, never switch it on for links-free files.
    if use.unused_after_days:
        specs["unused_after_days"] = _spec(
            use,
            "unused_after_days",
            value_type=SettingValueType("integer"),
            default=use.unused_after_days,
            label=f"{use.label}: delete after this many unused days (0: keep)",
            min_value=0,
            max_value=3650,
        )
    return specs


def keeping_spec(use: FileUse) -> SettingSpec[int]:
    """How long an unused file of this kind is kept; set on the keeping times
    page only, with the person's own code."""
    return keeping_setting(
        SETTINGS_DOMAIN,
        f"{use.code}.keep_unused_months",
        f"{use.label}: unused ones",
        "Months an unused file is kept before its bytes may be deleted. 0 keeps it.",
    )


def keeping_specs() -> tuple[SettingSpec[int], ...]:
    """The keeping times of the installed kinds that have one."""
    return tuple(keeping_spec(use) for use in file_uses() if use.keeping_time)


def declare_use_settings(uses: tuple[object, ...]) -> None:
    """Give every installed use its settings (the extension point's hook)."""
    for use in uses:
        assert isinstance(use, FileUse)  # the registry checked the type
        register_specs(list(_specs(use).values()))
        if use.keeping_time:
            register_specs([keeping_spec(use)])


def file_uses() -> tuple[FileUse, ...]:
    """The uses the installed modules contribute."""
    return tuple(
        use for use in active_contributions(FILE_USES_POINT) if isinstance(use, FileUse)
    )


def get_file_use(code: str) -> FileUse:
    for use in file_uses():
        if use.code == code:
            return use
    raise UnknownFileUse(f"no module declared the file use {code!r}")


def require_scope(use: FileUse, scope: Scope) -> None:
    if use.tenant_only and not isinstance(scope, TenantScope):
        raise ForeignScopeFile(f"{use.code} files belong to a tenant")


def media_types(extensions: Iterable[str]) -> frozenset[str]:
    return frozenset(_MEDIA_BY_EXTENSION[item] for item in extensions)


def _setting(db: Session, scope: Scope, use: FileUse, name: str) -> Any:
    if isinstance(scope, TenantScope):
        return resolve(db, _specs(use)[name], tenant_id=scope.tenant_id)
    if isinstance(scope, PlatformScope):
        return resolve(db, _specs(use)[name], tenant_id=None)
    raise TypeError(f"unsupported file scope {type(scope).__name__}")


def _resolved(db: Session, scope: Scope, spec: SettingSpec[Any]) -> Any:
    tenant_id = scope.tenant_id if isinstance(scope, TenantScope) else None
    return resolve(db, spec, tenant_id=tenant_id)


def storage_code(db: Session, *, scope: Scope) -> str:
    return str(_resolved(db, scope, STORAGE_PROVIDER) or "").strip()


def purge_enabled_uses(db: Session, *, scope: Scope) -> tuple[str, ...]:
    """The installed uses whose bytes may be deleted in this scope."""
    return tuple(
        use.code for use in file_uses() if bool(_setting(db, scope, use, "purge"))
    )


def purge_without_use(db: Session, *, scope: Scope) -> bool:
    return bool(_resolved(db, scope, PURGE_WITHOUT_USE))


def keep_unused_months(db: Session, *, scope: Scope, use_code: str) -> int:
    """0: kept always. Platform files have no keeping time."""
    use = get_file_use(use_code)
    if not use.keeping_time or not isinstance(scope, TenantScope):
        return 0
    return int(_resolved(db, scope, keeping_spec(use)))


def unused_after_days(db: Session, *, scope: Scope, use_code: str) -> int:
    use = get_file_use(use_code)
    if not use.unused_after_days:
        return 0
    return int(_setting(db, scope, use, "unused_after_days"))


def file_policy(db: Session, *, scope: Scope, use_code: str) -> FilePolicy:
    """The policy in force for one declared use in one scope."""
    use = get_file_use(use_code)
    require_scope(use, scope)
    extensions = _setting(db, scope, use, "extensions")
    csv = None
    if ".csv" in use.permitted:
        csv = CsvRules(
            encodings=tuple(_setting(db, scope, use, "csv_encodings")),
            refuse_formulas=bool(_setting(db, scope, use, "csv_refuse_formulas")),
            max_rows=use.csv_max_rows,
        )
    return FilePolicy(
        max_bytes=int(_setting(db, scope, use, "max_bytes")),
        allowed_extensions=frozenset(extensions),
        allowed_media_types=media_types(extensions),
        check_content=use.check_content,
        csv=csv,
        use_code=use.code,
    )


__all__ = [
    "SETTINGS_DOMAIN",
    "FileUse",
    "file_policy",
    "file_uses",
    "get_file_use",
    "FILE_USES_POINT",
    "declare_use_settings",
    "unused_after_days",
    "keep_unused_months",
    "keeping_spec",
    "keeping_specs",
]
