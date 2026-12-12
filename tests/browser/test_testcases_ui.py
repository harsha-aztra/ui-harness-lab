"""The lab opens on the test cases. Run is a drill-down."""

import json
import shutil
import socket
import sys
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import store  # noqa: E402

HOST = "127.0.0.1"
CORPUS = "http://127.0.0.1:8767"
APP = "zz-tc-app"
OTHER = "zz-tc-other"
ALPHA = "zz-tc-alpha"
BETA = "zz-tc-beta"
GAMMA = "zz-tc-gamma"
RUN = "dead0b01"
ASIDE_NAME = "_zz_tc_apps_aside"


async def _stub(spec, browser, clients, emit, frames=None):
    return {"stop_reason": "x", "verdicts": [], "events": [], "totals": {}}


def _free_port() -> int:
    """Never 8765, the lab's own port."""
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((HOST, 0))
            port = int(sock.getsockname()[1])
        if port != 8765:
            return port


def _wait_until_listening(port: int) -> None:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((HOST, port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"lab did not listen on {HOST}:{port}")


def _case(path: str, app_name: str, tags: list, extra: dict) -> dict:
    body = {
        "app": app_name,
        "goal": "edit the supply row",
        "start_path": path,
        "tags": tags,
        "milestones": [{"id": "m1", "assertion": {"kind": "typed_visible"}}],
    }
    body.update(extra)
    return body


def _write_config(name: str, body: dict) -> None:
    dest = store.ROOT / "configs" / f"{name}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(body), encoding="utf-8")


def _seed() -> None:
    for name in (APP, OTHER):
        store.save_app(name, {
            "name": name,
            "app_url": "https://app.test",
            "actors": ["user_a"],
            "defaults": {"k": 8},
        })
    _write_config(ALPHA, _case(
        "/supply", APP, ["zz-supply"], {"max_steps": 60},
    ))
    _write_config(BETA, _case("/planner", APP, ["zz-planner"], {}))
    _write_config(GAMMA, _case("/x", OTHER, ["zz-other"], {}))
    store.write_result(RUN, {
        "run_id": RUN,
        "scenario": ALPHA,
        "app": APP,
        "finished": "2026-10-03T09:00:00+00:00",
        "stop_reason": "scenario_complete",
        "verdicts": [
            {"id": "m1", "verdict": "MET"},
            {"id": "m2", "verdict": "UNMET"},
        ],
    })


def _clean() -> None:
    for name in (APP, OTHER):
        (store.ROOT / "apps" / f"{name}.json").unlink(missing_ok=True)
    for name in (ALPHA, BETA, GAMMA):
        (store.ROOT / "configs" / f"{name}.json").unlink(missing_ok=True)
    shutil.rmtree(store.ROOT / "runs" / RUN, ignore_errors=True)


def _aside() -> Path:
    return store.ROOT / ASIDE_NAME


def _restore_parked() -> None:
    """Put operator app files back. Skip a name that is already home."""
    aside = _aside()
    if not aside.is_dir():
        return
    apps = store.ROOT / "apps"
    apps.mkdir(exist_ok=True)
    for src in sorted(aside.glob("*.json")):
        dest = apps / src.name
        if dest.exists():
            continue
        shutil.move(str(src), str(dest))
    try:
        aside.rmdir()
    except OSError:
        pass


def _park_apps() -> None:
    """Move apps/*.json aside so the lab sees no app.

    The operator's aurora-dev.json lives in that directory. Left in
    place, this test follows whichever machine it runs on. A private
    store root would also hide it, but GET /configs reads app._ROOT,
    and pointing that at a temp dir would stop the page itself loading.
    Parking the json files keeps static files and configs where they
    are, and teardown moves the json back.
    """
    _restore_parked()
    apps = store.ROOT / "apps"
    aside = _aside()
    aside.mkdir(exist_ok=True)
    for src in sorted(apps.glob("*.json")):
        dest = aside / src.name
        if dest.exists():
            raise RuntimeError(f"aside already holds {src.name}")
        shutil.move(str(src), str(dest))


def _start():
    import app as module

    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(
        module.create_app(_stub, CORPUS), host=HOST, port=port,
        log_level="error", ws="websockets-sansio",
    ))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        _wait_until_listening(port)
    except Exception:
        server.should_exit = True
        thread.join(timeout=5)
        raise
    return f"http://{HOST}:{port}/", server, thread


