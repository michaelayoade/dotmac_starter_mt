"""Typed values, what is said for the whole file, the host's boundary, the step
function and im_0005, on PostgreSQL."""

from __future__ import annotations

import hashlib
import shutil
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from dotmac_imports import ImportMode, RunStatus, SourceDocument
from dotmac_imports.contracts import (
    ChoiceRefused,
    ColumnMapping,
    FieldSet,
    FieldSpec,
    ImportRefused,
    InvalidRunState,
    PromotionRefused,
    RowRejected,
)
from dotmac_imports.kinds import FileChoice
from dotmac_imports.reading import get_run, list_runs
from dotmac_imports.service import (
    apply_next_chunk,
    create_dry_run,
    promote,
    set_mapping,
    validate_next_chunk,
)
from dotmac_imports.steps import do_next_step
from dotmac_kernel.settings_models import SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs
from dotmac_kernel.transactions import (
    claim_conflict_savepoint_commit,
    current_conflict_savepoint,
)
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.orm import Session

from tests.imports_kit import composed
from tests.test_imports_engine_pg import (
    IMPORTS_VERSIONS,
    KIND,
    REPO_ROOT,
    Shop,
    _as_superuser,
    _scratch,
    _upgrade,
    database,  # noqa: F401 - the fixture
    shop,  # noqa: F401 - the fixture
)

HEADINGS = "Ref No,Amount Paid,Price,Due,Status"
MAPPING = ColumnMapping(
    (
        ("amount", "Amount Paid"),
        ("due", "Due"),
        ("price", "Price"),
        ("reference", "Ref No"),
        ("status", "Status"),
    )
)
TYPED = FieldSet(
    (
        FieldSpec("reference", label="Reference", required=True),
        FieldSpec("amount", label="Amount", value_type="integer", required=True),
        FieldSpec("price", label="Price", value_type="decimal", decimals=2),
        FieldSpec("due", label="Due", value_type="date"),
        FieldSpec("status", label="Status", starts=("draft",)),
    )
)
ACCOUNT = FileChoice(
    "account",
    "Bank account",
    value_type="reference",
    options=lambda db, tenant: [("a1", "Main"), ("a2", "Other")],
    destination=True,
)


def kind_of(shop: Shop, **changes: Any):  # noqa: F811
    declared: dict[str, Any] = {"fields": TYPED, "check": lambda context, record: ()}
    declared.update(changes)
    return shop.kind(**declared)


def data_of(*rows: str, above: int = 0) -> bytes:
    lines = [*["Statement"] * above, HEADINGS, *rows]
    return ("\n".join(lines) + "\n").encode()


def source_of(data: bytes) -> SourceDocument:
    return SourceDocument(uuid.uuid4(), hashlib.sha256(data).hexdigest())


def start(
    shop: Shop,  # noqa: F811
    data: bytes,
    **options: Any,
) -> tuple[uuid.UUID, SourceDocument]:
    source = source_of(data)
    with shop.tx() as db:
        run = create_dry_run(
            db,
            shop.caller,
            kind=KIND,
            source=source,
            mapping=MAPPING,
            formats={"date": "dmy", "decimal": "point"},
            **options,
        )
    return run.id, source


def steps(
    shop: Shop,  # noqa: F811
    run_id: uuid.UUID,
    data: bytes,
) -> None:
    for _ in range(20):
        if not do_next_step(
            shop.tx,
            shop.people.resolve,
            tenant_id=shop.tenant_id,
            run_id=run_id,
            open_file=lambda tenant_id, file_id: data,
        ):
            return
    raise AssertionError("the run never ended")


