"""The sign-in panel asks once, for exactly the actors a batch will use."""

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
APP = "zz-si-app"
NAMES = ("zz-si-one", "zz-si-two")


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


def _seed() -> None:
    store.save_app(APP, {
        "name": APP, "app_url": "https://app.test",
        "actors": ["user_a", "user_b"],
    })
    one = {
        "app": APP, "goal": "switch mid-run", "start_path": "/",
        "tags": ["zz-si"],
        "milestones": [
            {"id": "m1", "assertion": {"kind": "typed_visible"}},
            {"id": "m2", "assertion": {"kind": "typed_visible"},
             "before": [{"verb": "switch_actor", "actor": "user_b"}]},
        ],
    }
    two = {
        "app": APP, "goal": "stay as the first actor", "start_path": "/",
        "tags": ["zz-si"],
        "milestones": [{"id": "m1", "assertion": {"kind": "typed_visible"}}],
    }
    folder = store.ROOT / "configs"
    (folder / f"{NAMES[0]}.json").write_text(json.dumps(one), encoding="utf-8")
    (folder / f"{NAMES[1]}.json").write_text(json.dumps(two), encoding="utf-8")


def _clean() -> None:
    for name in NAMES:
        (store.ROOT / "configs" / f"{name}.json").unlink(missing_ok=True)
    (store.ROOT / "apps" / f"{APP}.json").unlink(missing_ok=True)
    folder = store.ROOT / "runs" / "batches"
    if not folder.is_dir():
        return
    for path in list(folder.glob("*.json")):
        try:
            body = json.loads(path.read_text("utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        runs = body.get("runs") or []
        names = [row.get("scenario") for row in runs]
        if not any(name in names for name in NAMES):
            continue
        for row in runs:
            run_id = row.get("run_id")
            if isinstance(run_id, str) and run_id:
                shutil.rmtree(store.ROOT / "runs" / run_id, ignore_errors=True)
        path.unlink(missing_ok=True)


@pytest.fixture
def lab():
    import app as module

    _seed()
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(
        module.create_app(_stub, CORPUS), host=HOST, port=port,
        log_level="error", ws="websockets-sansio",
    ))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((HOST, port), timeout=0.2):
                break
        except OSError:
            time.sleep(0.05)
    try:
        yield f"http://{HOST}:{port}/"
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        _clean()


def _open(page, lab):
    page.add_init_script(
        "localStorage.setItem('cadra-current-app', 'zz-si-app')")
    page.goto(lab, wait_until="load")
    # ES5: the page script forbids arrows, and so do these predicates.
    page.wait_for_function(
        "function () { return document.querySelectorAll("
        "'[data-testcase-row]').length === 2; }",
        timeout=10000,
    )


def test_the_panel_asks_for_every_actor_once_per_batch(lab):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            _open(page, lab)
            page.locator("#run-chip").click()
            page.locator("#signin").wait_for(state="visible", timeout=10000)
            # Both actors, because one case switches mid-run.
            assert page.locator("[data-actor-group]").count() == 2
            assert "Run 2" in page.locator("#signin-go").inner_text()
            page.locator('[data-cred="user_a:email"]').fill("a@example.test")
            page.locator('[data-cred="user_a:password"]').fill("pw-a")
            page.locator('[data-cred="user_b:email"]').fill("b@example.test")
            page.locator('[data-cred="user_b:password"]').fill("pw-b")
            page.locator("#signin-go").click()
            # One prompt, then the batch rail -- not a second panel.
            page.locator("#batch-rail").wait_for(
                state="visible", timeout=10000)
            assert page.locator("#signin").is_visible() is False
        finally:
            browser.close()


def test_declining_to_remember_leaves_nothing_behind(lab):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            _open(page, lab)
            page.locator("#run-chip").click()
            page.locator("#signin").wait_for(state="visible", timeout=10000)
            page.locator('[data-cred="user_a:password"]').fill("pw-a")
            page.locator("#signin-remember").uncheck()
            page.locator("#signin-go").click()
            held = page.evaluate(
                "(function () { return localStorage.getItem("
                "'cadra-creds-app-zz-si-app'); })()"
            )
            assert held is None
        finally:
            browser.close()


def test_an_unsaved_run_before_the_app_loads_does_not_guess_user_a(lab):
    """loadedApp is still null. The dialog stays shut."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.route(
                "**/apps/" + APP,
                lambda route: route.fulfill(status=404, body="{}"),
            )
            _open(page, lab)
            page.locator("#new-testcase").click()
            page.locator("#add-milestone").click()
            page.locator(".step-said").fill("the page is there")
            page.locator("#run-button").click()
            page.wait_for_function(
                "function () {"
                " var said = document.querySelector('.step-says');"
                " return said && said.textContent.toLowerCase()"
                ".indexOf('still loading') >= 0;"
                " }",
                timeout=10000,
            )
            assert page.locator("#signin").is_visible() is False
            assert page.locator("[data-actor-group]").count() == 0
        finally:
            browser.close()


def test_a_switch_survives_while_the_app_has_not_loaded(lab):
    """appActorNames() is empty until the fetch lands. The verb stays."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.route(
                "**/apps/" + APP,
                lambda route: route.fulfill(status=404, body="{}"),
            )
            _open(page, lab)
            page.locator('[data-testcase-row="zz-si-one"]').click()
            page.wait_for_function(
                "function () { return document.querySelectorAll("
                "'.step').length === 2; }",
                timeout=10000,
            )
            page.locator(".step-said").nth(0).fill("the first thing")
            page.locator(".step-said").nth(1).fill("the second thing")
            page.locator("#save-config").click()
            page.wait_for_function(
                "function () {"
                " var said = document.querySelector('.step-says');"
                " return said && said.textContent.indexOf('saved') >= 0;"
                " }",
                timeout=10000,
            )
            saved = json.loads(
                (store.ROOT / "configs" / f"{NAMES[0]}.json").read_text(
                    encoding="utf-8",
                ),
            )
            verbs = []
            for milestone in saved["milestones"]:
                for verb in milestone.get("before") or []:
                    verbs.append(verb)
            assert {"verb": "switch_actor", "actor": "user_b"} in verbs
        finally:
            browser.close()


