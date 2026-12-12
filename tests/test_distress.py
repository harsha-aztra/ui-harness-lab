from runner import _CYCLE_LIMIT, _distress


def _state(**over):
    live = {"no_effect_streak": 0, "no_effect_limit": 3, "marker_seen": {},
            "marker_hash": "h", "milestone_moves": 0, "milestone_steps": 0}
    live.update(over)
    return live


def test_the_streak_fires_on_the_crossing_and_not_after():
    # classify_stop ends the run at 3, so the crossing is 2 -- one decide/act
    # still remains in which to use the corrected hint.
    assert _distress(_state(no_effect_streak=1)) == ""
    assert _distress(_state(no_effect_streak=2)) != ""
    assert _distress(_state(no_effect_streak=3)) == ""
    assert _distress(_state(no_effect_streak=4)) == ""


def test_the_streak_threshold_follows_the_configured_limit():
    assert _distress(_state(no_effect_limit=2, no_effect_streak=1)) != ""
    assert _distress(_state(no_effect_limit=2, no_effect_streak=2)) == ""
    # The degenerate case: the crossing and the stop land on the same tick.
    assert _distress(_state(no_effect_limit=1, no_effect_streak=1)) != ""


def test_the_third_visit_to_one_page_fires_once():
    for count, fires in ((1, False), (2, False), (3, True), (4, False)):
        live = _state(marker_seen={"h": count})
        assert bool(_distress(live)) is fires


def test_a_cancelled_dialog_does_not_fire():
    # P, M, P -- the page returns to its earlier state once, which is what
    # opening a dialog and cancelling it looks like. Firing at two would
    # misread every cancel as thrashing.
    assert _CYCLE_LIMIT == 3
    assert _distress(_state(marker_seen={"h": 2})) == ""


def test_repeated_missing_target_fires_even_though_both_counters_stay_at_zero():
    # note_no_effect only runs on effect == "no_effect", so missing_target
    # increments neither no_effect_streak nor milestone_moves. The page does
    # not change, so the fingerprint recurs and the cycle signal catches it.
    live = _state(no_effect_streak=0, milestone_moves=0, marker_seen={"h": 3})
    assert _distress(live) != ""


def test_a_healthy_tick_is_quiet():
    assert _distress(_state(marker_seen={"h": 1}, milestone_moves=2)) == ""
