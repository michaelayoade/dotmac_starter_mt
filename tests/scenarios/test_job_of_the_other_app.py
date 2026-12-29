"""A job of the other application, named on a record here: a person searches it
by its number, picks what is offered, and only the reference is kept. Where
nothing answers there, the typed number stays "not checked". Written new, not
run.

Who answers is this same composed product, over its real route and with a find
key made on the keys page: two installations with separate records are not
proved. Stand-in: the wire between them, a server on this computer with a made-up
certificate authority that passes each search on to that route.
"""

from __future__ import annotations

import html
import re
import socket
import ssl
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from dotmac_connector_app_feed.search import (
    CAPABILITY,
    CONNECTOR_KEY,
    KEY_BINDING,
    WorkSearchConnector,
)
from dotmac_integration import ConnectorRegistry, connector_source
from dotmac_integration.other_work import SHARED, TELLS_OF
from dotmac_inventory.models import MaterialRequest
from dotmac_kernel.other_work import CONFIRMED, NOT_CHECKED
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_projects.models import ProjectTask
from dotmac_ticketing.models import TenantTicket
from dotmac_work_orders.models import WorkOrder
from sqlalchemy import func, select

from tests.scenarios.access import ADMIN
from tests.scenarios.books import open_books
from tests.scenarios.browser import Browser, browsers
from tests.scenarios.journey import Held, act, make
from tests.scenarios.other_app import connection_key, hashing_keys, sealing
from tests.scenarios.people import Cast
from tests.scenarios.queued import queues_a_run
from tests.scenarios.roles import SETUP
from tests.scenarios.second_step import signs_in_as
from tests.scenarios.test_equipment_is_installed import stock_setup_hired

