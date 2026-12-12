"""Only a tick-1 baseline separates "never done" from "done one early".

Both look identical at the milestone boundary: in each case the milestone is
already true when its predecessor completes. Measured on the same scenario
twice -- once where Apply filters was never clicked, once where it was, and
both reported the same unproven flag.

A milestone false before the agent acted at all, and true later, was made
true by the run. Which window the action landed in is bookkeeping.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runner import unproven  # noqa: E402


def _live(index=0, moves=0, baseline=None) -> dict:
    live = {"milestone_index": index, "milestone_moves": moves}
    if baseline is not None:
        live["baseline"] = baseline
    return live


def test_true_from_the_start_and_never_acted_on_is_unproven():
    assert unproven(_live(index=2, moves=0, baseline={2: True})) is True


def test_false_at_the_start_and_true_later_is_proven_whenever_it_happened():
    """The work-ahead case: the agent clicked Apply while still inside the
    previous milestone's window, so this one has no moves of its own."""
    assert unproven(_live(index=2, moves=0, baseline={2: False})) is False


def test_a_move_in_its_own_window_proves_it_regardless_of_baseline():
    assert unproven(_live(index=1, moves=1, baseline={1: True})) is False


def test_without_a_baseline_it_behaves_as_before():
    """A gate failure ends before the sweep, and results written earlier
    have none. Absent must not silently turn every milestone proven."""
    assert unproven(_live(index=0, moves=0)) is True
    assert unproven(_live(index=0, moves=1)) is False


def test_a_milestone_missing_from_the_baseline_is_assumed_true():
    """Assume the strict reading when the sweep could not judge it."""
    assert unproven(_live(index=5, moves=0, baseline={0: False})) is True
