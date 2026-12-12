"""What the lab keeps on disk.

Split out of app.py because both the single-run path and the batch runner
write results, and because a filesystem layer is far easier to test without
standing up HTTP or a browser.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import store  # noqa: E402

EMAIL = "user_a@example.test"
PASSWORD = "password-a"


def _env() -> dict:
    return {
        "name": "zz-env",
        "app_url": "https://app.test",
        "login_path": "/login",
        "ui_md": "The table is at the bottom.",
        "actors": {"user_a": {"email": EMAIL, "password": PASSWORD}},
    }


def _cleanup() -> None:
    (store.ROOT / "apps" / "zz-env.json").unlink(missing_ok=True)


def test_an_app_round_trips():
    _cleanup()
    try:
        store.save_app("zz-env", _env())
        back = store.load_app("zz-env")
        assert back["app_url"] == "https://app.test"
        assert back["login_path"] == "/login"
        assert back["ui_md"] == "The table is at the bottom."
    finally:
        _cleanup()


def test_credentials_never_reach_the_file():
    """The strip is server-side, so a hand-written write cannot do what the
    form will not."""
    _cleanup()
    try:
        store.save_app("zz-env", _env())
        raw = (store.ROOT / "apps" / "zz-env.json").read_text("utf-8")
        # Boolean FIRST. A bare `assert SECRET not in raw` -- with or
        # without a message -- makes pytest rewrite the subexpression
        # and print "'<secret>' is contained here:" plus the whole
        # file. Measured, not assumed. This prints `assert not True`.
        leaked = PASSWORD in raw or EMAIL in raw
        assert not leaked, "a credential reached the file"
        # The actor NAMES survive: the form needs to know which to ask for.
        back = json.loads(raw)
        assert set(back["actors"]) == {"user_a"}
        assert back["actors"]["user_a"] == {"email": "", "password": ""}
    finally:
        _cleanup()


def test_actor_names_round_trip():
    """A list of names is the app's actors. A list of objects can carry a secret."""
    SECRET = "password-a"
    names = ("zz-actor-names", "zz-actor-objects")
    folder = store.ROOT / "apps"
    for name in names:
        (folder / f"{name}.json").unlink(missing_ok=True)
    try:
        store.save_app("zz-actor-names", {
            "name": "zz-actor-names",
            "app_url": "https://app.test",
            "actors": ["user_a"],
        })
        assert store.load_app("zz-actor-names")["actors"] == ["user_a"]
        store.save_app("zz-actor-objects", {
            "name": "zz-actor-objects",
            "app_url": "https://app.test",
            "actors": [{"name": "user_a", "token": SECRET}],
        })
        raw = (folder / "zz-actor-objects.json").read_text("utf-8")
        # Boolean FIRST. A bare `assert SECRET not in raw` makes pytest
        # print the secret. This prints `assert not True`.
        leaked = SECRET in raw
        assert not leaked
    finally:
        for name in names:
            (folder / f"{name}.json").unlink(missing_ok=True)


def test_a_wrong_shape_still_drops_the_secret():
    """A list of actor objects, or a password beside the form, must not land.

    without_creds used to return that body unchanged, so the secret was
    written as-is. A list of strings is names and is a different case.
    """
    SECRET = "password-a"
    names = ("zz-actors-list", "zz-top-password")
    folder = store.ROOT / "apps"
    for name in names:
        (folder / f"{name}.json").unlink(missing_ok=True)
    try:
        store.save_app("zz-actors-list", {
            "name": "zz-actors-list",
            "app_url": "https://app.test",
            "actors": [{"name": "user_a", "token": SECRET}],
        })
        store.save_app("zz-top-password", {
            "name": "zz-top-password",
            "app_url": "https://app.test",
            "password": SECRET,
        })
        for name in names:
            raw = (folder / f"{name}.json").read_text("utf-8")
            # Boolean FIRST. A bare `assert SECRET not in raw` makes pytest
            # print the secret. This prints `assert not True`.
            leaked = SECRET in raw
            assert not leaked, "a credential reached the file"
        listed = json.loads((folder / "zz-actors-list.json").read_text("utf-8"))
        assert "actors" not in listed
        topped = json.loads(
            (folder / "zz-top-password.json").read_text("utf-8"),
        )
        assert "password" not in topped
        assert topped["app_url"] == "https://app.test"
    finally:
        for name in names:
            (folder / f"{name}.json").unlink(missing_ok=True)


