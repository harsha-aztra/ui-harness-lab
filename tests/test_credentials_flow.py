"""A credential exists for the length of one request.

The app declares the shape; the panel supplies the values; nothing writes
them down. `without_creds` preserves shape and empties values, which was
right when a scenario declared its own actors -- it would now faithfully
write back the exact vestigial block this design removes. So the write
path deletes the key.
"""

import json
import shutil
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app as module  # noqa: E402
import store  # noqa: E402

APP = "zz-cred-app"
CASE = "zz-cred-case"
CASES = ("zz-cred-one", "zz-cred-two")
PASSWORD = "password-a"
EMAIL = "a@example.test"
SECRET = "secret@example.test"


async def _stub(spec, browser, clients, emit, frames=None):
    return {"stop_reason": "x", "verdicts": [], "events": [], "totals": {}}


def _tagged_case(name: str) -> None:
    (store.ROOT / "configs" / f"{name}.json").write_text(json.dumps({
        "app": APP, "goal": "g", "tags": ["zz-cred"],
        "milestones": [{"id": "m1", "assertion": {"kind": "typed_visible"}}],
    }), encoding="utf-8")


def _drop_tagged_batches() -> None:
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
        if not any(name in names for name in CASES):
            continue
        for row in runs:
            run_id = row.get("run_id")
            if isinstance(run_id, str) and run_id:
                shutil.rmtree(store.ROOT / "runs" / run_id, ignore_errors=True)
        path.unlink(missing_ok=True)


@pytest.fixture
def client():
    store.save_app(APP, {
        "name": APP, "app_url": "https://app.test", "login_path": "/login",
        "entrypoint": "/home", "ui_md": "notes", "actors": ["user_a"],
        "identifier_label": "Work email", "defaults": {"k": 8},
    })
    for name in CASES:
        _tagged_case(name)
    try:
        with TestClient(module.create_app(_stub, "http://127.0.0.1:8767")) as c:
            yield c
    finally:
        _drop_tagged_batches()
        (store.ROOT / "apps" / f"{APP}.json").unlink(missing_ok=True)
        for name in (CASE, *CASES):
            (store.ROOT / "configs" / f"{name}.json").unlink(missing_ok=True)


def _raw(folder: str, name: str) -> str:
    return (store.ROOT / folder / f"{name}.json").read_text("utf-8")


def test_saving_an_app_keeps_no_credential_and_no_value_slots(client):
    saved = client.put(f"/apps/{APP}", json={
        "name": APP, "app_url": "https://app.test",
        "actors": ["user_a"],
        # A hand-written request may send anything. It changes nothing.
        "credentials": {"user_a": {"email": EMAIL, "password": PASSWORD}},
    })
    assert saved.status_code == 200
    raw = _raw("apps", APP)
    leaked = PASSWORD in raw or EMAIL in raw
    assert not leaked, "a credential reached the file"
    back = json.loads(raw)
    assert back["actors"] == ["user_a"]


def test_saving_a_test_case_drops_actors_and_bindings(client):
    saved = client.put(f"/configs/{CASE}", json={
        "app": APP, "goal": "g", "max_steps": 60,
        "milestones": [{"id": "m1", "assertion": {"kind": "typed_visible"}}],
        # Both are vestigial. Blanking them would write them back.
        "actors": {"user_a": {"email": EMAIL, "password": PASSWORD}},
        "bindings": {},
    })
    assert saved.status_code == 200
    raw = _raw("configs", CASE)
    leaked = PASSWORD in raw or EMAIL in raw
    assert not leaked, "a credential reached the file"
    back = json.loads(raw)
    assert "actors" not in back
    assert "bindings" not in back
    # What the test case does own survives.
    assert back["app"] == APP
    assert back["max_steps"] == 60


def test_saving_a_scenario_drops_the_credentials_object(client):
    name = "zz-cred-scenario"
    try:
        saved = client.put(f"/configs/{name}", json={
            "app": APP, "goal": "g",
            "credentials": {"user_a": {"email": SECRET, "password": PASSWORD}},
        })
        assert saved.status_code == 200
        raw = _raw("configs", name)
        leaked = SECRET in raw
        assert not leaked
        back = json.loads(raw)
        assert "credentials" not in back
    finally:
        (store.ROOT / "configs" / f"{name}.json").unlink(missing_ok=True)


def test_a_run_accepts_credentials_without_storing_them(client):
    started = client.post("/runs", json={
        "app": APP, "goal": "g", "actor": "user_a",
        "milestones": [{"id": "m1", "assertion": {"kind": "typed_visible"}}],
        "credentials": {"user_a": {"email": EMAIL, "password": PASSWORD}},
    })
    assert started.status_code in (200, 202)
    run_id = started.json()["run_id"]
    # Written on the run task, after this response. The stream ends
    # once that file and the sentinel are in place.
    client.get(f"/runs/{run_id}/events")
    try:
        raw = (store.ROOT / "runs" / run_id / "result.json").read_text("utf-8")
        leaked = PASSWORD in raw or EMAIL in raw
        assert not leaked, "a credential reached the result"
    finally:
        shutil.rmtree(store.ROOT / "runs" / run_id, ignore_errors=True)


