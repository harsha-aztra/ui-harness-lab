"""Test cases arrive as JSON from somewhere else.

The skill that writes them should not have to know where the lab keeps its
files, and an author working in the app's own repo cannot write into this
one. So the lab takes JSON -- one test case or a whole set.
"""

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app as module  # noqa: E402
import store  # noqa: E402

APP = "zz-imp-app"
NAMES = ("zz-imp-one", "zz-imp-two")
PASSWORD = "password-a"


async def _stub(spec, browser, clients, emit, frames=None):
    return {"stop_reason": "x", "verdicts": [], "events": [], "totals": {}}


def _case(name: str) -> dict:
    return {
        "name": name,
        "app": APP,
        "goal": "do the thing",
        "start_path": "/x",
        "tags": ["zz-imp"],
        "milestones": [{"id": "m1", "description": "it happened",
                        "hint": "press the thing",
                        "assertion": {"kind": "infer", "text": "did it?"}}],
    }


@pytest.fixture
def client():
    store.save_app(APP, {"name": APP, "app_url": "https://app.test",
                         "actors": ["user_a"], "defaults": {}})
    try:
        with TestClient(module.create_app(_stub, "http://127.0.0.1:8767")) as c:
            yield c
    finally:
        (store.ROOT / "apps" / f"{APP}.json").unlink(missing_ok=True)
        for one in NAMES:
            (store.ROOT / "configs" / f"{one}.json").unlink(missing_ok=True)


def _saved(name: str) -> dict:
    raw = (store.ROOT / "configs" / f"{name}.json").read_text("utf-8")
    return json.loads(raw)


def test_a_whole_set_arrives_at_once(client):
    answered = client.post("/configs/import", json={
        "testcases": [_case(NAMES[0]), _case(NAMES[1])],
    })
    assert answered.status_code == 200
    body = answered.json()
    assert sorted(body["saved"]) == sorted(NAMES)
    assert body["skipped"] == []
    assert _saved(NAMES[0])["goal"] == "do the thing"
    # The name is the filename, not a field inside the test case.
    assert "name" not in _saved(NAMES[0])


def test_a_bare_list_is_accepted_too(client):
    answered = client.post("/configs/import", json=[_case(NAMES[0])])
    assert answered.status_code == 200
    assert answered.json()["saved"] == [NAMES[0]]


def test_a_single_object_is_accepted_too(client):
    answered = client.post("/configs/import", json=_case(NAMES[0]))
    assert answered.status_code == 200
    assert answered.json()["saved"] == [NAMES[0]]


def test_an_existing_test_case_is_never_silently_replaced(client):
    client.post("/configs/import", json=[_case(NAMES[0])])
    second = _case(NAMES[0])
    second["goal"] = "something else entirely"
    answered = client.post("/configs/import", json=[second])
    assert answered.status_code == 200
    assert answered.json()["saved"] == []
    assert answered.json()["skipped"][0]["name"] == NAMES[0]
    assert "exists" in answered.json()["skipped"][0]["why"]
    assert _saved(NAMES[0])["goal"] == "do the thing"


def test_replacing_is_possible_but_has_to_be_asked_for(client):
    client.post("/configs/import", json=[_case(NAMES[0])])
    second = _case(NAMES[0])
    second["goal"] = "something else entirely"
    answered = client.post(
        "/configs/import?replace=true", json=[second],
    )
    assert answered.json()["saved"] == [NAMES[0]]
    assert _saved(NAMES[0])["goal"] == "something else entirely"


def test_one_bad_test_case_does_not_lose_the_good_ones(client):
    broken = _case("Zz Not A Name")
    answered = client.post("/configs/import", json={
        "testcases": [_case(NAMES[0]), broken, _case(NAMES[1])],
    })
    body = answered.json()
    assert sorted(body["saved"]) == sorted(NAMES)
    assert len(body["skipped"]) == 1
    assert "name" in body["skipped"][0]["why"]


def test_a_test_case_with_no_milestones_is_refused(client):
    thin = _case(NAMES[0])
    thin["milestones"] = []
    answered = client.post("/configs/import", json=[thin])
    assert answered.json()["saved"] == []
    assert "milestone" in answered.json()["skipped"][0]["why"]


def test_an_unknown_app_is_refused_before_it_is_written(client):
    stray = _case(NAMES[0])
    stray["app"] = "zz-no-such-app"
    answered = client.post("/configs/import", json=[stray])
    assert answered.json()["saved"] == []
    assert "app" in answered.json()["skipped"][0]["why"]
    assert not (store.ROOT / "configs" / f"{NAMES[0]}.json").is_file()


def test_a_credential_in_an_imported_file_never_reaches_disk(client):
    loaded = _case(NAMES[0])
    loaded["actors"] = {"user_a": {"email": "a@x.test",
                                   "password": PASSWORD}}
    loaded["credentials"] = {"user_a": {"password": PASSWORD}}
    client.post("/configs/import", json=[loaded])
    raw = (store.ROOT / "configs" / f"{NAMES[0]}.json").read_text("utf-8")
    leaked = PASSWORD in raw
    assert not leaked, "a credential reached the file"
    assert "actors" not in json.loads(raw)
