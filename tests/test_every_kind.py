"""Every record kind and every relationship of the composed app, on PostgreSQL.

The cases are made from the definitions (`dotmac_kernel.testing`): nothing here
is written per module. The app is the example company, which composes every
module. Its database is migrated once for the run into a template, and each
process works on a copy of its own.

Each relationship is a test of its own id. One the register gives no case is
skipped with the reason and recorded as "no record", never as passed; what of it
can be run is run first, and fails like any other. With
``DOTMAC_CASE_RESULTS`` the run writes what each case proved
(`dotmac_kernel.testing.case_results`).
"""

from __future__ import annotations

import atexit
import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_approvals.registry import RegisteredProcess
from dotmac_customers.lists import LIST_SPEC as CUSTOMERS
from dotmac_customers.models import CUSTOMER_STEPS, AccountStatus, CustomerAccount
from dotmac_kernel.audit_record import _steps_by_action
from dotmac_kernel.doctype import kind_permissions
from dotmac_kernel.doctype_resource import all_resources
from dotmac_kernel.list_action import ActionForbidden, run_action
from dotmac_kernel.modules import ModuleManifest, ModuleRegistry
from dotmac_kernel.permissions import PermissionCatalogue
from dotmac_kernel.records import RecordRegistry, validate_records
from dotmac_kernel.relationships import relationships
from dotmac_kernel.testing import case_results
from dotmac_kernel.testing.commands import Actor, tenant_session
from dotmac_kernel.testing.kind_conformance import (
    Case,
    World,
    assert_case,
    caused_cases,
    kind_cases,
    records_of,
    stepped_kinds,
    vote_case,
)
from dotmac_kernel.testing.relationship_conformance import (
    assert_relationship_case,
    proves,
    relationship_cases,
    removal_unjudged,
    run_before_drop,
    use_owner,
    use_records,
)
from dotmac_kernel.testing.samples import cannot_make, own_sample, way_of
from dotmac_kernel.testing.template_database import TemplateDatabases, TemplateSpec
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

from alembic import command
from alembic.config import Config
from app.example.assembly import assembly
from app.example.main import app as example_app
from scripts.relationship_register import given, no_case
from tests import (
    every_kind_causes,
    every_kind_reach,
    every_kind_samples,
    every_kind_scenes,
    every_kind_votes,
)
from tests.every_kind_unmade import NOBODY, UNMADE
from tests.record_app_key import record_app_key
from tests.test_durable_timers_isolation import _superuser_url, _url_for

# Naming a ledger account needs the accounting right (D-846): a sample record
# names none, so a kind is proved with its own rights.
own_sample("item", lambda ctx, n: {"stock_account": "", "cost_account": ""})
# a sample visit asks no questionnaire and no photo before Done (D-1713)
own_sample("visit", lambda ctx, n: {"questionnaire": "", "minimum_photo_count": "0"})
own_sample(
    "stock_posting",
    lambda ctx, n: {
        "stock_account": "",
        "cost_account": "",
        "intake_account": "",
        "adjustment_account": "",
        "difference_account": "",
    },
)

_ROOT = Path(__file__).resolve().parents[1]
_CONFIG = _ROOT / "app" / "example" / "alembic.ini"
# features are listed beside the modules and declare no records or jobs
_MODULES = [m for m in assembly.modules if isinstance(m, ModuleManifest)]
_RECORDS = records_of({m.code: m for m in _MODULES})
_KINDS = {item.code: item for item in all_resources()}
_JOBS = {module.code: module.jobs for module in _MODULES}
every_kind_reach.register()
every_kind_samples.register()


def test_there_is_something_to_prove() -> None:
    assert _KINDS, "no record kind is composed: every other case would be empty"


