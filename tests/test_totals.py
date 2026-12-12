import pytest
from playwright.async_api import async_playwright
from runner import run_journey
from tests.browser.test_slow import corpus_server
from tests.scripted import ScriptedDecider

pytestmark = pytest.mark.usefixtures(corpus_server.__name__)


class _Planner:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def brief(self, _goal, _ui_md):
        return "1. Fill item and quantity, then Save."

    def replan(self, user):
        self.sent.append(user)
        return {"hints": [], "assertion_doubt": None}


class _Adjudicator:
    def choose(self, _payload):
        raise AssertionError("adjudicator must not run")


class _Text:
    def complete(self, _system, _user):
        raise AssertionError("text model must not run")


def _blocked() -> dict:
    return {
        "operation": "BLOCKED",
        "target": None,
        "confidence": 0.9,
        "latency_ms": 1,
        "usage": {"total_tokens": 1},
    }


class _RecordingDecider:
    def __init__(self, stop_at=None) -> None:
        self.lengths: list[int] = []
        self.memory_lengths: list[int] = []
        self._inner = ScriptedDecider()
        self._stop_at = stop_at

    def choose(self, payload):
        page = payload["state"]["page"]
        text = page.get("text") or ""
        self.lengths.append(len(str(text)))
        memory = payload["state"].get("recent_actions") or []
        self.memory_lengths.append(len(memory))
        if self._stop_at is not None and len(self.lengths) >= self._stop_at:
            return _blocked()
        return self._inner.choose(payload)


def _milestone():
    return {
        "id": "saved",
        "description": "saved",
        "hint": "",
        "assertion": {"kind": "text_visible", "text": "Widget A"},
        "before": [],
    }


def _spec(text_trim, k):
    return {
        "goal": "save an order",
        "start_path": "/validation/",
        "actor": "user_a",
        "actors": {
            "user_a": {
                "email": "user_a@example.test",
                "password": "password-a",
            },
        },
        "bindings": {"item": "Widget A", "quantity": "3"},
        "milestones": [_milestone()],
        "ui_md": "Item, quantity, then Save.",
        "k": k,
        "text_trim": text_trim,
        "max_steps": 8,
        "per_milestone_steps": 6,
        "headed": False,
    }


def _clients(decider, planner):
    return {
        "decider": decider,
        "adjudicator": _Adjudicator(),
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


async def _run(browser, decider, text_trim, k):
    planner = _Planner()
    result = await run_journey(
        _spec(text_trim, k),
        browser,
        _clients(decider, planner),
        lambda _event: None,
    )
    return result, planner


async def test_trim_totals_and_k_cap(browser):
    narrow = _RecordingDecider(stop_at=3)
    wide = _RecordingDecider(stop_at=3)
    capped = _RecordingDecider()
    narrow_result, narrow_plan = await _run(browser, narrow, 20, 8)
    wide_result, wide_plan = await _run(browser, wide, 200, 8)
    capped_result, _capped_plan = await _run(browser, capped, 200, 2)
    assert narrow.lengths
    assert all(length <= 20 for length in narrow.lengths)
    assert wide.lengths
    assert max(wide.lengths) > max(narrow.lengths)
    # Trimmed page text, plus each replan user string counted once.
    narrow_out = sum(narrow.lengths) + sum(
        len(one) for one in narrow_plan.sent
    )
    wide_out = sum(wide.lengths) + sum(len(one) for one in wide_plan.sent)
    assert narrow_result["totals"]["text_bytes"] == narrow_out
    assert wide_result["totals"]["text_bytes"] == wide_out
    assert narrow_result["totals"]["replans"] == len(narrow_plan.sent)
    assert narrow_result["totals"]["slm_calls"] == 1 + len(narrow_plan.sent)
    assert narrow_result["totals"]["ticks"] >= 1
    assert wide_result["totals"]["ticks"] >= 1
    assert narrow_result["totals"]["jev_calls"] == len(narrow.lengths)
    assert wide_result["totals"]["jev_calls"] == len(wide.lengths)
    assert narrow_result["totals"]["tokens"] == len(narrow.lengths)
    assert wide_result["totals"]["tokens"] == len(wide.lengths)
    assert narrow_result["totals"]["wall_clock_ms"] > 0
    assert wide_result["totals"]["wall_clock_ms"] > 0
    assert capped.memory_lengths
    assert len(capped.memory_lengths) > 2
    assert max(capped.memory_lengths) <= 2
    assert capped_result["totals"]["ticks"] >= 1
