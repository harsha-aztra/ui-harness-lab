"""The loop could answer "did anything change" and not "where am I".

On run cd1c3b67 the agent stood on /supply for the whole run -- the trace
shows two distinct page URLs ever -- and spent seven steps clicking the
sidebar link to reach the page it was already on.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runner import TRAIL_CAP, _path_of, note_place  # noqa: E402

BASE = "https://app.test"


def _live(started: str = "/supply") -> dict:
    return {
        "tick": 1,
        "place": {
            "now": {"path": started, "title": "", "url": BASE + started},
            "started": started,
            "trail": [{"tick": 0, "path": started, "how": "start"}],
            "since_move": 0,
        },
    }


def _snapshot(path: str, title: str = "Supply Protection") -> dict:
    return {"url": BASE + path, "title": title}


def test_a_path_is_the_pathname_only():
    assert _path_of(BASE + "/supply") == "/supply"
    assert _path_of(BASE + "/supply?dc=east") == "/supply"
    assert _path_of(BASE + "/supply#rows") == "/supply"
    assert _path_of(BASE) == "/"
    assert _path_of("about:blank") == ""


def test_staying_put_counts_ticks_and_appends_nothing():
    live = _live()
    for tick in range(1, 4):
        live["tick"] = tick
        note_place(live, _snapshot("/supply"))
    assert live["place"]["since_move"] == 3
    assert len(live["place"]["trail"]) == 1
    assert live["place"]["now"]["title"] == "Supply Protection"


def test_a_query_change_is_not_a_move():
    """A filter or a tab must not bloat the trail."""
    live = _live()
    note_place(live, _snapshot("/supply"))
    live["tick"] = 2
    note_place(live, {"url": BASE + "/supply?dc=east", "title": "Supply"})
    assert len(live["place"]["trail"]) == 1
    assert live["place"]["since_move"] == 2
    # The full address is still carried for anyone who wants it.
    assert live["place"]["now"]["url"].endswith("?dc=east")


def test_a_path_change_appends_and_resets_the_dwell():
    live = _live()
    note_place(live, _snapshot("/supply"))
    live["tick"] = 5
    live["place_cause"] = "acted"
    note_place(live, _snapshot("/orders", "Orders"))
    trail = live["place"]["trail"]
    assert len(trail) == 2
    assert trail[-1] == {"tick": 5, "path": "/orders", "how": "acted"}
    assert live["place"]["since_move"] == 0
    assert live["place"]["now"]["path"] == "/orders"


def test_an_unexplained_move_is_a_redirect():
    """A session expiring or an app bouncing you looks exactly like this."""
    live = _live()
    live["tick"] = 2
    note_place(live, _snapshot("/login", "Sign in"))
    assert live["place"]["trail"][-1]["how"] == "redirect"


def test_the_cause_is_consumed_not_remembered():
    live = _live()
    live["tick"] = 2
    live["place_cause"] = "reload"
    note_place(live, _snapshot("/orders"))
    live["tick"] = 3
    note_place(live, _snapshot("/invoices"))
    assert [one["how"] for one in live["place"]["trail"]] == [
        "start", "reload", "redirect",
    ]


def test_the_trail_is_capped_and_the_origin_survives():
    live = _live()
    for tick in range(1, TRAIL_CAP + 12):
        live["tick"] = tick
        live["place_cause"] = "acted"
        note_place(live, _snapshot(f"/page-{tick}"))
    assert len(live["place"]["trail"]) == TRAIL_CAP
    # started is its own field, so dropping the oldest loses no origin.
    assert live["place"]["started"] == "/supply"


def test_a_snapshot_without_a_url_changes_nothing():
    live = _live()
    before = dict(live["place"]["now"])
    note_place(live, {})
    assert live["place"]["now"] == before
