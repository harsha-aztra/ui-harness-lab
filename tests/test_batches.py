"""One click, a tag's worth of scenarios, sequentially.

A batch exists because a SET was asked for, not because of how many came
back: a tag matching one scenario still makes a batch of one.
"""

import json
import shutil
import sys
import threading
import time
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import store  # noqa: E402
from app import create_app  # noqa: E402

CORPUS = "http://127.0.0.1:8767"
NAMES = ("zz-one", "zz-two", "zz-three")


async def _stub(spec, browser, clients, emit, frames=None):
    _stub.order.append(spec.get("scenario"))
    return {"stop_reason": "scenario_complete",
            "verdicts": [{"id": "m1", "verdict": "MET", "detail": "",
                          "unproven": False}],
            "events": [], "totals": {"jev_calls": 2}}


def _scenario(name: str, tags: list) -> dict:
    return {
        "goal": f"goal for {name}",
        "start_path": "/",
        "app_url": CORPUS,
        "tags": tags,
        "milestones": [{"id": "m1",
                        "assertion": {"kind": "text_visible", "text": "x"}}],
    }


def _seed() -> None:
    folder = store.ROOT / "configs"
    for name, tags in (("zz-one", ["zz-supply"]), ("zz-two", ["zz-supply"]),
                       ("zz-three", ["planner"])):
        (folder / f"{name}.json").write_text(
            json.dumps(_scenario(name, tags)), encoding="utf-8")


def _clean(batch_id=None) -> None:
    for name in NAMES:
        (store.ROOT / "configs" / f"{name}.json").unlink(missing_ok=True)
    if batch_id:
        batch = store.load_batch(batch_id)
        for row in (batch or {}).get("runs", []):
            if row.get("run_id"):
                shutil.rmtree(store.ROOT / "runs" / row["run_id"],
                              ignore_errors=True)
        (store.ROOT / "runs" / "batches" / f"{batch_id}.json").unlink(
            missing_ok=True)


def _finish(client, batch_id):
    """Drain the batch stream, which ends when the batch does."""
    return [json.loads(line[6:])
            for line in client.get(f"/batches/{batch_id}/events"
                                   ).text.splitlines()
            if line.startswith("data: ")]


def test_a_tag_runs_only_its_scenarios_in_order():
    _seed()
    _stub.order = []
    batch_id = None
    try:
        with TestClient(create_app(_stub, CORPUS)) as client:
            batch_id = client.post("/batches", json={
                "kind": "tag", "label": "zz-supply", "credentials": {},
            }).json()["batch_id"]
            _finish(client, batch_id)
        batch = store.load_batch(batch_id)
        assert [row["scenario"] for row in batch["runs"]] == ["zz-one",
                                                              "zz-two"]
        assert all(row["state"] == "done" for row in batch["runs"])
        assert all(row["run_id"] for row in batch["runs"])
        assert batch["status"] == "done"
        assert batch["finished"]
        assert _stub.order == ["zz-one", "zz-two"]
    finally:
        _clean(batch_id)


def test_run_all_takes_every_scenario():
    _seed()
    _stub.order = []
    batch_id = None
    try:
        with TestClient(create_app(_stub, CORPUS)) as client:
            batch_id = client.post("/batches", json={
                "kind": "all", "label": "all", "credentials": {},
            }).json()["batch_id"]
            _finish(client, batch_id)
        batch = store.load_batch(batch_id)
        for name in NAMES:
            assert any(row["scenario"] == name for row in batch["runs"])
    finally:
        _clean(batch_id)


def test_the_stream_announces_which_run_is_live():
    """The panes are re-pointed at that id rather than reimplemented."""
    _seed()
    _stub.order = []
    batch_id = None
    try:
        with TestClient(create_app(_stub, CORPUS)) as client:
            batch_id = client.post("/batches", json={
                "kind": "tag", "label": "zz-supply", "credentials": {},
            }).json()["batch_id"]
            seen = _finish(client, batch_id)
        kinds = [one["event"] for one in seen]
        assert kinds.count("scenario_started") == 2
        assert kinds.count("scenario_finished") == 2
        assert kinds[-1] == "batch_finished"
        first = next(one for one in seen
                     if one["event"] == "scenario_started")
        assert first["scenario"] == "zz-one"
        assert first["run_id"]
        assert first["index"] == 1 and first["of"] == 2
    finally:
        _clean(batch_id)