def _stop(server, thread) -> None:
    if server is not None:
        server.should_exit = True
    if thread is not None:
        thread.join(timeout=5)


@pytest.fixture
def lab():
    server = None
    thread = None
    try:
        _seed()
        url, server, thread = _start()
        yield url
    finally:
        _stop(server, thread)
        _clean()


@pytest.fixture
def lab_without_apps():
    server = None
    thread = None
    try:
        _park_apps()
        url, server, thread = _start()
        yield url
    finally:
        _stop(server, thread)
        _restore_parked()


def test_the_list_leads_with_what_exists_and_how_it_did(lab):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.add_init_script(
                "localStorage.setItem('cadra-current-app', 'zz-tc-app')")
            page.goto(lab, wait_until="load")
            page.locator("#view-testcases").wait_for(
                state="visible", timeout=10000)
            assert page.locator("#view-run").is_visible() is False
            page.wait_for_function(
                "function () { return document.querySelectorAll("
                "'[data-testcase-row]').length === 2; }",
                timeout=10000,
            )
            alpha = page.locator('[data-testcase-row="zz-tc-alpha"]')
            said = alpha.inner_text()
            assert "ZZ-SUPPLY" in said
            assert "1 milestone" in said
            assert "max_steps overridden" in said
            assert "1/2 met" in said
            assert alpha.get_attribute("data-last") == "fail"
            assert alpha.get_attribute("role") == "button"
            beta = page.locator('[data-testcase-row="zz-tc-beta"]')
            assert "never run" in beta.inner_text()
            assert alpha.get_attribute("tabindex") == "0"
        finally:
            browser.close()


def test_opening_by_keyboard_loads_it_and_offers_the_way_back(lab):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.add_init_script(
                "localStorage.setItem('cadra-current-app', 'zz-tc-app')")
            page.goto(lab, wait_until="load")
            page.wait_for_function(
                "function () { return document.querySelectorAll("
                "'[data-testcase-row]').length === 2; }",
                timeout=10000,
            )
            page.locator('[data-testcase-row="zz-tc-alpha"]').focus()
            page.keyboard.press("Enter")
            page.locator("#view-run").wait_for(state="visible", timeout=10000)
            page.wait_for_function(
                "function () { return document.querySelector("
                "'[name=goal]').value !== ''; }",
                timeout=10000,
            )
            assert page.locator("#config-name").input_value() == "zz-tc-alpha"
            page.locator("#back-to-testcases").click()
            page.locator("#view-testcases").wait_for(
                state="visible", timeout=10000)
        finally:
            browser.close()


def test_with_no_app_saved_the_lab_opens_on_app_config(lab_without_apps):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(lab_without_apps, wait_until="load")
            page.locator("#view-appconfig").wait_for(
                state="visible", timeout=10000)
            assert page.locator("#view-testcases").is_visible() is False
        finally:
            browser.close()


def test_switching_app_redraws_the_list(lab):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            # add_init_script runs again on reload. Set the app only when
            # nothing is stored, or the reload half cannot see the switch.
            page.add_init_script(
                "if (!localStorage.getItem('cadra-current-app')) {"
                " localStorage.setItem('cadra-current-app', 'zz-tc-app');"
                "}")
            page.goto(lab, wait_until="load")
            page.wait_for_function(
                "function () { return document.querySelectorAll("
                "'[data-testcase-row]').length === 2; }",
                timeout=10000,
            )
            page.locator("#app-switch").select_option("zz-tc-other")
            page.wait_for_function(
                "function () { return document.querySelectorAll("
                "'[data-testcase-row]').length === 1; }",
                timeout=10000,
            )
            assert page.locator(
                '[data-testcase-row="zz-tc-alpha"]').count() == 0
            # And it is remembered across a reload.
            page.reload(wait_until="load")
            page.wait_for_function(
                "function () { return document.querySelector("
                "'[id=app-switch]').value === 'zz-tc-other'; }",
                timeout=10000,
            )
        finally:
            browser.close()