_THERE = "sub.example.test"
_THEIR_ADDRESS = "192.0.2.10"
_STORE = ("store", "stores")
_FORM = "/admin/lists/inventory.material_request/form/create"
_FIND_RIGHTS = (
    "ticketing.ticket.find_share",
    "projects.task.find_share",
    "work_orders.visit.find_share",
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    with sealing(made), hashing_keys():
        yield made
    made.close()


@pytest.mark.journey("E69")
def test_their_job_is_found_and_named(cast: Cast, tmp_path: Path) -> None:
    held = Held()
    key = f"walk:{held.run}"
    _stock(cast, held, key)
    jobs = _their_jobs(cast, held, key)
    with cast.acting(*ADMIN) as ctx:
        for setting, value in (
            *((shared, "true") for shared in SHARED.values()),
            (TELLS_OF["task"], "title"),
        ):
            upsert_by_key(
                ctx.db, setting.domain, setting.key, value, tenant_id=ctx.tenant_id
            )
    find_key = connection_key(cast, held, f"{key}:find-key", *_FIND_RIGHTS)

    with browsers(cast) as another:
        theirs, office, store = another(), another(), another()
        signs_in_as(cast, office, ADMIN)
        signs_in_as(cast, store, _STORE)
        with _wire(theirs, tmp_path) as wire:
            _connects(cast, held, office, wire, find_key)
            counted = _counted(cast)

            for n, (kind_code, words, job_id, number, name) in enumerate(jobs):
                wire.statuses.clear()
                page = store.open(_FORM)
                offered = _find(store, page, words)
                assert wire.statuses == [200], (kind_code, wire.statuses)
                found = [value for value, said in offered if said == name]
                assert len(found) == 1, (kind_code, [said for _, said in offered])
                row = _request(cast, held, f"{key}:{kind_code}", n, found[0])
                assert (
                    row.other_work_name,
                    row.other_work_state,
                    row.other_work_kind,
                    row.other_work_id,
                    row.other_work_number,
                ) == (name, CONFIRMED, kind_code, job_id, number)
                assert str(row.other_work_connection) == held.ids["search"]
            assert _counted(cast) == counted, "a copy of a job was made"

            # nothing answers there: the number is kept as typed
            wire.down.append(True)
            words = jobs[0][1]
            offered = _find(store, store.open(_FORM), words)
            ((value, said),) = (one for one in offered if one[0])
            assert said.startswith("The other system can't be reached."), said
            row = _request(cast, held, f"{key}:unreached", len(jobs), value)
            assert (
                row.other_work_name,
                row.other_work_state,
                row.other_work_connection,
                row.other_work_kind,
                row.other_work_id,
                row.other_work_number,
            ) == (words, NOT_CHECKED, None, None, None, None)


# -- here and there ----------------------------------------------------------


def _stock(cast: Cast, held: Held, key: str) -> None:
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    stock_setup_hired(cast, held, f"{key}:stock")


def _their_jobs(
    cast: Cast, held: Held, key: str
) -> list[tuple[str, str, str, Any, str]]:
    """A ticket, a task and a visit, each made by who makes it. For each:
    ``(kind, words to search, id, number, the name a person is offered)``."""
    # a letter first: a run of digits in a title is hidden as a phone number
    title = f"Splicing at the made-up cabinet x{held.run[:8]}"
    project = f"Made-up build x{held.run[:8]}"
    with cast.acting("agent", "agent") as ctx:
        make(
            ctx,
            held,
            f"{key}:ticket",
            "ticket",
            "ticket",
            given={"title": "Made-up fault", "customer": ""},
        )
    with cast.acting("planner", "planner") as ctx:
        make(
            ctx,
            held,
            f"{key}:project",
            "project",
            "project",
            given={
                "code": f"P{held.run[:6]}",
                "name": project,
                "owner_id": ctx.actor_id,
                "template_id": "",
                "project_type_id": "",
                "customer_id": "",
                "about_id": "",
            },
        )
        act(ctx, held, f"{key}:start", "project", "project", "start")
    with cast.acting("team lead", "team_lead") as ctx:
        make(
            ctx,
            held,
            f"{key}:task",
            "task",
            "task",
            given={
                "project_id": held.ids["project"],
                "assignee_id": ctx.actor_id,
                "parent_task_id": "",
                "title": title,
            },
        )
    with cast.acting("dispatch", "planner") as ctx:
        make(
            ctx,
            held,
            f"{key}:visit",
            "visit",
            "visit",
            given={
                "public_id": f"V-{held.run[:8]}",
                "title": "Made-up visit",
                "customer_id": "",
                "warehouse_id": "",
            },
        )
    with cast.acting(*ADMIN) as ctx:
        ticket = ctx.db.get(TenantTicket, UUID(held.ids["ticket"])).number
        visit = ctx.db.get(WorkOrder, UUID(held.ids["visit"])).public_id
    # numbers only, the starting setting; a task has none and is told by title
    return [
        ("ticket", ticket, held.ids["ticket"], ticket, f"Ticket {ticket}"),
        ("task", title, held.ids["task"], None, f"Task: {title} ({project})"),
        ("visit", visit, held.ids["visit"], visit, f"Visit {visit}"),
    ]


def _counted(cast: Cast) -> tuple[int, ...]:
    with cast.acting(*ADMIN) as ctx:
        return tuple(
            ctx.db.scalar(
                select(func.count())
                .select_from(model)
                .where(model.tenant_id == ctx.tenant_id)
            )
            for model in (TenantTicket, ProjectTask, WorkOrder)
        )


def _request(cast: Cast, held: Held, key: str, n: int, job: str) -> MaterialRequest:
    """Stores saves a request naming what the box sent."""
    with cast.acting(*_STORE) as ctx:
        name = f"request-{n}"
        make(
            ctx,
            held,
            key,
            name,
            "material_request",
            given={
                "warehouse": held.ids["warehouse"],
                "to_warehouse": "",
                "visit_id": "",
                "project_id": "",
                "needed_by": ctx.now.date().isoformat(),
                "other_work_name": job,
            },
            lines={
                "material_request_line": [{"item": held.ids["item"], "quantity": "1"}]
            },
        )
        ctx.db.expire_all()
        row = ctx.db.get(MaterialRequest, UUID(held.ids[name]))
        ctx.db.expunge(row)
        return row


# -- the pages ---------------------------------------------------------------


def _find(browser: Browser, page: Any, words: str) -> list[tuple[str, str]]:
    """The Find button beside the box, as the page's script presses it: the
    words in the body of a POST, the answer is the box's new choices."""
    button = re.search(r'hx-post="([^"]*/choices/other_work_name\?[^"]*)"', page.text)
    assert button, "the page offers no search for a job there"
    cookies = browser.client.cookies
    token = cookies.get("__Host-csrf_token") or cookies.get("csrf_token")
    answer = browser.client.post(
        html.unescape(button.group(1)),
        data={"q": words, "other_work_name": ""},
        headers={"X-CSRF-Token": token or "", "HX-Request": "true"},
    )
    assert answer.status_code == 200, answer.status_code
    return [
        (html.unescape(value), html.unescape(said))
        for value, said in re.findall(
            r'<option value="([^"]*)"[^>]*>([^<]*)</option>', answer.text
        )
    ]


def _connects(
    cast: Cast,
    held: Held,
    office: Browser,
    wire: SimpleNamespace,
    find_key: str,
) -> None:
    """The administrator adds the search connection on its page, tests it, turns
    it on and says that it answers."""
    new = office.open(f"/admin/connections/new?kind={CONNECTOR_KEY}")
    made = office.send(
        new,
        "/admin/connections/new",
        kind=CONNECTOR_KEY,
        name=f"Their jobs {held.run[:8]}",
        c_address=_THERE,
        c_port="443",
        c_ca_certificate=wire.authority,
        allowed_range="192.0.2.0/24",
        **{f"p_{KEY_BINDING}": find_key},
    )
    assert made.status_code == 303, "the connection was not added"
    address = made.headers["location"]
    held.ids["search"] = address.split("?")[0].rsplit("/", 1)[1]
    with queues_a_run(cast, "integration:connection_test", "connection_test:%"):
        tried = office.send(office.open(address), f"{address}/test", activate="on")
        assert tried.status_code == 303, "the test was not asked for"
    assert wire.statuses == [200], "the test did not reach the other application"
    page = office.open(address)
    assert f'{address}/pause"' in page.text, "not turned on"
    said = office.send(page, f"{address}/answers", **{f"answers_{CAPABILITY}": "on"})
    assert said.status_code == 303, "it was not said to answer"


# -- the wire ----------------------------------------------------------------


def _certificate(name: str, signer: Any = None) -> tuple[Any, Any]:
    """A made-up authority, or with ``signer`` a server's certificate."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    issuer, issuer_key = (subject, key) if signer is None else signer
    now = datetime.now(UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(
            x509.BasicConstraints(ca=signer is None, path_length=None), critical=True
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()),
            critical=False,
        )
    )
    if signer is None:
        usage = dict.fromkeys(
            (
                "content_commitment",
                "key_encipherment",
                "data_encipherment",
                "key_agreement",
                "encipher_only",
                "decipher_only",
            ),
            False,
        )
        builder = builder.add_extension(
            x509.KeyUsage(
                digital_signature=True, key_cert_sign=True, crl_sign=True, **usage
            ),
            critical=True,
        )
    else:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False
        )
    return builder.sign(issuer_key, hashes.SHA256()), key


def _tls(folder: Path) -> tuple[str, ssl.SSLContext]:
    authority, authority_key = _certificate("made-up authority")
    leaf, leaf_key = _certificate(_THERE, (authority.subject, authority_key))
    where = folder / "server.pem"
    where.write_bytes(
        leaf.public_bytes(serialization.Encoding.PEM)
        + leaf_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(where)
    return authority.public_bytes(serialization.Encoding.PEM).decode(), context


@contextmanager
def _wire(theirs: Browser, folder: Path) -> Iterator[SimpleNamespace]:
    """The search connector with its two test seams on a server of this
    computer. Yields the authority to trust, the statuses the other application
    answered with, and ``down``: anything in it, and nothing answers."""
    authority, context = _tls(folder)
    statuses: list[int] = []
    down: list[bool] = []

    class _Passes(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            sent = {
                name: value
                for name, value in self.headers.items()
                if name.lower() not in ("host", "content-length", "connection")
            }
            answer = theirs.client.post(self.path, content=body, headers=sent)
            statuses.append(answer.status_code)
            self.send_response(answer.status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(answer.content)))
            self.end_headers()
            self.wfile.write(answer.content)

        def log_message(self, *args: object) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Passes)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    where = server.server_address[:2]

    def resolve(host: str, port: int, **_: object) -> list[tuple[Any, ...]]:
        return [(2, 1, 6, "", (_THEIR_ADDRESS, port))]

    def connect(address: tuple[str, int], timeout: float) -> socket.socket:
        if down:
            raise OSError("made up: nothing answers there")
        return socket.create_connection(where, timeout)

    registry = ConnectorRegistry(
        (WorkSearchConnector(resolve=resolve, connect=connect),)
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    connector_source.install_connector_source(lambda: registry)
    try:
        yield SimpleNamespace(authority=authority, statuses=statuses, down=down)
    finally:
        connector_source.install_connector_source(None)
        server.shutdown()
        server.server_close()
        thread.join(10)