def test_a_crash_mid_write_keeps_the_previous_file(monkeypatch):
    """The destination is replaced, not truncated, so a failed write leaves it."""
    _cleanup()
    try:
        store.save_app("zz-env", _env())

        def refuse(src, dst):
            raise OSError("full")

        monkeypatch.setattr(store.os, "replace", refuse)
        try:
            store.save_app("zz-env", {
                "app_url": "https://replaced.test",
                "ui_md": "new",
            })
        except OSError:
            pass
        else:
            raise AssertionError("the replace should have failed")
        raw = (store.ROOT / "apps" / "zz-env.json").read_text("utf-8")
        assert "https://app.test" in raw
        assert "https://replaced.test" not in raw
        assert list((store.ROOT / "apps").glob("*.tmp")) == []
    finally:
        _cleanup()
        for path in (store.ROOT / "apps").glob("*.tmp"):
            path.unlink(missing_ok=True)


def test_a_missing_app_is_none_not_an_error():
    assert store.load_app("zz-nothing-here") is None


def test_apps_are_listed_sorted():
    for name in ("zz-env", "zz-other"):
        store.save_app(name, _env())
    try:
        names = store.list_apps()
        assert "zz-env" in names
        assert "zz-other" in names
        assert names == sorted(names)
    finally:
        for name in ("zz-env", "zz-other"):
            (store.ROOT / "apps" / f"{name}.json").unlink(missing_ok=True)


def test_a_bad_name_is_refused():
    for bad in ("Bad Name", "../escape", "", "x" * 41):
        try:
            store.save_app(bad, _env())
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} should have been refused")


def _result(run_id: str, scenario: str, tags: list, finished: str) -> dict:
    return {
        "run_id": run_id,
        "scenario": scenario,
        "app": "zz-env",
        "tags": tags,
        "batch_id": None,
        "goal": "do the thing",
        "started": "2026-10-01T10:00:00+00:00",
        "finished": finished,
        "stop_reason": "scenario_complete",
        "verdicts": [{"id": "m1", "verdict": "MET", "detail": "x",
                      "unproven": False}],
        "totals": {"ticks": 3, "jev_calls": 4, "slm_calls": 1,
                   "tokens": 90, "text_bytes": 100, "wall_clock_ms": 1000},
    }


ZZ_RUNS = ("deadbee1", "deadbee2", "deadbee3")


def _drop_runs() -> None:
    import shutil
    for run_id in ZZ_RUNS:
        shutil.rmtree(store.ROOT / "runs" / run_id, ignore_errors=True)


def test_a_result_round_trips():
    _drop_runs()
    try:
        store.write_result("deadbee1", _result("deadbee1", "alpha", ["x"],
                                               "2026-10-01T11:00:00+00:00"))
        back = store.read_result("deadbee1")
        assert back["scenario"] == "alpha"
        assert back["verdicts"][0]["verdict"] == "MET"
    finally:
        _drop_runs()


def test_write_result_strips_credentials():
    """Same guarantee as save_app: the strip is server-side, so a
    hand-written write cannot do what the form will not."""
    import shutil

    run_id = "dead00f1"
    shutil.rmtree(store.ROOT / "runs" / run_id, ignore_errors=True)
    try:
        body = _result(run_id, "alpha", ["x"], "2026-10-01T11:00:00+00:00")
        body["actors"] = {"user_a": {"email": EMAIL, "password": PASSWORD}}
        store.write_result(run_id, body)
        raw = (store.ROOT / "runs" / run_id / "result.json").read_text("utf-8")
        # Boolean FIRST. A bare `assert SECRET not in raw` -- with or
        # without a message -- makes pytest rewrite the subexpression
        # and print "'<secret>' is contained here:" plus the whole
        # file. Measured, not assumed. This prints `assert not True`.
        leaked = PASSWORD in raw
        assert not leaked, "a credential reached the file"
    finally:
        shutil.rmtree(store.ROOT / "runs" / run_id, ignore_errors=True)


