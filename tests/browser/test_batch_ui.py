"""A batch takes about twenty minutes and shows one scenario at a time.

The stream announces only WHICH run is live; the Live and Agent panes are
re-pointed at that id rather than reimplemented.
"""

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
NAMES = ("zz-ui-one", "zz-ui-two")
APP = "zz-ui-env"


async def _hold(spec, browser, clients, emit, frames=None):
    import asyncio
    await asyncio.sleep(30)
    return {"stop_reason": "scenario_complete", "verdicts": [], "events": [],
            "totals": {}}


async def _stub(spec, browser, clients, emit, frames=None):
    emit({"run_id": spec.get("run_id"), "tick": 1, "node": "observe",
          "payload": {"action_count": 3},
          "totals": {"jev_calls": 2, "slm_calls": 1, "tokens": 10,
                     "text_bytes": 20},
          "ts": "2026-10-01T00:00:00+00:00"})
    return {"stop_reason": "scenario_complete",
            "verdicts": [{"id": "m1", "verdict": "MET", "detail": "",
                          "unproven": False}],
            "events": [], "totals": {"jev_calls": 2}}


def _free_port() -> int:
    """Never 8765, the lab's own port."""
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((HOST, 0))
            port = int(sock.getsockname()[1])
        if port != 8765:
            return port


def _seed() -> None:
    store.save_app(APP, {"name": APP, "app_url": CORPUS})
    for name in NAMES:
        (store.ROOT / "configs" / f"{name}.json").write_text(json.dumps({
            "app": APP,
            "goal": f"goal {name}",
            "start_path": "/",
            "app_url": CORPUS,
            "tags": ["zz-ui"],
            "milestones": [{"id": "m1", "assertion": {
                "kind": "text_visible", "text": "x"}}],
        }), encoding="utf-8")


def _clean() -> None:
    for name in NAMES:
        (store.ROOT / "configs" / f"{name}.json").unlink(missing_ok=True)
    (store.ROOT / "apps" / f"{APP}.json").unlink(missing_ok=True)
    folder = store.ROOT / "runs" / "batches"
    if folder.is_dir():
        for path in folder.glob("*.json"):
            body = json.loads(path.read_text("utf-8"))
            if body.get("label") == "zz-ui":
                for row in body.get("runs", []):
                    if row.get("run_id"):
                        shutil.rmtree(store.ROOT / "runs" / row["run_id"],
                                      ignore_errors=True)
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


@pytest.fixture
def held():
    import app as module

    _seed()
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(
        module.create_app(_hold, CORPUS), host=HOST, port=port,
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


def test_running_a_tag_shows_a_rail_that_advances(lab):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.add_init_script(
                "localStorage.setItem('cadra-current-app', 'zz-ui-env')")
            page.goto(lab, wait_until="load")
            page.wait_for_function(
                "function () { return document.querySelector("
                "'[id=tag-chips] button') !== null; }",
                timeout=10000,
            )
            page.locator('[id=tag-chips] button:has-text("zz-ui")').click()
            page.locator("#run-chip").click()
            page.locator("#signin").wait_for(state="visible", timeout=10000)
            page.locator("#signin-go").click()
            rail = page.locator("#batch-rail")
            rail.wait_for(state="visible", timeout=10000)
            # Both scenarios listed, and the rail is where Setup was.
            assert page.locator('[data-batch-row]').count() == 2
            page.wait_for_function(
                "function () { return document.querySelectorAll("
                "'[data-batch-row][data-state=\"done\"]').length === 2; }",
                timeout=20000,
            )
            assert "zz-ui" in rail.inner_text()
            assert page.locator("#pane-setup").is_visible() is False
        finally:
            browser.close()


def test_stopping_a_batch_shows_the_queued_rows_as_skipped(held):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.add_init_script(
                "localStorage.setItem('cadra-current-app', 'zz-ui-env')")
            page.goto(held, wait_until="load")
            page.wait_for_function(
                "function () { return document.querySelector("
                "'[id=tag-chips] button') !== null; }",
                timeout=10000,
            )
            page.locator('[id=tag-chips] button:has-text("zz-ui")').click()
            page.locator("#run-chip").click()
            page.locator("#signin").wait_for(state="visible", timeout=10000)
            page.locator("#signin-go").click()
            page.locator("#batch-rail").wait_for(state="visible", timeout=10000)
            page.locator("#stop-batch").click()
            page.wait_for_function(
                "function () { return document.querySelectorAll("
                "'[data-batch-row][data-state=\"queued\"]').length === 0 && "
                "document.querySelectorAll("
                "'[data-batch-row][data-state=\"skipped\"]').length >= 1; }",
                timeout=10000,
            )
        finally:
            browser.close()
