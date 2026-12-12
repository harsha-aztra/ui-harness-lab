import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

CORPUS = "http://127.0.0.1:8767"
ROOT = Path(__file__).resolve().parents[1]
NODE = "observe"


def _leaked(spec) -> list[str]:
    found = []
    for actor in (spec.get("actors") or {}).values():
        found.append(actor.get("email") or "")
        found.append(actor.get("password") or "")
    return found


async def _stub(spec, browser, clients, emit, frames=None):
    event = {
        "run_id": "stub",
        "tick": 1,
        "node": NODE,
        "payload": {"marker": "visible", "leaked": _leaked(spec)},
        "ts": "2026-09-28T00:00:00+00:00",
    }
    emit(event)
    return {
        "stop_reason": "scenario_complete",
        "verdicts": [],
        "events": [event],
        "totals": {},
    }


def _texts(value):
    if isinstance(value, str):
        yield value
        return
    if isinstance(value, dict):
        for item in value.values():
            yield from _texts(item)
    if isinstance(value, list):
        for item in value:
            yield from _texts(item)


def _sse_event(body: bytes) -> dict:
    for line in body.decode("utf-8").splitlines():
        if line.startswith("data: "):
            return json.loads(line[len("data: "):])
    raise AssertionError("sse body has no data event")


def _spec():
    return {
        "goal": "TYPESAFE_API_KEY must stay off the wire",
        "app_url": CORPUS,
        "start_path": "/",
        "actor": "user_a",
        "actors": {
            "user_a": {
                "email": "user_a@example.test",
                "password": "password-a",
            },
        },
        "bindings": {},
        "milestones": [{
            "id": "saved",
            "description": "saved",
            "hint": "",
            "assertion": {"kind": "text_visible", "text": "kept"},
            "before": [],
        }],
        "ui_md": "",
        "k": 8,
        "text_trim": 6000,
        "max_steps": 40,
        "per_milestone_steps": 8,
        "headed": False,
    }


def test_configs_run_and_sse_hide_the_spec(monkeypatch):
    sentinel = "or-key-sentinel-9f3c"
    monkeypatch.setenv("OPENROUTER_API_KEY", sentinel)
    import app as lab

    demo = ROOT / "configs" / "demo.json"
    bad = ROOT / "configs" / "bad_name.json"
    demo.unlink(missing_ok=True)
    saved = {"goal": "place an order", "k": 8, "app_url": CORPUS}
    try:
        with TestClient(lab.create_app(_stub, CORPUS)) as client:
            page = client.get("/")
            assert page.status_code == 200
            assert b"Harness lab" in page.content
            assert sentinel.encode() not in page.content
            assert client.get("/static/tokens.css").status_code == 200
            brand = client.get("/static/brand/lockup.svg")
            assert brand.status_code == 200
            assert client.get("/static/index.html").status_code == 404

            rejected = client.put("/configs/bad_name", json=saved)
            assert rejected.status_code == 422
            assert not bad.exists()

            stored = client.put("/configs/demo", json=saved)
            assert stored.status_code == 200
            assert client.get("/configs/demo").json() == saved
            assert json.loads(demo.read_text(encoding="utf-8")) == saved

            started = client.post("/runs", json=_spec())
            assert started.status_code == 200
            run_id = started.json()["run_id"]
            assert run_id
            events = client.get(f"/runs/{run_id}/events")
            assert events.headers["content-type"].startswith("text/event-stream")
            body = events.content
            assert NODE.encode() in body
            assert b"TYPESAFE_API_KEY" not in body
            assert b"password-a" not in body
            assert b"user_a@example.test" not in body
            event = _sse_event(body)
            assert event["run_id"] == run_id
    finally:
        demo.unlink(missing_ok=True)


def test_short_password_is_absent_from_the_trace():
    import app as lab

    spec = _spec()
    spec["actors"] = {
        "user_a": {
            "email": "short-user@example.test",
            "password": "ab",
        },
        "user_b": {
            "email": "long-user-9f3c@example.test",
            "password": "pw-unique-9f3c",
        },
    }
    with TestClient(lab.create_app(_stub, CORPUS)) as client:
        started = client.post("/runs", json=spec)
        assert started.status_code == 200
        run_id = started.json()["run_id"]
        body = client.get(f"/runs/{run_id}/events").content
    event = _sse_event(body)
    assert event["run_id"] == run_id
    assert b'"ab"' not in body
    assert b"pw-unique-9f3c" not in body
    assert b"short-user@example.test" not in body
    assert b"long-user-9f3c@example.test" not in body