def _migrate(url: URL, target: str) -> None:
    """An empty database, brought to ``target`` as an installation's is. It
    grants nothing on the database itself, which a copy would not carry."""
    whole = url.render_as_string(hide_password=False)
    setup = create_engine(url, isolation_level="AUTOCOMMIT")
    try:
        with setup.connect() as connection:
            connection.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
            connection.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
    finally:
        setup.dispose()
    before = os.environ.get("MIGRATION_DATABASE_URL")
    os.environ["MIGRATION_DATABASE_URL"] = _url_for(
        whole, str(url.database), user="app_admin"
    )
    try:
        command.upgrade(Config(str(_CONFIG)), target)
    finally:
        if before is None:
            del os.environ["MIGRATION_DATABASE_URL"]
        else:
            os.environ["MIGRATION_DATABASE_URL"] = before


#: ``owner``: the migrations need to create in the database, and a right granted
#: on the database itself would not be copied.
_STATE = TemplateSpec(
    build=_migrate, inputs=(_CONFIG.parent, _ROOT / "alembic"), owner="app_admin"
)
#: By server: kept for the process, or every file of walks would migrate again.
_TEMPLATES: dict[str, TemplateDatabases] = {}


def _templates(superuser: str) -> TemplateDatabases:
    if superuser not in _TEMPLATES:
        _TEMPLATES[superuser] = TemplateDatabases(superuser)
        atexit.register(_TEMPLATES[superuser].close)
    return _TEMPLATES[superuser]


def made_database() -> Iterator[dict[str, str]]:
    """A migrated database of its own, copied from the run's template and
    dropped afterwards. A walk with a second installation makes another."""
    superuser = _superuser_url()
    with _templates(superuser).copy(_STATE) as copy:
        name = str(copy.database)
        server = create_engine(superuser, isolation_level="AUTOCOMMIT")
        try:
            with server.connect() as connection:
                # as a database made for this test alone: not app_admin's own
                connection.execute(
                    text(f'ALTER DATABASE "{name}" OWNER TO CURRENT_USER')
                )
                connection.execute(
                    text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin')
                )
                # a second connection that waits on a lock stops, never hangs
                connection.execute(
                    text(f"ALTER DATABASE \"{name}\" SET lock_timeout = '30s'")
                )
                for role in ("app_user", "platform_api", "outbox_dispatcher"):
                    connection.execute(
                        text(f'GRANT CONNECT ON DATABASE "{name}" TO {role}')
                    )
        finally:
            server.dispose()
        # on the copy, not the template: the key is marked with its database
        recorder = create_engine(_url_for(superuser, name))
        record_app_key(recorder)
        recorder.dispose()
        database = {
            "super": _url_for(superuser, name),
            "app": _url_for(superuser, name, user="app_user"),
        }
        try:
            yield database
        finally:
            run_before_drop(database)


@pytest.fixture(scope="module")
def database() -> Iterator[dict[str, str]]:
    yield from made_database()


def made_world(database: dict[str, str]) -> Iterator[World]:
    organisations = (uuid.uuid4(), uuid.uuid4())
    admin = create_engine(database["super"])
    with admin.begin() as connection:
        for number, organisation in enumerate(organisations):
            connection.execute(
                text(
                    "INSERT INTO tenants (id, name, slug, is_active) "
                    "VALUES (:id, :slug, :slug, true)"
                ),
                {"id": organisation, "slug": f"kit-{number}"},
            )
    admin.dispose()
    engine = create_engine(database["app"])
    person = str(uuid.uuid4())

    @contextmanager
    def context(organisation: UUID, rights: frozenset[str]):
        actor = Actor(engine, organisation, person, frozenset(rights))
        with tenant_session(engine, organisation) as db:
            actor.sign_in(db)
            yield actor.context(db)

    yield World(context, *organisations, _RECORDS)
    engine.dispose()


@pytest.fixture(scope="module")
def world(database: dict[str, str]) -> Iterator[World]:
    yield from made_world(database)


@pytest.fixture(scope="module")
def books(world: World) -> None:
    """A chart, open months and posting rules, so that a step that books can."""
    # imported here: the scenarios take their world from this module
    from tests.scenarios import roles
    from tests.scenarios.books import open_books
    from tests.scenarios.journey import Held

    for organisation in (world.organisation, world.other_organisation):
        with world.context(organisation, frozenset(roles.BOOKKEEPING)) as ctx:
            open_books(ctx, Held(), "kit")


