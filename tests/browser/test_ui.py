import json
import shutil
import socket
import threading
import time
import urllib.request
from pathlib import Path

import pytest
import store  # noqa: E402
import uvicorn
from playwright.sync_api import sync_playwright

HOST = "127.0.0.1"
ROOT = Path(__file__).resolve().parents[2]
ASIDE_NAME = "_zz_ui_apps_aside"


def _free_port() -> int:
    """Never 8765.

    These tests used to bind the lab's own port, so running them while the
    lab was up failed on a port clash that had nothing to do with the code
    under test -- and the operator has every reason to have the lab open.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((HOST, 0))
        return int(sock.getsockname()[1])


SCRIPT = (
    (0, "plan", {"brief": "1. CLICK Edit\n2. TYPE_TEXT into Quantity"}),
    (0, "gate", {"step": "navigate", "detail": "/clean/login"}),
    (0, "gate", {"step": "signed_in", "detail": "as user_a"}),
    (1, "observe", {
        "url": "http://127.0.0.1:8767/clean/orders",
        "marker": "orders",
        "action_count": 47,
        "place": {
            "now": {"path": "/clean/orders", "title": "Orders",
                    "url": "http://127.0.0.1:8767/clean/orders"},
            "started": "/clean/login",
            "trail": [{"tick": 1, "path": "/clean/orders", "how": "acted"}],
            "since_move": 8,
        },
    }),
    (1, "adjudicate", {
        "verdict": "NOT_YET",
        "tier": 1,
        "milestone": "m1",
        "detail": "",
    }),
    (1, "decide", {
        "operation": "CLICK",
        "target": "Save",
        "confidence": 0.82,
        "latency_ms": 410,
    }),
    (1, "act", {
        "effect": "changed",
        "reason": "",
        "rung": 2,
        "action_key": "textbox:quantity",
        "value": "42",
        "source": "slm",
    }),
    (1, "reduce", {
        "effect": "changed",
        "working_memory": 6,
        "dead_controls": 1,
    }),
    (2, "adjudicate", {
        "verdict": "MET",
        "tier": 2,
        "milestone": "m1",
        "detail": "row appeared",
        "route": "prepare",
    }),
)

# Appended only where the feed must show a replan row: the real node emits
# this shape when planner.replan is missing (AttributeError).
SCRIPT_WITH_REPLAN = SCRIPT + (
    (2, "replan", {
        "mode": "first_look",
        "signal": "",
        "hints": [],
        "failed": "AttributeError",
    }),
)

# A first look that rewrites the hint and doubts the milestone just judged.
# `judged` is the rail's index; the page has no synthetic-event hook.
SCRIPT_SUCCESSFUL_REPLAN = SCRIPT + (
    (2, "replan", {
        "mode": "first_look",
        "signal": "",
        "hints": [{
            "index": 0,
            "text": "open the planner first",
            "why": "the landing page is the dashboard",
        }],
        "doubt": "asks whether the order already existed",
        "judged": 0,
    }),
)

WEAK = (
    (1, "adjudicate", {
        "verdict": "MET", "tier": 1, "milestone": "m1",
        "detail": "text 'Save' visible count 1",
        "unproven": True, "route": "prepare",
    }),
    (2, "adjudicate", {
        "verdict": "MET", "tier": 1, "milestone": "m2",
        "detail": "text 'Approve' visible count 1",
        "unproven": True, "route": "end",
        "stop_reason": "scenario_complete",
    }),
)

STUCK = (
    (1, "observe", {"url": "http://127.0.0.1:8767/x", "action_count": 3}),
    (1, "adjudicate", {
        "verdict": "NOT_YET",
        "tier": 1,
        "milestone": "m1",
        "route": "end",
        "stop_reason": "navigator_stuck",
        "cause": "3 actions in a row changed nothing",
    }),
)


def _emit_all(emit, script) -> None:
    for index, (tick, node, payload) in enumerate(script):
        emit({
            "run_id": "stub",
            "tick": tick,
            "node": node,
            "payload": payload,
            "totals": {
                "jev_calls": index,
                "slm_calls": 1,
                "tokens": 120 * index,
                "text_bytes": 900 * index,
            },
            "ts": "2026-09-29T00:00:00+00:00",
        })


_DONE = {
    "stop_reason": "scenario_complete",
    "verdicts": [],
    "events": [],
    "totals": {},
}


async def _stub(spec, browser, clients, emit, frames=None):
    _emit_all(emit, SCRIPT)
    return _DONE


async def _stub_with_replan(spec, browser, clients, emit, frames=None):
    _emit_all(emit, SCRIPT_WITH_REPLAN)
    return _DONE


async def _stub_with_successful_replan(spec, browser, clients, emit, frames=None):
    _emit_all(emit, SCRIPT_SUCCESSFUL_REPLAN)
    return _DONE


async def _stub_stuck(spec, browser, clients, emit, frames=None):
    _emit_all(emit, STUCK)
    return _DONE


async def _stub_weak(spec, browser, clients, emit, frames=None):
    _emit_all(emit, WEAK)
    return _DONE


def _wait_until_listening(port: int) -> None:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((HOST, port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"lab did not listen on {HOST}:{port}")


def _aside() -> Path:
    return ROOT / ASIDE_NAME


def _restore_parked() -> None:
    """Put the operator's app files back, discarding whatever a test wrote.

    This suite saves real apps (`_author` fills #app-name / #save-app
    against the real store, not a private root), so the operator's
    aurora-dev.json sits in the same apps/ directory a save could land
    in or clobber. Parking it aside for the test's lifetime and wiping
    anything left in apps/ before restoring is what makes "leave apps/
    exactly as it was" true even for a save that landed under an
    unexpected name.
    """
    aside = _aside()
    if not aside.is_dir():
        return
    apps_dir = ROOT / "apps"
    apps_dir.mkdir(exist_ok=True)
    for leftover in apps_dir.glob("*.json"):
        leftover.unlink()
    for src in sorted(aside.glob("*.json")):
        shutil.move(str(src), str(apps_dir / src.name))
    try:
        aside.rmdir()
    except OSError:
        pass


def _park_apps() -> None:
    _restore_parked()
    apps_dir = ROOT / "apps"
    apps_dir.mkdir(exist_ok=True)
    aside = _aside()
    aside.mkdir(exist_ok=True)
    for src in sorted(apps_dir.glob("*.json")):
        dest = aside / src.name
        if dest.exists():
            raise RuntimeError(f"aside already holds {src.name}")
        shutil.move(str(src), str(dest))


def _serve(runner):
    import app as lab

    _park_apps()
    try:
        port = _free_port()
        application = lab.create_app(runner, "http://127.0.0.1:8767")
        server = uvicorn.Server(uvicorn.Config(
            application,
            host=HOST,
            port=port,
            log_level="error",
            ws="websockets-sansio",
        ))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            _wait_until_listening(port)
            yield f"http://{HOST}:{port}/"
        finally:
            server.should_exit = True
            thread.join(timeout=5)
    finally:
        _restore_parked()


@pytest.fixture
def lab_server():
    yield from _serve(_stub)


@pytest.fixture
def replan_lab_server():
    yield from _serve(_stub_with_replan)


@pytest.fixture
def plan_panel_lab_server():
    yield from _serve(_stub_with_successful_replan)


@pytest.fixture
def stuck_server():
    yield from _serve(_stub_stuck)


@pytest.fixture
def weak_server():
    yield from _serve(_stub_weak)


@pytest.fixture
def real_apps_file_guard():
    """Fail if the operator's real apps/aurora-dev.json changed shape.

    Requested ahead of lab_server (and with no dependency on it), this
    sets up first and tears down last -- its post-yield check runs
    after lab_server's own teardown (including the park/restore) has
    already put the real files back. A save that lands on the
    operator's app name, under this name or a mangled one, must never
    be visible here: either it never reached the real file, or
    teardown undid it.
    """
    target = ROOT / "apps" / "aurora-dev.json"
    before = target.read_bytes() if target.exists() else None
    yield target
    after = target.read_bytes() if target.exists() else None
    assert after == before, (
        "apps/aurora-dev.json changed during the suite -- the "
        "operator's real app file was not protected"
    )


def test_a_save_under_the_operators_app_name_cannot_reach_the_real_file(
    real_apps_file_guard, lab_server,
):
    """The worst case this suite must survive: a save, by bug or by
    race, lands under the operator's own app name ("aurora-dev").
    """
    body = json.dumps(
        {"name": "aurora-dev", "app_url": "http://clobbered.invalid"},
    ).encode("utf-8")
    request = urllib.request.Request(
        lab_server + "apps/aurora-dev",
        data=body,
        method="PUT",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        assert response.status == 200
    # real_apps_file_guard's teardown, which runs after lab_server's
    # restore, is what actually proves the real file came back clean.


MILESTONES = [
    {
        "id": "m1",
        "description": "the order exists",
        "hint": "the order exists",
        "assertion": {"kind": "typed_visible"},
        "before": [],
    },
    {
        "id": "m2",
        "description": "the total is shown",
        "hint": "the total is shown",
        "assertion": {"kind": "text_visible", "text": "Total"},
        "before": [],
    },
]


@pytest.fixture
def drop_zz_ui_env():
    """`_author` saves zz-ui-env; the file must not outlive the test."""
    yield
    saved = (
        Path(__file__).resolve().parents[2]
        / "apps"
        / "zz-ui-env.json"
    )
    saved.unlink(missing_ok=True)


def _author(page) -> None:
    """Fill the form the way an operator would.

    Run copies app details from the named app and rejects a name
    that is not on disk, so the app is saved before the milestones.
    The lab lands on test cases once an app exists. Run is a drill-down,
    so New test case is what opens the form.
    """
    # listApps shows a view after load. Wait, or that call hides the
    # form while it is being filled.
    page.wait_for_function(
        "function () {"
        " var cases = document.getElementById('view-testcases');"
        " var config = document.getElementById('view-appconfig');"
        " if (cases && cases.hidden === false) return true;"
        " if (config && config.hidden === false) return true;"
        " return false; }",
        timeout=10000,
    )
    page.locator("#open-appconfig").click()
    page.locator("#app-name").fill("zz-ui-env")
    page.locator("[name=app_url]").fill("http://127.0.0.1:8767")
    page.locator("#save-app").click()
    page.wait_for_function(
        "function () { return document.querySelector("
        "'[id=appconfig-status]').textContent"
        ".indexOf('saved') >= 0; }",
        timeout=10000,
    )
    page.locator('[data-view-button="testcases"]').click()
    page.locator("#new-testcase").click()
    page.locator("#view-run").wait_for(state="visible", timeout=10000)
    for one in MILESTONES:
        page.locator("#add-milestone").click()
        row = page.locator(".step").last
        row.locator(".step-said").fill(one["description"])
        row.locator(".step-kind").select_option(one["assertion"]["kind"])
        text = one["assertion"].get("text")
        if text:
            row.locator(".step-text").fill(text)


def _confirm_run(page) -> None:
    """Run asks for a sign-in before it posts."""
    page.locator("#signin").wait_for(state="visible", timeout=10000)
    page.locator("#signin-go").click()


def test_the_pane_shows_where_the_run_is(lab_server, drop_zz_ui_env):
    """One stage lit, one milestone met, one sentence -- not a log dump."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(lab_server, wait_until="domcontentloaded")
            _author(page)
            page.locator("#run-button").click()
            _confirm_run(page)

            lit = page.locator('[data-stage][data-state="active"]')
            lit.wait_for(timeout=10000)
            assert lit.count() == 1
            assert lit.get_attribute("data-stage") == "adjudicate"

            card = page.locator("#step-card")
            assert "MET" in card.inner_text()
            assert "the order exists" in card.inner_text()

            chip = page.locator('[data-milestone="m1"]')
            assert chip.get_attribute("data-state") == "met"
            waiting = page.locator('[data-milestone="m2"]')
            assert waiting.get_attribute("data-state") == "active"

            # A run whose last event carried no stop_reason used to leave the
            # pane reading "starting" long after it had finished.
            page.wait_for_function(
                "() => document.getElementById('run-status')"
                ".dataset.run !== 'running'",
                timeout=10000,
            )
            assert page.locator("#run-status").inner_text().lower() == "ended"
            assert page.locator("#graph").get_attribute("data-live") == "no"

            history = page.locator("#history")
            assert history.is_visible()
            assert history.evaluate("el => el.open") is False
            assert page.locator("#feed > li").count() >= 2
        finally:
            browser.close()