def test_opening_a_testcase_hides_the_app_picker_and_save_cannot_reassign_it(
    lab,
):
    """The header App picker and App config button sit in every view,
    including run -- a test case's own editor. Opening zz-tc-alpha (which
    belongs to zz-tc-app), then forcing the current app to zz-tc-other
    (as a second tab or a stale localStorage value would) and saving must
    not move alpha to the other app: readSpec has to use the test case's
    own parent, not the picker's current value."""
    # Save validates every milestone row has a sentence. _case()'s bare
    # milestone (no "description") is fine for list/open assertions but
    # fails readMilestones, so this test writes its own alpha with one.
    _write_config(ALPHA, _case(
        "/supply", APP, ["zz-supply"],
        {"milestones": [{
            "id": "m1",
            "description": "the supply row is edited",
            "assertion": {"kind": "typed_visible"},
        }]},
    ))
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.add_init_script(
                "localStorage.setItem('cadra-current-app', 'zz-tc-app')")
            page.goto(lab, wait_until="load")
            page.wait_for_function(
                "function () { return document.querySelectorAll("
                "'[data-testcase-row]').length === 2; }",
                timeout=10000,
            )
            page.locator('[data-testcase-row="zz-tc-alpha"]').click()
            page.locator("#view-run").wait_for(state="visible", timeout=10000)
            page.wait_for_function(
                "function () { return document.querySelector("
                "'[name=goal]').value !== ''; }",
                timeout=10000,
            )
            assert page.locator("#app-picker").is_visible() is False
            assert page.locator("#open-appconfig").is_visible() is False
            # A second tab, or a stale value, switches the picker's
            # backing store without this tab ever seeing the control.
            page.evaluate(
                "localStorage.setItem('cadra-current-app', 'zz-tc-other')",
            )
            page.locator("#save-config").click()
            page.wait_for_function(
                "function () { var el = document.getElementById("
                "'step-card'); return el && el.textContent."
                "indexOf('SAVED') !== -1; }",
                timeout=10000,
            )
        finally:
            browser.close()
    saved = json.loads(
        (store.ROOT / "configs" / f"{ALPHA}.json").read_text(
            encoding="utf-8",
        ),
    )
    assert saved.get("app") == APP


def test_a_chip_filters_and_says_what_it_would_run(lab):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.add_init_script(
                "localStorage.setItem('cadra-current-app', 'zz-tc-app')")
            page.goto(lab, wait_until="load")
            page.wait_for_function(
                "function () { return document.querySelectorAll("
                "'[data-testcase-row]').length === 2; }",
                timeout=10000,
            )
            assert "all 2 test cases" in page.locator("#chip-run").inner_text()
            page.locator('#tag-chips button:has-text("zz-planner")').click()
            page.wait_for_function(
                "function () { return document.querySelectorAll("
                "'[data-testcase-row]').length === 1; }",
                timeout=10000,
            )
            says = page.locator("#chip-run").inner_text()
            assert "1 test case tagged zz-planner" in says
            assert "Run these 1" in says
            # .status is text-transform: uppercase. inner_text returns
            # the transformed string, so the count reads "1 OF 2".
            assert page.locator("#testcase-count").inner_text() == "1 OF 2"
            # A tag from this app may not exist in the next one. The
            # all chip is current again after the switch.
            page.locator("#app-switch").select_option("zz-tc-other")
            page.wait_for_function(
                "function () { var current = document.querySelector("
                "'[id=tag-chips] button[data-current=\"yes\"]');"
                " return current !== null && current.textContent"
                ".indexOf('all') === 0; }",
                timeout=10000,
            )
        finally:
            browser.close()


