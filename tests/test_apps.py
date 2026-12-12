"""The app's details belong to the app, not to every test against it.

The same 11k implementation doc, the same app_url and the same login_path
were copied into every scenario file, and localStorage keyed credentials by
SCENARIO, so switching scenario meant retyping the password.
"""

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
PASSWORD = "password-a"

ENV = {
    "name": "zz-env",
    "app_url": "https://app.test",
    "login_path": "/signin",
    "ui_md": "The table is at the bottom.",
    "actors": {"user_a": {"email": "user_a@example.test",
                          "password": PASSWORD}},
}


async def _stub(spec, browser, clients, emit, frames=None):
    _stub.seen = dict(spec)
    return {"stop_reason": "scenario_complete", "verdicts": [], "events": [],
            "totals": {}}


def _spec(**over) -> dict:
    body = {
        "goal": "place an order",
        "start_path": "/orders",
        "app": "zz-env",
        "milestones": [{"id": "m1",
                        "assertion": {"kind": "text_visible", "text": "x"}}],
    }
    body.update(over)
    return body


def _cleanup(run_id=None) -> None:
    (store.ROOT / "apps" / "zz-env.json").unlink(missing_ok=True)
    if run_id:
        shutil.rmtree(store.ROOT / "runs" / run_id, ignore_errors=True)


def test_an_app_saves_and_loads_without_its_password():
    _cleanup()
    try:
        with TestClient(create_app(_stub, CORPUS)) as client:
            saved = client.put("/apps/zz-env", json=ENV)
            assert saved.status_code == 200
            raw = (store.ROOT / "apps" / "zz-env.json").read_text(
                "utf-8")
            leaked = PASSWORD in raw
            assert not leaked, "a credential reached the file"
            back = client.get("/apps/zz-env").json()
            assert back["app_url"] == "https://app.test"
            assert back["actors"]["user_a"] == {"email": "", "password": ""}
            assert "zz-env" in client.get("/apps").json()["names"]
    finally:
        _cleanup()


def test_a_run_takes_the_app_details_from_its_app():
    _cleanup()
    run_id = None
    try:
        with TestClient(create_app(_stub, CORPUS)) as client:
            client.put("/apps/zz-env", json=ENV)
            run_id = client.post("/runs", json=_spec()).json()["run_id"]
            client.get(f"/runs/{run_id}/events")
        seen = _stub.seen
        assert seen["app_url"] == "https://app.test"
        assert seen["login_path"] == "/signin"
        assert seen["ui_md"] == "The table is at the bottom."
        assert seen["start_path"] == "/orders"
    finally:
        _cleanup(run_id)


def test_a_missing_app_is_refused_before_a_browser_opens():
    """Failing halfway through a twenty-minute batch because a scenario
    points at a deleted app is the worst version of this."""
    _cleanup()
    with TestClient(create_app(_stub, CORPUS)) as client:
        answered = client.post("/runs", json=_spec(app="zz-gone"))
        assert answered.status_code == 422
        assert "zz-gone" in answered.text


def test_a_run_with_neither_app_nor_url_is_refused():
    body = _spec()
    body.pop("app")
    with TestClient(create_app(_stub, CORPUS)) as client:
        answered = client.post("/runs", json=body)
        assert answered.status_code == 422


def test_a_blank_app_with_a_url_still_runs():
    """Whitespace is not a name. The url is what makes the spec runnable."""
    run_id = None
    try:
        with TestClient(create_app(_stub, CORPUS)) as client:
            body = _spec(app="   ", app_url=CORPUS)
            run_id = client.post("/runs", json=body).json()["run_id"]
            client.get(f"/runs/{run_id}/events")
        assert _stub.seen["app_url"] == CORPUS
    finally:
        _cleanup(run_id)


def test_a_spec_without_an_app_still_runs():
    """Scenarios written before apps existed carry their own
    app_url; they keep working until Task 8 migrates them."""
    run_id = None
    try:
        with TestClient(create_app(_stub, CORPUS)) as client:
            body = _spec(app_url=CORPUS)
            body.pop("app")
            run_id = client.post("/runs", json=body).json()["run_id"]
            client.get(f"/runs/{run_id}/events")
        assert _stub.seen["app_url"] == CORPUS
    finally:
        _cleanup(run_id)