def test_one_unclear_value_saves_nothing(shop: Shop) -> None:  # noqa: F811
    data = data_of("A,1,10.00,01/03/2026,", "B,2,10.005,,", "C,3,,31/02/2026,paid")
    with composed(kind_of(shop)):
        run_id, _ = start(shop, data)
        steps(shop, run_id, data)
        run = shop.run(run_id)
        outcomes = shop.outcomes(run_id)
        with shop.tx() as db, pytest.raises(PromotionRefused):
            promote(db, shop.caller, run_id=run_id, source=source_of(data))
    assert (run.failed_rows, run.ok_rows) == (2, 1)
    assert outcomes[1:] == [
        (2, "error", "too_many_decimals"),
        (3, "error", "multiple_validation_errors"),
    ]
    assert shop.effects()[0] == 0


def test_the_kind_receives_the_written_form(shop: Shop) -> None:  # noqa: F811
    data = data_of('A,"1,200",5.5,1/3/2026,', above=2)
    seen: list[dict[str, str]] = []

    def write(context, record):
        seen.extend(dict(row) for row in record.rows)
        assert context.choices == {"account": "a2"}
        assert context.destination == "a2"
        return shop.write(context, record)

    with composed(kind_of(shop, write=write, choices=(ACCOUNT,))):
        run_id, source = start(shop, data, choices={"account": "a2"}, heading_row=3)
        steps(shop, run_id, data)
        with shop.tx() as db:
            apply_id = promote(db, shop.caller, run_id=run_id, source=source).run.id
        steps(shop, apply_id, data)
        run = shop.run(apply_id)
        first_row = shop.scalar(
            "SELECT max(source_row) FROM mod_imports.import_run_rows"
        )
    assert run.status == RunStatus.COMPLETED
    assert seen == [
        {
            "reference": "A",
            "amount": "1200",
            "price": "5.5",
            "due": "2026-03-01",
            "status": "",
        }
    ]
    assert first_row == 4  # the row of the file


@pytest.mark.parametrize(
    "chosen", [{}, {"account": "a3"}, {"account": "a1", "other": "x"}]
)
def test_the_choices_of_a_file_are_checked(shop: Shop, chosen: dict) -> None:  # noqa: F811
    with composed(kind_of(shop, choices=(ACCOUNT,))), pytest.raises(ChoiceRefused):
        start(shop, data_of("A,1,,,"), choices=chosen)


@pytest.mark.parametrize(
    "change",
    [
        'choices = \'{"account": "a2"}\'',
        "heading_row = 2",
        "destination = 'a2'",
        'formats = \'{"date": "mdy"}\'',
        "audience = 'customer'",
    ],
)
def test_what_a_run_was_made_with_is_fixed(shop: Shop, change: str) -> None:  # noqa: F811
    with composed(kind_of(shop, choices=(ACCOUNT,))):
        run_id, _ = start(shop, data_of("A,1,,,"), choices={"account": "a1"})
    with pytest.raises(DBAPIError, match="is fixed"), shop.tx() as db:
        db.execute(
            text(f"UPDATE mod_imports.import_runs SET {change} WHERE id = :i"),  # noqa: S608
            {"i": run_id},
        )


def test_a_file_that_cannot_be_read_ends_the_run(shop: Shop) -> None:  # noqa: F811
    data = b"\xff\xfe\x00 secret-value"
    with composed(kind_of(shop)):
        run_id, _ = start(shop, data)
        steps(shop, run_id, data)
        run = shop.run(run_id)
    assert run.status == RunStatus.FAILED
    assert run.error_code == "file_unreadable"
    assert "secret" not in (run.error_message or "")


def test_a_kind_may_replace_the_row_limit(shop: Shop) -> None:  # noqa: F811
    own = SettingSpec(
        domain="imports",
        key="test.widget_rows",
        value_type=SettingValueType("integer"),
        default=1,
        label="Widget rows",
        min_value=1,
        max_value=10,
    )
    register_specs([own])
    data = data_of("A,1,,,", "B,1,,,")
    with composed(kind_of(shop, atomic_max_rows=own)):
        run_id, _ = start(shop, data)
        steps(shop, run_id, data)
        run = shop.run(run_id)
    assert run.status == RunStatus.FAILED
    assert shop.effects()[0] == 0


