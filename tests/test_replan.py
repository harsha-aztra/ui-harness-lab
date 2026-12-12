import copy

import pytest
import runner
from runner import (
    _advance,
    _apply_doubt,
    _apply_hints,
    _distress,
    _hint_for,
    _refuse_hint,
    _validated_hints,
    decider_payload,
)


def _live(**over):
    live = {"no_effect_streak": 0, "no_effect_limit": 3, "marker_seen": {},
            "marker_hash": "h", "milestone_index": 1, "milestone_steps": 2,
            "milestone_moves": 0, "verdicts": [], "working_memory": [],
            "fair_look": False, "cannot_tell_streak": 0,
            "pending_no_effect": None, "distress_this_milestone": False,
            "escalate": "", "judged_index": 0}
    live.update(over)
    return live


def _spec(count=3, **extra):
    spec = {"milestones": [
        {"id": f"m{at + 1}", "hint": f"authored {at + 1}",
         "assertion": {"kind": "text_visible", "text": "x"}}
        for at in range(count)
    ]}
    spec.update(extra)
    return spec


def test_the_stash_survives_advance_zeroing_the_counters():
    # _advance zeroes milestone_moves/steps and bumps the index, so a replan
    # that recomputed distress itself would read reset counters and never
    # detect anything. The stash is what makes a separate node correct.
    live = _live(no_effect_streak=2)
    live["judged_index"] = live["milestone_index"]
    live["escalate"] = _distress(live)
    spec = _spec()
    _advance(live, spec, spec["milestones"][1], {"detail": ""})
    assert live["escalate"] != ""
    assert live["judged_index"] == 1
    assert live["milestone_index"] == 2
    assert live["no_effect_streak"] == 0


def test_the_judged_index_is_the_milestone_that_was_judged():
    # replan writes assertion_doubt[judged_index] and never computes an
    # offset, which is what removes the -1-as-a-key hazard entirely.
    live = _live(milestone_index=2)
    live["judged_index"] = live["milestone_index"]
    spec = _spec()
    _advance(live, spec, spec["milestones"][2], {"detail": ""})
    assert live["milestone_index"] == 3
    assert live["judged_index"] == 2
    assert live["judged_index"] >= 0


SECRET = "password-a"
SECRETS = [SECRET]


def test_null_keeps_the_sentence_the_operator_wrote():
    live = _live(milestone_index=0)
    reply = {"hints": [{"index": 0, "hint": None, "why": "looks right"}]}
    accepted, bad = _validated_hints(live, _spec(), reply, "first_look")
    assert accepted == []
    assert bad == []


def test_one_bad_entry_does_not_discard_the_good_ones():
    live = _live()
    reply = {"hints": [
        {"index": 0, "hint": "open the planner", "why": "a"},
        {"index": 99, "hint": "nonsense", "why": "b"},
        {"index": 2, "hint": "press Commit", "why": "c"},
    ]}
    accepted, bad = _validated_hints(live, _spec(), reply, "first_look")
    assert [one["index"] for one in accepted] == [0, 2]
    assert len(bad) == 1


def test_a_non_integer_index_equal_to_a_secret_does_not_leak():
    live = _live()
    reply = {"hints": [{"index": SECRET, "hint": "go", "why": "w"}]}
    accepted, bad = _validated_hints(live, _spec(), reply, "first_look")
    raw = "".join(bad)
    leaked = SECRET in raw
    assert not leaked
    assert accepted == []


@pytest.mark.parametrize("index", [-1, 3, 99, "0", None, True])
def test_an_index_outside_the_checklist_is_refused(index):
    # Model-chosen and used as a dict key. hint_override[-1] is a real slot
    # no reader consults, so an unbounded key fails silently and invisibly.
    live = _live()
    reply = {"hints": [{"index": index, "hint": "go", "why": "w"}]}
    accepted, bad = _validated_hints(live, _spec(), reply, "first_look")
    assert accepted == []
    assert len(bad) == 1


def test_a_hint_carrying_a_credential_is_refused():
    live = _live()
    reason = _refuse_hint(live, SECRETS, f"sign in with {SECRET}")
    leaked = SECRET in reason
    assert not leaked
    assert reason != ""


