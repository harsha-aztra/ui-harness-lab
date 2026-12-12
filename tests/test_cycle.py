from runner import _advance, _note_marker


def _state():
    return {"marker_seen": {}, "marker_hash": "", "working_memory": [],
            "verdicts": [], "milestone_index": 0, "milestone_steps": 0,
            "milestone_moves": 0, "fair_look": False, "cannot_tell_streak": 0,
            "pending_no_effect": None, "distress_this_milestone": True}


def _snap(text):
    return {"marker": ["origin", "https://x.test/", 0, 0, 1280, 800, "T", text, [], "k"]}


def test_the_same_page_twice_is_counted_twice():
    live = _state()
    _note_marker(live, _snap("same"))
    _note_marker(live, _snap("same"))
    assert live["marker_seen"][live["marker_hash"]] == 2


def test_two_different_pages_are_counted_apart():
    live = _state()
    _note_marker(live, _snap("a"))
    first = live["marker_hash"]
    _note_marker(live, _snap("b"))
    assert first != live["marker_hash"]
    assert sorted(live["marker_seen"].values()) == [1, 1]


def test_key_order_does_not_change_the_fingerprint():
    live = _state()
    _note_marker(live, {"marker": [{"a": 1, "b": 2}]})
    first = live["marker_hash"]
    _note_marker(live, {"marker": [{"b": 2, "a": 1}]})
    assert live["marker_seen"][first] == 2


def test_a_cycle_does_not_survive_the_milestone_boundary():
    live = _state()
    _note_marker(live, _snap("same"))
    _note_marker(live, _snap("same"))
    spec = {"milestones": [{"id": "m1"}, {"id": "m2"}]}
    _advance(live, spec, spec["milestones"][0], {"detail": ""})
    assert live["marker_seen"] == {}
    # The rescue flag is milestone-scoped too, or m2 inherits m1's spent turn.
    assert live["distress_this_milestone"] is False
