"""A page still in flight must not be adjudicated.

Reported against a real app: the loop clicked Save on a plan, the UI showed
a loading state, and inside that window the run reported the scenario
complete -- with no way to tell whether anything had been saved at all.

_settled returns the moment the page marker FIRST moves, which for a save is
the spinner appearing, tens of milliseconds in. Whatever the page happened to
show at that instant is what the adjudicator judged.
"""

import pytest
from playwright.async_api import async_playwright
from runner import run_journey

# Imported for its side effect: pytestmark below activates it by name.
from tests.browser.test_slow import corpus_server  # noqa: F401

pytestmark = pytest.mark.usefixtures("corpus_server")

BASE = "http://127.0.0.1:8767"


@pytest.fixture
async def browser():
    async with async_playwright() as pw:
        opened = await pw.chromium.launch(headless=True)
        try:
            yield opened
        finally:
            await opened.close()


class _Saves:
    """Type an item, then click Save. Nothing else."""

    def __init__(self) -> None:
        self.calls = 0

    def choose(self, payload):
        self.calls += 1
        questions = payload["questions"]
        fills = (questions.get("type_text_target") or {}).get("criteria") or {}
        clicks = (questions.get("click_target") or {}).get("criteria") or {}
        memory = payload["state"].get("recent_actions") or []
        typed = any(
            "type_text" in str(one.get("action") or "").lower()
            for one in memory
        )
        if not typed:
            for key, label in fills.items():
                if str(label).strip().lower() == "item":
                    return _choice("TYPE_TEXT", key)
        for key, label in clicks.items():
            if str(label).strip().lower() == "save":
                return _choice("CLICK", key)
        return _choice("BLOCKED", None)


def _choice(operation, target):
    return {
        "operation": operation,
        "target": target,
        "confidence": 0.9,
        "latency_ms": 1,
        "usage": {"total_tokens": 1},
    }


class _Text:
    def complete(self, _system, _user):
        return "Widget A"


class _Planner:
    def brief(self, _goal, _ui):
        return "brief"


def _clients(decider):
    return {
        "decider": decider,
        "adjudicator": decider,
        "text": _Text(),
        "planner": _Planner(),
    }


def _spec() -> dict:
    return {
        "app_url": BASE,
        "goal": "save an item",
        "start_path": "/optimistic/",
        "ui_md": "",
        "k": 8,
        "text_trim": 2000,
        "headed": False,
        "actor": "",
        "actors": {},
        "bindings": {"item": "Widget A"},
        "milestones": [{
            "id": "saved",
            "description": "the item is listed",
            "hint": "",
            "assertion": {"kind": "text_visible", "text": "Widget A"},
            "before": [],
        }],
        "max_steps": 12,
        "per_milestone_steps": 6,
        "no_effect_limit": 4,
    }


async def test_an_optimistic_row_is_not_a_saved_row(browser):
    """The row is on screen while the write is in flight, then removed.

    Judged at the spinner it reads MET, and the run reports a save that the
    server rejected. Judged once the page is quiet it reads NOT_YET, which
    is the truth.
    """
    result = await run_journey(
        _spec(), browser, _clients(_Saves()), lambda _event: None,
    )
    assert result["stop_reason"] != "scenario_complete"
    verdicts = [one["verdict"] for one in result["verdicts"]]
    assert "MET" not in verdicts