def test_an_over_long_hint_is_refused():
    live = _live()
    assert _refuse_hint(live, SECRETS, "x" * 201) != ""
    assert _refuse_hint(live, SECRETS, "x" * 200) == ""
    assert _refuse_hint(live, SECRETS, "   ") != ""


def test_a_hint_naming_a_dead_control_is_refused():
    live = _live(dead_controls={"button|Save|0|0": 3})
    assert _refuse_hint(live, SECRETS, "press save again") != ""
    assert _refuse_hint(live, SECRETS, "press Commit") == ""


def test_a_hint_claiming_the_milestone_passed_is_refused():
    live = _live()
    assert _refuse_hint(live, SECRETS, "this is complete, move on") != ""


def test_distress_and_boundary_may_rewrite_this_hint_and_any_later_one():
    # The page has now been seen, so later sentences may change in the same
    # reply. null at the cursor still counts as addressing it.
    spec = _spec()
    accepted, bad = _validated_hints(_live(milestone_index=1), spec, {"hints": [
        {"index": 1, "hint": "press Commit", "why": "stuck"},
        {"index": 2, "hint": "then confirm", "why": "next"},
    ]}, "distress")
    assert [one["index"] for one in accepted] == [1, 2]
    assert bad == []
    accepted, bad = _validated_hints(_live(milestone_index=1), spec, {"hints": [
        {"index": 1, "hint": None, "why": "keep"},
        {"index": 2, "hint": "confirm the dialog", "why": "now visible"},
    ]}, "boundary")
    assert [one["index"] for one in accepted] == [2]
    assert bad == []


def test_a_rejected_cursor_refuses_the_later_hint():
    # Counting the cursor before validation let a credential at the cursor
    # spend the rescue on a clean later hint.
    spec = _spec(actors={"a": {"password": SECRET}})
    live = _live(milestone_index=1)
    reply = {"hints": [
        {"index": 1, "hint": f"sign in with {SECRET}", "why": "stuck"},
        {"index": 2, "hint": "press Commit", "why": "next"},
    ]}
    accepted, bad = _validated_hints(live, spec, reply, "distress")
    _apply_hints(live, spec, accepted, 4)
    raw = " ".join(bad) + str(live.get("hint_override") or {})
    leaked = SECRET in raw
    assert not leaked
    assert accepted == []
    assert not live.get("hint_override")
    said = " ".join(bad).lower()
    assert "skipped" in said or "rejected" in said


def test_a_reply_may_not_skip_the_cursor_or_rewrite_a_passed_milestone():
    spec = _spec()
    accepted, bad = _validated_hints(_live(milestone_index=1), spec, {"hints": [
        {"index": 2, "hint": "later only", "why": "w"},
    ]}, "distress")
    assert accepted == []
    assert bad
    accepted, bad = _validated_hints(_live(milestone_index=1), spec, {"hints": [
        {"index": 0, "hint": "too late", "why": "w"},
        {"index": 1, "hint": "press Commit", "why": "w"},
    ]}, "boundary")
    assert [one["index"] for one in accepted] == [1]
    assert len(bad) == 1


def test_the_last_milestone_asks_for_no_hint():
    accepted, bad = _validated_hints(
        _live(milestone_index=3), _spec(),
        {"hints": [{"index": 2, "hint": "late", "why": "w"}]}, "boundary",
    )
    assert accepted == []
    assert len(bad) == 1


def test_applying_a_hint_keeps_the_authored_original():
    live = _live()
    spec = _spec()
    _apply_hints(live, spec, [{"index": 1, "text": "new", "why": "w"}], 7)
    stored = live["hint_override"][1]
    assert stored["text"] == "new"
    assert stored["original"] == "authored 2"
    assert stored["tick"] == 7
    assert spec["milestones"][1]["hint"] == "authored 2"


def test_doubt_lands_on_the_judged_index_and_nowhere_else():
    live = _live(judged_index=1, verdicts=[{"id": "m2", "verdict": "MET"}])
    entry = _apply_doubt(
        live, {"assertion_doubt": "asks about the past"}, 9, spec=_spec(),
    )
    assert live["assertion_doubt"] == {1: entry}
    assert live["verdicts"] == [{"id": "m2", "verdict": "MET"}]


