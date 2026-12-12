"""The gate escalates to the agent when it cannot drive the login itself."""

import json

import pytest
from playwright.async_api import async_playwright
from runner import login_gate

# Imported for its side effect: pytestmark below activates it by name.
from tests.browser.test_slow import corpus_server  # noqa: F401

pytestmark = pytest.mark.usefixtures("corpus_server")

BASE = "http://127.0.0.1:8767"
EMAIL = "user_a@example.test"
PASSWORD = "password-a"


@pytest.fixture
async def browser():
    async with async_playwright() as pw:
        opened = await pw.chromium.launch(headless=True)
        try:
            yield opened
        finally:
            await opened.close()


def _spec(login_path: str, password: str = PASSWORD) -> dict:
    return {
        "actor": "user_a",
        "actors": {"user_a": {"email": EMAIL, "password": password}},
        "milestones": [],
        "login_path": login_path,
        "gate_steps": 6,
    }


def _label_target(question: dict, wanted: str):
    criteria = (question or {}).get("criteria") or {}
    for action_id, label in criteria.items():
        if str(action_id) == "none":
            continue
        if wanted in str(label).strip().lower():
            return action_id
    return None


class _SignsIn:
    """Clicks whatever moves the login forward. Never sees a password."""

    def __init__(self) -> None:
        self.calls = 0
        self.payloads: list[dict] = []

    def choose(self, payload):
        self.calls += 1
        self.payloads.append(payload)
        questions = payload["questions"]
        clicks = questions.get("click_target")
        fills = questions.get("type_text_target")
        work = _label_target(fills, "work email")
        if work is not None and not self._typed(payload):
            return _choice("TYPE_TEXT", work)
        for wanted in ("next", "sign in"):
            target = _label_target(clicks, wanted)
            if target is not None:
                return _choice("CLICK", target)
        return _choice("BLOCKED", None)

    def _typed(self, payload) -> bool:
        for entry in payload["state"].get("recent_actions") or []:
            if "type_text" in str(entry.get("action") or "").lower():
                return True
        return False


class _Flails:
    def __init__(self) -> None:
        self.calls = 0

    def choose(self, payload):
        self.calls += 1
        return _choice("BLOCKED", None)


def _choice(operation: str, target) -> dict:
    return {
        "operation": operation,
        "target": target,
        "confidence": 0.9,
        "latency_ms": 1,
        "usage": {"total_tokens": 1},
    }


class _Text:
    def complete(self, _system, _user):
        return "unused"


def _clients(decider):
    return {"decider": decider, "text": _Text()}


async def test_a_two_step_login_escalates_and_signs_in(browser):
    decider = _SignsIn()
    steps: list[tuple[str, str]] = []
    storage, reason, detail = await login_gate(
        browser,
        _spec("/stepped/login"),
        BASE,
        on_step=lambda step, said: steps.append((step, said)),
        clients=_clients(decider),
    )
    assert reason is None, detail
    # storage_state() returns a dict even for an anonymous context, so the
    # session cookie is the only thing that proves it actually signed in.
    cookies = storage["user_a"]["cookies"]
    assert [one for one in cookies if one["name"] == "lab_user"]
    assert decider.calls > 0
    named = [step for step, _said in steps]
    assert "escalate" in named
    assert named[-1] == "signed_in"


async def test_the_agent_never_sees_a_credential(browser):
    """snapshot.js drops password fields, and redact scrubs the rest."""
    decider = _SignsIn()
    _storage, reason, detail = await login_gate(
        browser,
        _spec("/stepped/login"),
        BASE,
        clients=_clients(decider),
    )
    assert reason is None, detail
    assert decider.payloads
    for payload in decider.payloads:
        body = json.dumps(payload)
        assert PASSWORD not in body
        assert EMAIL not in body


async def test_a_refused_escalation_is_not_mistaken_for_success(browser):
    """The corpus answers a bad password with an error page and no form.

    "No password field" is the only other thing the done check looks at, so
    without scoping the refusal to the action that just ran, an error page
    would read as signed in and hand back an empty storage state.
    """
    decider = _SignsIn()
    storage, reason, detail = await login_gate(
        browser,
        _spec("/stepped/login", password="nope"),
        BASE,
        clients=_clients(decider),
    )
    assert reason == "credentials"
    assert "refused" in detail
    assert "user_a" not in storage


async def test_escalation_is_bounded_and_says_so(browser):
    """A page with no login at all must fail once, not loop for ever."""
    decider = _Flails()
    _storage, reason, detail = await login_gate(
        browser,
        _spec("/dead/"),
        BASE,
        clients=_clients(decider),
    )
    assert reason == "credentials"
    assert "agent" in detail
    assert decider.calls <= 6


async def test_a_wrong_password_never_escalates(browser):
    """One clear failure.

    The deterministic path already has the decisive evidence -- the app
    answered 401 -- and an agent would only resubmit the same password.
    """
    decider = _SignsIn()
    _storage, reason, detail = await login_gate(
        browser,
        _spec("/clean/login", password="nope"),
        BASE,
        clients=_clients(decider),
    )
    assert reason == "credentials"
    assert decider.calls == 0
    assert "401" in detail


async def test_a_login_it_can_drive_never_escalates(browser):
    decider = _SignsIn()
    storage, reason, _detail = await login_gate(
        browser,
        _spec("/clean/login"),
        BASE,
        clients=_clients(decider),
    )
    assert reason is None
    assert storage.get("user_a")
    assert decider.calls == 0


async def test_the_gate_records_the_deterministic_path(browser):
    """84 seconds before the first frame, and no stored evidence of why.

    The gate already knew whether it drove the login itself or handed over,
    and how many steps that took -- it said so in the live feed and then
    threw it away. Measuring is the whole point: caching a session that is
    slow for an avoidable reason would paper over the reason.
    """
    notes: dict = {}
    _storage, reason, detail = await login_gate(
        browser, _spec("/clean/login"), BASE, notes=notes,
    )
    assert reason is None, detail
    gate = notes["gate"]
    assert gate["total_ms"] >= 0
    assert len(gate["actors"]) == 1
    one = gate["actors"][0]
    assert one["actor"] == "user_a"
    assert one["path"] == "deterministic"
    assert one["steps"] == 0
    # Navigation is timed apart from sign-in: a slow login page and a slow
    # auth call are different problems with different fixes.
    assert one["navigate_ms"] >= 0
    assert one["ms"] >= one["navigate_ms"]


async def test_the_gate_records_an_escalation_and_its_step_count(browser):
    notes: dict = {}
    _storage, reason, detail = await login_gate(
        browser,
        _spec("/stepped/login"),
        BASE,
        clients=_clients(_SignsIn()),
        notes=notes,
    )
    assert reason is None, detail
    one = notes["gate"]["actors"][0]
    assert one["path"] == "agent"
    # The number the feed used to state in prose and never keep.
    assert one["steps"] >= 1


async def test_notes_are_optional_so_every_existing_caller_is_unchanged(
    browser,
):
    _storage, reason, _detail = await login_gate(
        browser, _spec("/clean/login"), BASE,
    )
    assert reason is None
