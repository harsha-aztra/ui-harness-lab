"""Why the path changed, driven through the corpus rather than stubbed."""

import json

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
        "usage": {"total_tokens": 1},
    }


class _ClicksNext:
    """Drives /stepped/login forward, which is a real path change."""

    def choose(self, payload):
        clicks = (payload["questions"].get("click_target") or {})
        for key, label in (clicks.get("criteria") or {}).items():
            if str(label).strip().lower() in ("next", "sign in"):
                return _choice("CLICK", key)
        return _choice("BLOCKED", None)


class _Text:
    def complete(self, _system, _user):
        return "user_a@example.test"


class _Planner:
    def brief(self, _goal, _ui):
        return "brief"


def _clients():
    decider = _ClicksNext()
    return {
        "decider": decider,
        "adjudicator": decider,
        "text": _Text(),
        "planner": _Planner(),
    }


def _spec(start_path: str, before=None) -> dict:
    return {
        "app_url": BASE,
        "goal": "move between pages",
        "start_path": start_path,
        "ui_md": "",
        "k": 8,
        "text_trim": 500,
        "headed": False,
        "actor": "",
        "actors": {},
        "bindings": {"*": "user_a@example.test"},
        "milestones": [{
            "id": "m1",
            "description": "never true",
            "hint": "",
            "assertion": {"kind": "text_visible", "text": "Nothing Here"},
            "before": before or [],
        }],
        "max_steps": 4,
        "per_milestone_steps": 3,
        "no_effect_limit": 3,
    }


async def _run(spec):
    seen = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            await run_journey(spec, browser, _clients(), seen.append)
        finally:
            await browser.close()
    return [
        event["payload"]["place"] for event in seen
        if event["node"] == "observe" and event["payload"].get("place")
    ]


async def test_the_run_starts_where_start_path_says():
    places = await _run(_spec("/stepped/login"))
    assert places
    assert places[0]["started"] == "/stepped/login"
    assert places[0]["trail"][0]["how"] == "start"
    assert places[0]["now"]["path"] == "/stepped/login"


async def test_an_action_that_navigates_is_acted():
    places = await _run(_spec("/stepped/login"))
    moves = [one for one in places[-1]["trail"] if one["how"] != "start"]
    assert moves, "the decider never navigated"
    assert moves[0]["how"] == "acted"


async def test_a_before_verb_cannot_steal_the_opening_entry():
    """prepare_node runs before the first observe.

    Without the explicit seed at run start, a milestone carrying a reload
    would have the trail opening with "reload" instead of "start".

    This does NOT cover prepare_node's verb-name attribution: no verb that
    exists today changes the path, so the cause it writes is always
    discarded. test_place.py::test_the_cause_is_consumed_not_remembered
    covers that mechanism directly.
    """
    places = await _run(
        _spec("/stepped/login", before=[{"verb": "reload"}]),
    )
    assert places[0]["trail"][0]["how"] == "start"
    # A reload does not change the path, so it appends nothing at all.
    assert len(places[0]["trail"]) == 1


async def test_the_opening_trail_entry_is_redacted():
    """trail[0] is never rewritten and goes to the vendor every tick.

    _path_of strips a query string but not a path segment, so an actor
    email in the start path would otherwise ride along for the whole run.
    """
    email = "user_a@example.test"
    spec = _spec("/tenant/" + email + "/")
    spec["actors"] = {"user_a": {"email": email, "password": "password-a"}}
    spec["actor"] = ""
    places = await _run(spec)
    assert places, "no observe event carried a place record"
    body = json.dumps(places[0])
    assert email not in body, body
    assert "[redacted]" in places[0]["trail"][0]["path"]