def test_no_doubt_writes_no_entry():
    live = _live()
    assert _apply_doubt(live, {"assertion_doubt": None}, 3) is None
    assert live["assertion_doubt"] == {}
    assert -1 not in live["assertion_doubt"]


def test_a_safe_hint_with_a_credential_in_why_is_refused():
    spec = _spec(actors={"a": {"password": SECRET}})
    live = _live()
    reply = {"hints": [{"index": 0, "hint": "open settings", "why": SECRET}]}
    accepted, bad = _validated_hints(live, spec, reply, "first_look")
    leaked = SECRET in str(bad)
    assert not leaked
    assert accepted == []
    assert bad
    _apply_hints(live, spec, accepted, 1)
    assert 0 not in live.get("hint_override", {})


def test_assertion_doubt_carrying_a_credential_is_not_stored():
    spec = _spec(actors={"a": {"password": SECRET}})
    live = _live(judged_index=0)
    raw = f"maybe {SECRET} was wrong"
    entry = _apply_doubt(live, {"assertion_doubt": raw}, 4, spec=spec)
    leaked = SECRET in str(live.get("assertion_doubt", {}))
    assert not leaked
    assert entry is None
    assert live["assertion_doubt"] == {}


def test_the_override_wins_for_the_current_milestone():
    live = _live(milestone_index=1, hint_override={
        1: {"text": "scroll down to Commit", "why": "w", "tick": 3,
            "original": "authored 2"},
    })
    spec = _spec()
    assert _hint_for(live, spec["milestones"][1]) == "scroll down to Commit"
    assert _hint_for(live, spec["milestones"][0]) == "scroll down to Commit"


def test_without_an_override_the_authored_hint_is_used():
    live = _live(milestone_index=1)
    assert _hint_for(live, _spec()["milestones"][1]) == "authored 2"


def test_jev_sees_the_override_not_only_the_fill_prompt():
    # decide_node reads milestone["hint"] TWICE: once into live["hint"] for
    # the TYPE_TEXT fill prompt, and once as decider_payload's hint argument,
    # which is what Jev sees on every tick. Overriding only live["hint"]
    # leaves Jev on the authored sentence -- and Jev chooses the operation.
    live = _live(milestone_index=0, hint_override={
        0: {"text": "press Apply filters", "why": "w", "tick": 1,
            "original": "authored 1"},
    })
    spec = _spec()
    hint = _hint_for(live, spec["milestones"][0])
    snapshot = {"url": "https://x.test/", "title": "T", "text": "body",
                "actions": []}
    payload = decider_payload(snapshot, "goal", "brief", hint, [], {}, 200)
    said = payload["questions"]["operation"]["instructions"]["hint"]
    assert said == "press Apply filters"
    assert payload["state"]["instructions"]["hint"] == "press Apply filters"


# The three hints the first look wrote on aurora-demand-fake-commit,
# 2026-10-07 (runs/8f23106216f3467c81a79d4fd938c2b3). m1 and m2 were
# authored as actions and came back as status reports: the agent obeyed,
# never clicked "Approve lens", and m2 passed only because it was already
# true on arrival. m3's rewrite was better than the authored hint and is
# why the agent found "Commit division" at all -- it must still pass.
FAKE_COMMIT_M1 = (
    "The Demand Workspace is loaded; no action needed for this milestone."
)
FAKE_COMMIT_M2 = (
    "The Sales Review and Category Review cards show Approved; proceed to "
    "the Consensus Workbench."
)
FAKE_COMMIT_M3 = (
    "Scroll down in the Consensus Workbench to the MENS/WOMENS division rows "
    "and click the first 'Commit division' button; if a modal opens, click "
    "'(Demo: Approve)'."
)


