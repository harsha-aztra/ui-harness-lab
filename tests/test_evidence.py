import shutil
import uuid
from pathlib import Path

import pytest
from playwright.async_api import async_playwright
from runner import run_journey
from tests.browser.test_slow import corpus_server
from tests.scripted import ScriptedDecider

pytestmark = pytest.mark.usefixtures(corpus_server.__name__)

ROOT = Path(__file__).resolve().parents[1]


class _Text:
    def complete(self, _system, _user):
        raise AssertionError("text model must not run")


class _Planner:
    def brief(self, _goal, _ui_md):
        return "1. Fill item and quantity, then Save."


class _Adjudicator:
    def choose(self, _payload):
        return {"operation": "MET", "target": None, "confidence": 1}


def _spec(run_id: str) -> dict:
    return {
        "run_id": run_id,
        "goal": "create an order",
        "start_path": "/validation/",
        "actor": "user_a",
        "actors": {
            "user_a": {
                "email": "user_a@example.test",
                "password": "password-a",
            },
        },
        "bindings": {"item": "Widget A", "quantity": "3"},
        "milestones": [{
            "id": "saved",
            "description": "saved",
            "hint": "",
            "assertion": {"kind": "text_visible", "text": "Widget A"},
            "before": [],
        }],
        "ui_md": "Item, quantity, then Save.",
        "k": 8,
        "text_trim": 6000,
        "max_steps": 12,
        "per_milestone_steps": 8,
        "headed": False,
    }


def _clients():
    return {
        "decider": ScriptedDecider(),
        "adjudicator": _Adjudicator(),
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


async def test_validation_met_writes_trace_and_still(browser):
    run_id = uuid.uuid4().hex
    run_dir = ROOT / "runs" / run_id
    try:
        await run_journey(_spec(run_id), browser, _clients(), lambda _event: None)
        assert (run_dir / "trace.zip").is_file()
        assert (run_dir / "tick-01.png").is_file()
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)
