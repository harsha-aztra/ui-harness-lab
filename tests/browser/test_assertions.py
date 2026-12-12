import pytest
from playwright.async_api import async_playwright
from runner import adjudicate_structural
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


@pytest.mark.asyncio
async def test_structural_verdicts_on_validation(page):
    await page.goto("http://127.0.0.1:8767/validation/")
    password = await adjudicate_structural(page, {"kind": "password_count", "count": 0}, {})
    assert password["verdict"] == "MET" and password["tier"] == 1
    missing = await adjudicate_structural(
        page, {"kind": "all", "of": [
            {"kind": "text_visible", "text": "Widget A"},
            {"kind": "text_visible", "text": "quantity is required"},
        ]}, {},
    )
    assert missing["verdict"] == "NOT_YET"
    await page.locator("input[name=item]").fill("Widget A")
    await page.locator("input[name=quantity]").fill("")
    await page.get_by_role("button", name="Save").click()
    alert = await adjudicate_structural(
        page, {"kind": "text_visible", "text": "quantity is required"}, {},
    )
    assert alert["verdict"] == "MET"
    await page.locator("input[name=quantity]").fill("3")
    await page.get_by_role("button", name="Save").click()
    found = await adjudicate_structural(page, {"kind": "text_visible", "text": "Widget A"}, {})
    assert found["verdict"] == "MET"


@pytest.mark.asyncio
async def test_absent_capture_compare_and_unknown_kind(page):
    await page.goto("http://127.0.0.1:8767/validation/")
    missing = await adjudicate_structural(
        page, {"kind": "text_absent", "text": "not-on-validation"}, {},
    )
    assert missing["verdict"] == "MET"
    save = await adjudicate_structural(
        page, {"kind": "text_absent", "text": "Save"}, {},
    )
    assert save["verdict"] == "NOT_YET"

    captures: dict = {}
    captured = await adjudicate_structural(
        page,
        {"kind": "capture", "name": "save_count", "what": "text", "text": "Save"},
        captures,
    )
    assert captured["verdict"] == "MET"
    assert captures["save_count"] == await page.get_by_text("Save").count()

    same = await adjudicate_structural(
        page,
        {
            "kind": "compare_capture",
            "name": "save_count",
            "op": "eq",
            "value": captures["save_count"],
        },
        captures,
    )
    assert same["verdict"] == "MET"
    differs = await adjudicate_structural(
        page,
        {
            "kind": "compare_capture",
            "name": "save_count",
            "op": "neq",
            "value": captures["save_count"] + 1,
        },
        captures,
    )
    assert differs["verdict"] == "MET"
    with pytest.raises(ValueError):
        await adjudicate_structural(
            page,
            {"kind": "compare_capture", "name": "save_count", "op": "gt", "value": 0},
            captures,
        )
    with pytest.raises(ValueError):
        await adjudicate_structural(page, {"kind": "nope"}, {})
