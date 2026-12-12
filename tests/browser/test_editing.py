"""TYPE_TEXT has to actually type.

Reported against a real app: the agent found the edit field and the value
never changed. Two causes, both in the Actor.

A field with no accessible name arrives labelled with its ROLE, because
snapshot.js falls back to `rname` -- so the Actor went looking for a control
NAMED "textbox", found none, and dropped to rung 4. And rung 4 clicked the
element and returned, with no branch for TYPE_TEXT at all. A click on a
field opens the editor and leaves it empty, which is exactly what it looked
like from the outside.
"""

import pytest
from playwright.async_api import async_playwright
from runner import act, observe

# Imported for its side effect: pytestmark below activates it by name.
from tests.browser.test_slow import corpus_server  # noqa: F401

pytestmark = pytest.mark.usefixtures("corpus_server")

BASE = "http://127.0.0.1:8767"


class _Text:
    def complete(self, _system, _user):
        raise AssertionError("a binding was given; the model must not run")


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


async def test_the_unnamed_editor_arrives_labelled_with_its_role(page):
    """The premise. If this changes, the two tests below lose their point."""
    _snapshot, action = await _fill_action(page)
    assert action["role"] == "textbox"
    assert action["label"] == "textbox"


async def test_an_unnamed_field_is_still_typed_into(page):
    snapshot, action = await _fill_action(page)
    outcome = await act(
        page,
        snapshot,
        {"operation": "TYPE_TEXT", "target": action["id"]},
        {"*": "137"},
        _Text(),
    )
    assert await page.locator("input").input_value() == "137"
    assert outcome["value"] == "137"
    assert outcome["effect"] != "no_effect"
    # Resolved by role and geometry rather than blind-clicked.
    assert outcome["rung"] < 4


async def test_rung_four_types_instead_of_only_clicking(page):
    """When the control cannot be located at all, type where it is."""
    snapshot, action = await _fill_action(page)
    stranded = dict(action)
    stranded["label"] = "A Name This Page Does Not Have"
    snapshot = dict(snapshot)
    snapshot["actions"] = [stranded]
    outcome = await act(
        page,
        snapshot,
        {"operation": "TYPE_TEXT", "target": stranded["id"]},
        {"*": "137"},
        _Text(),
    )
    assert outcome["rung"] == 4
    assert await page.locator("input").input_value() == "137"


async def test_typing_replaces_what_was_there(page):
    """The field starts at 42. A quantity edit is a replacement, not a suffix."""
    snapshot, action = await _fill_action(page)
    assert await page.locator("input").input_value() == "42"
    await act(
        page,
        snapshot,
        {"operation": "TYPE_TEXT", "target": action["id"]},
        {"*": "137"},
        _Text(),
    )
    assert await page.locator("input").input_value() == "137"


async def _actions_for(page, label_part):
    cdp = await page.context.new_cdp_session(page)
    try:
        snapshot = await observe(page, cdp)
    finally:
        await cdp.detach()
    return [one for one in snapshot["actions"]
            if label_part in str(one.get("label") or "")]


async def test_an_open_editor_says_so_and_drops_its_open_twin(page):
    """Measured: 17 ticks, a fillable field offered on every one, TYPE_TEXT
    chosen zero times, CLICK twelve.

    Every editable field was advertised twice -- once to type into and once
    as "Open <label>" -- and nothing in the snapshot said the editor was
    already open. So "open it first" stayed a reasonable pick on every tick,
    for ever. Focus is the missing signal, and the twin is the decoy.
    """
    fills = await _actions_for(page, "")
    target = next(one for one in fills if one.get("kind") == "fill")
    label = target["label"]

    # Before: offered both ways, and nothing is focused.
    both = await _actions_for(page, label)
    assert {one["kind"] for one in both} == {"fill", "click"}
    assert any(str(one.get("label")).startswith("Open ") for one in both)
    assert not any(one.get("focused") for one in both)

    await page.mouse.click(
        target["rect"]["x"] + target["rect"]["w"] / 2,
        target["rect"]["y"] + target["rect"]["h"] / 2,
    )

    after = await _actions_for(page, label)
    typing = [one for one in after if one.get("kind") == "fill"]
    assert typing, "the field must still be offered to type into"
    assert typing[0].get("focused") is True
    # The decoy is gone, so "open it again" is no longer on the menu.
    assert not any(str(one.get("label")).startswith("Open ")
                   for one in after)


async def test_focus_is_absent_rather_than_false_when_nothing_is_focused(
    page,
):
    """It rides in the marker via `semantics`, so a false on every one of
    500 actions would be payload for no information."""
    everything = await _actions_for(page, "")
    assert all("focused" not in one for one in everything)