def test_every_kind_with_steps_is_pressed() -> None:
    made = {item.model.__kind__.code for item in _KINDS.values()}
    # the customer is no resource: its steps are pressed on its list, below
    missing = sorted(set(stepped_kinds()) - made - {"customer"})
    assert not missing, "kinds with actions that no case presses:\n" + "\n".join(
        missing
    )


def test_every_kind_is_made_or_listed() -> None:
    """A kind the kit can't make is named with its reason, never left out."""
    ways = {
        code: None if cannot_make(item) else way_of(item)
        for code, item in _KINDS.items()
    }
    nobody = [code for code, (reason, _) in UNMADE.items() if reason == NOBODY]
    by_new = sum(way == "new" for way in ways.values())
    by_maker = sum(way not in (None, "new") for way in ways.values())
    print(
        f"{len(ways)} kinds: {by_new} by New, {by_maker} by their maker, "
        f"{len(UNMADE)} not judged ({len(nobody)} that nobody makes)"
    )
    wrong = [
        f"{code}: neither made nor listed"
        for code, way in sorted(ways.items())
        if way is None and code not in UNMADE
    ]
    wrong += [
        f"{code}: listed as not judged and can be made"
        for code in sorted(UNMADE)
        if ways.get(code) is not None
    ]
    wrong += [f"{code}: listed and no kind" for code in sorted(set(UNMADE) - set(ways))]
    assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize("code", sorted(_KINDS))
def test_every_kind(code: str, world: World, books: None) -> None:
    if code in UNMADE:
        pytest.skip("not judged: {} ({})".format(*UNMADE[code]))
    failed = []
    with every_kind_scenes.answered(code):
        for case in kind_cases(_KINDS[code], world.records, _JOBS):
            try:
                assert_case(case, world)
            except Exception as error:
                failed.append(f"{case.id}: {error!r}")
    assert not failed, "\n".join(failed)


@pytest.mark.parametrize("case", caused_cases(), ids=lambda case: case.id)
def test_every_cause(case, world: World, books: None) -> None:
    every_kind_causes.register()
    assert_case(case, world)


@pytest.fixture(scope="module")
def people(database: dict[str, str]) -> Iterator[every_kind_votes.People]:
    """Persons beside the kit's one: a vote needs somebody else than who asked."""
    admin, engine = create_engine(database["super"]), create_engine(database["app"])
    yield every_kind_votes.People(admin, engine)
    admin.dispose()
    engine.dispose()


@pytest.mark.parametrize("step", CUSTOMER_STEPS, ids=lambda step: step.code)
def test_every_customer_step(step, world: World) -> None:
    rights = frozenset({"customers.read", step.right})
    organisation = world.organisation
    with world.context(organisation, rights) as ctx:
        account = CustomerAccount(
            tenant_id=organisation,
            account_number=f"KIT-{uuid.uuid4().hex[:8]}".upper(),
            display_name="Kit",
            status=AccountStatus(step.from_states[0]),
        )
        with _steps_by_action([], [CustomerAccount.__table__]):  # born as it stood
            ctx.db.add(account)
            ctx.db.flush()
        record_id = str(account.id)
    version = CUSTOMERS.version
    assert version is not None and version.read is not None

    def press(held: frozenset[str]) -> None:
        with world.context(organisation, held) as ctx:
            run_action(
                replace(ctx, actor=SimpleNamespace(id=uuid.uuid4())),
                CUSTOMERS,
                step.code,
                record_id,
                {"why": "Kit"} if step.reason else {},
                version.read(ctx, record_id),
                key=f"kit:{uuid.uuid4().hex}",
            )

    # refused, whatever says so
    with pytest.raises(ActionForbidden):
        press(rights - {step.right})
    press(rights)
    with world.context(organisation, rights) as ctx:
        row = ctx.db.get(CustomerAccount, UUID(record_id))
        assert row is not None
        assert row.status.value == step.to