def test_the_router_lights_the_edge_it_took(replan_lab_server, drop_zz_ui_env):
    """Adjudicate is a branch, and which way it went is its whole job."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(replan_lab_server, wait_until="load")
            _author(page)
            page.locator("#run-button").click()
            _confirm_run(page)

            # Asserted here rather than at load: the graph shares the left
            # column with the form and starts folded away, and wires are
            # measured from laid-out boxes, so a hidden pane draws none.
            # Starting the run is what puts the graph on screen.
            drawn = page.locator('#wires [data-edge]')
            assert drawn.count() >= 8
            for wanted in (
                "reduce-observe", "replan-prepare",
                "replan-end", "replan-decide", "start-prepare",
            ):
                assert page.locator(
                    '#wires [data-edge="' + wanted + '"]',
                ).count() == 1

            taken = page.locator('#wires [data-edge][data-taken="yes"]')
            taken.wait_for(timeout=10000)
            # The last verdict was MET with route "prepare": the next-milestone
            # edge, not the forward one to Decide.
            assert taken.get_attribute("data-edge") == "replan-prepare"

            page.locator("#history").evaluate(
                "function (el) { el.open = true; }",
            )
            page.wait_for_function(
                "function () {"
                " return document.getElementById('feed').innerText"
                ".indexOf('REPLAN') >= 0; }",
                timeout=10000,
            )
            feed = page.locator("#feed").inner_text()
            assert "REPLAN" in feed
            assert "first_look" in feed
            card = page.locator("#step-card").inner_text()
            assert "did not answer" in card
        finally:
            browser.close()


def test_a_run_that_gives_up_says_which_budget_ran_out(
    stuck_server, drop_zz_ui_env,
):
    """"navigator_stuck" alone left the operator guessing after four steps."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(stuck_server, wait_until="load")
            _author(page)
            page.locator("#run-button").click()
            _confirm_run(page)
            card = page.locator("#step-card")
            page.wait_for_function(
                "() => document.getElementById('step-card')"
                ".dataset.tone === 'bad'",
                timeout=10000,
            )
            said = card.inner_text()
            assert "stopped making progress" in said
            assert "3 actions in a row changed nothing" in said
            stop = page.locator('#wires [data-edge="replan-end"]')
            assert stop.get_attribute("data-taken") == "yes"
        finally:
            browser.close()


