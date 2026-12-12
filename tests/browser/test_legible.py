"""The lab has to be able to measure and explain itself.

Spec 2026-09-28-f28 done-when 4 (a stale failure legible as "the screen did not
update") and done-when 7 (page-text bytes sent per tick). Both were broken:
the adjudicate event dropped `detail` and the milestone identity, `verdicts`
recorded only MET milestones, and the tier-2 extract was neither trimmed nor
counted -- so the one number the lab exists to produce was under-reported.
"""

import pytest
from playwright.async_api import async_playwright
from runner import run_journey
from tests.browser.test_slow import corpus_server  # noqa: F401
from tests.scripted import ScriptedDecider

pytestmark = pytest.mark.usefixtures("corpus_server")


class _Text:
    def complete(self, _system, _user):
        raise AssertionError("text model must not run")


class _Planner:
    def brief(self, _goal, _ui_md):
        return "1. Fill item and quantity, then Save."


class _NotYet:
    """Tier 2 that never agrees, and records what it was handed."""

    def __init__(self) -> None:
        self.payloads: list[dict] = []

    def choose(self, payload):
        self.payloads.append(payload)
        return {
            "operation": "NOT_YET",
            "target": None,
            "confidence": 1,
            "usage": {"total_tokens": 1},
        }


def _actors():
    return {
        "user_a": {
            "email": "user_a@example.test",
            "password": "password-a",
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
        "text_trim": 200,
        "max_steps": 6,
        "per_milestone_steps": 3,
        "headed": False,
    }
    spec.update(overrides)
    return spec


def _milestone(mid, assertion):
    return {
        "id": mid,
        "description": mid,
        "hint": "",
        "assertion": assertion,
        "before": [],
    }


def _clients(decider, adjudicator):
    return {
        "decider": decider,
        "adjudicator": adjudicator,
        "text": _Text(),
        "planner": _Planner(),
    }


@pytest.fixture
async def browser():
    async with async_playwright() as pw:
        launched = await pw.chromium.launch(headless=True)
        try:
            yield launched
        finally:
            await launched.close()


async def test_an_unmet_milestone_is_recorded_with_its_reason(browser):
    """verdicts had only one writer -- _advance -- so a failure vanished."""
    seen = []
    milestone = _milestone(
        "order shows on the list",
        {"kind": "text_visible", "text": "Widget A"},
    )
    result = await run_journey(
        _spec([milestone], "/stale/"),
        browser,
        _clients(ScriptedDecider(), _NotYet()),
        seen.append,
    )
    assert result["stop_reason"] == "unmet"
    ids = [item["id"] for item in result["verdicts"]]
    assert "order shows on the list" in ids
    entry = next(
        item for item in result["verdicts"]
        if item["id"] == "order shows on the list"
    )
    assert entry["verdict"] != "MET"
    assert "Widget A" in entry["detail"]


async def test_the_adjudicate_event_names_the_milestone_and_the_reason(
    browser,
):
    seen = []
    milestone = _milestone(
        "order shows on the list",
        {"kind": "text_visible", "text": "Widget A"},
    )
    await run_journey(
        _spec([milestone], "/stale/"),
        browser,
        _clients(ScriptedDecider(), _NotYet()),
        seen.append,
    )
    adjudications = [e for e in seen if e["node"] == "adjudicate"]
    assert adjudications
    first = adjudications[0]["payload"]
    assert first["milestone"] == "order shows on the list"
    assert "Widget A" in first["detail"]


async def test_the_tier2_extract_is_trimmed_and_counted(browser):
    """Tier 2 egress was untrimmed and absent from text_bytes."""
    judge = _NotYet()
    milestone = _milestone(
        "secret",
        {"kind": "infer", "question": "Is the secret visible?"},
    )
    result = await run_journey(
        _spec([milestone], "/clean/orders", text_trim=12),
        browser,
        _clients(ScriptedDecider(), judge),
        lambda _event: None,
    )
    assert judge.payloads, "tier 2 never ran"
    longest = max(len(p["state"]["extract"]) for p in judge.payloads)
    assert longest > 0, "the extract was empty, so the cap proves nothing"
    assert longest <= 12
    assert result["totals"]["text_bytes"] >= longest
