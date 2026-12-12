import pytest
from playwright.async_api import async_playwright
from runner import act, dead_key, observe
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


class _RaisingText:
    def complete(self, *_args, **_kwargs):
        raise AssertionError("text client must not be called")


def _action(snapshot, kind, label):
    for item in snapshot["actions"]:
        if item.get("kind") == kind and item.get("label") == label:
            return item
    raise AssertionError(f"missing {kind} {label}")


async def test_quantity_binding_does_not_call_the_text_client(page, cdp):
    await page.goto("http://127.0.0.1:8767/validation/")
    snapshot = await observe(page, cdp)
    field = _action(snapshot, "fill", "Quantity")
    decision = {"operation": "TYPE_TEXT", "target": field["id"]}
    result = await act(
        page, snapshot, decision, {"quantity": "3"}, _RaisingText(),
    )
    assert result["effect"] == "changed"
    typed = await page.locator("input[name=quantity]").input_value()
    assert typed == "3"


async def test_empty_save_is_rejected(page, cdp):
    await page.goto("http://127.0.0.1:8767/validation/")
    await page.locator("input[name=quantity]").fill("")
    snapshot = await observe(page, cdp)
    save = _action(snapshot, "click", "Save")
    decision = {"operation": "CLICK", "target": save["id"]}
    result = await act(page, snapshot, decision, {}, _RaisingText())
    assert result["effect"] == "rejected"
    assert result["reason"] is not None
    assert "quantity is required" in result["reason"]
    assert result["action_key"] == dead_key(save)


_FAVICON_ON_KEY = """() => {
  window.__favicon = new Promise((resolve) => {
    const fire = () => {
      const img = new Image();
      img.onload = () => resolve("load");
      img.onerror = () => resolve("error");
      img.src = "/favicon.ico?" + Date.now();
    };
    window.addEventListener("keydown", fire, true);
  });
}"""


async def test_press_key_does_not_require_a_target(page, cdp):
    await page.goto("http://127.0.0.1:8767/validation/")
    snapshot = await observe(page, cdp)
    decision = {"operation": "PRESS_KEY", "key": "Escape"}
    result = await act(page, snapshot, decision, {}, _RaisingText())
    assert "target" not in decision
    assert result["reason"] != "missing_target"
    assert result["effect"] in ("changed", "no_effect")


async def test_favicon_404_does_not_reject(page, cdp):
    await page.goto("http://127.0.0.1:8767/validation/")
    await page.evaluate(_FAVICON_ON_KEY)
    snapshot = await observe(page, cdp)
    decision = {"operation": "PRESS_KEY", "key": "Escape"}
    result = await act(page, snapshot, decision, {}, _RaisingText())
    seen = await page.evaluate("() => window.__favicon")
    assert seen == "error"
    assert result["effect"] != "rejected"


async def test_rect_mismatch_returns_rung_3_and_does_not_click(page, cdp):
    await page.goto("http://127.0.0.1:8767/validation/")
    snapshot = await observe(page, cdp)
    save = _action(snapshot, "click", "Save")
    far = {"x": 4000, "y": 4000, "w": 8, "h": 8}
    actions = []
    for item in snapshot["actions"]:
        if item.get("id") == save["id"]:
            actions.append({**item, "rect": far})
        else:
            actions.append(item)
    snapshot = {**snapshot, "actions": actions}
    decision = {"operation": "CLICK", "target": save["id"]}
    result = await act(page, snapshot, decision, {}, _RaisingText())
    assert result["effect"] == "no_effect"
    assert result["reason"] == "rect_mismatch"
    assert result["rung"] == 3
    assert await page.get_by_role("alert").count() == 0


_RECORD_CLICKS = """() => {
  window.__clicks = [];
  document.addEventListener("click", (event) => {
    window.__clicks.push([event.clientX, event.clientY]);
  }, true);
}"""


async def test_select_without_a_name_is_rung_4(page, cdp):
    await page.goto("http://127.0.0.1:8767/validation/")
    snapshot = await observe(page, cdp)
    field = _action(snapshot, "fill", "Quantity")
    rect = field["rect"]
    await page.evaluate(_RECORD_CLICKS)
    choice = {
        "id": "sel-miss",
        "kind": "select",
        "role": "combobox",
        "label": "Not on page → 9",
        "value": "9",
        "rect": rect,
    }
    snapshot = {**snapshot, "actions": [*snapshot["actions"], choice]}
    decision = {"operation": "SELECT", "target": choice["id"]}
    result = await act(page, snapshot, decision, {}, _RaisingText())
    assert result["rung"] == 4
    clicks = await page.evaluate("() => window.__clicks")
    assert clicks
    centre_x = rect["x"] + rect["w"] / 2
    centre_y = rect["y"] + rect["h"] / 2
    last = clicks[-1]
    assert abs(last[0] - centre_x) <= 2
    assert abs(last[1] - centre_y) <= 2


_UNNAMED_SELECT = (
    "<!DOCTYPE html><html><body><select>"
    '<option value=""></option>'
    '<option value="3">3</option>'
    "</select></body></html>"
)


def _select_by_value(snapshot, value):
    for item in snapshot["actions"]:
        if item.get("kind") == "select" and item.get("value") == value:
            return item
    raise AssertionError(f"missing select {value}")


def _name_head(action) -> str:
    label = str(action.get("label") or "")
    if " → " in label:
        return label.split(" → ", 1)[0].strip()
    return label.strip()


async def test_unnamed_select_selects_the_option(page, cdp):
    await page.set_content(_UNNAMED_SELECT)
    snapshot = await observe(page, cdp)
    choice = _select_by_value(snapshot, "3")
    head = _name_head(choice)
    role = choice.get("role") or "combobox"
    if head:
        found = await page.get_by_role(role, name=head).count()
    else:
        found = 0
    before = await page.locator("select").input_value()
    decision = {"operation": "SELECT", "target": choice["id"]}
    result = await act(page, snapshot, decision, {}, _RaisingText())
    assert await page.locator("select").input_value() == "3"
    if found == 0:
        assert result["rung"] == 4
    else:
        assert result["rung"] in (1, 2)
        assert before != "3"
