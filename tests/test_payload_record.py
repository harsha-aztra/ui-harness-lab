"""What the agent was shown, kept.

The single most important artefact in the system was recorded nowhere.
Playwright's trace holds browser operations, not our calls to the vendor,
and it does not record evaluate return values -- so the snapshot never
appeared in it. Every question about why the decider chose what it chose
has been answered by reconstructing from counters, badly, three times.
"""

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import store  # noqa: E402
from runner import record_payload  # noqa: E402

RUN = "dead0b01"
SECRET = "password-a"


def _dir() -> Path:
    return store.ROOT / "runs" / RUN


def _payload() -> dict:
    return {
        "state": {
            "page": {"text": "Widget A", "url": "https://app.test/x",
                     "scroll": {"y": 0, "below": 2480}},
            "elements": {"CLICK": [{"id": "e1", "label": "Save"}],
                         "TYPE_TEXT": [], "SELECT": [], "SCROLL": []},
        },
        "questions": {"operation": {"criteria": {"CLICK": "Click..."}}},
    }


def teardown_function() -> None:
    shutil.rmtree(_dir(), ignore_errors=True)


def test_each_tick_is_appended_as_one_record():
    record_payload(_dir(), 3, _payload(), ())
    record_payload(_dir(), 4, _payload(), ())
    lines = (_dir() / "payloads.jsonl").read_text("utf-8").strip().split("\n")
    assert len(lines) == 2
    first = json.loads(lines[0])
    assert first["tick"] == 3
    assert first["state"]["page"]["scroll"]["below"] == 2480
    assert first["state"]["elements"]["CLICK"][0]["label"] == "Save"


def test_a_credential_in_the_payload_never_reaches_the_file():
    """The page text is whatever the app rendered, and the lab's own rule is
    that nothing writes a credential down."""
    payload = _payload()
    payload["state"]["page"]["text"] = f"signed in as {SECRET}"
    record_payload(_dir(), 1, payload, (SECRET,))
    raw = (_dir() / "payloads.jsonl").read_text("utf-8")
    leaked = SECRET in raw
    assert not leaked, "a credential reached the file"


def test_recording_never_breaks_a_run():
    """Diagnostics that can end a run are worse than no diagnostics."""
    record_payload(Path("/nonexistent/nope/deeper"), 1, _payload(), ())
    record_payload(_dir(), 1, {"state": {1, 2}}, ())  # not serialisable
    record_payload(None, 1, _payload(), ())
