"""Told opens only the named writer's open tables; a late lock needs the root."""

from types import SimpleNamespace

import pytest
from dotmac_kernel import command_guard


class _Db:
    def flush(self) -> None:
        pass

    def refresh(self, row: object, with_for_update: bool = False) -> None:
        pass


def _row(schema: str, name: str) -> SimpleNamespace:
    return SimpleNamespace(__table__=SimpleNamespace(schema=schema, name=name))


def test_told_opens_only_the_tables_that_name_the_writer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        command_guard,
        "_writers",
        {
            ("mod_a", "waiting"): ("a", frozenset({"let_go"})),
            ("mod_a", "other"): ("a", frozenset({"elsewhere"})),
            ("mod_c", "third"): ("c", frozenset({"let_go"})),
        },
    )
    run = command_guard._Run(frozenset({("mod_b", "holds")}), "b")
    token = command_guard._running.set(run)
    try:
        with command_guard.told(_Db(), "a", "let_go"):  # type: ignore[arg-type]
            inside = command_guard._running.get()
            assert inside is not None
            assert inside.tables == {("mod_a", "waiting")}
        assert command_guard._running.get() is run
    finally:
        command_guard._running.reset(token)


def test_a_late_lock_needs_the_root_and_a_declared_table() -> None:
    declared = frozenset({("mod_b", "holds")})
    for run in (
        command_guard._Run(declared, "b"),
        command_guard._Run(frozenset(), "b", rooted=True),
    ):
        token = command_guard._running.set(run)
        try:
            with pytest.raises(command_guard.UnguardedWriteError):
                command_guard.hold_under_root(
                    _Db(),  # type: ignore[arg-type]
                    [_row("mod_b", "holds")],
                )
        finally:
            command_guard._running.reset(token)
