"""Both call sites are JevClient on the same model. One block, two payloads."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runner import adjudicator_payload, decider_payload  # noqa: E402

PLACE = {
    "now": {"path": "/supply", "title": "Supply Protection", "url": "x"},
    "started": "/supply",
    "trail": [{"tick": 1, "path": "/supply", "how": "start"}],
    "since_move": 8,
}


def _snapshot() -> dict:
    return {
        "url": "https://app.test/supply",
        "title": "Supply Protection",
        "text": "rows",
        "actions": [{
            "id": "e1", "role": "button", "label": "Save", "kind": "click",
            "rect": {"x": 1, "y": 1, "w": 2, "h": 2},
        }],
    }


def test_the_decider_is_told_where_it_is():
    payload = decider_payload(
        _snapshot(), "goal", "brief", "hint", [], {}, 100, PLACE,
    )
    assert payload["state"]["place"] == PLACE
    assert payload["state"]["place"]["since_move"] == 8


def test_the_adjudicator_is_told_where_it_is():
    payload = adjudicator_payload("extract", {"kind": "infer"}, 0, PLACE)
    assert payload["state"]["place"] == PLACE


def test_the_adjudicator_prompt_names_the_place():
    """Otherwise the judge reads a text blob in the dark."""
    payload = adjudicator_payload("extract", {"kind": "infer"}, 0, PLACE)
    said = payload["questions"]["operation"]["instructions"].lower()
    assert "page" in said
    assert "assertion is met" in said


def test_place_is_optional_everywhere():
    """Existing callers and the gate agent pass none."""
    decided = decider_payload(_snapshot(), "g", "b", "h", [], {}, 100)
    assert "place" not in decided["state"]
    judged = adjudicator_payload("extract", {"kind": "infer"}, 0)
    assert "place" not in judged["state"]