class HostRefused(RuntimeError):
    code = "host.nested_transaction_completion"


@contextmanager
def boundary(db: Session) -> Iterator[list[str]]:
    """A host's command: one root, completed by the host alone."""
    db.connection()
    root = db.get_transaction()
    broken: list[str] = []

    def before_commit(session: Session) -> None:
        if not claim_conflict_savepoint_commit(session, expected_root=root):
            broken.append("commit")
            raise HostRefused("only the boundary completes")

    def after_soft_rollback(session: Session, previous) -> None:
        state = current_conflict_savepoint(session)
        if state is None or not (
            previous is state.savepoint
            or (previous.parent is state.savepoint and not previous.nested)
        ):
            broken.append("rollback")

    event.listen(db, "before_commit", before_commit)
    event.listen(db, "after_soft_rollback", after_soft_rollback)
    try:
        yield broken
    finally:
        event.remove(db, "before_commit", before_commit)
        event.remove(db, "after_soft_rollback", after_soft_rollback)


def test_the_engine_works_inside_a_host_command(shop: Shop) -> None:  # noqa: F811
    """Trial, refusal of one row and saving, each a command of a host that
    refuses every completion it did not ask for."""
    data = data_of("A,1,,,", "B,2,,,")

    def write(context, record):
        context.db.execute(
            text(
                "INSERT INTO widgets.items (tenant_id, reference, amount, number) "
                "VALUES (:t, :r, 1, 'n')"
            ),
            {"t": context.tenant_id, "r": record.first["reference"]},
        )
        if record.first["reference"] == "B":
            raise RowRejected("refused", "refused by the owner")
        return {}

    with composed(kind_of(shop, write=write)):
        run_id, source = start(shop, data, mode=ImportMode.GOOD_ROWS)
        with shop.tx() as db, boundary(db) as broken:
            validate_next_chunk(db, shop.caller, run_id=run_id, data=data)
        assert broken == []
        with shop.tx() as db, boundary(db) as broken:
            apply_id = promote(db, shop.caller, run_id=run_id, source=source).run.id
        assert broken == []
        with shop.tx() as db, boundary(db) as broken:
            apply_next_chunk(db, shop.caller, run_id=apply_id, data=data)
        assert broken == []
        run = shop.run(apply_id)
    assert (run.ok_rows, run.failed_rows) == (1, 1)
    assert shop.references() == ["A"]


def _config(admin_url: str, versions: Path):
    from alembic.config import Config

    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    return cfg