def test_the_pane_counts_what_the_run_is_spending(
    lab_server, drop_zz_ui_env,
):
    """Jev calls, text-model calls and tokens, live rather than at the end."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(lab_server, wait_until="load")
            _author(page)
            page.locator("#run-button").click()
            _confirm_run(page)
            cost = page.locator("#cost")
            cost.wait_for(timeout=10000)
            last = str(len(SCRIPT) - 1)
            page.wait_for_function(
                "() => document.getElementById('cost')"
                ".textContent.indexOf('jev " + last + "') >= 0",
                timeout=10000,
            )
            said = cost.inner_text()
            assert "slm 1" in said
            assert "tok" in said
        finally:
            browser.close()


def test_a_saved_scenario_reloads_into_the_form(lab_server):
    """The page loads with a goal field and without the old sign-in input.

    Opening a saved case through a list is a later task.
    """
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(lab_server, wait_until="load")
            assert page.locator("[name=goal]").count() == 1
            assert page.locator("#user-a-password").count() == 0
        finally:
            browser.close()


def test_the_pane_says_where_the_run_is(lab_server, drop_zz_ui_env):
    """"Impossible to tell where the previous one left off" was literal."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(lab_server, wait_until="load")
            _author(page)
            page.locator("#run-button").click()
            _confirm_run(page)
            page.locator("#history").click()
            page.wait_for_function(
                "() => document.getElementById('feed')"
                ".textContent.indexOf('/clean/orders') >= 0",
                timeout=10000,
            )
            said = page.locator("#feed").inner_text()
            assert "8 ticks here" in said
        finally:
            browser.close()