def test_an_unsaved_run_asks_for_the_apps_first_actor(lab):
    """A loaded name list wins. user_a is only the empty fallback."""
    coach = "zz-si-coach"
    store.save_app(coach, {
        "name": coach,
        "actors": ["coach", "user_b"],
        "entrypoint": "/coach-home",
    })
    path = store.ROOT / "apps" / f"{coach}.json"
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            try:
                page = browser.new_page(
                    viewport={"width": 1440, "height": 900},
                )
                page.add_init_script(
                    "localStorage.setItem("
                    "'cadra-current-app', 'zz-si-coach')"
                )
                page.goto(lab, wait_until="load")
                page.locator("#new-testcase").wait_for(
                    state="visible", timeout=10000,
                )
                page.locator("#new-testcase").click()
                page.wait_for_function(
                    "function () {"
                    " var box = document.querySelector("
                    "'[name=\"start_path\"]');"
                    " return box && box.value === '/coach-home';"
                    " }",
                    timeout=10000,
                )
                page.locator("#add-milestone").click()
                page.locator(".step-said").fill("the page is there")
                page.locator("#run-button").click()
                page.locator("#signin").wait_for(
                    state="visible", timeout=10000,
                )
                assert page.locator(
                    '[data-actor-group="coach"]',
                ).count() == 1
                assert page.locator(
                    '[data-actor-group="user_a"]',
                ).count() == 0
            finally:
                browser.close()
    finally:
        path.unlink(missing_ok=True)


def test_cancelling_starts_nothing(lab):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            _open(page, lab)
            page.locator("#run-chip").click()
            page.locator("#signin").wait_for(state="visible", timeout=10000)
            page.locator("#signin-cancel").click()
            assert page.locator("#signin").is_visible() is False
            assert page.locator("#batch-rail").is_visible() is False
            assert page.locator("#view-testcases").is_visible() is True
        finally:
            browser.close()