def test_each_run_in_a_batch_records_its_batch_id():
    _seed()
    _stub.order = []
    batch_id = None
    try:
        with TestClient(create_app(_stub, CORPUS)) as client:
            batch_id = client.post("/batches", json={
                "kind": "tag", "label": "zz-supply", "credentials": {},
            }).json()["batch_id"]
            _finish(client, batch_id)
        batch = store.load_batch(batch_id)
        for row in batch["runs"]:
            assert store.read_result(row["run_id"])["batch_id"] == batch_id
    finally:
        _clean(batch_id)


def test_a_named_app_keeps_a_tag_run_inside_that_app():
    """The chip counts one app. The batch must run that app only.

    An omitted app still runs every scenario with the tag, which is
    what the older callers do.
    """
    folder = store.ROOT / "configs"
    shared = [{"id": "m1",
               "assertion": {"kind": "text_visible", "text": "x"}}]
    one = {
        "goal": "goal for zz-scope-one",
        "start_path": "/",
        "app_url": CORPUS,
        "app": "zz-scope-a",
        "tags": ["zz-scope"],
        "milestones": shared,
    }
    two = dict(one)
    two["goal"] = "goal for zz-scope-two"
    two["app"] = "zz-scope-b"
    batch_ids = []
    try:
        store.save_app("zz-scope-a", {
            "name": "zz-scope-a", "app_url": CORPUS})
        store.save_app("zz-scope-b", {
            "name": "zz-scope-b", "app_url": CORPUS})
        (folder / "zz-scope-one.json").write_text(
            json.dumps(one), encoding="utf-8")
        (folder / "zz-scope-two.json").write_text(
            json.dumps(two), encoding="utf-8")
        _stub.order = []
        with TestClient(create_app(_stub, CORPUS)) as client:
            scoped = client.post("/batches", json={
                "kind": "tag", "label": "zz-scope", "credentials": {},
                "app": "zz-scope-a",
            }).json()["batch_id"]
            batch_ids.append(scoped)
            _finish(client, scoped)
            wide = client.post("/batches", json={
                "kind": "tag", "label": "zz-scope", "credentials": {},
            }).json()["batch_id"]
            batch_ids.append(wide)
            _finish(client, wide)
        scoped_names = [
            row["scenario"] for row in store.load_batch(scoped)["runs"]]
        assert scoped_names == ["zz-scope-one"]
        wide_names = [
            row["scenario"] for row in store.load_batch(wide)["runs"]]
        assert "zz-scope-one" in wide_names
        assert "zz-scope-two" in wide_names
    finally:
        for name in ("zz-scope-one", "zz-scope-two"):
            (store.ROOT / "configs" / f"{name}.json").unlink(missing_ok=True)
        for name in ("zz-scope-a", "zz-scope-b"):
            (store.ROOT / "apps" / f"{name}.json").unlink(missing_ok=True)
        for batch_id in batch_ids:
            batch = store.load_batch(batch_id)
            for row in (batch or {}).get("runs", []):
                if row.get("run_id"):
                    shutil.rmtree(
                        store.ROOT / "runs" / row["run_id"],
                        ignore_errors=True)
            (store.ROOT / "runs" / "batches" / f"{batch_id}.json").unlink(
                missing_ok=True)


def test_a_tag_matching_nothing_is_refused():
    _seed()
    try:
        with TestClient(create_app(_stub, CORPUS)) as client:
            answered = client.post("/batches", json={
                "kind": "tag", "label": "zz-nothing", "credentials": {},
            })
            assert answered.status_code == 422
    finally:
        _clean()


def test_batches_are_listed_and_readable():
    _seed()
    _stub.order = []
    batch_id = None
    try:
        with TestClient(create_app(_stub, CORPUS)) as client:
            batch_id = client.post("/batches", json={
                "kind": "tag", "label": "zz-supply", "credentials": {},
            }).json()["batch_id"]
            _finish(client, batch_id)
            listed = client.get("/batches").json()["batches"]
            one = client.get(f"/batches/{batch_id}").json()
        assert any(row["batch_id"] == batch_id for row in listed)
        assert one["label"] == "zz-supply"
        assert client.get("/batches/zz-nope").status_code == 404
    finally:
        _clean(batch_id)


async def _slow(spec, browser, clients, emit, frames=None):
    import asyncio
    await asyncio.sleep(30)
    return {"stop_reason": "scenario_complete", "verdicts": [], "events": [],
            "totals": {}}


