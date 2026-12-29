"""What an audit write can name (``scripts/audit_names.py``).

Planted sources say what is judged; the last case judges the tree itself.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import audit_names

_WRITES = """
def write_audit_event(db, *, action):
    pass


STEPS = (("open", "Open"), ("shut", "Shut"))


def literal(db):
    write_audit_event(db, action="sales.order.agreed")


def chosen(db, on):
    write_audit_event(db, action="door.on" if on else "door.off")


def looped(db):
    for code, _ in STEPS:
        write_audit_event(db, action=f"door.{code}")


def _audit(db, verb):
    write_audit_event(db, action="party." + verb)


def merge(db):
    _audit(db, "merged")


def unsaid(db, row):
    write_audit_event(db, action=row.action)
"""


def _read(source: str) -> list[audit_names.Said]:
    space = SimpleNamespace(STEPS=(("open", "Open"), ("shut", "Shut")))
    sources = audit_names.Sources({"planted": ("planted.py", source)})
    return audit_names.Reader(sources, {"planted": space}).read()


def test_names_are_read_however_they_are_built() -> None:
    assert {s.value for s in _read(_WRITES) if s.value} == {
        "sales.order.agreed",
        "door.on",
        "door.off",
        "door.open",
        "door.shut",
        "party.merged",
    }


def test_what_cannot_be_worked_out_is_said() -> None:
    [unsaid] = [s for s in _read(_WRITES) if s.value is None]
    assert "row.action" in unsaid.why


def test_one_unreadable_value_takes_no_other_name_with_it() -> None:
    read = _read(
        "def _note(db, verb):\n"
        "    write_audit_event(db, action=f'door.{verb}')\n\n"
        "def press(db, row):\n"
        "    _note(db, 'opened')\n"
        "    _note(db, row.verb)\n"
        "    _note(db, 'shut')\n"
    )
    assert sorted(s.value for s in read if s.value) == ["door.opened", "door.shut"]
    [unsaid] = [s for s in read if s.value is None]
    assert "row.verb" in unsaid.why
    assert unsaid.where == "planted.py:6"


def test_a_name_the_app_never_declared_is_a_finding() -> None:
    declared = frozenset({"door.on", "door.off", "door.open", "door.shut"})
    found = audit_names.undeclared(_read(_WRITES), declared)
    assert [name for name, _ in found] == ["party.merged", "sales.order.agreed"]


def test_another_ledger_is_not_judged() -> None:
    assert _read("def f(db):\n    record(db, action='credential.changed')\n") == []


def test_a_commands_own_action_is_said_to_be_judged_when_it_is_built() -> None:
    [said] = _read(
        "def run(db, command: Command):\n"
        "    write_audit_event(db, action=command.action)\n"
    )
    assert (said.value, said.why) == (None, audit_names.BUILT)


def test_a_writer_imported_inside_the_caller_is_followed() -> None:
    files = {
        "kept": (
            "kept.py",
            "def audit(db, action):\n    write_audit_event(db, action=action)\n",
        ),
        "user": (
            "user.py",
            "def move(db):\n"
            "    from kept import audit\n"
            "    audit(db, 'address.moved')\n",
        ),
    }
    spaces = {"kept": SimpleNamespace(), "user": SimpleNamespace()}
    read = audit_names.Reader(audit_names.Sources(files), spaces).read()
    assert [s.value for s in read] == ["address.moved"]


def test_a_writer_that_is_handed_on_is_said() -> None:
    [said] = _read(
        "def _audit(db, action):\n"
        "    write_audit_event(db, action=action)\n\n"
        "def sign_in(db, audit):\n"
        "    record = _audit if audit else None\n"
        "    record(db, 'session.made')\n"
    )
    assert said.value is None
    assert said.why == "_audit is handed on, not called"


_BOUND = (
    "from dotmac_kernel.audit import write_audit_event\n"
    "from dotmac_settings_admin.audit_seam import configure_audit_writer\n"
)


def test_the_writer_bound_to_settings_admin_is_no_finding() -> None:
    assert _read(f"{_BOUND}configure_audit_writer(write_audit_event)\n") == []
    packaged = _BOUND.replace("settings_admin.audit_seam", "settings_admin")
    assert _read(f"{packaged}configure_audit_writer(write_audit_event)\n") == []


def test_the_same_writer_handed_to_another_function_is_found() -> None:
    for press in (
        "keep(write_audit_event)",
        "configure_audit_writer(write_audit_event, 1)",
        "configure_audit_writer(writer=write_audit_event)",
    ):
        [said] = _read(f"{_BOUND}{press}\n")
        assert said.why == "write_audit_event is handed on, not called", press


def test_a_configure_audit_writer_of_another_module_is_found() -> None:
    for source in (
        _BOUND.replace("dotmac_settings_admin.audit_seam", "elsewhere"),
        "from dotmac_kernel.audit import write_audit_event\n"
        "def configure_audit_writer(writer):\n    pass\n",
        f"{_BOUND}configure_audit_writer = print\n",
    ):
        [said] = _read(f"{source}configure_audit_writer(write_audit_event)\n")
        assert said.why == "write_audit_event is handed on, not called", source


def test_an_undeclared_action_through_the_bound_writer_is_still_found() -> None:
    read = _read(
        f"{_BOUND}configure_audit_writer(write_audit_event)\n"
        "def save(db):\n"
        "    require_audit_writer()(db, action='settings.never_declared')\n"
    )
    found = audit_names.undeclared(read, frozenset())
    assert [name for name, _ in found] == ["settings.never_declared"]


def test_a_name_put_into_what_a_recorder_writes_is_read() -> None:
    read = _read(
        "def _note(recorder, action):\n"
        "    recorder.audit(AuditEntry(action, 1))\n\n"
        "def close(recorder):\n"
        "    _note(recorder, 'ticket.closed')\n"
        "    AuditEntry(action='ticket.opened')\n"
    )
    assert sorted(s.value for s in read) == ["ticket.closed", "ticket.opened"]


def test_a_case_that_replaces_the_writer_is_found(tmp_path: Path) -> None:
    source = (
        "def _audit(db, verb):\n"
        "    write_audit_event(db, action='party.' + verb)\n\n"
        "def merge(db):\n"
        "    _audit(db, 'merged')\n"
    )
    reader = audit_names.Reader(
        audit_names.Sources({"planted": ("planted.py", source)}), {}
    )
    reader.read()
    assert reader.own == {("planted", "_audit")}
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_planted.py").write_text(
        "import planted\n\n"
        "def test_one(monkeypatch):\n"
        "    monkeypatch.setattr('a.write_audit_event', print)\n\n"
        "def test_two():\n"
        "    planted._audit = print\n",
        encoding="utf-8",
    )
    assert audit_names.replaced(tmp_path, frozenset(reader.own)) == {
        ("tests/test_planted.py", "test_one", "write_audit_event"),
        ("tests/test_planted.py", "test_two", "_audit"),
    }


def test_a_loop_over_collections_added_or_chosen_is_read() -> None:
    read = _read(
        "def vote(db, own):\n"
        "    for action in ('a.voted',) + (('a.own',) if own else ()):\n"
        "        write_audit_event(db, action=action)\n"
    )
    assert sorted(s.value for s in read) == ["a.own", "a.voted"]


def test_a_writer_under_another_name_is_followed_from_a_file_not_loaded() -> None:
    files = {
        "kept": (
            "kept.py",
            "def audit(db, action):\n    write_audit_event(db, action=action)\n",
        ),
        "user": (
            "user.py",
            "from kept import audit as note\n"
            "from ledger import write_audit_event as put\n\n"
            "def move(db):\n"
            "    note(db, 'address.moved')\n"
            "    put(db, action='address.left')\n",
        ),
    }
    read = audit_names.Reader(audit_names.Sources(files), {}).read()
    assert sorted(s.value for s in read) == ["address.left", "address.moved"]


def _listed(root: Path, row: str) -> list[str]:
    (root / "scripts").mkdir()
    (root / audit_names.LIST).write_text(f"# read\n{row}\n", encoding="utf-8")
    return audit_names.against(["WORKED OUT a.py: why"], audit_names.known(root))


def test_a_listed_finding_passes(tmp_path: Path) -> None:
    assert _listed(tmp_path, "WORKED OUT a.py: why\tdoor.open, declared") == []


def test_a_listed_line_that_is_gone_is_a_finding(tmp_path: Path) -> None:
    assert _listed(tmp_path, "WORKED OUT b.py: why\tdoor.open, declared") == [
        "LISTED, GONE WORKED OUT b.py: why",
        "WORKED OUT a.py: why",
    ]


def test_an_undeclared_name_cannot_be_listed(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError):
        _listed(tmp_path, "UNDECLARED a.py writes door.open\tread")


@pytest.mark.slow
def test_every_written_audit_action_is_declared() -> None:
    found, _ = audit_names.check(audit_names.ROOT)
    assert not found, found


@pytest.mark.parametrize(
    "use",
    [
        "def save(db):\n    w = require_audit_writer()\n    w(db, action='a.b')\n",
        "def save(db):\n    w = require_audit_writer\n    w()(db, action='a.b')\n",
        "def save(db):\n    keep(require_audit_writer())\n",
        "def save(db):\n    return require_audit_writer()\n",
        "from seam import require_audit_writer as writer\n",
    ],
)
def test_the_handed_out_writer_is_only_called_at_once(use: str) -> None:
    said = [s.why for s in _read(use)]
    assert "require_audit_writer is not called at once" in said, use


def test_the_bare_check_and_the_direct_call_are_no_finding() -> None:
    read = _read(
        "from seam import require_audit_writer\n"
        "def save(db):\n"
        "    require_audit_writer()\n"
        "    require_audit_writer()(db, action='a.b')\n"
    )
    assert [(s.value, s.why) for s in read] == [("a.b", "")]
