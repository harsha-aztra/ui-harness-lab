"""Milestone 2 began amnesiac.

`_advance` cleared working memory on every met milestone, so the decider
could not know that the previous milestone had already typed, already
clicked, already arrived. That one line IS "impossible to tell where the
previous one left off".
"""

import pytest
from playwright.async_api import async_playwright
from runner import _CARRY_TICKS, run_journey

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


class _Watcher:
    """Clicks Show, and records the memory it was handed each time."""

    def __init__(self) -> None:
        self.memories: list[list] = []
        self.places: list = []

    def choose(self, payload):
        self.memories.append(payload["state"].get("recent_actions") or [])
        self.places.append(payload["state"].get("place"))
        clicks = (payload["questions"].get("click_target") or {})
        for key, label in (clicks.get("criteria") or {}).items():
            if str(label).strip().lower() == "show":
                return _choice("CLICK", key)
        return _choice("BLOCKED", None)


class _Text:
    def complete(self, _system, _user):
        return "x"


class _Planner:
    def brief(self, _goal, _ui):
        return "brief"


def _milestone(ident: str, text: str) -> dict:
    return {
        "id": ident,
        "description": ident,
        "hint": "",
        "assertion": {"kind": "text_visible", "text": text},
        "before": [],
    }


async def test_the_second_milestone_remembers_the_first():
    watcher = _Watcher()
    spec = {
        "app_url": BASE,
        "goal": "show the thing twice",
        "start_path": "/toggle/",
        "ui_md": "",
        "k": 8,
        "text_trim": 500,
        "headed": False,
        "actor": "",
        "actors": {},
        "bindings": {},
        "milestones": [
            _milestone("m1", "Ready"),
            _milestone("m2", "Nothing Here"),
        ],
        "max_steps": 8,
        "per_milestone_steps": 4,
        "no_effect_limit": 4,
    }
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            result = await run_journey(
                spec,
                browser,
                {
                    "decider": watcher,
                    "adjudicator": watcher,
                    "text": _Text(),
                    "planner": _Planner(),
                },
                lambda _event: None,
            )
        finally:
            await browser.close()

    assert result["verdicts"][0]["verdict"] == "MET", "m1 should pass"
    # The decider is handed the place record on every call, not just when
    # a test builds the payload by hand.
    assert watcher.places, "the decider was never called"
    assert all(one and one.get("now") for one in watcher.places)
    # The decider was called at least once for m1 and once for m2. The call
    # made AFTER m1 was met must still see what m1 did.
    after = [one for one in watcher.memories if one]
    assert after, "the decider never saw any memory at all"
    carried = [
        entry for memory in after for entry in memory
        if entry.get("earlier") is True
    ]
    assert carried, "nothing survived the milestone boundary"
    # Per memory, not flattened. The same carried entry is handed to every
    # decide call of the new milestone, so flattening counts occurrences
    # across calls rather than entries in any one of them.
    deepest = max(
        len([one for one in memory if one.get("earlier") is True])
        for memory in after
    )
    assert deepest <= _CARRY_TICKS
