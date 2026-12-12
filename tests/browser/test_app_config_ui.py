"""App config is its own view. The header switches which app is current."""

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
ASIDE_NAME = "_zz_cfg_apps_aside"


async def _stub(spec, browser, clients, emit, frames=None):
    return {"stop_reason": "x", "verdicts": [], "events": [], "totals": {}}


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((HOST, 0))
        return int(sock.getsockname()[1])


def _aside() -> Path:
    return store.ROOT / ASIDE_NAME


def _restore_parked() -> None:
    """Put the operator's app files back, discarding anything a test wrote.

    This suite saves against the real store (store.ROOT, not a private
    root) so it can exercise the real save path end to end. The
    operator's aurora-dev.json lives in the same apps/ directory a save
    can land in or clobber, so it is parked aside for the test's
    lifetime and whatever a test leaves behind in apps/ is wiped before
    the real files come back -- a save that landed under an unexpected
    name is covered too, not just the one name this suite expects.
    """
    aside = _aside()
    if not aside.is_dir():
        return
    apps_dir = store.ROOT / "apps"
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
    apps_dir = store.ROOT / "apps"
    apps_dir.mkdir(exist_ok=True)
    aside = _aside()
    aside.mkdir(exist_ok=True)
    for src in sorted(apps_dir.glob("*.json")):
        dest = aside / src.name
        if dest.exists():
            raise RuntimeError(f"aside already holds {src.name}")
        shutil.move(str(src), str(dest))


@pytest.fixture
def lab():
    _park_apps()
    try:
        import app as module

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
    finally:
        _restore_parked()


def test_an_app_can_be_written_and_reread(lab):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(lab, wait_until="load")
            page.locator("#open-appconfig").click()
            page.locator("#view-appconfig").wait_for(
                state="visible", timeout=10000)
            page.locator("#app-name").fill("zz-cfg-app")
            page.locator("[name=app_url]").fill("https://app.test")
            page.locator("[name=login_path]").fill("/login")
            page.locator("#app-entrypoint").fill("/home")
            page.locator("#app-actors").fill("user_a, user_b")
            page.locator("#app-identifier-label").fill("Work email")
            page.locator("#app-defaults summary").click()
            page.locator('[data-default="max_steps"]').fill("50")
            page.locator('[data-default="settle_ms"]').fill("8000")
            page.locator("#save-app").click()
            # ES5: the page forbids arrow functions, so the predicate does too.
            page.wait_for_function(
                "function () { return document.querySelector("
                "'[id=appconfig-status]').textContent"
                ".indexOf('saved') >= 0; }",
                timeout=10000,
            )
            page.wait_for_function(
                "function () { return document.querySelector("
                "'[id=app-switch]').value === 'zz-cfg-app'; }",
                timeout=10000,
            )
            page.reload(wait_until="load")
            page.locator("#open-appconfig").click()
            page.wait_for_function(
                "function () { return document.querySelector("
                "'[id=app-entrypoint]').value === '/home'; }",
                timeout=10000,
            )
            assert page.locator("#app-actors").input_value() == \
                "user_a, user_b"
            assert page.locator('[data-default="max_steps"]'
                                ).input_value() == "50"
            raw = (store.ROOT / "apps" / "zz-cfg-app.json").read_text(
                encoding="utf-8")
            leaked = '"password"' in raw or '"email"' in raw
            assert not leaked, "a credential reached the file"
        finally:
            browser.close()


def test_a_typed_value_survives_a_slow_load_of_the_same_app(lab):
    """The form must not repaint over an edit the operator already made.

    Seed an app, reload, then make the GET that loadApp fires when
    App config reopens for that same app artificially slow. If the
    view shows before that fetch resolves, filling a field "right
    away" races drawAppForm's write into the same box -- the two
    reported outcomes are the typed value getting reverted to the
    stale loaded one, or a select-all + insert landing as a
    concatenation. Fixing the open-appconfig handler to wait on the
    load before calling showView closes that window: Playwright's own
    actionability wait on a still-hidden field means "fill right away"
    can only happen once drawAppForm has already run.
    """
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(lab, wait_until="load")
            page.locator("#open-appconfig").click()
            page.locator("#view-appconfig").wait_for(
                state="visible", timeout=10000)
            page.locator("#app-name").fill("zz-race-app")
            page.locator("[name=app_url]").fill("https://stale.example")
            page.locator("#save-app").click()
            page.wait_for_function(
                "function () { return document.querySelector("
                "'[id=app-switch]').value === 'zz-race-app'; }",
                timeout=10000,
            )
            page.reload(wait_until="load")

            def _slow(route):
                time.sleep(0.8)
                route.continue_()

            page.route("**/apps/zz-race-app", _slow)
            page.locator("#open-appconfig").click()
            # No wait_for(state="visible") here on purpose: fill's own
            # actionability check is the thing under test. Before the
            # fix this would succeed instantly, racing drawAppForm;
            # after the fix it can only proceed once the view -- and
            # therefore the load -- has already resolved.
            page.locator("[name=app_url]").fill(
                "https://typed-while-loading.example")
            # Give the slow load time to resolve before Save is clicked --
            # that is exactly the window a late drawAppForm repaint would
            # clobber the typed value in.
            page.wait_for_timeout(1000)
            page.locator("#save-app").click()
            page.wait_for_function(
                "function () { return document.querySelector("
                "'[id=appconfig-status]').textContent"
                ".indexOf('saved') >= 0; }",
                timeout=10000,
            )
            raw = (store.ROOT / "apps" / "zz-race-app.json").read_text(
                encoding="utf-8")
            assert "typed-while-loading.example" in raw
            assert "stale.example" not in raw
        finally:
            browser.close()


def test_forget_remembered_sign_in_drops_the_app_key(lab):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(lab, wait_until="load")
            page.locator("#open-appconfig").click()
            page.locator("#view-appconfig").wait_for(
                state="visible", timeout=10000)
            page.locator("#app-name").fill("zz-cfg-app")
            page.locator("[name=app_url]").fill("https://app.test")
            page.locator("#save-app").click()
            page.wait_for_function(
                "function () { return document.querySelector("
                "'[id=app-switch]').value === 'zz-cfg-app'; }",
                timeout=10000,
            )
            page.evaluate(
                "(function () { localStorage.setItem("
                "'cadra-creds-app-zz-cfg-app',"
                " '{\"user_a\":{\"password\":\"pw-a\"}}'); })()"
            )
            page.locator("#forget-signin").click()
            page.wait_for_function(
                "function () { return localStorage.getItem("
                "'cadra-creds-app-zz-cfg-app') === null"
                " && document.querySelector("
                "'[id=appconfig-status]').textContent"
                ".indexOf('forgotten') >= 0; }",
                timeout=10000,
            )
        finally:
            browser.close()
