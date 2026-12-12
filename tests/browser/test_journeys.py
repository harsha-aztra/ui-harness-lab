import json

import pytest
from playwright.async_api import async_playwright
from runner import run_journey
from tests.browser.test_slow import corpus_server
from tests.scripted import ScriptedDecider

pytestmark = pytest.mark.usefixtures(corpus_server.__name__)


class _Text:
    def complete(self, _system, _user):
        raise AssertionError("text model must not run")


class _Planner:
    def __init__(self, text: str = "1. Fill item and quantity, then Save.") -> None:
        self.text = text

    def brief(self, _goal, _ui_md):
        return self.text


class _Adjudicator:
    def __init__(self) -> None:
        self.calls = 0

    def choose(self, _payload):
        self.calls += 1
        return {"operation": "MET", "target": None, "confidence": 1}


class _CannotTell:
    def choose(self, _payload):
        return {
            "operation": "CANNOT_TELL",
            "target": None,
            "confidence": 1,
        }


class _Click:
    def __init__(self, label: str) -> None:
        self.label = label
        self.choices: list[dict] = []

    def choose(self, payload):
        criteria = payload["questions"]["click_target"]["criteria"]
        target = None
        matched = None
        for action_id, label in criteria.items():
            if str(label).strip().lower() == self.label.lower():
                target = action_id
                matched = str(label).strip()
                break
        choice = {
            "operation": "CLICK",
            "target": target,
            "confidence": 0.9,
            "latency_ms": 1,
            "usage": {"total_tokens": 1},
        }
        self.choices.append({**choice, "label": matched})
        return choice


class _Recording:
    def __init__(self, inner) -> None:
        self.inner = inner
        self.payloads: list[dict] = []

    def choose(self, payload):
        self.payloads.append(payload)
        return self.inner.choose(payload)


def _milestone(mid, assertion, before=None):
    return {
        "id": mid,
        "description": mid,
        "hint": "",
        "assertion": assertion,
        "before": before or [],
    }


def _actors():
    return {
        "user_a": {
            "email": "user_a@example.test",
            "password": "password-a",
        },
        "user_b": {
            "email": "user_b@example.test",
            "password": "password-b",
        },
    }


def _spec(milestones, start_path, **overrides):
    spec = {
        "goal": "create an order",
        "start_path": start_path,
        "actor": "user_a",
        "actors": _actors(),
        "bindings": {"item": "Widget A", "quantity": "3"},
        "milestones": milestones,
        "ui_md": "Item, quantity, then Save.",
        "k": 8,
        "text_trim": 6000,
        "max_steps": 12,
        "per_milestone_steps": 8,
        "headed": False,
    }
    spec.update(overrides)
    return spec


def _clean_milestones():
    saved = {
        "kind": "all",
        "of": [
            {"kind": "text_visible", "text": "Widget A"},
            {"kind": "text_visible", "text": "3"},
        ],
    }
    return [
        _milestone("saved", saved),
        _milestone(
            "reloaded",
            {"kind": "text_visible", "text": "Widget A"},
            [{"verb": "reload"}],
        ),
        _milestone(
            "hidden",
            {"kind": "text_absent", "text": "Widget A"},
            [{"verb": "switch_actor", "actor": "user_b"}],
        ),
    ]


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


_RIG_VERBS = ("reload", "switch_actor")


def _prepare_verbs(events):
    return [
        event["payload"].get("verb")
        for event in events
        if event["node"] == "prepare" and event["payload"].get("verb")
    ]


def _prepare_skips_decide(stamped: list[tuple[int, dict]]) -> None:
    # Each emit takes a new tick, so tick sets are disjoint even when decide
    # runs inside prepare. The call delta is the check that fails in that case.
    verbs = []
    for index, (calls, event) in enumerate(stamped):
        verb = event["payload"].get("verb")
        if event["node"] != "prepare" or verb not in _RIG_VERBS:
            continue
        verbs.append(verb)
        before = stamped[index - 1][0] if index else 0
        assert calls - before == 0
        tick = event["tick"]
        for _calls, other in stamped:
            if other["node"] == "decide" and other["tick"] == tick:
                raise AssertionError(f"decide shares tick {tick} with {verb}")
    assert verbs == ["reload", "switch_actor"]


def _save_dead_counts(dead: dict) -> list[int]:
    counts = []
    for key, count in dead.items():
        parts = str(key).split("|")
        label = parts[1] if len(parts) > 1 else ""
        if label == "save":
            counts.append(count)
    return counts


