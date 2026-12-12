"""A control that is already active is not a dead control.

Measured on the demand workspace. Four cards act as selector tabs; the
content below changes when you pick one. Clicking the card that is ALREADY
picked changes nothing, correctly -- and two of those retire it:

    CLICK Sales Review  -> changed
    CLICK Sales Review  -> changed
    CLICK Sales Review  -> no_effect
    CLICK Sales Review  -> no_effect     <- DEAD_AFTER, taken off the menu

By tick 15 all three named cards sat in dead_controls, so nothing matching
the hint "commit a division in the Consensus Workbench" was offerable any
more. The run ended unmet having lost every working control it needed.

The snapshot already says which one is active -- state, pressed, current,
selected. A no-effect on one of those is the expected answer, not evidence
the control is broken.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runner import DEAD_AFTER, commit_pending, note_no_effect  # noqa: E402


def _state() -> dict:
    return {"pending_no_effect": None, "dead_controls": {},
            "no_effect_streak": 0}


def test_an_inert_control_is_still_condemned():
    """The behaviour this exists for: seven identical clicks on something
    that does nothing, every one no_effect."""
    live = _state()
    for _ in range(DEAD_AFTER):
        note_no_effect(live, "click|dead thing|0|0", {"label": "dead thing"})
        commit_pending(live)
    assert live["dead_controls"]["click|dead thing|0|0"] == DEAD_AFTER


def test_an_active_tab_is_not_condemned_for_doing_nothing():
    live = _state()
    for _ in range(DEAD_AFTER + 2):
        note_no_effect(live, "click|sales review|0|0",
                       {"label": "Sales Review", "state": "active"})
        commit_pending(live)
    assert live["dead_controls"] == {}


def test_every_way_an_app_says_this_one_is_chosen_counts():
    for marker in ({"state": "active"}, {"pressed": "true"},
                   {"current": "page"}, {"selected": "true"},
                   {"checked": "true"}):
        live = _state()
        for _ in range(DEAD_AFTER + 1):
            note_no_effect(live, "click|one|0|0", dict(marker, label="One"))
            commit_pending(live)
        assert live["dead_controls"] == {}, marker


def test_an_inactive_tab_is_condemned_like_anything_else():
    """`pressed: false` is a control saying it is NOT the chosen one, so a
    no-effect click on it is a real no-effect."""
    live = _state()
    for _ in range(DEAD_AFTER):
        note_no_effect(live, "click|flex|0|0",
                       {"label": "Flex", "pressed": "false"})
        commit_pending(live)
    assert live["dead_controls"]["click|flex|0|0"] == DEAD_AFTER


def test_no_action_at_all_behaves_as_before():
    live = _state()
    note_no_effect(live, "click|one|0|0", None)
    commit_pending(live)
    assert live["dead_controls"]["click|one|0|0"] == 1
