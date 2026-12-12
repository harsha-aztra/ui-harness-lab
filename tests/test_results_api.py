"""app.py:270 discarded the runner's return value.

run_journey computed stop_reason, verdicts and totals and handed them back;
_execute threw them away. 962 run directories hold stills and traces and no
record of whether any of them passed.
"""

import hashlib
import shutil
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app as module  # noqa: E402
import store  # noqa: E402
from app import create_app  # noqa: E402

CORPUS = "http://127.0.0.1:8767"
EMAIL = "user_a@example.test"
PASSWORD = "password-a"

RESULT = {
    "stop_reason": "scenario_complete",
    "verdicts": [{"id": "m1", "verdict": "MET", "detail": "row appeared",
                  "unproven": False}],
    "events": [],
    "totals": {"ticks": 3, "jev_calls": 4, "slm_calls": 1, "tokens": 90,
               "text_bytes": 100, "wall_clock_ms": 1000},
}


async def _stub(spec, browser, clients, emit, frames=None):
    return dict(RESULT)


async def _explodes(spec, browser, clients, emit, frames=None):
    raise RuntimeError("vendor said no")


def _hold_app() -> None:
    """The run names zz-env, so the file has to exist before POST /runs."""
    store.save_app("zz-env", {
        "name": "zz-env",
        "app_url": CORPUS,
        "login_path": "/",
        "ui_md": "",
    })


def _spec() -> dict:
    _hold_app()
    return {
        "app_url": CORPUS,
        "goal": "place an order",
        "start_path": "/",
        "scenario": "zz-alpha",
        "app": "zz-env",
        "tags": ["supply"],
        "actors": {"user_a": {"email": EMAIL, "password": PASSWORD}},
        "milestones": [{"id": "m1",
                        "assertion": {"kind": "text_visible", "text": "x"}}],
    }


def _drain(client, run_id) -> None:
    client.get(f"/runs/{run_id}/events")


def _drop(run_id) -> None:
    shutil.rmtree(store.ROOT / "runs" / run_id, ignore_errors=True)
    (store.ROOT / "apps" / "zz-env.json").unlink(missing_ok=True)


def test_a_finished_run_leaves_a_result():
    with TestClient(create_app(_stub, CORPUS)) as client:
        run_id = client.post("/runs", json=_spec()).json()["run_id"]
        _drain(client, run_id)
    try:
        body = store.read_result(run_id)
        assert body is not None, "the run left no result.json"
        assert body["stop_reason"] == "scenario_complete"
        assert body["scenario"] == "zz-alpha"
        assert body["app"] == "zz-env"
        assert body["tags"] == ["supply"]
        assert body["batch_id"] is None
        assert body["verdicts"][0]["verdict"] == "MET"
        assert body["totals"]["jev_calls"] == 4
        assert body["started"] and body["finished"]
    finally:
        _drop(run_id)


def test_a_run_that_explodes_still_leaves_a_result():
    """A run that vanishes without a trace is the worst failure mode."""
    with TestClient(create_app(_explodes, CORPUS)) as client:
        run_id = client.post("/runs", json=_spec()).json()["run_id"]
        _drain(client, run_id)
    try:
        body = store.read_result(run_id)
        assert body is not None
        assert body["stop_reason"] == "vendor_error"
        assert body["verdicts"] == []
    finally:
        _drop(run_id)


def test_no_credential_reaches_the_result():
    with TestClient(create_app(_stub, CORPUS)) as client:
        run_id = client.post("/runs", json=_spec()).json()["run_id"]
        _drain(client, run_id)
    try:
        raw = (store.ROOT / "runs" / run_id / "result.json").read_text("utf-8")
        leaked = PASSWORD in raw or EMAIL in raw
        assert not leaked, "a credential reached the file"
        assert "actors" not in raw
    finally:
        _drop(run_id)


def _spec_with_undeclared_switch() -> dict:
    spec = _spec()
    spec["milestones"] = [{
        "id": "m1",
        "assertion": {"kind": "text_visible", "text": "x"},
        "before": [{"verb": "switch_actor", "actor": "user_zz"}],
    }]
    return spec


def test_a_dropped_switch_is_recorded_on_the_result():
    """A cross-actor handoff the run never performed must leave a trace,
    or a test that could not switch actor still reports MET with nothing
    on disk to say the handoff was skipped."""
    with TestClient(create_app(_stub, CORPUS)) as client:
        run_id = client.post(
            "/runs", json=_spec_with_undeclared_switch(),
        ).json()["run_id"]
        _drain(client, run_id)
    try:
        body = store.read_result(run_id)
        assert body is not None
        assert body["dropped_switches"] == ["user_zz"]
    finally:
        _drop(run_id)


def test_a_clean_run_carries_no_dropped_switches():
    with TestClient(create_app(_stub, CORPUS)) as client:
        run_id = client.post("/runs", json=_spec()).json()["run_id"]
        _drain(client, run_id)
    try:
        body = store.read_result(run_id)
        assert body is not None
        assert not body.get("dropped_switches")
    finally:
        _drop(run_id)


def test_the_results_endpoints_read_them_back():
    with TestClient(create_app(_stub, CORPUS)) as client:
        run_id = client.post("/runs", json=_spec()).json()["run_id"]
        _drain(client, run_id)
        listed = client.get("/results?scenario=zz-alpha&limit=500").json()
        one = client.get(f"/results/{run_id}").json()
    try:
        assert any(row["run_id"] == run_id for row in listed["results"])
        assert one["run_id"] == run_id
        assert client.get("/results/NOTHEX").status_code == 404
    finally:
        _drop(run_id)


def test_a_result_records_which_ui_notes_it_used():
    """UI notes are read fresh per run, so they evolve between runs.

    Nothing else in a result says WHICH version a run was graded against,
    so a regression cannot be told apart from an edit to the notes. The
    hash is the provenance; the length makes a truncation obvious at a
    glance without fetching anything.
    """
    notes = "## Supply\n\nThe Release to ERP button is dead.\n"
    body = module._ui_md_stamp({"ui_md": notes})
    assert body["ui_md_chars"] == len(notes)
    assert body["ui_md_sha256"] == hashlib.sha256(
        notes.encode("utf-8"),
    ).hexdigest()
    # Full hex, not a prefix: this is provenance, not a display string.
    assert len(body["ui_md_sha256"]) == 64


def test_an_edit_to_the_notes_changes_the_stamp():
    first = module._ui_md_stamp({"ui_md": "a"})
    second = module._ui_md_stamp({"ui_md": "a "})
    assert first["ui_md_sha256"] != second["ui_md_sha256"]
    assert first["ui_md_chars"] != second["ui_md_chars"]


def test_a_run_without_notes_stamps_an_empty_hash_not_a_lie():
    """An app with no notes must not look like an app whose notes vanished."""
    body = module._ui_md_stamp({})
    assert body["ui_md_chars"] == 0
    assert body["ui_md_sha256"] == ""
