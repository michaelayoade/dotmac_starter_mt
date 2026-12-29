"""Is the database as far as the running code expects it to be?

The expected migration heads come from the Alembic config the app migrates with
(its ``version_locations``), so there is no second list of migration lines. The
database answers with ``alembic_version``. A head the database lacks means it is
behind. A revision the code does not know means it is ahead, as after going back
to a previous image, and that is not an error.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from dotmac_kernel.namespaces import KERNEL_MIGRATION_OWNER, MIGRATION_OWNER_LEDGER
from dotmac_kernel.planes import (
    ModulePlaneSelection,
    install_module_plane_selections,
    installed_module_plane_selections,
)
from dotmac_kernel.prerequisites import (
    PrerequisiteBinding,
    install_prerequisite_bindings,
    installed_bindings,
)

#: The version table is not there, or this login may not read it: the
#: migrations that make it readable have not run.
_UNMIGRATED = ("42P01", "42501")


@dataclass(frozen=True, slots=True)
class SchemaState:
    #: (module, expected revision) for each head the database lacks.
    behind: tuple[tuple[str, str], ...] = ()
    #: Modules whose database revisions this code does not know.
    ahead: tuple[str, ...] = ()
    #: False where nothing can be compared (not PostgreSQL).
    checked: bool = True


def _owner(revision: str) -> str | None:
    for owner in MIGRATION_OWNER_LEDGER:
        if owner.revision_pattern().match(revision):
            return owner.owner
    return None


def _names(value: str | Iterable[str] | None) -> tuple[str, ...]:
    if value is None:
        return ()
    return (value,) if isinstance(value, str) else tuple(value)


class ComposedLines:
    """The revision graph an Alembic config composes."""

    def __init__(
        self,
        config: Path,
        bindings: Sequence[PrerequisiteBinding] = (),
        planes: Sequence[ModulePlaneSelection] = (),
    ) -> None:
        from alembic.script import ScriptDirectory

        from dotmac_kernel.migrations import versions_dir
        from dotmac_kernel.migrations.gate import version_locations_from_ini

        locations = version_locations_from_ini(config)
        missing = [p for p in locations if not p.is_dir()]
        if missing or not locations:
            raise RuntimeError("the migration config names no readable locations")
        script = ScriptDirectory(
            str(versions_dir().parent),
            version_locations=[str(p) for p in locations],
        )
        # Revisions name what they depend on by effect, resolved as they load:
        # install the app's answers, as its env.py does, and put back the old.
        previous = installed_bindings(), installed_module_plane_selections()
        install_prerequisite_bindings(bindings)
        install_module_plane_selections(planes)
        try:
            self._revisions = {r.revision: r for r in script.walk_revisions()}
            self.heads = tuple(sorted(script.get_heads()))
        finally:
            install_prerequisite_bindings(previous[0])
            install_module_plane_selections(previous[1])
        labels = {
            label: r.revision
            for r in self._revisions.values()
            for label in r.branch_labels
        }
        self._below = {
            key: tuple(
                labels.get(name, name)
                for name in (*_names(r.down_revision), *_names(r.dependencies))
            )
            for key, r in self._revisions.items()
        }
        # Lines another line depends on: the version table drops their row when
        # a newer revision of the other line implies it.
        self._depended_on = {
            _owner(dependency)
            for key, r in self._revisions.items()
            for dependency in (labels.get(n, n) for n in _names(r.dependencies))
            if _owner(dependency) != _owner(key)
        } | {KERNEL_MIGRATION_OWNER.owner}

    def compare(self, database: Iterable[str]) -> SchemaState:
        rows = set(database)
        unknown = {r for r in rows if r not in self._revisions}
        applied: set[str] = set()
        stack = list(rows - unknown)
        while stack:
            revision = stack.pop()
            if revision not in applied:
                applied.add(revision)
                stack += self._below[revision]
        ahead = {_owner(r) for r in unknown}
        present = {_owner(r) for r in applied}
        behind = []
        for head in self.heads:
            if head in applied:
                continue
            owner = _owner(head)
            if owner in ahead:
                continue
            if unknown and owner not in present and owner in self._depended_on:
                continue  # an unknown revision may imply it
            name = owner or next(iter(self._revisions[head].branch_labels), "app")
            behind.append((name, head))
        return SchemaState(
            behind=tuple(sorted(behind)),
            ahead=tuple(sorted(o or "app" for o in ahead)),
        )


class SchemaCheck:
    """One app's comparison: made once, and again only while the answer is no."""

    def __init__(
        self,
        config: Path,
        bindings: Sequence[PrerequisiteBinding] = (),
        planes: Sequence[ModulePlaneSelection] = (),
    ) -> None:
        self.config = config
        self._composed = (config, tuple(bindings), tuple(planes))
        self.last: SchemaState | None = None
        self._lines: ComposedLines | None = None
        self._lock = threading.Lock()

    def state(self, db: Session | None = None) -> SchemaState:
        """``db``: a session that may read the version table; by default one of
        the deployment's own."""
        with self._lock:
            if self.last is not None and not self.last.behind:
                return self.last
            if db is not None:
                self.last = self._read(db)
            else:
                from dotmac_kernel.session_runtime import resolve_database_runtime

                with resolve_database_runtime().platform_session() as own:
                    self.last = self._read(own)
            return self.last

    def _read(self, db: Any) -> SchemaState:
        if db.get_bind().dialect.name != "postgresql":
            return SchemaState(checked=False)
        if self._lines is None:
            self._lines = ComposedLines(*self._composed)
        try:
            with db.begin_nested():
                rows = db.execute(
                    text("SELECT version_num FROM public.alembic_version")
                ).scalars()
                found = tuple(rows)
        except DBAPIError as error:
            if getattr(error.orig, "sqlstate", None) not in _UNMIGRATED:
                raise
            found = ()
        return self._lines.compare(found)


__all__ = ["ComposedLines", "SchemaCheck", "SchemaState"]