def test_a_run_naming_no_app_is_refused_before_a_browser_opens(client):
    refused = client.post("/runs", json={
        "app": "zz-no-such-app", "goal": "g",
        "milestones": [{"id": "m1", "assertion": {"kind": "typed_visible"}}],
        "credentials": {},
    })
    assert refused.status_code == 422
    assert "zz-no-such-app" in refused.json()["detail"]


def test_a_batch_passes_credentials_to_every_scenario_and_stores_none(client):
    seen = {}

    async def _spy(spec, browser, clients, emit, frames=None):
        seen[spec.get("run_id")] = spec["actors"]
        return {"stop_reason": "x", "verdicts": [], "events": [],
                "totals": {}}

    # Re-create the app with the spy so each scenario's merged spec is
    # captured; the fixture's client uses the inert stub. The batch task
    # runs after the response, so the stream is drained before the client
    # closes -- otherwise `seen` is still empty when the block ends.
    with TestClient(module.create_app(_spy, "http://127.0.0.1:8767")) as spy:
        made = spy.post("/batches", json={
            "kind": "tag", "label": "zz-cred",
            "credentials": {"user_a": {"email": EMAIL,
                                       "password": PASSWORD}},
        })
        assert made.status_code in (200, 202)
        spy.get(f"/batches/{made.json()['batch_id']}/events")
    assert len(seen) == 2
    for actors in seen.values():
        assert actors["user_a"]["password"] == PASSWORD
    for run_id in seen:
        raw = (store.ROOT / "runs" / run_id / "result.json").read_text("utf-8")
        leaked = PASSWORD in raw or EMAIL in raw
        assert not leaked, "a credential reached the result"
    for path in (store.ROOT / "runs" / "batches").glob("*.json"):
        raw = path.read_text("utf-8")
        leaked = PASSWORD in raw or EMAIL in raw
        assert not leaked, "a credential reached the batch file"


def _drop_batches_naming(*names: str) -> None:
    folder = store.ROOT / "runs" / "batches"
    if not folder.is_dir():
        return
    for path in list(folder.glob("*.json")):
        try:
            body = json.loads(path.read_text("utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        runs = body.get("runs") or []
        cited = [row.get("scenario") for row in runs]
        if not any(name in cited for name in names):
            continue
        for row in runs:
            run_id = row.get("run_id")
            if isinstance(run_id, str) and run_id:
                shutil.rmtree(store.ROOT / "runs" / run_id, ignore_errors=True)
        path.unlink(missing_ok=True)


def test_a_batch_drops_a_switch_the_app_did_not_declare(client):
    """The file keeps the stale verb. The spec the runner sees does not."""
    name = "zz-cred-switch"
    before = [
        {"verb": "reload"},
        {"verb": "switch_actor", "actor": "user_a"},
        {"verb": "switch_actor", "actor": "user_zz"},
    ]
    (store.ROOT / "configs" / f"{name}.json").write_text(json.dumps({
        "app": APP, "goal": "g", "tags": ["zz-switch"],
        "milestones": [{
            "id": "m1", "assertion": {"kind": "typed_visible"},
            "before": before,
        }],
    }), encoding="utf-8")
    seen = {}

    async def _spy(spec, browser, clients, emit, frames=None):
        seen["milestones"] = spec.get("milestones")
        return {"stop_reason": "x", "verdicts": [], "events": [],
                "totals": {}}

    try:
        with TestClient(module.create_app(_spy, "http://127.0.0.1:8767")) as spy:
            made = spy.post("/batches", json={
                "kind": "tag", "label": "zz-switch", "credentials": {},
            })
            assert made.status_code in (200, 202)
            spy.get(f"/batches/{made.json()['batch_id']}/events")
        verbs = seen["milestones"][0]["before"]
        assert {"verb": "reload"} in verbs
        assert {"verb": "switch_actor", "actor": "user_a"} in verbs
        assert {"verb": "switch_actor", "actor": "user_zz"} not in verbs
        saved = json.loads(
            (store.ROOT / "configs" / f"{name}.json").read_text("utf-8"),
        )
        assert saved["milestones"][0]["before"] == before
    finally:
        (store.ROOT / "configs" / f"{name}.json").unlink(missing_ok=True)
        _drop_batches_naming(name)


def test_a_run_drops_a_switch_the_app_did_not_declare(client):
    seen = {}

    async def _spy(spec, browser, clients, emit, frames=None):
        seen["milestones"] = spec.get("milestones")
        return {"stop_reason": "x", "verdicts": [], "events": [],
                "totals": {}}

    run_id = ""
    with TestClient(module.create_app(_spy, "http://127.0.0.1:8767")) as spy:
        started = spy.post("/runs", json={
            "app": APP, "goal": "g", "actor": "user_a",
            "milestones": [{
                "id": "m1",
                "assertion": {"kind": "typed_visible"},
                "before": [
                    {"verb": "reload"},
                    {"verb": "switch_actor", "actor": "user_zz"},
                ],
            }],
            "credentials": {},
        })
        assert started.status_code in (200, 202)
        run_id = started.json()["run_id"]
        spy.get(f"/runs/{run_id}/events")
    try:
        verbs = seen["milestones"][0]["before"]
        assert verbs == [{"verb": "reload"}]
    finally:
        shutil.rmtree(store.ROOT / "runs" / run_id, ignore_errors=True)
