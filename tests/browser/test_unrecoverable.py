"""`unrecoverable` is the one charged in-loop exit, so it needs the contrast pair.

Spec 2026-09-27-f28 §6.4.1: the trigger is a password field that *reappeared*
after an authenticated page, not any password field. A journey that legitimately
starts on a login screen must not be charged, or the parent spec's own login
milestone -- `input[type=password]` count == 0 on the protected path (§4.1) --
can never be evaluated.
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
        return "1. Continue."


class _Adjudicator:
    def choose(self, _payload):
        raise AssertionError("structural checks answer these milestones")


class _Click:
    def __init__(self, label: str) -> None:
        self.label = label
        self.calls = 0

    def choose(self, payload):
        self.calls += 1
        criteria = payload["questions"]["click_target"]["criteria"]
        target = None
        for action_id, label in criteria.items():
            if str(label).strip().lower() == self.label.lower():
                target = action_id
                break
        return {
            "operation": "CLICK",
            "target": target,
            "confidence": 0.9,
            "latency_ms": 1,
            "usage": {"total_tokens": 1},
        }


def _actors():
    return {
        "user_a": {
            "email": "user_a@example.test",
            "password": "password-a",
        },
    }


def _spec(milestones, start_path):
    return {
        "goal": "reach the page",
        "start_path": start_path,
        "actor": "user_a",
        "actors": _actors(),
        "bindings": {},
        "milestones": milestones,
        "ui_md": "",
        "k": 8,
        "text_trim": 6000,
        "max_steps": 6,
        "per_milestone_steps": 4,
        "headed": False,
    }


def _milestone(mid, assertion):
    return {
        "id": mid,
        "description": mid,
        "hint": "",
        "assertion": assertion,
        "before": [],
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


async def test_a_login_path_without_a_form_fails_fast_not_after_30s(browser):
    """The gate used to hardcode the corpus path and then hang.

    Pointed anywhere without a login form it navigated to a 404 and sat for
    Playwright's full 30s default waiting for `input[name=email]`, which reads
    as a hang rather than a misconfiguration.
    """
    import time

    milestone = _milestone(
        "never reached",
        {"kind": "text_visible", "text": "Widget A"},
    )
    spec = _spec([milestone], "/clean/orders")
    spec["login_path"] = "/dead/"
    started = time.monotonic()
    result = await run_journey(
        spec,
        browser,
        _clients(ScriptedDecider(), _Planner()),
        lambda _event: None,
    )
    elapsed = time.monotonic() - started
    assert result["stop_reason"] == "credentials"
    assert elapsed < 20, f"gate took {elapsed:.1f}s; it should fail fast"


async def test_a_federated_button_does_not_win_the_submit(browser):
    """"Continue with Google" matches the submit pattern and comes first.

    Taking `.first` clicked federated login, nothing happened to the password
    form, and the gate blamed the credentials. The submit is now scoped to the
    form that owns the password field.
    """
    milestone = _milestone(
        "signed in",
        {"kind": "text_visible", "text": "Signed in"},
    )
    spec = _spec([milestone], "/federated/login")
    spec["login_path"] = "/federated/login"
    result = await run_journey(
        spec,
        browser,
        _clients(ScriptedDecider(), _Planner()),
        lambda _event: None,
    )
    assert result["stop_reason"] != "credentials"


async def test_the_login_path_comes_from_the_spec(browser):
    """A non-corpus app must be able to say where its login lives."""
    milestone = _milestone(
        "signed in",
        {"kind": "password_count", "count": 0},
    )
    spec = _spec([milestone], "/clean/orders")
    spec["login_path"] = "/clean/login"
    result = await run_journey(
        spec,
        browser,
        _clients(ScriptedDecider(), _Planner()),
        lambda _event: None,
    )
    # Milestones true on arrival, so the run is unproven rather than
    # complete. What matters here is that it is not `unrecoverable`.
    assert result["stop_reason"] == "unproven"


async def test_login_screen_at_start_is_not_charged_unrecoverable(browser):
    """A password field we have never been past is not a lost session."""
    milestone = _milestone(
        "on the sign-in screen",
        {"kind": "text_visible", "text": "Sign in"},
    )
    result = await run_journey(
        _spec([milestone], "/clean/login"),
        browser,
        _clients(ScriptedDecider(), _Planner()),
        lambda _event: None,
    )
    assert result["stop_reason"] != "unrecoverable"
    # Milestones true on arrival, so the run is unproven rather than
    # complete. What matters here is that it is not `unrecoverable`.
    assert result["stop_reason"] == "unproven"


async def test_password_reappearing_after_an_authenticated_page_is_charged(
    browser,
):
    """The charged half of the pair: authenticated, then bounced to login."""
    clicker = _Click("Continue")
    milestone = _milestone(
        "never true",
        {"kind": "text_visible", "text": "Widget A"},
    )
    result = await run_journey(
        _spec([milestone], "/expired/"),
        browser,
        _clients(clicker, _Planner()),
        lambda _event: None,
    )
    assert clicker.calls >= 1
    assert result["stop_reason"] == "unrecoverable"
