"""What the decider was offered, what it picked, and how acts resolved.

A 14-tick run reported "nothing typed yet" and it took a trace dig to learn
why: the snapshot never classified the cell as fillable, so TYPE_TEXT was
never in reach. Jev chose correctly from what it was shown -- the menu was
the problem, and the menu was not recorded anywhere.

Three numbers answer it next time: was a fill ever offered, was it ever
chosen, and how often did resolution fall through to blind coordinates.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runner import (  # noqa: E402
    _filled_totals,
    _note_act,
    _note_choice,
    _note_menu,
    _note_rung,
)


def _live() -> dict:
    return {"events": []}


def _snapshot(kinds) -> dict:
    return {"actions": [{"id": f"e{n}", "kind": kind}
                        for n, kind in enumerate(kinds)]}


def test_the_offered_menu_is_counted_by_kind():
    live = _live()
    _note_menu(live, _snapshot(["click", "click", "fill", "select"]))
    totals = _filled_totals(live)
    assert totals["offered"] == {"click": 2, "fill": 1, "select": 1}


def test_a_tick_offering_no_fill_is_the_thing_worth_counting():
    """The whole diagnosis hinges on this: a run where fill_ticks is 0 could
    never have typed, whatever the decider did."""
    live = _live()
    _note_menu(live, _snapshot(["click", "click"]))
    _note_menu(live, _snapshot(["click", "fill"]))
    _note_menu(live, _snapshot(["click"]))
    totals = _filled_totals(live)
    assert totals["fill_ticks"] == 1
    assert totals["offered"]["click"] == 4
    assert totals["offered"]["fill"] == 1


def test_an_unknown_kind_is_counted_rather_than_dropped():
    """A snapshot that grows a kind must not silently vanish from the count."""
    live = _live()
    _note_menu(live, _snapshot(["click", "upload"]))
    assert _filled_totals(live)["offered"]["upload"] == 1


def test_the_chosen_operation_is_counted():
    live = _live()
    _note_choice(live, {"operation": "CLICK"})
    _note_choice(live, {"operation": "CLICK"})
    _note_choice(live, {"operation": "SCROLL"})
    totals = _filled_totals(live)
    assert totals["chose"] == {"CLICK": 2, "SCROLL": 1}
    # TYPE_TEXT absent, not zero: the run never reached for it.
    assert "TYPE_TEXT" not in totals["chose"]


def test_a_decision_without_an_operation_is_ignored():
    live = _live()
    _note_choice(live, {})
    _note_choice(live, None)
    assert _filled_totals(live)["chose"] == {}


def test_the_resolution_rung_is_a_histogram():
    """Half the clicks in the run that prompted this resolved at rung 4 --
    a blind click at coordinates. That is worth seeing without a trace."""
    live = _live()
    for rung in (1, 1, 2, 4, 4, 4):
        _note_rung(live, rung)
    totals = _filled_totals(live)
    assert totals["rungs"] == {"1": 2, "2": 1, "4": 3}


def test_a_rung_of_zero_is_recorded_not_discarded():
    """Rung 0 means no element was resolved at all, which is a finding."""
    live = _live()
    _note_rung(live, 0)
    assert _filled_totals(live)["rungs"] == {"0": 1}


def test_a_run_that_recorded_nothing_still_reports_the_shape():
    """A gate failure ends before the loop. The keys must still be there, or
    every reader needs a special case."""
    totals = _filled_totals(_live())
    assert totals["offered"] == {}
    assert totals["chose"] == {}
    assert totals["rungs"] == {}
    assert totals["fill_ticks"] == 0


def test_a_truncated_action_list_is_counted():
    """snapshot.js caps actions at 250 and reports the overflow, which
    nothing read. A fillable cell past the cap is invisible to the decider
    however well it was classified -- so fill_ticks of 0 would be blamed on
    classification when the cause was truncation."""
    live = _live()
    _note_menu(live, {"actions": [{"id": "e1", "kind": "click"}],
                      "omitted_actions": 310})
    _note_menu(live, {"actions": [{"id": "e1", "kind": "click"}],
                      "omitted_actions": 0})
    totals = _filled_totals(live)
    assert totals["omitted_actions"] == 310
    assert totals["truncated_ticks"] == 1


def test_no_truncation_reports_zero_not_absent():
    live = _live()
    _note_menu(live, _snapshot(["click"]))
    totals = _filled_totals(live)
    assert totals["omitted_actions"] == 0
    assert totals["truncated_ticks"] == 0


def test_the_offered_field_labels_are_kept():
    """Counting kinds said a field was offered on every tick. It did not say
    WHICH field -- and one fill per tick, never two, suggests the one on
    offer was a search box rather than the cell the scenario needs. A label
    answers in one run what three hypotheses did not."""
    live = _live()
    _note_menu(live, {"actions": [
        {"id": "e1", "kind": "fill", "label": "Search SKU"},
        {"id": "e2", "kind": "click", "label": "Supply"},
    ]})
    _note_menu(live, {"actions": [
        {"id": "e1", "kind": "fill", "label": "Search SKU"},
        {"id": "e2", "kind": "fill", "label": "Override quantity"},
    ]})
    totals = _filled_totals(live)
    assert totals["fill_labels"] == ["Override quantity", "Search SKU"]


def test_the_clicked_labels_are_kept():
    live = _live()
    _note_act(live, {"label": "Supply"})
    _note_act(live, {"label": "Supply"})
    _note_act(live, {"label": "row 3 quantity"})
    # Plain ASCII sort, so a capital sorts before a lower-case letter.
    assert _filled_totals(live)["clicked_labels"] == [
        "Supply", "row 3 quantity",
    ]


def test_labels_are_bounded_so_a_long_run_cannot_bloat_the_result():
    live = _live()
    for n in range(40):
        _note_menu(live, {"actions": [
            {"id": "e1", "kind": "fill", "label": f"field {n}"},
        ]})
        _note_act(live, {"label": f"control {n}"})
    totals = _filled_totals(live)
    assert len(totals["fill_labels"]) == 12
    assert len(totals["clicked_labels"]) == 12


def test_an_unlabelled_action_is_skipped_not_recorded_blank():
    live = _live()
    _note_menu(live, {"actions": [{"id": "e1", "kind": "fill"}]})
    _note_act(live, {})
    _note_act(live, None)
    totals = _filled_totals(live)
    assert totals["fill_labels"] == []
    assert totals["clicked_labels"] == []
