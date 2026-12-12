"""A mixed list: a batch exists because a SET was asked for.

Run a tag matching one scenario and you get a batch of one; press Run on
that scenario and you get a loose run with batch_id null. So batches group
some runs rather than partitioning them, and the list holds both shapes.
"""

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
RUN = "dead00dd"
BATCH = "beef00dd"
BATCH_RUN = "dead00ee"
SWITCH_RUN = "dead00ff"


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
    store.write_result(RUN, {
        "run_id": RUN, "scenario": "zz-alpha", "app": "zz-env",
        "tags": ["zz-ui"], "batch_id": None, "goal": "do the thing",
        "started": "2026-10-01T10:00:00+00:00",
        "finished": "2026-10-01T10:08:00+00:00",
        "stop_reason": "scenario_complete",
        "verdicts": [
            {"id": "m1", "description": "the order exists", "verdict": "MET",
             "detail": "row appeared", "unproven": False},
            {"id": "m2", "description": "the total is shown", "verdict": "MET",
             "detail": "already there", "unproven": True},
        ],
        "totals": {"ticks": 4, "jev_calls": 9, "slm_calls": 2, "tokens": 300,
                   "text_bytes": 900, "wall_clock_ms": 480000},
    })
    folder = store.ROOT / "runs" / RUN
    # A signature alone never decodes, so naturalWidth stays 0.
    (folder / "tick-01.png").write_bytes(bytes.fromhex(
        "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753"
        "de0000000c49444154789c63f8cfc0000003010100c9fe92ef000000004945"
        "4e44ae426082"
    ))
    store.write_result(BATCH_RUN, {
        "run_id": BATCH_RUN, "scenario": "zz-batched", "app": "zz-env",
        "tags": ["zz-ui"], "batch_id": BATCH, "goal": "do the batched thing",
        "started": "2026-10-01T11:00:00+00:00",
        "finished": "2026-10-01T11:08:00+00:00",
        "stop_reason": "scenario_complete",
        "verdicts": [
            {"id": "m1", "description": "the batch order exists",
             "verdict": "MET", "detail": "row appeared", "unproven": False},
        ],
        "totals": {"ticks": 2, "jev_calls": 3, "slm_calls": 1, "tokens": 80,
                   "text_bytes": 200, "wall_clock_ms": 120000},
    })
    batch = store.new_batch(BATCH, "tag", "zz-supply", ["zz-batched"])
    batch["started"] = "2026-10-01T11:00:00+00:00"
    batch["finished"] = "2026-10-01T11:22:00+00:00"
    batch["status"] = "done"
    batch["runs"][0]["run_id"] = BATCH_RUN
    batch["runs"][0]["state"] = "done"
    store.save_batch(batch)
    store.write_result(SWITCH_RUN, {
        "run_id": SWITCH_RUN, "scenario": "zz-handoff", "app": "zz-env",
        "tags": ["zz-ui"], "batch_id": None, "goal": "hand off to support",
        "started": "2026-10-01T12:00:00+00:00",
        "finished": "2026-10-01T12:08:00+00:00",
        "stop_reason": "scenario_complete",
        "dropped_switches": ["user_zz"],
        "verdicts": [
            {"id": "m1", "description": "support sees the ticket",
             "verdict": "MET", "detail": "row appeared", "unproven": False},
        ],
        "totals": {"ticks": 1, "jev_calls": 1, "slm_calls": 0, "tokens": 10,
                   "text_bytes": 10, "wall_clock_ms": 1000},
    })


def _clean() -> None:
    shutil.rmtree(store.ROOT / "runs" / RUN, ignore_errors=True)
    shutil.rmtree(store.ROOT / "runs" / BATCH_RUN, ignore_errors=True)
    shutil.rmtree(store.ROOT / "runs" / SWITCH_RUN, ignore_errors=True)
    folder = store.ROOT / "runs" / "batches"
    (folder / f"{BATCH}.json").unlink(missing_ok=True)