def test_im_0005_goes_up_and_down_on_a_filled_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection

    from alembic import command

    before = tmp_path / "versions"
    shutil.copytree(
        IMPORTS_VERSIONS, before, ignore=shutil.ignore_patterns("im_0005*", "__*")
    )
    with _scratch() as urls:
        _upgrade(urls[0], before)
        tenant = uuid.uuid4()
        _as_superuser(
            urls[0],
            "INSERT INTO public.tenants (id, slug, name, is_active) "
            "VALUES (:t, 'filled', 'Filled', true)",
            "INSERT INTO mod_imports.import_runs (id, tenant_id, kind, status, "
            "dry_run, mode, destination, sheet, source_file_id, "
            "source_checksum_sha256, column_mapping, total_rows, ok_rows, "
            "failed_rows, skipped_rows, source_layout, source_delimiter, "
            "source_encoding, file_claimed) "
            "VALUES (gen_random_uuid(), :t, 'a.b', 'completed', false, "
            "'all_or_nothing', '', '', gen_random_uuid(), repeat('a', 64), "
            "'[]', 1, 1, 0, 0, 'delimited', ',', 'utf-8', false)",
            t=tenant,
        )
        _upgrade(urls[0], IMPORTS_VERSIONS)

        def scalar(statement: str) -> object:
            from sqlalchemy import create_engine

            from tests.test_imports_engine_pg import _superuser_url, _url_for

            engine = create_engine(
                _url_for(_superuser_url(), urls[0].rpartition("/")[2])
            )
            with engine.connect() as conn:
                found = conn.execute(text(statement)).scalar()
            engine.dispose()
            return found

        assert scalar("SELECT heading_row FROM mod_imports.import_runs") == 1
        cfg = _config(urls[0], IMPORTS_VERSIONS)
        cfg.set_main_option(
            "version_locations",
            " ".join(
                str(REPO_ROOT / path)
                for path in (
                    "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions",
                    "alembic/versions",
                    "packages/dotmac-imports/src/dotmac_imports/migrations/versions",
                    "packages/dotmac-numbering/src/dotmac_numbering/migrations/"
                    "versions",
                )
            ),
        )
        cfg.attributes["module_plane_selections"] = (
            ModulePlaneSelection(
                module="numbering",
                planes=(ModulePlane.TENANT, ModulePlane.PLATFORM),
            ),
        )
        monkeypatch.setenv("MIGRATION_DATABASE_URL", urls[0])
        _as_superuser(
            urls[0],
            "UPDATE mod_imports.import_runs SET status = 'dry_run_ready', "
            "files_released_at = now()",
        )
        with pytest.raises(ProgrammingError, match="unfinished runs need im_0005"):
            command.downgrade(cfg, "im_0004_tenant_settings")
        _as_superuser(
            urls[0], "UPDATE mod_imports.import_runs SET status = 'completed'"
        )
        # A finished run of another audience would become staff's on the way up.
        _as_superuser(
            urls[0],
            "ALTER TABLE mod_imports.import_runs "
            "DISABLE TRIGGER import_runs_input_is_fixed",
            "UPDATE mod_imports.import_runs SET audience = 'customer'",
        )
        with pytest.raises(ProgrammingError, match="another audience need im_0005"):
            command.downgrade(cfg, "im_0004_tenant_settings")
        _as_superuser(urls[0], "UPDATE mod_imports.import_runs SET audience = 'staff'")
        command.downgrade(cfg, "im_0004_tenant_settings")
        assert (
            scalar(
                "SELECT count(*) FROM information_schema.columns WHERE table_schema = "
                "'mod_imports' AND column_name IN ('heading_row', 'choices')"
            )
            == 0
        )
        assert scalar("SELECT count(*) FROM mod_imports.import_runs") == 1
        command.upgrade(cfg, "heads")
        assert scalar("SELECT heading_row FROM mod_imports.import_runs") == 1


def test_an_amount_written_the_other_way_is_refused(shop: Shop) -> None:  # noqa: F811
    data = data_of('A,1,"1.234,56",,')
    with composed(kind_of(shop)):
        run_id, _ = start(shop, data)  # the decimal sign said is a point
        steps(shop, run_id, data)
        outcomes = shop.outcomes(run_id)
    assert outcomes == [(1, "error", "invalid_number")]


TOTAL = FileChoice("total", "File total", value_type="decimal", total_of="amount")


@pytest.mark.parametrize(("said", "saved"), [("4", 0), ("3", 2), ("3.00", 2)])
def test_a_file_whose_total_is_not_its_lines_saves_nothing(
    shop: Shop,  # noqa: F811
    said: str,
    saved: int,
) -> None:
    data = data_of("A,1,,,", "B,2,,,")
    kind = kind_of(shop, choices=(TOTAL,), money=True, good_rows_permitted=False)
    with composed(kind):
        run_id, source = start(shop, data, choices={"total": said})
        steps(shop, run_id, data)
        run = shop.run(run_id)
        if saved:
            with shop.tx() as db:
                apply_id = promote(db, shop.caller, run_id=run_id, source=source).run.id
            steps(shop, apply_id, data)
    assert shop.effects()[0] == saved
    if not saved:
        assert run.error_code == "total_differs"


