import copy
import json
import time

import pytest
import runner
from playwright.async_api import async_playwright
from runner import _CHECK_KINDS, _replan_check, run_journey


def _live():
    return {"captures": {"orders": 4}, "snapshot": {"text": "body"},
            "cannot_tell_streak": 0, "text_bytes": 0, "typed": []}


def _spec():
    return {"milestones": [], "text_trim": 200, "actors": {}}


@pytest.mark.parametrize("kind", ["capture", "compare_capture", "all"])
async def test_the_kinds_that_touch_captures_are_refused(kind):
    # capture WRITES captures[name] and real compare_capture assertions read
    # that map, compare_capture KeyErrors on a name no real assertion
    # captured, and `all` can nest either -- so an ad-hoc check could
    # corrupt the run's own evidence.
    live = _live()
    before = dict(live["captures"])
    result = await _replan_check(None, live, {}, _spec(), {"kind": kind})
    assert "error" in result
    assert live["captures"] == before


async def test_only_the_three_read_only_kinds_are_allowed():
    assert _CHECK_KINDS == frozenset({"text_visible", "text_absent", "infer"})


async def test_a_malformed_assertion_is_an_error_not_a_crash():
    result = await _replan_check(None, _live(), {}, _spec(), "not a dict")
    assert "error" in result


async def test_a_non_string_kind_is_an_error_not_a_crash():
    live = _live()
    before = dict(live["captures"])
    result = await _replan_check(None, live, {}, _spec(), {"kind": []})
    assert "error" in result
    assert live["captures"] == before


async def test_a_raising_judge_is_reported_to_the_agent():
    class _Boom:
        def choose(self, _payload):
            raise RuntimeError("vendor down")

    live = _live()
    clients = {"adjudicator": _Boom()}
    result = await _replan_check(
        None, live, clients, _spec(), {"kind": "infer", "text": "is it?"},
    )
    assert result["error"] == "RuntimeError"


class _MetAdjudicator:
    def choose(self, _payload):
        return {"operation": "MET", "target": None, "confidence": 1}


class _NoDecider:
    def choose(self, _payload):
        raise AssertionError("decider must not run")


class _Text:
    def complete(self, _system, _user):
        return '{"text": "x"}'


