#!/usr/bin/env python3
"""Write the post-release record a release workflow leaves behind.

## Why this exists

A release workflow writes the TAG. It does not write the RECORD, and the
repository has four ledgers that a module publication affects when the tag
lands:

1. ``docs/inventories/declared-publication-baseline.json`` — the ``unpublished``
   map excusing a distribution whose declared version has no verified publication.
   Publishing means REMOVING that row.
2. ``RELEASED_TAGS`` in ``tests/architecture/test_released_migrations.py`` —
   ``tag -> (distribution, commit, {migration: sha256})``, which holds released
   migration bytes immutable. Publishing a module with a lineage means ADDING
   that entry and removing each newly immutable filename from ``UNRELEASED`` in
   the same file. A migration cannot remain both released and editable.
3. ``docs/inventories/module-release-verifications.json`` — the annotated tag
   object, peeled source commit and SHA-256 of the exact build-once wheel carried
   into registry verification. Consumers can pin this checked-in producer
   record instead of trusting a copied digest.
4. ``tests/architecture/published_source_drift_baseline.json`` — the census of
   published source trees. A newly tagged declared version changes this census;
   regenerate it with the canonical renderer, preserving surviving dispositions.

Miss a required record and the tag-backed architecture gates fail, so ``main``
is red from the instant of the tag
until a human remembers. Between 2026-08-21 and 2026-08-22 that happened FOUR
times — twice for the same distribution, one version apart. The fourth left
four open pull requests red at once, and each presented as *that branch* being
broken rather than as ``main`` being broken, which is what made it expensive.

The tests state the rule verbatim. Nothing enforced it. This script is the
enforcement: the workflow calls it right after tagging, so the record is
mechanical rather than remembered.

## What it does NOT do

It does not decide anything. It removes a row that a tag has already made
false, and records digests read from that tag. On a distribution's first
enrolment it records EVERY published tag already visible in the repository,
then enrols that lineage in every migration-history map. That distinction is
load-bearing: a module can be published before this guard monitors it, and
recording only the newest tag would immediately fail the bidirectional tag
oracle. The history is derived only from peeled tags, package identity and the
migration prefix carried by the reviewed release inputs. It refuses when the
requested tag does not exist or the declared version and tag disagree. A
missing ledger row is a no-op so a partial repair can converge.

The 120 pre-cutover governed module tags have a separate legacy-unverified
baseline of real annotated-tag coordinates, not fabricated wheel hashes. A
new tag must instead have one fully validated verification row. The CI gate
requires every live governed tag in exactly one of those disjoint inventories
and compares both tag object and peeled commit; neither class may substitute
for the other as evidence of verified registry bytes.

It also REFUSES rather than skipping when it cannot tell where a release's
migrations are. ``--package-dir`` and ``--no-lineage`` are mutually
exclusive and one is required, and a supplied path is checked for shape,
for naming this distribution, for being readable at the tag, and for
carrying this distribution's lineage -- four separate refusals, because
``git ls-tree`` exits 0 and prints nothing for a path that does not exist,
so a typo and 'no migrations' were previously the same empty dict.

It is deliberately runnable BY HAND for repair: the same command that the
workflow runs closes an older gap, which is how the a11 and a12 records were
reconstructed.

## Text, not a round-trip

The JSON ledger is edited as TEXT. Re-serialising it with ``json.dumps``
rewrites every non-ASCII character in the ``$comment`` prose to a ``\\uXXXX``
escape, which turns a five-line removal into a fifteen-line diff touching
paragraphs the change has no business touching.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.util
import json
import re
import subprocess
import sys
from fnmatch import fnmatch
from pathlib import Path
from typing import Final, cast

REPO_ROOT = Path(__file__).resolve().parents[1]
LEDGER = REPO_ROOT / "docs" / "inventories" / "declared-publication-baseline.json"
RELEASED_TAGS_MODULE = (
    REPO_ROOT / "tests" / "architecture" / "test_released_migrations.py"
)
SOURCE_DRIFT_BASELINE = (
    REPO_ROOT / "tests" / "architecture" / "published_source_drift_baseline.json"
)
KERNEL_AUTHORIZATION = REPO_ROOT / ".github" / "kernel-release-authorization.json"
KERNEL_VERIFICATIONS = (
    REPO_ROOT / "docs" / "inventories" / "kernel-release-verifications"
)
MODULE_RELEASE_VERIFICATIONS = (
    REPO_ROOT / "docs" / "inventories" / "module-release-verifications.json"
)
MODULE_RELEASE_LEGACY = (
    REPO_ROOT / "docs" / "inventories" / "module-release-legacy-unverified.json"
)
MODULE_RELEASE_ALLOWLIST = REPO_ROOT / ".github" / "release-modules.json"

#: Where a distribution's migrations live inside its package, if it has any.
_MIGRATIONS = "src/{import_name}/migrations/versions"


PUBLICATION_RECORDS = (
    REPO_ROOT / "docs" / "inventories" / "foundation-publication-records.json"
)
PUBLICATION_RECORDS_SCHEMA = "dotmac.foundation.publication-records.v1"
PUBLICATION_GATES = ("lane3_rehearsal", "gate2_evidence")


class ReleaseRecordError(RuntimeError):
    """The record cannot be written, and guessing is not an option."""


def _local_script(name: str):
    # Keep this dynamically loaded dependency visible to ReleaseAuthority.v1's
    # literal-path closure, so its renderer bytes are authorized with the writer.
    path = REPO_ROOT / (
        "scripts/published_source_drift.py"
        if name == "published_source_drift"
        else f"scripts/{name}.py"
    )
    spec = importlib.util.spec_from_file_location(f"_release_record_{name}", path)
    if spec is None or spec.loader is None:
        raise ReleaseRecordError(f"cannot load the local {name} script")
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolves a class's annotations through its registered module.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _render_source_drift_baseline() -> str:
    source_drift = _local_script("published_source_drift")
    # Imported defaults describe the helper's checkout, which need not be the
    # recorder's repository or baseline (notably in synthetic fixtures).
    source_drift.REPO_ROOT = REPO_ROOT
    source_drift.BASELINE_PATH = SOURCE_DRIFT_BASELINE
    return source_drift.render_baseline()


def _git(*args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True
    )
    if result.returncode != 0:
        raise ReleaseRecordError(
            f"git {' '.join(args)} failed: {result.stderr.strip() or 'no stderr'}"
        )
    return result.stdout


def tag_commit(tag: str) -> str:
    """The exact peeled commit a tag points at."""
    return _git("rev-parse", f"{tag}^{{commit}}").strip()


def annotated_tag_object(tag: str) -> str:
    """The immutable annotated-tag object, never only its peeled commit."""
    object_type = _git("cat-file", "-t", tag).strip()
    object_id = _git("rev-parse", tag).strip()
    if object_type != "tag" or re.fullmatch(r"[0-9a-f]{40}", object_id) is None:
        raise ReleaseRecordError(
            f"{tag} is not an annotated tag with a canonical object id"
        )
    return object_id


_DISTRIBUTION = re.compile(r"dotmac-[a-z0-9]+(?:-[a-z0-9]+)*\Z")
_VERSION = re.compile(
    r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
    r"(?:(?:a|b|rc)(?:0|[1-9][0-9]*))?\Z"
)
_GIT_OBJECT = re.compile(r"[0-9a-f]{40}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_DECIMAL = re.compile(r"[0-9]+\Z")
#: The release-authority digest format (``scripts/release_authority.py``'s
#: ``_DIGEST_RE``), duplicated here rather than imported: this module must
#: stay independently loadable (``importlib`` loads it standalone in tests
#: and via ``_local_script``), and the two representations of "a release
#: authority digest" would drift silently if only one carried the check.
_AUTHORITY_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")

#: The one canonical shape of a governed module release tag's annotated
#: message. Both `release-module.yml` and `recover-module-release.yml` write
#: this exact JSON line via `scripts/tag_module_release.py`, which is the
#: single owner of both rendering and parsing it — a tag body is never free
#: text again.
#:
#: v1 gained ``release_authority_digest`` in place (no tag with this schema
#: has ever been emitted — no module release has landed since #754 — so this
#: is an in-place extension of v1, not a v2 migration). It names the exact
#: release-authority surface (``scripts/release_authority.py``'s closure over
#: both release workflows) that was active on the checkout which cut this
#: tag, so a tag minted under a stale or tampered authority is provably
#: distinguishable from one minted under the reviewed one.
MODULE_RELEASE_TAG_EVIDENCE_SCHEMA = "ModuleReleaseTagEvidence.v1"
_TAG_EVIDENCE_KEYS = {
    "schema",
    "distribution",
    "version",
    "wheel_filename",
    "wheel_sha256",
    "verification_run_id",
    "source_run_id",
    "release_authority_digest",
    "smoke_dependency_wheels",
}


def canonical_smoke_dependency_wheels(value: object) -> list[dict[str, str]]:
    """The exact first-party wheels the pre-publish smoke installed.

    A non-empty list of ``{"filename", "sha256"}`` objects, unique by
    filename and already sorted by it — the canonical form is required, never
    repaired, so two renderings of one set cannot differ.
    """
    if not isinstance(value, list) or not value:
        raise ReleaseRecordError("smoke_dependency_wheels must be a non-empty list")
    wheels: list[dict[str, str]] = []
    for item in value:
        if (
            not isinstance(item, dict)
            or set(item) != {"filename", "sha256"}
            or not isinstance(item["filename"], str)
            or not item["filename"].endswith(".whl")
            or "/" in item["filename"]
            or not isinstance(item["sha256"], str)
            or not _SHA256.fullmatch(item["sha256"])
        ):
            raise ReleaseRecordError(
                "each smoke dependency wheel needs exactly a .whl filename and a "
                "lowercase 64-hex sha256"
            )
        wheels.append({"filename": item["filename"], "sha256": item["sha256"]})
    names = [wheel["filename"] for wheel in wheels]
    if names != sorted(names) or len(set(names)) != len(names):
        raise ReleaseRecordError(
            "smoke_dependency_wheels must be unique and sorted by filename"
        )
    return wheels


def render_module_release_tag_evidence(
    *,
    distribution: str,
    version: str,
    wheel_filename: str,
    wheel_sha256: str,
    verification_run_id: str,
    source_run_id: str,
    release_authority_digest: str,
    smoke_dependency_wheels: list[dict[str, str]],
) -> str:
    """The one line of canonical JSON a governed module release tag carries.

    Keys sorted, ASCII-only, comma/colon separators with no padding, and no
    trailing whitespace or newline — `parse_module_release_tag_evidence` below
    refuses anything that does not reproduce this exact byte string, so
    canonical-ness is enforced by round-trip rather than by convention.

    ``source_run_id`` names the run that BUILT and PUBLISHED the wheel: for a
    normal release it equals ``verification_run_id``; for a recovery it is the
    original failed run whose artifact is being retroactively verified.

    ``release_authority_digest`` is the ``sha256:``-prefixed digest of the
    release-authority surface active on the checkout that cut this tag
    (``scripts/release_authority.py``'s ``authority_digest``).
    """
    if not _SHA256.fullmatch(wheel_sha256):
        raise ReleaseRecordError(
            "module release tag evidence requires a lowercase 64-hex wheel digest"
        )
    if not _DECIMAL.fullmatch(verification_run_id):
        raise ReleaseRecordError(
            "module release tag evidence requires a decimal verification_run_id"
        )
    if not _DECIMAL.fullmatch(source_run_id):
        raise ReleaseRecordError(
            "module release tag evidence requires a decimal source_run_id"
        )
    if not _AUTHORITY_DIGEST.fullmatch(release_authority_digest):
        raise ReleaseRecordError(
            "module release tag evidence requires a sha256: release authority digest"
        )
    if not _wheel_filename(wheel_filename, distribution=distribution, version=version):
        raise ReleaseRecordError(
            f"module release tag evidence wheel {wheel_filename!r} does not "
            f"bind {distribution} {version}"
        )
    payload = {
        "schema": MODULE_RELEASE_TAG_EVIDENCE_SCHEMA,
        "distribution": distribution,
        "version": version,
        "wheel_filename": wheel_filename,
        "wheel_sha256": wheel_sha256,
        "verification_run_id": verification_run_id,
        "source_run_id": source_run_id,
        "release_authority_digest": release_authority_digest,
        "smoke_dependency_wheels": canonical_smoke_dependency_wheels(
            smoke_dependency_wheels
        ),
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def parse_module_release_tag_evidence(message: str) -> dict[str, str]:
    """Strictly parse a tag's annotated message as canonical evidence.

    Refuses non-canonical bytes (wrong key order, extra whitespace, non-ASCII
    escapes chosen differently, a trailing newline not already stripped),
    extra or missing keys, and the wrong schema — by re-rendering the parsed
    fields and requiring a byte-for-byte match, so there is exactly one way to
    pass this check rather than a parser that is more lenient than the writer.
    """
    if message.endswith("\n"):
        message = message[: -len("\n")]
    if "\n" in message:
        raise ReleaseRecordError("module release tag evidence must be exactly one line")
    try:
        payload = json.loads(message)
    except json.JSONDecodeError as exc:
        raise ReleaseRecordError(
            "module release tag evidence is not valid JSON"
        ) from exc
    if not isinstance(payload, dict) or set(payload) != _TAG_EVIDENCE_KEYS:
        raise ReleaseRecordError("module release tag evidence has the wrong keys")
    if payload.get("schema") != MODULE_RELEASE_TAG_EVIDENCE_SCHEMA:
        raise ReleaseRecordError("module release tag evidence has the wrong schema")
    fields = {
        key: payload[key]
        for key in ("distribution", "version", "wheel_filename", "wheel_sha256")
    }
    run_id = payload["verification_run_id"]
    source_run_id = payload["source_run_id"]
    authority_digest = payload["release_authority_digest"]
    if (
        not all(isinstance(value, str) for value in fields.values())
        or not isinstance(run_id, str)
        or not isinstance(source_run_id, str)
        or not isinstance(authority_digest, str)
    ):
        raise ReleaseRecordError(
            "module release tag evidence fields must all be strings"
        )
    canonical = render_module_release_tag_evidence(
        distribution=fields["distribution"],
        version=fields["version"],
        wheel_filename=fields["wheel_filename"],
        wheel_sha256=fields["wheel_sha256"],
        verification_run_id=run_id,
        source_run_id=source_run_id,
        release_authority_digest=authority_digest,
        smoke_dependency_wheels=canonical_smoke_dependency_wheels(
            payload["smoke_dependency_wheels"]
        ),
    )
    if canonical != message:
        raise ReleaseRecordError("module release tag evidence is not canonical JSON")
    return {
        **fields,
        "verification_run_id": run_id,
        "source_run_id": source_run_id,
        "release_authority_digest": authority_digest,
        "smoke_dependency_wheels": payload["smoke_dependency_wheels"],
    }


def annotated_tag_message(tag: str) -> str:
    """The exact annotated-tag body, read from the tag OBJECT, never a ref.

    ``git cat-file tag <object>`` prints headers, a blank line, then the
    message; git appends exactly one trailing newline to a tag message it
    stores, which is stripped here exactly once so callers see the bytes the
    tagger actually supplied.
    """
    object_id = annotated_tag_object(tag)
    body = _git("cat-file", "tag", object_id)
    _, separator, message = body.partition("\n\n")
    if not separator:
        raise ReleaseRecordError(f"{tag} tag object has no message body")
    if message.endswith("\n"):
        message = message[: -len("\n")]
    return message


def _json_without_duplicate_keys(text: str, *, name: str) -> object:
    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ReleaseRecordError(f"{name} repeats JSON key {key!r}")
            result[key] = value
        return result

    try:
        return json.loads(text, object_pairs_hook=unique)
    except json.JSONDecodeError as exc:
        raise ReleaseRecordError(f"{name} is invalid JSON") from exc


def module_release_targets() -> set[str]:
    """Current governed module distributions, not kernel/UI/connector lanes."""
    try:
        document = _json_without_duplicate_keys(
            MODULE_RELEASE_ALLOWLIST.read_text(encoding="utf-8"),
            name="module release allowlist",
        )
    except OSError as exc:
        raise ReleaseRecordError("module release allowlist is unreadable") from exc
    if not isinstance(document, dict) or not isinstance(document.get("modules"), dict):
        raise ReleaseRecordError("module release allowlist has no modules map")
    modules = document["modules"]
    if any(
        not isinstance(name, str) or not _DISTRIBUTION.fullmatch(name)
        for name in modules
    ):
        raise ReleaseRecordError("module release allowlist has a malformed owner")
    return set(modules)


#: Modules taken out of the release allowlist whose tags exist. Their tags stay
#: in the evidence inventory (the legacy file is frozen), so tag history still
#: governs them. They can't publish or gain a verified row, and a new tag of
#: one is refused as missing from the inventory.
RETIRED_MODULE_DISTRIBUTIONS: Final = frozenset(
    {"dotmac-finance", "dotmac-service-catalog"}
)

#: The verified releases of retired modules, one tag each, tag -> distribution.
#: The ledger is history and keeps their rows, so it must go on reading them
#: once the module is off the allowlist; otherwise no module could be recorded.
#: Only these exact tags: any other row of such a module is refused, and none of
#: these can be written anew.
RETIRED_VERIFIED_RELEASES: Final = {"dotmac-finance-v0.2.0a1": "dotmac-finance"}


def _coordinate(tag: str, *, targets: set[str]) -> tuple[str, str]:
    if not isinstance(tag, str):
        raise ReleaseRecordError("module release tag must be a string")
    matching = [name for name in targets if tag.startswith(f"{name}-v")]
    if len(matching) != 1:
        raise ReleaseRecordError(f"{tag!r} is not one governed module tag")
    distribution = matching[0]
    version = tag.removeprefix(f"{distribution}-v")
    if not _VERSION.fullmatch(version) or tag != f"{distribution}-v{version}":
        raise ReleaseRecordError(f"{tag!r} has a noncanonical module version")
    return distribution, version


def _wheel_filename(filename: object, *, distribution: str, version: str) -> bool:
    if not isinstance(filename, str):
        return False
    stem = re.escape(f"{distribution.replace('-', '_')}-{version}")
    return bool(
        re.fullmatch(
            rf"{stem}(?:-[0-9][A-Za-z0-9_]*)?-[A-Za-z0-9_.]+-[A-Za-z0-9_.]+-[A-Za-z0-9_.]+\.whl",
            filename,
        )
    )


def parse_module_release_verifications(
    text: str, *, targets: set[str] | None = None
) -> dict[str, dict[str, object]]:
    """Validate the complete v1 document before an append or CI comparison."""
    governed = module_release_targets() if targets is None else targets
    document = _json_without_duplicate_keys(text, name="module verifications")
    if (
        not isinstance(document, dict)
        or set(document) != {"$comment", "schema", "releases"}
        or not isinstance(document["$comment"], str)
        or document["schema"] != "ModuleReleaseVerifications.v1"
        or not isinstance(document["releases"], list)
    ):
        raise ReleaseRecordError(
            "module release verification ledger has the wrong schema"
        )
    seen: dict[str, dict[str, object]] = {}
    identities: set[tuple[str, str]] = set()
    keys = {
        "distribution",
        "version",
        "tag",
        "tag_object",
        "peeled_commit",
        "status",
        "pinnable",
        "sha256",
        "verification_run_id",
        "source_run_id",
        "release_authority_digest",
        "adopting_run_id",
        "smoke_dependency_wheels",
    }
    for row in document["releases"]:
        if not isinstance(row, dict) or set(row) != keys:
            raise ReleaseRecordError("module verification row has wrong keys")
        if not isinstance(row["verification_run_id"], str) or not _DECIMAL.fullmatch(
            row["verification_run_id"]
        ):
            raise ReleaseRecordError(
                f"module verification {row.get('tag')} has an invalid "
                "verification_run_id"
            )
        if not isinstance(row["source_run_id"], str) or not _DECIMAL.fullmatch(
            row["source_run_id"]
        ):
            raise ReleaseRecordError(
                f"module verification {row.get('tag')} has an invalid source_run_id"
            )
        if not isinstance(
            row["release_authority_digest"], str
        ) or not _AUTHORITY_DIGEST.fullmatch(row["release_authority_digest"]):
            raise ReleaseRecordError(
                f"module verification {row.get('tag')} has an invalid "
                "release_authority_digest"
            )
        row["smoke_dependency_wheels"] = canonical_smoke_dependency_wheels(
            row["smoke_dependency_wheels"]
        )
        adopting = row["adopting_run_id"]
        if adopting is not None and (
            not isinstance(adopting, str)
            or not _DECIMAL.fullmatch(adopting)
            or adopting == row["verification_run_id"]
        ):
            # null for a tag its own run created; otherwise the DIFFERENT
            # recovery run that adopted a tag the original run had written.
            raise ReleaseRecordError(
                f"module verification {row.get('tag')} has an invalid "
                "adopting_run_id"
            )
        tag = row["tag"]
        retired = RETIRED_VERIFIED_RELEASES.get(tag) if isinstance(tag, str) else None
        distribution, version = _coordinate(
            tag, targets=governed if retired is None else governed | {retired}
        )
        if row["distribution"] != distribution or row["version"] != version:
            raise ReleaseRecordError(
                f"module verification {tag} has mismatched identity"
            )
        if (
            not isinstance(row["tag_object"], str)
            or not _GIT_OBJECT.fullmatch(row["tag_object"])
            or not isinstance(row["peeled_commit"], str)
            or not _GIT_OBJECT.fullmatch(row["peeled_commit"])
            or row["status"] != "released"
            or row["pinnable"] is not True
        ):
            raise ReleaseRecordError(
                f"module verification {tag} has invalid coordinates"
            )
        hashes = row["sha256"]
        if not isinstance(hashes, dict) or len(hashes) != 1:
            raise ReleaseRecordError(
                f"module verification {tag} requires one wheel digest"
            )
        filename, digest = next(iter(hashes.items()))
        if (
            not _wheel_filename(filename, distribution=distribution, version=version)
            or not isinstance(digest, str)
            or not _SHA256.fullmatch(digest)
        ):
            raise ReleaseRecordError(
                f"module verification {tag} has invalid wheel digest"
            )
        identity = (distribution, version)
        if tag in seen or identity in identities:
            raise ReleaseRecordError(f"duplicate module verification {tag}")
        seen[tag] = row
        identities.add(identity)
    return seen


def require_module_release_verifications_append_only(
    base_text: str, head_text: str, *, targets: set[str] | None = None
) -> None:
    """Rows accepted at the immutable base stay in the same slots, unchanged.

    New verified rows may append. Reordering is refused as well as mutation or
    deletion: a list rewrite is not an append-only release history.
    """
    governed = module_release_targets() if targets is None else targets
    parse_module_release_verifications(base_text, targets=governed)
    parse_module_release_verifications(head_text, targets=governed)
    base = cast(
        dict[str, object],
        _json_without_duplicate_keys(base_text, name="base module verifications"),
    )
    head = cast(
        dict[str, object],
        _json_without_duplicate_keys(head_text, name="head module verifications"),
    )
    original = cast(list[object], base["releases"])
    proposed = cast(list[object], head["releases"])
    if len(proposed) < len(original) or proposed[: len(original)] != original:
        raise ReleaseRecordError(
            "module release verification history was deleted, reordered or mutated"
        )


def parse_legacy_module_tags(
    text: str, *, targets: set[str] | None = None
) -> dict[str, dict[str, str]]:
    """Historical tag coordinates only; never a verified/pinnable wheel."""
    governed = module_release_targets() if targets is None else targets
    governed = governed | RETIRED_MODULE_DISTRIBUTIONS
    document = _json_without_duplicate_keys(text, name="legacy module tags")
    if (
        not isinstance(document, dict)
        or set(document) != {"$comment", "schema", "cutover_source_commit", "tags"}
        or not isinstance(document["$comment"], str)
        or document["schema"] != "ModuleReleaseLegacyUnverified.v1"
        or not isinstance(document["cutover_source_commit"], str)
        or not _GIT_OBJECT.fullmatch(document["cutover_source_commit"])
        or not isinstance(document["tags"], list)
    ):
        raise ReleaseRecordError("legacy module tag baseline has the wrong schema")
    seen: dict[str, dict[str, str]] = {}
    for row in document["tags"]:
        if not isinstance(row, dict) or set(row) != {
            "tag",
            "tag_object",
            "peeled_commit",
        }:
            raise ReleaseRecordError("legacy module tag row has wrong keys")
        tag = row["tag"]
        _coordinate(tag, targets=governed)
        if (
            not isinstance(row["tag_object"], str)
            or not _GIT_OBJECT.fullmatch(row["tag_object"])
            or not isinstance(row["peeled_commit"], str)
            or not _GIT_OBJECT.fullmatch(row["peeled_commit"])
        ):
            raise ReleaseRecordError(f"legacy module tag {tag} has invalid coordinates")
        if tag in seen:
            raise ReleaseRecordError(f"duplicate legacy module tag {tag}")
        seen[tag] = row
    return seen


def live_module_tag_refs(
    *, targets: set[str] | None = None
) -> dict[str, tuple[str, str]]:
    """Use the same complete local Git tag oracle as the release-history gate."""
    governed = module_release_targets() if targets is None else targets
    governed = governed | RETIRED_MODULE_DISTRIBUTIONS
    if _git("rev-parse", "--is-shallow-repository").strip() != "false":
        raise ReleaseRecordError("module tag oracle is shallow or unavailable")
    rows = _git(
        "for-each-ref",
        "--format=%(refname:short)|%(objecttype)|%(objectname)|%(*objectname)",
        "refs/tags",
    ).splitlines()
    live: dict[str, tuple[str, str]] = {}
    for line in rows:
        fields = line.split("|")
        if len(fields) != 4:
            raise ReleaseRecordError("module tag oracle returned a malformed ref")
        tag, kind, tag_object, commit = fields
        if not any(tag.startswith(f"{name}-v") for name in governed):
            continue
        _coordinate(tag, targets=governed)
        if (
            kind != "tag"
            or not _GIT_OBJECT.fullmatch(tag_object)
            or not _GIT_OBJECT.fullmatch(commit)
        ):
            raise ReleaseRecordError(f"module tag {tag} is not an annotated commit tag")
        live[tag] = (tag_object, commit)
    return live


def live_module_tag_evidence(
    tags: set[str],
) -> dict[str, dict[str, str]]:
    """Read and strictly parse each verified tag's OWN annotated message.

    Never a lightweight/moving ref: ``annotated_tag_message`` reads the tag
    OBJECT body via ``git cat-file tag``, so a tag whose message was somehow
    replaced without moving the object id would still be caught by the
    object-id comparison this function's caller already performs.
    """
    return {
        tag: parse_module_release_tag_evidence(annotated_tag_message(tag))
        for tag in tags
    }


def _release_authority_history() -> set[str]:
    """Every digest the release-authority ledger has ever declared active.

    Read from the checked-in ledger via ``release_authority.py``'s own strict
    parser, never re-derived here — this module never re-implements the
    ledger's schema rules.
    """
    authority = _local_script("release_authority")
    ledger_path = REPO_ROOT / authority.LEDGER_PATH
    try:
        ledger_text = ledger_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ReleaseRecordError(
            f"release authority ledger is unreadable at {authority.LEDGER_PATH}"
        ) from exc
    try:
        ledger = authority.parse_authority_ledger(ledger_text)
    except authority.ReleaseAuthorityError as failure:
        raise ReleaseRecordError(
            f"release authority ledger is malformed: {failure}"
        ) from failure
    return set(ledger["history"])


def validate_module_release_inventory(
    verified_text: str,
    legacy_text: str,
    *,
    live: dict[str, tuple[str, str]] | None = None,
    evidence: dict[str, dict[str, str]] | None = None,
    targets: set[str] | None = None,
    authority_history: set[str] | None = None,
) -> None:
    """Every governed tag is in exactly one immutable, typed evidence class."""
    governed = module_release_targets() if targets is None else targets
    verified = parse_module_release_verifications(verified_text, targets=governed)
    legacy = parse_legacy_module_tags(legacy_text, targets=governed)
    refs = live_module_tag_refs(targets=governed) if live is None else live
    overlap = set(verified) & set(legacy)
    if overlap:
        raise ReleaseRecordError(
            f"verified/legacy module tag overlap: {sorted(overlap)}"
        )
    missing = set(refs) - set(verified) - set(legacy)
    stale = (set(verified) | set(legacy)) - set(refs)
    if missing or stale:
        raise ReleaseRecordError(
            "module verification tag inventory differs: "
            f"missing={sorted(missing)}, stale={sorted(stale)}"
        )
    for tag, row in {**verified, **legacy}.items():
        if refs[tag] != (row["tag_object"], row["peeled_commit"]):
            raise ReleaseRecordError(
                f"module tag {tag} object or peeled commit changed"
            )

    # Legacy tags predate the tag-evidence contract and carry only real tag
    # coordinates (checked above) — never a wheel digest to prove. Every
    # VERIFIED row must instead be provable against the tag's own embedded
    # evidence: identity, the single recorded wheel digest, and the run that
    # performed the registry verification.
    proofs = live_module_tag_evidence(set(verified)) if evidence is None else evidence
    for tag, row in verified.items():
        proof = proofs.get(tag)
        if proof is None:
            raise ReleaseRecordError(f"module tag {tag} has no readable evidence")
        if (
            proof["distribution"] != row["distribution"]
            or proof["version"] != row["version"]
        ):
            raise ReleaseRecordError(f"module tag {tag} evidence identity mismatch")
        filename, digest = next(iter(row["sha256"].items()))
        if proof["wheel_filename"] != filename or proof["wheel_sha256"] != digest:
            raise ReleaseRecordError(f"module tag {tag} evidence digest mismatch")
        if proof["verification_run_id"] != row["verification_run_id"]:
            raise ReleaseRecordError(f"module tag {tag} evidence run id mismatch")
        if proof["source_run_id"] != row["source_run_id"]:
            raise ReleaseRecordError(
                f"module tag {tag} evidence source run id mismatch"
            )
        if proof["smoke_dependency_wheels"] != row["smoke_dependency_wheels"]:
            raise ReleaseRecordError(
                f"module tag {tag} evidence smoke dependency wheels mismatch"
            )
        if proof["release_authority_digest"] != row["release_authority_digest"]:
            raise ReleaseRecordError(
                f"module tag {tag} evidence authority digest mismatch"
            )

    if verified:
        history = (
            _release_authority_history()
            if authority_history is None
            else set(authority_history)
        )
        for tag, row in verified.items():
            if row["release_authority_digest"] not in history:
                raise ReleaseRecordError(
                    f"module tag {tag} release authority digest "
                    f"{row['release_authority_digest']!r} is not in the "
                    "release-authority ledger history"
                )


def module_wheel_digest(
    artifact_dir: str, *, distribution: str, version: str
) -> tuple[str, str]:
    """Hash the one exact build artifact carried into the verification job."""
    directory = Path(artifact_dir)
    if not directory.is_dir():
        raise ReleaseRecordError(
            f"module artifact directory does not exist: {artifact_dir}"
        )
    wheels = sorted(directory.glob("*.whl"))
    if len(wheels) != 1:
        raise ReleaseRecordError(
            f"module release record requires exactly one wheel, found {len(wheels)}"
        )
    wheel = wheels[0]
    if not _wheel_filename(wheel.name, distribution=distribution, version=version):
        raise ReleaseRecordError(
            f"wheel {wheel.name!r} does not bind {distribution} {version}"
        )
    return wheel.name, hashlib.sha256(wheel.read_bytes()).hexdigest()


def require_module_release_target(distribution: str) -> None:
    """Only the governed module lane may append to the module ledger."""
    if distribution not in module_release_targets():
        raise ReleaseRecordError(
            f"{distribution} is not governed by the module release lane"
        )


def add_module_release_verification(
    text: str,
    *,
    distribution: str,
    version: str,
    tag: str,
    tag_object: str,
    peeled_commit: str,
    wheel_filename: str,
    wheel_sha256: str,
    verification_run_id: str,
    source_run_id: str,
    release_authority_digest: str,
    smoke_dependency_wheels: list[dict[str, str]],
    adopting_run_id: str | None = None,
) -> tuple[str, bool]:
    """Append one immutable, producer-owned module publication record."""
    if adopting_run_id is not None and (
        not _DECIMAL.fullmatch(adopting_run_id)
        or adopting_run_id == verification_run_id
    ):
        raise ReleaseRecordError(
            f"module verification {tag} has an invalid adopting_run_id"
        )
    if not _DECIMAL.fullmatch(verification_run_id):
        raise ReleaseRecordError(
            f"module verification {tag} requires a decimal verification_run_id"
        )
    if not _DECIMAL.fullmatch(source_run_id):
        raise ReleaseRecordError(
            f"module verification {tag} requires a decimal source_run_id"
        )
    if not _AUTHORITY_DIGEST.fullmatch(release_authority_digest):
        raise ReleaseRecordError(
            f"module verification {tag} requires a sha256: release authority digest"
        )
    existing_rows = parse_module_release_verifications(text)
    document = cast(
        dict[str, object],
        _json_without_duplicate_keys(text, name="module verifications"),
    )
    row = {
        "distribution": distribution,
        "version": version,
        "tag": tag,
        "tag_object": tag_object,
        "peeled_commit": peeled_commit,
        "status": "released",
        "pinnable": True,
        "sha256": {wheel_filename: wheel_sha256},
        "verification_run_id": verification_run_id,
        "source_run_id": source_run_id,
        "release_authority_digest": release_authority_digest,
        "adopting_run_id": adopting_run_id,
        "smoke_dependency_wheels": canonical_smoke_dependency_wheels(
            smoke_dependency_wheels
        ),
    }
    for existing in existing_rows.values():
        if (existing["distribution"], existing["version"]) != (
            distribution,
            version,
        ) and existing["tag"] != tag:
            continue
        if existing == row:
            return text, False
        raise ReleaseRecordError(
            f"module release verification for {distribution} {version} "
            "already exists with different coordinates"
        )
    if tag in RETIRED_VERIFIED_RELEASES:
        raise ReleaseRecordError(
            f"{distribution} is retired: its release row is history, not written anew"
        )
    releases = cast(list[object], document["releases"])
    releases.append(row)
    rendered = json.dumps(document, indent=2, ensure_ascii=False) + "\n"
    parse_module_release_verifications(rendered)
    return rendered, True


def migration_digests(tag: str, package_dir: str, import_name: str) -> dict[str, str]:
    """sha256 of every migration AS PUBLISHED, read from the tag itself.

    Read from the tag rather than the working tree on purpose: the whole point
    of the map is to catch a released migration edited afterwards, and a digest
    taken from the tree would agree with the edit.
    """
    prefix = f"{package_dir}/{_MIGRATIONS.format(import_name=import_name)}"
    listing = _git("ls-tree", "-r", "--name-only", tag, f"{prefix}/").split()
    digests: dict[str, str] = {}
    for path in sorted(listing):
        name = path.rsplit("/", 1)[-1]
        if not name.endswith(".py") or name == "__init__.py":
            continue
        blob = subprocess.run(
            ["git", "show", f"{tag}:{path}"],
            cwd=REPO_ROOT,
            capture_output=True,
            check=True,
        ).stdout
        digests[name] = hashlib.sha256(blob).hexdigest()
    return digests


def published_release_history(
    distribution: str, package_dir: str, import_name: str
) -> dict[str, tuple[str, dict[str, str]]]:
    """Every published tag for ``distribution``, newest first.

    A first enrolment may be delayed until the second or later release. The
    local tag set is the same fail-closed oracle consumed by
    ``test_released_migrations`` (CI checks out full history), so discovering
    the complete prefix here is stronger than pretending the tag passed to the
    current release is the distribution's first.
    """
    tags = _git(
        "tag", "--list", "--sort=-version:refname", f"{distribution}-v*"
    ).splitlines()
    if not tags:
        raise ReleaseRecordError(
            f"{distribution} has no published tags available for first enrolment"
        )
    return {
        historical_tag: (
            tag_commit(historical_tag),
            migration_digests(historical_tag, package_dir, import_name),
        )
        for historical_tag in tags
    }


def remove_ledger_row(text: str, distribution: str) -> tuple[str, bool]:
    """Drop one distribution's row, preserving every other byte of the file.

    Returns the new text and whether anything was removed. A missing row is a
    NO-OP rather than a failure: re-running the record after a partial repair
    must converge, not refuse.
    """
    name = re.escape(distribution)
    pattern = re.compile(rf'\n    "{name}": \{{.*?\n    \}},', re.DOTALL)
    new_text, count = pattern.subn("", text, count=1)
    if count:
        return new_text, True

    # The row may be the LAST entry, which carries no trailing comma; removing
    # it has to take the PRECEDING comma instead or the JSON is left invalid.
    last = re.compile(
        rf',\n    "{name}": \{{(?:(?!\n    \}}).)*\n    \}}',
        re.DOTALL,
    )
    new_text, count = last.subn("", text, count=1)
    return new_text, bool(count)


def _rendered_entry(tag: str, distribution: str, commit: str, digests: dict) -> str:
    lines = [f'    "{tag}": (', f'        "{distribution}",', f'        "{commit}",']
    if digests:
        lines.append("        {")
        for name, digest in digests.items():
            lines.append(f'            "{name}": (')
            lines.append(f'                "{digest}"')
            lines.append("            ),")
        lines.append("        },")
    else:
        lines.append("        {},")
    lines.append("    ),")
    return "\n".join(lines) + "\n"


def _mapping_end(text: str, name: str) -> int:
    """Index of one top-level mapping's closing brace.

    The release-history module deliberately keeps these registries as literal
    dictionaries so reviewers can inspect the complete claim. A column-zero
    closing brace is therefore a load-bearing, narrow text seam rather than a
    generic Python rewriter.
    """
    header = re.search(
        rf"^{re.escape(name)}: [^\n=]+ = \{{\n", text, flags=re.MULTILINE
    )
    if header is None:
        raise ReleaseRecordError(f"cannot find the {name} literal mapping")
    closing = re.search(r"^}", text[header.end() :], flags=re.MULTILINE)
    if closing is None:
        raise ReleaseRecordError(f"cannot find the end of the {name} literal mapping")
    return header.end() + closing.start()


def _mapping_text(text: str, name: str) -> str:
    header = re.search(
        rf"^{re.escape(name)}: [^\n=]+ = \{{\n", text, flags=re.MULTILINE
    )
    if header is None:
        raise ReleaseRecordError(f"cannot find the {name} literal mapping")
    return text[header.start() : _mapping_end(text, name) + 1]


def _insert_mapping_entry(text: str, name: str, entry: str) -> str:
    if not entry.startswith("    ") or not entry.endswith("\n"):
        raise ReleaseRecordError(f"invalid rendered entry for {name}")
    at = _mapping_end(text, name)
    return text[:at] + entry + text[at:]


def _released_tags(text: str) -> dict[str, tuple[str, str, dict[str, str]]]:
    """Parse the literal release map whose values contain only immutable data."""
    tree = ast.parse(_mapping_text(text, "RELEASED_TAGS"))
    assignment = next(
        node
        for node in tree.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "RELEASED_TAGS"
    )
    if assignment.value is None:  # pragma: no cover - annotated assignment invariant
        raise ReleaseRecordError("RELEASED_TAGS has no literal value")
    parsed = ast.literal_eval(assignment.value)
    if not isinstance(parsed, dict):  # pragma: no cover - literal-map invariant
        raise ReleaseRecordError("RELEASED_TAGS is not a literal dictionary")
    return cast(dict[str, tuple[str, str, dict[str, str]]], parsed)


def _retire_unreleased(
    text: str,
    distribution: str,
    migrations: set[str],
    *,
    require_all: bool,
) -> tuple[str, bool]:
    """Move newly immutable filenames out of one lineage's editable set.

    ``require_all`` is true before a new tag row is added: every newly released
    migration must have been declared editable, or the release record is hiding
    a guard failure.  It is false when repairing a partial record that already
    contains the tag row; in that state an empty editable set is already the
    desired result, while any surviving intersection still needs removal.
    """
    if not migrations:
        return text, False

    name = re.escape(distribution)
    mapping = _mapping_text(text, "UNRELEASED")
    row = re.search(
        rf'^    "{name}": frozenset\((.*?)\),$',
        mapping,
        flags=re.MULTILINE | re.DOTALL,
    )
    if row is None:
        raise ReleaseRecordError(
            f"{distribution} has released migrations but no UNRELEASED row"
        )

    payload = row.group(1).strip()
    current: set[str]
    if not payload:
        current = set()
    else:
        parsed = ast.literal_eval(payload)
        if not isinstance(parsed, set) or not all(
            isinstance(item, str) for item in parsed
        ):
            raise ReleaseRecordError(
                f"{distribution}: UNRELEASED must be a literal set of filenames"
            )
        current = parsed

    missing = migrations - current
    if missing and require_all:
        raise ReleaseRecordError(
            f"{distribution}: newly released migration(s) were not declared in "
            f"UNRELEASED: {sorted(missing)}"
        )

    remaining = current - migrations
    if remaining == current:
        return text, False
    if remaining:
        values = ", ".join(repr(item) for item in sorted(remaining))
        replacement = f'    "{distribution}": frozenset({{{values}}}),'
    else:
        replacement = f'    "{distribution}": frozenset(),'

    absolute_start = text.index(mapping) + row.start()
    absolute_end = text.index(mapping) + row.end()
    return text[:absolute_start] + replacement + text[absolute_end:], True


def _migration_prefix(digests: dict[str, str]) -> str:
    prefixes: set[str] = set()
    for filename, digest in digests.items():
        match = re.fullmatch(r"([a-z][a-z0-9]*)_\d{4}_[a-z0-9_]+\.py", filename)
        if match is None:
            raise ReleaseRecordError(
                f"cannot derive a migration prefix from released file {filename!r}"
            )
        if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise ReleaseRecordError(
                f"released migration {filename!r} has a non-sha256 digest"
            )
        prefixes.add(match.group(1))
    if len(prefixes) != 1:
        raise ReleaseRecordError(
            "first-release enrolment requires exactly one migration prefix; "
            f"found {sorted(prefixes)}"
        )
    return next(iter(prefixes))


def _first_release_entries(
    *,
    distribution: str,
    tag: str,
    commit: str,
    digests: dict[str, str],
    package_dir: str | None,
    import_name: str | None,
    historical_releases: dict[str, tuple[str, dict[str, str]]] | None = None,
) -> dict[str, str]:
    """Render deterministic rows for a distribution's first enrolment."""
    if package_dir is None or import_name is None:
        raise ReleaseRecordError(
            f"{distribution} has no RELEASED_TAGS anchor; package_dir and "
            "import_name are required for first-release enrolment"
        )
    expected_package_dir = f"packages/{distribution}"
    expected_import_name = distribution.replace("-", "_")
    if package_dir != expected_package_dir or import_name != expected_import_name:
        raise ReleaseRecordError(
            f"first-release identity mismatch for {distribution}: expected "
            f"{expected_package_dir} / {expected_import_name}, got "
            f"{package_dir} / {import_name}"
        )
    releases = historical_releases or {tag: (commit, digests)}
    if releases.get(tag) != (commit, digests):
        raise ReleaseRecordError(
            f"first enrolment history does not contain requested tag {tag} "
            "with its resolved coordinates and digests"
        )
    expected_tag_prefix = f"{distribution}-v"
    unexpected = sorted(
        historical_tag
        for historical_tag in releases
        if not historical_tag.startswith(expected_tag_prefix)
    )
    if unexpected:
        raise ReleaseRecordError(
            f"first enrolment history for {distribution} contains foreign tags: "
            f"{unexpected}"
        )
    all_digests = {
        filename: digest
        for _, release_digests in releases.values()
        for filename, digest in release_digests.items()
    }
    prefix = _migration_prefix(all_digests)
    versions_path = f"{package_dir}/src/{import_name}/migrations/versions"
    # Three tiers, because the generated file is format-checked in CI and a
    # record PR that fails `ruff format --check` blocks a release that has
    # ALREADY published its wheel. Ruff joins whatever fits, so emitting the
    # widest split unconditionally is not "safe" — it is wrong for any name
    # short enough to fit the middle form, which is what `dotmac-billing` hit.
    split_operand = (
        f'        REPO_ROOT / "{package_dir}" / "src/{import_name}/migrations/versions"'
    )
    compact_path = f'    "{distribution}": (REPO_ROOT / "{versions_path}"),\n'
    if len(compact_path.rstrip("\n")) <= 88:
        distribution_entry = compact_path
    elif len(split_operand) <= 88:
        distribution_entry = f'    "{distribution}": (\n{split_operand}\n    ),\n'
    else:
        distribution_entry = (
            f'    "{distribution}": (\n'
            "        REPO_ROOT\n"
            f'        / "{package_dir}"\n'
            f'        / "src/{import_name}/migrations/versions"\n'
            "    ),\n"
        )
    return {
        "DISTRIBUTIONS": distribution_entry,
        "LINEAGE_GLOBS": f'    "{distribution}": "{prefix}_*.py",\n',
        "TAG_PREFIXES": f'    "{distribution}": "{distribution}-v",\n',
        "RELEASED_TAGS": (
            f"    # ── {distribution} ──\n"
            + "".join(
                _rendered_entry(
                    historical_tag,
                    distribution,
                    historical_commit,
                    historical_digests,
                )
                for historical_tag, (
                    historical_commit,
                    historical_digests,
                ) in releases.items()
            )
        ),
        "UNRELEASED": f'    "{distribution}": frozenset(),\n',
    }


def add_released_tag(
    text: str,
    tag: str,
    distribution: str,
    commit: str,
    digests: dict[str, str],
    *,
    package_dir: str | None = None,
    import_name: str | None = None,
    historical_releases: dict[str, tuple[str, dict[str, str]]] | None = None,
) -> tuple[str, bool]:
    """Reconcile one owner's published history, enrolling it when needed."""
    releases = _released_tags(text)
    existing = releases.get(tag)
    if existing is not None and existing != (distribution, commit, digests):
        raise ReleaseRecordError(
            f"{tag} is already recorded with different coordinates or digests"
        )
    name = re.escape(distribution)
    anchor = re.search(rf'\n    "{name}-v[^"]+": \(', text)
    if anchor is None:
        entries = _first_release_entries(
            distribution=distribution,
            tag=tag,
            commit=commit,
            digests=digests,
            package_dir=package_dir,
            import_name=import_name,
            historical_releases=historical_releases,
        )
        for mapping, entry in entries.items():
            if f'"{distribution}":' in _mapping_text(text, mapping):
                raise ReleaseRecordError(
                    f"{distribution} already appears in {mapping} but has no "
                    "RELEASED_TAGS anchor; the migration guard is inconsistent"
                )
            text = _insert_mapping_entry(text, mapping, entry)
        return text, True

    if historical_releases is not None:
        recorded_owner_tags = {
            recorded_tag
            for recorded_tag, (owner, _, _) in releases.items()
            if owner == distribution
        }
        absent_from_oracle = sorted(recorded_owner_tags - set(historical_releases))
        if absent_from_oracle:
            raise ReleaseRecordError(
                f"{distribution} records tags absent from the published oracle: "
                f"{absent_from_oracle}"
            )
        for historical_tag, (
            historical_commit,
            historical_digests,
        ) in historical_releases.items():
            recorded = releases.get(historical_tag)
            expected = (distribution, historical_commit, historical_digests)
            if recorded is not None and recorded != expected:
                raise ReleaseRecordError(
                    f"{historical_tag} is already recorded with different "
                    "coordinates or digests"
                )

        missing = [
            (historical_tag, historical_commit, historical_digests)
            for historical_tag, (
                historical_commit,
                historical_digests,
            ) in historical_releases.items()
            if historical_tag not in releases
        ]
        previously_released = {
            filename
            for owner, _, files in releases.values()
            if owner == distribution
            for filename in files
        }
        text, retired_current = _retire_unreleased(
            text,
            distribution,
            set(digests) - previously_released,
            require_all=existing is None,
        )
        repair_files = {
            filename
            for _, _, historical_digests in missing
            for filename in historical_digests
        }
        text, retired_history = _retire_unreleased(
            text,
            distribution,
            repair_files,
            require_all=False,
        )
        if not missing:
            return text, retired_current or retired_history

        anchor = re.search(rf'\n    "{name}-v[^"]+": \(', text)
        if anchor is None:  # pragma: no cover - the mapping edit cannot remove it
            raise ReleaseRecordError(
                f"lost the RELEASED_TAGS anchor for {distribution}"
            )
        at = anchor.start() + 1
        rendered_entries = "".join(
            _rendered_entry(
                historical_tag, distribution, historical_commit, historical_digests
            )
            for historical_tag, historical_commit, historical_digests in missing
        )
        return text[:at] + rendered_entries + text[at:], True

    previously_released = {
        filename
        for recorded_tag, (owner, _, files) in releases.items()
        if recorded_tag != tag and owner == distribution
        for filename in files
    }
    newly_released = set(digests) - previously_released
    text, retired = _retire_unreleased(
        text,
        distribution,
        newly_released,
        # Once the tag row exists this may be a repair after the editable set
        # was already cleared. Idempotence must accept that completed half.
        require_all=existing is None,
    )
    if existing is not None:
        return text, retired

    anchor = re.search(rf'\n    "{name}-v[^"]+": \(', text)
    if anchor is None:  # pragma: no cover - the mapping edit cannot remove it
        raise ReleaseRecordError(f"lost the RELEASED_TAGS anchor for {distribution}")
    at = anchor.start() + 1
    entry = _rendered_entry(tag, distribution, commit, digests)
    return text[:at] + entry + text[at:], True


def require_kernel_evidence(
    *, version: str, tag: str, commit: str
) -> dict[str, object]:
    path = KERNEL_VERIFICATIONS / f"{version}.json"
    if not path.is_file():
        raise ReleaseRecordError(
            f"kernel {version} has no durable independent-verification record"
        )
    payload = path.read_bytes()
    record = json.loads(payload)
    evidence = _local_script("write_kernel_release_verification_record")
    if (
        not isinstance(record, dict)
        or record.get("version") != version
        or record.get("tag") != tag
        or record.get("source_sha") != commit
        or (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode()
        != payload
    ):
        raise ReleaseRecordError("durable kernel verification record differs")
    try:
        evidence.validate_persisted_record(record, version=version)
    except evidence.RecordRefused as failure:
        raise ReleaseRecordError(
            f"durable kernel verification record is invalid: {failure}"
        ) from failure
    tag_type = _git("cat-file", "-t", tag).strip()
    tag_object = _git("rev-parse", tag).strip()
    if tag_type != "tag" or record.get("tag_object") != tag_object:
        raise ReleaseRecordError(
            "durable kernel record does not bind the annotated tag"
        )
    return record


_PACKAGE_DIR_SHAPE = re.compile(r"packages/(?P<name>[a-z0-9][a-z0-9.-]*)\Z")


def anchored_distributions(text: str) -> set[str]:
    """Every distribution with a lineage, read from the map that already says so.

    ``RELEASED_TAGS`` anchors one entry per distribution whose migrations are
    immutable, so "does this distribution carry a lineage?" is already answered
    in a file this writer parses. Asking it here means clause 1 needs no second
    declaration to drift out of step with the first.
    """
    return {owner for owner, _, _ in _released_tags(text).values()}


def _lineage_glob(text: str, distribution: str) -> str | None:
    tree = ast.parse(_mapping_text(text, "LINEAGE_GLOBS"))
    assignment = next(
        node
        for node in tree.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "LINEAGE_GLOBS"
    )
    if assignment.value is None:  # pragma: no cover - annotated-assignment invariant
        raise ReleaseRecordError("LINEAGE_GLOBS has no literal value")
    parsed = ast.literal_eval(assignment.value)
    if not isinstance(parsed, dict):  # pragma: no cover - literal-map invariant
        raise ReleaseRecordError("LINEAGE_GLOBS is not a literal dictionary")
    value = parsed.get(distribution)
    return value if isinstance(value, str) else None


def resolve_lineage_inputs(
    *,
    distribution: str,
    tag: str,
    package_dir: str | None,
    import_name: str | None,
    no_lineage: bool,
    module_text: str,
) -> tuple[str | None, str | None, dict[str, str]]:
    """Answer "where is this release's lineage?" or refuse, saying which input is wrong.

    FOUR KINDS, named as the rule names them: MISSING (nothing was declared),
    INCORRECT (a path that is malformed or names another package), UNREADABLE
    (a path that reads no migration at the tag) and CONTRADICTORY (declarations
    that cannot both hold, or migrations that are not this distribution's).

    ONE REFUSAL PER WAY OF BEING WRONG, deliberately. `git ls-tree` exits 0 and
    prints nothing for a path that does not exist, so a typo'd `--package-dir`
    and a distribution with no migrations produce the SAME value — an empty dict
    from a successful call. That is why `if digests:` reported success at a101
    and again at a102, and it is why one generic failure would not be enough: a
    single message cannot tell the operator whether to fix the flag, fix the
    import name, or stop passing the flag at all.
    """
    anchored = anchored_distributions(module_text)
    carries_lineage = distribution in anchored

    if package_dir is not None and no_lineage:
        raise ReleaseRecordError(
            f"CONTRADICTORY lineage declaration for {distribution}: "
            f"--package-dir {package_dir!r} and --no-lineage were both given; "
            "exactly one is true"
        )
    if package_dir is None:
        if no_lineage:
            if carries_lineage:
                raise ReleaseRecordError(
                    f"CONTRADICTORY lineage declaration: {distribution} was declared "
                    "--no-lineage, but it is anchored in RELEASED_TAGS and its "
                    "released migrations are immutable. Pass --package-dir "
                    f"packages/{distribution} instead"
                )
            return None, None, {}
        raise ReleaseRecordError(
            f"MISSING lineage declaration for {distribution}: pass --package-dir "
            "for a distribution with migrations, or --no-lineage for one without. "
            "Omission used to mean 'not applicable' and silently skipped the tag "
            "oracle, which left main red after a101 and again after a102"
        )

    shape = _PACKAGE_DIR_SHAPE.fullmatch(package_dir)
    if shape is None:
        raise ReleaseRecordError(
            f"INCORRECT --package-dir {package_dir!r} for {distribution}: expected "
            f"the form packages/<distribution>, e.g. packages/{distribution}"
        )
    if shape.group("name") != distribution:
        raise ReleaseRecordError(
            f"INCORRECT --package-dir {package_dir!r} for {distribution}: it "
            f"names {shape.group('name')!r}. A well-formed path to the wrong "
            "package reads no migrations and would have skipped in silence"
        )

    # The caller may override the import name; if it does, the readability
    # check below runs against the path the override actually resolves to.
    # Deriving here and letting a later override recompute the digests would
    # reinstate the silent skip through a second door.
    resolved_import = import_name or distribution.replace("-", "_")
    digests = migration_digests(tag, package_dir, resolved_import)
    if not digests:
        if carries_lineage:
            raise ReleaseRecordError(
                f"UNREADABLE lineage for {distribution}: no migration is readable "
                f"under {package_dir}/"
                f"{_MIGRATIONS.format(import_name=resolved_import)} "
                f"at {tag}, yet {distribution} is anchored in RELEASED_TAGS. git "
                "ls-tree exits 0 on a path that does not exist, so this is a "
                "refusal rather than an empty result"
            )
        raise ReleaseRecordError(
            f"UNREADABLE lineage for {distribution}: --package-dir {package_dir!r} "
            f"carries no migration at {tag}. If this distribution has no lineage, "
            "say so with --no-lineage rather than passing a path that reads empty"
        )

    glob = _lineage_glob(module_text, distribution)
    if glob is not None and not any(fnmatch(name, glob) for name in digests):
        raise ReleaseRecordError(
            f"CONTRADICTORY lineage for {distribution}: {sorted(digests)[:3]} under "
            f"{package_dir} match none of its recorded lineage glob {glob!r}; the "
            "path is readable but the migrations are not this distribution's"
        )
    return package_dir, resolved_import, digests


def require_artifact_declaration(
    *,
    distribution: str,
    tag: str,
    artifact_dir: str | None,
    expected_run_id: str | None,
    expected_commit: str | None,
    governed_modules: set[str],
    legacy_module_tags: set[str],
) -> None:
    """Caller-input checks on the artifact declaration. Needs no tag, no git.

    Shared by `write_record` and `preflight_record` so the two cannot drift.
    """
    if distribution in governed_modules and artifact_dir is None:
        raise ReleaseRecordError(
            f"{distribution} is a governed module: --artifact-dir with the "
            "retained, registry-compared wheel is mandatory"
        )
    if artifact_dir is not None and distribution not in governed_modules:
        raise ReleaseRecordError(
            f"{distribution} is not governed by the module release lane"
        )
    if artifact_dir is not None and tag in legacy_module_tags:
        raise ReleaseRecordError(
            f"{tag} is frozen as pre-cutover unverified history; "
            "do not relabel it as a verified new release"
        )
    if distribution in governed_modules and artifact_dir is not None:
        if expected_run_id is None or expected_commit is None:
            raise ReleaseRecordError(
                f"{distribution} is a governed module: --expected-run-id and "
                "--expected-commit are both mandatory so the record can only "
                "bind to the tag this run itself created"
            )


#: What a pre-tag preflight cannot establish, printed so a green preflight is
#: never read as more than it is.
PREFLIGHT_SKIPPED = (
    "tag existence and peeled commit (the tag is created after publication)",
    "annotated-tag evidence (ModuleReleaseTagEvidence) vs the retained wheel",
    "published-source census render from the tagged tree",
    "kernel authorization (not a module-lane record)",
)


def preflight_record(
    *,
    distribution: str,
    version: str,
    tag: str,
    package_dir: str | None,
    import_name: str | None,
    no_lineage: bool = False,
    artifact_dir: str | None = None,
    expected_run_id: str | None = None,
    expected_commit: str | None = None,
) -> list[str]:
    """Run every record refusal that does not need the tag. Writes nothing.

    The record step runs AFTER publish and tag; a refusal there leaves a tag
    with no record and turns main red. Everything that can be decided from the
    declaration, the tree and the built wheel is decided here, BEFORE publish.
    `expected_commit` (the SHA that will be tagged) stands in for the tag when
    reading the lineage from git: the tag will point at exactly that commit.
    Returns the list of checks that passed; raises ReleaseRecordError otherwise.
    """
    expected_tag = f"{distribution}-v{version}"
    if tag != expected_tag:
        raise ReleaseRecordError(
            f"tag/version identity mismatch: expected {expected_tag!r}, got {tag!r}"
        )
    if distribution == "dotmac-kernel":
        raise ReleaseRecordError(
            "preflight covers the module release lane only, not dotmac-kernel"
        )
    if expected_commit is None:
        raise ReleaseRecordError(
            "preflight needs --expected-commit: the SHA that will be tagged, "
            "used to read the lineage in place of the tag that does not exist yet"
        )
    module_text = RELEASED_TAGS_MODULE.read_text(encoding="utf-8")
    ledger_text = LEDGER.read_text(encoding="utf-8")
    governed_modules = module_release_targets()
    recorded_rows = parse_module_release_verifications(
        MODULE_RELEASE_VERIFICATIONS.read_text(encoding="utf-8"),
        targets=governed_modules,
    )
    for recorded in recorded_rows.values():
        if recorded["tag"] == tag or (
            recorded["distribution"],
            recorded["version"],
        ) == (distribution, version):
            raise ReleaseRecordError(
                f"a verification row for {distribution} {version} / {tag} already "
                "exists; add_module_release_verification would refuse the record "
                "after tagging"
            )
    legacy_module_tags = parse_legacy_module_tags(
        MODULE_RELEASE_LEGACY.read_text(encoding="utf-8"), targets=governed_modules
    )
    resolved_dir, resolved_import, digests = resolve_lineage_inputs(
        distribution=distribution,
        tag=expected_commit,
        package_dir=package_dir,
        import_name=import_name,
        no_lineage=no_lineage,
        module_text=module_text,
    )
    passed = ["lineage declaration agrees with the tree and RELEASED_TAGS"]
    if resolved_dir and resolved_import and digests:
        # The oracle's history is the tags that already exist plus this release
        # at the SHA it will be tagged on, so add_released_tag's refusals are
        # knowable now. Run in memory; the returned text is discarded.
        history: dict[str, tuple[str, dict[str, str]]] = {
            existing_tag: (
                tag_commit(existing_tag),
                migration_digests(existing_tag, resolved_dir, resolved_import),
            )
            for existing_tag in _git(
                "tag", "--list", "--sort=-version:refname", f"{distribution}-v*"
            ).splitlines()
            if existing_tag != tag
        }
        history[tag] = (expected_commit, digests)
        add_released_tag(
            module_text,
            tag,
            distribution,
            expected_commit,
            digests,
            package_dir=resolved_dir,
            import_name=resolved_import,
            historical_releases=history,
        )
        passed.append(
            "RELEASED_TAGS reconciliation simulated in memory against existing "
            "tags plus this release at the commit to be tagged"
        )
    require_artifact_declaration(
        distribution=distribution,
        tag=tag,
        artifact_dir=artifact_dir,
        expected_run_id=expected_run_id,
        expected_commit=expected_commit,
        governed_modules=governed_modules,
        legacy_module_tags=legacy_module_tags,
    )
    passed.append("artifact declaration (governed, run id, commit, not legacy)")
    row = json.loads(ledger_text)["unpublished"].get(distribution)
    if row is not None and row.get("declared") != version:
        raise ReleaseRecordError(
            f"the ledger excuses {distribution} at {row.get('declared')!r} but "
            f"{version!r} would be published; the row describes a different "
            "version and removing it would erase a live exemption"
        )
    passed.append("publication-ledger row matches the version")
    if artifact_dir is not None:
        module_wheel_digest(artifact_dir, distribution=distribution, version=version)
        passed.append("exactly one wheel binding the distribution and version")
    return passed


def write_record(
    *,
    distribution: str,
    version: str,
    tag: str,
    package_dir: str | None,
    import_name: str | None,
    no_lineage: bool = False,
    artifact_dir: str | None = None,
    expected_run_id: str | None = None,
    expected_commit: str | None = None,
    adopting_run_id: str | None = None,
) -> list[str]:
    """Apply both halves of the record. Returns what changed, for the caller."""
    expected_tag = f"{distribution}-v{version}"
    if tag != expected_tag:
        raise ReleaseRecordError(
            f"tag/version identity mismatch: expected {expected_tag!r}, got {tag!r}"
        )
    try:
        commit = tag_commit(tag)
    except ReleaseRecordError as failure:
        raise ReleaseRecordError(
            f"{tag} does not resolve to a commit — the record must never be "
            f"written before the tag it describes ({failure})"
        ) from failure

    ledger_text = LEDGER.read_text(encoding="utf-8")
    new_ledger = ledger_text
    module_text = RELEASED_TAGS_MODULE.read_text(encoding="utf-8")
    new_module = module_text
    baseline_text = SOURCE_DRIFT_BASELINE.read_text(encoding="utf-8")
    new_baseline = baseline_text
    authorization_text = KERNEL_AUTHORIZATION.read_text(encoding="utf-8")
    new_authorization = authorization_text
    module_verification_text = MODULE_RELEASE_VERIFICATIONS.read_text(encoding="utf-8")
    legacy_module_text = MODULE_RELEASE_LEGACY.read_text(encoding="utf-8")
    governed_modules = module_release_targets()
    parse_module_release_verifications(
        module_verification_text, targets=governed_modules
    )
    legacy_module_tags = parse_legacy_module_tags(
        legacy_module_text, targets=governed_modules
    )
    new_module_verification = module_verification_text
    # Validate the caller's lineage inputs BEFORE reading any state. A wrong
    # --package-dir is the caller's defect; masking it behind a ledger or
    # authorization refusal sends the operator to repair the wrong thing.
    resolved_dir, resolved_import, digests = resolve_lineage_inputs(
        distribution=distribution,
        tag=tag,
        package_dir=package_dir,
        import_name=import_name,
        no_lineage=no_lineage,
        module_text=module_text,
    )
    package_dir, import_name = resolved_dir, resolved_import
    changed: list[str] = []

    # Same principle as the lineage validation above, and for the same reason:
    # a missing or misplaced --artifact-dir is the CALLER's input defect, not
    # a state problem. Checking it before the ledger read means the refusal
    # names the actual mistake instead of surfacing whatever unrelated ledger
    # bookkeeping happens to run first for this distribution.
    require_artifact_declaration(
        distribution=distribution,
        tag=tag,
        artifact_dir=artifact_dir,
        expected_run_id=expected_run_id,
        expected_commit=expected_commit,
        governed_modules=governed_modules,
        legacy_module_tags=legacy_module_tags,
    )
    # A governed module's recorder must bind to the tag ITS OWN run created —
    # not any pre-existing tag whose evidence happens to match the wheel. The
    # tag-refusal step upstream stops a foreign push from landing the tag, but
    # `if: always()` means this step still runs after that refusal, and would
    # otherwise silently record whatever tag already exists at this name.
    if distribution in governed_modules and artifact_dir is not None:
        if commit != expected_commit:
            raise ReleaseRecordError(
                f"{tag} points at commit {commit}, not the expected "
                f"{expected_commit} — refusing to record a tag this run did "
                "not create"
            )

    row = json.loads(ledger_text)["unpublished"].get(distribution)
    if row is not None:
        declared = row.get("declared")
        if declared != version:
            raise ReleaseRecordError(
                f"the ledger excuses {distribution} at {declared!r} but "
                f"{version!r} was published; the row describes a different "
                "version and removing it would erase a live exemption"
            )
        new_ledger, removed = remove_ledger_row(ledger_text, distribution)
        if removed:
            json.loads(new_ledger)  # never leave the ledger unparseable
            changed.append(f"removed the {distribution} publication-ledger row")

    if package_dir and import_name:
        if digests:
            historical_releases = published_release_history(
                distribution, package_dir, import_name
            )
            if historical_releases.get(tag) != (commit, digests):
                raise ReleaseRecordError(
                    f"published history for {distribution} does not contain "
                    f"requested tag {tag} with its resolved coordinates and "
                    "digests"
                )
            new_module, added = add_released_tag(
                module_text,
                tag,
                distribution,
                commit,
                digests,
                package_dir=package_dir,
                import_name=import_name,
                historical_releases=historical_releases,
            )
            if added:
                changed.append(
                    f"reconciled {distribution} in RELEASED_TAGS with "
                    f"{len(historical_releases)} published tag(s) read from "
                    "the tag oracle"
                )

    if distribution == "dotmac-kernel":
        require_kernel_evidence(version=version, tag=tag, commit=commit)
        authorization = _local_script("kernel_release_authorization")
        active = authorization.load_authorization()
        if active is None:
            if row is not None:
                raise ReleaseRecordError(
                    "kernel authorization is consumed but publication ledger remains"
                )
            rendered_baseline = _render_source_drift_baseline()
            if rendered_baseline != baseline_text:
                raise ReleaseRecordError(
                    "kernel authorization is consumed but source census differs"
                )
        else:
            try:
                new_authorization = authorization.consume_for_release(
                    version=version, tag=tag, commit=commit
                )
            except authorization.KernelReleaseAuthorizationError as failure:
                raise ReleaseRecordError(
                    f"kernel release authorization cannot be consumed: {failure}"
                ) from failure
            json.loads(new_authorization)
            new_baseline = _render_source_drift_baseline()
            rendered = json.loads(new_baseline)
            if (
                rendered["released_total"]
                <= json.loads(baseline_text)["released_total"]
            ):
                raise ReleaseRecordError(
                    "kernel tag did not increase the released-source census"
                )
            changed.append("consumed the kernel release authorization")
            changed.append(
                "recomputed the published-source census from the tagged tree "
                f"({rendered['released_total']} released, "
                f"{rendered['drifted_total']} drifted)"
            )

    if artifact_dir is not None:
        wheel_filename, wheel_sha256 = module_wheel_digest(
            artifact_dir, distribution=distribution, version=version
        )
        tag_object = annotated_tag_object(tag)
        evidence = parse_module_release_tag_evidence(annotated_tag_message(tag))
        if evidence["distribution"] != distribution or evidence["version"] != version:
            raise ReleaseRecordError(
                f"{tag} evidence identity does not match the requested release"
            )
        if (
            evidence["wheel_filename"] != wheel_filename
            or evidence["wheel_sha256"] != wheel_sha256
        ):
            raise ReleaseRecordError(
                f"{tag} evidence wheel digest disagrees with the retained "
                "artifact; never rebuild it — download the exact retained "
                "wheel that compare-published already verified"
            )
        if (
            expected_run_id is not None
            and evidence["verification_run_id"] != expected_run_id
        ):
            raise ReleaseRecordError(
                f"{tag} evidence names verification run "
                f"{evidence['verification_run_id']!r}, not the expected "
                f"{expected_run_id!r} — refusing to record a tag this run "
                "did not create"
            )
        new_module_verification, added = add_module_release_verification(
            module_verification_text,
            distribution=distribution,
            version=version,
            tag=tag,
            tag_object=tag_object,
            peeled_commit=commit,
            wheel_filename=wheel_filename,
            wheel_sha256=wheel_sha256,
            verification_run_id=evidence["verification_run_id"],
            source_run_id=evidence["source_run_id"],
            release_authority_digest=evidence["release_authority_digest"],
            smoke_dependency_wheels=evidence["smoke_dependency_wheels"],
            adopting_run_id=adopting_run_id,
        )
        if added:
            changed.append(
                f"recorded the verified {wheel_filename} SHA-256 and annotated tag"
            )

    if distribution != "dotmac-kernel":
        new_baseline = _render_source_drift_baseline()
        rendered = json.loads(new_baseline)
        if new_baseline != baseline_text:
            changed.append(
                "recomputed the published-source census from the tagged tree "
                f"({rendered['released_total']} released, "
                f"{rendered['drifted_total']} drifted)"
            )

    # Validate every premise before any file changes. A refused first
    # enrolment must not leave a half-repair that hides the stale ledger row.
    if new_ledger != ledger_text:
        LEDGER.write_text(new_ledger, encoding="utf-8")
    if new_module != module_text:
        RELEASED_TAGS_MODULE.write_text(new_module, encoding="utf-8")
    if new_baseline != baseline_text:
        SOURCE_DRIFT_BASELINE.write_text(new_baseline, encoding="utf-8")
    if new_authorization != authorization_text:
        KERNEL_AUTHORIZATION.write_text(new_authorization, encoding="utf-8")
    if new_module_verification != module_verification_text:
        MODULE_RELEASE_VERIFICATIONS.write_text(
            new_module_verification, encoding="utf-8"
        )

    return changed


def _gate2_row(gate_record: str, distribution: str, version: str) -> dict:
    """The Gate 2 fields of the record, read from the build job's `gate.json`.

    Ids and digests only: never a private file's contents or path. The ruling
    comes from the committed policy, not from the retained artifact, and the
    evidence ids must be exactly the policy's required set.
    """
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import foundation_publication_gate as gate

    try:
        selected = gate.load_policy().exceptions[(distribution, version)]
        document = json.loads(Path(gate_record).read_text(encoding="ascii"))
    except (KeyError, gate.GateIndeterminate, OSError, ValueError):
        raise ReleaseRecordError(
            f"{distribution} {version} has no readable gate-2 record or policy row"
        ) from None
    keys = {
        "gate",
        "manifest_sha256",
        "signature_sha256",
        "signer_fingerprint",
        "e3_baseline_sha256",
        "issued_at",
        "expires_at",
        "evidence",
    }
    if (
        type(document) is not dict
        or set(document) != keys
        or (document["gate"] != gate.GATE_2)
    ):
        raise ReleaseRecordError("the gate-2 record has an unexpected shape")
    for name in ("manifest_sha256", "signature_sha256", "e3_baseline_sha256"):
        if type(document[name]) is not str or not re.fullmatch(
            r"sha256:[0-9a-f]{64}", document[name]
        ):
            raise ReleaseRecordError(f"the gate-2 record's {name} is malformed")
    if type(document["signer_fingerprint"]) is not str or not re.fullmatch(
        r"SHA256:[A-Za-z0-9+/]{43}", document["signer_fingerprint"]
    ):
        raise ReleaseRecordError("the gate-2 record's signer_fingerprint is malformed")
    for name in ("issued_at", "expires_at"):
        if type(document[name]) is not str or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", document[name]
        ):
            raise ReleaseRecordError(f"the gate-2 record's {name} is malformed")
    evidence = document["evidence"]
    digest = r"sha256:[0-9a-f]{64}"
    if type(evidence) is not list or [
        item.get("id") if type(item) is dict else None for item in evidence
    ] != list(selected.required_evidence):
        raise ReleaseRecordError("the gate-2 record's evidence does not match policy")
    used: list[str] = []
    for item in evidence:
        keys = {"id", "sha256", "status"}
        if item["id"] in selected.subject_evidence:
            keys.add("subject_sha256")
        if item["status"] == "WAIVED":
            keys.add("waiver")
        if (
            set(item) != keys
            or not re.fullmatch(digest, str(item["sha256"]))
            or item["status"] not in gate.STATUSES
            or (
                "subject_sha256" in keys
                and not re.fullmatch(digest, str(item["subject_sha256"]))
            )
        ):
            raise ReleaseRecordError(
                "the gate-2 record's evidence does not match policy"
            )
        if item["status"] == "WAIVED":
            waiver = item["waiver"]
            condition = (
                selected.condition(waiver.get("condition_id"))
                if type(waiver) is dict
                and set(waiver) == {"register_ref", "condition_id"}
                else None
            )
            if (
                condition is None
                or condition.waives != item["id"]
                or waiver["register_ref"] != condition.register_ref
                or type(waiver["register_ref"]) is not int
            ):
                raise ReleaseRecordError(
                    "the gate-2 record's waiver does not match the policy condition"
                )
            used.append(condition.id)
    return {
        "gate2_manifest_sha256": document["manifest_sha256"],
        "gate2_signature_sha256": document["signature_sha256"],
        "gate2_signer_fingerprint": document["signer_fingerprint"],
        "e3_baseline_sha256": document["e3_baseline_sha256"],
        "issued_at": document["issued_at"],
        "expires_at": document["expires_at"],
        "ruling": {
            "register": selected.ruling_register,
            "version": selected.ruling_version,
        },
        # The FULL condition travels with the permanent record, so a later
        # production deploy gate can read what clears the waiver.
        "adoption_conditions": [
            condition.as_record()
            for condition in selected.adoption_conditions
            if condition.id in used
        ],
        "evidence": evidence,
    }


def write_publication_gate_record(
    *,
    distribution: str,
    version: str,
    tag: str,
    publication_gate: str,
    gate_record: str | None,
) -> list[str]:
    """Record WHICH publication gate admitted this version, by id and sha.

    Lane 3 keeps its existing fields: the row carries only the gate name. A
    row that already exists must match exactly; a disagreeing row refuses
    rather than being overwritten, because a published record is written once.
    """
    if publication_gate not in PUBLICATION_GATES:
        raise ReleaseRecordError(f"unknown publication gate {publication_gate!r}")
    row: dict = {
        "distribution": distribution,
        "version": version,
        "tag": tag,
        "publication_gate": publication_gate,
    }
    if publication_gate == "gate2_evidence":
        if not gate_record:
            raise ReleaseRecordError("--gate2-record is required for gate2_evidence")
        row.update(_gate2_row(gate_record, distribution, version))
    elif gate_record:
        raise ReleaseRecordError("--gate2-record is only valid for gate2_evidence")
    try:
        text = PUBLICATION_RECORDS.read_text(encoding="utf-8")
        ledger = json.loads(text)
    except (OSError, ValueError):
        raise ReleaseRecordError(
            "the publication-records ledger is unreadable"
        ) from None
    if (
        type(ledger) is not dict
        or ledger.get("schema") != PUBLICATION_RECORDS_SCHEMA
        or type(ledger.get("records")) is not list
    ):
        raise ReleaseRecordError("the publication-records ledger has a bad shape")
    for existing in ledger["records"]:
        if existing.get("tag") == tag:
            if existing != row:
                raise ReleaseRecordError(
                    f"{tag} already has a different publication-gate record"
                )
            return []
    ledger["records"].append(row)
    PUBLICATION_RECORDS.write_text(
        json.dumps(ledger, indent=1) + "\n", encoding="utf-8"
    )
    return [f"recorded the {publication_gate} publication gate for {tag}"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--distribution", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--tag", required=True)
    # EXACTLY ONE, and neither has a default. Omission used to mean "this
    # distribution has no migration lineage" -- and also "the caller forgot",
    # because nothing could tell them apart. argparse refuses the empty case
    # here so no release lane can express it again.
    lineage = parser.add_mutually_exclusive_group(required=True)
    lineage.add_argument(
        "--package-dir",
        help="package directory of a distribution WITH migrations, e.g. "
        "packages/dotmac-integration",
    )
    lineage.add_argument(
        "--no-lineage",
        action="store_true",
        help="declare that this distribution has NO migration lineage. An "
        "explicit claim, checked against RELEASED_TAGS -- not an omission",
    )
    parser.add_argument(
        "--import-name",
        help="e.g. dotmac_integration; derived from --package-dir when omitted",
    )
    parser.add_argument(
        "--artifact-dir",
        help="directory containing the exact build-once module wheel to record",
    )
    parser.add_argument(
        "--expected-run-id",
        help="the run id this invocation's own workflow run created the tag "
        "under; mandatory for a governed module with --artifact-dir",
    )
    parser.add_argument(
        "--expected-commit",
        help="the exact source SHA this invocation's own run tagged; "
        "mandatory for a governed module with --artifact-dir",
    )
    parser.add_argument(
        "--preflight",
        action="store_true",
        help="validate every refusal that does not need the tag, write nothing, "
        "touch no git state; requires --expected-commit (the SHA to be tagged)",
    )
    parser.add_argument(
        "--adopting-run-id",
        default=None,
        help="recovery only: this recovery run's id when it ADOPTED a tag the "
        "original run wrote (then --expected-run-id is the original run)",
    )
    parser.add_argument(
        "--publication-gate",
        choices=PUBLICATION_GATES,
        default=None,
        help="facility lane only: which publication gate admitted this version",
    )
    parser.add_argument(
        "--gate2-record",
        default=None,
        help="facility lane only: the retained .gate2/gate.json (gate2_evidence)",
    )
    args = parser.parse_args(argv)

    # The two always agree in this repository, and threading a second value
    # through three workflows is a second thing to get wrong.
    import_name = args.import_name
    if args.package_dir and not import_name:
        import_name = args.package_dir.rstrip("/").rsplit("/", 1)[-1].replace("-", "_")

    if args.preflight:
        try:
            passed = preflight_record(
                distribution=args.distribution,
                version=args.version,
                tag=args.tag,
                package_dir=args.package_dir,
                import_name=import_name,
                no_lineage=args.no_lineage,
                artifact_dir=args.artifact_dir,
                expected_run_id=args.expected_run_id,
                expected_commit=args.expected_commit,
            )
        except ReleaseRecordError as failure:
            print(f"release record preflight REFUSED: {failure}", file=sys.stderr)
            return 1
        for line in passed:
            print(f"  ok: {line}")
        for line in PREFLIGHT_SKIPPED:
            print(f"  SKIPPED (needs the tag): {line}")
        print(f"release record preflight for {args.tag} passed; nothing written")
        return 0

    try:
        changed = write_record(
            distribution=args.distribution,
            version=args.version,
            tag=args.tag,
            package_dir=args.package_dir,
            import_name=import_name,
            no_lineage=args.no_lineage,
            artifact_dir=args.artifact_dir,
            expected_run_id=args.expected_run_id,
            expected_commit=args.expected_commit,
            adopting_run_id=args.adopting_run_id,
        )
    except ReleaseRecordError as failure:
        print(f"release record REFUSED: {failure}", file=sys.stderr)
        return 1

    if args.publication_gate:
        try:
            changed += write_publication_gate_record(
                distribution=args.distribution,
                version=args.version,
                tag=args.tag,
                publication_gate=args.publication_gate,
                gate_record=args.gate2_record,
            )
        except ReleaseRecordError as failure:
            print(f"release record REFUSED: {failure}", file=sys.stderr)
            return 1
    elif args.gate2_record:
        print(
            "release record REFUSED: --gate2-record needs --publication-gate",
            file=sys.stderr,
        )
        return 1

    if not changed:
        print(f"release record for {args.tag} already complete — nothing to do")
        return 0
    for line in changed:
        print(f"  - {line}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
