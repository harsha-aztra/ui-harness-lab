import pytest
from playwright.async_api import async_playwright
from runner import observe
from tests.browser.test_slow import corpus_server

pytestmark = pytest.mark.usefixtures(corpus_server.__name__)


@pytest.fixture
async def page():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            opened = await browser.new_page()
            yield opened
        finally:
            await browser.close()


@pytest.fixture
async def cdp(page):
    session = await page.context.new_cdp_session(page)
    try:
        yield session
    finally:
        await session.detach()


async def test_open_shadow_button_is_visible_and_closed_is_not(page, cdp):
    await page.goto("http://127.0.0.1:8767/web/open")
    opened = await observe(page, cdp)
    assert any(item["label"] == "New order" for item in opened["actions"])
    assert "marker" in opened
    assert opened["url"].endswith("/web/open")
    await page.goto("http://127.0.0.1:8767/web/closed")
    closed = await observe(page, cdp)
    assert all(item["label"] != "New order" for item in closed["actions"])