def test_the_route_plan_is_visible(lab_server, drop_zz_ui_env):
    """Generated at run start, handed to every node, shown nowhere."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(lab_server, wait_until="load")
            assert page.locator("#plan").is_visible() is False
            _author(page)
            page.locator("#run-button").click()
            _confirm_run(page)
            plan = page.locator("#plan")
            plan.wait_for(state="visible", timeout=10000)
            plan.click()
            assert "TYPE_TEXT into Quantity" in plan.inner_text()
        finally:
            browser.close()


def test_the_typed_value_is_in_the_sentence(lab_server, drop_zz_ui_env):
    """For an editing scenario the value IS what the milestone tests."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(lab_server, wait_until="load")
            _author(page)
            page.locator("#run-button").click()
            _confirm_run(page)
            page.locator("#history").click()
            feed = page.locator("#feed")
            page.wait_for_function(
                "() => document.getElementById('feed')"
                ".textContent.indexOf('wrote') >= 0",
                timeout=10000,
            )
            said = feed.inner_text()
            assert '"42"' in said
            assert "slm" in said
        finally:
            browser.close()


def test_unproven_passes_are_never_called_complete(
    weak_server, drop_zz_ui_env,
):
    """Every milestone MET, none of them earned.

    "scenario_complete" over a run that proved nothing is the single most
    misleading thing this pane can say, so it does not say it.
    """
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(weak_server, wait_until="load")
            _author(page)
            page.locator("#run-button").click()
            _confirm_run(page)
            page.wait_for_function(
                "() => document.getElementById('run-status')"
                ".dataset.run === 'stopped'",
                timeout=10000,
            )
            said = page.locator("#run-status").inner_text().lower()
            assert "unproven" in said
            assert "complete" not in said
            card = page.locator("#step-card").inner_text()
            assert "without the agent changing anything" in card
            for ident in ("m1", "m2"):
                chip = page.locator('[data-milestone="' + ident + '"]')
                assert chip.get_attribute("data-state") == "unproven"
        finally:
            browser.close()


