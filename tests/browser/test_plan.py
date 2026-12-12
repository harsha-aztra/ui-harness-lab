"""The route plan exists, and the value it types has to be reachable.

Two things the milestone list does NOT contain. The steps -- the plan of
what to click and type -- are written once at run start by the small text
model from the goal and the UI notes, and were never shown anywhere. And
the VALUE for a TYPE_TEXT is resolved from bindings by field label, which
only worked on an exact match, so a milestone asserting "137" could sail
past a field labelled "Recommended Quantity (units)" and type something
invented instead.
"""

from pathlib import Path

import pytest
from playwright.async_api import async_playwright
from playwright.sync_api import sync_playwright
from runner import _bound, run_journey

# Imported for its side effect: pytestmark below activates it by name.
from tests.browser.test_slow import corpus_server  # noqa: F401
from tests.browser.test_ui import (
    _author,
    _confirm_run,
    _serve,
    _stub_with_successful_replan,
)

pytestmark = pytest.mark.usefixtures("corpus_server")

BASE = "http://127.0.0.1:8767"


def test_an_exact_label_still_wins():
    assert _bound({"quantity": "137"}, "quantity") == "137"
    assert _bound({"quantity": "137"}, "Quantity") == "137"


def test_a_label_the_operator_could_not_have_guessed():
    """Real labels carry units, casing and punctuation nobody predicts."""
    bindings = {"quantity": "137"}
    assert _bound(bindings, "Recommended Quantity (units)") == "137"
    assert _bound(bindings, "Quantity *") == "137"
    assert _bound(bindings, "QTY") is None


def test_the_most_specific_binding_wins():
    bindings = {"quantity": "1", "recommended quantity": "137"}
    assert _bound(bindings, "Recommended Quantity") == "137"


def test_a_star_binding_catches_whatever_is_left():
    """The escape hatch when the run must be deterministic regardless."""
    assert _bound({"*": "137"}, "Totally Unexpected Field") == "137"
    assert _bound({"quantity": "1", "*": "137"}, "quantity") == "1"


def test_no_binding_means_no_binding():
    assert _bound({}, "quantity") is None
    assert _bound({"item": "x"}, "quantity") is None


class _Planner:
    def brief(self, _goal, _ui):
        return "1. CLICK Edit\n2. TYPE_TEXT 137 into Quantity\n3. CLICK Save"


class _Stops:
    def choose(self, _payload):
        return {
            "operation": "BLOCKED",
            "target": None,
            "confidence": 0.9,
            "latency_ms": 1,
            "usage": {"total_tokens": 1},
        }


class _Text:
    def complete(self, _system, _user):
        return "x"


async def test_the_route_plan_is_emitted_before_anything_runs():
    """It was generated, handed to Jev on every step, and never shown."""
    seen: list[dict] = []
    spec = {
        "app_url": BASE,
        "goal": "edit a row",
        "start_path": "/toggle/",
        "ui_md": "",
        "k": 8,
        "text_trim": 500,
        "headed": False,
        "actor": "",
        "actors": {},
        "bindings": {},
        "milestones": [{
            "id": "m1",
            "description": "m1",
            "hint": "",
            "assertion": {"kind": "text_visible", "text": "Nothing Here"},
            "before": [],
        }],
        "max_steps": 3,
        "per_milestone_steps": 2,
    }
    decider = _Stops()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            await run_journey(
                spec,
                browser,
                {
                    "decider": decider,
                    "adjudicator": decider,
                    "text": _Text(),
                    "planner": _Planner(),
                },
                seen.append,
            )
        finally:
            await browser.close()

    plans = [one for one in seen if one["node"] == "plan"]
    assert len(plans) == 1
    assert plans[0] is seen[0]
    assert "TYPE_TEXT 137" in plans[0]["payload"]["brief"]


@pytest.fixture
def plan_panel_lab_server():
    yield from _serve(_stub_with_successful_replan)


@pytest.fixture
def drop_zz_ui_env():
    """`_author` saves zz-ui-env; the file must not outlive the test."""
    yield
    saved = (
        Path(__file__).resolve().parents[2]
        / "apps"
        / "zz-ui-env.json"
    )
    saved.unlink(missing_ok=True)


def test_the_plan_panel_shows_the_plan_as_it_now_stands(
    plan_panel_lab_server, drop_zz_ui_env,
):
    """The brief stays; a replan lists the hint as it stands, and the rail
    marks the milestone that was doubted."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(plan_panel_lab_server, wait_until="load")
            _author(page)
            page.locator("#run-button").click()
            _confirm_run(page)
            page.locator("#history").evaluate(
                "function (el) { el.open = true; }",
            )
            page.wait_for_function(
                "function () {"
                " return document.getElementById('feed').innerText"
                ".indexOf('REPLAN') >= 0; }",
                timeout=10000,
            )
            page.locator("#plan").evaluate(
                "function (el) { el.open = true; }",
            )
            plan = page.locator("#plan").inner_text()
            assert "open the planner first" in plan
            assert "the landing page is the dashboard" in plan
            flag = page.locator('[data-milestone="m1"] span')
            assert flag.inner_text() == "doubt"
            assert flag.get_attribute("title") == (
                "asks whether the order already existed"
            )
        finally:
            browser.close()