def test_a_set_of_test_cases_can_be_pasted_in(lab):
    """They are written somewhere else -- by a skill, in the app's own
    repo, by hand -- and dropping files into this directory is not a way
    of working. Each refusal says which one and why, so a set of twenty
    does not fail silently on the nineteenth."""
    import json as _json

    payload = {"testcases": [
        {"name": "zz-tc-pasted", "app": "zz-tc-app", "goal": "pasted goal",
         "start_path": "/p", "tags": ["zz-pasted"],
         "milestones": [{"id": "m1", "description": "it happened",
                         "hint": "press the thing",
                         "assertion": {"kind": "infer", "text": "did it?"}}]},
        {"name": "Zz Not A Name", "app": "zz-tc-app", "goal": "g",
         "milestones": [{"id": "m1",
                         "assertion": {"kind": "infer", "text": "?"}}]},
    ]}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.add_init_script(
                "localStorage.setItem('cadra-current-app', 'zz-tc-app')")
            page.goto(lab, wait_until="load")
            page.locator("#open-import").click()
            page.locator("#import-json").fill(_json.dumps(payload))
            page.locator("#do-import").click()
            page.wait_for_function(
                "function () { return document.querySelector("
                "'[id=import-said]').textContent.indexOf('imported') >= 0; }",
                timeout=10000,
            )
            said = page.locator("#import-said").inner_text()
            assert "zz-tc-pasted" in said
            assert "skipped" in said
            # The list redraws, so the new one is there to run.
            page.wait_for_function(
                "function () { return document.querySelector("
                "'[data-testcase-row=zz-tc-pasted]') !== null; }",
                timeout=10000,
            )
        finally:
            browser.close()
            (store.ROOT / "configs" / "zz-tc-pasted.json").unlink(
                missing_ok=True)


def test_a_suite_uploads_as_one_file(lab, tmp_path):
    """One file holding the whole set, not one file per case."""
    suite = tmp_path / "aurora-smoke.json"
    suite.write_text(json.dumps({"testcases": [
        {"name": "zz-tc-up-one", "app": "zz-tc-app", "goal": "first",
         "start_path": "/a", "tags": ["zz-up"],
         "milestones": [{"id": "m1", "description": "it happened",
                         "hint": "press it",
                         "assertion": {"kind": "infer", "text": "did it?"}}]},
        {"name": "zz-tc-up-two", "app": "zz-tc-app", "goal": "second",
         "start_path": "/b", "tags": ["zz-up"],
         "milestones": [{"id": "m1", "description": "it happened",
                         "hint": "press it",
                         "assertion": {"kind": "infer", "text": "did it?"}}]},
    ]}), encoding="utf-8")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.add_init_script(
                "localStorage.setItem('cadra-current-app', 'zz-tc-app')")
            page.goto(lab, wait_until="load")
            page.locator("#open-import").click()
            page.locator("#import-file").set_input_files(str(suite))
            page.wait_for_function(
                "function () { return document.querySelector("
                "'[id=import-said]').textContent.indexOf('imported') >= 0; }",
                timeout=10000,
            )
            said = page.locator("#import-said").inner_text()
            assert "zz-tc-up-one" in said
            assert "zz-tc-up-two" in said
            page.wait_for_function(
                "function () { return document.querySelector("
                "'[data-testcase-row=zz-tc-up-two]') !== null; }",
                timeout=10000,
            )
        finally:
            browser.close()
            for one in ("zz-tc-up-one", "zz-tc-up-two"):
                (store.ROOT / "configs" / (one + ".json")).unlink(
                    missing_ok=True)


def test_an_unreadable_file_is_named_not_swallowed(lab, tmp_path):
    bad = tmp_path / "broken.json"
    bad.write_text("{not json", encoding="utf-8")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.add_init_script(
                "localStorage.setItem('cadra-current-app', 'zz-tc-app')")
            page.goto(lab, wait_until="load")
            page.locator("#open-import").click()
            page.locator("#import-file").set_input_files(str(bad))
            page.wait_for_function(
                "function () { return document.querySelector("
                "'[id=import-said]').textContent.length > 0; }",
                timeout=10000,
            )
            assert "broken.json" in page.locator("#import-said").inner_text()
        finally:
            browser.close()