def test_every_vote_has_its_case() -> None:
    stepped = set(stepped_kinds().values())
    asked = {
        contribution.entry.code
        for module in _MODULES
        for contribution in module.contributions
        if isinstance(contribution.entry, RegisteredProcess)
        and contribution.entry.record in stepped
    }
    cast = {code for code, _ in every_kind_votes.VOTES}
    assert not asked - cast, f"processes nobody votes on here: {sorted(asked - cast)}"


@pytest.mark.parametrize("vote", sorted(every_kind_votes.VOTES), ids=":".join)
def test_every_vote(
    vote: tuple[str, str],
    world: World,
    books: None,
    people: every_kind_votes.People,
) -> None:
    make = every_kind_votes.VOTES[vote]
    assert_case(
        vote_case(":".join(("vote", *vote)), lambda w: make(w, people, vote[1])), world
    )


def _records_with(off: frozenset[str]) -> RecordRegistry:
    """The application's record registry, those modules switched off."""
    state = example_app.state
    of_modules = {p.code for m in _MODULES for p in m.permissions}
    rights = tuple(p for p in kind_permissions() if p.code not in of_modules)
    return validate_records(
        _MODULES,
        lists=state.list_registry,
        permissions=PermissionCatalogue.from_manifests(_MODULES, kernel=rights),
        catalogues=state.wording_registry.catalogue_map(),
        enabled={m.name for m in _MODULES if m.code not in off},
    )


# with the manifests: events, actions and what each needs are in it too; with
# the links, as the register reads them
_SEEN = ModuleRegistry._with_links(_MODULES)
_ROWS = {item.id: item for item in relationships(_SEEN)}
_RELATIONSHIPS = list(_ROWS)


@pytest.fixture(scope="module")
def shown(database: dict[str, str]) -> None:
    """What the cases of a relationship are given beside the definitions."""
    use_owner(database["super"])
    use_records(_records_with)
    every_kind_scenes.register(_MODULES)
    case_results.load_own_cases()


@pytest.fixture(scope="module")
def register(shown: None) -> dict[str, dict[str, str]]:
    return given(tuple(_ROWS.values()), _SEEN)


def test_there_are_relationships_and_every_own_case_names_one() -> None:
    assert _RELATIONSHIPS, "the register is empty: nothing is proven"
    named = {r for one in case_results.load_own_cases() for r in one.relationships}
    unknown = sorted(named - set(_RELATIONSHIPS))
    assert not unknown, "own cases of no relationship:\n" + "\n".join(unknown)


@pytest.mark.parametrize("relationship_id", _RELATIONSHIPS)
def test_every_relationship(
    relationship_id: str, world: World, books: None, register: dict
) -> None:
    row = _ROWS[relationship_id]
    said = register[relationship_id]
    written = bool(said["general"] or said["own"])
    why = no_case(row, _SEEN)  # could not pass whatever the product does
    built = [] if why else relationship_cases(relationship_id, _SEEN)
    scenes = [case for case in built if case.id.endswith(":scene")]
    cases = [
        (case, "general", proves(case.id) if written else "")
        for case in built
        if case not in scenes
    ]
    cases += [
        (Case(own.id, own.run, own.plant), "own", own.property)
        for own in case_results.own_cases(relationship_id)
    ]
    failed = []
    for case, kind, proven in cases:
        try:
            with case_results.recorded(
                relationship_id, case.id, property=proven, kind=kind
            ):
                assert_relationship_case(case, world)
        except Exception as error:
            failed.append(f"{case.id}: {error!r}")
    assert not failed, "\n".join(failed)
    if not written:
        case_results.record_result(
            relationship_id,
            f"{relationship_id}:none",
            case_results.NO_RECORD,
            property="",
            kind="general",
        )
        if scenes:
            why = "no scene"
        pytest.skip(f"no case: {why or removal_unjudged(row) or said['why']}")
