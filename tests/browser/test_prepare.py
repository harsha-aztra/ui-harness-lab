import pytest
from app import _Frames
from playwright.async_api import async_playwright
from runner import login_gate, prepare
from tests.browser.test_slow import corpus_server

pytestmark = pytest.mark.usefixtures(corpus_server.__name__)

BASE = "http://127.0.0.1:8767"


@pytest.fixture
async def page():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            opened = await browser.new_page()
            yield opened
        finally:
            await browser.close()


class _Decider:
    def __init__(self) -> None:
        self.calls = 0

    def choose(self, *_args, **_kwargs):
        self.calls += 1

    def __call__(self, *_args, **_kwargs):
        self.calls += 1


def _spec(password: str = "password-a") -> dict:
    return {
        "actor": "user_a",
        "actors": {
            "user_a": {
                "email": "user_a@example.test",
                "password": password,
            },
            "user_b": {
                "email": "user_b@example.test",
                "password": "password-b",
            },
        },
        "milestones": [
            {"before": [{"verb": "switch_actor", "actor": "user_b"}]},
        ],
    }


async def test_switch_actor_hides_the_other_users_order(page):
    browser = page.context.browser
    storage, reason, _detail = await login_gate(browser, _spec(), BASE)
    assert reason is None
    context = await browser.new_context(storage_state=storage["user_a"])
    current = await context.new_page()
    await current.goto(BASE + "/clean/orders")
    await current.locator("input[name=item]").fill("Widget A")
    await current.locator("input[name=quantity]").fill("3")
    await current.get_by_role("button", name="Save").click()
    assert await current.get_by_text("Widget A").count() > 0
    holder = {"page": current}
    decider = _Decider()
    await prepare(
        current,
        context,
        {"verb": "switch_actor", "actor": "user_b"},
        storage,
        holder,
        decider,
    )
    assert decider.calls == 0
    seen = holder["page"]
    assert await seen.get_by_text("Widget A").count() == 0


async def test_reload_does_not_call_the_decider(page):
    await page.goto(BASE + "/validation/")
    await page.evaluate("() => { window.__mark = 1 }")
    decider = _Decider()
    holder = {"page": page}
    await prepare(
        page,
        page.context,
        {"verb": "reload"},
        {},
        holder,
        decider,
    )
    assert decider.calls == 0
    assert await page.evaluate("() => window.__mark") is None


async def test_the_gate_is_cast_and_narrated(page):
    """The gate ran blind: its own context, no screencast, no events.

    That is the phase that takes longest and fails most, and the operator
    saw an empty Live pane and a silent trace for all of it.
    """
    frames = _Frames()
    frames.clients = 1
    steps: list[dict] = []
    storage, reason, _detail = await login_gate(
        page.context.browser,
        _spec(),
        BASE,
        frames=frames,
        on_step=lambda step, detail: steps.append(
            {"step": step, "detail": detail},
        ),
    )
    assert reason is None
    assert storage
    assert frames.last is not None
    named = [item["step"] for item in steps]
    assert named[0] == "navigate"
    assert "submit" in named
    assert named[-1] == "signed_in"
    joined = " ".join(item["detail"] for item in steps)
    assert "password-a" not in joined
    assert "user_a@example.test" not in joined


async def test_bad_password_returns_credentials(page):
    spec = {
        "actor": "user_a",
        "actors": {
            "user_a": {
                "email": "user_a@example.test",
                "password": "nope",
            },
        },
        "milestones": [],
    }
    _storage, reason, _detail = await login_gate(page.context.browser, spec, BASE)
    assert reason == "credentials"
