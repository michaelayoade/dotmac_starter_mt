"""What one signed image says about itself.

`/dotmac/deploy/` in the image holds `product.toml` (without `[image]`; the order
names the image), `compose.yml` and `release.json`:

    {"schema": "dotmac.release.v1",
     "revisions": {"r2": {"after": ["r1"], "previous_version_can_run": true}},
     "trial_companions": []}

`after` lists what a migration comes after. A missing or non-true mark means the
previous version cannot run once it is applied.

A healthy process is not a working app, so `product.toml` also declares real
checks, at least one of each kind:

    [[checks]]
    code = "sign-in"
    kind = "signin_page"          # or "database_page", "background_job"
    role = "app"
    command = ["python", "check.py", "signin"]

Each runs inside that role's container and passes by exiting 0. A background job
check runs one harmless job itself. No check may use a real person's login: the
engine passes no credential.

`product.toml` declares the values that are not secrets; only those may arrive
with an order. An image without the list takes no values:

    [[values]]
    name = "WORKERS"
    type = "integer"          # "text", "integer" or "boolean"
    default = "2"             # without one, someone has to give it
    restart = true            # for the screen; a deploy starts new containers
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from ..errors import PreconditionFailed, SpecError
from ..spec import ProductDeploymentSpec

IMAGE = re.compile(r"^[a-z0-9][a-z0-9./:_-]*@sha256:[0-9a-f]{64}$")
REVISION = re.compile(r"^[0-9a-f]{40}$")
VALUE_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
FACTS_PATH = "/dotmac/deploy"
REVISION_LABEL = "org.opencontainers.image.revision"


@dataclass(frozen=True, slots=True)
class Migrations:
    after: Mapping[str, tuple[str, ...]]
    safe: frozenset[str]

    def _closure(self, heads: tuple[str, ...]) -> set[str]:
        seen: set[str] = set()
        todo = list(heads)
        while todo:
            revision = todo.pop()
            if revision not in seen:
                seen.add(revision)
                todo.extend(self.after[revision])
        return seen

    @property
    def heads(self) -> tuple[str, ...]:
        inner = {parent for parents in self.after.values() for parent in parents}
        return tuple(sorted(set(self.after) - inner))

    def pending(self, database_heads: tuple[str, ...]) -> tuple[str, ...]:
        if unknown := sorted(set(database_heads) - set(self.after)):
            raise PreconditionFailed(
                f"the database is at revision(s) {unknown} that this version does "
                "not know. An older version runs only through go-back",
                code="unknown_database_revision",
            )
        return tuple(sorted(set(self.after) - self._closure(tuple(database_heads))))

    def previous_can_run(self, pending: tuple[str, ...]) -> bool:
        return all(revision in self.safe for revision in pending)


CHECK_KINDS = ("database_page", "signin_page", "background_job")


@dataclass(frozen=True, slots=True)
class Check:
    code: str
    kind: str
    role: str
    command: tuple[str, ...]


def _checks(declared: object, web: str, roles: tuple[str, ...]) -> tuple[Check, ...]:
    try:
        checks = tuple(
            Check(c["code"], c["kind"], c["role"], tuple(c["command"]))
            for c in declared  # type: ignore[attr-defined]
        )
        if not all(
            c.kind in CHECK_KINDS
            and c.role in roles
            and c.command
            and all(isinstance(part, str) for part in c.command)
            and (c.kind == "background_job" or c.role == web)
            for c in checks
        ):
            raise ValueError("check")
    except (KeyError, TypeError, ValueError):
        raise SpecError("a [[checks]] entry is malformed", where=FACTS_PATH) from None
    if missing := sorted(set(CHECK_KINDS) - {c.kind for c in checks}):
        raise SpecError(f"[[checks]] has no {missing} check", where=FACTS_PATH)
    return checks


VALUE_TYPES = {
    "text": re.compile(r"[^\x00-\x1f\x7f\x85\u2028\u2029]*"),
    "integer": re.compile(r"-?[0-9]+"),
    "boolean": re.compile(r"true|false"),
}


@dataclass(frozen=True, slots=True)
class Value:
    name: str
    type: str
    default: str | None
    restart: bool

    def accepts(self, text: object) -> bool:
        """One line of text of the declared type."""
        return isinstance(text, str) and bool(VALUE_TYPES[self.type].fullmatch(text))


def _values(declared: object, spec: ProductDeploymentSpec) -> tuple[Value, ...]:
    secret = {*spec.runtime_materials, spec.migration.owner_material}
    try:
        values = tuple(
            Value(v["name"], v["type"], v.get("default"), v["restart"])
            for v in declared  # type: ignore[attr-defined]
            if not set(v) - {"name", "type", "default", "restart"}
        )
        if (
            len(values) != len(declared)  # type: ignore[arg-type]
            or len({v.name for v in values}) != len(values)
            or not all(
                VALUE_NAME.match(v.name)
                and v.name not in secret
                and v.type in VALUE_TYPES
                and isinstance(v.restart, bool)
                and (v.default is None or v.accepts(v.default))
                for v in values
            )
        ):
            raise ValueError("values")
    except (AttributeError, KeyError, TypeError, ValueError):
        raise SpecError(
            "[[values]] is malformed, or names a secret", where=FACTS_PATH
        ) from None
    return values


@dataclass(frozen=True, slots=True)
class Release:
    image: str
    source_commit: str
    spec: ProductDeploymentSpec
    migrations: Migrations
    companions: tuple[str, ...]
    compose: Path
    checks: tuple[Check, ...] = ()
    values: tuple[Value, ...] = ()

    @property
    def volumes(self) -> frozenset[str]:
        """The declared volumes of the roles that run: where uploads live."""
        return frozenset(
            v.name for r in self.spec.roles if r.replicas for v in r.volumes
        )

    @property
    def web_roles(self) -> tuple[str, ...]:
        if self.spec.ingress is not None:
            return tuple(dict.fromkeys(r.role for r in self.spec.ingress.routes))
        return tuple(r.code for r in self.spec.roles if r.ready is not None)

    @property
    def worker_roles(self) -> tuple[str, ...]:
        web = self.web_roles
        return tuple(
            r.code for r in self.spec.roles if r.code not in web and r.replicas
        )


def load_release(folder: Path, *, image: str, source_commit: str) -> Release:
    """The facts copied out of the image into `folder`, checked against each other."""
    try:
        descriptor = tomllib.loads((folder / "product.toml").read_text("utf-8"))
        facts = json.loads((folder / "release.json").read_text("utf-8"))
        if facts["schema"] != "dotmac.release.v1":
            raise ValueError("schema")
        after = {
            str(name): tuple(str(p) for p in entry["after"])
            for name, entry in facts["revisions"].items()
        }
        safe = frozenset(
            name
            for name, entry in facts["revisions"].items()
            if entry.get("previous_version_can_run") is True
        )
        companions = tuple(str(c) for c in facts.get("trial_companions", ()))
        if any(parent not in after for ps in after.values() for parent in ps):
            raise ValueError("a migration comes after one that is not listed")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise SpecError(
            f"the release facts in the image cannot be read: {type(exc).__name__}",
            where=FACTS_PATH,
        ) from None
    if "image" in descriptor:
        raise SpecError(
            "product.toml in an image may not name an image; the order does",
            where=FACTS_PATH,
        )
    descriptor["image"] = {"reference": image, "source_revision": source_commit}
    declared = descriptor.pop("checks", ())
    table = descriptor.pop("values", ())
    spec = ProductDeploymentSpec.from_document(descriptor, source=FACTS_PATH)
    migrations = Migrations(after, safe)
    if tuple(sorted(spec.migration.expected_heads)) != migrations.heads:
        raise SpecError(
            "expected_heads and release.json disagree on the heads", where=FACTS_PATH
        )
    if not (folder / "compose.yml").is_file():
        raise SpecError("the image carries no compose.yml", where=FACTS_PATH)
    release = Release(
        image, source_commit, spec, migrations, companions, folder / "compose.yml"
    )
    if len(release.web_roles) != 1:
        raise SpecError(
            "exactly one role must serve pages in this version", where=FACTS_PATH
        )
    roles = tuple(r.code for r in spec.roles if r.replicas)
    return replace(
        release,
        checks=_checks(declared, release.web_roles[0], roles),
        values=_values(table, spec),
    )
