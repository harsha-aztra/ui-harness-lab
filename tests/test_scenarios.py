"""Scenarios are saved, listed and reloaded -- without their credentials.

Saving was already there and was write-only: nothing listed what had been
saved and nothing loaded one back, so the Setup form was retyped every run.
"""

import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402

CORPUS = "http://127.0.0.1:8767"
EMAIL = "user_a@example.test"
PASSWORD = "password-a"


async def _stub(spec, browser, clients, emit, frames=None):
    return {
        "stop_reason": "scenario_complete",
        "verdicts": [],
        "events": [],
        "totals": {},
    }


def _spec() -> dict:
    return {
        "goal": "place an order",
        "app_url": CORPUS,
        "k": 8,
        "actor": "user_a",
        "actors": {
            "user_a": {"email": EMAIL, "password": PASSWORD},
            "user_b": {"email": "b@example.test", "password": "password-b"},
        },
        "milestones": [],
    }


def _client():
    return TestClient(create_app(_stub, CORPUS))


def _cleanup(*names: str) -> None:
    for name in names:
        (ROOT / "configs" / f"{name}.json").unlink(missing_ok=True)


def test_saved_scenarios_are_listed():
    _cleanup("zz-one", "zz-two")
    try:
        with _client() as client:
            client.put("/configs/zz-one", json=_spec())
            client.put("/configs/zz-two", json=_spec())
            names = client.get("/configs").json()["names"]
        assert "zz-one" in names
        assert "zz-two" in names
        assert names == sorted(names)
    finally:
        _cleanup("zz-one", "zz-two")


def test_a_file_that_is_not_a_scenario_is_not_listed():
    stray = ROOT / "configs" / "Not A Scenario.json"
    notes = ROOT / "configs" / "zz-notes.txt"
    stray.write_text("{}", encoding="utf-8")
    notes.write_text("hello", encoding="utf-8")
    try:
        with _client() as client:
            names = client.get("/configs").json()["names"]
        assert "Not A Scenario" not in names
        assert "zz-notes" not in names
    finally:
        stray.unlink(missing_ok=True)
        notes.unlink(missing_ok=True)


def test_credentials_never_reach_the_file():
    """configs/ is tracked by git.

    Saving a scenario the obvious way would write a live password into a
    file that gets committed. The strip is server-side, so it holds for a
    hand-written PUT too, not only for the form that knows better.
    """
    _cleanup("zz-creds")
    try:
        with _client() as client:
            stored = client.put("/configs/zz-creds", json=_spec())
            assert stored.status_code == 200
            raw = (ROOT / "configs" / "zz-creds.json").read_text("utf-8")
            leaked = PASSWORD in raw or EMAIL in raw
            assert not leaked, "a credential reached the file"
            back = client.get("/configs/zz-creds").json()
            # The app owns actors. Blanking this block would write it
            # back; the scenario write deletes it.
            assert "actors" not in back
            assert back["goal"] == "place an order"
            assert json.loads(raw)["actor"] == "user_a"
    finally:
        _cleanup("zz-creds")


def test_a_test_case_with_neither_app_nor_url_is_refused():
    body = _spec()
    body.pop("app_url")
    with _client() as client:
        refused = client.put("/configs/zz-neither", json=body)
        assert refused.status_code == 422
    assert not (ROOT / "configs" / "zz-neither.json").exists()


def test_a_blank_app_is_refused_even_with_a_url():
    body = _spec()
    body["app"] = "   "
    with _client() as client:
        refused = client.put("/configs/zz-blank-app", json=body)
        assert refused.status_code == 422
    assert not (ROOT / "configs" / "zz-blank-app.json").exists()


def test_a_named_app_must_be_one_load_app_can_find():
    _cleanup("zz-named-case")
    app_file = ROOT / "apps" / "zz-named.json"
    app_file.unlink(missing_ok=True)
    body = _spec()
    body["app"] = "zz-named"
    try:
        with _client() as client:
            refused = client.put("/configs/zz-named-case", json=body)
            assert refused.status_code == 422
            assert "zz-named" in refused.text
            assert not (ROOT / "configs" / "zz-named-case.json").exists()
            made = client.put("/apps/zz-named", json={
                "name": "zz-named",
                "app_url": CORPUS,
                "actors": ["user_a"],
            })
            assert made.status_code == 200
            saved = client.put("/configs/zz-named-case", json=body)
            assert saved.status_code == 200
            assert client.get("/configs/zz-named-case").json()["app"] == "zz-named"
    finally:
        _cleanup("zz-named-case")
        app_file.unlink(missing_ok=True)


def test_a_bad_name_is_still_refused():
    with _client() as client:
        assert client.put("/configs/Bad Name", json=_spec()).status_code == 422
        # Percent-encoded, so it reaches the handler instead of being
        # collapsed by the client before it is sent.
        climb = client.get("/configs/%2e%2e%2f%2e%2e%2fsecrets")
        assert climb.status_code in (404, 422)
        assert client.get("/configs/..secrets").status_code == 422
        assert client.put("/configs/x", content=b"not json").status_code == 422
    assert not (ROOT / "configs" / "Bad Name.json").exists()
    assert not (ROOT / "configs" / "x.json").exists()
