"""A vendor failure must be visible, not a feed that silently stops.

The lab exists to watch a loop. An invisible crash is its worst failure mode:
before this, a 401 from a missing OPENROUTER_API_KEY propagated out of the
background task, `_settle` logged only the exception class name, and the SSE
stream just ended with no indication of why.
"""

import json

import httpx
import pytest
from clients import JevClient
from fastapi.testclient import TestClient

CORPUS = "http://127.0.0.1:8767"


def _spec():
    return {
        "goal": "fail loudly",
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


def _sse_events(body: bytes) -> list[dict]:
    out = []
    for line in body.decode("utf-8").splitlines():
        if line.startswith("data: "):
            out.append(json.loads(line[len("data: "):]))
    return out


async def _explodes(_spec_arg, _browser, _clients, _emit, _frames=None):
    raise httpx.HTTPStatusError(
        "401 Unauthorized",
        request=httpx.Request("POST", "https://openrouter.ai/api/v1/systemone"),
        response=httpx.Response(401),
    )


def test_a_vendor_failure_reaches_the_feed():
    import app as lab

    with TestClient(lab.create_app(_explodes, CORPUS)) as client:
        started = client.post("/runs", json=_spec())
        assert started.status_code == 200
        run_id = started.json()["run_id"]
        stream = client.get(f"/runs/{run_id}/events")
        events = _sse_events(stream.content)

    assert events, "the feed ended with no events at all"
    last = events[-1]
    assert last["node"] == "error"
    assert last["payload"]["stop_reason"] == "vendor_error"
    assert "HTTPStatusError" in last["payload"]["detail"]


def test_the_error_event_is_scrubbed_like_every_other():
    """The detail string is vendor text; it must not carry a secret."""
    import app as lab

    async def _leaks(_spec_arg, _browser, _clients, _emit):
        raise RuntimeError("rejected for user_a@example.test / password-a")

    with TestClient(lab.create_app(_leaks, CORPUS)) as client:
        started = client.post("/runs", json=_spec())
        run_id = started.json()["run_id"]
        stream = client.get(f"/runs/{run_id}/events")
        events = _sse_events(stream.content)

    detail = events[-1]["payload"]["detail"]
    assert "password-a" not in detail
    assert "user_a@example.test" not in detail


async def test_a_selector_loop_explains_itself(monkeypatch):
    """NotImplementedError from inside Playwright explains nothing.

    uvicorn hands Windows a SelectorEventLoop whenever it supervises a
    subprocess (--reload, --workers), and the Playwright driver is one.
    """
    import app as lab

    class _Unstartable:
        async def start(self):
            raise NotImplementedError

    monkeypatch.setattr(lab, "async_playwright", lambda: _Unstartable())
    with pytest.raises(RuntimeError) as caught:
        await lab._start_playwright()
    assert "SelectorEventLoop" in str(caught.value)
    assert "--reload" in str(caught.value)


def test_reload_is_refused_with_a_reason(monkeypatch):
    import app as lab

    monkeypatch.setattr(lab.sys, "argv", ["app.py", "--reload"])
    with pytest.raises(SystemExit) as caught:
        lab.main()
    assert "SelectorEventLoop" in str(caught.value)


def _jev(payload: dict) -> JevClient:
    def handler(_request):
        return httpx.Response(200, json=payload)

    return JevClient(transport=httpx.MockTransport(handler))


def _body() -> dict:
    return {
        "state": {"page": {}},
        "questions": {
            "operation": {"criteria": {"CLICK": "Click a control"}},
            "click_target": {"criteria": {"e1": "Save"}},
        },
    }


def test_a_malformed_envelope_raises_value_error_not_key_error():
    """Match the contract _text_from_response already honours."""
    with pytest.raises(ValueError):
        _jev({"usage": {}}).choose(_body())


def test_a_missing_answer_raises_value_error():
    answers = {"operation": {"choice": "CLICK", "confidence": 1}}
    with pytest.raises(ValueError):
        _jev({"answers": answers}).choose(_body())