async def test_a_control_in_a_row_carries_that_row_as_context(page):
    """A grid sends one action per editable cell, and a cell with no
    accessible name is labelled with its ROLE -- so fifty rows arrive as
    fifty actions all called "textbox", told apart only by a pixel rect.

    The row's data is in the page text and the control is in the action
    list, and nothing joined them. The decider could not know which row it
    was about to edit.
    """
    cdp = await page.context.new_cdp_session(page)
    try:
        snapshot = await observe(page, cdp)
    finally:
        await cdp.detach()
    fills = [one for one in snapshot["actions"] if one.get("kind") == "fill"]
    assert fills, "the corpus grid has an editable cell"
    # The label is still the role fallback -- that is the point.
    assert fills[0]["label"] == "textbox"
    # ...and the row now says which one it is.
    assert fills[0]["context"] == "Widget A"


async def test_a_control_outside_a_row_carries_no_context(page):
    """Save sits outside the table. An empty context field on every action
    on every page is payload for no information."""
    cdp = await page.context.new_cdp_session(page)
    try:
        snapshot = await observe(page, cdp)
    finally:
        await cdp.detach()
    save = [one for one in snapshot["actions"]
            if one.get("label") == "Save"]
    assert save, "the corpus grid has a Save button"
    assert "context" not in save[0]


@pytest.fixture
async def cards():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            opened = await browser.new_page()
            await opened.goto(BASE + "/cards/")
            yield opened
        finally:
            await browser.close()


async def _snapshot_of(page):
    cdp = await page.context.new_cdp_session(page)
    try:
        return await observe(page, cdp)
    finally:
        await cdp.detach()


async def test_context_is_not_limited_to_table_markup(cards):
    """A React app ships divs, not tables. Walking up to tr/li covers the
    one shape real apps have mostly stopped using -- these two editors have
    no accessible name and no row element between them and the page."""
    snapshot = await _snapshot_of(cards)
    fills = [one for one in snapshot["actions"] if one.get("kind") == "fill"]
    assert len(fills) == 2
    said = sorted(one.get("context", "") for one in fills)
    assert said == ["Widget A EU-WEST", "Widget B US-EAST"]


async def test_context_stops_before_it_becomes_the_whole_page(cards):
    """Commit sits directly under the body. The nearest ancestor carrying
    text is the whole document, which tells the decider nothing it does not
    already have in page.text."""
    snapshot = await _snapshot_of(cards)
    commit = [one for one in snapshot["actions"]
              if one.get("label") == "Commit"]
    assert commit, "the cards page has a Commit button"
    assert commit[0].get("context", "") == ""


@pytest.fixture
async def selected():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            opened = await browser.new_page()
            await opened.goto(BASE + "/selected/")
            yield opened
        finally:
            await browser.close()


async def test_which_one_is_active_is_carried(selected):
    """Only aria-checked, -selected and -expanded were read. An app marks
    the live item with aria-current, a toggle with aria-pressed, and a
    Radix/shadcn component with data-state -- so "which region is chosen"
    and "is this Plan or Flex" were invisible, to the decider choosing the
    next action and to the judge deciding whether it worked."""
    snapshot = await _snapshot_of(selected)
    by_label = {one.get("label"): one for one in snapshot["actions"]}

    assert by_label["Planner"].get("current") == "page"
    assert "current" not in by_label["Supply"]

    assert by_label["LONG"].get("pressed") == "true"
    assert by_label["SHORT"].get("pressed") == "false"

    assert by_label["Plan"].get("state") == "active"
    assert by_label["Flex"].get("state") == "inactive"


@pytest.fixture
async def deep():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            opened = await browser.new_page(
                viewport={"width": 1280, "height": 720})
            await opened.goto(BASE + "/deep/")
            yield opened
        finally:
            await browser.close()


async def test_what_is_below_the_fold_is_named_not_just_counted(deep):
    """`below: 1260` is a fact about pixels. The agent was looking for a
    commit control and had no way to know one existed down there -- it was
    discarded before it reached the payload, so no instruction to scroll
    could have told it what scrolling would find."""
    snapshot = await _snapshot_of(deep)
    shown = {one.get("label") for one in snapshot["actions"]}
    assert "Top" in shown
    assert "Commit" not in shown, "still off-screen, still not clickable"

    hidden = snapshot["hidden"]
    assert hidden["count"] == 2
    named = [one["label"] for one in hidden["items"]]
    assert named == ["Commit", "Export"]
    assert all(one["where"] == "below" for one in hidden["items"])


async def test_a_page_that_hides_nothing_says_nothing(cards):
    """An empty block on every snapshot of every short page is payload for
    no information."""
    assert "hidden" not in await _snapshot_of(cards)