@pytest.fixture
def lab(monkeypatch, tmp_path):
    import app as module

    # The page asks for the newest 100. The lab folder already holds more
    # than that, all newer than this seed, so the row would never render.
    # A private root keeps the seed verbatim and leaves those runs alone.
    monkeypatch.setattr(store, "ROOT", tmp_path)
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


def test_the_switcher_opens_results_and_a_run_detail(lab):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(lab, wait_until="load")
            assert page.locator("#view-results").is_visible() is False
            page.locator('[data-view-button="results"]').click()
            page.wait_for_function(
                "function () { return document.querySelectorAll("
                "'[data-result-row]').length > 0; }",
                timeout=10000,
            )
            row = page.locator('[data-result-row="' + RUN + '"]')
            assert "zz-alpha" in row.inner_text()
            row.click()
            detail = page.locator("#result-detail")
            detail.wait_for(state="visible", timeout=10000)
            said = detail.inner_text()
            # Per-milestone verdict with its evidence, and unproven called out.
            assert "the order exists" in said
            assert "row appeared" in said
            assert "unproven" in said.lower()
            assert "jev 9" in said
            page.wait_for_function(
                "function () {"
                " var img = document.querySelector("
                "'[id=\"result-stills\"] img');"
                " return img != null && img.complete === true"
                " && img.naturalWidth > 0; }",
                timeout=10000,
            )
            assert page.locator('[id="result-stills"] img').count() == 1
            # A loose run stays a run. A run that belongs to the seeded
            # batch is inside that batch, not also its own top-list row.
            assert "run" in row.inner_text()
            assert page.locator(
                '[data-result-row="' + BATCH_RUN + '"]'
            ).count() == 0
            batch_row = page.locator('[data-result-batch="' + BATCH + '"]')
            assert batch_row.count() == 1
            assert "batch" in batch_row.inner_text()
            assert "zz-supply" in batch_row.inner_text()
            batch_row.click()
            page.wait_for_function(
                "function () {"
                " var box = document.getElementById('result-detail');"
                " return box && box.innerText.indexOf('zz-batched') !== -1;"
                " }",
                timeout=10000,
            )
        finally:
            browser.close()


def test_a_dropped_switch_shows_as_a_warning_in_the_detail(lab):
    """The drop itself is correct -- prepare would fail on a stranger -- but
    silent. MET with no trace that a cross-actor handoff never ran is the
    worst failure mode a grading harness has, so the detail view has to say
    it in words, not just colour."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(lab, wait_until="load")
            page.locator('[data-view-button="results"]').click()
            page.wait_for_function(
                "function () { return document.querySelectorAll("
                "'[data-result-row]').length > 0; }",
                timeout=10000,
            )
            page.locator(
                '[data-result-row="' + SWITCH_RUN + '"]',
            ).click()
            warning = page.locator("#result-dropped-switches")
            warning.wait_for(state="visible", timeout=10000)
            assert "user_zz" in warning.inner_text()
            # A clean run must not carry the previous detail's warning.
            page.locator('[data-result-row="' + RUN + '"]').click()
            page.wait_for_function(
                "function () { var box = document.getElementById("
                "'result-dropped-switches'); return box && box.hidden; }",
                timeout=10000,
            )
        finally:
            browser.close()


def test_a_result_row_opens_from_the_keyboard(lab):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(lab, wait_until="load")
            page.locator('[data-view-button="results"]').click()
            page.wait_for_function(
                "function () { return document.querySelectorAll("
                "'[data-result-row]').length > 0; }",
                timeout=10000,
            )
            row = page.locator('[data-result-row="' + RUN + '"]')
            assert row.get_attribute("tabindex") == "0"
            assert row.get_attribute("role") == "button"
            row.focus()
            page.keyboard.press(" ")
            page.locator("#result-detail").wait_for(
                state="visible", timeout=10000)
        finally:
            browser.close()
