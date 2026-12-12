import pytest
from playwright.async_api import async_playwright
from runner import run_journey
from tests.browser.test_slow import corpus_server

pytestmark = pytest.mark.usefixtures(corpus_server.__name__)


class _Decider:
    def choose(self, _payload):
        raise AssertionError("decider must not run")


class _Adjudicator:
    def choose(self, _payload):
        raise AssertionError("adjudicator must not run")


class _MetAdjudicator:
    def __init__(self) -> None:
        self.calls = 0

    def choose(self, _payload):
        self.calls += 1
        return {"operation": "MET", "target": None, "confidence": 1}


class _Planner:
    def __init__(self) -> None:
        self.calls = 0
        self.sent: list[str] = []

    def brief(self, _goal, _ui_md):
        self.calls += 1
        return "1. Click Save"

    def replan(self, user):
        self.sent.append(user)
        return {"hints": [], "assertion_doubt": None}


class _Text:
    def complete(self, _system, _user):
        raise AssertionError("text model must not run")


def _milestone(mid, assertion, before=None):
    return {
        "id": mid,
        "description": mid,
        "hint": "",
        "assertion": assertion,
        "before": before or [],
    }


def _spec(milestones, start_path="/validation/"):
    return {
        "goal": "save an order",
        "start_path": start_path,
        "actor": "user_a",
        "actors": {
            "user_a": {
                "email": "user_a@example.test",
                "password": "password-a",
            },
        },
        "bindings": {},
        "milestones": milestones,
        "ui_md": "Item, quantity, then Save.",
        "k": 3,
        "text_trim": 200,
        "max_steps": 8,
        "per_milestone_steps": 4,
        "headed": False,
    }


def _clients(decider, adjudicator, planner):
    return {
        "decider": decider,
        "adjudicator": adjudicator,
        "text": _Text(),
        "planner": planner,
    }


@pytest.fixture
async def browser():
    async with async_playwright() as pw:
        launched = await pw.chromium.launch(headless=True)
        try:
            yield launched
        finally:
            await launched.close()


def _reload_prepare(events):
    return [
        event for event in events
        if event["node"] == "prepare" and event["payload"].get("verb") == "reload"
    ]


async def test_already_met_milestone_does_not_call_the_decider(browser):
    planner = _Planner()
    seen = []
    milestones = [
        _milestone("visible", {"kind": "text_visible", "text": "Save"}),
        _milestone(
            "reloaded",
            {"kind": "text_visible", "text": "Save"},
            [{"verb": "reload"}],
        ),
    ]
    result = await run_journey(
        _spec(milestones),
        browser,
        _clients(_Decider(), _Adjudicator(), planner),
        seen.append,
    )
    assert planner.calls == 1
    # Met on arrival is exactly what `unproven` means: every milestone
    # MET, and nothing the agent did made any of them so.
    assert result["stop_reason"] == "unproven"
    assert [item["verdict"] for item in result["verdicts"]] == ["MET", "MET"]
    totals = dict(result["totals"])
    assert totals.pop("wall_clock_ms") > 0
    sent = sum(len(one) for one in planner.sent)
    assert totals.pop("text_bytes") == 36 + sent
    assert totals.pop("slm_calls") == 1 + len(planner.sent)
    assert totals.pop("replans") == len(planner.sent)
    assert totals == {
        "ticks": 2,
        "jev_calls": 0,
        "tokens": 0,
        # Both milestones were already met, so the decider never ran: no
        # operation chosen and no act to resolve. The menu was still read,
        # twice. Two fields per tick, each still carrying its "Open" twin
        # because nothing here is focused -- 2 real clicks plus 4 twins.
        "offered": {"fill": 4, "click": 6, "wait": 2},
        "fill_ticks": 2,
        "chose": {},
        "rungs": {},
        "omitted_actions": 0,
        "truncated_ticks": 0,
        # Which fields were on offer, not merely how many. Nothing was
        # reached for, because the decider never ran.
        "fill_labels": ["Item", "Quantity"],
        "clicked_labels": [],
    }
    prepared = _reload_prepare(seen)
    assert len(prepared) == 1
    assert prepared[0]["run_id"]
    assert isinstance(prepared[0]["tick"], int)
    assert prepared[0]["ts"]
    assert all(event["node"] != "decide" for event in seen)


async def test_infer_cannot_tell_is_not_a_fair_look(browser):
    planner = _Planner()
    adjudicator = _MetAdjudicator()
    seen = []
    milestones = [
        _milestone("secret", {"kind": "infer", "question": "Is the secret visible?"}),
    ]
    result = await run_journey(
        _spec(milestones, start_path="/dead/"),
        browser,
        _clients(_Decider(), adjudicator, planner),
        seen.append,
    )
    # Two: the tick-1 baseline sweep judges this milestone before the
    # agent acts, then adjudicate judges it for real. That is the
    # cost of being able to tell `true on arrival` from `made true`.
    assert adjudicator.calls == 2
    assert planner.calls == 1
    # Met on arrival is exactly what `unproven` means: every milestone
    # MET, and nothing the agent did made any of them so.
    assert result["stop_reason"] == "unproven"
    assert [item["verdict"] for item in result["verdicts"]] == ["MET"]
    assert all(event["node"] != "decide" for event in seen)
