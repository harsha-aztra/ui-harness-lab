"""An operation with no targets must not be on the menu.

Two reasons, one latent and one measured.

Latent: the operation criteria were the full fixed list, so Jev could pick
TYPE_TEXT when `elements["TYPE_TEXT"]` was empty -- and `_checked_choice`
then raises "is not a criteria key", a hard failure mid-run.

Measured: a 17-tick run chose CLICK 12 times and TYPE_TEXT never, while a
fillable field was offered on all 17 ticks. A menu that always lists every
operation, whether or not it can be carried out, is noise the decider has to
reason past on every single step.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runner import decider_payload  # noqa: E402


def _snapshot(kinds) -> dict:
    return {
        "url": "https://app.test/supply",
        "title": "Supply",
        "text": "a page",
        "actions": [
            {"id": f"e{n}", "kind": kind, "label": f"control {n}",
             "role": "button"}
            for n, kind in enumerate(kinds)
        ],
    }


def _ops(snapshot) -> set:
    payload = decider_payload(
        snapshot, "a goal", "a brief", "a hint", [], {}, 1000,
    )
    return set(payload["questions"]["operation"]["criteria"])


def test_type_text_is_offered_when_a_field_is():
    assert "TYPE_TEXT" in _ops(_snapshot(["click", "fill"]))


def test_type_text_is_withheld_when_no_field_is_offered():
    offered = _ops(_snapshot(["click", "click"]))
    assert "TYPE_TEXT" not in offered
    assert "CLICK" in offered


def test_select_is_withheld_when_nothing_is_selectable():
    assert "SELECT" not in _ops(_snapshot(["click", "fill"]))
    assert "SELECT" in _ops(_snapshot(["select"]))


def test_click_is_withheld_when_there_is_nothing_to_click():
    assert "CLICK" not in _ops(_snapshot(["fill"]))


def test_the_untargeted_operations_are_always_offered():
    """WAIT and PRESS_KEY need no element, and BLOCKED and DONE are how the
    decider says it cannot or need not act. Pruning those would leave it
    with no way to answer.

    SCROLL is no longer among them: it became a kind, so it is offered when
    the page has somewhere to scroll and withheld when it does not."""
    for kinds in (["click"], ["fill"], []):
        offered = _ops(_snapshot(kinds))
        for always in ("WAIT", "PRESS_KEY", "BLOCKED", "DONE"):
            assert always in offered, (always, kinds)
        assert "SCROLL" not in offered, kinds
    assert "SCROLL" in _ops(_snapshot(["scroll"]))


def test_an_empty_snapshot_still_yields_an_answerable_question():
    offered = _ops(_snapshot([]))
    assert offered == {"WAIT", "PRESS_KEY", "BLOCKED", "DONE"}


def test_a_pruned_operation_keeps_its_sentinel_target_question():
    """_criteria already inserts a `none` sentinel for an empty list, so
    picking such an operation is legal rather than a crash -- act just
    returns missing_target at rung 0 and the tick is wasted. Three of the
    seventeen ticks in the measured run went that way. Pruning the
    OPERATION is what stops the waste; the target question is untouched."""
    payload = decider_payload(
        _snapshot(["click"]), "g", "b", "h", [], {}, 1000,
    )
    assert payload["questions"]["type_text_target"]["criteria"] == {
        "none": "no compatible control",
    }
