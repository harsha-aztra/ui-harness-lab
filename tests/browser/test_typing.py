"""Who decides what to type, and what it cost.

Jev chooses WHICH control to act on; it never writes text. The value for a
TYPE_TEXT comes from an operator binding, or failing that from the small
text model. That has always been true, but nothing said so: the act event
reported an effect and a rung and never what was typed or where it came
from, and the text model's calls were counted nowhere at all.
"""

import pytest
from playwright.async_api import async_playwright
from runner import run_journey

# Imported for its side effect: pytestmark below activates it by name.
from tests.browser.test_slow import corpus_server  # noqa: F401

pytestmark = pytest.mark.usefixtures("corpus_server")

BASE = "http://127.0.0.1:8767"


def _choice(operation, target):
    return {
        "operation": operation,
        "target": target,
        "confidence": 0.9,
        "latency_ms": 1,
        "usage": {"total_tokens": 7},
    }


class _TypesOnce:
    def choose(self, payload):
        questions = payload["questions"]
        fills = (questions.get("type_text_target") or {}).get("criteria") or {}
        memory = payload["state"].get("recent_actions") or []
        typed = any(
            "type_text" in str(one.get("action") or "").lower()
            for one in memory
        )
        if not typed:
            for key, label in fills.items():
                if str(label).strip().lower() == "item":
                    return _choice("TYPE_TEXT", key)
        return _choice("BLOCKED", None)


class _Text:
    def __init__(self) -> None:
        self.prompts: list[tuple[str, str]] = []

    def complete(self, system, user):
        self.prompts.append((system, user))
        return "Widget A"


class _Planner:
    def brief(self, _goal, _ui):
        return "type the item"


def _clients(text):
    decider = _TypesOnce()
    return {
        "decider": decider,
        "adjudicator": decider,
        "text": text,
        "planner": _Planner(),
    }


def _spec(bindings) -> dict:
    return {
        "app_url": BASE,
        "goal": "record the shipment quantity",
        "start_path": "/optimistic/",
        "ui_md": "",
        "k": 8,
        "text_trim": 500,
        "headed": False,
        "actor": "",
        "actors": {},
        "bindings": bindings,
        "milestones": [{
            "id": "typed",
            "description": "the item is listed",
            "hint": "put the quantity in the item box",
            "assertion": {"kind": "text_visible", "text": "Nothing Here"},
            "before": [],
        }],
        "max_steps": 4,
        "per_milestone_steps": 3,
        "no_effect_limit": 2,
    }


async def _run(bindings):
    text = _Text()
    seen: list[dict] = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            result = await run_journey(
                _spec(bindings), browser, _clients(text), seen.append,
            )
        finally:
            await browser.close()
    return result, seen, text


def _typed(seen) -> dict:
    for event in seen:
        if event["node"] == "act" and event["payload"].get("value"):
            return event["payload"]
    raise AssertionError("no act event reported a typed value")


async def test_the_text_model_writes_the_value_and_the_feed_says_so():
    result, seen, text = await _run({})
    payload = _typed(seen)
    assert payload["value"] == "Widget A"
    assert payload["source"] == "slm"
    assert text.prompts
    # The planner brief plus this fill.
    assert result["totals"]["slm_calls"] >= 2


async def test_the_text_model_is_told_the_goal_and_the_hint():
    """It used to get the field label and a slab of page text, nothing else.

    Asked to fill "item" for a scenario it had never heard of, it invented
    something unrelated -- and the value typed IS what the milestone is
    supposed to be testing.
    """
    _result, _seen, text = await _run({})
    asked = "\n".join(user for _system, user in text.prompts)
    assert "record the shipment quantity" in asked
    assert "put the quantity in the item box" in asked


async def test_a_binding_beats_the_model_and_costs_nothing():
    result, seen, text = await _run({"item": "Widget B"})
    payload = _typed(seen)
    assert payload["value"] == "Widget B"
    assert payload["source"] == "binding"
    # The brief is the initial 1. Each replan is one more, including a
    # stub that raises. A binding must not add a fill on top of those.
    assert text.prompts == []
    assert result["totals"]["slm_calls"] == (
        1 + result["totals"]["replans"]
    )


async def test_every_event_carries_the_running_cost():
    _result, seen, _text = await _run({})
    assert seen
    for event in seen:
        totals = event["totals"]
        assert isinstance(totals["jev_calls"], int)
        assert isinstance(totals["slm_calls"], int)
        assert isinstance(totals["tokens"], int)
    last = seen[-1]["totals"]
    assert last["jev_calls"] >= 1
    assert last["tokens"] >= 7
