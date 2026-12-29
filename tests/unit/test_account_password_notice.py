"""A second step reset on the server tells the addresses confirmed under My
devices, or says that it did not; a changed password is told, a first one not
(D-913). Written new, not run."""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from dotmac_kernel import (
    account_notices,
    app_keys,
    one_time_links,
    second_factor,
    settings_crypto,
    staff_sign_in,
)
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.models import (
    AuthSession,
    Party,
    PartyType,
    SecondFactor,
    Tenant,
    UserCredential,
)
from dotmac_staff_workspace.signin import server_commands, service
from sqlalchemy import create_engine, delete, insert, select
from sqlalchemy.orm import Session

_LINE = "Addresses confirmed under My devices were not told."


def _person(db: Session, tenant: Tenant) -> Party:
    person = Party(
        tenant_id=tenant.id,
        party_type=PartyType.person,
        display_name="Pat",
        email="pat@example.com",
    )
    db.add(person)
    db.flush()
    return person


def _reset() -> argparse.Namespace:
    return argparse.Namespace(
        command="reset-second-step", email="pat@example.com", apply=True
    )


@pytest.mark.parametrize("known", [False, True])
def test_the_reset_stands_and_says_who_was_not_told(
    db: Session,
    tenant_row: Tenant,
    monkeypatch: pytest.MonkeyPatch,
    known: bool,
) -> None:
    _person(db, tenant_row)
    done: list[object] = []
    monkeypatch.setattr(second_factor, "reset", lambda db, **k: done.append(k))

    said = server_commands.run(db, tenant_row, _reset(), addresses_known=known)

    assert len(done) == 1
    assert (_LINE in said) is not known


def test_an_assembly_that_cannot_be_loaded_is_not_an_error() -> None:
    assert not server_commands.load_assembly(None)
    assert not server_commands.load_assembly("no_such_app.assembly:assembly")
    assert server_commands.load_assembly("app.assembly:assembly")