def test_results_are_newest_first_and_filterable():
    """Dated far in the future on purpose.

    These were 2026-10-01 against limit=500, which read as "no limit" until
    the runs directory passed 500 real results -- then the seeds sorted out
    of the window and the test failed with nothing to do with the code under
    test. Sorting to the top makes it depend on list_results, not on how
    much the machine happens to have run.
    """
    _drop_runs()
    try:
        store.write_result("deadbee1", _result("deadbee1", "alpha", ["supply"],
                                               "2099-10-01T11:00:00+00:00"))
        store.write_result("deadbee2", _result("deadbee2", "beta", ["planner"],
                                               "2099-10-01T12:00:00+00:00"))
        store.write_result("deadbee3", _result("deadbee3", "alpha", ["supply"],
                                               "2099-10-01T13:00:00+00:00"))
        mine = [one for one in store.list_results(limit=500)
                if one["run_id"] in ZZ_RUNS]
        assert [one["run_id"] for one in mine] == ["deadbee3", "deadbee2",
                                                   "deadbee1"]
        by_tag = [one["run_id"] for one in store.list_results(tag="supply",
                                                              limit=500)
                  if one["run_id"] in ZZ_RUNS]
        assert by_tag == ["deadbee3", "deadbee1"]
        by_name = [one["run_id"] for one in store.list_results(scenario="beta",
                                                               limit=500)
                   if one["run_id"] in ZZ_RUNS]
        assert by_name == ["deadbee2"]
    finally:
        _drop_runs()


def test_a_run_directory_without_a_result_is_skipped():
    """962 of them exist and can never acquire one -- the verdicts were
    never recorded."""
    legacy = store.ROOT / "runs" / "deadbee1"
    legacy.mkdir(parents=True, exist_ok=True)
    (legacy / "tick-01.png").write_bytes(b"")
    try:
        assert store.read_result("deadbee1") is None
        assert all(one["run_id"] != "deadbee1"
                   for one in store.list_results(limit=500))
    finally:
        _drop_runs()


def test_a_bad_run_id_is_refused():
    for bad in ("../escape", "NOTHEX", "", "zz zz"):
        assert store.read_result(bad) is None
        try:
            store.write_result(bad, {})
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} should have been refused")


def _drop_batches() -> None:
    folder = store.ROOT / "runs" / "batches"
    for name in ("beef0001", "beef0002"):
        (folder / f"{name}.json").unlink(missing_ok=True)


def test_a_batch_starts_with_every_scenario_queued():
    """Written in full at batch start, so the rail reads one array.

    A plan list and an outcome list that must be kept in step is two things
    to get wrong.
    """
    _drop_batches()
    try:
        batch = store.new_batch("beef0001", "tag", "supply",
                                ["alpha", "beta", "gamma"])
        assert batch["status"] == "running"
        assert batch["kind"] == "tag"
        assert batch["label"] == "supply"
        assert [one["scenario"] for one in batch["runs"]] == ["alpha", "beta",
                                                              "gamma"]
        assert all(one["state"] == "queued" for one in batch["runs"])
        assert all(one["run_id"] is None for one in batch["runs"])
    finally:
        _drop_batches()


def test_marking_a_run_updates_that_entry_only():
    _drop_batches()
    try:
        batch = store.new_batch("beef0001", "all", "all", ["alpha", "beta"])
        store.mark_run(batch, "alpha", "dead0001", "running")
        assert batch["runs"][0] == {"scenario": "alpha",
                                    "run_id": "dead0001", "state": "running"}
        assert batch["runs"][1]["state"] == "queued"
        store.mark_run(batch, "alpha", "dead0001", "done")
        assert batch["runs"][0]["state"] == "done"
    finally:
        _drop_batches()


