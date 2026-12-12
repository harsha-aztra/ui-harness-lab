"""A control that did nothing twice stops being offered.

Observed on a real run: Jev chose CLICK on the same element seven times in
a row, every one of them no_effect, with the page marker byte-identical
throughout. The dead-control count was being passed to the model as state
and the element was being handed straight back to it in the menu of
choices. Telling a model something is dead and then offering it anyway is
not a hint, it is a trap.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runner import (  # noqa: E402
    DEAD_AFTER,
    commit_pending,
    dead_key,
    decider_payload,
)


def _action(ident: str, label: str, kind: str = "click") -> dict:
    return {
        "id": ident,
        "role": "button",
        "label": label,
        "kind": kind,
        "rect": {"x": 10, "y": 10, "w": 20, "h": 20},
    }


def _snapshot(*actions) -> dict:
    return {"url": "http://x/", "title": "x", "text": "", "actions": list(actions)}


def _payload(snapshot, dead):
    return decider_payload(snapshot, "goal", "brief", "hint", [], dead, 100)


def test_a_live_control_is_offered():
    snapshot = _snapshot(_action("e8", "Edit"), _action("e9", "Approve"))
    criteria = _payload(snapshot, {})["questions"]["click_target"]["criteria"]
    assert set(criteria) == {"e8", "e9"}


def test_a_dead_control_is_withheld():
    live = _action("e9", "Approve")
    dead = _action("e8", "Edit")
    snapshot = _snapshot(dead, live)
    counted = {dead_key(dead): DEAD_AFTER}
    payload = _payload(snapshot, counted)
    criteria = payload["questions"]["click_target"]["criteria"]
    assert set(criteria) == {"e9"}
    # And it is gone from the state too, not merely from the menu, so the
    # model cannot name it from the element list either.
    offered = payload["state"]["elements"]["CLICK"]
    assert [one["id"] for one in offered] == ["e9"]


def test_one_dud_is_not_enough_to_withhold_it():
    """Some controls legitimately need a second press, and _settled can
    miss a change. Two strikes, not one."""
    dead = _action("e8", "Edit")
    snapshot = _snapshot(dead, _action("e9", "Approve"))
    counted = {dead_key(dead): DEAD_AFTER - 1}
    criteria = _payload(snapshot, counted)["questions"]["click_target"]["criteria"]
    assert set(criteria) == {"e8", "e9"}


def test_the_last_control_is_never_withheld():
    """An empty menu is worse than a dead one: it leaves no move at all."""
    only = _action("e8", "Edit")
    snapshot = _snapshot(only)
    counted = {dead_key(only): DEAD_AFTER * 5}
    criteria = _payload(snapshot, counted)["questions"]["click_target"]["criteria"]
    assert set(criteria) == {"e8"}


def test_the_operator_is_told_the_moment_one_is_dropped():
    """Seven identical clicks in the log and not a line saying so."""
    dead = _action("e8", "Supply Protection")
    state = {
        "pending_no_effect": dead_key(dead),
        "dead_controls": {},
        "no_effect_streak": 0,
    }
    assert commit_pending(state) is None
    state["pending_no_effect"] = dead_key(dead)
    assert commit_pending(state) == dead_key(dead)
    # Said once, at the crossing, not on every tick afterwards.
    state["pending_no_effect"] = dead_key(dead)
    assert commit_pending(state) is None


def test_withholding_is_per_operation():
    """A dead CLICK says nothing about TYPE_TEXT on the same element."""
    dead = _action("e8", "Edit")
    fill = _action("e8f", "Quantity", kind="fill")
    snapshot = _snapshot(dead, _action("e9", "Approve"), fill)
    payload = _payload(snapshot, {dead_key(dead): DEAD_AFTER})
    assert set(payload["questions"]["click_target"]["criteria"]) == {"e9"}
    assert set(payload["questions"]["type_text_target"]["criteria"]) == {"e8f"}