async def test_clean_order_survives_reload_and_is_hidden_for_user_b(browser):
    seen = []
    decider = ScriptedDecider()
    stamped: list[tuple[int, dict]] = []

    def emit(event):
        stamped.append((decider.calls, event))
        seen.append(event)

    result = await run_journey(
        _spec(_clean_milestones(), "/clean/orders"),
        browser,
        _clients(decider, _Adjudicator(), _Planner()),
        emit,
    )
    assert result["stop_reason"] == "scenario_complete"
    assert [item["verdict"] for item in result["verdicts"]] == ["MET", "MET", "MET"]
    assert _prepare_verbs(seen) == ["reload", "switch_actor"]
    _prepare_skips_decide(stamped)


async def test_validation_rejects_empty_quantity_then_saves(browser):
    seen = []
    decider = _Recording(ScriptedDecider())
    milestone = _milestone("saved", {"kind": "text_visible", "text": "Widget A"})
    result = await run_journey(
        _spec([milestone], "/validation/"),
        browser,
        _clients(decider, _Adjudicator(), _Planner()),
        seen.append,
    )
    acts = [event for event in seen if event["node"] == "act"]
    rejected_at = None
    for index, event in enumerate(acts):
        payload = event["payload"]
        reason = payload.get("reason") or ""
        if payload.get("effect") == "rejected" and "quantity is required" in reason:
            rejected_at = index
            break
    assert rejected_at is not None
    later = acts[rejected_at + 1:]
    filled = any(
        "quantity" in (event["payload"].get("action_key") or "") for event in later
    )
    assert filled
    assert result["stop_reason"] == "scenario_complete"
    assert decider.payloads
    dead = decider.payloads[-1]["state"]["dead_controls"]
    assert all(count < 1 for count in _save_dead_counts(dead))


async def test_stale_list_stops_unmet_on_not_yet(browser):
    seen = []
    milestone = _milestone("saved", {"kind": "text_visible", "text": "Widget A"})
    result = await run_journey(
        _spec([milestone], "/stale/", per_milestone_steps=3),
        browser,
        _clients(ScriptedDecider(), _Adjudicator(), _Planner()),
        seen.append,
    )
    assert result["stop_reason"] == "unmet"
    adjudicated = [event for event in seen if event["node"] == "adjudicate"]
    assert adjudicated[-1]["payload"]["verdict"] == "NOT_YET"


async def test_dead_clicks_stop_navigator_stuck(browser):
    seen = []
    decider = _Click("One")
    milestone = _milestone(
        "secret",
        {"kind": "infer", "question": "Is the secret visible?"},
    )
    result = await run_journey(
        _spec([milestone], "/dead/", per_milestone_steps=8, max_steps=12),
        browser,
        _clients(decider, _CannotTell(), _Planner()),
        seen.append,
    )
    clicked = [
        item for item in decider.choices
        if item["operation"] == "CLICK" and item["label"] == "One"
    ]
    assert clicked
    assert any(
        event["node"] == "decide"
        and event["payload"].get("operation") == "CLICK"
        and event["payload"].get("target") == clicked[0]["target"]
        for event in seen
    )
    assert any(
        event["node"] == "act" and event["payload"].get("effect") == "no_effect"
        for event in seen
    )
    assert result["stop_reason"] == "navigator_stuck"


async def test_closed_shadow_stops_before_the_decider(browser):
    seen = []
    decider = ScriptedDecider()
    milestone = _milestone(
        "order",
        {"kind": "text_visible", "text": "New order"},
    )
    result = await run_journey(
        _spec([milestone], "/web/closed"),
        browser,
        _clients(decider, _Adjudicator(), _Planner()),
        seen.append,
    )
    assert result["stop_reason"] == "unsupported_widget"
    assert decider.calls == 0


async def test_firewall_keeps_assertion_marker_off_the_decider(browser):
    milestones = _clean_milestones()
    assertion = milestones[0]["assertion"]
    assertion["marker_text"] = "ASSERT_SENTINEL"
    visible = assertion["of"][0]
    assert visible["kind"] == "text_visible"
    assert visible["text"] == "Widget A"
    seen = []
    decider = _Recording(ScriptedDecider())
    adjudicator = _Adjudicator()
    result = await run_journey(
        _spec(milestones, "/clean/orders"),
        browser,
        _clients(decider, adjudicator, _Planner("BRIEF_SENTINEL")),
        seen.append,
    )
    assert result["stop_reason"] == "scenario_complete"
    dumped = json.dumps(decider.payloads)
    assert "BRIEF_SENTINEL" in dumped
    assert "ASSERT_SENTINEL" not in dumped
    assert adjudicator.calls == 0