def test_the_reset_tells_each_confirmed_address(
    db: Session, tenant_row: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    person = _person(db, tenant_row)
    sent: list[str] = []
    monkeypatch.setattr(
        account_notices,
        "create_dispatch",
        lambda db, tenant_id, **k: sent.append(k["address"]),
    )
    monkeypatch.setattr(
        account_notices.channels,
        "person_addresses",
        lambda db, t, p, code: (
            [argparse.Namespace(value="own@example.org")] if code == "email" else []
        ),
    )

    account_notices.tell(db, tenant_row.id, person.id, "taken_off")

    assert sorted(sent) == ["own@example.org", "pat@example.com"]


def test_a_changed_password_is_told_once_and_a_first_one_not(
    db: Session, tenant_row: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    person = _person(db, tenant_row)
    told: list[str] = []
    monkeypatch.setattr(
        account_notices, "tell", lambda db, t, p, what: told.append(what)
    )

    for number, purpose in enumerate(
        (one_time_links.INVITATION, one_time_links.PASSWORD_RESET)
    ):
        link = one_time_links.issue(
            db, tenant_id=tenant_row.id, party_id=person.id, purpose=purpose
        )
        assert service.set_password(db, tenant_row, link, f"long enough pass {number}")
        assert told == ["password"] * number


def test_an_invitation_after_a_password_sign_in_is_told(
    db: Session, tenant_row: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-1929: a password given without a link was theirs already."""
    person = _person(db, tenant_row)
    now = datetime.now(UTC)
    db.add(
        AuthSession(
            tenant_id=tenant_row.id,
            party_id=person.id,
            token_hash="made-up",
            expires_at=now + timedelta(hours=1),
            began=staff_sign_in.PASSWORD,
        )
    )
    db.flush()
    told: list[str] = []
    monkeypatch.setattr(
        account_notices, "tell", lambda db, t, p, what: told.append(what)
    )
    link = one_time_links.issue(
        db,
        tenant_id=tenant_row.id,
        party_id=person.id,
        purpose=one_time_links.INVITATION,
    )

    assert service.set_password(db, tenant_row, link, "long enough password")
    assert told == ["password"]


def test_of_two_links_at_once_only_one_sets_the_password(
    db: Session, tenant_row: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-2313: the other link changes the password while this one waits for the
    person's lock."""
    person = _person(db, tenant_row)
    held = UserCredential(
        tenant_id=tenant_row.id, party_id=person.id, password_hash="made-up-first"
    )
    db.add(held)
    db.flush()
    link = one_time_links.issue(
        db,
        tenant_id=tenant_row.id,
        party_id=person.id,
        purpose=one_time_links.PASSWORD_RESET,
    )
    locked = service.lock_parties

    def the_other_link_first(db: Session, **asked: object) -> object:
        result = locked(db, **asked)
        held.password_hash = "made-up-other"
        db.flush()
        return result

    monkeypatch.setattr(service, "lock_parties", the_other_link_first)

    assert not service.set_password(db, tenant_row, link, "long enough pass 9")
    assert held.password_hash == "made-up-other"


class _Database:
    """The command's database is the case's own session; the rest of the runtime
    is not asked for."""

    def __init__(self, db: Session, tenant: Tenant) -> None:
        self._held = (db, tenant)
        self.engine = db.get_bind()

    @contextmanager
    def tenant_session_by_slug(self, slug: str) -> Iterator[tuple[Session, Tenant]]:
        assert slug == self._held[1].slug
        yield self._held


_MADE_UP_WORDS = "made-up words that were read"


@pytest.mark.parametrize(
    ("keys", "why"),
    [
        ("here", ""),
        ("gone", "missing "),
        ("damaged", "cannot read the key file"),
        ("root", "must not"),
        ("unforeseen", "ValueError"),
    ],
)
def test_the_server_tells_an_address_taken_off_lately_too(
    keys: str,
    why: str,
    db: Session,
    tenant_row: Tenant,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    kept_catalogues: None,
) -> None:
    """D-2545: such an address is kept sealed, and the command opened no key:
    whoever changed it before losing the phone was not told of the reset.
    D-2562, D-2563: the reset itself goes on whatever is wrong with the keys, and
    says why and, in the history too, that the address was not told."""
    monkeypatch.setenv(app_keys.DIR_ENV_VAR, str(tmp_path / "keys"))
    monkeypatch.setenv(app_keys.NAME_ENV_VAR, "testapp")
    monkeypatch.setenv(app_keys.DATABASE_ENV_VAR, f"sqlite:///{tmp_path / 'key.db'}")
    monkeypatch.delenv(app_keys.WEB_FILE_ENV_VAR, raising=False)
    made = create_engine(f"sqlite:///{tmp_path / 'key.db'}")
    app_keys.key_checks.create(made)
    app_keys.create()
    with made.connect() as connection:
        rows = connection.execute(select(app_keys.key_checks)).mappings().all()
    made.dispose()
    db.execute(delete(app_keys.key_checks))  # the shared made-up one
    db.execute(insert(app_keys.key_checks), [dict(row) for row in rows])
    monkeypatch.setattr(settings_crypto, "_app_keys", ())
    app_keys.start_check("web", db)
    person = _person(db, tenant_row)
    now = datetime.now(UTC)
    db.add(
        SecondFactor(
            tenant_id=tenant_row.id, party_id=person.id, confirmed_at=now, stamp="made"
        )
    )
    account_notices.address_gone(
        db,
        tenant_id=tenant_row.id,
        party_id=person.id,
        channel="email",
        old="old@example.org",
    )
    # the command is a program of its own: nothing is loaded in it
    monkeypatch.setattr(settings_crypto, "_app_keys", ())
    file = tmp_path / "keys" / "web" / "web.keys"
    if keys == "gone":
        file.unlink()
    elif keys == "damaged":
        file.write_bytes(b"\xff\xfe" + file.read_bytes())
    elif keys == "root":  # production, by a login that can read main.key
        monkeypatch.setattr(app_keys, "_required", lambda: True)
    elif keys == "unforeseen":

        def broken(role: str, db: Session) -> tuple[str, ...]:
            raise ValueError(_MADE_UP_WORDS)

        monkeypatch.setattr(app_keys, "start_check", broken)
    sent: list[str] = []
    monkeypatch.setattr(
        account_notices,
        "create_dispatch",
        lambda db, tenant_id, **k: sent.append(k["address"]),
    )
    # what a module binds is asked elsewhere; here only what the kernel keeps
    monkeypatch.setattr(account_notices.channels, "connections_known", lambda: False)
    monkeypatch.setattr(
        account_notices.channels, "person_addresses", lambda db, t, p, code: []
    )
    monkeypatch.setattr(
        server_commands,
        "resolve_database_runtime",
        lambda: _Database(db, tenant_row),
    )

    done = server_commands.main(
        [
            tenant_row.slug,
            "reset-second-step",
            "--email=pat@example.com",
            "--assembly=app.assembly:assembly",
            "--apply",
        ]
    )

    assert done == 0
    assert db.scalar(select(SecondFactor.id)) is None
    here = keys == "here"
    told = ["old@example.org", "pat@example.com"] if here else ["pat@example.com"]
    assert sorted(sent) == told
    line = db.scalars(
        select(AuditEvent).where(AuditEvent.action == "second_step.reset")
    ).one()
    assert line.details == {"old_addresses_told": here}
    printed = capsys.readouterr()
    assert printed.out.startswith(f"application: {line.source_application}\n")
    assert f"old addresses told: {'yes' if here else 'no'}" in printed.out
    if not here:
        assert "are not told: " in printed.err and why in printed.err
    assert _MADE_UP_WORDS not in printed.err