def test_lockup_and_run_button_follow_the_theme(lab_server):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.emulate_media(color_scheme="light")
            page.goto(lab_server, wait_until="domcontentloaded")
            lockup = page.locator("[data-lockup]:visible")
            src = lockup.get_attribute("src") or ""
            assert src.endswith("lockup.svg")
            # The lab no longer opens on Run. Wait for that landing, then
            # open a new test case so the button can be measured.
            page.wait_for_function(
                "function () {"
                " var cases = document.getElementById('view-testcases');"
                " var config = document.getElementById('view-appconfig');"
                " if (cases && cases.hidden === false) return true;"
                " if (config && config.hidden === false) return true;"
                " return false; }",
                timeout=10000,
            )
            page.locator('[data-view-button="testcases"]').click()
            page.locator("#new-testcase").click()
            button = page.locator("#run-button")
            button.wait_for(state="visible", timeout=10000)
            assert button.is_visible()
            color = button.evaluate(
                "el => getComputedStyle(el).backgroundColor",
            )
            assert color == "rgb(31, 79, 122)"
            page.evaluate(
                "document.documentElement.setAttribute('data-theme', 'dark')",
            )
            dark = page.locator("[data-lockup]:visible").get_attribute("src")
            assert (dark or "").endswith("lockup-invert.svg")
        finally:
            browser.close()


def _author_milestone(page, said, hint):
    """Through the real UI: an app, then a test case, then one milestone."""
    page.locator("#app-name").fill("zz-hint-app")
    page.locator("[name=app_url]").fill("http://127.0.0.1:8767")
    page.locator("#save-app").click()
    page.wait_for_function(
        "function () { return document.querySelector("
        "'[id=appconfig-status]').textContent.indexOf('saved') >= 0; }",
        timeout=10000,
    )
    page.locator('[data-view-button="testcases"]').click()
    page.locator("#new-testcase").click()
    page.locator("#add-milestone").click()
    row = page.locator(".step").last
    row.locator(".step-said").fill(said)
    if hint is not None:
        row.locator(".step-hint").fill(hint)
    row.locator(".step-kind").select_option("infer")
    row.locator(".step-text").fill("is a division committed?")
    page.locator("[name=goal]").fill("commit a division")
    page.locator("#config-name").fill("zz-hint-case")
    page.locator("#save-config").click()


def _saved_case() -> dict:
    import json

    path = store.ROOT / "configs" / "zz-hint-case.json"
    for _ in range(50):
        if path.is_file():
            return json.loads(path.read_text("utf-8"))
        time.sleep(0.1)
    raise AssertionError("the scenario was never written")


def _forget_hint_fixtures() -> None:
    (store.ROOT / "configs" / "zz-hint-case.json").unlink(missing_ok=True)
    (store.ROOT / "apps" / "zz-hint-app.json").unlink(missing_ok=True)


def test_a_hint_survives_a_save(lab_server):
    """The row editor reused the description as the hint -- `hint: said` --
    so guidance authored in a scenario file was destroyed the moment anyone
    saved through the page. And the agent's instructions then depended on
    how you launched it: Run builds the spec from the form, a tag run loads
    the file. The same scenario, two different briefs.
    """
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(lab_server, wait_until="load")
            _author_milestone(
                page,
                "a division is committed",
                "commit a division in the Consensus Workbench; scroll the "
                "panel if the control is not in view",
            )
            found = _saved_case()["milestones"][0]
            assert found["description"] == "a division is committed"
            assert "Consensus Workbench" in found["hint"]
            assert "scroll" in found["hint"]
            assert found["hint"] != found["description"]
        finally:
            browser.close()
            _forget_hint_fixtures()