@pytest.mark.parametrize("text", [FAKE_COMMIT_M1, FAKE_COMMIT_M2])
def test_a_hint_that_reports_state_instead_of_naming_an_action_is_refused(text):
    """A hint telling the agent the work is done is the cycling scar.

    _PLANNER_SYSTEM records why the STEPS list was removed: generated
    guidance that competes with the milestones instead of serving them. A
    rewrite saying "no action needed" or "the cards show Approved" is that,
    and it cost a real run its m2.
    """
    assert _refuse_hint(_live(), SECRETS, text) != ""


def test_the_rewrite_that_actually_helped_still_passes():
    assert _refuse_hint(_live(), SECRETS, FAKE_COMMIT_M3) == ""


@pytest.mark.parametrize("text", [
    "Click Approve lens on the Sales Review card.",
    "Press Commit division in the first MENS row.",
    "Type 1200 into the quantity cell for WOMENS.",
    "Scroll down to reach the division rows.",
    "Wait for the consensus panel to finish loading.",
    "Open the Consensus Workbench tab, then commit a division.",
])
def test_an_imperative_hint_is_not_refused(text):
    """The refusal must not sweep up ordinary instructions."""
    assert _refuse_hint(_live(), SECRETS, text) == ""


FORBIDDEN = (
    "route", "milestone_index", "verdicts", "steps", "milestone_steps",
    "milestone_moves", "no_effect_streak", "cannot_tell_streak",
    "fair_look", "dead_controls", "captures", "marker_seen",
)


async def test_distress_turns_redact_the_string_handed_to_replan():
    spec = _spec(actors={"a": {"password": SECRET}})
    spec["goal"] = f"use {SECRET}"
    spec["milestones"][0]["description"] = f"see {SECRET}"
    spec["milestones"][0]["hint"] = SECRET
    spec["milestones"][0]["assertion"] = {
        "kind": "text_visible", "text": SECRET,
    }
    live = _live(
        milestone_index=0,
        brief=f"via {SECRET}",
        snapshot={
            "url": f"https://x.test/{SECRET}",
            "title": SECRET,
            "text": SECRET,
        },
        slm_calls=0,
        text_bytes=0,
    )
    payload = runner._replan_payload(
        live, spec, "distress", SECRET,
    )

    class _Plan:
        def __init__(self):
            self.sent = []

        def replan(self, user):
            self.sent.append(user)
            if len(self.sent) == 1:
                return {
                    "tool": "check",
                    "args": {"assertion": {"kind": "capture"}},
                }
            return {"tool": "finish", "hints": []}

    plan = _Plan()
    await runner._replan_turns(
        live, spec, {"planner": plan}, None, payload,
    )
    assert len(plan.sent) == 2
    assert live["slm_calls"] == len(plan.sent)
    assert live["text_bytes"] == sum(len(one) for one in plan.sent)
    raw = "".join(plan.sent)
    leaked = SECRET in raw
    assert not leaked


async def test_a_raising_distress_turn_is_counted_once():
    live = _live(slm_calls=0, text_bytes=0)

    class _Boom:
        def __init__(self):
            self.sent = []

        def replan(self, user):
            self.sent.append(user)
            raise RuntimeError("vendor down")

    plan = _Boom()
    with pytest.raises(RuntimeError):
        await runner._replan_turns(
            live, _spec(), {"planner": plan}, None, {"goal": "ok"},
        )
    assert len(plan.sent) == 1
    assert live["slm_calls"] == 1
    assert live["text_bytes"] == len(plan.sent[0])


def test_the_helpers_replan_calls_touch_only_their_own_keys():
    live = _live(dead_controls={"button|save|0|0": 1}, captures={"a": 1},
                 marker_seen={"h": 2}, verdicts=[{"id": "m1",
                                                  "verdict": "MET"}])
    before = {key: copy.deepcopy(live.get(key)) for key in FORBIDDEN}
    spec = _spec()
    accepted, _bad = _validated_hints(
        live, spec, {"hints": [{"index": 0, "hint": "go", "why": "w"}]},
        "distress",
    )
    _apply_hints(live, spec, accepted, 4)
    _apply_doubt(live, {"assertion_doubt": "unanswerable"}, 4, spec=_spec())
    after = {key: live.get(key) for key in FORBIDDEN}
    assert after == before