def test_stopping_leaves_the_rest_skipped():
    """Twenty minutes is too long to have no way out."""
    _seed()
    batch_id = None
    try:
        with TestClient(create_app(_slow, CORPUS)) as client:
            batch_id = client.post("/batches", json={
                "kind": "tag", "label": "zz-supply", "credentials": {},
            }).json()["batch_id"]
            assert client.post(f"/batches/{batch_id}/stop").status_code == 200
            _finish(client, batch_id)
        batch = store.load_batch(batch_id)
        assert batch["status"] == "stopped"
        assert any(row["state"] == "skipped" for row in batch["runs"])
    finally:
        _clean(batch_id)


async def _pause(spec, browser, clients, emit, frames=None):
    import asyncio
    _pause.order.append((spec.get("batch_id"), spec.get("scenario")))
    await asyncio.sleep(0.05)
    return {"stop_reason": "scenario_complete", "verdicts": [], "events": [],
            "totals": {}}


def test_two_batches_do_not_interleave():
    """A second batch can be queued at once. Its scenarios wait."""
    _seed()
    _pause.order = []
    first = second = None
    try:
        with TestClient(create_app(_pause, CORPUS)) as client:
            first = client.post("/batches", json={
                "kind": "tag", "label": "zz-supply", "credentials": {},
            }).json()["batch_id"]
            second = client.post("/batches", json={
                "kind": "tag", "label": "zz-supply", "credentials": {},
            }).json()["batch_id"]
            _finish(client, first)
            _finish(client, second)
        assert _pause.order == [
            (first, "zz-one"), (first, "zz-two"),
            (second, "zz-one"), (second, "zz-two"),
        ]
    finally:
        _clean(first)
        _clean(second)


def test_stopping_a_waiting_batch_ends_its_stream():
    """A stop while this batch waits on the lock must end its stream."""
    _seed()
    first = second = None
    try:
        with TestClient(create_app(_slow, CORPUS)) as client:
            # Starlette's TestClient rejects timeout= on the constructor.
            # The default is already 5s; set it so a hung stream fails.
            client.timeout = 5
            first = client.post("/batches", json={
                "kind": "tag", "label": "zz-supply", "credentials": {},
            }).json()["batch_id"]
            second = client.post("/batches", json={
                "kind": "tag", "label": "zz-supply", "credentials": {},
            }).json()["batch_id"]
            time.sleep(0.2)
            stopped = client.post(f"/batches/{second}/stop")
            assert stopped.status_code == 200
            seen = _finish(client, second)
            assert seen[-1]["event"] == "batch_finished"
            assert seen[-1]["status"] == "stopped"
            assert client.post(f"/batches/{first}/stop").status_code == 200
            _finish(client, first)
        saved = store.load_batch(second)
        assert saved["status"] == "stopped"
        assert all(row["state"] == "skipped" for row in saved["runs"])
    finally:
        _clean(first)
        _clean(second)


async def _hold(spec, browser, clients, emit, frames=None):
    import asyncio
    _hold.ready.set()
    await asyncio.sleep(30)
    return {"stop_reason": "scenario_complete", "verdicts": [], "events": [],
            "totals": {}}


def test_a_cancelled_run_is_stopped_not_a_vendor_error():
    """The row in flight is stopped, and its result says so.

    CancelledError used to miss _execute's Exception handler, so the file
    stayed vendor_error and the batch row stayed running.
    """
    _seed()
    _hold.ready = threading.Event()
    batch_id = None
    try:
        with TestClient(create_app(_hold, CORPUS)) as client:
            batch_id = client.post("/batches", json={
                "kind": "tag", "label": "zz-supply", "credentials": {},
            }).json()["batch_id"]
            assert _hold.ready.wait(5)
            assert client.post(f"/batches/{batch_id}/stop").status_code == 200
            _finish(client, batch_id)
            deadline = time.monotonic() + 2
            status = 200
            while time.monotonic() < deadline:
                status = client.post(f"/batches/{batch_id}/stop").status_code
                if status == 404:
                    break
                time.sleep(0.02)
            assert status == 404
        batch = store.load_batch(batch_id)
        by_name = {row["scenario"]: row for row in batch["runs"]}
        assert batch["status"] == "stopped"
        assert by_name["zz-one"]["state"] == "stopped"
        assert by_name["zz-two"]["state"] == "skipped"
        saved = store.read_result(by_name["zz-one"]["run_id"])
        assert saved["stop_reason"] == "stopped"
        assert saved["verdicts"] == []
        assert saved["totals"] == {}
    finally:
        _clean(batch_id)