def test_quoted_password_does_not_break_the_trace():
    import app as lab

    password = 'a:b"c'
    spec = _spec()
    spec["actors"] = {
        "user_a": {
            "email": "quote-user@example.test",
            "password": password,
        },
    }
    with TestClient(lab.create_app(_stub, CORPUS)) as client:
        started = client.post("/runs", json=spec)
        assert started.status_code == 200
        run_id = started.json()["run_id"]
        body = client.get(f"/runs/{run_id}/events").content
    event = _sse_event(body)
    assert event["run_id"] == run_id
    assert password not in body.decode("utf-8")
    assert all(password not in item for item in _texts(event))


def test_short_vendor_key_is_absent_from_the_trace(monkeypatch):
    import app as lab

    monkeypatch.setenv("TYPESAFE_API_KEY", "xy")

    async def stub(spec, browser, clients, emit, frames=None):
        event = {
            "run_id": "stub",
            "tick": 1,
            "node": NODE,
            "payload": {"marker": "visible", "token": "xy"},
            "ts": "2026-09-28T00:00:00+00:00",
        }
        emit(event)
        return {
            "stop_reason": "scenario_complete",
            "verdicts": [],
            "events": [event],
            "totals": {},
        }

    with TestClient(lab.create_app(stub, CORPUS)) as client:
        started = client.post("/runs", json=_spec())
        assert started.status_code == 200
        run_id = started.json()["run_id"]
        body = client.get(f"/runs/{run_id}/events").content
    event = _sse_event(body)
    assert event["run_id"] == run_id
    assert "xy" not in body.decode("utf-8")
    assert all("xy" not in item for item in _texts(event))


def test_bad_milestone_items_are_rejected():
    import app as lab

    async def stub(spec, browser, clients, emit, frames=None):
        raise AssertionError("runner must not start")

    bad = (
        [{"id": "m", "assertion": {}}],
        [{
            "id": "m",
            "assertion": {"kind": "text_visible"},
            "before": "reload",
        }],
        [None],
        [{}],
    )
    with TestClient(lab.create_app(stub, CORPUS)) as client:
        for milestones in bad:
            spec = _spec()
            spec["milestones"] = milestones
            started = client.post("/runs", json=spec)
            assert started.status_code == 422
    spec = _spec()
    spec["milestones"] = [{
        "id": "m",
        "description": "d",
        "hint": "h",
        "assertion": {"kind": "text_visible", "text": "Save"},
        "before": [],
    }]
    with TestClient(lab.create_app(_stub, CORPUS)) as client:
        started = client.post("/runs", json=spec)
        assert started.status_code == 200


def test_empty_milestones_are_rejected():
    import app as lab

    async def stub(spec, browser, clients, emit, frames=None):
        raise AssertionError("runner must not start")

    spec = _spec()
    spec["milestones"] = []
    with TestClient(lab.create_app(stub, CORPUS)) as client:
        started = client.post("/runs", json=spec)
    assert started.status_code == 422


def test_module_does_not_expose_an_asgi_app():
    import app as lab

    assert "app" not in lab.__dict__


def test_main_refuses_any_host_but_loopback(monkeypatch):
    import app as lab

    def refuse(*_args, **_kwargs):
        raise AssertionError("uvicorn should not start")

    monkeypatch.setattr(lab.uvicorn, "run", refuse)
    monkeypatch.setattr(sys, "argv", ["app", "--host", "0.0.0.0"])
    with pytest.raises(SystemExit):
        lab.main()


def test_main_binds_loopback_on_8765(monkeypatch):
    import app as lab

    seen = {}

    def fake_run(target, **kwargs):
        seen["target"] = target
        seen["kwargs"] = kwargs

    monkeypatch.setattr(lab.uvicorn, "run", fake_run)
    monkeypatch.setattr(sys, "argv", ["app"])
    lab.main()
    assert seen["kwargs"] == {"host": "127.0.0.1", "port": 8765}
