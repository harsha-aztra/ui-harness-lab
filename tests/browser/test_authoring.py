"""An operator writes a scenario without knowing the candidate's DOM.

Bindings asked for the opposite: a JSON map keyed by the field's accessible
LABEL. To write one you have to already know what the app calls its fields,
which is the one thing a harness pointed at an unseen app cannot assume --
and then the milestone had to hardcode the same value a second time.

So the text model writes the value, which is what it was always for. The
scenario says what it wants in a sentence, and the milestone asserts on
what was actually typed rather than on a number copied into two places.
"""

import pytest
from playwright.async_api import async_playwright
from runner import act, adjudicate_structural, observe

# Imported for its side effect: pytestmark below activates it by name.
from tests.browser.test_slow import corpus_server  # noqa: F401

pytestmark = pytest.mark.usefixtures("corpus_server")

BASE = "http://127.0.0.1:8767"


class _Text:
    def __init__(self, answer="137") -> None:
        self.answer = answer
        self.prompts: list[str] = []

    def complete(self, _system, user):
        self.prompts.append(user)
        return self.answer


@pytest.fixture
async def page():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            opened = await browser.new_page()
            await opened.goto(BASE + "/grid/")
            yield opened
        finally:
            await browser.close()


async def _fill_action(page):
    cdp = await page.context.new_cdp_session(page)
    try:
        snapshot = await observe(page, cdp)
    finally:
        await cdp.detach()
    for action in snapshot["actions"]:
        if action.get("kind") == "fill":
            return snapshot, action
    raise AssertionError("no fill action in the snapshot")


async def _type(page, live, text, bindings=None):
    snapshot, action = await _fill_action(page)
    return await act(
        page,
        snapshot,
        {"operation": "TYPE_TEXT", "target": action["id"]},
        bindings or {},
        text,
        live,
    )


async def test_the_scenario_says_what_it_wants_in_a_sentence(page):
    """No label to look up, no map to author."""
    text = _Text()
    live = {"test_data": "Set the quantity to 137, which must differ from"
                         " what is already there."}
    await _type(page, live, text)
    assert await page.locator("input").input_value() == "137"
    assert "Set the quantity to 137" in text.prompts[0]


async def test_the_model_is_told_what_the_field_already_holds(page):
    """An edit that reproduces the current value has edited nothing.

    The model used to see the field's name and the page text, never the
    value it was replacing, so it had no way to know it had to differ.
    """
    text = _Text()
    await _type(page, {}, text)
    assert "42" in text.prompts[0]
    assert "differ" in text.prompts[0].lower()


async def test_what_was_typed_is_what_the_milestone_checks(page):
    """`typed_visible` closes the loop the operator had to close by hand.

    Without it the value lives in two places -- the thing that types it and
    the thing that checks it -- and they drift the moment the model picks
    something else.
    """
    live = {"typed": []}
    before = await adjudicate_structural(
        page, {"kind": "typed_visible"}, {}, live["typed"],
    )
    assert before["verdict"] == "NOT_YET"
    assert "nothing typed yet" in before["detail"]

    await _type(page, live, _Text("137"))
    assert live["typed"] == ["137"]

    after = await adjudicate_structural(
        page, {"kind": "typed_visible"}, {}, live["typed"],
    )
    assert after["verdict"] == "MET"
    assert "137" in after["detail"]
    # Still sitting in the input, which no text-based check can see.
    assert "field" in after["detail"]


async def test_typed_visible_fails_when_the_value_is_gone(page):
    live = {"typed": []}
    await _type(page, live, _Text("137"))
    await page.reload()
    verdict = await adjudicate_structural(
        page, {"kind": "typed_visible"}, {}, live["typed"],
    )
    assert verdict["verdict"] == "NOT_YET"


async def test_a_binding_is_still_there_for_the_rare_exact_value(page):
    """Demoted, not removed: some runs must type one exact string."""
    text = _Text("the model would have said this")
    await _type(page, {}, text, bindings={"*": "999"})
    assert await page.locator("input").input_value() == "999"
    assert text.prompts == []
