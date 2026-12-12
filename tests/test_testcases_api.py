"""One request for the whole list, and no spec on the wire.

Fetching N configs plus N result listings from the browser is N+1 round
trips and hands the page data it has no business holding -- a config on a
real machine may still carry a stale actors block.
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

APP = "zz-tc-app"
OTHER = "zz-tc-other"
NAMES = ("zz-tc-alpha", "zz-tc-beta", "zz-tc-elsewhere")
RUNS = ("dead0a01", "dead0a02", "dead0a03")
PASSWORD = "password-a"
EMAIL = "a@example.test"


async def _stub(spec, browser, clients, emit, frames=None):
    return {"stop_reason": "x", "verdicts": [], "events": [], "totals": {}}


def _case(path: str, app_name: str, tags: list, extra: dict) -> dict:
    body = {
        "app": app_name, "goal": "do the thing", "start_path": path,
        "tags": tags,
        "milestones": [{"id": "m1", "assertion": {"kind": "typed_visible"}}],
    }
    body.update(extra)
    return body


def _seed() -> None:
    for name in (APP, OTHER):
        store.save_app(name, {"name": name, "app_url": "https://app.test",
                              "actors": ["user_a", "user_b"],
                              "defaults": {"k": 8}})
    (store.ROOT / "configs" / f"{NAMES[0]}.json").write_text(json.dumps(
        _case("/supply", APP, ["zz-supply", "zz-writes"],
              {"max_steps": 60,
               # Switches mid-run. user_zz is not an app actor.
               "milestones": [
                   {"id": "m1", "assertion": {"kind": "typed_visible"}},
                   {"id": "m2", "assertion": {"kind": "typed_visible"},
                    "before": [
                        {"verb": "switch_actor", "actor": "user_b"},
                        {"verb": "switch_actor", "actor": "user_zz"},
                    ]},
               ],
               # A stale file may still hold one. It must not travel.
               "actors": {"user_a": {"email": EMAIL,
                                     "password": PASSWORD}}}),
    ), encoding="utf-8")
    (store.ROOT / "configs" / f"{NAMES[1]}.json").write_text(json.dumps(
        _case("/planner", APP, ["zz-planner"], {}),
    ), encoding="utf-8")
    (store.ROOT / "configs" / f"{NAMES[2]}.json").write_text(json.dumps(
        _case("/x", OTHER, ["zz-supply"], {}),
    ), encoding="utf-8")
    # Two results for alpha; only the newer may show.
    store.write_result(RUNS[0], {
        "run_id": RUNS[0], "scenario": NAMES[0], "app": APP,
        "finished": "2026-10-01T09:00:00+00:00", "stop_reason": "unmet",
        "verdicts": [{"id": "m1", "verdict": "UNMET"},
                     {"id": "m2", "verdict": "UNMET"}],
    })
    store.write_result(RUNS[1], {
        "run_id": RUNS[1], "scenario": NAMES[0], "app": APP,
        "finished": "2026-10-03T09:00:00+00:00",
        "stop_reason": "scenario_complete",
        "verdicts": [{"id": "m1", "verdict": "MET"},
                     {"id": "m2", "verdict": "UNMET"}],
    })
    # Written before the rename: carries `environment`, not `app`.
    store.write_result(RUNS[2], {
        "run_id": RUNS[2], "scenario": NAMES[1], "environment": APP,
        "finished": "2026-10-02T09:00:00+00:00",
        "stop_reason": "scenario_complete",
        "verdicts": [{"id": "m1", "verdict": "MET"}],
    })


def _clean() -> None:
    for name in (APP, OTHER):
        (store.ROOT / "apps" / f"{name}.json").unlink(missing_ok=True)
    for name in NAMES:
        (store.ROOT / "configs" / f"{name}.json").unlink(missing_ok=True)
    for run in RUNS:
        shutil.rmtree(store.ROOT / "runs" / run, ignore_errors=True)
    # The never-run test copies the result aside, then deletes it.
    # That test puts the directory back; this removes a leftover aside.
    shutil.rmtree(store.ROOT / "_zz_tc_aside", ignore_errors=True)


@pytest.fixture
def client():
    _seed()
    try:
        with TestClient(module.create_app(_stub, "http://127.0.0.1:8767")) as c:
            yield c
    finally:
        _clean()


def _rows(client, app_name: str) -> dict:
    body = client.get(f"/testcases?app={app_name}").json()
    return {one["name"]: one for one in body["testcases"]}


def test_a_row_carries_what_the_view_renders(client):
    alpha = _rows(client, APP)[NAMES[0]]
    assert alpha["tags"] == ["zz-supply", "zz-writes"]
    assert alpha["goal"] == "do the thing"
    assert alpha["start_path"] == "/supply"
    assert alpha["milestones"] == 2
    assert alpha["app"] == APP


def test_the_sparse_override_is_named(client):
    found = _rows(client, APP)
    assert found[NAMES[0]]["overrides"] == ["max_steps"]
    assert found[NAMES[1]]["overrides"] == []


def test_the_listing_is_scoped_to_one_app(client):
    found = _rows(client, APP)
    assert NAMES[2] not in found
    assert NAMES[2] in _rows(client, OTHER)
    assert NAMES[0] not in _rows(client, OTHER)


def test_the_newest_result_wins_and_is_counted(client):
    last = _rows(client, APP)[NAMES[0]]["last"]
    assert last["run_id"] == RUNS[1]
    assert last["met"] == 1
    assert last["total"] == 2
    assert last["stop_reason"] == "scenario_complete"


def test_a_result_written_under_the_old_word_still_counts(client):
    last = _rows(client, APP)[NAMES[1]]["last"]
    assert last["run_id"] == RUNS[2]
    assert last["met"] == 1


def test_a_never_run_case_says_so_rather_than_being_omitted(client):
    # list_results globs every runs/*/result.json. A rename that stays
    # in that tree still counts. A never-run case has no result file.
    held = store.ROOT / "runs" / RUNS[2]
    aside = store.ROOT / "_zz_tc_aside"
    shutil.rmtree(aside, ignore_errors=True)
    shutil.copytree(held, aside / RUNS[2])
    shutil.rmtree(held)
    try:
        found = _rows(client, APP)
        assert NAMES[1] in found
        assert found[NAMES[1]]["last"] is None
    finally:
        parked = aside / RUNS[2]
        if parked.is_dir() and not held.exists():
            shutil.move(parked, held)
        shutil.rmtree(aside, ignore_errors=True)


def test_no_spec_and_no_credential_reaches_the_wire(client):
    raw = client.get(f"/testcases?app={APP}").text
    leaked = PASSWORD in raw or EMAIL in raw
    assert not leaked, "a credential reached the response"
    alpha = _rows(client, APP)[NAMES[0]]
    for forbidden in ("actors", "bindings", "ui_md", "app_url",
                      "login_path", "milestones_detail"):
        assert forbidden not in alpha


def test_rows_are_name_sorted(client):
    names = [one["name"] for one
             in client.get(f"/testcases?app={APP}").json()["testcases"]]
    assert names == sorted(names)


def test_an_unknown_app_lists_nothing_rather_than_erroring(client):
    answered = client.get("/testcases?app=zz-no-such-app")
    assert answered.status_code == 200
    assert answered.json()["testcases"] == []


def test_a_row_names_the_actors_its_run_will_need(client):
    found = _rows(client, APP)
    # A single-actor case needs one.
    assert found[NAMES[1]]["actors_needed"] == ["user_a"]
    # A case whose milestone switches actor needs both, in first-use order,
    # the same rule runner._actors_for_gate applies.
    assert found[NAMES[0]]["actors_needed"] == ["user_a", "user_b"]


def test_an_actor_the_app_does_not_declare_is_not_demanded(client):
    """A milestone naming a stranger must not make the panel ask for one."""
    found = _rows(client, APP)
    for row in found.values():
        for name in row["actors_needed"]:
            assert name in ("user_a", "user_b")