class _Replanner:
    """Records every replan call and replies from a script."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.sent = []

    def brief(self, _goal, _ui_md):
        return "ROUTES: /\nAVOID: nothing"

    def replan(self, user):
        self.sent.append(user)
        if not self.replies:
            return {"hints": [], "assertion_doubt": None}
        return self.replies.pop(0)


def _milestone(mid, assertion):
    return {"id": mid, "description": mid, "hint": f"do {mid}",
            "assertion": assertion, "before": []}


def _journey_spec(milestones):
    return {
        "goal": "save an order", "start_path": "/validation/",
        "actor": "user_a",
        "actors": {"user_a": {"email": "user_a@example.test",
                              "password": "password-a"}},
        "bindings": {}, "milestones": milestones,
        "ui_md": "Item, quantity, then Save.", "k": 3, "text_trim": 200,
        "max_steps": 8, "per_milestone_steps": 4, "headed": False,
    }


@pytest.fixture
def corpus_server():
    """The corpus, without the autouse mark from test_slow.

    Importing that fixture registers it as autouse in this module and would
    start the server for the check-tool tests above.
    """
    from tests.browser.test_slow import corpus_server as started

    yield from started.__wrapped__()


@pytest.fixture
async def browser():
    async with async_playwright() as pw:
        launched = await pw.chromium.launch(headless=True)
        try:
            yield launched
        finally:
            await launched.close()


def _replans(events):
    return [one for one in events if one["node"] == "replan"]


@pytest.mark.usefixtures(corpus_server.__name__)
async def test_the_first_look_fires_before_the_first_decide(browser):
    seen = []
    planner = _Replanner([{
        "hints": [{"index": 0, "hint": "press Save", "why": "it is visible"}],
        "assertion_doubt": None,
    }])
    milestones = [_milestone("visible", {"kind": "text_visible",
                                         "text": "Save"})]
    result = await run_journey(
        _journey_spec(milestones), browser,
        {"decider": _NoDecider(), "adjudicator": _MetAdjudicator(),
         "text": _Text(), "planner": planner},
        seen.append,
    )
    nodes = [one["node"] for one in seen]
    assert "replan" in nodes
    # Structural, not incidental: decide is reachable only from replan's
    # conditional edge, so no path can reach it first.
    if "decide" in nodes:
        assert nodes.index("replan") < nodes.index("decide")
    first = _replans(seen)[0]
    assert first["payload"]["mode"] == "first_look"
    # Brief is the initial 1. This call is the second, not a second note.
    assert first["totals"]["replans"] == 1
    assert first["totals"]["slm_calls"] == 2
    assert result["totals"]["replans"] == 1
    assert result["totals"]["slm_calls"] == 2


@pytest.mark.usefixtures(corpus_server.__name__)
async def test_a_doubt_is_recorded_without_changing_the_verdict(browser):
    seen = []
    planner = _Replanner([{
        "hints": [],
        "assertion_doubt": "asks whether a button was pressed",
    }])
    milestones = [_milestone("pressed", {"kind": "text_visible",
                                         "text": "Save"})]
    result = await run_journey(
        _journey_spec(milestones), browser,
        {"decider": _NoDecider(), "adjudicator": _MetAdjudicator(),
         "text": _Text(), "planner": planner},
        seen.append,
    )
    assert [one["verdict"] for one in result["verdicts"]] == ["MET"]
    assert all("doubt" not in one for one in result["verdicts"])
    assert result["assertion_doubt"]["0"]["reason"].startswith("asks whether")


@pytest.mark.usefixtures(corpus_server.__name__)
async def test_a_replanner_that_fails_does_not_fail_the_run(browser):
    class _Broken(_Replanner):
        def replan(self, user):
            self.sent.append(user)
            raise RuntimeError("vendor down")

    seen = []
    planner = _Broken([])
    milestones = [_milestone("visible", {"kind": "text_visible",
                                         "text": "Save"})]
    result = await run_journey(
        _journey_spec(milestones), browser,
        {"decider": _NoDecider(), "adjudicator": _MetAdjudicator(),
         "text": _Text(), "planner": planner},
        seen.append,
    )
    assert result["stop_reason"] in ("scenario_complete", "unproven")
    failed = _replans(seen)[0]["payload"]
    assert failed["failed"] == "RuntimeError"
    # The raise still sent the user string, and it was not noted twice.
    assert len(planner.sent) == 1
    assert result["totals"]["replans"] == 1
    assert result["totals"]["slm_calls"] == 2
    assert result["totals"]["text_bytes"] >= len(planner.sent[0])
    assert failed["hints"] == []
    assert failed["mode"] == "first_look"
    assert failed["signal"] == "boundary"


class _NotYet:
    def choose(self, _payload):
        return {"operation": "NOT_YET", "target": None, "confidence": 1}


class _Wait:
    def choose(self, _payload):
        return {"operation": "WAIT", "target": None, "confidence": 1}


@pytest.mark.usefixtures(corpus_server.__name__)
async def test_a_second_distress_replan_on_one_milestone_is_skipped(browser):
    seen = []
    planner = _Replanner([
        {"hints": [], "assertion_doubt": None},
        {"tool": "finish", "hints": [], "assertion_doubt": None},
    ])
    spec = _journey_spec([_milestone("stuck", {"kind": "text_visible",
                                                "text": "Phantom xyzzy"})])
    spec["max_steps"] = 24
    spec["per_milestone_steps"] = 20
    await run_journey(
        spec, browser,
        {"decider": _Wait(), "adjudicator": _NotYet(),
         "text": _Text(), "planner": planner},
        seen.append,
    )
    skipped = [one for one in _replans(seen)
               if one["payload"].get("skipped")]
    assert skipped
    payload = skipped[0]["payload"]
    assert payload["mode"] == "distress"
    assert payload["hints"] == []
    assert payload["signal"]
    assert payload["skipped"] == "already replanned this milestone"


@pytest.mark.usefixtures(corpus_server.__name__)
async def test_a_no_op_replanner_leaves_the_verdict_ladder_alone(browser):
    """The additive test: replan changing nothing must change nothing."""
    milestones = [_milestone("visible", {"kind": "text_visible",
                                         "text": "Save"})]
    runs = []
    for replies in ([], [{"hints": [{"index": 0, "hint": "press Save",
                                     "why": "w"}]}]):
        seen = []
        result = await run_journey(
            copy.deepcopy(_journey_spec(milestones)), browser,
            {"decider": _NoDecider(), "adjudicator": _MetAdjudicator(),
             "text": _Text(), "planner": _Replanner(replies)},
            seen.append,
        )
        runs.append(result)
    assert runs[0]["stop_reason"] == runs[1]["stop_reason"]
    assert ([one["verdict"] for one in runs[0]["verdicts"]]
            == [one["verdict"] for one in runs[1]["verdicts"]])


@pytest.mark.usefixtures(corpus_server.__name__)
async def test_one_stuck_milestone_costs_one_rescue(browser):
    """Both signals crossing in one milestone fire once, and the suppressed
    one is still reported so "badly stuck" stays legible."""
    seen = []

    class _Stuck:
        """Chooses the same dead control for ever."""

        def choose(self, payload):
            criteria = payload["questions"]["operation"]["criteria"]
            op = "CLICK" if "CLICK" in criteria else sorted(criteria)[0]
            targets = payload["questions"].get("click_target") or {}
            keys = [k for k in (targets.get("criteria") or {}) if k != "none"]
            return {"operation": op, "target": keys[0] if keys else None,
                    "confidence": 0.9, "latency_ms": 1,
                    "usage": {"total_tokens": 1}}

    class _NeverMet:
        def choose(self, _payload):
            return {"operation": "NOT_YET", "target": None, "confidence": 1}

    milestones = [_milestone("never", {"kind": "text_visible",
                                       "text": "NoSuchStringAnywhere"})]
    await run_journey(
        _journey_spec(milestones), browser,
        {"decider": _Stuck(), "adjudicator": _NeverMet(),
         "text": _Text(), "planner": _Replanner([])},
        seen.append,
    )
    rows = _replans(seen)
    fired = [one for one in rows if one["payload"].get("mode") == "distress"]
    skipped = [one for one in rows if one["payload"].get("skipped")]
    assert len(fired) <= 1
    for one in skipped:
        assert one["payload"]["signal"]


@pytest.mark.usefixtures(corpus_server.__name__)
async def test_goal_hint_description_and_assertion_stay_out_of_replan(browser):
    SECRET = "password-a"
    seen = []
    planner = _Replanner([])
    milestones = [_milestone(
        "visible",
        {"kind": "text_visible", "text": "Save", "note": SECRET},
    )]
    spec = _journey_spec(milestones)
    spec["goal"] = f"save an order {SECRET}"
    spec["milestones"][0]["description"] = f"show {SECRET}"
    spec["milestones"][0]["hint"] = f"avoid {SECRET}"
    await run_journey(
        spec, browser,
        {"decider": _NoDecider(), "adjudicator": _MetAdjudicator(),
         "text": _Text(), "planner": planner},
        seen.append,
    )
    assert planner.sent
    raw = planner.sent[0]
    leaked = SECRET in raw
    assert not leaked


@pytest.mark.usefixtures(corpus_server.__name__)
async def test_no_credential_reaches_a_replan_payload(browser):
    seen = []
    planner = _Replanner([])
    milestones = [_milestone("visible", {"kind": "text_visible",
                                         "text": "Save"})]
    spec = _journey_spec(milestones)
    await run_journey(
        spec, browser,
        {"decider": _NoDecider(), "adjudicator": _MetAdjudicator(),
         "text": _Text(), "planner": planner},
        seen.append,
    )
    raw = "".join(planner.sent) + json.dumps(seen, default=str)
    leaked = "password-a" in raw or "a@example.test" in raw
    assert not leaked


@pytest.mark.usefixtures(corpus_server.__name__)
async def test_a_replan_call_that_will_not_return_is_cut_loose(
    browser, monkeypatch,
):
    """Measured on aurora-demand-fake-commit, 2026-10-07: the first look
    took 196 SECONDS and a later firing 85, while every tick carrying only
    Jev calls ran in 2-18s.

    httpx's `timeout=30.0` is a per-READ timeout -- the documented maximum
    wait for one chunk -- so a server that sends headers and then trickles
    the body resets it on every chunk and the total wait is unbounded. A
    queued OpenRouter request is exactly that shape, which is why a 30s
    client sat for three minutes. The graph cannot proceed while it waits,
    so the whole run looks hung on the node before it.
    """
    monkeypatch.setattr(runner, "_REPLAN_WAIT_S", 0.2)

    class _Slow(_Replanner):
        def replan(self, user):
            self.sent.append(user)
            # Far longer than the bound, so "waited it out" and "cut loose"
            # cannot be confused by the journey's own second of overhead.
            time.sleep(5.0)
            return {"hints": [], "assertion_doubt": None}

    seen = []
    planner = _Slow([])
    milestones = [_milestone("visible", {"kind": "text_visible",
                                         "text": "Save"})]
    started = time.monotonic()
    result = await run_journey(
        _journey_spec(milestones), browser,
        {"decider": _NoDecider(), "adjudicator": _MetAdjudicator(),
         "text": _Text(), "planner": planner},
        seen.append,
    )
    elapsed = time.monotonic() - started
    # Cut loose, not waited out. The bound is 0.2s and the call sleeps 5s,
    # so the gate plus one tick has seconds of room before this could
    # pass for the wrong reason.
    assert elapsed < 3.0
    said = _replans(seen)[0]["payload"]
    assert said["failed"] == "TimeoutError"
    # Fails toward today's behaviour -- the authored hints stand and the
    # verdict ladder is untouched.
    assert result["hint_override"] == {}
    assert [one["verdict"] for one in result["verdicts"]] == ["MET"]


class _WaitingDecider:
    """Waits, and keeps every payload so the hint can be read back."""

    def __init__(self) -> None:
        self.payloads = []

    def choose(self, payload):
        self.payloads.append(payload)
        return {"operation": "WAIT", "target": None, "confidence": 0.9,
                "latency_ms": 1, "usage": {"total_tokens": 1}}


@pytest.mark.usefixtures(corpus_server.__name__)
async def test_a_boundary_rewrite_reaches_jev_and_lands_on_the_result(browser):
    """The feature's headline behaviour, end to end.

    Every other journey test here either supplies no hint or supplies one on
    a terminal tick, where it is discarded -- so a replan that rewrote a
    hint which a later tick then followed was never actually exercised.

    Three milestones: the first two are true on arrival, so tick 1 is the
    first look and tick 2 is a boundary firing that can rewrite the third.
    The third is never true, so tick 3 reaches `decide` and its payload is
    what Jev would have read.
    """
    seen = []
    planner = _Replanner([
        # Tick 1 is the first look, which supersedes the boundary.
        {"hints": [], "assertion_doubt": None},
        # Tick 2's boundary firing, steering the milestone still to come.
        {"hints": [{"index": 2, "hint": "scroll down and press Commit",
                    "why": "it is below the fold"}],
         "assertion_doubt": None},
    ])
    decider = _WaitingDecider()
    milestones = [
        _milestone("first", {"kind": "text_visible", "text": "Save"}),
        _milestone("second", {"kind": "text_visible", "text": "Save"}),
        _milestone("third", {"kind": "text_visible",
                             "text": "NoSuchStringAnywhere"}),
    ]
    result = await run_journey(
        _journey_spec(milestones), browser,
        {"decider": decider, "adjudicator": _MetAdjudicator(),
         "text": _Text(), "planner": planner},
        seen.append,
    )
    modes = [one["payload"].get("mode") for one in _replans(seen)]
    assert modes[:2] == ["first_look", "boundary"]
    boundary = _replans(seen)[1]["payload"]
    assert [one["index"] for one in boundary["hints"]] == [2]

    # Both readers. decide_node reads the hint twice and only one of the two
    # feeds Jev, so asserting the stored override is not enough.
    assert decider.payloads
    said = decider.payloads[0]["state"]["instructions"]["hint"]
    assert said == "scroll down and press Commit"
    asked = decider.payloads[0]["questions"]["operation"]
    assert asked["instructions"]["hint"] == "scroll down and press Commit"

    # Auditable against the test case as written: the authored sentence is
    # kept beside the rewrite, and `spec` itself is never mutated.
    stored = result["hint_override"]["2"]
    assert stored["text"] == "scroll down and press Commit"
    assert stored["original"] == "do third"
    assert milestones[2]["hint"] == "do third"


@pytest.mark.usefixtures(corpus_server.__name__)
async def test_a_hint_on_a_terminal_tick_is_dropped_but_the_doubt_is_kept(
    browser,
):
    """§3.4's discard rule, which had no test in either direction.

    One milestone, true on arrival: the run ends on the same tick the first
    look fires. No `decide` will ever read a hint, so one is refused -- and
    said to be refused, rather than vanishing. The doubt is kept precisely
    because a terminal tick is where an unfalsifiable assertion most needs
    reporting.
    """
    seen = []
    planner = _Replanner([{
        "hints": [{"index": 0, "hint": "press Save first",
                   "why": "it is the only control"}],
        "assertion_doubt": "asks whether a button was pressed",
    }])
    milestones = [_milestone("visible", {"kind": "text_visible",
                                         "text": "Save"})]
    result = await run_journey(
        _journey_spec(milestones), browser,
        {"decider": _NoDecider(), "adjudicator": _MetAdjudicator(),
         "text": _Text(), "planner": planner},
        seen.append,
    )
    said = _replans(seen)[0]["payload"]
    assert said["hints"] == []
    assert "the run is ending, no hint is read" in said["rejected"]
    assert result["hint_override"] == {}
    # Kept, and still not inside the verdict.
    assert result["assertion_doubt"]["0"]["reason"].startswith("asks whether")
    assert all("doubt" not in one for one in result["verdicts"])
