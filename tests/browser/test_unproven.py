"""A milestone met without the agent changing anything proves nothing.

Reported against a real app. The scenario was "edit one row and save it,
then approve it"; the milestones asserted `text_visible "Save"` and
`text_visible "Approve"`. Both are labels of buttons that are on the page
before anybody presses them, so the run reported every milestone met and
the scenario complete without editing, saving or approving a single thing.

Adjudicate runs before Decide on purpose -- a milestone can legitimately be
true on arrival -- so this cannot be an error. It can be, and now is, said
out loud.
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


def _choice(operation, target):
    return {
        "operation": operation,
        "target": target,
        "confidence": 0.9,
        "latency_ms": 1,
        "usage": {"total_tokens": 1},
    }


class _Shows:
    def choose(self, payload):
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


def _clients():
    decider = _Shows()
    return {
        "decider": decider,
        "adjudicator": decider,
        "text": _Text(),
        "planner": _Planner(),
    }


def _milestone(ident: str, text: str) -> dict:
    return {
        "id": ident,
        "description": ident,
        "hint": "",
        "assertion": {"kind": "text_visible", "text": text},
        "before": [],
    }


def _spec() -> dict:
    return {
        "app_url": BASE,
        "goal": "show the thing",
        "start_path": "/toggle/",
        "ui_md": "",
        "k": 8,
        "text_trim": 2000,
        "headed": False,
        "actor": "",
        "actors": {},
        "bindings": {},
        "milestones": [
            # True the moment the page loads: it names the button, not what
            # pressing it does.
            _milestone("m1", "Show"),
            # Only true once the button has actually been pressed.
            _milestone("m2", "Ready"),
        ],
        "max_steps": 10,
        "per_milestone_steps": 5,
    }


async def test_a_milestone_met_with_no_action_is_flagged_unproven():
    """Both milestones pass. Only one of them demonstrates anything."""
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            result = await run_journey(
                _spec(), browser, _clients(), lambda _event: None,
            )
        finally:
            await browser.close()

    # The flag's whole subject: met, with nothing the agent did to
    # make it so. That is what the stop reason now says too.
    assert result["stop_reason"] == "unproven"
    by_id = {one["id"]: one for one in result["verdicts"]}
    assert by_id["m1"]["verdict"] == "MET"
    assert by_id["m2"]["verdict"] == "MET"
    # m1 was already true on arrival; nothing the agent did made it true.
    assert by_id["m1"]["unproven"] is True
    # m2 needed the click, and the click changed the page.
    assert by_id["m2"]["unproven"] is False


async def test_a_before_verb_counts_as_the_agent_doing_something():
    """The persistence pattern: act, then reload, then re-check.

    The reload is the whole test -- it is what tells an optimistic UI from a
    save the server kept -- but it runs through prepare, not act, so the
    first version of the unproven rule called that milestone unproven and
    made the strongest assertion available look like the weakest.
    """
    spec = _spec()
    after = _milestone("m3", "Show")
    after["before"] = [{"verb": "reload"}]
    spec["milestones"] = [_milestone("m1", "Show"), _milestone("m2", "Ready")]
    spec["milestones"].append(after)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            result = await run_journey(
                spec, browser, _clients(), lambda _event: None,
            )
        finally:
            await browser.close()

    by_id = {one["id"]: one for one in result["verdicts"]}
    assert by_id["m3"]["verdict"] == "MET"
    # The reload is what makes this verdict mean something, so it counts.
    assert by_id["m3"]["unproven"] is False
    # And the one that really did nothing is still called out.
    assert by_id["m1"]["unproven"] is True


async def test_the_feed_says_a_verdict_is_unproven():
    seen: list[dict] = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            await run_journey(
                _spec(), browser, _clients(), seen.append,
            )
        finally:
            await browser.close()

    verdicts = [
        event["payload"] for event in seen
        if event["node"] == "adjudicate" and event["payload"].get("unproven")
    ]
    assert [one["milestone"] for one in verdicts] == ["m1"]