def test_a_total_written_with_a_decimal_comma_is_imported(
    shop: Shop,  # noqa: F811
) -> None:
    data = data_of('A,1,"1,50",,', 'B,2,"1,50",,')
    total = FileChoice("total", "File total", value_type="decimal", total_of="price")
    fields = FieldSet(
        tuple(
            replace(f, required=True) if f.name == "price" else f for f in TYPED.fields
        )
    )
    kind = kind_of(
        shop,
        fields=fields,
        choices=(total,),
        money=True,
        good_rows_permitted=False,
    )
    formats = {"date": "dmy", "decimal": "comma"}
    source = source_of(data)
    with composed(kind):
        with shop.tx() as db:
            run_id = create_dry_run(
                db,
                shop.caller,
                kind=KIND,
                source=source,
                mapping=MAPPING,
                formats=formats,
                choices={"total": "3,00"},
            ).id
        steps(shop, run_id, data)
        with shop.tx() as db:
            apply_id = promote(db, shop.caller, run_id=run_id, source=source).run.id
        steps(shop, apply_id, data)
    assert shop.effects()[0] == 2


def test_the_choices_are_checked_again_at_the_import(
    shop: Shop,  # noqa: F811
) -> None:
    offered = [("a1", "Main")]
    account = FileChoice(
        "account",
        "Bank account",
        value_type="reference",
        options=lambda db, tenant: offered,
    )
    data = data_of("A,1,,,")
    with composed(kind_of(shop, choices=(account,))):
        run_id, source = start(shop, data, choices={"account": "a1"})
        steps(shop, run_id, data)
        offered.clear()
        with shop.tx() as db, pytest.raises(PromotionRefused, match="Bank account"):
            promote(db, shop.caller, run_id=run_id, source=source)


def test_the_columns_of_a_check_that_began_stay(shop: Shop) -> None:  # noqa: F811
    data = data_of("A,1,,,", "B,2,,,")
    with composed(kind_of(shop)):
        run_id, _ = start(shop, data)
        with shop.tx() as db:
            validate_next_chunk(db, shop.caller, run_id=run_id, data=data, chunk_size=1)
        with shop.tx() as db, pytest.raises(InvalidRunState, match="stay as they"):
            set_mapping(db, shop.caller, run_id=run_id, mapping=MAPPING)


def checked(shop: Shop, data: bytes) -> uuid.UUID:  # noqa: F811
    run_id, _ = start(shop, data)
    steps(shop, run_id, data)
    return run_id


def test_a_run_is_not_opened_by_another_audience(shop: Shop) -> None:  # noqa: F811
    with composed(kind_of(shop)):
        run_id = checked(shop, data_of("A,1,,,"))
        shop.people.audiences[shop.caller.person_id] = "customer"
        with shop.tx() as db, pytest.raises(ImportRefused, match="person_refused"):
            get_run(db, shop.caller, run_id=run_id)


def test_the_list_holds_the_callers_audience_alone(shop: Shop) -> None:  # noqa: F811
    with composed(kind_of(shop)):
        checked(shop, data_of("A,1,,,"))
        with shop.tx() as db:
            assert list_runs(db, shop.caller).total == 1
        shop.people.audiences[shop.caller.person_id] = "customer"
        with shop.tx() as db:
            assert list_runs(db, shop.caller).total == 0


def test_the_worker_ends_a_run_whose_starter_changed_audience(
    shop: Shop,  # noqa: F811
) -> None:
    data = data_of("A,1,,,")
    with composed(kind_of(shop)):
        run_id, _ = start(shop, data)
        shop.people.audiences[shop.caller.person_id] = "customer"
        steps(shop, run_id, data)
        del shop.people.audiences[shop.caller.person_id]  # to read what became
        run = shop.run(run_id)
    assert (run.status, run.error_code) == (RunStatus.FAILED, "right_removed")
