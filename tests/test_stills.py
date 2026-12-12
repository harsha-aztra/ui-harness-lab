"""Run detail shows the frames that are already on disk."""

import shutil
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import store  # noqa: E402
from app import create_app  # noqa: E402

CORPUS = "http://127.0.0.1:8767"
RUN = "dead00cc"
PNG = bytes.fromhex("89504e470d0a1a0a")


async def _stub(spec, browser, clients, emit, frames=None):
    return {"stop_reason": "x", "verdicts": [], "events": [], "totals": {}}


def _seed() -> None:
    folder = store.ROOT / "runs" / RUN
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "tick-01.png").write_bytes(PNG)
    (folder / "tick-02.png").write_bytes(PNG)
    (folder / "trace.zip").write_bytes(b"not a png")


def _clean() -> None:
    shutil.rmtree(store.ROOT / "runs" / RUN, ignore_errors=True)


def test_stills_are_listed_in_order():
    _seed()
    try:
        with TestClient(create_app(_stub, CORPUS)) as client:
            names = client.get(f"/runs/{RUN}/stills").json()["stills"]
        assert names == ["tick-01.png", "tick-02.png"]
    finally:
        _clean()


def test_one_still_is_served():
    _seed()
    try:
        with TestClient(create_app(_stub, CORPUS)) as client:
            got = client.get(f"/runs/{RUN}/stills/tick-01.png")
        assert got.status_code == 200
        assert got.content == PNG
    finally:
        _clean()


def test_nothing_outside_the_pattern_is_served():
    """A path that climbs, a file that is not a still, a run id that is not
    hex -- all refused."""
    _seed()
    try:
        with TestClient(create_app(_stub, CORPUS)) as client:
            for path in (f"/runs/{RUN}/stills/trace.zip",
                         f"/runs/{RUN}/stills/..%2fresult.json",
                         f"/runs/{RUN}/stills/tick-1.png",
                         "/runs/NOTHEX/stills",
                         "/runs/NOTHEX/stills/tick-01.png"):
                assert client.get(path).status_code in (404, 422), path
    finally:
        _clean()