def test_save_batch_strips_credentials():
    """Same guarantee as save_app and write_result: the strip is
    server-side, so a hand-written write cannot do what the form will not.

    The batch schema carries no actors block today -- that is the only
    reason this gap has been harmless -- but without_creds is applied
    structurally, not as a convention a future caller (e.g. a batch that
    references an app's actors) can forget.
    """
    batch_id = "beef00a1"
    path = store.ROOT / "runs" / "batches" / f"{batch_id}.json"
    path.unlink(missing_ok=True)
    try:
        batch = store.new_batch(batch_id, "tag", "supply", ["alpha"])
        batch["actors"] = {"user_a": {"email": EMAIL, "password": PASSWORD}}
        store.save_batch(batch)
        raw = path.read_text("utf-8")
        # Boolean FIRST. A bare `assert SECRET not in raw` -- with or
        # without a message -- makes pytest rewrite the subexpression
        # and print "'<secret>' is contained here:" plus the whole
        # file. Measured, not assumed. This prints `assert not True`.
        leaked = PASSWORD in raw or EMAIL in raw
        assert not leaked, "a credential reached the file"
    finally:
        path.unlink(missing_ok=True)


def test_mark_run_prefers_the_first_still_queued_entry():
    """Two tags can match the same scenario, so a batch can carry it twice.

    First call lands on the first entry while the second is untouched and
    still queued. A later call for that same name then lands on the
    second entry -- it is now the only one still queued -- not on the
    first again. A test that only checked "something changed" would pass
    against an "always take the first match" bug; this asserts on which
    entry changed.
    """
    batch_id = "dead00a1"
    folder = store.ROOT / "runs" / "batches"
    (folder / f"{batch_id}.json").unlink(missing_ok=True)
    try:
        batch = store.new_batch(batch_id, "tag", "supply", ["alpha", "alpha"])
        store.mark_run(batch, "alpha", "beef00a1", "running")
        assert batch["runs"][0]["run_id"] == "beef00a1"
        assert batch["runs"][0]["state"] == "running"
        assert batch["runs"][1]["run_id"] is None
        assert batch["runs"][1]["state"] == "queued"

        store.mark_run(batch, "alpha", "beef00a2", "running")
        assert batch["runs"][1]["run_id"] == "beef00a2"
        assert batch["runs"][1]["state"] == "running"
        assert batch["runs"][0]["run_id"] == "beef00a1"
        assert batch["runs"][0]["state"] == "running"
    finally:
        (folder / f"{batch_id}.json").unlink(missing_ok=True)


def test_a_batch_round_trips_and_lists_newest_first():
    _drop_batches()
    try:
        first = store.new_batch("beef0001", "tag", "supply", ["alpha"])
        first["started"] = "2026-10-01T10:00:00+00:00"
        store.save_batch(first)
        second = store.new_batch("beef0002", "tag", "planner", ["beta"])
        second["started"] = "2026-10-01T12:00:00+00:00"
        store.save_batch(second)
        assert store.load_batch("beef0001")["label"] == "supply"
        mine = [one["batch_id"] for one in store.list_batches(limit=500)
                if one["batch_id"] in ("beef0001", "beef0002")]
        assert mine == ["beef0002", "beef0001"]
    finally:
        _drop_batches()


def test_a_missing_batch_is_none():
    assert store.load_batch("beef9999") is None
    assert store.load_batch("../escape") is None


def test_a_result_written_under_the_old_word_still_reads():
    """Results are evidence. A rename must not orphan last week's runs."""
    assert store.app_of({"app": "aurora-dev"}) == "aurora-dev"
    assert store.app_of({"environment": "aurora-dev"}) == "aurora-dev"
    # A body carrying both prefers the new key.
    assert store.app_of(
        {"app": "new", "environment": "old"}
    ) == "new"
    assert store.app_of({}) == ""
    assert store.app_of(None) == ""
