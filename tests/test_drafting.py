"""A goal in, a milestone list out.

jev-ultrafast takes a URL and a sentence. This lab has to grade as well as
act, so it needs milestones too -- but hand-authoring them as JSON is the
same ask as hand-authoring bindings: it makes the operator do the machine's
work. The small model drafts them from the goal; the operator edits.
"""

import json
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402
from clients import Planner  # noqa: E402

CORPUS = "http://127.0.0.1:8767"

DRAFT = [
    {
        "id": "m1",
        "description": "live recommendations are on screen",
        "assertion": {"kind": "infer", "text": "Rows of real data show."},
    },
    {
        "id": "m2",
        "description": "a row was edited",
        "assertion": {"kind": "typed_visible"},
    },
    {
        "id": "m3",
        "description": "the edit survived a reload",
        "assertion": {"kind": "typed_visible"},
        "before": [{"verb": "reload"}],
    },
]


def _answers(body: str):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "choices": [{"message": {"content": body}}],
        })

    return httpx.MockTransport(handler)


def test_the_planner_returns_usable_milestones():
    planner = Planner(
        transport=_answers(json.dumps({"milestones": DRAFT})),
    )
    drafted = planner.milestones("edit a row and save it", "")
    assert [one["id"] for one in drafted] == ["m1", "m2", "m3"]
    assert drafted[1]["assertion"]["kind"] == "typed_visible"
    assert drafted[2]["before"] == [{"verb": "reload"}]
    # Every draft must survive the server's own admission check.
    for one in drafted:
        assert isinstance(one.get("hint"), str)


def test_a_draft_that_is_not_a_list_is_refused():
    planner = Planner(transport=_answers(json.dumps({"milestones": "soon"})))
    with pytest.raises(ValueError, match="milestones"):
        planner.milestones("edit a row", "")


def test_a_draft_missing_an_assertion_is_refused():
    bad = [{"id": "m1", "description": "x"}]
    planner = Planner(transport=_answers(json.dumps({"milestones": bad})))
    with pytest.raises(ValueError, match="assertion"):
        planner.milestones("edit a row", "")


async def _stub(spec, browser, clients, emit, frames=None):
    return {
        "stop_reason": "scenario_complete",
        "verdicts": [],
        "events": [],
        "totals": {},
    }


def test_the_endpoint_drafts_and_the_result_is_runnable(monkeypatch):
    """What it hands back has to be something POST /runs will accept."""
    import app as lab

    class _Planner:
        def milestones(self, goal, ui_md):
            self.asked = (goal, ui_md)
            return [dict(one, hint=one["description"]) for one in DRAFT]

    drafter = _Planner()
    monkeypatch.setattr(lab, "_drafter", lambda: drafter)
    with TestClient(lab.create_app(_stub, CORPUS)) as client:
        answered = client.post("/milestones", json={
            "goal": "edit a row and save it",
            "ui_md": "there is a grid",
        })
        assert answered.status_code == 200
        drafted = answered.json()["milestones"]
        assert len(drafted) == 3
        assert drafter.asked == ("edit a row and save it", "there is a grid")
        started = client.post("/runs", json={
            "app_url": CORPUS,
            "goal": "edit a row and save it",
            "start_path": "/",
            "milestones": drafted,
        })
        assert started.status_code == 200


def test_the_endpoint_needs_a_goal():
    with TestClient(create_app(_stub, CORPUS)) as client:
        assert client.post("/milestones", json={}).status_code == 422
        assert client.post(
            "/milestones", json={"goal": "   "},
        ).status_code == 422