def test_an_unwritten_hint_falls_back_to_the_description(lab_server):
    """A restatement of the outcome guides nothing, but it beats an empty
    hint and it keeps every scenario authored before this field valid."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(lab_server, wait_until="load")
            _author_milestone(page, "a division is committed", None)
            found = _saved_case()["milestones"][0]
            assert found["hint"] == "a division is committed"
        finally:
            browser.close()
            _forget_hint_fixtures()


def test_the_left_pane_switches_between_the_form_and_the_graph(
    lab_server, drop_zz_ui_env,
):
    """The two things worth watching while a run goes are the graph and the
    screencast, and they used to be stacked in the same column. The form,
    which nobody reads once a run has started, had the other column.

    Starting a run now hands the left column to the graph. Switching back to
    the form must not cost the wires, which are measured from laid-out
    boxes and so come out empty if they are drawn while the pane is hidden.
    """
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(lab_server, wait_until="load")
            _author(page)
            assert page.locator("#pane-setup").is_visible()
            assert page.locator("#pane-agent").is_hidden()

            page.locator("#run-button").click()
            _confirm_run(page)
            assert page.locator("#pane-agent").is_visible()
            assert page.locator("#pane-setup").is_hidden()

            lit = page.locator('[data-edge][data-taken="yes"]')
            lit.wait_for(timeout=10000)
            took = lit.get_attribute("data-edge")

            page.locator('[data-run-pane="setup"]').click()
            assert page.locator("#pane-setup").is_visible()
            assert page.locator("#pane-agent").is_hidden()

            page.locator('[data-run-pane="agent"]').click()
            assert page.locator("#pane-agent").is_visible()
            # Redrawn against real boxes, and still showing which way the
            # router went -- a fresh draw marks every edge untaken.
            assert page.locator("#wires > g").count() == 12
            assert page.locator(
                '[data-edge][data-taken="yes"]',
            ).get_attribute("data-edge") == took
        finally:
            browser.close()


def _boxes(page, names):
    return page.evaluate(
        """(names) => {
          var out = {};
          names.forEach(function (n) {
            var e = document.getElementById(n);
            var r = e.getBoundingClientRect();
            out[n] = {x: r.left, y: r.top, w: r.width, h: r.height};
          });
          return out; }""",
        names,
    )


def _overlap(a, b):
    dx = min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"])
    dy = min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"])
    return dx > 1 and dy > 1


def test_the_form_column_does_not_overhang_the_screencast(
    lab_server, drop_zz_ui_env,
):
    """Measured: the milestone rows have a min-content width of 310, so the
    form came out 344 wide inside a 300px track and hung 44px over the
    screencast -- the two panes drawn on top of each other.

    A grid track is a promise. The form and the graph have genuinely
    different natural widths, so the track follows whichever is showing.
    """
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(lab_server, wait_until="load")
            _author(page)
            seen = _boxes(page, ["pane-setup", "pane-live", "pane-detail"])
            assert not _overlap(seen["pane-setup"], seen["pane-live"])
            assert not _overlap(seen["pane-setup"], seen["pane-detail"])
            # The form fits the track rather than spilling out of it.
            column = page.evaluate(
                "() => document.querySelector('.left-column')"
                ".getBoundingClientRect().width",
            )
            assert seen["pane-setup"]["w"] <= column + 1
        finally:
            browser.close()


def test_the_screencast_fills_its_pane_before_the_first_frame(
    lab_server, drop_zz_ui_env,
):
    """A canvas with no frame yet has its intrinsic 300x150. Sized with
    width:auto that rendered as a 300px grey box adrift in a 1084px pane --
    which is the state every real run opens in and sits in while Chromium
    starts. It must fill the width from the first paint, at the capture's
    aspect, so the pane does not jump height when a frame lands.
    """
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(lab_server, wait_until="load")
            _author(page)
            page.locator("#run-button").click()
            _confirm_run(page)
            seen = _boxes(page, ["pane-live", "screencast"])
            unused = seen["pane-live"]["w"] - seen["screencast"]["w"]
            assert unused < 40, f"screencast leaves {unused:.0f}px unused"
            before = seen["screencast"]["h"]

            page.evaluate(
                "() => { var c = document.getElementById('screencast');"
                " c.width = 1280; c.height = 800;"
                " c.getContext('2d').fillRect(0, 0, 1280, 800); }",
            )
            after = _boxes(page, ["screencast"])["screencast"]["h"]
            # Same declared aspect, so the first frame must not resize it.
            assert abs(after - before) < 2, (before, after)
        finally:
            browser.close()
