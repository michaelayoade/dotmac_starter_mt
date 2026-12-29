"""One cycle: send what is owed, ask for orders, check one, carry it out.

Every order gets an answer: a refusal with a code, or the finish report.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from . import __version__, update
from . import order as orders
from .client import Client
from .config import ServerFile
from .engine import Engine
from .journal import Journal
from .order import Order
from .refusal import Refusal
from .run import Runner

LOG = logging.getLogger("dotmac.deploy_agent")
#: A control-plane clock may run this far ahead of ours.
SKEW = timedelta(minutes=5)
_UNFINISHED = ("running", "restoring")
#: While in these, nothing serves.
_CLOSED = ("restoring", "needs-choice")
_DEPLOYS = ("deploy", "try_again")
_CHANGES_DATABASE = (*_DEPLOYS, "go_back", "restore")
_STATES = ("started", "done", "failed", "skipped")
#: What a finish report can say about the database.
DATABASE = ("unchanged", "changed", "cannot_tell")
_CODE = re.compile(r"\A[a-z][a-z0-9_.-]{0,59}\Z")
#: An order number is seconds; more than this ahead is not believed.
NUMBER_AHEAD = 86400
#: Between tries to finish what did not say how it ended.
RETRY_SECONDS = 60


def _running(status: dict[str, Any]) -> str | None:
    """The image serving now."""
    if (status.get("run") or {}).get("status") in _CLOSED:
        return None
    current = status.get("current")
    return str(current["image"]) if current else None


def _moment(value: object, since: float) -> str | None:
    """An engine time from this order, not left over from an earlier one."""
    if not isinstance(value, int | float) or value < since - 1:
        return None
    return datetime.fromtimestamp(value, UTC).isoformat()


def finish_report(
    number: int, result: str, *, code: str | None = None, **facts: Any
) -> dict[str, Any]:
    """Exactly the fields of the format."""
    report: dict[str, Any] = {
        "order_number": number,
        "result": result,
        "code": code,
        "database_changed": False,
        "database": "unchanged",
        "restore_loses_work_since": None,
        "running_image": None,
        "backup_ref": None,
        "backup_time": None,
        "reopened_at": None,
        "prepare_id": None,
        "closes_app": None,
        "confirm_by": None,
        "measured": None,
        "free_space": None,
    }
    if set(facts) - set(report):
        raise ValueError("not a field of a finish report")
    return {**report, **facts}


def _database(report: dict[str, Any]) -> dict[str, Any]:
    """What the engine says of the database. Only "unchanged" counts as not
    changed; a word we do not know is "cannot tell"."""
    said = report.get("database")
    changed = bool(report.get("database_changed")) or said not in (None, "unchanged")
    if said not in DATABASE:
        said = "cannot_tell" if changed else "unchanged"
    elif changed and said == "unchanged":
        said = "cannot_tell"
    since = report.get("restore_loses_work_since")
    return {
        "database_changed": changed,
        "database": said,
        # May lie before this order: it is when the kept backup was taken.
        "restore_loses_work_since": _moment(since, 0),
    }


def _fields(order: Order) -> dict[str, Any]:
    """What the engine takes for this operation, exactly."""
    expected = order.expected_running_image or ""
    if order.operation in ("prepare", *_DEPLOYS):
        version: dict[str, Any] = {
            "image": order.image,
            "source_commit": order.source_commit,
            "expected_running_image": expected,
            "values": order.values,
        }
        if order.operation in _DEPLOYS:
            version["prepare_id"] = order.prepare_id
            version["closes_app"] = order.closes_app
            version["confirm_seconds"] = order.confirm_seconds
        return version
    if order.operation == "restore":
        return {"backup_ref": order.backup_ref, "expected_running_image": expected}
    return {"expected_running_image": expected}


class Agent:
    def __init__(
        self,
        server: ServerFile,
        client: Client,
        journal: Journal,
        engine: Engine,
        runner: Runner,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.server, self.client = server, client
        self.journal, self.engine, self.runner = journal, engine, runner
        self.clock = clock
        #: When something left unfinished on the server is next resumed.
        self._local_retry: dict[str, float] = {}

    # ── the loop: nothing here waits for the engine ──
    def cycle(self) -> None:
        self.recover()
        self.progress()
        self._flush()
        received = self.client.contact(self.contact())
        # Before any order: a long deploy must not look like no contact.
        self._contact_made()
        for envelope in received:
            self.handle(envelope)
        self.progress()
        self._flush()

    def busy(self) -> bool:
        """Is an engine run alive?"""
        return any(
            self.runner.alive(item["run"]) for item in self.journal.inflight().values()
        )

    def wait(self, sleep: Callable[[float], None] = time.sleep) -> None:
        """Follow the runs until none is alive."""
        while True:
            alive = self.busy()
            self.progress()  # after asking: a run that just ended is concluded
            if not alive and not self.busy() and not self.journal.waiting():
                break
            sleep(0.05)
        self._flush()

    def contact(self) -> dict[str, Any]:
        running = {}
        for env in self.server.environments:
            try:
                image = _running(self.engine.status(env))
            except Refusal:
                continue
            if image:
                running[env] = image
        return {
            "backups": self._backups(),
            "agent_version": __version__,
            "free_disk": shutil.disk_usage(self.journal.folder).free,
            "free_memory": _free_memory(),
            "running": running,
        }

    def _backups(self) -> dict[str, Any]:
        """What the backup check last wrote for each environment:
        ``<state_dir>/backup-status/<environment>.json``. A missing or unreadable
        file is left out; the control plane alarms when nothing arrives."""
        found = {}
        for env in self.server.environments:
            path = self.server.state_dir / "backup-status" / f"{env}.json"
            try:
                said = json.loads(path.read_bytes()[:65536])
                found[env] = {
                    "checked_at_epoch": int(said["checked_at_epoch"]),
                    "datasets": {
                        str(name): [str(code) for code in codes]
                        for name, codes in said["datasets"].items()
                    },
                }
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
        return found

    def _flush(self) -> None:
        try:
            self.client.flush(self.journal)
        except Refusal as refusal:
            LOG.warning("reports wait on this server: %s", refusal.code)

    def _contact_made(self) -> None:
        """A successful contact ends an update's probation, whichever way."""
        pending = update.state(self.server)
        if not pending:
            return
        number = pending["order_number"]
        image = pending["image"]
        if update.settle(self.server, pending):
            self._finish(finish_report(number, "succeeded", running_image=image))
        else:
            self._finish(finish_report(number, "went_back"))

    # ── checks, in the order the design gives them ──
    def handle(self, envelope: object) -> None:
        try:
            data, key = orders.verified(envelope, self.server.order_keys)
            if data.get("server_id") != self.server.server_id:
                raise Refusal("order_wrong_server")
            # The signed number itself, of any size. Numbers are seconds, and one
            # far ahead would refuse every later order, so it is not remembered.
            number = data.get("order_number")
            if type(number) is not int or number < 1:
                raise Refusal("order_malformed")
            if number > self.clock().timestamp() + NUMBER_AHEAD:
                raise Refusal(self._clock_code("number_too_far_ahead"))
            digest = orders.digest(data)
            before = self.journal.accepted(key, number)
            if before is not None and before["digest"] == digest:
                self._again(before, number)
                self._flush()
                return
            order = orders.read(data)
            # Recorded before anything else: it runs once or never.
            self.journal.accept(key, order.order_number, digest)
        except Refusal as refusal:
            LOG.warning("order not accepted: %s", refusal.code)
            number = orders.claimed_number(envelope) or 0
            if number:
                self.journal.queue_once(
                    "finish", finish_report(number, "refused", code=refusal.code)
                )
            self._flush()
            return
        try:
            self._execute(order)
        except Refusal as refusal:
            self._finish(
                finish_report(order.order_number, "refused", code=refusal.code)
            )
        self._flush()

    def _clock_code(self, otherwise: str) -> str:
        wrong = abs(self.client.transport.skew) > SKEW.total_seconds()
        return "server_clock_wrong" if wrong else otherwise

    def _again(self, before: dict[str, Any], number: int) -> None:
        """The same order once more: say how it stands. Never run it."""
        state = self.journal.read()
        pending = update.state(self.server)
        running = any(
            item["order"] and item["order"]["order_number"] == number
            for item in (
                *state["inflight"].values(),
                *state.get("waiting", {}).values(),
            )
        )
        if "finish" in before:
            self.journal.queue_once("finish", before["finish"])
        elif running or (pending and pending["order_number"] == number):
            step = before.get("step") or self._step_body(number, "accepted", "started")
            self.journal.queue_once("step", step)
        else:  # accepted, then lost before anything was started
            self._finish(finish_report(number, "refused", code="interrupted"))

    def _execute(self, order: Order) -> None:
        now = self.clock()
        if orders.parse_time(order.not_after) <= now:
            raise Refusal(self._clock_code("order_expired"))
        if orders.parse_time(order.issued_at) > now + SKEW:
            raise Refusal(self._clock_code("order_from_the_future"))
        if order.operation == orders.UPDATE_AGENT:
            if self.busy() or self.journal.waiting():
                raise Refusal("agent_busy")
            self._update_agent(order)
            return
        env = order.environment
        if env not in self.server.environments:
            raise Refusal("environment_not_allowed")
        # One order at a time for one app; other apps go on.
        if env in self.journal.inflight() or env in self.journal.waiting():
            raise Refusal("agent_busy")
        status = self.engine.status(env)
        if order.operation == "report":
            running = _running(status)
            if running is None:
                raise Refusal("nothing_recorded")
            self._finish(
                finish_report(order.order_number, "succeeded", running_image=running)
            )
            return
        request = {"order": order.as_json(), "fields": _fields(order)}
        running = self._running_elsewhere()
        if running:
            # The engine takes one order at a time. Held here, so that it starts
            # only while the order is still good.
            self.journal.wait_for(env, request)
            self._step(order.order_number, f"waiting_for.{running}", "started")
            return
        self._begin(env, request, status, waited=False)

    def _running_elsewhere(self) -> str | None:
        for env, item in self.journal.inflight().items():
            if self.runner.alive(item["run"]) or item.get("unsure_until", 0) > (
                self.clock().timestamp()
            ):
                return env
        return None

    def _begin(
        self,
        env: str,
        request: dict[str, Any],
        status: dict[str, Any],
        *,
        waited: bool,
    ) -> None:
        order = request["order"]
        item = {
            "order": order,
            "run": f"{order['order_number']}-0",
            "offset": 0,
            "run_before": (status.get("run") or {}).get("id"),
            "started_at": self.clock().timestamp(),
            "stepped": False,
            "report": None,
            "attempts": 0,
            "retry_at": 0.0,
            "waited": waited,
        }
        self._start(env, item, order["operation"], request["fields"])

    def _start_waiting(self) -> None:
        """The longest waiting order follows as soon as no run is alive."""
        waiting = self.journal.waiting()
        for env in sorted(waiting, key=lambda e: waiting[e]["order"]["order_number"]):
            if self._running_elsewhere():
                return
            request = waiting[env]
            order = request["order"]
            self.journal.stop_waiting(env)
            try:
                if orders.parse_time(order["not_after"]) <= self.clock():
                    raise Refusal("order_expired")
                if env not in self.server.environments:
                    raise Refusal("environment_not_allowed")
                status = self.engine.status(env)
                self._begin(env, request, status, waited=True)
            except Refusal as refusal:
                self._gave_up(env, order, refusal.code)

    def _gave_up(self, env: str, order: dict[str, Any], code: str) -> None:
        """A waiting order that did not run. The control plane already has it as
        running, so it ends as failed with nothing changed, never as refused."""
        number = order["order_number"]
        self._step(number, f"refused.{code}"[:60], "failed")
        try:
            running = _running(self.engine.status(env))
        except Refusal:
            running = None
        expected = order["expected_running_image"]
        unchanged = expected is None or running == expected
        self._finish(
            finish_report(
                number,
                "failed_unchanged" if unchanged else "abandoned",
                running_image=running,
            )
        )

    # ── carrying out ──
    def _start(
        self,
        env: str,
        item: dict[str, Any],
        operation: str,
        fields: dict[str, Any],
    ) -> None:
        """Written down first, so a restarted agent finds it."""
        self.journal.begin(env, item)
        request = json.dumps({"operation": operation, "fields": fields}).encode()
        try:
            known = self.runner.start(
                item["run"], self.engine.carry_out_argv(env), request
            )
        except Refusal:
            self.journal.end(env)
            raise
        if not known:  # it may yet start: the unit is looked at before anything
            unsure = self.clock().timestamp() + RETRY_SECONDS
            self.journal.patch(env, unsure_until=unsure)

    def progress(self) -> None:
        for env, item in self.journal.inflight().items():
            try:
                self._advance(env, item)
            except Refusal as refusal:
                LOG.warning("outcome of %s not yet known: %s", env, refusal.code)
        self._settle_confirms()
        self._start_waiting()

    def _settle_confirms(self) -> None:
        """Once the engine no longer waits: confirmed, or gone back by itself.
        The second is said of the deploy order; an ordered go-back says its own."""
        inflight = self.journal.inflight()
        for env, item in self.journal.confirms().items():
            if env in inflight:
                continue
            try:
                status = self.engine.status(env)
            except Refusal:
                continue
            if status.get("confirm"):
                continue
            expired = status.get("confirm_expired") or {}
            running = _running(status)
            if expired.get("image") == item["image"] and running != item["image"]:
                self._finish(
                    {
                        **item["report"],
                        "result": "went_back",
                        "running_image": running,
                    }
                )
            self.journal.settled(env)

    def _advance(self, env: str, item: dict[str, Any]) -> None:
        # Asked before reading, so nothing written by a finished run is missed.
        alive = self.runner.alive(item["run"])
        lines, offset = self.runner.read(item["run"], item["offset"])
        order = item["order"]
        for said in lines:
            if isinstance(said.get("finish"), dict):
                item["report"] = said["finish"]
            elif order and said.get("state") in _STATES:
                item["stepped"] = True
                self._step(order["order_number"], str(said.get("step")), said["state"])
        item["offset"] = offset
        self.journal.patch(
            env, offset=offset, report=item["report"], stepped=item["stepped"]
        )
        if alive:
            return
        unsure = item.get("unsure_until", 0)
        if item["report"] is None and self.clock().timestamp() < unsure:
            return
        if order is None:  # something typed on the server, resumed
            self.runner.discard(item["run"])
            self.journal.end(env)
            return
        report = item["report"]
        final = report is not None and report.get("result") != "abandoned"
        if final and not (item["attempts"] and report.get("result") == "refused"):
            self._conclude(env, item, report)
        else:
            self._recover_order(env, item)

    def _conclude(self, env: str, item: dict[str, Any], report: dict[str, Any]) -> None:
        """Turn the engine's report into ours, keeping only what this order can
        have done."""
        order, since = item["order"], item["started_at"]
        number, operation = order["order_number"], order["operation"]
        result = str(report.get("result"))
        facts: dict[str, Any] = {"running_image": report.get("running_image") or None}
        refused_at_once = result == "refused" and not item["stepped"]
        if refused_at_once and item.get("waited"):
            self._gave_up(env, order, str(report.get("code")))
        elif refused_at_once:
            code = str(report.get("code"))
            self._finish(
                finish_report(
                    number, result, code=code if _CODE.fullmatch(code) else "engine"
                )
            )
        else:
            if result == "refused":  # work had begun: it cannot have been refused
                result = "abandoned"
            if operation in _CHANGES_DATABASE:
                facts.update(_database(report))
            if operation in (*_DEPLOYS, "back_up"):
                taken = _moment(report.get("backup_at"), since)
                if taken and report.get("backup_ref"):
                    facts.update(backup_ref=report["backup_ref"], backup_time=taken)
            if operation in (*_DEPLOYS, "restore"):
                facts["reopened_at"] = _moment(report.get("reopened_at"), since)
            if operation == "prepare" and result == "succeeded":
                for name in ("prepare_id", "closes_app", "measured", "free_space"):
                    facts[name] = report.get(name)
            waits = None
            if operation in _DEPLOYS and result == "succeeded":
                waits = _moment(report.get("confirm_by"), since)
            sent = finish_report(number, result, confirm_by=waits, **facts)
            if waits:  # kept: going back later is said of this same order
                self.journal.await_confirm(
                    env, {"image": order["image"], "report": sent}
                )
            self._finish(sent)
        self.runner.discard(item["run"])
        self.journal.end(env)

    def _refuse(self, env: str, item: dict[str, Any], code: str) -> None:
        number = item["order"]["order_number"]
        # Work began and nothing says how it ended: the database is not known.
        unknown: dict[str, Any] = {}
        if item["order"]["operation"] in _CHANGES_DATABASE:
            unknown = {"database_changed": True, "database": "cannot_tell"}
        result = (
            finish_report(number, "abandoned", **unknown)
            if item["stepped"]
            else finish_report(number, "refused", code=code)
        )
        self._finish(result)
        self.runner.discard(item["run"])
        self.journal.end(env)

    def _step_body(self, number: int, name: str, state: str) -> dict[str, Any]:
        return {
            "order_number": number,
            "step": name[:60],
            "state": state,
            "time": self.clock().isoformat(),
        }

    def _step(self, number: int, name: str, state: str) -> None:
        body = self._step_body(number, name, state)
        self.journal.remember(number, "step", body)
        self.journal.queue("step", body)

    def _finish(self, report: dict[str, Any]) -> None:
        self.journal.remember(report["order_number"], "finish", report)
        self.journal.queue("finish", report)

    def _update_agent(self, order: Order) -> None:
        assert order.image is not None and order.source_commit is not None
        self.journal.agent_order(order.order_number)
        try:
            update.install(
                self.server,
                order.image,
                order.source_commit,
                order.order_number,
                clock=lambda: self.clock().timestamp(),
            )
        finally:  # installed or refused, it is answered elsewhere
            self.journal.agent_order(None)
        raise SystemExit(0)  # the launcher starts the new one

    # ── after a crash or a reboot ──
    def recover(self) -> None:
        state = self.journal.read()
        number = state["agent_order"]
        if number is not None:
            if not update.state(self.server):  # stopped before the switch
                self._finish(finish_report(number, "refused", code="interrupted"))
            self.journal.agent_order(None)
        for env in self.server.environments:
            if env in state["inflight"]:
                continue
            now = self.clock().timestamp()
            try:
                found = self.engine.status(env)
                status = (found.get("run") or {}).get("status")
                # Unconfirmed too long: `resume` goes back, the control plane
                # reachable or not.
                pending = found.get("confirm")
                overdue = bool(pending) and now >= pending["by"]
                if status not in _UNFINISHED and not overdue:
                    continue
                if now < self._local_retry.get(env, 0):
                    continue
                self._local_retry[env] = now + RETRY_SECONDS
                item: dict[str, Any] = {
                    "order": None,
                    "run": f"local-{env}",
                    "offset": 0,
                    "report": None,
                    "stepped": False,
                }
                if not self.runner.alive(item["run"]):
                    self._start(env, item, "resume", {})
            except Refusal as refusal:
                LOG.warning("cannot resume %s: %s", env, refusal.code)

    def _recover_order(self, env: str, item: dict[str, Any]) -> None:
        """The run ended without saying how: ask the engine's own record."""
        order = item["order"]
        if env not in self.server.environments:
            self._refuse(env, item, "interrupted")
            return
        now = self.clock().timestamp()
        if now < item["retry_at"]:
            return
        status = self.engine.status(env)
        if order["operation"] == "prepare":
            self._recover_prepare(env, item, status)
            return
        run = status.get("run") or {}
        # `try_again` carries the earlier run on; the others start one.
        ours = run.get("id") != item["run_before"] or order["operation"] == "try_again"
        if run.get("status") not in _UNFINISHED and not (
            ours and order["operation"] in _CHANGES_DATABASE
        ):
            self._refuse(env, item, "interrupted")
            return
        self.runner.discard(item["run"])
        attempts = item["attempts"] + 1
        item.update(
            run=f"{order['order_number']}-{attempts}",
            offset=0,
            report=None,
            attempts=attempts,
            retry_at=now + RETRY_SECONDS,
            unsure_until=0.0,
        )
        self._start(env, item, "resume", {})

    def _recover_prepare(
        self, env: str, item: dict[str, Any], status: dict[str, Any]
    ) -> None:
        order, prepared = item["order"], status.get("prepared") or {}
        if prepared.get("image") != order["image"] or prepared.get("at", 0) < int(
            item["started_at"]
        ):
            self._refuse(env, item, "interrupted")
            return
        self._conclude(
            env,
            item,
            {
                "result": "succeeded",
                "running_image": _running(status),
                "prepare_id": prepared.get("id"),
                "closes_app": prepared.get("closed"),
                "measured": prepared.get("measured"),
                "free_space": prepared.get("free_space"),
            },
        )


def _free_memory() -> int:
    """Linux says what is available; elsewhere it is not known and reads 0."""
    try:
        with open("/proc/meminfo", encoding="ascii") as handle:
            for line in handle:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    try:
        return os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (ValueError, OSError):
        return 0


def run_forever(agent: Agent, sleep: Callable[[float], None] = time.sleep) -> None:
    with agent.journal.only_one():
        while True:
            try:
                agent.cycle()
                for _ in range(agent.server.poll_seconds):
                    sleep(1)
                    if agent.journal.inflight() or agent.journal.waiting():
                        agent.progress()
                        agent._flush()
            except Refusal as refusal:
                LOG.warning("cycle stopped: %s", refusal.code)
                sleep(agent.server.poll_seconds)
