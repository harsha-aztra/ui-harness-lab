"""queues and boxes gained an entry per run and lost none.

Invisible at one run at a time. Real the moment one click launches twenty.
"""

import shutil
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app as lab  # noqa: E402
import store  # noqa: E402

CORPUS = "http://127.0.0.1:8767"


async def _stub(spec, browser, clients, emit, frames=None):
    return {"stop_reason": "scenario_complete", "verdicts": [], "events": [],
            "totals": {}}


def _spec() -> dict:
    return {
        "app_url": CORPUS,
        "goal": "g",
        "start_path": "/",
        "milestones": [{"id": "m1",
                        "assertion": {"kind": "text_visible", "text": "x"}}],
    }


def _run_many(client, how_many, *, hold_last=False):
    made = []
    for index in range(how_many):
        run_id = client.post("/runs", json=_spec()).json()["run_id"]
        made.append(run_id)
        # Leave the last id unread when the caller is about to open it.
        # TestClient reads the body through the sentinel, and a second
        # read waits forever for an item that will never arrive.
        if hold_last and index == how_many - 1:
            continue
        client.get(f"/runs/{run_id}/events")
    return made


def _drop(made):
    for run_id in made:
        shutil.rmtree(store.ROOT / "runs" / run_id, ignore_errors=True)


def test_the_oldest_run_is_evicted():
    made = []
    try:
        with TestClient(lab.create_app(_stub, CORPUS)) as client:
            made = _run_many(client, lab.KEEP_RUNS + 5)
            stale = client.get(f"/runs/{made[0]}/events")
        # Evicted, so it 404s exactly as an unknown id already does.
        assert stale.status_code == 404
    finally:
        _drop(made)


def test_the_newest_run_is_still_reachable():
    made = []
    try:
        with TestClient(lab.create_app(_stub, CORPUS)) as client:
            made = _run_many(client, lab.KEEP_RUNS + 5, hold_last=True)
            fresh = client.get(f"/runs/{made[-1]}/events")
            assert fresh.status_code == 200
    finally:
        _drop(made)
