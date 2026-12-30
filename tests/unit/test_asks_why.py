"""A step that lets go asks the person why; a reversal says it is the
correction itself. New cases from the rules, not run."""

from dotmac_kernel.doctype import action, reverse


def _step(**more):
    return action("stop", "Stop", right="x.stop", from_states=("on",), **more)


def test_a_step_that_lets_go_asks_why() -> None:
    assert _step(even_off=True).asks_why


def test_a_step_that_moves_something_on_asks_none() -> None:
    assert not _step().asks_why


def test_it_asks_none_where_the_step_says_why_not() -> None:
    assert not _step(even_off=True, no_reason="It only records a fact.").asks_why


def test_reason_true_asks_whatever_else_is_said() -> None:
    assert _step(reason=True, no_reason="ignored").asks_why


def test_a_job_step_is_asked_nothing() -> None:
    assert not _step(even_off=True, job_only=True).asks_why


def test_every_reversal_says_it_is_the_correction() -> None:
    undo = reverse(right="x.reverse", from_states=("booked",), to="reversed")
    assert undo.asks_why
    assert "because" in undo.undone_by
