"""The live view is newest-frame-wins, and it must survive a late socket."""

import asyncio
import sys
import threading
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import _FRAME_BACKLOG, _Frames, create_app  # noqa: E402

CORPUS = "http://127.0.0.1:8767"


def _spec() -> dict:
    return {
        "app_url": CORPUS,
        "goal": "look",
        "start_path": "/",
        "milestones": [{
            "id": "one",
            "assertion": {"kind": "text_visible", "text": "Widget A"},
        }],
    }


def test_a_frame_pushed_before_anyone_connects_is_remembered():
    frames = _Frames()
    frames.push(b"first")
    assert frames.queue.qsize() == 0
    assert frames.last == b"first"


def test_frames_queue_while_a_client_is_attached():
    frames = _Frames()
    frames.clients = 1
    frames.push(b"first")
    assert frames.queue.get_nowait() == b"first"
    assert frames.last == b"first"


def test_a_backlog_drops_the_oldest_and_keeps_the_newest():
    frames = _Frames()
    frames.clients = 1
    for index in range(_FRAME_BACKLOG + 6):
        frames.push(str(index).encode())
    held = []
    while frames.queue.qsize():
        held.append(frames.queue.get_nowait())
    assert len(held) <= _FRAME_BACKLOG
    newest = str(_FRAME_BACKLOG + 5).encode()
    assert held[-1] == newest
    assert frames.last == newest


def test_the_end_sentinel_is_queued_even_with_no_client():
    frames = _Frames()
    frames.push(None)
    assert frames.queue.get_nowait() is None


def test_the_socket_gets_the_frame_it_missed():
    """The canvas used to keep the PREVIOUS run's picture for exactly this.

    Playwright starts casting the moment the run task starts; the browser
    only opens the socket after POST /runs answers. Every frame in that gap
    used to be discarded, and Chromium sends nothing more until the page
    repaints -- so a run that then sat thinking showed the run before it.
    """
    ready = threading.Event()
    gate = {"go": False}

    async def stub(spec, browser, clients, emit, frames=None):
        frames.push(b"painted-before-the-socket")
        ready.set()
        for _ in range(500):
            if gate["go"]:
                break
            await asyncio.sleep(0.01)
        return {
            "stop_reason": "scenario_complete",
            "verdicts": [],
            "events": [],
            "totals": {},
        }

    app = create_app(stub, CORPUS)
    with TestClient(app) as client:
        run_id = client.post("/runs", json=_spec()).json()["run_id"]
        assert ready.wait(timeout=5)
        try:
            with client.websocket_connect(
                f"/runs/{run_id}/screencast",
            ) as socket:
                assert socket.receive_bytes() == b"painted-before-the-socket"
        finally:
            gate["go"] = True
