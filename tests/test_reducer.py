from runner import (
    append_memory,
    classify_stop,
    commit_pending,
    dead_key,
    discard_pending,
    note_effect,
    note_fair_look,
)


def _state():
    return {
        "working_memory": [], "pending_no_effect": None, "dead_controls": {},
        "fair_look": False, "cannot_tell_streak": 0, "no_effect_streak": 0,
        "milestone_steps": 0, "steps": 0, "per_milestone_steps": 8,
        "max_steps": 40, "k": 3,
    }


def test_dead_key_ignores_snapshot_id():
    action = {
        "id": "e7",
        "role": "button",
        "label": "Save",
        "rect": {"x": 10, "y": 10, "w": 4, "h": 4},
    }
    other = {**action, "id": "e1"}
    assert dead_key(action) == dead_key(other)


def test_met_discards_pending_no_effect():
    state = _state()
    state["pending_no_effect"] = dead_key({
        "id": "e1",
        "role": "button",
        "label": "Save",
        "rect": {"x": 0, "y": 0, "w": 1, "h": 1},
    })
    discard_pending(state)
    note_fair_look(state, "MET")
    assert state["dead_controls"] == {}
    assert state["fair_look"] is True


def test_three_committed_no_effects_without_a_fair_look_are_navigator_stuck():
    state = _state()
    key = "button|save|0|0"
    state["pending_no_effect"] = key
    commit_pending(state)
    state["pending_no_effect"] = key
    commit_pending(state)
    state["pending_no_effect"] = key
    commit_pending(state)
    note_fair_look(state, "CANNOT_TELL")
    assert classify_stop(state) == "navigator_stuck"


def test_same_streak_after_not_yet_is_unmet():
    state = _state()
    note_fair_look(state, "NOT_YET")
    state["no_effect_streak"] = 3
    assert classify_stop(state) == "unmet"


def test_memory_keeps_the_last_k_including_successes():
    state = _state()
    for effect in ("changed", "changed", "rejected", "changed"):
        append_memory(state, {"action": "click", "effect": effect, "reason": None})
    assert [item["effect"] for item in state["working_memory"]] == [
        "changed",
        "rejected",
        "changed",
    ]


def test_milestone_steps_after_a_fair_look_are_unmet():
    state = _state()
    state["fair_look"] = True
    state["milestone_steps"] = state["per_milestone_steps"]
    assert classify_stop(state) == "unmet"


def test_milestone_steps_without_a_fair_look_are_budget():
    state = _state()
    state["fair_look"] = False
    state["milestone_steps"] = state["per_milestone_steps"]
    assert classify_stop(state) == "budget"


def test_max_steps_after_a_fair_look_are_unmet():
    state = _state()
    state["fair_look"] = True
    state["steps"] = state["max_steps"]
    assert classify_stop(state) == "unmet"


def test_max_steps_without_a_fair_look_are_budget():
    state = _state()
    state["fair_look"] = False
    state["steps"] = state["max_steps"]
    assert classify_stop(state) == "budget"


def test_cannot_tell_streak_is_navigator_stuck():
    state = _state()
    state["cannot_tell_streak"] = 5
    assert classify_stop(state) == "navigator_stuck"


def test_classify_stop_is_none_below_every_threshold():
    assert classify_stop(_state()) is None


def test_changed_between_no_effects_does_not_trip():
    state = _state()
    key = "button|save|0|0"
    state["pending_no_effect"] = key
    commit_pending(state)
    state["pending_no_effect"] = key
    commit_pending(state)
    note_effect(state, "changed")
    state["pending_no_effect"] = key
    commit_pending(state)
    assert state["no_effect_streak"] == 1
    assert classify_stop(state) is None
    state["fair_look"] = True
    assert classify_stop(state) is None
    rejected = _state()
    rejected["no_effect_streak"] = 2
    note_effect(rejected, "rejected")
    assert rejected["no_effect_streak"] == 0
    assert classify_stop(rejected) is None
